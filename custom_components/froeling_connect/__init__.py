"""The Fröling Connect integration."""

from __future__ import annotations

from froeling.datamodels.timewindow import Weekday
import voluptuous as vol

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, PLATFORMS
from .coordinator import (
    FroelingConnectConfigEntry,
    FroelingConnectDataUpdateCoordinator,
)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_SET_TIMEWINDOWS = "set_timewindows"


def _int_range(lo: int, hi: int) -> vol.All:
    return vol.All(vol.Coerce(int), vol.Range(min=lo, max=hi))


_PHASE_SCHEMA = vol.Schema(
    {
        vol.Required("start_hour"): _int_range(0, 24),
        vol.Required("start_minute"): _int_range(0, 59),
        vol.Required("end_hour"): _int_range(0, 24),
        vol.Required("end_minute"): _int_range(0, 59),
    }
)
SET_TIMEWINDOWS_SCHEMA = {
    vol.Required("timewindows"): vol.All(
        vol.Schema({vol.Optional(w.value.lower()): [_PHASE_SCHEMA] for w in Weekday}),
        vol.Length(min=1, msg="at least one weekday is required"),
    ),
}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's entity services."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_TIMEWINDOWS,
        entity_domain=Platform.BINARY_SENSOR,
        schema=SET_TIMEWINDOWS_SCHEMA,
        func="set_timewindows",
    )
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: FroelingConnectConfigEntry
) -> bool:
    """Set up Fröling Connect from a config entry."""

    coordinator = FroelingConnectDataUpdateCoordinator(hass, entry.entry_id)
    await coordinator.async_setup()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: FroelingConnectConfigEntry
) -> bool:
    """Unload a config entry."""

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
