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
from homeassistant.const import CONF_LANGUAGE, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, LOGGER

REQUEST_DELAY = 0.5
"""Seconds to wait between component requests (rate limit)."""

type FroelingConnectConfigEntry = ConfigEntry[FroelingConnectDataUpdateCoordinator]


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
            update_interval=timedelta(seconds=60),
        )

        self.update_interval = timedelta(seconds=30)
        self.components: dict[int, dict[str, Component]] = {}
        self.data = FroelingConnectCoordinatorData({})
        self.component_device_info: dict[tuple[int, str], DeviceInfo] = {}

    async def async_setup(self) -> None:
        """Set up the coordinator."""
        self.froeling = Froeling(
            username=self.config_entry.data[CONF_USERNAME],
            password=self.config_entry.data[CONF_PASSWORD],
            token=self.config_entry.data[CONF_TOKEN],
            auto_reauth=False,
            language=self.config_entry.data[CONF_LANGUAGE],
            logger=LOGGER,
            clientsession=async_create_clientsession(self.hass),
        )

        try:
            facilities: list[Facility] = await self.froeling.get_facilities()
            for facility in facilities:
                facility_device_id = self._register_facility_device_info(facility)
                components = await facility.get_components()
                for component in components:
                    if component:
                        self.component_device_info[
                            (component.facility_id, component.component_id)
                        ] = self._register_component_device(
                            component, facility_device_id
                        )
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
                        await asyncio.sleep(REQUEST_DELAY)
                        for parameter in parameters.values():
                            parameters_out[
                                (fid, component.component_id, parameter.id)
                            ] = parameter
            return FroelingConnectCoordinatorData(parameters=parameters_out)
        except AuthenticationError as e:
            raise ConfigEntryAuthFailed from e
        except NetworkError as e:
            raise UpdateFailed(repr(e)) from e

    def _register_facility_device_info(self, facility: Facility) -> str:
        """Register the facility device and return its device id."""
        device_registry = dr.async_get(self.hass)

        device = device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id,
            identifiers={(DOMAIN, "facility", facility.facility_id)},
            name=facility.name,
            manufacturer="Fröling",
            model=f"{facility.name} {facility.facility_generation}",
            # model_id=facility.facility_id, # Only sometimes breaks?
            serial_number=str(facility.equipment_number),
        )
        return device.id

    def _register_component_device(
        self, component: Component, facility_device_id: str
    ) -> DeviceInfo:
        """Register a component device below its facility device.

        The link is set with ``via_device_id`` through ``async_update_device``,
        which every supported Home Assistant version accepts. ``via_device`` in
        the device info is deprecated, and ``via_device_id`` in the device info
        is only accepted from Home Assistant 2026.8.

        The fields are kept as a plain dict and passed to the registry and to
        ``DeviceInfo`` separately: ``DeviceInfo`` is a dataclass from Home
        Assistant 2026.12 and unpacking it is deprecated there, while older
        versions have no ``as_dict()``.
        """
        fields = self._component_device_fields(component)
        device_registry = dr.async_get(self.hass)
        device = device_registry.async_get_or_create(
            config_entry_id=self.config_entry.entry_id, **fields
        )
        if device.via_device_id != facility_device_id:
            device_registry.async_update_device(
                device.id, via_device_id=facility_device_id
            )
        return DeviceInfo(**fields)

    def _component_device_fields(self, component: Component) -> dict[str, Any]:
        return {
            "identifiers": {
                (DOMAIN, "component", component.facility_id, component.component_id)
            },
            "name": component.display_name,
            "manufacturer": "Fröling",
            "model": component.type,
            # "model_id": component.sub_type,
            "serial_number": component.component_id,
        }

    def _check_unregistered_parameters(self) -> None:
        """Detect and log parameters not covered by this component."""

        def is_boolean(param: Parameter) -> bool:
            return param.min_val == "0" and param.max_val == "1" and param.unit == ""

        def filter_sensor(param: Parameter) -> bool:
            return (
                param.parameter_type in ("NumValueObject", "StringValueObject")
                and not param.editable
                and not is_boolean(param)
            )

        def filter_binary_sensor(param: Parameter) -> bool:
            return (
                param.parameter_type == "NumValueObject"
                and not param.editable
                and is_boolean(param)
            )

        def filter_number(param: Parameter) -> bool:
            return (
                param.parameter_type == "NumValueObject"
                and bool(param.editable)
                and not is_boolean(param)
            )

        def filter_select(param: Parameter) -> bool:
            return (
                param.parameter_type == "StringValueObject"
                and bool(param.editable)
                and bool(param.string_list_key_values)
            )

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
