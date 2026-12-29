"""Tests for handing parcels to the local carrier's integration."""

from unittest.mock import AsyncMock, patch

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.yunexpress import async_remove_entry, handoff
from custom_components.yunexpress.const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_HAND_OFF,
    CONF_PARCELS,
    CONF_TRACKING_CODE,
    DOMAIN,
)
from custom_components.yunexpress.coordinator import YunExpressCoordinator
from custom_components.yunexpress.handoff import HandOff, issue_id, last_mile_target
from custom_components.yunexpress.parcels import normalize_parcel

from .payloads import ACTIVE_CODE, DELIVERED_CODE, delivered_sample, in_transit_sample

GOFO_CODE = "GFNL00000000000001"


@pytest.fixture(autouse=True)
def _reset_unknown_hosts():
    handoff._unknown_hosts_warned.clear()


def _with_last_mile(sample: dict, url: str | None, code: str = GOFO_CODE) -> dict:
    info = sample["TrackInfo"]
    info["TrackingNumber"] = code
    info["AdditionalNotes"] = (
        f'<p>Last Mile:Somebody</p><p><a href="{url}">{url}</a></p>' if url else ""
    )
    return sample


def _gofo(code: str = ACTIVE_CODE) -> dict:
    return _with_last_mile(
        in_transit_sample(code),
        f"https://www.gofoexpress.nl/tracking-results/?id={GOFO_CODE}",
    )


def _entry(codes: list[str], **options) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={
            CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes],
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 100,
            **options,
        },
    )


def _register(hass, domain: str, *, fail: bool = False) -> list[ServiceCall]:
    calls: list[ServiceCall] = []

    async def _handler(call: ServiceCall) -> None:
        calls.append(call)
        if fail:
            raise ServiceValidationError("no")

    hass.services.async_register(domain, "track_parcel", _handler)
    return calls


def _client(sample_for) -> AsyncMock:
    client = AsyncMock()
    client.async_get_parcel.side_effect = sample_for
    return client


# ---------------------------------------------------------------------------
# which carrier, which code
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "domain"),
    [
        ("https://www.gofoexpress.nl/tracking-results/?id=X", "gofo"),
        ("https://www.gofoexpress.fr/tracking-results/?id=X", "gofo"),
        ("https://www.gofoexpress.it", "gofo"),
        ("https://www.gofo.com/us/track?searchID=X", "gofo"),
        ("https://tools.usps.com/go/TrackConfirmAction?qtc_tLabels1=X", "usps"),
        ("https://tracking.dpd.de/status/en_US/parcel/X", "dpd"),
        ("https://www.dhl.de/en/privatkunden/verfolgen.html?piececode=X", "dhl"),
        ("https://www.deutschepost.de/de/s/sendungsverfolgung.html?piececode=X", "dhl"),
        ("https://my.dhlparcel.nl/home/tracktrace/X", "dhl"),
        (
            "https://www.poste.it/cerca/index.html#/risultati-spedizioni/X",
            "poste_italiane",
        ),
        ("https://ecoscooting.com/tracking/X", "ecoscooting"),
        ("http://www.emileps.com/", "emile"),
        ("https://track.bpost.cloud/btr/web/#/search?itemCode=X", "bpost"),
        ("https://www.evri.com/track/parcel/H00RVA0000000000", "evri"),
    ],
)
def test_target_follows_the_link_host(url, domain):
    parcel = normalize_parcel(_with_last_mile(in_transit_sample(), url))
    assert last_mile_target(parcel) == (domain, GOFO_CODE)


def test_a_lookalike_host_is_no_match(caplog):
    parcel = normalize_parcel(
        _with_last_mile(in_transit_sample(), "https://notgofo.com/track")
    )
    assert last_mile_target(parcel) is None


def test_unknown_host_warns_once(caplog):
    parcel = normalize_parcel(
        _with_last_mile(in_transit_sample(), "https://www.posti.fi/track")
    )
    assert last_mile_target(parcel) is None
    assert last_mile_target(parcel) is None
    lines = [r for r in caplog.records if "www.posti.fi" in r.getMessage()]
    assert len(lines) == 1
    assert GOFO_CODE not in lines[0].getMessage()


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("https://www.gofo.com/us/track", ""),
        ("https://www.gofo.com/us/track", None),
        (None, GOFO_CODE),
        ("not a link", GOFO_CODE),
    ],
)
def test_no_target_without_code_or_link(url, code):
    sample = _with_last_mile(in_transit_sample(), url)
    sample["TrackInfo"]["TrackingNumber"] = code
    assert last_mile_target(normalize_parcel(sample)) is None


def test_no_target_for_a_link_without_a_host():
    parcel = {
        "raw": {
            "TrackInfo": {"TrackingNumber": GOFO_CODE},
            "last_mile": {"carrier": None, "url": "mailto:someone"},
        }
    }
    assert last_mile_target(parcel) is None


# ---------------------------------------------------------------------------
# the hand-off itself
# ---------------------------------------------------------------------------


async def test_parcel_is_handed_off_hidden_and_no_longer_fetched(hass):
    calls = _register(hass, "gofo")
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    client = _client(lambda code: _gofo(code))
    coordinator = YunExpressCoordinator(hass, client, entry)
    await coordinator.contents_store.async_load()
    coordinator.contents_store.async_set(ACTIVE_CODE, "Lamp")

    data = await coordinator._async_update_data()

    assert data == []
    assert len(calls) == 1
    assert calls[0].data == {"tracking_code": GOFO_CODE, "contents": "Lamp"}
    assert coordinator.hand_off.handed[ACTIVE_CODE]["domain"] == "gofo"
    assert coordinator.hand_off.handed[ACTIVE_CODE]["code"] == GOFO_CODE

    client.async_get_parcel.reset_mock()
    assert await coordinator._async_update_data() == []
    client.async_get_parcel.assert_not_called()
    assert len(calls) == 1

    # Remembered across a restart.
    again = HandOff(hass, entry)
    assert await again.async_skipped({ACTIVE_CODE}) == {ACTIVE_CODE}


async def test_no_contents_is_left_out(hass):
    calls = _register(hass, "gofo")
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(_gofo), entry)
    await coordinator._async_update_data()
    assert calls[0].data == {"tracking_code": GOFO_CODE}


async def test_delivered_parcel_is_not_handed_off(hass):
    calls = _register(hass, "ecoscooting")
    entry = _entry([DELIVERED_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(delivered_sample), entry)
    await coordinator._async_update_data()
    assert calls == []
    assert len(coordinator.delivered) == 1


async def test_parcel_without_a_carrier_code_stays(hass):
    calls = _register(hass, "gofo")
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(
        hass,
        _client(lambda code: _with_last_mile(in_transit_sample(code), None)),
        entry,
    )
    assert len(await coordinator._async_update_data()) == 1
    assert calls == []


async def test_nothing_is_handed_off_while_starting(hass):
    calls = _register(hass, "gofo")
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(_gofo), entry)
    hass.set_state(CoreState.starting)
    try:
        assert len(await coordinator._async_update_data()) == 1
    finally:
        hass.set_state(CoreState.running)
    assert calls == []


async def test_option_off_hands_nothing_and_forgets(hass):
    calls = _register(hass, "gofo")
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    client = _client(_gofo)
    coordinator = YunExpressCoordinator(hass, client, entry)
    await coordinator._async_update_data()
    assert ACTIVE_CODE in coordinator.hand_off.handed

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_HAND_OFF: False}
    )
    data = await coordinator._async_update_data()

    assert [p["barcode"] for p in data] == [ACTIVE_CODE]
    assert coordinator.hand_off.handed == {}
    assert len(calls) == 1


async def test_untracked_code_is_forgotten(hass):
    _register(hass, "gofo")
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(_gofo), entry)
    await coordinator._async_update_data()

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_PARCELS: []}
    )
    await coordinator._async_update_data()
    assert coordinator.hand_off.handed == {}


async def test_refusal_keeps_the_parcel_and_is_not_retried(hass, caplog):
    calls = _register(hass, "gofo", fail=True)
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(_gofo), entry)

    assert len(await coordinator._async_update_data()) == 1
    assert len(await coordinator._async_update_data()) == 1

    assert len(calls) == 1
    assert "did not accept tracking code" in caplog.text
    assert coordinator.hand_off.handed == {}


async def test_missing_carrier_raises_an_issue_until_it_is_set_up(hass):
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(_gofo), entry)
    registry = ir.async_get(hass)

    assert len(await coordinator._async_update_data()) == 1
    issue = registry.async_get_issue(DOMAIN, issue_id("gofo"))
    assert issue is not None
    assert issue.translation_placeholders["carrier"] == "GOFO"
    assert issue.learn_more_url.endswith("/carriers/#gofo")

    _register(hass, "gofo")
    assert await coordinator._async_update_data() == []
    assert registry.async_get_issue(DOMAIN, issue_id("gofo")) is None


async def test_carrier_without_issue_raises_none(hass):
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(
        hass,
        _client(
            lambda code: _with_last_mile(
                in_transit_sample(code), "https://tools.usps.com/go/x", "9200"
            )
        ),
        entry,
    )
    await coordinator._async_update_data()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id("usps")) is None


async def test_account_sibling_covers_the_carrier(hass):
    MockConfigEntry(domain="dhl_nl").add_to_hass(hass)
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(
        hass,
        _client(
            lambda code: _with_last_mile(
                in_transit_sample(code), "https://my.dhlparcel.nl/home/tracktrace/3S"
            )
        ),
        entry,
    )
    assert len(await coordinator._async_update_data()) == 1
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id("dhl")) is None


async def test_removing_the_entry_clears_store_and_issues(hass):
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(_gofo), entry)
    await coordinator._async_update_data()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id("gofo")) is not None
    coordinator.hand_off.handed["x"] = {"domain": "gofo", "code": "c", "since": "s"}
    await coordinator.hand_off._save()

    await async_remove_entry(hass, entry)

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id("gofo")) is None
    assert await HandOff(hass, entry).async_skipped({"x"}) == set()


async def test_hand_off_runs_once_home_assistant_has_started(hass, caplog):
    calls = _register(hass, "gofo")
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    hass.set_state(CoreState.starting)
    with patch(
        "custom_components.yunexpress.api.YunExpressApiClient.async_get_parcel",
        new=AsyncMock(side_effect=_gofo),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert calls == []
        hass.set_state(CoreState.running)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(calls) == 1
    assert hass.states.get("sensor.yunexpress_incoming_parcels").state == "0"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert "Unable to remove" not in caplog.text


async def test_turning_the_option_off_clears_the_issue(hass):
    entry = _entry([ACTIVE_CODE])
    entry.add_to_hass(hass)
    coordinator = YunExpressCoordinator(hass, _client(_gofo), entry)
    await coordinator._async_update_data()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id("gofo")) is not None

    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_HAND_OFF: False}
    )
    await coordinator._async_update_data()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id("gofo")) is None
