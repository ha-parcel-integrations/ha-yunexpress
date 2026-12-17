"""Tests for the YunExpress API client."""

import hashlib
import hmac
from http.cookies import SimpleCookie
import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from custom_components.yunexpress import api as api_module
from custom_components.yunexpress.api import (
    YunExpressApiClient,
    YunExpressApiError,
    YunExpressRejectedError,
    sign,
)

from .payloads import (
    DELIVERED_CODE,
    NOT_FOUND_CODE,
    delivered_sample,
    envelope,
    not_found_item,
)


def _ctx(response: MagicMock) -> MagicMock:
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


def _preflight(cookie: str | None = "waf1", max_age: str = "1800") -> MagicMock:
    response = MagicMock()
    response.status = 405
    jar: SimpleCookie = SimpleCookie()
    if cookie is not None:
        jar["acw_tc"] = cookie
        jar["acw_tc"]["max-age"] = max_age
    response.cookies = jar
    return response


def _reply(status: int, body: object = None, headers: dict | None = None) -> MagicMock:
    response = MagicMock()
    response.status = status
    response.headers = headers or {}
    if isinstance(body, str):
        response.json = AsyncMock(side_effect=json.JSONDecodeError("x", body, 0))
    else:
        response.json = AsyncMock(return_value=body)
    return response


def _session(*posts: MagicMock, preflights: list[MagicMock] | None = None) -> MagicMock:
    session = MagicMock()
    session.options = MagicMock(
        side_effect=[
            _ctx(p) for p in (preflights or [_preflight(), _preflight("waf2")])
        ]
    )
    session.post = MagicMock(side_effect=[_ctx(p) for p in posts])
    return session


def test_signature_covers_the_exact_signed_string():
    """The portal checks this byte-for-byte: no spaces in the JSON list."""
    expected = hmac.new(
        api_module._SIGNING_KEY,
        f'Timestamp=1794264064123&NumberList=["{DELIVERED_CODE}"]'.encode(),
        hashlib.sha256,
    ).hexdigest()
    assert sign("1794264064123", DELIVERED_CODE) == expected


async def test_get_parcel_returns_the_item_and_signs_one_code():
    session = _session(_reply(200, envelope(delivered_sample())))
    client = YunExpressApiClient(session)

    with patch.object(api_module.time, "time", return_value=1794264064.7):
        parcel = await client.async_get_parcel(DELIVERED_CODE)

    assert parcel["Id"] == DELIVERED_CODE
    kwargs = session.post.call_args.kwargs
    body = kwargs["json"]
    assert body["NumberList"] == [DELIVERED_CODE]
    assert body["Timestamp"] == 1794264064123
    assert body["Signature"] == sign("1794264064123", DELIVERED_CODE)
    assert kwargs["headers"]["Cookie"] == "acw_tc=waf1"
    assert kwargs["headers"]["Origin"] == "https://www.yuntrack.com"


async def test_waf_cookie_is_reused_until_it_expires():
    session = _session(
        _reply(200, envelope(delivered_sample())),
        _reply(200, envelope(delivered_sample())),
        _reply(200, envelope(delivered_sample())),
    )
    client = YunExpressApiClient(session)

    await client.async_get_parcel(DELIVERED_CODE)
    await client.async_get_parcel(DELIVERED_CODE)
    assert session.options.call_count == 1

    client._cookie_expires = 0
    await client.async_get_parcel(DELIVERED_CODE)
    assert session.options.call_count == 2


@pytest.mark.parametrize("max_age", ["", "soon"])
async def test_cookie_without_a_usable_max_age_gets_the_default(max_age):
    session = _session(
        _reply(200, envelope(delivered_sample())),
        preflights=[_preflight(max_age=max_age)],
    )
    client = YunExpressApiClient(session)
    assert await client.async_get_parcel(DELIVERED_CODE) is not None
    assert client._cookie == "waf1"


async def test_preflight_without_a_cookie_raises():
    session = _session(preflights=[_preflight(cookie=None)])
    with pytest.raises(YunExpressApiError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    assert err.value.status_code == 405


async def test_renewal_drops_the_jar_copy_so_the_waf_issues_a_new_cookie():
    """The WAF answers a request that already carries acw_tc without one.

    Home Assistant's session is shared and keeps a cookie jar, so every poll
    after the first would otherwise preflight with the old cookie attached and
    get nothing back to renew from.
    """
    held: set[str] = set()

    def _options(*_args, **_kwargs):
        # The live WAF only sets the cookie for a caller that has none.
        return _ctx(_preflight(cookie=None) if held else _preflight())

    session = _session(
        _reply(200, envelope(delivered_sample())),
        _reply(200, envelope(delivered_sample())),
    )
    session.options = MagicMock(side_effect=_options)
    session.cookie_jar.clear_domain = MagicMock(side_effect=lambda _d: held.clear())
    # aiohttp stores a response's cookies in the shared jar by itself.
    session.post = MagicMock(
        side_effect=lambda *a, **k: (
            held.add("acw_tc") or _ctx(_reply(200, envelope(delivered_sample())))
        )
    )
    client = YunExpressApiClient(session)

    assert await client.async_get_parcel(DELIVERED_CODE) is not None
    client._cookie_expires = 0
    assert await client.async_get_parcel(DELIVERED_CODE) is not None
    session.cookie_jar.clear_domain.assert_called_with("services.yuntrack.com")


async def test_waf_block_renews_the_cookie_and_retries_once():
    session = _session(_reply(405), _reply(200, envelope(delivered_sample())))
    client = YunExpressApiClient(session)

    assert await client.async_get_parcel(DELIVERED_CODE) is not None
    assert session.options.call_count == 2
    assert session.post.call_args.kwargs["headers"]["Cookie"] == "acw_tc=waf2"


async def test_waf_block_twice_raises():
    session = _session(_reply(405), _reply(405))
    with pytest.raises(YunExpressApiError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    assert err.value.status_code == 405


async def test_hollow_item_is_not_found():
    """An unknown code answers 200 with an item that has no events."""
    session = _session(_reply(200, envelope(not_found_item())))
    assert await YunExpressApiClient(session).async_get_parcel(NOT_FOUND_CODE) is None


@pytest.mark.parametrize(
    "items",
    [[], ["not-a-dict"], [{"Id": NOT_FOUND_CODE}], [{"TrackInfo": {}}]],
)
async def test_empty_or_shapeless_result_is_not_found(items):
    session = _session(_reply(200, {"ResultList": items}))
    assert await YunExpressApiClient(session).async_get_parcel(NOT_FOUND_CODE) is None


async def test_item_with_only_a_last_event_is_found():
    item = not_found_item()
    item["TrackInfo"]["LastTrackEvent"]["ProcessContent"] = (
        "Shipment information received"
    )
    session = _session(_reply(200, envelope(item)))
    assert await YunExpressApiClient(session).async_get_parcel(NOT_FOUND_CODE) is item


async def test_rejected_signature_raises_without_leaking_the_key(caplog):
    caplog.set_level(logging.DEBUG)
    session = _session(_reply(400, {"Code": "1010", "Display": "鉴权失败"}))
    with pytest.raises(YunExpressRejectedError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    key = api_module._SIGNING_KEY.decode()
    assert key not in str(err.value)
    assert key not in caplog.text


async def test_other_400_code_is_a_plain_api_error():
    session = _session(_reply(400, {"Code": "1000"}))
    with pytest.raises(YunExpressApiError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    assert not isinstance(err.value, YunExpressRejectedError)
    assert "1000" in str(err.value)


async def test_400_without_a_json_object_is_an_api_error():
    session = _session(_reply(400, ["x"]))
    with pytest.raises(YunExpressApiError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    assert err.value.status_code == 400


async def test_429_carries_retry_after():
    session = _session(_reply(429, headers={"Retry-After": "120"}))
    with pytest.raises(YunExpressApiError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    assert err.value.status_code == 429
    assert err.value.retry_after == 120.0


@pytest.mark.parametrize("header", [None, "Wed, 21 Oct 2026 07:28:00 GMT"])
async def test_429_without_seconds_has_no_retry_after(header):
    headers = {"Retry-After": header} if header else {}
    session = _session(_reply(429, headers=headers))
    with pytest.raises(YunExpressApiError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    assert err.value.retry_after is None


async def test_server_error_raises():
    session = _session(_reply(500))
    with pytest.raises(YunExpressApiError) as err:
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
    assert err.value.status_code == 500


async def test_unparseable_body_raises():
    session = _session(_reply(200, "not json"))
    with pytest.raises(YunExpressApiError):
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)


@pytest.mark.parametrize("body", [["not", "a", "dict"], {"Code": "0"}])
async def test_unexpected_body_raises(body):
    session = _session(_reply(200, body))
    with pytest.raises(YunExpressApiError):
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)


async def test_network_error_propagates():
    """ClientError is left alone — DataUpdateCoordinator already wraps it."""
    session = MagicMock()
    session.options = MagicMock(side_effect=aiohttp.ClientError("boom"))
    with pytest.raises(aiohttp.ClientError):
        await YunExpressApiClient(session).async_get_parcel(DELIVERED_CODE)
