"""YunExpress parcel tracker custom component for Home Assistant."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.start import async_at_started

from .api import YunExpressApiClient
from .const import PLATFORMS
from .contents import ContentsStore
from .coordinator import YunExpressCoordinator
from .handoff import HandOff, async_clear_issues
from .services import async_setup_services, async_unload_services

_LOGGER = logging.getLogger(__name__)


@dataclass
class YunExpressData:
    """Runtime data attached to the YunExpress config entry."""

    client: YunExpressApiClient
    coordinator: YunExpressCoordinator
    # The options as last applied, so an entry write that changed no option
    # is not mistaken for an options edit — see _async_options_updated.
    options: Mapping[str, object] = field(default_factory=dict)


type YunExpressConfigEntry = ConfigEntry[YunExpressData]


async def async_setup_entry(hass: HomeAssistant, entry: YunExpressConfigEntry) -> bool:
    """Set up YunExpress from a config entry."""
    # No auth: YunExpress tracking is public, so the HA-managed session is fine.
    client = YunExpressApiClient(async_get_clientsession(hass))
    coordinator = YunExpressCoordinator(hass, client, entry)

    await coordinator.contents_store.async_load()

    # Fetch initial data here, before forwarding to platforms. Raising
    # ConfigEntryNotReady from a forwarded platform is too late for HA to catch
    # cleanly (it logs a warning and half-sets-up the entry); doing the first
    # refresh here lets a transient failure fail the whole entry so HA retries
    # it with backoff.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = YunExpressData(
        client=client, coordinator=coordinator, options=dict(entry.options)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Apply option changes (added/removed parcels, history) live via a
    # coordinator refresh — no reload — so per-parcel sensors appear and
    # disappear immediately. The update listener does NOT reload, so it does
    # not trip the config-entry-listener deprecation. This is also the resume
    # path after polling fully suspended (Section 2.1): adding a parcel back
    # triggers this refresh, which recomputes the tier and re-arms scheduling.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    async_setup_services(hass)

    if hass.state is not CoreState.running:
        # A carrier may register track_parcel only late in startup, so the
        # hand-off waits for it; without this it waits for the next poll.
        # async_at_started, not bus.async_listen_once: unsubscribing a
        # one-time listener that already fired logs an error on reload.
        async def _async_started(_: HomeAssistant) -> None:
            if coordinator.hand_off.enabled:
                await coordinator.async_request_refresh()

        entry.async_on_unload(async_at_started(hass, _async_started))

    return True


async def _async_options_updated(
    hass: HomeAssistant, entry: YunExpressConfigEntry
) -> None:
    """Apply changed options by refreshing the coordinator.

    Home Assistant notifies an update listener on *every* ``async_update_entry``,
    not just an options edit, so the options are compared first. A carrier whose
    coordinator persists something onto the entry (a rotated token, a learned
    identifier) would otherwise poll on that write's cadence — and
    ``async_request_refresh`` goes straight past the "Enable polling for
    updates" system option, which only gates the *scheduled* refresh.
    """
    data = entry.runtime_data
    if entry.options == data.options:
        return
    data.options = dict(entry.options)
    await data.coordinator.async_request_refresh()


async def async_remove_entry(hass: HomeAssistant, entry: YunExpressConfigEntry) -> None:
    """Delete what was stored for the removed entry, and its carrier issues."""
    await ContentsStore(hass, entry.entry_id).async_remove()
    await HandOff(hass, entry).async_remove()
    async_clear_issues(hass)


async def async_unload_entry(hass: HomeAssistant, entry: YunExpressConfigEntry) -> bool:
    """Unload the YunExpress config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    # Single-instance integration (single_config_entry), so the services can
    # always go when the entry unloads.
    async_unload_services(hass)
    return True
