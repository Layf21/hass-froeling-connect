"""Platform for Fröling Connect integration."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import aiohttp
from froeling.datamodels.timewindow import TimeWindowPhase, TimeWindows, Weekday
from froeling.exceptions import (
    AuthenticationError,
    FacilityNotFoundError,
    NetworkError,
    ParsingError,
)

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTRIBUTION, CONF_SEND_CHANGES
from .coordinator import (
    FroelingConnectConfigEntry,
    FroelingConnectDataUpdateCoordinator,
)

binary_sensor_deviceclass_mapping = {}

_MINUTES_PER_DAY = 24 * 60
_MINUTES_PER_WEEK = 7 * _MINUTES_PER_DAY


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
            continue  # Use switch instead
        if param.parameter_type != "NumValueObject":
            continue
        if param.min_val == "0" and param.max_val == "1" and param.unit == "":
            entities.append(FroelingConnectBinarySensor(coordinator, idx))

    for idx in coordinator.data.time_windows:
        entities.append(FroelingConnectTimeWindows(coordinator, idx))

    async_add_entities(entities)


def _active_and_next_change(
    timewindows: TimeWindows, now: datetime
) -> tuple[bool, datetime | None]:
    """Return whether `now` is inside a phase, and when that next changes.

    Works in minutes since Monday 00:00 local time. The week is repeated on
    both sides and touching phases are merged, so phases running past
    midnight (or from Sunday into Monday) count as one.
    """
    weekdays = list(Weekday)
    intervals = sorted(
        (
            shift + weekdays.index(day.weekday) * _MINUTES_PER_DAY + start,
            shift + weekdays.index(day.weekday) * _MINUTES_PER_DAY + end,
        )
        for shift in (-_MINUTES_PER_WEEK, 0, _MINUTES_PER_WEEK)
        for day in timewindows.days
        for phase in day.phases
        for start, end in [
            (
                phase.start_hour * 60 + phase.start_minute,
                phase.end_hour * 60 + phase.end_minute,
            )
        ]
    )
    merged: list[tuple[int, int]] = []
    for start, end in intervals:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))

    now_minute = now.weekday() * _MINUTES_PER_DAY + now.hour * 60 + now.minute
    active = any(start <= now_minute < end for start, end in merged)
    # A real change happens within a week; boundaries further out only come
    # from the repeated weeks (e.g. a schedule that is always on).
    next_boundary = min(
        (
            b
            for interval in merged
            for b in interval
            if now_minute < b <= now_minute + _MINUTES_PER_WEEK
        ),
        default=None,
    )
    if next_boundary is None:
        return active, None
    return active, now.replace(second=0, microsecond=0) + timedelta(
        minutes=next_boundary - now_minute
    )


class FroelingConnectBinarySensor(
    CoordinatorEntity[FroelingConnectDataUpdateCoordinator], BinarySensorEntity
):
    """Representation of a BinarySensor."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FroelingConnectDataUpdateCoordinator,
        idx: tuple[int, str, str],
    ) -> None:
        """Initialize binary_sensor platform for Froeling Connect integration."""
        super().__init__(coordinator, context=idx)

        self._idx = idx  # (facility_id, component_id, parameter_id)

        parameter = coordinator.data.parameters[idx]
        component = coordinator.components[idx[0]][idx[1]]
        self.parameter = parameter
        self.component = component

        self._attr_name = parameter.display_name
        self._attr_unique_id = f"{idx[0]}_{idx[1]}_{idx[2]}"
        self.entity_id = generate_entity_id(
            "binary_sensor.{}",
            f"{idx[0]}_{component.display_name}_{parameter.name}",
            hass=coordinator.hass,
        )

        self._attr_device_info = self.coordinator.component_device_info[
            (self._idx[0], self._idx[1])
        ]

        self._attr_is_on = parameter.value == "1"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        parameter = self.coordinator.data.parameters[self._idx]
        self._attr_is_on = parameter.value == "1"
        self.parameter = parameter

        self.async_write_ha_state()


class FroelingConnectTimeWindows(
    CoordinatorEntity[FroelingConnectDataUpdateCoordinator], BinarySensorEntity
):
    """Binary sensor that is on while the current time is inside a time window."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FroelingConnectDataUpdateCoordinator,
        idx: tuple[int, str],
    ) -> None:
        """Initialize TimeWindow binary sensor for Froeling Connect integration."""
        super().__init__(coordinator, context=idx)

        self._idx = idx  # (facility_id, component_id)
        # so no concurrent writes overwrite each other
        self._write_lock = asyncio.Lock()
        self._next_change: datetime | None = None
        self._unsub_next_change: CALLBACK_TYPE | None = None

        self.timewindows = coordinator.data.time_windows[idx]
        self.component = coordinator.components[idx[0]][idx[1]]

        self._attr_name = "Time Window"
        self._attr_unique_id = f"{idx[0]}_{idx[1]}_timewindows"
        self.entity_id = generate_entity_id(
            "binary_sensor.{}",
            f"{idx[0]}_{self.component.display_name}_timewindows",
            hass=coordinator.hass,
        )

        self._attr_device_info = self.coordinator.component_device_info[
            (self._idx[0], self._idx[1])
        ]

        self._set_value()

    async def async_added_to_hass(self) -> None:
        """Start the timer for the next phase boundary."""
        await super().async_added_to_hass()
        self._schedule_next_change()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel the phase boundary timer."""
        if self._unsub_next_change:
            self._unsub_next_change()
            self._unsub_next_change = None
        await super().async_will_remove_from_hass()

    async def set_timewindows(
        self, timewindows: dict[str, list[dict[str, int]]]
    ) -> None:
        """Service callback to set new timewindows."""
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
                facility = await self.coordinator.froeling.get_facility(
                    self._idx[0]
                )  # Could be removed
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
            self.coordinator.data.time_windows[self._idx] = new_timewindows
            self._handle_coordinator_update()
        await self.coordinator.async_request_refresh()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._update_state()

    @callback
    def _update_state(self, _now: datetime | None = None) -> None:
        self._set_value()
        self._schedule_next_change()
        self.async_write_ha_state()

    @callback
    def _schedule_next_change(self) -> None:
        if self._unsub_next_change:
            self._unsub_next_change()
            self._unsub_next_change = None
        if self._next_change is not None:
            self._unsub_next_change = async_track_point_in_time(
                self.hass, self._update_state, self._next_change
            )

    def _set_value(self) -> None:
        self.timewindows = self.coordinator.data.time_windows[self._idx]
        self._attr_is_on, self._next_change = _active_and_next_change(
            self.timewindows, dt_util.now()
        )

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
        """Return the timewindows and when the state next changes."""
        return {
            "timewindows": self._timewindows_to_attr(),
            "next_change": self._next_change,
        }
