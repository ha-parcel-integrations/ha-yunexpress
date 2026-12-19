"""Tests for YunExpress diagnostics."""

from datetime import timedelta
from unittest.mock import MagicMock

from custom_components.yunexpress import api as api_module
from custom_components.yunexpress.diagnostics import async_get_config_entry_diagnostics
from custom_components.yunexpress.parcels import normalize_parcel

from .payloads import DELIVERED_CODE, LAST_MILE_NUMBER, active_sample, delivered_sample


async def test_diagnostics_redacts_and_counts(hass):
    """Diagnostics get pasted into public issues — nothing identifying may survive."""
    entry = MagicMock()
    entry.options = {"parcels": [{"tracking_code": DELIVERED_CODE}]}
    entry.runtime_data.coordinator.current_tier_minutes = 15
    entry.runtime_data.coordinator.update_interval = timedelta(minutes=15)
    entry.runtime_data.coordinator.data = [
        normalize_parcel(active_sample(DELIVERED_CODE))
    ]
    entry.runtime_data.coordinator.delivered = []
    entry.runtime_data.coordinator.delivered_codes = set()
    entry.runtime_data.coordinator.hand_off.handed = {
        "YT2222222222222222": {
            "domain": "gofo",
            "code": "GFNL00000000000001",
            "since": "2026-12-19T10:00:00+00:00",
        }
    }

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["counts"] == {
        "incoming_active": 1,
        "delivered": 0,
        "skipped_from_fetch": 0,
        "handed_off": 1,
    }
    assert result["handed_off_to"] == ["gofo"]
    assert result["polling"] == {
        "tier_minutes": 15,
        "update_interval_seconds": 900.0,
        "suspended": False,
    }
    # every number that identifies the parcel is redacted, at every level
    dump = repr(result)
    assert DELIVERED_CODE not in dump
    assert LAST_MILE_NUMBER not in dump
    assert "ORDER000001" not in dump
    assert "YT2222222222222222" not in dump
    assert "GFNL00000000000001" not in dump
    assert api_module._SIGNING_KEY.decode() not in dump
    incoming = result["incoming"][0]
    assert result["entry_options"]["parcels"][0]["tracking_code"] == "**REDACTED**"
    assert incoming["barcode"] == "**REDACTED**"
    assert incoming["raw"]["TrackInfo"]["AdditionalNotes"] == "**REDACTED**"
    assert incoming["raw"]["last_mile"]["url"] == "**REDACTED**"
    # what a status report needs survives
    assert incoming["status"] == "out_for_delivery"
    assert incoming["raw_status"] == "Your shipment is out for delivery"
    assert incoming["raw"]["last_mile"]["carrier"] == "Ecoscooting"


async def test_diagnostics_reports_suspended_polling(hass):
    """update_interval None (Section 2.1's full stop) must be visible, not just absent."""
    entry = MagicMock()
    entry.options = {"parcels": []}
    entry.runtime_data.coordinator.current_tier_minutes = None
    entry.runtime_data.coordinator.update_interval = None
    entry.runtime_data.coordinator.data = []
    entry.runtime_data.coordinator.delivered = []

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["polling"] == {
        "tier_minutes": None,
        "update_interval_seconds": None,
        "suspended": True,
    }


async def test_diagnostics_redacts_the_scan_location(hass):
    """The last scan's place is the recipient's own town.

    On a locker parcel the same field carries the pickup point's name and
    street address, so it is as identifying as the numbers beside it.
    """
    entry = MagicMock()
    entry.options = {"parcels": []}
    entry.runtime_data.coordinator.current_tier_minutes = 45
    entry.runtime_data.coordinator.update_interval = timedelta(minutes=45)
    entry.runtime_data.coordinator.data = []
    entry.runtime_data.coordinator.delivered = [
        normalize_parcel(delivered_sample(), include_history=True)
    ]
    entry.runtime_data.coordinator.delivered_codes = set()

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert "Madrid" not in repr(result)
    rows = result["delivered"][0]["raw"]["TrackInfo"]["TrackEventDetails"]
    assert rows[-1]["ProcessLocation"] == "**REDACTED**"
    # the wording itself is what a status report needs, so it survives
    assert rows[-1]["ProcessContent"] == "Your shipment has been delivered successfully"
