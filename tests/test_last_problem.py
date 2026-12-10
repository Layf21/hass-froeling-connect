"""Tests for the last warning/fault sensor."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.froeling_connect.const import DOMAIN
from custom_components.froeling_connect.notification_coordinator import (
    RECENT_NOTIFICATIONS,
)
from custom_components.froeling_connect.sensor import FroelingLastProblemSensor

from .conftest import FACILITY_ID, new_notification_raw, setup_integration
from .test_notification_details import (
    SOLUTIONS,
    body_with_description,
    details_with_solutions,
    generic_raw,
)
from .test_notifications import (
    LAST_SENSOR,
    refresh_notifications,
    set_notifications,
)

LAST_PROBLEM_SENSOR = "sensor.testanlage_last_warning_fault"


def info_raw(notification_id: int, day: int) -> dict:
    """Return an info notification on the given day of November 2026."""
    return new_notification_raw(
        id=notification_id,
        subject=f"Info {notification_id}",
        notificationType="INFO",
        errorId=None,
        unread=False,
        notificationDate=f"2026-11-{day:02d}T08:00:00+01:00",
    )


async def test_entity_with_unique_id_on_facility_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The sensor has the documented entity id and belongs to the facility."""
    entry = er.async_get(hass).async_get(LAST_PROBLEM_SENSOR)
    assert entry is not None
    assert entry.unique_id == f"{FACILITY_ID}_notifications_last_problem"
    facility_device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "facility", FACILITY_ID), init_integration.entry_id
    )
    assert entry.device_id == facility_device.id


async def test_shows_newest_problem(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The sensor shows the newest warning/error/alarm with its attributes."""
    state = hass.states.get(LAST_PROBLEM_SENSOR)
    assert state.state == "Kesseltemperatur zu niedrig"
    assert state.attributes["notification_id"] == 1002
    assert state.attributes["code"] == 7
    assert state.attributes["severity"] == "error"
    assert state.attributes["timestamp"] == "2026-11-10T18:15:00+01:00"
    assert "recent_notifications" not in state.attributes


async def test_newer_info_does_not_replace_problem(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict],
) -> None:
    """A newer info notification changes the last notification, not this sensor."""
    set_notifications(mock_froeling, [*initial_notifications_raw, info_raw(1010, 20)])

    await refresh_notifications(hass, init_integration)

    assert hass.states.get(LAST_SENSOR).state == "Info 1010"
    assert hass.states.get(LAST_PROBLEM_SENSOR).state == "Kesseltemperatur zu niedrig"


async def test_newer_problem_replaces_problem(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict],
) -> None:
    """A newer warning becomes the last problem."""
    set_notifications(
        mock_froeling, [*initial_notifications_raw, new_notification_raw()]
    )

    await refresh_notifications(hass, init_integration)

    state = hass.states.get(LAST_PROBLEM_SENSOR)
    assert state.state == "Aschebox voll, bitte entleeren"
    assert state.attributes["severity"] == "warning"
    assert state.attributes["unread"] is True


@pytest.mark.parametrize("notification_type", ["WARNING", "alarm", "Error"])
async def test_problem_types_case_insensitive(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
    notification_type: str,
) -> None:
    """Warnings, errors and alarms count regardless of the case of the type."""
    set_notifications(
        mock_froeling, [new_notification_raw(notificationType=notification_type)]
    )

    await setup_integration(hass, config_entry)

    assert hass.states.get(LAST_PROBLEM_SENSOR).state == (
        "Aschebox voll, bitte entleeren"
    )


async def test_connection_loss_is_skipped(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict],
) -> None:
    """A newer connection loss (error without error id) is not a problem."""
    loss = new_notification_raw(
        id=1020,
        subject="Verbindung verloren",
        notificationType="ERROR",
        errorId=None,
        notificationDate="2026-11-20T02:00:00+01:00",
    )
    set_notifications(mock_froeling, [*initial_notifications_raw, loss])

    await setup_integration(hass, config_entry)

    assert hass.states.get(LAST_PROBLEM_SENSOR).attributes["notification_id"] == 1002


@pytest.mark.parametrize("only_info", [True, False])
async def test_unknown_without_problem(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
    only_info: bool,
) -> None:
    """Without any warning/error/alarm the sensor has no value."""
    set_notifications(mock_froeling, [info_raw(1010, 20)] if only_info else [])

    await setup_integration(hass, config_entry)

    state = hass.states.get(LAST_PROBLEM_SENSOR)
    assert state.state == STATE_UNKNOWN
    assert "notification_id" not in state.attributes


async def test_problem_outside_recent_gets_body_and_solutions(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """The details of an older problem are fetched once, then cached."""
    infos = [info_raw(1010 + i, 10 + i) for i in range(RECENT_NOTIFICATIONS + 1)]
    problem = generic_raw(1003, notificationDate="2026-11-01T08:00:00+01:00")
    mock_froeling.details_raw[1003] = details_with_solutions(1003)
    set_notifications(mock_froeling, [problem, *infos])

    await setup_integration(hass, config_entry)

    state = hass.states.get(LAST_PROBLEM_SENSOR)
    assert state.state == " ".join(body_with_description("Aschebox voll").split())
    assert state.attributes["solutions"] == SOLUTIONS
    assert "Beschreibung: Aschebox voll" in state.attributes["message"]
    recent_ids = [
        r["id"] for r in hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    ]
    assert 1003 not in recent_ids

    # The sensor states come first; the rest of the recent list follows on the
    # next refresh (at most MAX_DETAIL_FETCHES per refresh). Then all is cached.
    fetched = [c.args[0] for c in mock_froeling.get_notification.await_args_list]
    assert fetched[:2] == [infos[-1]["id"], 1003]
    await refresh_notifications(hass, config_entry)
    fetched = [c.args[0] for c in mock_froeling.get_notification.await_args_list]
    assert fetched.count(1003) == 1
    mock_froeling.get_notification.reset_mock()
    await refresh_notifications(hass, config_entry)
    mock_froeling.get_notification.assert_not_awaited()


async def test_problem_among_recent_is_not_fetched_twice(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """If the problem is among the recent notifications, no extra request is made."""
    set_notifications(mock_froeling, [generic_raw(1003), info_raw(1010, 20)])

    await setup_integration(hass, config_entry)

    fetched = [c.args[0] for c in mock_froeling.get_notification.await_args_list]
    assert sorted(fetched) == [1003, 1010]


async def test_long_text_not_recorded() -> None:
    """The full text and the solutions are not written to the recorder."""
    unrecorded = FroelingLastProblemSensor._unrecorded_attributes
    assert {"message", "solutions"} <= unrecorded
