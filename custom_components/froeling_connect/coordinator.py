"""Froeling Connect coordinator."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

from froeling import Component, Facility, Froeling, Parameter
from froeling.exceptions import AuthenticationError, NetworkError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_LANGUAGE,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

type FroelingConnectConfigEntry = ConfigEntry[FroelingConnectDataUpdateCoordinator]


def get_scan_interval(entry: ConfigEntry) -> timedelta:
    """Return the configured polling interval, clamped to the allowed range."""
    try:
        seconds = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    except (TypeError, ValueError):
        seconds = DEFAULT_SCAN_INTERVAL
    return timedelta(seconds=min(max(seconds, MIN_SCAN_INTERVAL), MAX_SCAN_INTERVAL))


@dataclass
class FroelingConnectCoordinatorData:
    """Data Type of FroelingConnectDataUpdateCoordinator's data."""

    parameters: dict[tuple[int, str, str], Parameter]


class FroelingConnectDataUpdateCoordinator(
    DataUpdateCoordinator[FroelingConnectCoordinatorData]
):
    """Froeling Connect data updata coordinator."""

    config_entry: FroelingConnectConfigEntry
    froeling: Froeling

    def __init__(self, hass: HomeAssistant, name: str) -> None:
        """Initialize the Froeling Connect coordinator."""
        super().__init__(
            hass,
            LOGGER,
            name=name,
            update_interval=timedelta(seconds=DEFAULT_SCAN_INTERVAL),
        )
        if self.config_entry is not None:
            self.update_interval = get_scan_interval(self.config_entry)
        self.components: dict[int, dict[str, Component]] = {}
        self.data = FroelingConnectCoordinatorData({})
        self.component_device_info: dict[tuple[int, str], DeviceInfo] = {}
        # Entry data this coordinator runs with. Changes made elsewhere (reauth,
        # reconfigure) need a reload, see `needs_reload`.
        self.entry_data: dict[str, Any] = (
            dict(self.config_entry.data) if self.config_entry is not None else {}
        )

    def needs_reload(self, entry: ConfigEntry) -> bool:
        """Return True if the entry data changed since setup (not by this client)."""
        return dict(entry.data) != self.entry_data

    @callback
    def _async_store_token(self, token: str) -> None:
        """Persist a token the client renewed itself (tokens expire after 12 h)."""
        LOGGER.debug("Access token renewed")
        data = {**self.config_entry.data, CONF_TOKEN: token}
        # Update the snapshot first: the update listener runs immediately and
        # must not reload for a token this client already uses.
        self.entry_data = dict(data)
        self.hass.config_entries.async_update_entry(self.config_entry, data=data)

    async def async_setup(self) -> None:
        """Set up the coordinator."""
        # An expired token (after 12 h) is renewed with the stored credentials
        # and the request is repeated once, without reloading the integration.
        # Only if that fails, AuthenticationError starts the reauth flow.
        self.froeling = Froeling(
            username=self.config_entry.data[CONF_USERNAME],
            password=self.config_entry.data[CONF_PASSWORD],
            token=self.config_entry.data[CONF_TOKEN],
            auto_reauth=True,
            token_callback=self._async_store_token,
            language=self.config_entry.data[CONF_LANGUAGE],
            logger=LOGGER,
            clientsession=async_create_clientsession(self.hass),
        )

        try:
            facilities: list[Facility] = await self.froeling.get_facilities()
            for facility in facilities:
                self._register_facility_device_info(facility)
                components = await facility.get_components()
                for component in components:
                    if component:
                        self.component_device_info[
                            (component.facility_id, component.component_id)
                        ] = self._get_component_device_info(component)
                component_dict = {c.component_id: c for c in components if c}
                self.components[facility.facility_id] = component_dict
        except AuthenticationError as e:
            raise ConfigEntryAuthFailed from e

        await self.async_config_entry_first_refresh()
        self._check_unregistered_parameters()

    async def _async_update_data(self) -> FroelingConnectCoordinatorData:
        """Fetch data from Froeling API."""
        try:
            async with asyncio.timeout(10):
                parameters_out = {}
                for fid, components in self.components.items():
                    for component in components.values():
                        parameters = await component.update()
                        LOGGER.debug("Pulling %s", component.display_name)
                        await asyncio.sleep(0.5)  # Ratelimit
                        for parameter in parameters.values():
                            parameters_out[
                                (fid, component.component_id, parameter.id)
                            ] = parameter
            return FroelingConnectCoordinatorData(parameters=parameters_out)
        except AuthenticationError as e:
            raise ConfigEntryAuthFailed from e
        except NetworkError as e:
            raise UpdateFailed(repr(e)) from e

    def _register_facility_device_info(self, facility: Facility) -> None:
        device_registry = dr.async_get(self.hass)

        device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, "facility", facility.facility_id)},
            name=facility.name,
            manufacturer="Fröling",
            model=f"{facility.name} {facility.facility_generation}",
            # model_id=facility.facility_id, # Only sometimes breaks?
            serial_number=str(facility.equipment_number),
        )

    def _get_component_device_info(self, component: Component) -> DeviceInfo:
        return DeviceInfo(
            identifiers={
                (DOMAIN, "component", component.facility_id, component.component_id)
            },
            name=component.display_name,
            manufacturer="Fröling",
            model=component.type,
            # model_id=component.sub_type,
            serial_number=component.component_id,
            via_device=(DOMAIN, "facility", component.facility_id),
        )

    def _check_unregistered_parameters(self) -> None:
        """Detect and log parameters not covered by this component."""

        def filter_sensor(param: Parameter) -> bool:
            if (
                param.parameter_type not in ("NumValueObject", "StringValueObject")
                or param.editable
            ):
                return False
            if param.min_val == "0" and param.max_val == "1" and param.unit == "":
                return False
            return True

        def filter_binary_sensor(param: Parameter) -> bool:
            if param.parameter_type != "NumValueObject" or param.editable:
                return False
            if param.min_val == "0" and param.max_val == "1" and param.unit == "":
                return True
            return False

        def filter_number(param: Parameter) -> bool:
            if param.parameter_type != "NumValueObject" or not param.editable:
                return False
            if param.min_val == "0" and param.max_val == "1" and param.unit == "":
                return False
            return True

        def filter_select(param: Parameter) -> bool:
            if (
                param.parameter_type != "StringValueObject"
                or not param.editable
                or not param.string_list_key_values
            ):
                return False
            return True

        for (_, cid, _), p in self.data.parameters.items():
            sensor = filter_sensor(p)
            binary_sensor = filter_binary_sensor(p)
            number = filter_number(p)
            select = filter_select(p)
            count = sum((sensor, binary_sensor, number, select))
            if count == 0:
                lvl = logging.DEBUG
                msg = "Parameter %s.%s.%s[%s] not registered. type: %s, editable: %s, min: %s, max: %s, unit: %s, slkv: %s"
            elif count > 1:
                lvl = logging.WARNING
                msg = f"Parameter %s.%s.%s[%s] registered multiple times {(sensor, binary_sensor, number, select)}. type: %s, editable: %s, min: %s, max: %s, unit: %s, slkv: %s"
            else:
                continue
            LOGGER.log(
                lvl,
                msg,
                p.facility_id,
                cid,
                p.id,
                p.name,
                p.parameter_type,
                p.editable,
                p.min_val,
                p.max_val,
                p.unit,
                bool(p.string_list_key_values),
            )
