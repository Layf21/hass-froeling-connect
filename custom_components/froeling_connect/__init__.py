"""The Fröling Connect integration."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .const import PLATFORMS
from .coordinator import (
    FroelingConnectConfigEntry,
    FroelingConnectDataUpdateCoordinator,
    get_scan_interval,
)


async def async_setup_entry(
    hass: HomeAssistant, entry: FroelingConnectConfigEntry
) -> bool:
    """Set up Fröling Connect from a config entry."""

    coordinator = FroelingConnectDataUpdateCoordinator(hass, entry.entry_id)
    await coordinator.async_setup()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: FroelingConnectConfigEntry
) -> None:
    """Reload on changed entry data, apply a changed polling interval directly."""
    coordinator = entry.runtime_data
    if coordinator.needs_reload(entry):
        # Reauth or reconfigure changed the data (a token renewed by the client
        # itself does not count, see FroelingConnectDataUpdateCoordinator).
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    interval = get_scan_interval(entry)
    if coordinator.update_interval == interval:
        return
    coordinator.update_interval = interval
    # Refreshing reschedules the next update with the new interval.
    await coordinator.async_request_refresh()


async def async_unload_entry(
    hass: HomeAssistant, entry: FroelingConnectConfigEntry
) -> bool:
    """Unload a config entry."""

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
