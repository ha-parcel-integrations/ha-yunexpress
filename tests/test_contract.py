"""The parcel contract's checks, run over every normalised sample."""

from datetime import UTC, date, datetime, time

from homeassistant.util import dt as dt_util
import pytest

from custom_components.yunexpress.const import ParcelStatus
from custom_components.yunexpress.parcels import (
    normalize_parcel,
    parse_iso,
    planned_for_status,
    planned_window,
)

from .payloads import (
    active_sample,
    delivered_sample,
    event,
    in_transit_sample,
    pickup_sample,
    with_newest,
)

CANONICAL_KEYS = [
    "carrier",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "status",
    "raw_status",
    "delivered",
    "delivered_at",
    "planned_from",
    "planned_to",
    "pickup",
    "pickup_point",
    "url",
    "weight",
    "dimensions",
    "history",
    "raw",
]


def _collected() -> dict:
    sample = pickup_sample()
    return with_newest(sample, "Your shipment has been delivered successfully")


def _hollow() -> dict:
    return {"Id": "YT0000000000000001"}


SAMPLES = {
    "delivered": delivered_sample,
    "active": active_sample,
    "in_transit": in_transit_sample,
    "at_pickup_point": pickup_sample,
    "collected": _collected,
    "bare": _hollow,
}


@pytest.fixture(params=SAMPLES)
def parcel(request) -> dict:
    return normalize_parcel(SAMPLES[request.param]())


def test_keys_and_order(parcel):
    assert list(parcel) == CANONICAL_KEYS


def test_history_keeps_its_key_when_off_and_on():
    assert normalize_parcel(active_sample())["history"] is None
    assert normalize_parcel(active_sample(), include_history=True)["history"]


def test_delivered_follows_status(parcel):
    assert parcel["delivered"] is (parcel["status"] is ParcelStatus.DELIVERED)


def test_delivered_at_only_when_delivered(parcel):
    if parcel["delivered"]:
        assert parcel["delivered_at"] is not None
    else:
        assert parcel["delivered_at"] is None


def test_planned_window_is_ordered_and_anchored(parcel):
    if parcel["planned_to"] is not None:
        assert parcel["planned_from"] is not None
        assert parse_iso(parcel["planned_to"]) > parse_iso(parcel["planned_from"])


def test_planned_is_empty_when_the_parcel_is_done_or_waiting(parcel):
    if parcel["status"] in (
        ParcelStatus.DELIVERED,
        ParcelStatus.AT_PICKUP_POINT,
        ParcelStatus.RETURNING,
    ):
        assert parcel["planned_from"] is None
        assert parcel["planned_to"] is None


def test_pickup_is_a_bool_and_the_point_needs_it(parcel):
    assert isinstance(parcel["pickup"], bool)
    if not parcel["pickup"]:
        assert parcel["pickup_point"] is None


def test_a_parcel_that_never_reached_a_point_is_not_pickup():
    assert normalize_parcel(active_sample())["pickup"] is False
    assert normalize_parcel(delivered_sample())["pickup"] is False


def test_a_parcel_at_a_point_is_pickup():
    parcel = normalize_parcel(pickup_sample())
    assert parcel["status"] is ParcelStatus.AT_PICKUP_POINT
    assert parcel["pickup"] is True


def test_a_collected_pickup_parcel_stays_pickup():
    parcel = normalize_parcel(_collected())
    assert parcel["status"] is ParcelStatus.DELIVERED
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-08-13T10:00:00+02:00"
    assert parcel["pickup"] is True


def test_pickup_survives_an_unmapped_newest_event():
    sample = with_newest(pickup_sample(), "Parcel is resting")
    sample["TrackInfo"]["TrackEventDetails"].append(event("2026-08-14T10:00:00", "x"))
    parcel = normalize_parcel(sample)
    assert parcel["status"] is ParcelStatus.AT_PICKUP_POINT
    assert parcel["pickup"] is True


def test_a_moment_ends_at_the_end_of_that_day():
    start, end = planned_window("2099-04-29T13:00:00Z", None, zone=UTC)
    stop = datetime.fromisoformat(end)
    assert (stop.hour, stop.minute, stop.second, stop.microsecond) == (23, 59, 59, 0)
    assert stop.date() == parse_iso(start).date()


def test_a_date_covers_the_whole_day():
    start, end = planned_window(date(2099, 4, 29), None, zone=UTC)
    assert datetime.fromisoformat(start).time() == time(0, 0, 0)
    assert datetime.fromisoformat(end).time() == time(23, 59, 59)
    assert datetime.fromisoformat(start).date() == datetime.fromisoformat(end).date()


def test_the_window_is_emptied_for_done_statuses():
    window = ("2099-04-29T00:00:00+00:00", "2099-04-29T23:59:59+00:00")
    assert planned_for_status(ParcelStatus.IN_TRANSIT, *window) == window
    for status in (
        ParcelStatus.DELIVERED,
        ParcelStatus.AT_PICKUP_POINT,
        ParcelStatus.RETURNING,
    ):
        assert planned_for_status(status, *window) == (None, None)


@pytest.fixture(autouse=True)
def _amsterdam_zone():
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(dt_util.get_time_zone("Europe/Amsterdam"))
    yield
    dt_util.set_default_time_zone(previous)
