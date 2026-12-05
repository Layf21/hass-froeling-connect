"""Platform for Fröling Connect integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import generate_entity_id
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION, CONF_SEND_CHANGES
from .coordinator import (
    FroelingConnectConfigEntry,
    FroelingConnectDataUpdateCoordinator,
)
from .notification_coordinator import (
    FroelingNotificationCoordinator,
    facility_device_info,
    is_problem,
    latest,
)

binary_sensor_deviceclass_mapping = {}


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

    entities.extend(
        FroelingUnreadProblemBinarySensor(coordinator.notifications, fid)
        for fid in coordinator.facility_ids
    )

    async_add_entities(entities)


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


class FroelingUnreadProblemBinarySensor(
    CoordinatorEntity[FroelingNotificationCoordinator], BinarySensorEntity
):
    """Binary sensor that is on while the latest problem notification is unread.

    Only the latest warning/error/alarm counts, so a backlog of older unread
    problems does not keep the sensor on, and newer info notifications do not
    hide an unread problem. The API has no "resolved" state: the sensor turns off
    once that notification is marked as read (or a newer, read problem arrives).
    """

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True
    _attr_translation_key = "unread_problem"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(
        self, coordinator: FroelingNotificationCoordinator, facility_id: int
    ) -> None:
        """Initialize the unread problem binary sensor."""
        super().__init__(coordinator)
        self._facility_id = facility_id
        self._attr_unique_id = f"{facility_id}_notifications_unread_problem"
        self._attr_device_info = facility_device_info(facility_id)

    @property
    def is_on(self) -> bool:
        """Return True if the latest warning/error/alarm is unread."""
        if self.coordinator.data is None:
            return False
        notes = self.coordinator.data.by_facility.get(self._facility_id, [])
        note = latest(n for n in notes if is_problem(n))
        return note is not None and note.unread is True
