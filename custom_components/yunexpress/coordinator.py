"""Coordinator for the YunExpress parcel tracker integration.

Fetching and event firing only — the parcel mapping lives in :mod:`.parcels`.
That split is what lets the account-based variant swap this file out without
duplicating the mapping code.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import logging

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import YunExpressApiClient, YunExpressApiError, YunExpressRejectedError
from .const import (
    CONF_INCLUDE_HISTORY,
    CONF_PARCELS,
    CONF_TRACKING_CODE,
    DEFAULT_INCLUDE_HISTORY,
    DOMAIN,
    HOT_INTERVAL_MINUTES,
    HOT_LOOKAHEAD_HOURS,
    MID_INTERVAL_MINUTES,
    QUIET_WINDOW_END_HOUR,
    QUIET_WINDOW_START_HOUR,
    REQUEST_SPACING_SECONDS,
    STAGGER_MINUTES,
    ParcelStatus,
)
from .contents import ContentsStore
from .handoff import HandOff
from .parcels import (
    NEW_ISSUE_URL,
    apply_delivered_filter,
    normalize_parcel,
    sort_parcels_by_ts,
)

_LOGGER = logging.getLogger(__name__)

# Base for the 429 backoff when the carrier's response carries no
# ``Retry-After`` of its own: ``BACKOFF_BASE_SECONDS * 2**consecutive_429``,
# capped at ``BACKOFF_CAP_SECONDS``.
# Statuses that mean the portal is refusing this caller rather than this
# request, so the rest of the cycle's codes are pointless.
_STOPS_THE_POLL = frozenset({403, 405, 429})

BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 3600


def _stagger_minutes(entry_id: str) -> int:
    """Deterministic per-install offset, stable across restarts."""
    digest = hashlib.sha256(entry_id.encode()).hexdigest()
    return int(digest, 16) % STAGGER_MINUTES


def _in_quiet_window(moment: datetime) -> bool:
    """Whether ``moment`` (local time) falls in the no-polling window."""
    return QUIET_WINDOW_START_HOUR <= moment.hour < QUIET_WINDOW_END_HOUR


def _next_anchor(now: datetime) -> datetime:
    """Return the next of the two daily anchors (00:00 / 06:00 local)."""
    six_today = now.replace(
        hour=QUIET_WINDOW_END_HOUR, minute=0, second=0, microsecond=0
    )
    if now < six_today:
        return six_today
    return (now + timedelta(days=1)).replace(
        hour=QUIET_WINDOW_START_HOUR, minute=0, second=0, microsecond=0
    )


def _hottest_tier_minutes(active_parcels: list[dict], now: datetime) -> int | None:
    """Tier for the barcode-based model (Section 2.1).

    ``None`` means "stop polling entirely" — nothing is tracked, or every
    tracked parcel is already delivered (already filtered out of
    ``active_parcels`` by the caller).
    """
    if not active_parcels:
        return None

    for parcel in active_parcels:
        if parcel["status"] != ParcelStatus.OUT_FOR_DELIVERY:
            continue
        planned_from = parcel.get("planned_from")
        if not planned_from:
            return HOT_INTERVAL_MINUTES
        planned_dt = dt_util.parse_datetime(planned_from)
        if planned_dt is None:
            return HOT_INTERVAL_MINUTES
        if dt_util.as_utc(now) >= dt_util.as_utc(planned_dt) - timedelta(
            hours=HOT_LOOKAHEAD_HOURS
        ):
            return HOT_INTERVAL_MINUTES

    return MID_INTERVAL_MINUTES


# Home Assistant floors the loop time when it schedules a refresh, so a poll
# aimed exactly at an anchor can fire up to a second early, land just outside
# the quiet window and reschedule itself for the same anchor in a tight loop.
_ANCHOR_SLACK = timedelta(seconds=2)


def _next_update_interval(
    now: datetime, tier_minutes: int | None, entry_id: str
) -> timedelta | None:
    """Turn a tier into the coordinator's next ``update_interval``.

    ``None`` fully suspends scheduling (``DataUpdateCoordinator`` honours
    this natively). Otherwise, clamp the naive next-due time forward to the
    next anchor whenever it would land inside the quiet window — including
    when ``now`` itself is already inside it (an anchor poll computing its
    own follow-up).
    """
    if tier_minutes is None:
        return None

    if _in_quiet_window(now):
        return _next_anchor(now) - now + _ANCHOR_SLACK

    stagger = timedelta(minutes=_stagger_minutes(entry_id))
    candidate = now + timedelta(minutes=tier_minutes) + stagger
    if _in_quiet_window(candidate):
        return _next_anchor(now) - now + _ANCHOR_SLACK
    return candidate - now


class YunExpressCoordinator(DataUpdateCoordinator[list[dict]]):
    """Polls each tracked parcel and publishes the canonical parcel lists.

    This carrier has no account or parcel feed, so the tracked parcels are the
    tracking codes the user entered (stored in the entry options). Each is
    fetched individually and merged into one list; ``coordinator.data`` is the
    active (not-yet-delivered) parcels, ``self.delivered`` the rest.
    """

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        client: YunExpressApiClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            # Passing config_entry makes self.config_entry available on the
            # base class, which every helper below relies on.
            config_entry=entry,
            name=DOMAIN,
            # Recomputed at the end of every refresh (Section 2.1's tiering) —
            # start with the hot cadence so the very first poll, right after
            # setup, happens promptly regardless of what it finds.
            update_interval=timedelta(minutes=HOT_INTERVAL_MINUTES),
        )
        self._client = client
        self.contents_store = ContentsStore(hass, entry.entry_id)
        self.hand_off = HandOff(hass, entry)
        self.delivered: list[dict] = []
        # id(published parcel) -> the code it was requested with: the contents
        # store is keyed on that, and a response may carry another barcode or
        # none at all. Rebuilt every poll.
        self._parcel_codes: dict[int, str] = {}
        # id(published parcel) -> the contents the carrier itself reported,
        # kept so a re-apply can fall back to it once the user's text is gone.
        self._carrier_contents: dict[int, str | None] = {}
        # tracking_code -> last successful raw payload, so a transient fetch
        # failure or a not-found blip keeps the parcel visible instead of
        # dropping its sensor. Lives for the integration's lifetime (resets on
        # restart).
        self._raw_cache: dict[str, dict] = {}
        # Tracking codes confirmed delivered on a prior refresh — excluded
        # from the fetch this cycle since a delivered parcel's payload can
        # never change again. Keyed on the code the request was made with,
        # not the barcode (a never-scanned parcel has no barcode). Lives for
        # the integration's lifetime (resets on restart).
        self._delivered_codes: set[str] = set()
        # Consecutive 429 responses across all tracked parcels, for the
        # exponential backoff in Section 3. Reset to 0 on any success.
        self._consecutive_429 = 0
        # Last tier computed by _hottest_tier_minutes — surfaced in
        # diagnostics; ``None`` before the first refresh and whenever polling
        # is fully suspended (nothing tracked, or everything delivered).
        self._current_tier_minutes: int | None = None
        # barcode -> last seen ParcelStatus / (planned_from, planned_to).
        # ``None`` on the first refresh so events are suppressed for parcels
        # that already existed when the integration started — otherwise every
        # restart would flood users with "registered" notifications.
        self._known_state: dict[str, ParcelStatus] | None = None
        self._known_delivery_times: dict[str, tuple[str | None, str | None]] | None = (
            None
        )
        # Cached device id, attached to every fired event so device-trigger
        # automations can filter to this device.
        self._cached_device_id: str | None = None
        # Timestamp of the last successful poll (diagnostic sensor).
        self.last_success_time: datetime | None = None
        # Codes already reported as unknown to YunExpress, so the warning
        # fires once per code per session rather than on every poll.
        self._not_found_warned: set[str] = set()

    def _apply_contents(self, parcel: dict, code: object) -> dict:
        """Put the user's own contents text over the carrier's, when there is one."""
        user_value = self.contents_store.get(code)
        if user_value is not None:
            parcel["contents"] = user_value
        return parcel

    @callback
    def async_reapply_contents(self) -> None:
        """Re-read the contents store into the published parcels, without a poll.

        Publishes new dicts: Home Assistant's current states hold the old ones,
        so changing those in place would look like no change at all.
        """
        codes: dict[int, str] = {}
        carrier_contents: dict[int, str | None] = {}

        def reapplied(parcels: list[dict]) -> list[dict]:
            fresh = []
            for parcel in parcels:
                code = self._parcel_codes.get(id(parcel), parcel.get("barcode") or "")
                carrier_value = self._carrier_contents.get(id(parcel))
                copy = self._apply_contents({**parcel, "contents": carrier_value}, code)
                codes[id(copy)] = code
                carrier_contents[id(copy)] = carrier_value
                fresh.append(copy)
            return fresh

        self.data = reapplied(self.data or [])
        self.delivered = reapplied(self.delivered)
        self._parcel_codes = codes
        self._carrier_contents = carrier_contents
        self.async_update_listeners()

    @property
    def current_tier_minutes(self) -> int | None:
        """Tier minutes computed on the last refresh (diagnostics only)."""
        return self._current_tier_minutes

    @property
    def delivered_codes(self) -> set[str]:
        """Tracking codes currently skipped from the fetch (diagnostics only)."""
        return self._delivered_codes

    def _device_id(self) -> str | None:
        """Resolve (and cache) this entry's device id for event payloads."""
        if self._cached_device_id is not None:
            return self._cached_device_id
        registry = dr.async_get(self.hass)
        device = next(
            iter(
                dr.async_entries_for_config_entry(registry, self.config_entry.entry_id)
            ),
            None,
        )
        if device is not None:
            self._cached_device_id = device.id
        return self._cached_device_id

    def _warn_not_found(self, code: str) -> None:
        """Say once that YunExpress has no record of a tracked code.

        A ``YT`` number is not proof of a YunExpress parcel — other networks
        issue the same shape — so a code that stays unknown may simply belong
        to another carrier.
        """
        if code in self._not_found_warned:
            return
        self._not_found_warned.add(code)
        # The code stays in this line because the user needs to know which
        # parcel it is about, but it is deliberately not asked for in the
        # report: this endpoint answers for order numbers too, so a code in a
        # public issue is a working handle on someone's parcel.
        _LOGGER.warning(
            "YunExpress has no record of %s yet. A brand-new parcel can take a "
            "day to appear; if it never does, the code likely belongs to "
            "another carrier that uses the same number format. If you are sure "
            "it is a YunExpress parcel, report how it was bought and shipped "
            "(not the code itself): %s",
            code,
            NEW_ISSUE_URL,
        )

    def _tracked(self) -> list[str]:
        """Return the configured tracking codes."""
        return [
            item[CONF_TRACKING_CODE]
            for item in self.config_entry.options.get(CONF_PARCELS, [])
            if item.get(CONF_TRACKING_CODE)
        ]

    @property
    def _include_history(self) -> bool:
        """Whether the opt-in per-parcel history option is enabled."""
        return bool(
            self.config_entry.options.get(CONF_INCLUDE_HISTORY, DEFAULT_INCLUDE_HISTORY)
        )

    async def _async_update_data(self) -> list[dict]:
        try:
            return await self._async_poll()
        except Exception:
            # The base class keeps the last interval after a failure, which
            # after an overnight poll is the whole quiet window.
            now = dt_util.now()
            tier = _hottest_tier_minutes(self.data or [], now)
            self.update_interval = _next_update_interval(
                now,
                tier if tier is not None else MID_INTERVAL_MINUTES,
                self.config_entry.entry_id,
            )
            raise

    async def _async_poll(self) -> list[dict]:
        """Fetch every tracked parcel and split into active vs delivered."""
        # A handed-off code is the local carrier's parcel now: neither fetched
        # nor shown here.
        handed = await self.hand_off.async_skipped(set(self._tracked()))
        codes = [code for code in self._tracked() if code not in handed]

        # Drop cache entries for parcels the user no longer follows, so the
        # cache stays bounded.
        tracked_codes = set(codes)
        self._raw_cache = {
            code: raw for code, raw in self._raw_cache.items() if code in tracked_codes
        }
        self._delivered_codes &= tracked_codes

        # A delivered parcel's payload can never change again, so it is
        # dropped from the fetch — not from ``codes``/the options list, which
        # stays untouched until the user removes it by hand.
        codes_to_fetch = [code for code in codes if code not in self._delivered_codes]

        # Spaced out rather than gathered: leaving together is the burst this
        # portal refuses on, and a cycle may take longer instead.
        results: list[tuple[str, dict | Exception | None]] = []
        for code in codes_to_fetch:
            if results:
                await asyncio.sleep(REQUEST_SPACING_SECONDS)
            try:
                results.append((code, await self._client.async_get_parcel(code)))
            except Exception as err:  # noqa: BLE001 - re-raised per result below
                results.append((code, err))
                if isinstance(err, YunExpressRejectedError) or (
                    isinstance(err, YunExpressApiError)
                    and err.status_code in _STOPS_THE_POLL
                ):
                    # These answer for every code alike, so the codes left would
                    # only add refused requests to a portal that said no. A 405
                    # has already survived the client's one retry with a fresh
                    # cookie, so it means the caller is blocked, not that this
                    # code's request was malformed.
                    break

        raws_by_code: dict[str, dict] = {}
        errors = 0
        retry_afters: list[float] = []
        saw_429 = False
        if any(isinstance(result, YunExpressRejectedError) for _, result in results):
            # One request recipe serves every code, so this is never one
            # parcel's problem — fail the whole poll and keep the cached data.
            raise UpdateFailed("YunExpress rejected the tracking request")

        for code, result in results:
            if isinstance(result, BaseException):
                if not isinstance(result, (YunExpressApiError, aiohttp.ClientError)):
                    raise result
                errors += 1
                if isinstance(result, YunExpressApiError) and result.status_code == 429:
                    saw_429 = True
                    if result.retry_after is not None:
                        retry_afters.append(result.retry_after)
                _LOGGER.warning("YunExpress fetch failed for %s: %s", code, result)
                cached = self._raw_cache.get(code)
                if cached is not None:
                    raws_by_code[code] = cached
                continue

            if result is None:
                # Unknown code, or not scanned yet. Keep prior data if we have
                # it, otherwise show a pending placeholder so the user still
                # sees the parcel they asked us to track.
                cached = self._raw_cache.get(code)
                if cached is None:
                    self._warn_not_found(code)
                raws_by_code[code] = cached or {"Id": code}
                continue

            # The response's own tracking number can be missing on edge
            # payloads; fall back to the code we asked for so the sensor keeps
            # its key.
            result.setdefault("Id", code)
            self._raw_cache[code] = result
            raws_by_code[code] = result

        # Codes skipped from the fetch above (already confirmed delivered) —
        # re-add their cached payload so the delivered sensor keeps its data
        # until the retention filter drops it.
        for code in self._delivered_codes:
            cached = self._raw_cache.get(code)
            if cached is not None:
                raws_by_code[code] = cached

        if saw_429:
            # A 429 anywhere in this batch means the whole poll backs off —
            # one hot parcel's cadence must not keep hammering an endpoint
            # that just asked everyone to slow down.
            self._consecutive_429 += 1
            retry_after = (
                max(retry_afters)
                if retry_afters
                else min(
                    BACKOFF_BASE_SECONDS * 2**self._consecutive_429,
                    BACKOFF_CAP_SECONDS,
                )
            )
            raise UpdateFailed("YunExpress rate-limited (429)", retry_after=retry_after)
        self._consecutive_429 = 0

        # Over the codes actually attempted, which is fewer than the tracked
        # set only when the loop broke early — and both break conditions raise
        # above, before this is read.
        if results and errors == len(results) and not raws_by_code:
            raise UpdateFailed("YunExpress unreachable for all tracked parcels")

        # A parcel that has never been fetched successfully still needs its
        # place in the data: without it the sensor is dropped from the registry
        # and polling can stop before the parcel is ever retried.
        never_fetched = {code for code in codes_to_fetch if code not in raws_by_code}
        for code in never_fetched:
            raws_by_code[code] = {"Id": code}

        include_history = self._include_history
        normalized = [
            (code, normalize_parcel(raw, include_history=include_history))
            for code, raw in raws_by_code.items()
        ]
        # Taken before the user's text goes on top, so clearing it later can
        # restore what the carrier said.
        self._carrier_contents = {
            id(parcel): parcel.get("contents") for _, parcel in normalized
        }
        entries = [
            (code, self._apply_contents(parcel, code)) for code, parcel in normalized
        ]
        self._parcel_codes = {id(parcel): code for code, parcel in entries}
        handed_now = await self.hand_off.async_process(entries)
        entries = [(code, parcel) for code, parcel in entries if code not in handed_now]

        # This endpoint answers for shop order numbers as well as waybills, so
        # a user can track two codes that turn out to be one parcel. Both would
        # publish under the same barcode, and Home Assistant drops entities
        # whose unique_id collides — so only one is published, preferring the
        # code that is the parcel's own number. The skip-list below is still
        # built from every code, or the unpublished one would be refetched for
        # ever.
        published: dict[str, dict] = {}
        for code, parcel in entries:
            barcode = parcel["barcode"]
            if barcode not in published or code == barcode:
                published[barcode] = parcel
        parcels = list(published.values())

        active = [parcel for parcel in parcels if not parcel["delivered"]]
        delivered = [parcel for parcel in parcels if parcel["delivered"]]
        # Rebuilt fresh from this cycle's data — a code whose payload just
        # flipped to delivered is skipped starting next cycle; one that
        # somehow un-delivers (should not happen, but the fetch list must
        # never permanently drop a code) rejoins it automatically.
        self._delivered_codes = {
            code for code, parcel in entries if parcel["delivered"]
        }

        delivered_sorted = sort_parcels_by_ts(
            delivered, "delivered_at", descending=True
        )
        self.delivered = apply_delivered_filter(delivered_sorted, self.config_entry)
        normalized_active = sort_parcels_by_ts(active, "planned_from")

        # Events and remembered state cover every parcel; the retention option
        # only limits what the delivered sensor shows. A never-fetched parcel
        # stays out: its placeholder status is not the carrier's, and the first
        # real one would otherwise fire as a change or a delivery. One already
        # known keeps its remembered state.
        tracked = [
            parcel
            for parcel in normalized_active + delivered_sorted
            if self._parcel_codes[id(parcel)] not in never_fetched
            or parcel["barcode"] in (self._known_state or {})
        ]
        self._fire_change_events(tracked)
        self._known_state = {
            parcel["barcode"]: parcel["status"]
            for parcel in tracked
            if parcel.get("barcode")
        }
        self._known_delivery_times = {
            parcel["barcode"]: (parcel.get("planned_from"), parcel.get("planned_to"))
            for parcel in tracked
            if parcel.get("barcode")
        }

        # Only stamp the diagnostic timestamp when at least one fetch actually
        # succeeded (or nothing needed fetching) — a poll served entirely from
        # cache must not present itself as a successful update.
        if not codes_to_fetch or errors < len(codes_to_fetch):
            self.last_success_time = datetime.now(UTC)

        now = dt_util.now()
        self._current_tier_minutes = _hottest_tier_minutes(normalized_active, now)
        self.update_interval = _next_update_interval(
            now, self._current_tier_minutes, self.config_entry.entry_id
        )
        return normalized_active

    def _fire_change_events(self, parcels: list[dict]) -> None:
        """Fire registered / status-changed / delivered / delivery-time events.

        Silent on the very first refresh — we cannot know which parcels are
        genuinely new versus already present before HA started.

        The event contract, identical across the suite:

        * every payload is the full normalised parcel plus ``device_id``;
        * the hop **to** ``delivered`` fires only ``_parcel_delivered``, never
          also ``_parcel_status_changed``;
        * a barcode first seen already-delivered fires nothing;
        * ``registered`` only fires for a new, not-yet-delivered barcode;
        * an ETA going ``value → null`` is intentionally silent — the carrier
          just lost the window, which is not worth waking someone up for.
        """
        if self._known_state is None:
            return

        known_times = self._known_delivery_times or {}
        device_id = self._device_id()

        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode:
                continue
            new_status = parcel["status"]
            if barcode not in self._known_state:
                if new_status != ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_registered",
                        {**parcel, "device_id": device_id},
                    )
                continue

            if self._known_state[barcode] != new_status:
                if new_status == ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_delivered",
                        {**parcel, "device_id": device_id},
                    )
                else:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_status_changed",
                        {
                            **parcel,
                            "device_id": device_id,
                            "old_status": self._known_state[barcode],
                            "new_status": new_status,
                        },
                    )

            old_from, old_to = known_times.get(barcode, (None, None))
            new_from = parcel.get("planned_from")
            new_to = parcel.get("planned_to")
            from_changed = new_from is not None and new_from != old_from
            to_changed = new_to is not None and new_to != old_to
            if from_changed or to_changed:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_parcel_delivery_time_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_planned_from": old_from,
                        "new_planned_from": new_from,
                        "old_planned_to": old_to,
                        "new_planned_to": new_to,
                    },
                )
