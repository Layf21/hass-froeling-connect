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

from custom_components.froeling_connect.event import FroelingNotificationEvent
from custom_components.froeling_connect.notification_coordinator import (
    MAX_DETAIL_FETCHES,
    RECENT_NOTIFICATIONS,
    parse_description,
)
from custom_components.froeling_connect.sensor import FroelingLastNotificationSensor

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
    defaults = {
        "id": notification_id,
        "subject": GENERIC_SUBJECT,
        "notificationType": "ERROR",
        "errorId": 179,
    }
    return new_notification_raw(**(defaults | overrides))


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


async def test_last_notification_state_is_description(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """With a description in the body, the state is just the description."""
    body = body_with_description("Check fuel\r\n outfeeder")
    mock_froeling.details_raw[1003] = details_raw(1003, body)
    set_notifications(mock_froeling, [*initial_notifications_raw, generic_raw()])

    await refresh_notifications(hass, init_integration)

    state = hass.states.get(LAST_SENSOR)
    assert state.state == "Check fuel outfeeder"
    assert state.attributes["message"] == body.replace("\r\n", "\n")
    assert state.attributes["subject"] == GENERIC_SUBJECT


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


async def test_startup_fetches_details_only_for_recent(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """With a large backlog, setup fetches only the recent notifications' details."""
    backlog = [
        generic_raw(2000 + i, notificationDate=f"2026-10-{i + 1:02d}T08:00:00+01:00")
        for i in range(20)
    ]
    set_notifications(mock_froeling, backlog)

    await setup_integration(hass, config_entry)

    fetched = [c.args[0] for c in mock_froeling.get_notification.await_args_list]
    assert fetched == [2019 - i for i in range(RECENT_NOTIFICATIONS)]

    # Cached: further refreshes fetch nothing again.
    mock_froeling.get_notification.reset_mock()
    await refresh_notifications(hass, config_entry)
    await refresh_notifications(hass, config_entry)
    mock_froeling.get_notification.assert_not_awaited()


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


# --- Recent notifications attribute ----------------------------------------


def body_with_description(description: str) -> str:
    """Return a body in the format Fröling sends."""
    return (
        "Heizung Schlegel (100000001)\r\n"
        "Fehler-ID: 173\r\n"
        f"Beschreibung: {description}\r\n"
        "Datum: 05.12.2026 07:44"
    )


def test_parse_description() -> None:
    """The description is the text between "Beschreibung:" and "Datum:"."""
    assert (
        parse_description(body_with_description("Aschebox voll,\r\n bitte entleeren"))
        == "Aschebox voll, bitte entleeren"
    )
    assert parse_description("Description: Ash box full Date: 05.12.2026") == (
        "Ash box full"
    )
    assert parse_description("Aschebox voll") is None
    assert parse_description("Beschreibung:  Datum: x") is None
    assert parse_description("") is None
    assert parse_description(None) is None


async def test_recent_notifications_attribute(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """The 5 newest notifications without connection losses, newest first."""
    raws = [
        new_notification_raw(
            id=5000 + i,
            subject=f"Betreff {i}",
            notificationType="WARNING" if i % 2 else "ERROR",
            errorId=100 + i,
            unread=i % 2 == 0,
            notificationDate=f"2026-12-0{i + 1}T08:00:00+01:00",
        )
        for i in range(7)
    ]
    # Newest of all, but a connection loss: not listed, not fetched.
    raws.append(connection_lost_raw(4000, "2026-12-09T03:00:00+01:00"))
    for i in range(7):
        mock_froeling.details_raw[5000 + i] = details_raw(
            5000 + i, body_with_description(f"Beschreibung {i}")
        )
    set_notifications(mock_froeling, raws)

    await setup_integration(hass, config_entry)

    recent = hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    assert recent == [
        {
            "id": 5000 + i,
            "timestamp": f"2026-12-0{i + 1}T08:00:00+01:00",
            "severity": "warning" if i % 2 else "error",
            "code": 100 + i,
            "subject": f"Betreff {i}",
            "description": f"Beschreibung {i}",
            "solutions": [],
            "unread": i % 2 == 0,
        }
        for i in range(6, 1, -1)
    ]
    fetched = {c.args[0] for c in mock_froeling.get_notification.await_args_list}
    assert fetched == {5002, 5003, 5004, 5005, 5006}


async def test_recent_notifications_unread_updates_without_fetch(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Read state comes from the overview: changing it needs no detail request."""
    raw = generic_raw(unread=True)
    mock_froeling.details_raw[1003] = details_raw(1003, body_with_description("X"))
    set_notifications(mock_froeling, [raw])
    await setup_integration(hass, config_entry)
    mock_froeling.get_notification.reset_mock()

    set_notifications(mock_froeling, [raw | {"unread": False}])
    await refresh_notifications(hass, config_entry)

    recent = hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    assert recent[0]["unread"] is False
    assert recent[0]["description"] == "X"
    mock_froeling.get_notification.assert_not_awaited()


async def test_recent_notifications_description_from_same_code(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Without own body, the description of the same code is used, else None."""
    older = generic_raw(1001, errorId=173, notificationDate="2026-12-01T08:00:00+01:00")
    newer = generic_raw(1002, errorId=173, notificationDate="2026-12-02T08:00:00+01:00")
    other = generic_raw(1003, errorId=179, notificationDate="2026-12-03T08:00:00+01:00")
    mock_froeling.details_raw[1001] = details_raw(
        1001, body_with_description("Aschebox voll, bitte entleeren")
    )
    failing = {1002, 1003}
    fetch = mock_froeling.get_notification.side_effect

    async def _get_notification(notification_id: int) -> Any:
        if notification_id in failing:
            raise NetworkError("boom", 500, "", "")
        return await fetch(notification_id)

    mock_froeling.get_notification.side_effect = _get_notification
    set_notifications(mock_froeling, [older, newer, other])

    await setup_integration(hass, config_entry)

    recent = hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    assert [(r["id"], r["description"]) for r in recent] == [
        (1003, None),
        (1002, "Aschebox voll, bitte entleeren"),
        (1001, "Aschebox voll, bitte entleeren"),
    ]

    # Failed fetches are retried on the next refresh.
    failing.clear()
    mock_froeling.details_raw[1003] = details_raw(
        1003, body_with_description("Aschebox zu lange offen")
    )
    await refresh_notifications(hass, config_entry)

    recent = hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    assert recent[0]["description"] == "Aschebox zu lange offen"


async def test_recent_notifications_body_without_description(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """A body without "Beschreibung:" gives no description, not the whole text."""
    mock_froeling.details_raw[1003] = details_raw(1003, BODY)
    set_notifications(mock_froeling, [generic_raw()])

    await setup_integration(hass, config_entry)

    recent = hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    assert recent[0]["description"] is None
    assert recent[0]["subject"] == GENERIC_SUBJECT


async def test_recent_notifications_not_recorded() -> None:
    """The list is not written to the recorder (state history)."""
    unrecorded = FroelingLastNotificationSensor._unrecorded_attributes
    assert "recent_notifications" in unrecorded
    assert "message" in unrecorded


async def test_recent_notifications_fallback_uses_newest_text_of_code(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """If a code's text changed, the fallback uses the newest known text."""
    raws = []
    for nid, day in ((1001, 1), (1002, 2), (1003, 3)):
        raws.append(
            generic_raw(
                nid, errorId=173, notificationDate=f"2026-12-0{day}T08:00:00+01:00"
            )
        )
        mock_froeling.details_raw[nid] = details_raw(
            nid, body_with_description(f"Text {nid}")
        )
    fetch = mock_froeling.get_notification.side_effect

    async def _get_notification(notification_id: int) -> Any:
        if notification_id == 1003:
            raise NetworkError("boom", 500, "", "")
        return await fetch(notification_id)

    mock_froeling.get_notification.side_effect = _get_notification
    set_notifications(mock_froeling, raws)

    await setup_integration(hass, config_entry)

    recent = hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    assert [r["description"] for r in recent] == ["Text 1002", "Text 1002", "Text 1001"]


# --- Causes and solutions (errorSolutions) ----------------------------------

SOLUTIONS_RAW = [
    {
        "errorReason": "Die Aschebox ist voll",
        "errorSolution": "Bitte den Aschebehälter entleeren",
    },
    {
        "errorReason": "Die Ascheschnecke hat\r\n blockiert",
        "errorSolution": "  Kanal prüfen ",
    },
    {
        "errorReason": "Hinweis: Kessel abkühlen lassen",
        "errorSolution": "",
    },
    {"errorReason": " ", "errorSolution": None},
]
SOLUTIONS = [
    {
        "reason": "Die Aschebox ist voll",
        "solution": "Bitte den Aschebehälter entleeren",
    },
    {"reason": "Die Ascheschnecke hat blockiert", "solution": "Kanal prüfen"},
    {"reason": "Hinweis: Kessel abkühlen lassen", "solution": None},
]


def details_with_solutions(notification_id: int) -> dict[str, Any]:
    """Return details with causes and solutions like the API sends them."""
    return details_raw(notification_id, body_with_description("Aschebox voll")) | {
        "errorSolutions": SOLUTIONS_RAW
    }


async def test_solutions_on_last_notification_and_recent_list(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Causes and solutions are cleaned up and shown on the sensor."""
    mock_froeling.details_raw[1003] = details_with_solutions(1003)
    set_notifications(mock_froeling, [generic_raw()])

    await setup_integration(hass, config_entry)

    state = hass.states.get(LAST_SENSOR)
    assert state.attributes["solutions"] == SOLUTIONS
    assert state.attributes["recent_notifications"][0]["solutions"] == SOLUTIONS


async def test_solutions_in_event_payload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_froeling: MagicMock,
    initial_notifications_raw: list[dict[str, Any]],
) -> None:
    """A new notification fires with its causes and solutions."""
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_froeling.details_raw[1003] = details_with_solutions(1003)
    set_notifications(mock_froeling, [*initial_notifications_raw, generic_raw()])

    await refresh_notifications(hass, init_integration)

    fired = fired_events(events)
    assert len(fired) == 1
    assert fired[0]["solutions"] == SOLUTIONS


async def test_solutions_empty_without_details(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Without errorSolutions (or before the details are known) the list is empty."""
    mock_froeling.details_raw[1003] = details_raw(1003, BODY)
    mock_froeling.details_raw[1004] = details_with_solutions(1004)
    newer = generic_raw(1004, notificationDate="2026-12-03T08:00:00+01:00")

    async def _get_notification(notification_id: int) -> Any:
        if notification_id == 1004:
            raise NetworkError("boom", 500, "", "")
        return await fetch(notification_id)

    fetch = mock_froeling.get_notification.side_effect
    mock_froeling.get_notification.side_effect = _get_notification
    set_notifications(mock_froeling, [generic_raw(), newer])

    await setup_integration(hass, config_entry)

    recent = hass.states.get(LAST_SENSOR).attributes["recent_notifications"]
    assert [(r["id"], r["solutions"]) for r in recent] == [(1004, []), (1003, [])]


async def test_solutions_fetched_once(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_froeling: MagicMock,
) -> None:
    """Solutions come with the cached details: no extra or repeated requests."""
    mock_froeling.details_raw[1003] = details_with_solutions(1003)
    set_notifications(mock_froeling, [generic_raw()])
    await setup_integration(hass, config_entry)
    mock_froeling.get_notification.reset_mock()

    await refresh_notifications(hass, config_entry)

    mock_froeling.get_notification.assert_not_awaited()
    assert hass.states.get(LAST_SENSOR).attributes["solutions"] == SOLUTIONS


def test_solutions_not_recorded() -> None:
    """Causes and solutions are not written to the recorder."""
    assert "solutions" in FroelingLastNotificationSensor._unrecorded_attributes
    assert "solutions" in FroelingNotificationEvent._unrecorded_attributes
