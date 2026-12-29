"""Canonical parcel shape, status mapping and list helpers.

Everything in this module is a **pure function** — no I/O, no Home Assistant
objects beyond the config entry's options. That is deliberate: it keeps the
carrier-specific mapping (which you rewrite per carrier) apart from the
coordinator (which is nearly identical everywhere), and it makes the mapping
trivially unit-testable without spinning up HA.

The status comes from two places. YunExpress's own numeric code settles a
delivery and a return, whatever the local carrier wrote. In between it is too
coarse (a parcel waiting at a pickup point and one on a plane share a code), so
there the English sentence of the newest event refines it, matched exactly
(case- and whitespace-insensitive) against :data:`_STATUS_MAP`.

Event times carry no offset and no single zone fits them (one timeline spans
the origin and the destination country), so they are read in Home Assistant's
default zone and published as ISO strings with that offset, in the order the
carrier sends them.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from html.parser import HTMLParser
import logging
import re
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    HISTORY_MAX_EVENTS,
    TRACKING_URL,
    ParcelStatus,
)

_LOGGER = logging.getLogger(__name__)

# Where users report a status we do not map yet. Rewritten by the bootstrap
# script; it must point at the carrier's own repo so the log line is
# copy-pasteable straight into a new issue.
#
# The ``?template=`` parameter matters: without it the link opens a blank form,
# and the report comes back missing the version and the log line we need.
NEW_ISSUE_URL = (
    "https://github.com/ha-parcel-integrations/ha-yunexpress/issues/new"
    "?template=unrecognised_status.yml"
)

_CODE_DELIVERED = 50
_CODE_RETURNED = 90
_TRANSIT_CODES = frozenset({20, 30})
# Also set during a routine customs inspection, so an alert is only a problem
# when the newest sentence does not say otherwise.
_ALERT_CODES = frozenset({40, 60, 70, 100})
_CODE_FALLBACK: dict[int, ParcelStatus] = {
    10: ParcelStatus.REGISTERED,
    **dict.fromkeys(_TRANSIT_CODES, ParcelStatus.IN_TRANSIT),
    **dict.fromkeys(_ALERT_CODES, ParcelStatus.PROBLEM),
}
_KNOWN_CODES = frozenset({_CODE_DELIVERED, _CODE_RETURNED, *_CODE_FALLBACK})
_STAGE_OUT_FOR_DELIVERY = "out for delivery"

# Sentences that point two ways ("POD available", "Loaded on Vehicle", "ORDER
# EXCEPTION RELEASED") are left out on purpose: the fallback beats a guess.
#
# Keys are normalised with :func:`_wording_key`. Exact sentences only, never
# substrings: "Delivered to local carrier" and "accepted by delivery carrier"
# are hand-overs between networks, not deliveries.
_STATUS_MAP: dict[str, ParcelStatus] = {
    "shipment information received": ParcelStatus.REGISTERED,
    "shipment picked up": ParcelStatus.IN_TRANSIT,
    "arrived at origin facility": ParcelStatus.IN_TRANSIT,
    "arrived at sort facility": ParcelStatus.IN_TRANSIT,
    "departed from sort facility": ParcelStatus.IN_TRANSIT,
    "departed from facility": ParcelStatus.IN_TRANSIT,
    "shipment is in transit to next facility": ParcelStatus.IN_TRANSIT,
    "shipment is ready for outbound": ParcelStatus.IN_TRANSIT,
    "arrived at the origin international airport": ParcelStatus.IN_TRANSIT,
    "international flight has departed": ParcelStatus.IN_TRANSIT,
    "international flight has arrived": ParcelStatus.IN_TRANSIT,
    # Customs is a normal leg of every cross-border parcel, not a problem.
    # "Clearence" is the carrier's own spelling.
    "clearence processing completed - export": ParcelStatus.IN_TRANSIT,
    "start customs clearence": ParcelStatus.IN_TRANSIT,
    "in clearance processing - import": ParcelStatus.IN_TRANSIT,
    "clearance processing completed - import": ParcelStatus.IN_TRANSIT,
    "in transit to destination": ParcelStatus.IN_TRANSIT,
    "in transit": ParcelStatus.IN_TRANSIT,
    "delivered to local carrier": ParcelStatus.IN_TRANSIT,
    "last mile carrier picked up": ParcelStatus.IN_TRANSIT,
    "your shipment has arrived at sorting center": ParcelStatus.IN_TRANSIT,
    "your shipment has been processed at sorting center and ready for shipping": (
        ParcelStatus.IN_TRANSIT
    ),
    "your shipment has been accepted by delivery carrier": ParcelStatus.IN_TRANSIT,
    "your shipment has arrived at last mile station": ParcelStatus.IN_TRANSIT,
    "your shipment is out for delivery": ParcelStatus.OUT_FOR_DELIVERY,
    "available for pickup": ParcelStatus.AT_PICKUP_POINT,
    "your shipment has been delivered successfully": ParcelStatus.DELIVERED,
    "delivered": ParcelStatus.DELIVERED,
    # --- Wording confirmed live 2026-11-10 across the maintainer's parcels.
    # Each last-mile partner relays its own sentences, so these are grouped by
    # the chain they came from rather than by status.
    #
    # Pre-pickup.
    "order information received. we're expecting your parcel to arrive with us": (
        ParcelStatus.REGISTERED
    ),
    "shipment not yet received or processed": ParcelStatus.REGISTERED,
    "shipping label created": ParcelStatus.REGISTERED,
    "shipping label created - osm awaiting item": ParcelStatus.REGISTERED,
    # Origin, line-haul and customs.
    "collected at cargo terminal": ParcelStatus.IN_TRANSIT,
    "arrived at the warehouse of customs broker": ParcelStatus.IN_TRANSIT,
    "customs inspection - import": ParcelStatus.IN_TRANSIT,
    "the country of origin commences customs declaration": ParcelStatus.IN_TRANSIT,
    "arrived at sorting center": ParcelStatus.IN_TRANSIT,
    "package departed from sorting center": ParcelStatus.IN_TRANSIT,
    "the package left sorting center": ParcelStatus.IN_TRANSIT,
    "processed at the sorting center": ParcelStatus.IN_TRANSIT,
    "departure from the international sorting center": ParcelStatus.IN_TRANSIT,
    "arrived at inbound gateway": ParcelStatus.IN_TRANSIT,
    "sorted_at_destination_hub": ParcelStatus.IN_TRANSIT,
    "departed from airport": ParcelStatus.IN_TRANSIT,
    "arrival at export hub": ParcelStatus.IN_TRANSIT,
    "departure to country of destination": ParcelStatus.IN_TRANSIT,
    "parcel is handled": ParcelStatus.IN_TRANSIT,
    "in transit to next facility": ParcelStatus.IN_TRANSIT,
    "at parcel delivery centre": ParcelStatus.IN_TRANSIT,
    "arrived in your region": ParcelStatus.IN_TRANSIT,
    "arrive transithub": ParcelStatus.IN_TRANSIT,
    "order sorted": ParcelStatus.IN_TRANSIT,
    "outbound scanned": ParcelStatus.IN_TRANSIT,
    "arrive at the warehouse": ParcelStatus.IN_TRANSIT,
    # Hand-overs between networks. "Delivered to the postal operator" is the
    # same trap as "delivered to local carrier": the recipient has nothing yet.
    (
        "your shipment has been delivered to the postal operator of the country "
        "of destination and will be delivered in the coming days"
    ): ParcelStatus.IN_TRANSIT,
    "handed over to the courier": ParcelStatus.IN_TRANSIT,
    "entered into handheld device of the courier": ParcelStatus.IN_TRANSIT,
    "loaded to movement / tour vehicle": ParcelStatus.IN_TRANSIT,
    "shipment in transit to dhl": ParcelStatus.IN_TRANSIT,
    # OSM chain.
    "arrived at osm facility": ParcelStatus.IN_TRANSIT,
    "departed osm facility": ParcelStatus.IN_TRANSIT,
    "package accepted at courier partner": ParcelStatus.IN_TRANSIT,
    "package processed by courier partner": ParcelStatus.IN_TRANSIT,
    "package left courier partner and is on its way": ParcelStatus.IN_TRANSIT,
    "package arrived at courier partner": ParcelStatus.IN_TRANSIT,
    "the shipment has been processed in the parcel center of origin": (
        ParcelStatus.IN_TRANSIT
    ),
    "the shipment has been processed in the destination parcel center": (
        ParcelStatus.IN_TRANSIT
    ),
    # Poste Italiane chain.
    "first parcel scan along poste italiane's logistic network": (
        ParcelStatus.IN_TRANSIT
    ),
    "in transit along poste italiane's logistic network": ParcelStatus.IN_TRANSIT,
    # GOFO chain.
    "arrived at gofo regional destination facility": ParcelStatus.IN_TRANSIT,
    "arrived at gofo regional hub": ParcelStatus.IN_TRANSIT,
    "departed gofo regional hub": ParcelStatus.IN_TRANSIT,
    "arrived at gofo delivery station": ParcelStatus.IN_TRANSIT,
    "departed gofo delivery station": ParcelStatus.IN_TRANSIT,
    # A pickup-point redirect is a change of destination, not an arrival.
    "we deliver your shipment at a dhl servicepoint": ParcelStatus.IN_TRANSIT,
    "request by the recipient for delivery at dhl servicepoint": (
        ParcelStatus.IN_TRANSIT
    ),
    "delivery instruction changed to delivery at dhl servicepoint": (
        ParcelStatus.IN_TRANSIT
    ),
    "delivery planned at the cityhub": ParcelStatus.IN_TRANSIT,
    # On the van.
    "courier is out for delivery": ParcelStatus.OUT_FOR_DELIVERY,
    "the driver is out for delivery": ParcelStatus.OUT_FOR_DELIVERY,
    "out for delivery": ParcelStatus.OUT_FOR_DELIVERY,
    "package out for delivery": ParcelStatus.OUT_FOR_DELIVERY,
    "out for delivery with the courier": ParcelStatus.OUT_FOR_DELIVERY,
    "delivery planned in the route of the courier": ParcelStatus.OUT_FOR_DELIVERY,
    # Waiting for the recipient to collect.
    "your package is ready to be picked up": ParcelStatus.AT_PICKUP_POINT,
    "delivering, wait for consignee pick up": ParcelStatus.AT_PICKUP_POINT,
    # Handed over.
    "package delivered": ParcelStatus.DELIVERED,
    "the shipment has been successfully delivered": ParcelStatus.DELIVERED,
    "delivered by post man": ParcelStatus.DELIVERED,
    "collected at dhl servicepoint by the recipient": ParcelStatus.DELIVERED,
    # Exceptions.
    "new delivery attempt on the next delivery day": ParcelStatus.PROBLEM,
    "delivery exception": ParcelStatus.PROBLEM,
    "sender goods issue": ParcelStatus.PROBLEM,
}

# Checked only after :data:`_STATUS_MAP` misses. One partner appends its own
# per-country contact details to the delivery sentence, so the stable leading
# phrase is all there is to match on. Each prefix names the **method** of
# delivery; a bare "delivered" prefix would wrongly swallow the hand-over
# sentences ("delivered to local carrier", "delivered to the postal operator").
_DELIVERED_PREFIXES: tuple[str, ...] = (
    "delivered by mailbox",
    "delivered by person sign",
    "delivered, front desk/reception",
    "delivered, door/yard",
)


def _wording_key(text: str | None) -> str:
    """Normalise an event sentence for :data:`_STATUS_MAP` lookups.

    Partners end some sentences with a full stop and some without, and type
    the possessive apostrophe both ways, so neither distinction may split one
    wording into two map entries.
    """
    collapsed = " ".join(str(text or "").split()).casefold()
    return collapsed.replace("’", "'").rstrip(".!")


def _mask_digits(text: str) -> str:
    """Hide digit runs so a partner's phone number never reaches a log/issue.

    Last-mile partners relay their own contact details inside the event
    sentence; masking every digit run (suite convention) keeps
    those out of a warning a user pastes into a public issue, and stops a
    moving reference number from making the same warning repeat.
    """
    return re.sub(r"\d+", "#", text)


# Status codes and wordings already logged, so each one is logged only once per
# HA session instead of on every poll. Wordings are keyed on the masked text, so
# two sentences differing only in a phone/reference number log once.
_unmapped_statuses_logged: set[str] = set()


def _log_unmapped_wording(wording: str) -> None:
    """Log an unmapped sentence once, quietly: the status code covers for it."""
    masked = _mask_digits(wording)
    if masked in _unmapped_statuses_logged:
        return
    _unmapped_statuses_logged.add(masked)
    _LOGGER.debug("YunExpress step without a mapping: %s", masked)


def _warn_unknown_code(code: int | None, wording: str) -> None:
    """Log an unknown status code once, with a copy-paste issue link."""
    key = f"code:{code}"
    if key in _unmapped_statuses_logged:
        return
    _unmapped_statuses_logged.add(key)
    _LOGGER.warning(
        "Unrecognised YunExpress status — help us map it. "
        "Open an issue and paste this line: %s\n"
        "  status=%s (%s)",
        NEW_ISSUE_URL,
        code,
        _mask_digits(wording),
    )


def _lookup(code: str | None) -> ParcelStatus | None:
    """Resolve one sentence to a status, or ``None`` when unrecognised.

    The single place the two matching rules live, so the parcel status, each
    history row and the fallback below can never disagree about a sentence.
    """
    key = _wording_key(code)
    mapped = _STATUS_MAP.get(key)
    if mapped is not None:
        return mapped
    if key.startswith(_DELIVERED_PREFIXES):
        return ParcelStatus.DELIVERED
    return None


def map_parcel_status(code: str | None) -> ParcelStatus:
    """Map an event sentence to a canonical :class:`ParcelStatus`.

    ``None`` (a not-yet-scanned parcel) reports ``unknown`` silently; an
    unrecognised sentence reports ``unknown`` and is logged at debug level.
    """
    if not code:
        return ParcelStatus.UNKNOWN
    mapped = _lookup(code)
    if mapped is not None:
        return mapped
    _log_unmapped_wording(code)
    return ParcelStatus.UNKNOWN


def map_event_status(code: str | None) -> ParcelStatus | None:
    """Map a history entry's sentence to a canonical status, or ``None``.

    Unmapped codes keep ``status: null`` on the history entry (rather than
    ``unknown``, so a consumer can tell "no mapping" from "mapped to unknown")
    and are logged at debug level.
    """
    if not code:
        return None
    mapped = _lookup(code)
    if mapped is not None:
        return mapped
    _log_unmapped_wording(code)
    return None


def parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO 8601 string to an aware datetime, or ``None`` on failure.

    Naive values are treated as UTC so a list always sorts without crashing on
    a mixed set.
    """
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _stamp(value: Any) -> str | None:
    """Return a carrier time as ISO with an offset, read in HA's default zone."""
    moment = _moment(value, dt_util.get_default_time_zone()) if value else None
    return moment[0].isoformat() if moment else None


def build_history(
    events: list | None, *, max_events: int = HISTORY_MAX_EVENTS
) -> list[dict]:
    """Build the canonical ``history`` list from ``TrackEventDetails``.

    Each entry is ``{timestamp, status, raw_status}``, top-level so it survives
    the aggregator's ``strip_raw()``. Kept in the order received (oldest
    first): the clocks of the steps differ, so the carrier's own order is the
    trustworthy one. Capped to the most recent ``max_events``.
    """
    entries = [
        {
            "timestamp": stamp,
            "status": map_event_status(event.get("ProcessContent")),
            "raw_status": event.get("ProcessContent") or None,
        }
        for event in events or []
        if isinstance(event, dict)
        and (stamp := _stamp(event.get("CreatedOn"))) is not None
    ]
    return entries[-max_events:]


def tracking_url(tracking_code: str | None) -> str | None:
    """Construct the consumer tracking deep-link for a parcel."""
    if not tracking_code:
        return None
    return TRACKING_URL.format(tracking_code=tracking_code)


class _NotesParser(HTMLParser):
    """Collect paragraph texts and link targets from ``AdditionalNotes``."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: list[str] = []
        self.links: list[str] = []
        self._current: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href.startswith(("https://", "http://")):
                self.links.append(href)
        elif tag in ("p", "br", "div"):
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in ("p", "div"):
            self._flush()

    def handle_data(self, data: str) -> None:
        self._current.append(data)

    def _flush(self) -> None:
        text = " ".join("".join(self._current).split())
        if text:
            self.texts.append(text)
        self._current = []

    def close(self) -> None:
        super().close()
        self._flush()


_notes_warned: set[str] = set()


def _warn_notes_once(key: str, message: str) -> None:
    if key in _notes_warned:
        return
    _notes_warned.add(key)
    _LOGGER.warning(
        "YunExpress sent a shape we have not seen yet — help us confirm it. "
        "Open an issue and paste this line: %s\n  %s",
        NEW_ISSUE_URL,
        message,
    )


def parse_last_mile(notes: Any) -> dict[str, str | None] | None:
    """Return the last-mile partner's name and link from ``AdditionalNotes``.

    The field is an HTML fragment; only its text and link targets are kept,
    the markup itself never leaves this function.
    """
    if not isinstance(notes, str) or not notes.strip():
        return None
    parser = _NotesParser()
    parser.feed(notes)
    parser.close()
    name = None
    for text in parser.texts:
        label, sep, value = text.partition(":")
        if sep and _wording_key(label) == "last mile" and value.strip():
            name = value.strip()
            break
    url = parser.links[0] if parser.links else None
    if name is None and url is None:
        if parser.texts:
            # Text but neither a name nor a link we could pull out — a layout
            # we have not seen. Labels only, digits masked; never the values.
            labels = sorted({text.partition(":")[0].strip() for text in parser.texts})
            _warn_notes_once(
                "unparsed_notes",
                f"AdditionalNotes layout not understood: {_mask_digits(str(labels))}",
            )
        return None
    # A website line without a "Last Mile:" name is a known, quiet shape: keep
    # the link, leave the name None. Only a block we can read nothing from warns.
    return {"carrier": name, "url": url}


_ESTIMATE_FIELDS = (
    "EstimatedDeliveryFromDate",
    "EstimatedDeliveryToDate",
    "EstimatedArrivalDate",
)


def _warn_on_estimates(info: dict) -> None:
    present = [field for field in _ESTIMATE_FIELDS if info.get(field)]
    if present:
        _warn_notes_once(
            "estimate", f"delivery estimate fields populated: {', '.join(present)}"
        )


def _status_code(raw: dict, info: dict) -> int | None:
    """Return YunExpress's numeric status, or ``None`` when it sent none."""
    for value in (info.get("TrackingStatus"), raw.get("Status")):
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdecimal():
            return int(value)
    return None


def _newest_recognised(events: list[dict]) -> tuple[ParcelStatus | None, dict]:
    """Return the newest event whose sentence is mapped, with its status."""
    for event in reversed(events):
        mapped = _lookup(event.get("ProcessContent"))
        if mapped is not None:
            return mapped, event
    return None, {}


def _fallback_status(raw: dict, code: int | None, events: list[dict]) -> ParcelStatus:
    """Return the status for a parcel whose newest sentence is not mapped."""
    if code in _ALERT_CODES:
        return ParcelStatus.PROBLEM
    status, _ = _newest_recognised(events)
    if status is ParcelStatus.DELIVERED:
        # An older delivery event never proves the parcel is delivered now.
        status = None
    # The stage only moves a parcel forward: it still reads "Out for Delivery"
    # while the parcel waits at a pickup point.
    if status in (None, ParcelStatus.REGISTERED, ParcelStatus.IN_TRANSIT):
        track_data = raw.get("TrackData")
        stage = track_data.get("TrackStatus") if isinstance(track_data, dict) else None
        if code in _TRANSIT_CODES:
            status = (
                ParcelStatus.OUT_FOR_DELIVERY
                if _wording_key(stage) == _STAGE_OUT_FOR_DELIVERY
                else ParcelStatus.IN_TRANSIT
            )
    if status is None and code is not None:
        status = _CODE_FALLBACK.get(code)
    return status or ParcelStatus.UNKNOWN


def _resolve_status(raw: dict, info: dict) -> tuple[ParcelStatus, str | None, dict]:
    """Return the canonical status, the newest sentence and the deciding event.

    The event is the one ``delivered_at`` is read from: for a delivered parcel
    whose newest sentence is no delivery, the delivery event before it.
    """
    events = [e for e in info.get("TrackEventDetails") or [] if isinstance(e, dict)]
    last = info.get("LastTrackEvent")
    if not isinstance(last, dict) or not last.get("ProcessContent"):
        last = events[-1] if events else {}
    raw_status = last.get("ProcessContent") or None
    if not raw_status:
        return ParcelStatus.UNKNOWN, None, last

    code = _status_code(raw, info)
    if code not in _KNOWN_CODES:
        _warn_unknown_code(code, raw_status)
    status = map_parcel_status(raw_status)

    if code == _CODE_DELIVERED:
        if status is not ParcelStatus.DELIVERED:
            recognised, event = _newest_recognised(events)
            if recognised is ParcelStatus.DELIVERED:
                last = event
        return ParcelStatus.DELIVERED, raw_status, last
    if code == _CODE_RETURNED:
        return ParcelStatus.RETURNING, raw_status, last
    if status is ParcelStatus.UNKNOWN:
        status = _fallback_status(raw, code, events)
    return status, raw_status, last


def _weight(value: Any) -> float | None:
    """Return the weight in kilograms, or ``None`` for a missing/zero value."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value > 0 else None


def _moment(value: Any, zone: tzinfo) -> tuple[datetime, bool, str] | None:
    """Return ``(aware datetime, date_only, text)`` for a carrier time, or ``None``.

    A naive time or a bare date gets ``zone``; an aware time keeps its offset
    and, when it came in as a string, its own spelling.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        moment = datetime.combine(value, time.min, tzinfo=zone)
        return moment, True, moment.isoformat()
    elif isinstance(value, str) and value:
        try:
            if len(value) == 10:
                moment = datetime.combine(
                    date.fromisoformat(value), time.min, tzinfo=zone
                )
                return moment, True, moment.isoformat()
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo:
            return parsed, False, value
    else:
        return None
    moment = parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)
    return moment, False, moment.isoformat()


def _end_of_day(moment: datetime, zone: tzinfo) -> datetime:
    local = moment.astimezone(zone)
    return datetime.combine(local.date(), time(23, 59, 59), tzinfo=zone)


def planned_window(
    start: Any, end: Any, *, zone: tzinfo
) -> tuple[str | None, str | None]:
    """Return ``(planned_from, planned_to)`` in the canonical window shape.

    ``start`` and ``end`` are ISO strings, dates or datetimes, or ``None``; an
    epoch number must be converted first (see ``to_iso_timestamp``). A window
    keeps both ends. One moment with a time ends at ``23:59:59`` the same local
    day; a date covers ``00:00:00`` to ``23:59:59``; two dates run from the
    first day's start to the last day's end. Equal values are one moment,
    reversed values are swapped, and ``planned_to`` is never set without
    ``planned_from``. ``zone`` is the carrier's own zone: it dates naive times
    and bare dates and decides which day a moment ends on, so a ``Z`` moment
    still ends on the carrier's local day. When nothing is left of that day
    after the moment, there is no ``planned_to``.
    """
    first = _moment(start, zone)
    last = _moment(end, zone)
    if first is None:
        first, last = last, None
    if first is None:
        return None, None

    def closing(moment: tuple[datetime, bool, str]) -> datetime:
        return _end_of_day(moment[0], zone) if moment[1] else moment[0]

    if last is not None and closing(last) < first[0]:
        first, last = last, first
    if last is not None and closing(last) == first[0]:
        last = None

    if last is None:
        end_of_day = _end_of_day(first[0], zone)
        return first[2], end_of_day.isoformat() if end_of_day > first[0] else None
    return first[2], closing(last).isoformat() if last[1] else last[2]


_NO_WINDOW_STATUSES = frozenset(
    {ParcelStatus.AT_PICKUP_POINT, ParcelStatus.RETURNING, ParcelStatus.DELIVERED}
)


def planned_for_status(
    status: ParcelStatus, planned_from: str | None, planned_to: str | None
) -> tuple[str | None, str | None]:
    """Empty the delivery window once the parcel is at its destination or done."""
    if status in _NO_WINDOW_STATUSES:
        return None, None
    return planned_from, planned_to


def is_pickup(
    route_flag: bool | None,
    status: ParcelStatus,
    event_statuses: Iterable[ParcelStatus | None] = (),
) -> bool:
    """Whether the delivery route ends at a pickup point.

    The carrier's own route flag wins; otherwise the parcel having reached
    ``AT_PICKUP_POINT`` at any point counts, so the value survives collection.
    """
    if route_flag:
        return True
    return status is ParcelStatus.AT_PICKUP_POINT or any(
        event is ParcelStatus.AT_PICKUP_POINT for event in event_statuses
    )


def normalize_parcel(raw: dict, *, include_history: bool = False) -> dict:
    """Return a carrier-agnostic parcel dict with the payload under ``raw``.

    ``raw`` is one ``ResultList`` item. The keys of the returned dict are the
    suite contract — every one present, ``None`` when YunExpress lacks it.
    """
    track_info = raw.get("TrackInfo")
    info: dict = track_info if isinstance(track_info, dict) else {}
    tracking_code = info.get("WaybillNumber") or raw.get("Id")
    status, raw_status, last = _resolve_status(raw, info)
    delivered = status is ParcelStatus.DELIVERED
    _warn_on_estimates(info)

    pickup = is_pickup(
        None,
        status,
        (
            _lookup(event.get("ProcessContent"))
            for event in info.get("TrackEventDetails") or []
            if isinstance(event, dict)
        ),
    )

    last_mile = parse_last_mile(info.get("AdditionalNotes"))
    published_raw = {**raw, "last_mile": last_mile} if last_mile else raw

    return {
        "carrier": "YunExpress",
        "barcode": tracking_code,
        "sender": None,
        "receiver": None,
        # Nothing in the payload describes the goods, so this is whatever the
        # user set; the coordinator overlays it after normalising.
        "contents": None,
        "status": status,
        "raw_status": raw_status,
        "delivered": delivered,
        "delivered_at": (
            _stamp(last.get("ProcessDate")) or _stamp(last.get("CreatedOn"))
            if delivered
            else None
        ),
        "planned_from": None,
        "planned_to": None,
        "pickup": pickup,
        "pickup_point": None,
        "url": tracking_url(tracking_code),
        "weight": _weight(info.get("Weight")),
        "dimensions": None,
        "history": (
            build_history(info.get("TrackEventDetails")) if include_history else None
        ),
        "raw": published_raw,
    }


def sort_parcels_by_ts(
    parcels: list[dict], key_field: str, *, descending: bool = False
) -> list[dict]:
    """Return normalised parcels sorted by the ISO timestamp at ``key_field``.

    The suite's sort contract: incoming/outgoing ascending on ``planned_from``,
    delivered descending on ``delivered_at``. Parcels whose value is missing or
    unparseable always sort to the end, regardless of ``descending``.
    """
    with_ts: list[tuple[datetime, dict]] = []
    without_ts: list[dict] = []
    for parcel in parcels:
        parsed = parse_iso(parcel.get(key_field))
        if parsed is None:
            without_ts.append(parcel)
        else:
            with_ts.append((parsed, parcel))
    with_ts.sort(key=lambda item: item[0], reverse=descending)
    return [parcel for _, parcel in with_ts] + without_ts


def apply_delivered_filter(parcels: list[dict], entry: ConfigEntry) -> list[dict]:
    """Trim the delivered list per the entry's retention option.

    ``parcels`` must already be sorted newest-first. ``days`` keeps deliveries
    from the last N days (an unparseable ``delivered_at`` is kept rather than
    silently dropped); the ``parcels`` type keeps the N most recent. Parcels
    stay *tracked* either way — this only controls what the delivered sensor
    shows.
    """
    options = entry.options
    filter_type = options.get(CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE)
    amount = int(
        options.get(CONF_DELIVERED_FILTER_AMOUNT, DEFAULT_DELIVERED_FILTER_AMOUNT)
    )
    if filter_type == "days":
        cutoff = datetime.now(UTC) - timedelta(days=amount)
        return [
            parcel
            for parcel in parcels
            if (parsed := parse_iso(parcel.get("delivered_at"))) is None
            or parsed >= cutoff
        ]
    return parcels[:amount]
