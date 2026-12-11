"""Tests for the time window binary sensor and the set_timewindows service."""

from __future__ import annotations

from datetime import UTC, datetime

from froeling import endpoints
from froeling.datamodels.timewindow import (
    TimeWindowDay,
    TimeWindowPhase,
    TimeWindows,
    Weekday,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.froeling_connect.binary_sensor import _active_and_next_change
from custom_components.froeling_connect.const import CONF_SEND_CHANGES, DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .conftest import USER_ID

ENTITY_ID = "binary_sensor.2001_heating_circuit_01_timewindows"


def _timewindows(phases: dict[Weekday, list[tuple[int, int, int, int]]]) -> TimeWindows:
    return TimeWindows(
        tuple(
            TimeWindowDay(
                i, day, tuple(TimeWindowPhase(*p) for p in phases.get(day, []))
            )
            for i, day in enumerate(Weekday)
        )
    )


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    """Return a time in the week of Monday 2026-01-05."""
    return datetime(2026, 1, 5 + day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("phases", "now", "expected"),
    [
        pytest.param({}, _at(2, 12), (False, None), id="empty"),
        pytest.param(
            {day: [(0, 0, 24, 0)] for day in Weekday},
            _at(2, 12),
            (True, None),
            id="always_on",
        ),
        pytest.param(
            {Weekday.WEDNESDAY: [(6, 0, 20, 0)]},
            _at(2, 12),
            (True, _at(2, 20)),
            id="inside_phase",
        ),
        pytest.param(
            {Weekday.WEDNESDAY: [(6, 0, 20, 0)]},
            _at(2, 21),
            (False, _at(9, 6)),
            id="next_week",
        ),
        pytest.param(
            {Weekday.WEDNESDAY: [(22, 0, 24, 0)], Weekday.THURSDAY: [(0, 0, 6, 0)]},
            _at(2, 23),
            (True, _at(3, 6)),
            id="past_midnight",
        ),
        pytest.param(
            {Weekday.SUNDAY: [(22, 0, 24, 0)], Weekday.MONDAY: [(0, 0, 6, 0)]},
            _at(6, 23),
            (True, _at(7, 6)),
            id="sunday_into_monday",
        ),
        pytest.param(
            {Weekday.SUNDAY: [(22, 0, 24, 0)], Weekday.MONDAY: [(0, 0, 6, 0)]},
            _at(0, 1),
            (True, _at(0, 6)),
            id="monday_after_sunday",
        ),
    ],
)
def test_active_and_next_change(
    phases: dict[Weekday, list[tuple[int, int, int, int]]],
    now: datetime,
    expected: tuple[bool, datetime | None],
) -> None:
    """The state and the next change follow the phases."""
    assert _active_and_next_change(_timewindows(phases), now) == expected


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _set_timewindows(hass: HomeAssistant, timewindows: dict) -> None:
    await hass.services.async_call(
        DOMAIN,
        "set_timewindows",
        {"entity_id": ENTITY_ID, "timewindows": timewindows},
        blocking=True,
    )


async def test_set_timewindows(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    """The service sends the changed day and keeps the other days."""
    await _setup(hass, mock_config_entry)
    url = endpoints.SET_FACILITY_TIME_WINDOWS.format(USER_ID, 2001)
    mock_api.post(url, json={"updatedTimeWindowIds": [1]})

    await _set_timewindows(
        hass,
        {
            "monday": [
                {"start_hour": 6, "start_minute": 0, "end_hour": 8, "end_minute": 30}
            ]
        },
    )

    days = next(data for method, u, data, _ in mock_api.mock_calls if str(u) == url)
    assert len(days) == 7
    monday = next(d for d in days if d["weekDay"] == "MONDAY")
    assert monday["phases"] == [
        {"startHour": 6, "startMinute": 0, "endHour": 8, "endMinute": 30}
    ]


async def test_set_timewindows_overlapping(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    """Overlapping phases are rejected."""
    await _setup(hass, mock_config_entry)

    phase = {"start_hour": 6, "start_minute": 0, "end_hour": 8, "end_minute": 0}
    with pytest.raises(ServiceValidationError, match="overlaps"):
        await _set_timewindows(hass, {"monday": [phase, phase]})


async def test_set_timewindows_read_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    """The service refuses to send changes when sending is disabled."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=mock_config_entry.title,
        unique_id=mock_config_entry.unique_id,
        data=mock_config_entry.data | {CONF_SEND_CHANGES: False},
    )
    await _setup(hass, entry)

    with pytest.raises(ServiceValidationError, match="disabled"):
        await _set_timewindows(hass, {"monday": []})
