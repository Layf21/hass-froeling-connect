"""Tests for the configurable polling interval of the measured values."""

from __future__ import annotations

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_LANGUAGE,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.froeling_connect.const import (
    CONF_SEND_CHANGES,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of custom integrations in all tests."""


def make_entry(options: dict[str, Any] | None = None) -> MockConfigEntry:
    """Return a config entry with fake credentials."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="user@example.invalid",
        unique_id="1",
        data={
            CONF_USERNAME: "user@example.invalid",
            CONF_PASSWORD: "fake-password",
            CONF_TOKEN: "fake-token",
            CONF_LANGUAGE: "en",
            CONF_SEND_CHANGES: False,
            "user_id": 1,
        },
        options=options or {},
    )


@pytest.fixture
def component() -> MagicMock:
    """Return a component without parameters; `update` counts the polls."""
    comp = MagicMock()
    comp.facility_id = 12345
    comp.component_id = "1_100"
    comp.display_name = "Boiler"
    comp.type = "BOILER"
    comp.update = AsyncMock(return_value={})
    return comp


@pytest.fixture
def mock_froeling(component: MagicMock) -> Generator[MagicMock]:
    """Patch the Froeling client of the coordinator."""
    facility = MagicMock()
    facility.facility_id = 12345
    facility.name = "Testanlage"
    facility.facility_generation = "X"
    facility.equipment_number = 1
    facility.get_components = AsyncMock(return_value=[component])

    client = MagicMock()
    client.get_facilities = AsyncMock(return_value=[facility])
    with (
        patch(
            "custom_components.froeling_connect.coordinator.Froeling",
            return_value=client,
        ),
        # The coordinator pauses between components; not needed in tests.
        patch(
            "custom_components.froeling_connect.coordinator.asyncio.sleep",
            AsyncMock(),
        ),
    ):
        yield client


async def setup_entry(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add the config entry to hass and set it up."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # The test component has no parameters, so there are no entities. Like an
    # entity, a listener makes the coordinator schedule its polls.
    entry.async_on_unload(entry.runtime_data.async_add_listener(lambda: None))


async def advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> None:
    """Move the clock forward and run due timers."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_default_interval_is_30_seconds(
    hass: HomeAssistant, mock_froeling: MagicMock
) -> None:
    """Without option the values are polled every 30 seconds, as before."""
    entry = make_entry()
    await setup_entry(hass, entry)

    assert DEFAULT_SCAN_INTERVAL == 30
    assert entry.runtime_data.update_interval == timedelta(seconds=30)


async def test_configured_interval_is_used(
    hass: HomeAssistant, mock_froeling: MagicMock
) -> None:
    """A configured interval is used from setup on."""
    entry = make_entry({CONF_SCAN_INTERVAL: 120})
    await setup_entry(hass, entry)

    assert entry.runtime_data.update_interval == timedelta(seconds=120)


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(5, 30), (10_000, 600), ("abc", 30), (None, 30), (90.0, 90)],
)
async def test_invalid_stored_interval_is_clamped(
    hass: HomeAssistant, mock_froeling: MagicMock, stored: Any, expected: int
) -> None:
    """Values outside the allowed range (e.g. edited by hand) are clamped."""
    entry = make_entry({CONF_SCAN_INTERVAL: stored})
    await setup_entry(hass, entry)

    assert entry.runtime_data.update_interval == timedelta(seconds=expected)


async def test_polls_at_configured_interval(
    hass: HomeAssistant,
    mock_froeling: MagicMock,
    component: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """With 120 s no poll happens after 60 s, but one after 120 s."""
    entry = make_entry({CONF_SCAN_INTERVAL: 120})
    await setup_entry(hass, entry)
    polls = component.update.await_count

    await advance(hass, freezer, 60)
    assert component.update.await_count == polls

    await advance(hass, freezer, 61)
    assert component.update.await_count == polls + 1


async def test_options_flow_shows_current_interval(
    hass: HomeAssistant, mock_froeling: MagicMock
) -> None:
    """The form is prefilled with the current interval."""
    entry = make_entry({CONF_SCAN_INTERVAL: 90})
    await setup_entry(hass, entry)

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_SCAN_INTERVAL)
    assert key.default() == 90


async def test_options_flow_applies_interval_without_reload(
    hass: HomeAssistant,
    mock_froeling: MagicMock,
    component: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Saving the option changes the interval immediately, without reload."""
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = entry.runtime_data
    setups = mock_froeling.get_facilities.await_count

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 120.0}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {CONF_SCAN_INTERVAL: 120}
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is coordinator  # not reloaded
    assert mock_froeling.get_facilities.await_count == setups
    assert coordinator.update_interval == timedelta(seconds=120)

    # The next poll is scheduled with the new interval (not 30 s).
    polls = component.update.await_count
    await advance(hass, freezer, 60)
    assert component.update.await_count == polls
    await advance(hass, freezer, 61)
    assert component.update.await_count == polls + 1


@pytest.mark.parametrize("value", [29, 601])
async def test_options_flow_rejects_out_of_range(
    hass: HomeAssistant, mock_froeling: MagicMock, value: int
) -> None:
    """Values outside 30–600 seconds are rejected by the form."""
    entry = make_entry()
    await setup_entry(hass, entry)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_SCAN_INTERVAL: value}
        )
    assert entry.options == {}
