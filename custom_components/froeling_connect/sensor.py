"""Platform for Fröling Connect integration."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from froeling.datamodels import NotificationOverview
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import ATTRIBUTION, CONF_SEND_CHANGES
from .coordinator import (
    FroelingConnectConfigEntry,
    FroelingConnectDataUpdateCoordinator,
)
from .notification_coordinator import (
    FroelingNotificationCoordinator,
    facility_device_info,
    is_connection_lost,
    latest,
    latest_problem,
    latest_shown,
    notification_attributes,
    notification_text,
    recent_notifications,
    state_text,
)

device_class_unit_mapping: dict[str, str] = {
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

    notifications = coordinator.notifications
    for fid in coordinator.facility_ids:
        entities.append(FroelingLastNotificationSensor(notifications, fid))
        entities.append(FroelingLastProblemSensor(notifications, fid))
        entities.append(FroelingUnreadNotificationsSensor(notifications, fid))
        entities.append(FroelingLastConnectionLostSensor(notifications, fid))

    async_add_entities(entities)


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


class FroelingNotificationSensorBase(
    CoordinatorEntity[FroelingNotificationCoordinator], SensorEntity
):
    """Base class for notification sensors of a facility."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: FroelingNotificationCoordinator,
        facility_id: int,
        unique_id_suffix: str,
    ) -> None:
        """Initialize a notification sensor."""
        super().__init__(coordinator)
        self._facility_id = facility_id
        self._attr_unique_id = f"{facility_id}_notifications_{unique_id_suffix}"
        self._attr_device_info = facility_device_info(facility_id)

    def _notifications(self) -> list[NotificationOverview]:
        """Return the notifications assigned to this facility."""
        if self.coordinator.data is None:
            return []
        return self.coordinator.data.by_facility.get(self._facility_id, [])


class FroelingLastNotificationSensor(FroelingNotificationSensorBase):
    """Sensor showing the text of the latest notification.

    Connection losses are skipped: they happen almost nightly and Fröling never
    reports the reconnect (see the "last connection loss" sensor instead).
    """

    _attr_translation_key = "last_notification"
    _unrecorded_attributes = frozenset({"message", "solutions", "recent_notifications"})

    def __init__(
        self, coordinator: FroelingNotificationCoordinator, facility_id: int
    ) -> None:
        """Initialize the last notification sensor."""
        super().__init__(coordinator, facility_id, "last")

    def _bodies(self) -> dict[int, str]:
        """Return the known notification bodies."""
        return self.coordinator.data.bodies if self.coordinator.data else {}

    @property
    def native_value(self) -> str | None:
        """Return the text (body, else subject) of the latest notification."""
        note = latest_shown(self._notifications())
        if note is None:
            return None
        return state_text(notification_text(note, self._bodies()))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return attributes of the latest notification."""
        note = latest_shown(self._notifications())
        if note is None:
            return None
        bodies = self._bodies()
        solutions = self.coordinator.data.solutions if self.coordinator.data else {}
        return {
            **notification_attributes(note, bodies, solutions),
            "recent_notifications": recent_notifications(
                self._notifications(), bodies, solutions
            ),
        }


class FroelingLastProblemSensor(FroelingNotificationSensorBase):
    """Sensor showing the text of the latest warning, error or alarm.

    Unlike the last notification sensor, later info notifications do not replace
    it. Connection losses are skipped as well. The API has no "resolved" state,
    so the sensor keeps showing the latest problem until a newer one arrives.
    """

    _attr_translation_key = "last_problem"
    _unrecorded_attributes = frozenset({"message", "solutions"})

    def __init__(
        self, coordinator: FroelingNotificationCoordinator, facility_id: int
    ) -> None:
        """Initialize the last problem sensor."""
        super().__init__(coordinator, facility_id, "last_problem")

    def _bodies(self) -> dict[int, str]:
        """Return the known notification bodies."""
        return self.coordinator.data.bodies if self.coordinator.data else {}

    @property
    def native_value(self) -> str | None:
        """Return the text (body, else subject) of the latest problem."""
        note = latest_problem(self._notifications())
        if note is None:
            return None
        return state_text(notification_text(note, self._bodies()))

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return attributes of the latest problem."""
        note = latest_problem(self._notifications())
        if note is None:
            return None
        solutions = self.coordinator.data.solutions if self.coordinator.data else {}
        return notification_attributes(note, self._bodies(), solutions)


class FroelingUnreadNotificationsSensor(FroelingNotificationSensorBase):
    """Sensor counting unread notifications."""

    _attr_translation_key = "unread_notifications"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: FroelingNotificationCoordinator, facility_id: int
    ) -> None:
        """Initialize the unread notifications sensor."""
        super().__init__(coordinator, facility_id, "unread")

    @property
    def native_value(self) -> int:
        """Return the number of unread notifications."""
        return sum(1 for n in self._notifications() if n.unread is True)


class FroelingLastConnectionLostSensor(FroelingNotificationSensorBase):
    """Timestamp of the latest "lost connection to the Connect server" notification.

    Fröling only reports the loss, never the reconnect, so this is a timestamp
    and not a connectivity state.
    """

    _attr_translation_key = "last_connection_lost"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, coordinator: FroelingNotificationCoordinator, facility_id: int
    ) -> None:
        """Initialize the last connection loss sensor."""
        super().__init__(coordinator, facility_id, "last_connection_lost")

    @property
    def native_value(self) -> datetime | None:
        """Return when the latest connection loss was reported."""
        note = latest(n for n in self._notifications() if is_connection_lost(n))
        return dt_util.as_utc(note.date) if note and note.date else None
