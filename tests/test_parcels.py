"""Tests for the pure parcel-mapping helpers."""

from datetime import UTC, datetime, timedelta
import logging

from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.yunexpress import parcels as parcels_module
from custom_components.yunexpress.const import (
    CAPABILITIES,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DOMAIN,
    HISTORY_MAX_EVENTS,
    KNOWN_CAPABILITIES,
    PENDING_CAPABILITIES,
    ParcelStatus,
)
from custom_components.yunexpress.parcels import (
    apply_delivered_filter,
    build_history,
    map_event_status,
    map_parcel_status,
    normalize_parcel,
    parse_iso,
    parse_last_mile,
    sort_parcels_by_ts,
)

from .payloads import (
    DELIVERED_CODE,
    LAST_MILE_NUMBER,
    active_sample,
    delivered_sample,
    event,
    in_transit_sample,
    not_found_item,
    pickup_sample,
    with_newest,
)


@pytest.fixture(autouse=True)
def _reset_one_shot_warnings():
    parcels_module._unmapped_statuses_logged.clear()
    parcels_module._notes_warned.clear()


# ---------------------------------------------------------------------------
# status vocabulary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("wording", "expected"),
    [
        ("Shipment information received", ParcelStatus.REGISTERED),
        ("Arrived at origin facility", ParcelStatus.IN_TRANSIT),
        ("Start Customs Clearence", ParcelStatus.IN_TRANSIT),
        ("In clearance processing - Import", ParcelStatus.IN_TRANSIT),
        ("International flight has departed", ParcelStatus.IN_TRANSIT),
        ("Your shipment is out for delivery", ParcelStatus.OUT_FOR_DELIVERY),
        ("Available for Pickup", ParcelStatus.AT_PICKUP_POINT),
        ("Your shipment has been delivered successfully", ParcelStatus.DELIVERED),
        ("Delivered", ParcelStatus.DELIVERED),
    ],
)
def test_map_parcel_status_known(wording, expected):
    assert map_parcel_status(wording) == expected


@pytest.mark.parametrize(
    ("wording", "expected"),
    [
        # Wording confirmed live 2026-11-10, one case per partner chain.
        (
            "Order information received. We're expecting your parcel to arrive "
            "with us.",
            ParcelStatus.REGISTERED,
        ),
        ("Shipping label created - OSM awaiting item", ParcelStatus.REGISTERED),
        ("Arrived at the warehouse of Customs Broker", ParcelStatus.IN_TRANSIT),
        ("Customs inspection - Import", ParcelStatus.IN_TRANSIT),
        ("SORTED_AT_DESTINATION_HUB", ParcelStatus.IN_TRANSIT),
        ("Arrived at GOFO Regional Hub", ParcelStatus.IN_TRANSIT),
        ("Departed OSM facility", ParcelStatus.IN_TRANSIT),
        ("In transit along Poste Italiane's logistic network", ParcelStatus.IN_TRANSIT),
        ("Courier is out for delivery", ParcelStatus.OUT_FOR_DELIVERY),
        ("OUT FOR DELIVERY", ParcelStatus.OUT_FOR_DELIVERY),
        ("Your package is ready to be picked up.", ParcelStatus.AT_PICKUP_POINT),
        ("DELIVERING, WAIT FOR CONSIGNEE PICK UP", ParcelStatus.AT_PICKUP_POINT),
        ("Package delivered", ParcelStatus.DELIVERED),
        ("Collected at DHL ServicePoint by the recipient", ParcelStatus.DELIVERED),
        ("DELIVERY EXCEPTION", ParcelStatus.PROBLEM),
        ("New delivery attempt on the next delivery day", ParcelStatus.PROBLEM),
        ("Shipping Label Created", ParcelStatus.REGISTERED),
        ("Collected at Cargo Terminal", ParcelStatus.IN_TRANSIT),
    ],
)
def test_map_parcel_status_live_confirmed_partner_wording(wording, expected):
    assert map_parcel_status(wording) == expected


def test_poste_italiane_curly_apostrophe_matches_the_straight_one():
    """The partner types the possessive both ways; one map entry covers both."""
    assert (
        map_parcel_status("In transit along Poste Italiane’s logistic network")
        == ParcelStatus.IN_TRANSIT
    )


@pytest.mark.parametrize(
    "wording",
    [
        "Delivered by Mailbox, PIN: No, Door NO: -. If you have any questions, "
        "please contact GOFO IT",
        "Delivered by Person sign, PIN: No. If you have any questions, please "
        "contact GOFO FR",
        "Delivered, Front Desk/Reception. For Delivery Issues & Tracking Support, "
        "Contact GOFO",
        "Delivered, Door/Yard. For Delivery Issues & Tracking Support, Contact GOFO",
    ],
)
def test_delivery_method_prefixes_survive_the_partner_contact_tail(wording):
    """One partner appends per-country contact details to the same sentence."""
    assert map_parcel_status(wording) == ParcelStatus.DELIVERED


def test_a_history_row_matches_the_prefixes_too():
    """The same sentence must not mean one thing as a status and another in history."""
    wording = (
        "Delivered, Door/Yard. For Delivery Issues & Tracking Support, Contact GOFO"
    )
    assert map_event_status(wording) == ParcelStatus.DELIVERED
    assert map_event_status(wording) == map_parcel_status(wording)


def test_an_older_delivery_event_is_never_adopted_while_in_transit():
    """An older delivery proves nothing while the code says in transit."""
    raw = _with_code(delivered_sample(), 20)
    events = raw["TrackInfo"]["TrackEventDetails"]
    events[-1]["ProcessContent"] = (
        "Delivered by Mailbox, PIN: No, Door NO: -. Contact GOFO IT"
    )
    raw["TrackInfo"]["LastTrackEvent"]["ProcessContent"] = "Parcel is resting"
    parcel = normalize_parcel(raw)
    assert parcel["status"] == ParcelStatus.IN_TRANSIT
    assert parcel["delivered"] is False


@pytest.mark.parametrize(
    "handover",
    [
        "Delivered to local carrier",
        "Your shipment has been accepted by delivery carrier",
        "Last Mile Carrier Picked Up",
        "Your shipment has been delivered to the postal operator of the country "
        "of destination and will be delivered in the coming days.",
        "Handed over to the courier",
    ],
)
def test_handovers_between_networks_are_never_a_delivery(handover):
    """The band-ordering trap: a hand-over says "delivered"/"accepted" too."""
    assert map_parcel_status(handover) == ParcelStatus.IN_TRANSIT


@pytest.mark.parametrize(
    "ambiguous",
    [
        "POD available",
        "TASK ASSIGNED",
        "Loaded on Vehicle",
        "Preparing for delivery",
        "ORDER EXCEPTION RELEASED",
        "REMINDER EMAIL SENT FAILED",
    ],
)
def test_ambiguous_wording_is_left_unmapped_on_purpose(ambiguous):
    """Seen live, deliberately not guessed: each could be two states.

    Reporting ``unknown`` lets the status code and the older events answer.
    """
    assert map_parcel_status(ambiguous) == ParcelStatus.UNKNOWN


def test_wording_match_ignores_case_and_whitespace():
    assert (
        map_parcel_status("  your  SHIPMENT is out for\tdelivery ")
        == ParcelStatus.OUT_FOR_DELIVERY
    )


def test_wording_is_matched_whole_never_as_a_substring():
    """A "Delivered" inside a longer, unknown sentence is not a delivery."""
    assert map_parcel_status("Delivered to neighbour's mailbox") == ParcelStatus.UNKNOWN


def test_map_parcel_status_missing_is_unknown():
    assert map_parcel_status(None) == ParcelStatus.UNKNOWN
    assert map_parcel_status("") == ParcelStatus.UNKNOWN


def test_map_event_status_missing_and_unmapped_are_none():
    """History keeps ``null`` rather than ``unknown``."""
    assert map_event_status(None) is None
    assert map_event_status("Something new") is None
    assert map_event_status("Delivered") == ParcelStatus.DELIVERED


def test_unmapped_wording_is_logged_once_and_asks_for_nothing(caplog):
    caplog.set_level(logging.DEBUG)
    assert map_parcel_status("Parcel abducted") == ParcelStatus.UNKNOWN
    assert map_event_status("Parcel abducted") is None
    assert caplog.text.count("Parcel abducted") == 1
    assert "issues/new" not in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_unmapped_status_masks_partner_contact_digits(caplog):
    """Partner phone/reference digits relayed in a sentence never reach a log."""
    caplog.set_level(logging.DEBUG)
    assert (
        map_parcel_status("Delivered by Acme, call +34 600 123 456")
        == ParcelStatus.UNKNOWN
    )
    assert "600" not in caplog.text
    assert "Delivered by Acme, call +# # # #" in caplog.text


def test_unmapped_status_dedupes_across_a_changing_number(caplog):
    """Two sentences differing only by a reference number log once."""
    caplog.set_level(logging.DEBUG)
    map_parcel_status("Held at depot, ref 11111")
    map_parcel_status("Held at depot, ref 22222")
    assert caplog.text.count("Held at depot, ref #") == 1


def test_parse_iso_handles_naive_and_garbage():
    assert parse_iso("2026-04-29T13:12:42Z").tzinfo is not None
    assert parse_iso("2026-04-29T13:12:42").tzinfo == UTC
    assert parse_iso("not-a-date") is None
    assert parse_iso(None) is None


# ---------------------------------------------------------------------------
# build_history
# ---------------------------------------------------------------------------


def test_build_history_keeps_the_carriers_order_and_naive_clock():
    history = build_history(delivered_sample()["TrackInfo"]["TrackEventDetails"])
    assert len(history) == 19
    assert history[0] == {
        "timestamp": "2026-07-30T11:34:51+02:00",
        "status": ParcelStatus.REGISTERED,
        "raw_status": "Shipment information received",
    }
    assert history[-1]["status"] == ParcelStatus.DELIVERED


def test_build_history_does_not_resort():
    rows = [
        event("2026-08-02T10:00:00", "In transit"),
        event("2026-08-01T10:00:00", "Delivered"),
    ]
    assert [row["raw_status"] for row in build_history(rows)] == [
        "In transit",
        "Delivered",
    ]


def test_build_history_caps_to_the_newest_events():
    rows = [event(f"2026-08-{day:02d}T10:00:00", "In transit") for day in range(1, 26)]
    history = build_history(rows)
    assert len(history) == HISTORY_MAX_EVENTS
    assert history[-1]["timestamp"] == "2026-08-25T10:00:00+02:00"


def test_build_history_handles_missing_and_malformed():
    assert build_history(None) == []
    assert build_history([{"ProcessContent": "In transit"}]) == []
    assert build_history(["not-a-dict"]) == []
    assert build_history([event("2026-08-01T10:00:00", "")])[0]["raw_status"] is None


# ---------------------------------------------------------------------------
# AdditionalNotes
# ---------------------------------------------------------------------------


def test_parse_last_mile_strips_the_markup():
    notes = delivered_sample()["TrackInfo"]["AdditionalNotes"]
    assert parse_last_mile(notes) == {
        "carrier": "Ecoscooting",
        "url": f"https://ecoscooting.com/tracking/{LAST_MILE_NUMBER}",
    }


def test_parse_last_mile_reads_a_lowercase_label_and_a_distributor_link():
    notes = (
        "<p>Last mile:Example Post</p><p>Distributor:"
        '<a href="https://post.example/search">https://post.example/search</a></p>'
        "<p>Contact number:+00 0 0000000</p>"
    )
    assert parse_last_mile(notes) == {
        "carrier": "Example Post",
        "url": "https://post.example/search",
    }


def test_parse_last_mile_empty_is_none():
    assert parse_last_mile("") is None
    assert parse_last_mile(None) is None


def test_parse_last_mile_unreadable_layout_warns_with_labels_only(caplog):
    # Text, but no name and no http link we can pull out — a layout we warn on.
    notes = '<p>Partner:Secret Name 0612345678</p><a href="javascript:x">y</a>'
    assert parse_last_mile(notes) is None
    parse_last_mile(notes)
    assert caplog.text.count("AdditionalNotes layout not understood") == 1
    assert "Secret Name" not in caplog.text  # values never logged
    assert "0612345678" not in caplog.text  # digits masked
    assert "Partner" in caplog.text  # the label is


def test_parse_last_mile_website_without_a_name_is_quiet(caplog):
    """A website line with no "Last Mile:" name keeps the link, no warning."""
    notes = (
        "<p>Last Mile Website:</p>"
        '<p><a href="https://track.example/1">https://track.example</a></p>'
    )
    assert parse_last_mile(notes) == {"carrier": None, "url": "https://track.example/1"}
    assert caplog.text == ""


def test_parse_last_mile_empty_markup_is_silent(caplog):
    assert parse_last_mile("<p></p><br>") is None
    assert caplog.text == ""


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


def test_normalize_publishes_exactly_the_canonical_keys():
    """The aggregator and cross-carrier dashboards depend on this key set."""
    assert list(normalize_parcel(delivered_sample())) == CANONICAL_KEYS


def test_capabilities_are_known_values():
    """A typo here would silently misreport this carrier on the docs site."""
    assert CAPABILITIES <= KNOWN_CAPABILITIES
    assert PENDING_CAPABILITIES <= KNOWN_CAPABILITIES


def test_a_capability_is_never_both_populated_and_pending():
    """The docs site would have to pick one; "awaiting data" must not hide a confirmed field."""
    assert not CAPABILITIES & PENDING_CAPABILITIES


def test_capabilities_match_what_normalize_parcel_actually_returns():
    """Every declared CAPABILITIES entry must come true somewhere in a sample.

    Copy this test into a real carrier's own test_parcels.py verbatim — it
    stays correct for whatever subset of CAPABILITIES that carrier declares.
    """
    delivered = normalize_parcel(delivered_sample())
    active = normalize_parcel(active_sample())
    pickup = normalize_parcel(pickup_sample())
    with_history = normalize_parcel(delivered_sample(), include_history=True)

    if "weight" in CAPABILITIES:
        assert delivered["weight"] is not None
    if "dimensions" in CAPABILITIES:
        assert delivered["dimensions"] is not None
    if "delivery_window" in CAPABILITIES:
        assert active["planned_from"] is not None or active["planned_to"] is not None
    if "pickup_point" in CAPABILITIES:
        assert pickup["pickup_point"] is not None
    if "url" in CAPABILITIES:
        assert delivered["url"] is not None
    if "history" in CAPABILITIES:
        assert with_history["history"] is not None


def test_normalize_delivered_parcel():
    parcel = normalize_parcel(delivered_sample())
    assert parcel["carrier"] == "YunExpress"
    assert parcel["barcode"] == DELIVERED_CODE
    assert parcel["sender"] is None
    assert parcel["receiver"] is None
    assert parcel["status"] == ParcelStatus.DELIVERED
    assert parcel["raw_status"] == "Your shipment has been delivered successfully"
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-08-12T11:00:18+02:00"
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None
    assert parcel["pickup"] is False
    assert parcel["pickup_point"] is None
    assert parcel["url"] == (
        f"https://www.yuntrack.com/parcelTracking?id={DELIVERED_CODE}"
    )
    assert parcel["weight"] == 0.22
    assert parcel["dimensions"] is None
    assert parcel["history"] is None  # opt-in, default off


def test_normalize_publishes_the_last_mile_partner_in_raw_without_markup():
    raw = delivered_sample()
    published = normalize_parcel(raw)["raw"]
    assert published["last_mile"]["carrier"] == "Ecoscooting"
    assert "<" not in published["last_mile"]["url"]
    # The record itself is never trimmed.
    assert published["TrackInfo"] is raw["TrackInfo"]


def test_normalize_history_is_opt_in():
    parcel = normalize_parcel(delivered_sample(), include_history=True)
    assert len(parcel["history"]) == 19


def test_normalize_out_for_delivery():
    parcel = normalize_parcel(active_sample())
    assert parcel["status"] == ParcelStatus.OUT_FOR_DELIVERY
    assert parcel["delivered"] is False
    assert parcel["delivered_at"] is None


def test_normalize_handover_to_local_carrier_is_in_transit():
    parcel = normalize_parcel(in_transit_sample())
    assert parcel["raw_status"] == "Delivered to local carrier"
    assert parcel["status"] == ParcelStatus.IN_TRANSIT
    assert parcel["delivered"] is False


def test_normalize_pickup_parcel():
    parcel = normalize_parcel(pickup_sample())
    assert parcel["status"] == ParcelStatus.AT_PICKUP_POINT
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] is None


def _with_code(sample: dict, code, stage: str = "") -> dict:
    sample["Status"] = sample["TrackInfo"]["TrackingStatus"] = code
    sample["TrackData"]["TrackStatus"] = stage
    return sample


def test_unmapped_newest_event_falls_back_to_the_newest_mapped_one():
    raw = with_newest(active_sample(), "Parcel is resting")
    parcel = normalize_parcel(raw)
    assert parcel["raw_status"] == "Parcel is resting"
    assert parcel["status"] == ParcelStatus.OUT_FOR_DELIVERY


def test_delivered_code_delivers_a_parcel_with_unknown_wording():
    """A local carrier nobody has seen must not keep a parcel under way."""
    raw = _with_code(with_newest(active_sample(), "Entregado al vecino"), 50)
    parcel = normalize_parcel(raw)
    assert parcel["status"] == ParcelStatus.DELIVERED
    assert parcel["delivered"] is True
    assert parcel["raw_status"] == "Entregado al vecino"
    assert parcel["delivered_at"] == "2026-08-13T10:00:00+02:00"


def test_delivered_at_is_the_delivery_not_a_later_notice():
    parcel = normalize_parcel(with_newest(delivered_sample(), "POD available"))
    assert parcel["status"] == ParcelStatus.DELIVERED
    assert parcel["delivered_at"] == "2026-08-12T11:00:18+02:00"


def test_returned_code_wins_over_the_wording():
    parcel = normalize_parcel(_with_code(delivered_sample(), 90))
    assert parcel["status"] == ParcelStatus.RETURNING
    assert parcel["delivered"] is False
    assert parcel["delivered_at"] is None


@pytest.mark.parametrize("code", [10, 20, 30, 40, 60, 70, 100])
@pytest.mark.parametrize(
    ("wording", "expected"),
    [
        ("Customs inspection - Import", ParcelStatus.IN_TRANSIT),
        ("Out for delivery", ParcelStatus.OUT_FOR_DELIVERY),
        ("Available for Pickup", ParcelStatus.AT_PICKUP_POINT),
    ],
)
def test_known_wording_refines_every_undecided_code(code, wording, expected):
    raw = _with_code(with_newest(in_transit_sample(), wording), code)
    assert normalize_parcel(raw)["status"] == expected


@pytest.mark.parametrize(
    ("code", "stage", "expected"),
    [
        (10, "Processing", ParcelStatus.REGISTERED),
        (20, "Arrived Destination", ParcelStatus.IN_TRANSIT),
        (20, "Out for Delivery", ParcelStatus.OUT_FOR_DELIVERY),
        (30, "", ParcelStatus.IN_TRANSIT),
        (30, None, ParcelStatus.IN_TRANSIT),
        (40, "Out for Delivery", ParcelStatus.PROBLEM),
        (60, "Arrived Destination", ParcelStatus.PROBLEM),
        (70, "", ParcelStatus.PROBLEM),
        (100, "", ParcelStatus.PROBLEM),
        ("20", "", ParcelStatus.IN_TRANSIT),
    ],
)
def test_code_decides_when_no_wording_is_known(code, stage, expected, caplog):
    raw = _with_code(active_sample(), code, stage)
    raw["TrackInfo"]["TrackEventDetails"] = [event("2026-08-01T10:00:00", "Odd one")]
    raw["TrackInfo"]["LastTrackEvent"]["ProcessContent"] = "Odd one"
    assert normalize_parcel(raw)["status"] == expected
    assert "Unrecognised YunExpress status" not in caplog.text


def test_stage_moves_an_older_known_step_forward():
    raw = with_newest(in_transit_sample(), "Parcel is resting")
    _with_code(raw, 20, "Out for Delivery")
    assert normalize_parcel(raw)["status"] == ParcelStatus.OUT_FOR_DELIVERY


def test_stage_never_takes_a_parcel_back_from_the_pickup_point():
    """Seen live: the stage stays "Out for Delivery" while it waits there."""
    raw = with_newest(pickup_sample(), "REMINDER EMAIL SENT FAILED")
    _with_code(raw, 20, "Out for Delivery")
    assert normalize_parcel(raw)["status"] == ParcelStatus.AT_PICKUP_POINT


@pytest.mark.parametrize("code", [35, 0, None, True, "soon"])
def test_unknown_code_warns_once_and_the_wording_decides(code, caplog):
    raw = _with_code(active_sample(), code)
    assert normalize_parcel(raw)["status"] == ParcelStatus.OUT_FOR_DELIVERY
    normalize_parcel(raw)
    assert caplog.text.count("Unrecognised YunExpress status") == 1
    assert "issues/new?template=unrecognised_status.yml" in caplog.text


def test_unknown_code_without_any_known_wording_is_unknown(caplog):
    raw = _with_code(active_sample(), 35)
    raw["TrackInfo"]["TrackEventDetails"] = [event("2026-08-01T10:00:00", "Ref 12345")]
    raw["TrackInfo"]["LastTrackEvent"]["ProcessContent"] = "Ref 12345"
    assert normalize_parcel(raw)["status"] == ParcelStatus.UNKNOWN
    assert "status=35 (Ref #)" in caplog.text


def test_missing_last_event_uses_the_newest_history_row():
    raw = active_sample()
    raw["TrackInfo"]["LastTrackEvent"] = None
    parcel = normalize_parcel(raw)
    assert parcel["status"] == ParcelStatus.OUT_FOR_DELIVERY
    assert parcel["raw_status"] == "Your shipment is out for delivery"


def test_delivered_at_falls_back_to_created_on():
    raw = delivered_sample()
    raw["TrackInfo"]["LastTrackEvent"]["ProcessDate"] = ""
    assert normalize_parcel(raw)["delivered_at"] == "2026-08-12T11:00:18+02:00"


@pytest.mark.parametrize("weight", [0.0, -1, None, "0.22", True])
def test_placeholder_or_odd_weight_is_none(weight):
    raw = delivered_sample()
    raw["TrackInfo"]["Weight"] = weight
    assert normalize_parcel(raw)["weight"] is None


def test_integer_weight_becomes_float():
    raw = delivered_sample()
    raw["TrackInfo"]["Weight"] = 2
    assert normalize_parcel(raw)["weight"] == 2.0


def test_populated_estimate_warns_once_and_stays_unpublished(caplog):
    raw = active_sample()
    raw["TrackInfo"]["EstimatedDeliveryFromDate"] = "2026-08-14T00:00:00"
    parcel = normalize_parcel(raw)
    normalize_parcel(raw)
    assert parcel["planned_from"] is None
    assert caplog.text.count("EstimatedDeliveryFromDate") == 1
    assert "2026-08-14" not in caplog.text


def test_normalize_pending_placeholder():
    """A tracked-but-unknown code still yields a full parcel dict."""
    parcel = normalize_parcel({"Id": "YT0000000000000001"})
    assert parcel["barcode"] == "YT0000000000000001"
    assert parcel["status"] == ParcelStatus.UNKNOWN
    assert parcel["delivered"] is False
    assert parcel["raw_status"] is None
    assert parcel["weight"] is None
    assert parcel["history"] is None


def test_hollow_item_normalises_silently(caplog):
    caplog.set_level(logging.WARNING)
    parcel = normalize_parcel(not_found_item())
    assert parcel["status"] == ParcelStatus.UNKNOWN
    assert caplog.text == ""


def test_normalize_keeps_raw_payload_without_notes():
    raw = not_found_item()
    assert normalize_parcel(raw)["raw"] is raw


# ---------------------------------------------------------------------------
# sort_parcels_by_ts
# ---------------------------------------------------------------------------


def test_sort_parcels_ascending_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "planned_from": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "planned_from": None},
        {"barcode": "c", "planned_from": "2026-05-01T10:00:00Z"},
    ]
    ordered = [p["barcode"] for p in sort_parcels_by_ts(parcels, "planned_from")]
    assert ordered == ["c", "a", "b"]


def test_sort_parcels_descending_still_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "delivered_at": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "delivered_at": "nonsense"},
        {"barcode": "c", "delivered_at": "2026-05-01T10:00:00Z"},
    ]
    ordered = [
        p["barcode"]
        for p in sort_parcels_by_ts(parcels, "delivered_at", descending=True)
    ]
    assert ordered == ["a", "c", "b"]


# ---------------------------------------------------------------------------
# apply_delivered_filter
# ---------------------------------------------------------------------------


def _entry(filter_type: str, amount: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_DELIVERED_FILTER_TYPE: filter_type,
            CONF_DELIVERED_FILTER_AMOUNT: amount,
        },
        unique_id=DOMAIN,
    )


def _delivered_pair() -> list[dict]:
    now = datetime.now(UTC)
    return [
        {"barcode": "RECENT", "delivered_at": (now - timedelta(days=1)).isoformat()},
        {"barcode": "OLD", "delivered_at": (now - timedelta(days=30)).isoformat()},
    ]


def test_delivered_filter_by_days():
    kept = apply_delivered_filter(_delivered_pair(), _entry("days", 7))
    assert [p["barcode"] for p in kept] == ["RECENT"]


def test_delivered_filter_by_count():
    parcels = _delivered_pair()
    assert apply_delivered_filter(parcels, _entry("parcels", 1)) == parcels[:1]


def test_delivered_filter_keeps_unparseable_timestamp():
    """Better to show a parcel with a broken date than to silently drop it."""
    parcels = [{"barcode": "WEIRD", "delivered_at": "nonsense"}]
    assert apply_delivered_filter(parcels, _entry("days", 7)) == parcels


def test_normalize_without_any_number_has_no_url():
    parcel = normalize_parcel({})
    assert parcel["barcode"] is None
    assert parcel["url"] is None


@pytest.fixture(autouse=True)
def _amsterdam_zone():
    previous = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(dt_util.get_time_zone("Europe/Amsterdam"))
    yield
    dt_util.set_default_time_zone(previous)


def test_event_times_are_read_in_the_default_zone():
    rows = [event("2099-01-15T10:00:00", "In transit")]
    dt_util.set_default_time_zone(dt_util.get_time_zone("America/New_York"))
    assert build_history(rows)[0]["timestamp"] == "2099-01-15T10:00:00-05:00"
    dt_util.set_default_time_zone(dt_util.get_time_zone("Europe/Amsterdam"))
    assert build_history(rows)[0]["timestamp"] == "2099-01-15T10:00:00+01:00"


def test_delivered_at_falls_back_when_process_date_is_unparseable():
    raw = delivered_sample()
    raw["TrackInfo"]["LastTrackEvent"]["ProcessDate"] = "not-a-date"
    assert normalize_parcel(raw)["delivered_at"] == "2026-08-12T11:00:18+02:00"


def test_delivered_at_uses_the_same_zone_as_history():
    raw = delivered_sample()
    raw["TrackInfo"]["LastTrackEvent"]["ProcessDate"] = "2099-01-15T10:00:00"
    assert normalize_parcel(raw)["delivered_at"] == "2099-01-15T10:00:00+01:00"
