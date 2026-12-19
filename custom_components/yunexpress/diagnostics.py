"""Diagnostics support for the YunExpress parcel tracker integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import YunExpressConfigEntry

# Diagnostics are pasted into public issues, so redact anything that
# identifies a specific parcel. The payload carries no sender or recipient;
# what remains are the parcel's numbers and the last-mile link built on one.
# The last-mile partner's name and the event wording stay readable — they are
# what a status report needs.
TO_REDACT = {
    # canonical fields we publish ourselves
    "tracking_code",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "url",
    # carrier payload fields
    "Id",
    "WaybillNumber",
    "TrackingNumber",
    "CustomerOrderNumber",
    "ParentWaybillNumber",
    "DetailingId",
    "ReturnShipmentNumber",
    "returnTrackingNumber",
    "ChileOrderNumbers",
    "AdditionalNotes",
    "ConsigneeInfo",
    "PostalCode",
    "Telephone",
    "latitude",
    "longitude",
    # The last scan's place is the recipient's own town, and on a pickup
    # parcel it is the locker's name and street address.
    "ProcessLocation",
    "ProcessCity",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: YunExpressConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the YunExpress config entry."""
    coordinator = entry.runtime_data.coordinator

    return {
        "entry_options": async_redact_data(dict(entry.options), TO_REDACT),
        "counts": {
            "incoming_active": len(coordinator.data or []),
            "delivered": len(coordinator.delivered or []),
            "skipped_from_fetch": len(coordinator.delivered_codes),
            "handed_off": len(coordinator.hand_off.handed),
        },
        # Which carriers took a parcel over, never the codes.
        "handed_off_to": sorted(
            {handed["domain"] for handed in coordinator.hand_off.handed.values()}
        ),
        "polling": {
            "tier_minutes": coordinator.current_tier_minutes,
            "update_interval_seconds": (
                coordinator.update_interval.total_seconds()
                if coordinator.update_interval
                else None
            ),
            "suspended": coordinator.update_interval is None,
        },
        "incoming": async_redact_data(coordinator.data or [], TO_REDACT),
        "delivered": async_redact_data(coordinator.delivered or [], TO_REDACT),
    }
