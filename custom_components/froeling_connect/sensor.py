"""Platform for Fröling Connect integration."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
from froeling.datamodels.timewindow import TimeWindowPhase, TimeWindows, Weekday
from froeling.exceptions import (
    AuthenticationError,
    FacilityNotFoundError,
    NetworkError,
    ParsingError,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import StrEnum, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_SEND_CHANGES
from .coordinator import (
    FroelingConnectConfigEntry,
    FroelingConnectDataUpdateCoordinator,
)

device_class_unit_mapping: dict[
    str, tuple[SensorDeviceClass | None, StrEnum | None]
] = {
    "°C": (SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
    "°F": (SensorDeviceClass.TEMPERATURE, UnitOfTemperature.FAHRENHEIT),
    "h": (SensorDeviceClass.DURATION, UnitOfTime.HOURS),
    "": (None, None),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FroelingConnectConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add Froeling Connect entities from a config_entry."""
    coordinator = entry.runtime_data

    entities = []
    for idx, param in coordinator.data.parameters.items():
        if param.editable and entry.data[CONF_SEND_CHANGES]:
            continue  # Use number instead
        if param.parameter_type not in ("NumValueObject", "StringValueObject"):
            continue  # Not yet implemented, likely a timestamp
        if param.min_val == "0" and param.max_val == "1" and param.unit == "":
            continue  # Use binary_sensor instead
        entities.append(FroelingConnectSensor(coordinator, idx))

    for idx in coordinator.data.time_windows:
        entities.append(FroelingConnectTimeWindows(coordinator, idx))

    async_add_entities(entities)


class FroelingConnectTimeWindows(
    CoordinatorEntity[FroelingConnectDataUpdateCoordinator], SensorEntity
):
    """Representation of a TimeWindow Sensor."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FroelingConnectDataUpdateCoordinator,
        idx: tuple[int, str],
    ) -> None:
        """Initialize TimeWindow sensor for Froeling Connect integration."""
        super().__init__(coordinator, context=idx)

        self._idx = idx  # (facility_id, component_id)
        # Serializes set_timewindows calls: each one reads the current windows,
        # changes some days and writes all 7 back, so concurrent calls would
        # otherwise overwrite each other.
        self._write_lock = asyncio.Lock()

        self.timewindows = coordinator.data.time_windows[idx]
        self.component = coordinator.components[idx[0]][idx[1]]

        self._attr_name = "Time windows"
        self._attr_unique_id = f"{idx[0]}_{idx[1]}_timewindows"
        self.entity_id = generate_entity_id(
            "sensor.{}",
            f"{idx[0]}_{self.component.display_name}_timewindows",
            hass=coordinator.hass,
        )

        self._attr_device_info = self.coordinator.component_device_info[
            (self._idx[0], self._idx[1])
        ]

        self._set_value()

    async def set_timewindows(
        self, timewindows: dict[str, list[dict[str, int]]]
    ) -> None:
        """Set timewindows for Froeling Connect facilities.

        The argument name must match the service schema key, since HA passes
        service data as keyword arguments.
        """
        if not self.coordinator.config_entry.data[CONF_SEND_CHANGES]:
            raise ServiceValidationError(
                f"Sending changes is disabled for {self.coordinator.config_entry.title}. "
                "Enable it by reconfiguring the integration."
            )
        async with self._write_lock:
            try:
                new_timewindows = self._timewindows_from_attr(timewindows)
            except ValueError as e:
                raise ServiceValidationError(f"Invalid timewindows: {e}") from e
            try:
                facility = await self.coordinator.froeling.get_facility(self._idx[0]) # Could be removed
                await facility.update_time_windows(new_timewindows)
            except AuthenticationError as e:
                self.coordinator.config_entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    "Fröling Connect rejected the login. Please reauthenticate the integration."
                ) from e
            except (
                NetworkError,
                ParsingError,
                FacilityNotFoundError,
                aiohttp.ClientError,
                TimeoutError,
            ) as e:
                raise HomeAssistantError(
                    f"Could not update time windows: {str(e) or type(e).__name__}"
                ) from e
            # Optimistic: the next call must build on this write, even before the refresh lands.
            self.coordinator.data.time_windows[self._idx] = new_timewindows
            self._handle_coordinator_update()
        await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._set_value()
        self.async_write_ha_state()

    def _set_value(self) -> None:
        self.timewindows = self.coordinator.data.time_windows[self._idx]
        self._attr_native_value = "ok" if self.timewindows else None

    def _timewindows_to_attr(self) -> dict[str, list[dict[str, int]]]:
        return {
            d.weekday.value.lower(): [
                {
                    "start_hour": p.start_hour,
                    "start_minute": p.start_minute,
                    "end_hour": p.end_hour,
                    "end_minute": p.end_minute,
                }
                for p in d.phases
            ]
            for d in self.timewindows.days
        }

    def _timewindows_from_attr(
        self, attr_data: dict[str, list[dict[str, int]]]
    ) -> TimeWindows:
        """Build TimeWindows from the attribute format (inverse of _timewindows_to_attr).

        Day ids are taken from the current timewindows. Days missing from
        attr_data are left unchanged. Raises ValueError on invalid or
        overlapping phases.
        """
        new_timewindows = self.timewindows
        for weekday_key, phases in attr_data.items():
            day = self.timewindows[Weekday(weekday_key.upper())]
            new_phases = [
                TimeWindowPhase.from_hm(
                    p["start_hour"], p["start_minute"], p["end_hour"], p["end_minute"]
                )
                for p in phases
            ]
            new_timewindows = new_timewindows.with_day(day.replace_phases(new_phases))
        return new_timewindows

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the timewindows."""
        return {"timewindows": self._timewindows_to_attr()}


class FroelingConnectSensor(
    CoordinatorEntity[FroelingConnectDataUpdateCoordinator], SensorEntity
):
    """Representation of a Sensor."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FroelingConnectDataUpdateCoordinator,
        idx: tuple[int, str, str],
    ) -> None:
        """Initialize temperature sensor for Froeling Connect integration."""
        super().__init__(coordinator, context=idx)

        self._idx = idx  # (facility_id, component_id, parameter_id)

        parameter = coordinator.data.parameters[idx]
        component = coordinator.components[idx[0]][idx[1]]
        self.parameter = parameter
        self.component = component

        self._attr_name = parameter.display_name
        self._attr_unique_id = f"{idx[0]}_{idx[1]}_{idx[2]}"
        self.entity_id = generate_entity_id(
            "sensor.{}",
            f"{idx[0]}_{component.display_name}_{parameter.name}",
            hass=coordinator.hass,
        )

        if parameter.parameter_type == "NumValueObject":
            self._attr_suggested_display_precision = 0
            if parameter.unit in device_class_unit_mapping:
                cls, unit = device_class_unit_mapping[parameter.unit]
                self._attr_device_class = cls
                self._attr_native_unit_of_measurement = unit
            elif parameter.unit:
                self._attr_native_unit_of_measurement = parameter.unit
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif parameter.parameter_type == "StringValueObject":
            self._attr_device_class = SensorDeviceClass.ENUM
            if parameter.string_list_key_values is None:
                raise ValueError(
                    "Parameter of type StringValueObject must have string_list_key_values"
                )
            self._attr_options = list(parameter.string_list_key_values.values())

        self._attr_device_info = self.coordinator.component_device_info[
            (self._idx[0], self._idx[1])
        ]

        self._set_value()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._set_value()
        self.async_write_ha_state()

    def _set_value(self) -> None:
        parameter = self.coordinator.data.parameters[self._idx]

        if (
            parameter.string_list_key_values
            and str(parameter.value) in parameter.string_list_key_values
        ):
            self._attr_native_value = parameter.string_list_key_values[
                str(parameter.value)
            ]
        else:
            self._attr_native_value = parameter.value
