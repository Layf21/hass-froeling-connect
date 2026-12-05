"""Tests for notification bodies (details) and the problem binary sensor logic."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from froeling.exceptions import AuthenticationError, NetworkError
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.froeling_connect.notification_coordinator import (
    MAX_DETAIL_FETCHES,
)

from .conftest import new_notification_raw, setup_integration
from .test_notifications import (
    LAST_SENSOR,
    NOTIFICATION_ENTITIES,
    PROBLEM_BINARY_SENSOR,
    fired_events,
    refresh_notifications,
    set_notifications,
)

GENERIC_SUBJECT = "Fehler Testanlage (100000001)"
BODY = "Aschebox voll, bitte entleeren"


def details_raw(notification_id: int, body: str | None) -> dict[str, Any]:
    """Return a raw detail payload like the API's, including recipient data."""
    return {
        "id": notification_id,
        "subject": GENERIC_SUBJECT,
        "body": body,
        "notificationType": "ERROR",
        "notificationSubmissionStateDto": [
            {
                "id": 1,
                "recipient": "recipient@example.invalid",
                "type": "EMAIL",
                "submittedTo": "recipient@example.invalid",
                "submissionResult": "SUCCESS",
            },
            {
                "id": 2,
                "recipient": "secret-push-token",
                "type": "TOKEN",
                "submittedTo": "recipient@example.invalid",
                "submissionResult": "SUCCESS",
            },
        ],
    }


def generic_raw(notification_id: int = 1003, **overrides: Any) -> dict[str, Any]:
    """Return a notification with the generic subject Fröling uses for errors."""
    return new_notification_raw(
        id=notification_id,
        subject=GENERIC_SUBJECT,
        notificationType="ERROR",
        errorId=179,
        **overrides,
    )


# --- Body as text ----------------------------------------------------------


async def test_last_notification_shows_body_and_subject_attribute(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """The state is the body; the generic subject is kept as attribute."""
    mock_froeling.details_raw[1003] = details_raw(1003, BODY)
    set_notifications(mock_froeling, [*initial_notifications_raw, generic_raw()])

    await refresh_notifications(hass, init_integration)

    state = hass.states.get(LAST_SENSOR)
    assert state.state == BODY
    assert state.attributes["subject"] == GENERIC_SUBJECT
    assert state.attributes["message"] == BODY
    assert state.attributes["code"] == 179
    assert state.attributes["severity"] == "error"


async def test_event_payload_contains_body_and_subject(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A new notification fires with its body as message."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_froeling.details_raw[1003] = details_raw(1003, BODY)
    set_notifications(mock_froeling, [*initial_notifications_raw, generic_raw()])

    await refresh_notifications(hass, init_integration)

    fired = fired_events(events)
    assert len(fired) == 1
    assert fired[0]["event_type"] == "error"
    assert fired[0]["message"] == BODY
    assert fired[0]["subject"] == GENERIC_SUBJECT


async def test_multiline_body_is_one_line_in_state(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Line breaks are collapsed in the state but kept in the message attribute."""
    mock_froeling.details_raw[1003] = details_raw(
        1003, "Aschebox voll\r\nBitte entleeren\r\n"
    )
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    state = hass.states.get(LAST_SENSOR)
    assert state.state == "Aschebox voll Bitte entleeren"
    assert state.attributes["message"] == "Aschebox voll\nBitte entleeren"


async def test_long_body_truncated_in_state(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Bodies over 255 characters are truncated in the state only."""
    long_body = "Aschebox voll, bitte entleeren. " * 10
    mock_froeling.details_raw[1003] = details_raw(1003, long_body)
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    state = hass.states.get(LAST_SENSOR)
    assert len(state.state) == 255
    assert state.state.endswith("…")
    assert state.attributes["message"] == long_body.strip()


@pytest.mark.parametrize("body", [None, "", "   "])
async def test_missing_body_falls_back_to_subject(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    body: str | None,
) -> None:
    """Without a usable body the subject is shown."""
    mock_froeling.details_raw[1003] = details_raw(1003, body)
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    assert hass.states.get(LAST_SENSOR).state == GENERIC_SUBJECT


async def test_detail_fetch_failure_falls_back_to_subject(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """A failing detail request does not make the entities unavailable."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_froeling.get_notification.side_effect = NetworkError(
        "Server error", 500, "https://example.invalid", ""
    )
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    assert hass.states.get(LAST_SENSOR).state == GENERIC_SUBJECT
    fired = fired_events(events)
    assert [a["message"] for a in fired] == [GENERIC_SUBJECT]


async def test_detail_fetch_timeout_falls_back_to_subject(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """A timeout while fetching details keeps the entities available."""
    mock_froeling.get_notification.side_effect = TimeoutError
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    assert hass.states.get(LAST_SENSOR).state == GENERIC_SUBJECT


async def test_unexpected_detail_error_falls_back_to_subject(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """An unexpected error (e.g. a malformed payload) only loses the body."""
    mock_froeling.get_notification.side_effect = KeyError("errorReason")
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    assert hass.states.get(LAST_SENSOR).state == GENERIC_SUBJECT


async def test_detail_fetch_auth_error_starts_reauth(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    mock_reauth_step: None,
) -> None:
    """An authentication error while fetching details starts reauth."""
    mock_froeling.get_notification.side_effect = AuthenticationError("expired")
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    flows = list(init_integration.async_get_active_flows(hass, {SOURCE_REAUTH}))
    assert len(flows) == 1


async def test_recipient_data_never_exposed(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Recipient e-mails and push tokens from the details never reach HA states."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_froeling.details_raw[1003] = details_raw(1003, BODY)
    set_notifications(mock_froeling, [generic_raw()])

    await refresh_notifications(hass, init_integration)

    dumped = repr([hass.states.get(e).as_dict() for e in NOTIFICATION_ENTITIES])
    dumped += repr([e.data for e in events])
    assert "recipient@example.invalid" not in dumped
    assert "secret-push-token" not in dumped


# --- Request budget --------------------------------------------------------


async def test_details_fetched_once_per_notification(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Bodies are cached: repeated refreshes do not fetch details again."""
    mock_froeling.details_raw[1003] = details_raw(1003, BODY)
    set_notifications(mock_froeling, [generic_raw()])
    mock_froeling.get_notification.reset_mock()

    await refresh_notifications(hass, init_integration)
    await refresh_notifications(hass, init_integration)

    mock_froeling.get_notification.assert_awaited_once_with(1003)


async def test_startup_fetches_details_only_for_latest(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """With a large backlog, setup fetches only the latest notification's details."""
    backlog = [
        generic_raw(2000 + i, notificationDate=f"2026-10-{i + 1:02d}T08:00:00+01:00")
        for i in range(20)
    ]
    set_notifications(mock_froeling, backlog)

    await setup_integration(hass, config_entry)

    mock_froeling.get_notification.assert_awaited_once_with(2019)


async def test_detail_fetches_per_refresh_are_capped(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Many new notifications at once fetch at most MAX_DETAIL_FETCHES details."""
    burst = [
        generic_raw(3000 + i, notificationDate=f"2026-12-02T08:{i:02d}:00+01:00")
        for i in range(MAX_DETAIL_FETCHES + 3)
    ]
    set_notifications(mock_froeling, burst)
    mock_froeling.get_notification.reset_mock()

    await refresh_notifications(hass, init_integration)

    assert mock_froeling.get_notification.await_count == MAX_DETAIL_FETCHES
    # The newest (shown in the sensor) is always among the fetched ones.
    fetched = {c.args[0] for c in mock_froeling.get_notification.await_args_list}
    assert 3000 + MAX_DETAIL_FETCHES + 2 in fetched


# --- Problem binary sensor: only the latest notification counts -------------


async def test_old_unread_problems_do_not_keep_sensor_on(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """A backlog of unread errors is ignored once the latest problem is read."""
    backlog = [
        generic_raw(
            2000 + i,
            unread=True,
            notificationDate=f"2026-10-{i + 1:02d}T08:00:00+01:00",
        )
        for i in range(5)
    ]
    latest_problem_read = generic_raw(
        2100, unread=False, notificationDate="2026-11-30T08:00:00+01:00"
    )
    set_notifications(mock_froeling, [*backlog, latest_problem_read])

    await setup_integration(hass, config_entry)

    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_OFF


async def test_newer_info_does_not_hide_unread_problem(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """An info notification after an unread error keeps the sensor on."""
    unread_error = generic_raw(
        2000, unread=True, notificationDate="2026-11-30T08:00:00+01:00"
    )
    newer_info = new_notification_raw(
        id=2001,
        notificationType="INFO",
        unread=True,
        notificationDate="2026-11-30T09:00:00+01:00",
    )
    set_notifications(mock_froeling, [unread_error, newer_info])

    await setup_integration(hass, config_entry)

    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_ON


async def test_latest_unread_problem_turns_sensor_on_and_read_turns_off(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """The sensor follows the latest notification: on while unread, off once read."""
    set_notifications(
        mock_froeling, [*initial_notifications_raw, generic_raw(unread=True)]
    )
    await refresh_notifications(hass, init_integration)
    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_ON

    set_notifications(
        mock_froeling, [*initial_notifications_raw, generic_raw(unread=False)]
    )
    await refresh_notifications(hass, init_integration)
    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_OFF


# --- Connection losses (error without error id) -----------------------------

CONNECTION_LOST_SENSOR = "sensor.testanlage_last_connection_loss"


def connection_lost_raw(notification_id: int, date: str) -> dict[str, Any]:
    """Return a "lost connection to the Connect server" notification."""
    return new_notification_raw(
        id=notification_id,
        subject=GENERIC_SUBJECT,
        notificationType="ERROR",
        errorId=None,
        unread=True,
        notificationDate=date,
    )


async def test_connection_loss_fires_no_event_and_fetches_no_body(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """Connection losses do not fire events and need no detail request."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    # The newest notification overall, still no body is needed.
    older_loss = connection_lost_raw(4000, "2026-12-02T03:00:00+01:00")
    set_notifications(mock_froeling, [*initial_notifications_raw, older_loss])
    mock_froeling.get_notification.reset_mock()

    await refresh_notifications(hass, init_integration)

    assert fired_events(events) == []
    mock_froeling.get_notification.assert_not_awaited()


async def test_connection_loss_does_not_turn_problem_sensor_on(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """A newer unread connection loss neither counts nor hides a read problem."""
    read_warning = new_notification_raw(
        id=2000, unread=False, notificationDate="2026-12-01T08:00:00+01:00"
    )
    loss = connection_lost_raw(2001, "2026-12-02T03:00:00+01:00")
    set_notifications(mock_froeling, [read_warning, loss])

    await setup_integration(hass, config_entry)

    assert hass.states.get(PROBLEM_BINARY_SENSOR).state == STATE_OFF


async def test_last_connection_loss_sensor(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """The timestamp sensor shows the latest connection loss (in UTC)."""
    set_notifications(
        mock_froeling,
        [
            *initial_notifications_raw,
            connection_lost_raw(4000, "2026-12-01T03:00:00+01:00"),
            connection_lost_raw(4001, "2026-12-02T03:30:00+01:00"),
        ],
    )

    await setup_integration(hass, config_entry)

    assert hass.states.get(CONNECTION_LOST_SENSOR).state == "2026-12-02T02:30:00+00:00"


async def test_last_connection_loss_sensor_unknown_without_losses(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Without connection losses the sensor is unknown."""
    assert hass.states.get(CONNECTION_LOST_SENSOR).state == STATE_UNKNOWN


async def test_last_notification_skips_connection_losses(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A newer connection loss does not replace the last real notification."""
    set_notifications(
        mock_froeling,
        [
            *initial_notifications_raw,
            connection_lost_raw(4000, "2026-12-02T03:00:00+01:00"),
        ],
    )

    await refresh_notifications(hass, init_integration)

    state = hass.states.get(LAST_SENSOR)
    assert state.state == "Kesseltemperatur zu niedrig"
    assert state.attributes["notification_id"] == 1002


async def test_last_notification_unknown_with_only_connection_losses(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """With only connection losses the last notification sensor is unknown."""
    set_notifications(
        mock_froeling, [connection_lost_raw(4000, "2026-12-02T03:00:00+01:00")]
    )

    await setup_integration(hass, config_entry)

    assert hass.states.get(LAST_SENSOR).state == STATE_UNKNOWN
