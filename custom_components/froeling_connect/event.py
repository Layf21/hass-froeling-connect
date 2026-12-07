"""Event platform for Fröling Connect integration."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTRIBUTION
from .coordinator import FroelingConnectConfigEntry
from .notification_coordinator import (
    FroelingNotificationCoordinator,
    facility_device_info,
    is_connection_lost,
    notification_attributes,
)

PARALLEL_UPDATES = 0

EVENT_TYPES = ["info", "warning", "error", "alarm", "unknown"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FroelingConnectConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add Froeling Connect notification event entities from a config_entry."""
    coordinator = entry.runtime_data

    async_add_entities(
        FroelingNotificationEvent(coordinator.notifications, fid)
        for fid in coordinator.facility_ids
    )


def _event_type(notification_type: str | None) -> str:
    """Map a Froeling notification type to an event type."""
    if notification_type and (lowered := notification_type.lower()) in EVENT_TYPES:
        return lowered
    return "unknown"


class FroelingNotificationEvent(
    CoordinatorEntity[FroelingNotificationCoordinator], EventEntity
):
    """Event entity firing for each new Froeling notification of a facility."""

    _attr_attribution = ATTRIBUTION
    _attr_has_entity_name = True
    _attr_translation_key = "notification"
    _attr_event_types = EVENT_TYPES
    # The full notification text can be long; keep it out of the recorder.
    _unrecorded_attributes = frozenset({"message", "solutions"})

    def __init__(
        self, coordinator: FroelingNotificationCoordinator, facility_id: int
    ) -> None:
        """Initialize the notification event entity."""
        super().__init__(coordinator)
        self._facility_id = facility_id
        self._attr_unique_id = f"{facility_id}_notifications_event"
        self._attr_device_info = facility_device_info(facility_id)
        self._last_generation = self._current_generation()

    def _current_generation(self) -> int | None:
        """Return the generation of the coordinator's current data."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.generation

    async def async_added_to_hass(self) -> None:
        """Ignore data already present when the entity is added."""
        self._last_generation = self._current_generation()
        await super().async_added_to_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Fire events for notifications that are new since the last refresh."""
        data = self.coordinator.data
        # The coordinator also notifies listeners after failed refreshes, with
        # the previous (stale) data; only act on a new successful generation.
        if (
            self.coordinator.last_update_success
            and data is not None
            and data.generation != self._last_generation
        ):
            self._last_generation = data.generation
            # Connection losses are frequent and never resolved by a notification;
            # they are exposed by the "last connection loss" sensor instead.
            new = [
                n
                for n in data.new_by_facility.get(self._facility_id, [])
                if not is_connection_lost(n)
            ]
            for note in new:
                self._trigger_event(
                    _event_type(note.type),
                    notification_attributes(note, data.bodies, data.solutions),
                )
                self.async_write_ha_state()
            if new:
                return
        # Still write state so availability changes are reflected.
        self.async_write_ha_state()
