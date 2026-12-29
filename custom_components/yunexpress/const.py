"""Constants for the YunExpress parcel tracker integration."""

from enum import StrEnum

from homeassistant.const import Platform

DOMAIN = "yunexpress"


class ParcelStatus(StrEnum):
    """Carrier-agnostic parcel status.

    **Do not extend or rename these members.** Every integration in the parcel
    suite publishes exactly this vocabulary on the ``status`` field of each
    normalised parcel, so cross-carrier automations and the aggregator can
    target ``status: out_for_delivery`` regardless of carrier. Listed in
    roughly the order a parcel moves through.
    """

    REGISTERED = "registered"  # Sender announced the parcel; not handed over yet
    IN_TRANSIT = "in_transit"  # In the carrier's network
    OUT_FOR_DELIVERY = "out_for_delivery"  # On a delivery vehicle today
    AT_PICKUP_POINT = "at_pickup_point"  # Ready to collect at a pickup location
    DELIVERED = "delivered"  # Handed over
    RETURNING = "returning"  # Failed delivery, going back to sender
    PROBLEM = "problem"  # Carrier reports an exception/issue
    UNKNOWN = "unknown"  # Raw status we have not mapped yet


PLATFORMS = [Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]

# Every optional key the parcel contract defines. CAPABILITIES below must be a
# subset of this — it exists so a typo in CAPABILITIES fails a test instead of
# silently dropping a carrier off a table on the docs site.
KNOWN_CAPABILITIES = frozenset(
    {
        "weight",
        "dimensions",
        "delivery_window",
        "pickup_point",
        "url",
        "history",
        "contents",
    }
)

# What normalize_parcel() actually fills. Every value not listed here comes
# back as a literal ``None`` — the docs site's comparison table is generated
# straight from this constant.
#
#   "weight"           parcel["weight"] is ever non-null
#   "dimensions"        parcel["dimensions"] is ever non-null
#   "delivery_window"   parcel["planned_from"] and/or ["planned_to"] is ever non-null
#   "pickup_point"       parcel["pickup_point"] is ever non-null (beyond the "pickup" bool)
#   "url"                parcel["url"] is ever non-null
#   "history"            the include_history option is implemented and does something
CAPABILITIES = frozenset({"weight", "url", "history"})

# Fields whose support is not confirmed yet — typically a carrier built without
# a real parcel to check against. Leave this empty once the open questions are
# answered. A field is in exactly one of three states: in CAPABILITIES (seen
# populated), in PENDING_CAPABILITIES (docs site shows "awaiting data"), or in
# neither (the API never exposes it). Pending fields must still come back as a
# literal ``None`` from normalize_parcel() until they are confirmed and moved
# into CAPABILITIES. A multi-backend carrier declares
# PENDING_CAPABILITIES_BY_VARIANT with the same keys as its
# CAPABILITIES_BY_VARIANT instead (omit backends with nothing pending).
PENDING_CAPABILITIES: frozenset[str] = frozenset(
    {
        "delivery_window",
        # The payload carries the field, so far only ever empty, and a locker
        # parcel names its pickup point in the event location instead. One
        # such parcel is not enough to read it from.
        "pickup_point",
    }
)

# If this carrier ever grows a second backend with a genuinely different
# payload shape (a country-specific API, not just a config option), replace
# the single CAPABILITIES above with a CAPABILITIES_BY_VARIANT dict instead:
#
#   CAPABILITIES_BY_VARIANT = {
#       "Germany": frozenset({"pickup_point", "url", "history"}),
#       "Other": frozenset({"weight", "dimensions", "delivery_window",
#                            "pickup_point", "url", "history"}),
#   }
#
# Key order is display order on the docs site's comparison table; label each
# key exactly as the carrier's own country/backend selector does. The docs
# site's generator accepts either shape — don't declare both. Do not add this
# preemptively: a single-backend carrier (the common case) keeps the flat
# CAPABILITIES above.

# The Yuntrack portal's JSON route: a WAF cookie from a preflight, then a
# signed POST with one tracking code per request. HTTP 200 for a known and an
# unknown code alike; an unknown code comes back as a hollow result with no
# events. ``TRACKING_URL`` is the portal's own results page.
TRACKING_API_URL = "https://services.yuntrack.com/Track/Query"
TRACKING_URL = "https://www.yuntrack.com/parcelTracking?id={tracking_code}"
PORTAL_ORIGIN = "https://www.yuntrack.com"

# Tracked parcels live in the config entry options as a list of
# ``{tracking_code}`` dicts — this carrier has no account or parcel feed, so the
# user enters the codes themselves. Kept as dicts so future per-parcel fields
# slot in without an options migration.
CONF_PARCELS = "parcels"
CONF_TRACKING_CODE = "tracking_code"
CONF_CONTENTS = "contents"

# Delivered-parcels retention: keep delivered parcels visible for the last N
# days, or keep only the N most recent — identical across the suite.
CONF_DELIVERED_FILTER_TYPE = "delivered_filter_type"
CONF_DELIVERED_FILTER_AMOUNT = "delivered_filter_amount"
DEFAULT_DELIVERED_FILTER_TYPE = "days"
DEFAULT_DELIVERED_FILTER_AMOUNT = 7

# Dynamic, status-driven polling — unconditional across the suite, no
# user-facing interval option (see AGENTS.md's "Dynamic polling"
# section for the full algorithm and the reasoning behind it).
#
# Quiet window: no polling between these local hours except the two anchors
# below, for overnight / end-of-day catch-up.
QUIET_WINDOW_START_HOUR = 0
QUIET_WINDOW_END_HOUR = 6

# Cadence while polling is active (minutes). Hot = at least one tracked,
# not-yet-delivered parcel is out_for_delivery within HOT_LOOKAHEAD_HOURS of
# its planned_from (or has no planned_from at all); mid = anything else still
# in flight (registered, in_transit, at_pickup_point, unknown, problem,
# returning).
HOT_INTERVAL_MINUTES = 15
MID_INTERVAL_MINUTES = 45
HOT_LOOKAHEAD_HOURS = 1

# Pause between the per-code requests of one poll. This carrier is fetched
# one code at a time, so a cycle's requests would otherwise leave together as
# a burst — the shape this portal refuses on, rather than the number of
# requests. A cycle is allowed to take parcel_count * this instead.
REQUEST_SPACING_SECONDS = 2.0

# Small, stable per-install offset added to every computed interval so
# different installs don't all hit an anchor or tier boundary at the same
# second. Deterministic (hash of the config entry id), not random.
STAGGER_MINUTES = 7

# Per-parcel status history is opt-in and off by default, identical across the
# suite. Keep it off by default even when — as here — the timeline arrives in
# the same response and costs no extra request: it is a large attribute, and on
# carriers that need a second call per parcel the cost is real.
CONF_INCLUDE_HISTORY = "include_history"
DEFAULT_INCLUDE_HISTORY = False

# Cap each parcel's history to the most recent N events so the attribute stays
# well under HA's ~16 KB state-attribute limit.
HISTORY_MAX_EVENTS = 20

# Hand-off to the suite integration of the local carrier, on by default as in
# the shop integrations. The carrier is recognised by the host of the link
# YunExpress gives for it, matched as the host or a subdomain of it; the code
# handed over is the record's own number for that carrier.
CONF_HAND_OFF = "hand_off"
DEFAULT_HAND_OFF = True
SERVICE_TRACK_PARCEL = "track_parcel"
DOCS_CARRIERS_URL = "https://ha-parcel-integrations.github.io/carriers/"
HAND_OFF_HOSTS = {
    "gofo.com": "gofo",
    "gofoexpress.fr": "gofo",
    "gofoexpress.it": "gofo",
    "gofoexpress.nl": "gofo",
    "usps.com": "usps",
    "dpd.de": "dpd",
    "dhl.de": "dhl",
    "deutschepost.de": "dhl",
    "dhlparcel.nl": "dhl",
    "poste.it": "poste_italiane",
    "ecoscooting.com": "ecoscooting",
    "emileps.com": "emile",
    "bpost.cloud": "bpost",
    "evri.com": "evri",
}
# Carrier domain -> (name, docs-site slug), for the Repair issue.
HAND_OFF_CARRIERS = {
    "gofo": ("GOFO", "gofo"),
    "usps": ("USPS", "usps"),
    "dpd": ("DPD", "dpd"),
    "dhl": ("DHL", "dhl"),
    "poste_italiane": ("Poste Italiane", "poste-italiane"),
    "ecoscooting": ("Ecoscooting", "ecoscooting"),
    "emile": ("eMile", "emile"),
    "bpost": ("bpost", "bpost"),
    "evri": ("Evri", "evri"),
}
# Handed off when the carrier can take a code, but never a Repair issue when it
# cannot: USPS takes codes only with an API key, DPD only into a myDPD account.
HAND_OFF_WITHOUT_ISSUE = frozenset({"usps", "dpd"})
# Account-based integrations that already list the carrier's parcels: with one
# set up, the carrier is not "missing". A bpost account entry shares the bpost
# domain but has no track_parcel service.
HAND_OFF_COVERED_BY = {"dhl": ("dhl_nl",), "bpost": ("bpost",)}
