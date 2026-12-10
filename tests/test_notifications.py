"""Tests for the Fröling Connect notification entities."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from froeling.exceptions import AuthenticationError, NetworkError, ParsingError
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.froeling_connect.const import DOMAIN

from .conftest import (
    FACILITY_ID,
    load_json,
    make_notification,
    make_notifications,
    new_notification_raw,
    setup_integration,
)

LAST_SENSOR = "sensor.testanlage_last_notification"
UNREAD_SENSOR = "sensor.testanlage_unread_notifications"
PROBLEM_BINARY_SENSOR = "binary_sensor.testanlage_unread_warning_fault"
EVENT_ENTITY = "event.testanlage_notification"

NOTIFICATION_ENTITIES = (
    LAST_SENSOR,
    UNREAD_SENSOR,
    PROBLEM_BINARY_SENSOR,
    EVENT_ENTITY,
)


async def refresh_notifications(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Trigger a refresh of the notification coordinator."""
    await entry.runtime_data.notifications.async_refresh()
    await hass.async_block_till_done()


def set_notifications(client: MagicMock, raws: list[dict[str, Any]]) -> None:
    """Make the mocked API return the given raw notifications."""
    client.get_notifications.side_effect = None
    client.get_notifications.return_value = make_notifications(raws)


def fired_events(
    events: list[Event], previous_state: str | None = None
) -> list[dict[str, Any]]:
    """Return the attributes of every event fired by the event entity.

    Every fired event produces a new, strictly increasing timestamp state, so
    a state change only counts as a fired event if its timestamp differs from
    the last known timestamp (availability changes restore the old one).
    """
    fired: list[dict[str, Any]] = []
    last = previous_state
    for event in events:
        if event.data["entity_id"] != EVENT_ENTITY:
            continue
        new_state = event.data["new_state"]
        if new_state is None or new_state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            continue
        if new_state.state != last:
            fired.append(dict(new_state.attributes))
            last = new_state.state
    return fired


# --- Entity creation -------------------------------------------------------


async def test_notification_entities_created_with_expected_ids(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """All four notification entities exist with the documented entity ids."""
    for entity_id in NOTIFICATION_ENTITIES:
        assert hass.states.get(entity_id) is not None, entity_id


async def test_notification_entities_have_unique_ids_and_facility_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Notification entities use the spec unique_ids and the facility device."""
    entity_registry = er.async_get(hass)
    device_registry = dr.async_get(hass)
    facility_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "facility", FACILITY_ID), init_integration.entry_id
    )
    assert facility_device is not None

    expected = {
        LAST_SENSOR: f"{FACILITY_ID}_notifications_last",
        UNREAD_SENSOR: f"{FACILITY_ID}_notifications_unread",
        PROBLEM_BINARY_SENSOR: f"{FACILITY_ID}_notifications_unread_problem",
        EVENT_ENTITY: f"{FACILITY_ID}_notifications_event",
    }
    for entity_id, unique_id in expected.items():
        entry = entity_registry.async_get(entity_id)
        assert entry is not None, entity_id
        assert entry.unique_id == unique_id
        assert entry.device_id == facility_device.id


async def test_event_entity_exposes_event_types(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The event entity offers exactly the documented event types."""
    state = hass.states.get(EVENT_ENTITY)
    assert state.attributes["event_types"] == [
        "info",
        "warning",
        "error",
        "alarm",
        "unknown",
    ]


# --- Event firing ----------------------------------------------------------


async def test_no_event_at_startup_for_existing_notifications(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Notifications already present at startup do not fire events."""
    assert hass.states.get(EVENT_ENTITY).state == STATE_UNKNOWN


async def test_no_event_on_refresh_without_new_notifications(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
) -> None:
    """A refresh returning only already known notifications fires nothing."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    await refresh_notifications(hass, init_integration)

    assert fired_events(events) == []
    assert hass.states.get(EVENT_ENTITY).state == STATE_UNKNOWN


async def test_new_notification_fires_one_event_with_payload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A new notification id fires exactly one event with type and payload."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    set_notifications(
        mock_froeling, [*initial_notifications_raw, new_notification_raw()]
    )

    await refresh_notifications(hass, init_integration)

    fired = fired_events(events)
    assert len(fired) == 1
    attrs = fired[0]
    assert attrs["event_type"] == "warning"
    assert attrs["notification_id"] == 1003
    assert attrs["code"] == 42
    assert attrs["severity"] == "warning"
    assert attrs["timestamp"] == "2026-12-01T08:30:00+01:00"
    assert attrs["unread"] is True
    assert attrs["message"] == "Aschebox voll, bitte entleeren"

    state = hass.states.get(EVENT_ENTITY)
    assert state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)
    assert state.attributes["notification_id"] == 1003


async def test_new_notification_not_fired_again_on_next_refresh(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A refresh with unchanged data does not re-fire an already fired event."""
    set_notifications(
        mock_froeling, [*initial_notifications_raw, new_notification_raw()]
    )
    await refresh_notifications(hass, init_integration)
    state_after_first = hass.states.get(EVENT_ENTITY).state
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    await refresh_notifications(hass, init_integration)

    assert fired_events(events, state_after_first) == []
    assert hass.states.get(EVENT_ENTITY).state == state_after_first


async def test_multiple_new_notifications_fire_oldest_first(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """Several new notifications fire one event each, oldest first."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    newer = new_notification_raw(
        id=1005, notificationDate="2026-12-03T10:00:00+01:00", notificationType="INFO"
    )
    older = new_notification_raw(
        id=1004, notificationDate="2026-12-02T10:00:00+01:00", notificationType="ALARM"
    )
    set_notifications(mock_froeling, [newer, *initial_notifications_raw, older])

    await refresh_notifications(hass, init_integration)

    fired = fired_events(events)
    assert [a["notification_id"] for a in fired] == [1004, 1005]
    assert [a["event_type"] for a in fired] == ["alarm", "info"]


@pytest.mark.parametrize("notification_type", ["MAINTENANCE", None])
async def test_unknown_notification_type_fires_unknown_event(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
    notification_type: str | None,
) -> None:
    """A notification type outside the known set maps to event type unknown."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    set_notifications(
        mock_froeling,
        [
            *initial_notifications_raw,
            new_notification_raw(notificationType=notification_type),
        ],
    )

    await refresh_notifications(hass, init_integration)

    fired = fired_events(events)
    assert len(fired) == 1
    assert fired[0]["event_type"] == "unknown"


# --- Facility assignment ---------------------------------------------------


async def test_notification_without_facility_assigned_to_single_facility(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A notification with facility_id None belongs to the only facility."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    set_notifications(
        mock_froeling,
        [*initial_notifications_raw, new_notification_raw(facilityId=None)],
    )

    await refresh_notifications(hass, init_integration)

    fired = fired_events(events)
    assert len(fired) == 1
    assert fired[0]["notification_id"] == 1003
    assert hass.states.get(LAST_SENSOR).state == "Aschebox voll, bitte entleeren"
    assert hass.states.get(UNREAD_SENSOR).state == "1"


async def test_notification_for_unknown_facility_is_dropped(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A notification for a facility not in this account is ignored."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    set_notifications(
        mock_froeling,
        [*initial_notifications_raw, new_notification_raw(facilityId=99999)],
    )

    await refresh_notifications(hass, init_integration)

    assert fired_events(events) == []
    assert hass.states.get(LAST_SENSOR).state == "Kesseltemperatur zu niedrig"
    assert hass.states.get(UNREAD_SENSOR).state == "0"
    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_OFF


async def test_notification_without_id_is_ignored(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A notification without an id neither fires nor appears in sensors."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    set_notifications(
        mock_froeling, [*initial_notifications_raw, new_notification_raw(id=None)]
    )

    await refresh_notifications(hass, init_integration)

    assert fired_events(events) == []
    assert hass.states.get(LAST_SENSOR).state == "Kesseltemperatur zu niedrig"


# --- Last notification sensor ----------------------------------------------


async def test_last_notification_sensor_shows_newest_notification(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The last notification sensor reflects the newest notification by date."""
    state = hass.states.get(LAST_SENSOR)
    assert state.state == "Kesseltemperatur zu niedrig"
    assert state.attributes["notification_id"] == 1002
    assert state.attributes["code"] == 7
    assert state.attributes["severity"] == "error"
    assert state.attributes["timestamp"] == "2026-11-10T18:15:00+01:00"
    assert state.attributes["unread"] is False
    assert state.attributes["message"] == "Kesseltemperatur zu niedrig"


async def test_last_notification_sensor_unknown_without_notifications(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_froeling: MagicMock
) -> None:
    """Without any notification the last notification sensor has no value."""
    set_notifications(mock_froeling, [])

    await setup_integration(hass, config_entry)

    assert hass.states.get(LAST_SENSOR).state == STATE_UNKNOWN
    assert hass.states.get(UNREAD_SENSOR).state == "0"
    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_OFF


async def test_long_subject_truncated_in_state_full_in_attribute(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_froeling: MagicMock
) -> None:
    """Subjects over 255 chars are truncated in state but kept in full in message."""
    long_subject = "Aschebox voll, bitte entleeren. " * 10
    assert len(long_subject) > 255
    set_notifications(mock_froeling, [new_notification_raw(subject=long_subject)])

    await setup_integration(hass, config_entry)

    state = hass.states.get(LAST_SENSOR)
    assert len(state.state) == 255
    assert state.state == long_subject[:254] + "…"
    assert state.attributes["message"] == long_subject


# --- Unread count and problem binary sensor --------------------------------


async def test_unread_sensor_counts_unread_notifications(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_froeling: MagicMock
) -> None:
    """The unread sensor counts only unread notifications of the facility."""
    set_notifications(
        mock_froeling,
        [
            new_notification_raw(id=2001, unread=True),
            new_notification_raw(id=2002, unread=True, notificationType="INFO"),
            new_notification_raw(id=2003, unread=False),
            new_notification_raw(id=2004, unread=True, facilityId=99999),
        ],
    )

    await setup_integration(hass, config_entry)

    assert hass.states.get(UNREAD_SENSOR).state == "2"


async def test_unread_sensor_updates_on_refresh(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """The unread count follows the data of the latest refresh."""
    assert hass.states.get(UNREAD_SENSOR).state == "0"
    set_notifications(
        mock_froeling, [*initial_notifications_raw, new_notification_raw()]
    )

    await refresh_notifications(hass, init_integration)

    assert hass.states.get(UNREAD_SENSOR).state == "1"


@pytest.mark.parametrize(
    ("notification_type", "unread", "expected"),
    [
        ("INFO", True, STATE_OFF),
        ("WARNING", True, STATE_ON),
        ("WARNING", False, STATE_OFF),
        ("ERROR", True, STATE_ON),
        ("ALARM", True, STATE_ON),
    ],
)
async def test_unread_problem_binary_sensor(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
    notification_type: str,
    unread: bool,
    expected: str,
) -> None:
    """The problem sensor is on only for unread warnings, errors and alarms."""
    set_notifications(
        mock_froeling,
        [new_notification_raw(notificationType=notification_type, unread=unread)],
    )

    await setup_integration(hass, config_entry)

    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == expected


# --- Error handling --------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        NetworkError("Server error", 500, "https://example.invalid", ""),
        ParsingError("Invalid JSON", "{", 0, "https://example.invalid"),
        TimeoutError(),
    ],
    ids=["network", "parsing", "timeout"],
)
async def test_failed_refresh_makes_entities_unavailable(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    error: Exception,
) -> None:
    """A failed notification refresh marks the notification entities unavailable."""
    mock_froeling.get_notifications.side_effect = error

    await refresh_notifications(hass, init_integration)

    for entity_id in NOTIFICATION_ENTITIES:
        assert hass.states.get(entity_id).state == STATE_UNAVAILABLE, entity_id


async def test_recovery_after_failure_does_not_refire_known_notifications(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """After a failed refresh, already known notifications are not fired again."""
    notifications = [*initial_notifications_raw, new_notification_raw()]
    set_notifications(mock_froeling, notifications)
    await refresh_notifications(hass, init_integration)
    state_before_failure = hass.states.get(EVENT_ENTITY).state
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    mock_froeling.get_notifications.side_effect = NetworkError(
        "Server error", 500, "https://example.invalid", ""
    )
    await refresh_notifications(hass, init_integration)
    assert hass.states.get(EVENT_ENTITY).state == STATE_UNAVAILABLE

    set_notifications(mock_froeling, notifications)
    await refresh_notifications(hass, init_integration)

    assert fired_events(events, state_before_failure) == []
    for entity_id in NOTIFICATION_ENTITIES:
        assert hass.states.get(entity_id).state != STATE_UNAVAILABLE, entity_id
    assert hass.states.get(EVENT_ENTITY).state == state_before_failure


async def test_new_notification_after_recovery_fires_once(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A notification arriving while the API failed fires once after recovery."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_froeling.get_notifications.side_effect = NetworkError(
        "Server error", 500, "https://example.invalid", ""
    )
    await refresh_notifications(hass, init_integration)

    set_notifications(
        mock_froeling, [*initial_notifications_raw, new_notification_raw()]
    )
    await refresh_notifications(hass, init_integration)

    fired = fired_events(events)
    assert [a["notification_id"] for a in fired] == [1003]


async def test_authentication_error_starts_reauth_flow(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    mock_reauth_step: None,
) -> None:
    """An authentication error while fetching notifications starts reauth."""
    mock_froeling.get_notifications.side_effect = AuthenticationError("expired")

    await refresh_notifications(hass, init_integration)

    flows = list(init_integration.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1


async def test_notification_failure_does_not_block_setup(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_froeling: MagicMock
) -> None:
    """The integration loads even if the first notification fetch fails."""
    mock_froeling.get_notifications.side_effect = NetworkError(
        "Server error", 500, "https://example.invalid", ""
    )

    await setup_integration(hass, config_entry)

    assert hass.states.get(EVENT_ENTITY).state == STATE_UNAVAILABLE


async def test_notification_missing_from_one_response_does_not_refire(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A known notification that is briefly missing from the API is not new again."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    set_notifications(mock_froeling, [])
    await refresh_notifications(hass, init_integration)
    set_notifications(mock_froeling, initial_notifications_raw)
    await refresh_notifications(hass, init_integration)

    assert fired_events(events) == []


async def test_notification_created_while_first_fetch_failed_fires(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """If the first fetch fails, notifications created after setup still fire.

    Notifications that existed before setup are not reported.
    """
    mock_froeling.get_notifications.side_effect = NetworkError(
        "Server error", 500, "https://example.invalid", ""
    )
    await setup_integration(hass, config_entry)
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    created_after_setup = new_notification_raw(
        notificationDate=dt_util.utcnow().isoformat()
    )
    set_notifications(mock_froeling, [*initial_notifications_raw, created_after_setup])
    await refresh_notifications(hass, config_entry)

    fired = fired_events(events)
    assert [a["notification_id"] for a in fired] == [1003]


async def test_unread_problem_binary_sensor_ignores_type_case(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """A lowercase notification type is recognised as a problem."""
    set_notifications(
        mock_froeling, [new_notification_raw(notificationType="warning", unread=True)]
    )

    await refresh_notifications(hass, init_integration)

    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_ON


async def test_mixed_naive_and_aware_dates_are_sorted(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A date without timezone offset does not break sorting (taken as UTC)."""
    naive = new_notification_raw(notificationDate="2026-12-02T08:30:00")
    set_notifications(mock_froeling, [*initial_notifications_raw, naive])

    await refresh_notifications(hass, init_integration)

    state = hass.states.get(LAST_SENSOR)
    assert state.attributes["notification_id"] == 1003


# --- Pure helpers ----------------------------------------------------------


def test_latest_returns_newest_notification() -> None:
    """latest() picks the newest notification by date, then id."""
    from custom_components.froeling_connect.notification_coordinator import (
        latest,
    )

    initial = load_json("notifications_initial.json")
    notes = make_notifications(
        [
            *initial,
            new_notification_raw(id=3001, notificationDate=None),
            new_notification_raw(id=3002),
            new_notification_raw(id=3003),
        ]
    )

    assert latest(notes).id == 3003
    assert latest([make_notification(new_notification_raw(notificationDate=None))])
    assert latest([]) is None


def test_problem_types() -> None:
    """PROBLEM_TYPES contains warnings, errors and alarms but not infos."""
    from custom_components.froeling_connect.notification_coordinator import (
        PROBLEM_TYPES,
    )

    assert frozenset({"WARNING", "ERROR", "ALARM"}) == PROBLEM_TYPES
