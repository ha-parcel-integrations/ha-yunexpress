"""Hand parcels over to the suite integration of their local carrier.

YunExpress carries a parcel out of China and hands it to a local carrier in
the destination country. From then on that carrier is the one that knows
where it is, and its own integration shows its full record. Whatever the
carrier does not accept simply stays listed here.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    CONF_CONTENTS,
    CONF_HAND_OFF,
    CONF_TRACKING_CODE,
    DEFAULT_HAND_OFF,
    DOCS_CARRIERS_URL,
    DOMAIN,
    HAND_OFF_CARRIERS,
    HAND_OFF_COVERED_BY,
    HAND_OFF_HOSTS,
    HAND_OFF_WITHOUT_ISSUE,
    SERVICE_TRACK_PARCEL,
)
from .parcels import NEW_ISSUE_URL

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# Hosts already reported as unknown this session, so each is logged once.
_unknown_hosts_warned: set[str] = set()


def issue_id(carrier_domain: str) -> str:
    """One Repair issue per carrier domain."""
    return f"carrier_not_set_up_{carrier_domain}"


def async_clear_issues(hass: HomeAssistant) -> None:
    """Drop every carrier issue, once the YunExpress entry is gone."""
    for domain in HAND_OFF_CARRIERS:
        ir.async_delete_issue(hass, DOMAIN, issue_id(domain))


def _host_domain(host: str) -> str | None:
    """Return the carrier domain whose site ``host`` is, else ``None``."""
    host = host.lower().rstrip(".")
    for suffix, domain in HAND_OFF_HOSTS.items():
        if host == suffix or host.endswith(f".{suffix}"):
            return domain
    return None


def last_mile_target(parcel: dict[str, Any]) -> tuple[str, str] | None:
    """Return ``(carrier domain, its tracking code)`` for this parcel, else ``None``.

    The local carrier's own number is the record's ``TrackingNumber``, also
    where its site is only a generic home page; which carrier it is follows
    from the host of that site, because the name beside it is often missing.
    """
    raw = parcel.get("raw") or {}
    info = raw.get("TrackInfo") or {}
    code = info.get("TrackingNumber")
    url = (raw.get("last_mile") or {}).get("url")
    if not isinstance(code, str) or not code.strip() or not isinstance(url, str):
        return None
    host = urlparse(url).hostname
    if not host:
        return None
    domain = _host_domain(host)
    if domain is None:
        if host not in _unknown_hosts_warned:
            _unknown_hosts_warned.add(host)
            _LOGGER.warning(
                "YunExpress handed a parcel to a local carrier whose site (%s)"
                " we cannot match to an integration yet, so it stays tracked"
                " here. If that carrier has an integration in this suite,"
                " report the site name (not the tracking code): %s",
                host,
                NEW_ISSUE_URL,
            )
        return None
    return domain, code.strip()


class HandOff:
    """What was handed over, and the calls to do it."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Remember the entry; the stored state is read on first use."""
        self._hass = hass
        self._entry = entry
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.hand_off.{entry.entry_id}"
        )
        self._loaded = False
        # YunExpress code -> {"domain": carrier domain, "code": the carrier's
        #                     own code, "since": ISO time of the hand-off}
        self._handed: dict[str, dict[str, str]] = {}
        # Codes the carrier refused this session; retried only after a reload.
        self._failed: set[str] = set()

    @property
    def _started(self) -> bool:
        """Whether Home Assistant is done starting (``is_running`` is true earlier)."""
        return self._hass.state is CoreState.running

    @property
    def enabled(self) -> bool:
        """Whether the user wants parcels handed off."""
        return bool(self._entry.options.get(CONF_HAND_OFF, DEFAULT_HAND_OFF))

    @property
    def handed(self) -> dict[str, dict[str, str]]:
        """The handed-off codes (diagnostics only)."""
        return self._handed

    async def async_load(self) -> None:
        """Read the stored hand-offs; once."""
        if self._loaded:
            return
        stored = await self._store.async_load() or {}
        self._handed = dict(stored.get("handed", {}))
        self._loaded = True

    async def _save(self) -> None:
        await self._store.async_save({"handed": self._handed})

    async def async_remove(self) -> None:
        """Forget the stored state when the entry is removed."""
        await self._store.async_remove()

    async def async_skipped(self, tracked: set[str]) -> set[str]:
        """Return the tracked codes not to fetch nor show: they were handed off.

        A code the user no longer tracks is forgotten; with the option off
        every hand-off is forgotten, so those parcels show here again.
        """
        await self.async_load()
        kept = (
            {code: v for code, v in self._handed.items() if code in tracked}
            if self.enabled
            else {}
        )
        if kept != self._handed:
            self._handed = kept
            await self._save()
        return set(self._handed)

    async def _track(self, domain: str, code: str, contents: str | None) -> bool:
        """Hand a code to the carrier; ``False`` when the carrier refused it."""
        data = {CONF_TRACKING_CODE: code}
        # The parcel is hidden here once handed off, so the carrier keeps the text.
        if contents:
            data[CONF_CONTENTS] = contents
        try:
            await self._hass.services.async_call(
                domain, SERVICE_TRACK_PARCEL, data, blocking=True
            )
        except (HomeAssistantError, vol.Invalid) as err:
            # vol.Invalid: an older release of the carrier whose schema does not
            # take one of the fields yet, which is no HomeAssistantError.
            _LOGGER.warning(
                "The %s integration did not accept tracking code %s (%s)."
                " Add it there by hand if you want it tracked by %s; it stays"
                " tracked here until then.",
                domain,
                code,
                err,
                domain,
            )
            return False
        return True

    def _covered(self, domain: str) -> bool:
        """Whether an account-based integration already lists this carrier's parcels."""
        return any(
            self._hass.config_entries.async_entries(other)
            for other in HAND_OFF_COVERED_BY.get(domain, ())
        )

    def _sync_issues(self, needed: set[str]) -> None:
        """Raise an issue for a missing carrier; clear it once the carrier is there.

        An issue is never cleared because its parcels went away: a user who
        ignored it would be nagged again by the next such parcel.
        """
        for domain, (name, slug) in HAND_OFF_CARRIERS.items():
            if domain in HAND_OFF_WITHOUT_ISSUE:
                continue
            if self._hass.services.has_service(
                domain, SERVICE_TRACK_PARCEL
            ) or self._covered(domain):
                ir.async_delete_issue(self._hass, DOMAIN, issue_id(domain))
            elif domain in needed:
                url = f"{DOCS_CARRIERS_URL}#{slug}"
                ir.async_create_issue(
                    self._hass,
                    DOMAIN,
                    issue_id(domain),
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="carrier_not_set_up",
                    translation_placeholders={"carrier": name, "url": url},
                    learn_more_url=url,
                )

    async def async_process(
        self, entries: list[tuple[str, dict[str, Any]]]
    ) -> set[str]:
        """Hand parcels over; return the YunExpress codes handed off just now.

        ``entries`` pairs each published parcel with the code it is tracked
        under here. A delivered parcel is never handed off.
        """
        if not self.enabled:
            # The issue itself offers turning this off as the way out.
            async_clear_issues(self._hass)
            return set()
        if not self._started:
            return set()
        needed: set[str] = set()
        handed_now: set[str] = set()
        for code, parcel in entries:
            if parcel["delivered"] or code in self._failed or code in self._handed:
                continue
            target = last_mile_target(parcel)
            if target is None:
                continue
            domain, carrier_code = target
            if not self._hass.services.has_service(domain, SERVICE_TRACK_PARCEL):
                needed.add(domain)
            elif await self._track(domain, carrier_code, parcel.get("contents")):
                self._handed[code] = {
                    "domain": domain,
                    "code": carrier_code,
                    "since": dt_util.utcnow().isoformat(),
                }
                handed_now.add(code)
            else:
                self._failed.add(code)
        self._sync_issues(needed)
        if handed_now:
            await self._save()
        return handed_now
