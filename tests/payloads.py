"""Sample YunExpress payloads shared by the test modules.

Built from a real delivered parcel (China to Spain, handed to a Spanish
last-mile partner), with every number and the delivery town swapped for
made-up values. The out-for-delivery, in-transit and pickup samples are that
same record cut short or with its newest event swapped.
"""

from __future__ import annotations

import copy

DELIVERED_CODE = "YT1234567890123456"
ACTIVE_CODE = "YT6543210987654321"
NOT_FOUND_CODE = "YT0000000000000009"
LAST_MILE_NUMBER = "00000000000000000000001"


def event(timestamp: str, content: str, location: str = "") -> dict:
    """One ``TrackEventDetails`` row."""
    return {
        "ProcessLocation": location,
        "CreatedOn": timestamp,
        "ProcessContent": content,
    }


_EVENTS = [
    event("2026-07-30T11:34:51", "Shipment information received"),
    event("2026-08-03T22:34:01", "Arrived at origin facility", "Mainland China, CN"),
    event("2026-08-03T22:37:13", "Departed from sort facility", "Mainland China, CN"),
    event("2026-08-05T09:58:02", "Arrived at sort facility", "Mainland China, CN"),
    event(
        "2026-08-07T16:34:27",
        "Shipment is in transit to next facility",
        "Mainland China, CN",
    ),
    event(
        "2026-08-08T00:34:24",
        "Arrived at the origin international airport",
        "Mainland China, CN",
    ),
    event("2026-08-08T23:46:28", "Clearence processing completed - Export"),
    event("2026-08-09T00:48:00", "International flight has departed"),
    event("2026-08-09T08:38:00", "International flight has arrived"),
    event("2026-08-10T10:05:48", "Start Customs Clearence"),
    event("2026-08-10T10:24:45", "Clearance processing completed - Import"),
    event("2026-08-10T11:38:31", "Shipment is ready for outbound"),
    event("2026-08-10T17:52:00", "Delivered to local carrier"),
    event("2026-08-10T17:52:00", "Departed from facility"),
    event(
        "2026-08-11T19:18:17",
        "Your shipment has arrived at sorting center",
        "San Fernando de Henares",
    ),
    event(
        "2026-08-11T23:47:41",
        "Your shipment has been accepted by delivery carrier",
        "ES",
    ),
    event(
        "2026-08-12T07:15:14", "Your shipment has arrived at last mile station", "ES"
    ),
    event("2026-08-12T09:09:02", "Your shipment is out for delivery", "ES"),
    event(
        "2026-08-12T11:00:18", "Your shipment has been delivered successfully", "Madrid"
    ),
]


def last_event(row: dict, timezone_label: str = "GMT+01:00") -> dict:
    """The ``LastTrackEvent`` object that mirrors the newest row."""
    return {
        "ProcessDate": row["CreatedOn"],
        "ProcessContent": row["ProcessContent"],
        "ProcessLocation": row["ProcessLocation"],
        "ProcessCity": "",
        "TrackingStatus": 50,
        "CreatedOn": row["CreatedOn"],
        "FlowType": 1,
        "GmtProcessTimezone": timezone_label,
        "dataCreateTimeZone": "UTC+08:00",
        "IsPod": False,
        "latitude": "",
        "longitude": "",
        "ReturnShipmentNumber": "",
        "returnTrackingNumber": "",
    }


def delivered_sample(code: str = DELIVERED_CODE) -> dict:
    """One ``ResultList`` item for a delivered parcel."""
    events = copy.deepcopy(_EVENTS)
    return {
        "Id": code,
        "Status": 50,
        "TrackInfo": {
            "WaybillNumber": code,
            "TrackingNumber": LAST_MILE_NUMBER,
            "CustomerOrderNumber": "ORDER000001",
            "AdditionalNotes": (
                "<p>Last Mile:Ecoscooting</p><p>Last Mile Website:</p><p>"
                f'<a href="https://ecoscooting.com/tracking/{LAST_MILE_NUMBER}" '
                'rel="noopener noreferrer" target="_blank">'
                "https://www.ecoscooting.com</a></p>"
            ),
            "DestinationCountryCode": "ES",
            "OriginCountryCode": "CN",
            "Weight": 0.22,
            "TrackingStatus": 50,
            "LastTrackEvent": last_event(events[-1]),
            "CreatedOn": events[0]["CreatedOn"],
            "TrackEventDetails": events,
            "EstimatedArrivalDate": None,
            "EstimatedDeliveryFromDate": None,
            "EstimatedDeliveryToDate": None,
            "ParentWaybillNumber": "",
            "PickUpPoint": None,
            "CreatedOnTimezone": "UTC+08:00",
        },
        "TrackData": {
            "ChildCount": 0,
            "TrackStatus": "Delivered",
            "DetailingId": code,
            "ProcessGroupList": [],
        },
        "TrackNotification": [],
        "ResendTrackList": [],
    }


def _cut_at(sample: dict, newest: int) -> dict:
    """Return ``sample`` with its timeline ending at index ``newest``."""
    info = sample["TrackInfo"]
    info["TrackEventDetails"] = info["TrackEventDetails"][: newest + 1]
    info["LastTrackEvent"] = last_event(info["TrackEventDetails"][-1])
    sample["Status"] = info["TrackingStatus"] = 20
    sample["TrackData"]["TrackStatus"] = ""
    return sample


def active_sample(code: str = ACTIVE_CODE) -> dict:
    """A parcel out for delivery."""
    return _cut_at(delivered_sample(code), len(_EVENTS) - 2)


def in_transit_sample(code: str = ACTIVE_CODE) -> dict:
    """A parcel just handed to the local carrier — not delivered yet."""
    return _cut_at(delivered_sample(code), 12)


def with_newest(sample: dict, content: str, location: str = "") -> dict:
    """Append one newer event and make it the ``LastTrackEvent``."""
    info = sample["TrackInfo"]
    row = event("2026-08-13T10:00:00", content, location)
    info["TrackEventDetails"].append(row)
    info["LastTrackEvent"] = last_event(row)
    return sample


def pickup_sample(code: str = ACTIVE_CODE) -> dict:
    """A parcel waiting at a parcel locker."""
    return with_newest(active_sample(code), "Available for Pickup", "Example Locker 1")


def not_found_item(code: str = NOT_FOUND_CODE) -> dict:
    """The hollow item an unknown code gets (trimmed to the fields that matter)."""
    return {
        "Id": code,
        "Status": 0,
        "TrackInfo": {
            "WaybillNumber": code,
            "TrackingNumber": "",
            "CustomerOrderNumber": "",
            "AdditionalNotes": "",
            "Weight": 0.0,
            "TrackingStatus": 0,
            "LastTrackEvent": {
                "ProcessDate": "",
                "ProcessContent": "",
                "ProcessLocation": "",
                "TrackingStatus": 0,
                "CreatedOn": "",
            },
            "TrackEventDetails": [],
        },
        "TrackData": {"TrackStatus": "", "ProcessGroupList": []},
        "TrackNotification": [],
        "ResendTrackList": [],
    }


def envelope(*items: dict) -> dict:
    """The response body around one or more ``ResultList`` items."""
    return {"ResultList": list(items)}
