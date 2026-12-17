"""YunExpress public tracking client.

Contract the coordinator relies on:

* ``async_get_parcel`` returns the raw per-parcel dict on success,
* returns ``None`` when YunExpress has no record of the code (also what a
  not-yet-scanned parcel gets — a normal state, never an error),
* raises :class:`YunExpressRejectedError` when the portal rejects the request
  itself, which affects every tracked code at once,
* raises :class:`YunExpressApiError` for anything else, with ``status_code``
  set on a non-2xx response and ``retry_after`` from a 429's ``Retry-After``,
* lets ``aiohttp.ClientError`` propagate untouched.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from typing import Any

import aiohttp

from .const import PORTAL_ORIGIN, TRACKING_API_URL

_LOGGER = logging.getLogger(__name__)

_SIGNING_KEY = b"f3c42837e3b46431ddf5d7db7d67017d"

_WAF_COOKIE = "acw_tc"
_WAF_COOKIE_DOMAIN = "services.yuntrack.com"
# The WAF hands out the cookie for 30 minutes; renew a little early so a poll
# never races the expiry.
_DEFAULT_COOKIE_TTL = 1800
_COOKIE_RENEW_MARGIN = 60

_REQUEST_REJECTED = "1010"


class YunExpressApiError(Exception):
    """Raised when a YunExpress API call returns an unexpected response."""

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Store the status code and the ``Retry-After`` header, if any."""
        super().__init__(f"YunExpress API request failed: {detail}")
        self.detail = detail
        self.status_code = status_code
        self.retry_after = retry_after


class YunExpressRejectedError(YunExpressApiError):
    """The portal rejected the request itself, for every code alike."""


def _timestamp() -> str:
    # Whole seconds with a literal "123" appended: the portal signs and checks
    # this exact millisecond-shaped string, not real milliseconds.
    return f"{int(time.time())}123"


def sign(timestamp: str, tracking_code: str) -> str:
    """Return the request signature for one tracking code."""
    number_list = json.dumps([tracking_code], separators=(",", ":"), ensure_ascii=False)
    message = f"Timestamp={timestamp}&NumberList={number_list}"
    return hmac.new(_SIGNING_KEY, message.encode(), hashlib.sha256).hexdigest()


def _is_hollow(item: dict[str, Any]) -> bool:
    """Return True for the placeholder result an unknown code gets."""
    info = item.get("TrackInfo")
    if not isinstance(info, dict):
        return True
    if info.get("TrackEventDetails"):
        return False
    last = info.get("LastTrackEvent")
    return not (isinstance(last, dict) and last.get("ProcessContent"))


class YunExpressApiClient:
    """Client for the Yuntrack portal's tracking route.

    Two round trips: a preflight that earns the WAF cookie (cached for its
    lifetime and shared by every code), then a signed POST per code. One code
    per request is a deliberate choice, not a limit of the route; what the
    caller must not do is fire them all at once.
    """

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialise the client with an aiohttp session."""
        self._session = session
        self._cookie: str | None = None
        self._cookie_expires = 0.0
        self._cookie_lock = asyncio.Lock()

    async def _async_waf_cookie(self, *, renew: bool = False) -> str:
        async with self._cookie_lock:
            if (
                not renew
                and self._cookie is not None
                and time.monotonic() < self._cookie_expires
            ):
                return self._cookie
            # Home Assistant's session is shared and keeps a cookie jar, so
            # aiohttp would attach the previous acw_tc to this preflight. The
            # WAF only issues one to a request that arrives without it, and
            # answers a request that already has one with no Set-Cookie at
            # all — leaving nothing to renew from once the first has expired.
            self._session.cookie_jar.clear_domain(_WAF_COOKIE_DOMAIN)
            # The preflight itself answers 405; only its Set-Cookie matters.
            async with self._session.options(
                TRACKING_API_URL, headers={"Origin": PORTAL_ORIGIN}
            ) as response:
                morsel = response.cookies.get(_WAF_COOKIE)
            if morsel is None or not morsel.value:
                raise YunExpressApiError(
                    "no WAF cookie on the preflight", status_code=response.status
                )
            try:
                ttl = (
                    int(morsel["max-age"]) if morsel["max-age"] else _DEFAULT_COOKIE_TTL
                )
            except ValueError:
                ttl = _DEFAULT_COOKIE_TTL
            self._cookie = morsel.value
            self._cookie_expires = time.monotonic() + max(ttl - _COOKIE_RENEW_MARGIN, 0)
            return self._cookie

    async def _async_post(
        self, tracking_code: str, cookie: str
    ) -> tuple[int, Any, str | None]:
        timestamp = _timestamp()
        body = {
            "NumberList": [tracking_code],
            "CaptchaVerification": "",
            "Year": 0,
            "Timestamp": int(timestamp),
            "Signature": sign(timestamp, tracking_code),
        }
        headers = {
            "Origin": PORTAL_ORIGIN,
            "Referer": f"{PORTAL_ORIGIN}/",
            "Cookie": f"{_WAF_COOKIE}={cookie}",
        }
        async with self._session.post(
            TRACKING_API_URL, json=body, headers=headers
        ) as response:
            status = response.status
            retry_after_header = response.headers.get("Retry-After")
            if status in (200, 400):
                try:
                    # content_type=None: never trust the header to decide.
                    payload = await response.json(content_type=None)
                except ValueError as err:
                    raise YunExpressApiError(
                        f"unparseable body ({err})", status_code=status
                    ) from err
            else:
                payload = None
        return status, payload, retry_after_header

    async def async_get_parcel(self, tracking_code: str) -> dict[str, Any] | None:
        """Fetch one parcel's tracking details, or ``None`` when unknown."""
        cookie = await self._async_waf_cookie()
        status, payload, retry_after_header = await self._async_post(
            tracking_code, cookie
        )
        if status == 405:
            # The WAF refused the cookie (expired early, or rotated): earn a
            # fresh one and try exactly once more.
            cookie = await self._async_waf_cookie(renew=True)
            status, payload, retry_after_header = await self._async_post(
                tracking_code, cookie
            )

        if status == 429:
            try:
                retry_after = float(retry_after_header) if retry_after_header else None
            except ValueError:
                retry_after = None  # an HTTP-date; the coordinator backs off itself
            raise YunExpressApiError(
                "HTTP 429", status_code=429, retry_after=retry_after
            )
        if status == 405:
            raise YunExpressApiError("blocked by the WAF (HTTP 405)", status_code=405)
        if status == 400 and isinstance(payload, dict):
            code = str(payload.get("Code") or "")
            if code == _REQUEST_REJECTED:
                raise YunExpressRejectedError(
                    "request rejected (code 1010)", status_code=400
                )
            raise YunExpressApiError(f"rejected (code {code or '?'})", status_code=400)
        if status != 200:
            raise YunExpressApiError(f"HTTP {status}", status_code=status)
        if not isinstance(payload, dict):
            raise YunExpressApiError("unexpected body (not a JSON object)")

        results = payload.get("ResultList")
        if not isinstance(results, list):
            raise YunExpressApiError("unexpected body (no ResultList)")
        for item in results:
            if isinstance(item, dict) and not _is_hollow(item):
                return item
        return None
