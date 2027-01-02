"""Tests for setting up the Fröling Connect integration with real API data."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from froeling import endpoints
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from syrupy.assertion import SnapshotAssertion

from custom_components.froeling_connect.const import CONF_SEND_CHANGES, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import USER_ID, component_url, register_api


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None, unique_id
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_setup_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    """The entry sets up and unloads."""
    await _setup(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    "platform",
    [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SENSOR],
)
async def test_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    platform: Platform,
) -> None:
    """All entities created from the test data (snapshot per platform)."""
    with patch("custom_components.froeling_connect.PLATFORMS", [platform]):
        await _setup(hass, mock_config_entry)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_entity_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    """Entities show the parameter values, one example per platform."""
    await _setup(hass, mock_config_entry)

    assert _state(hass, "sensor", "2001_1_100_3_0") == "77"  # boiler temperature
    assert _state(hass, "sensor", "2001_1_100_77_457") == "Heating"  # boiler state
    assert _state(hass, "binary_sensor", "2001_300_3100_17_0") == "on"  # pump
    assert _state(hass, "binary_sensor", "2001_1_100_INL_B_1") == "off"
    assert float(_state(hass, "number", "2001_1_100_7_28")) == 80  # setpoint
    assert _state(hass, "select", "2001_1_100_100011_9963") == "Automatic"


async def test_read_only(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
) -> None:
    """With sending changes disabled, editable parameters become sensors."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=mock_config_entry.title,
        unique_id=mock_config_entry.unique_id,
        data=mock_config_entry.data | {CONF_SEND_CHANGES: False},
    )
    await _setup(hass, entry)

    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert {e.domain for e in entities} == {"sensor", "binary_sensor"}
    assert _state(hass, "sensor", "2001_1_100_7_28") == "80"


async def test_devices(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
    api_responses: dict[str, Any],
) -> None:
    """Each facility gets a device, with its components linked below it."""
    await _setup(hass, mock_config_entry)

    devices = dr.async_entries_for_config_entry(
        dr.async_get(hass), mock_config_entry.entry_id
    )
    facilities = {d.serial_number: d for d in devices if d.via_device_id is None}
    assert set(facilities) == {"100000001", "100000002"}

    for facility in api_responses["facilities"].values():
        parent = facilities[facility["facility"]["equipmentNumber"]]
        children = {d.serial_number for d in devices if d.via_device_id == parent.id}
        assert children == set(facility["components"])


async def test_setup_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    api_responses: dict[str, Any],
) -> None:
    """A rejected token during setup fails the setup with an auth error."""
    # Registered before the working responses, so it takes precedence.
    aioclient_mock.get(endpoints.FACILITY.format(USER_ID), status=401, text="expired")
    register_api(aioclient_mock, api_responses)
    await _setup(hass, mock_config_entry)

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_update_failure_makes_entities_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
    api_responses: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """When polling fails, entities become unavailable until it works again."""
    await _setup(hass, mock_config_entry)
    assert _state(hass, "sensor", "2001_1_100_3_0") == "77"

    mock_api.clear_requests()
    mock_api.get(component_url(2001, "1_100"), status=500, text="Server error")
    await _poll(hass, freezer)
    assert _state(hass, "sensor", "2001_1_100_3_0") == STATE_UNAVAILABLE

    mock_api.clear_requests()
    register_api(mock_api, api_responses)
    await _poll(hass, freezer)
    assert _state(hass, "sensor", "2001_1_100_3_0") == "77"


def _without_parameter(component: dict[str, Any], parameter_id: str) -> dict[str, Any]:
    """Return a copy of a component response without one parameter."""

    def strip(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {
                key: strip(value)
                for key, value in obj.items()
                if not (isinstance(value, dict) and value.get("id") == parameter_id)
            }
        if isinstance(obj, list):
            return [
                strip(item)
                for item in obj
                if not (isinstance(item, dict) and item.get("id") == parameter_id)
            ]
        return obj

    return strip(component)


async def test_missing_parameter_makes_only_its_entity_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api: AiohttpClientMocker,
    api_responses: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A parameter missing from one response must not break the update."""
    await _setup(hass, mock_config_entry)
    assert _state(hass, "sensor", "2001_1_100_3_0") == "77"

    component = api_responses["facilities"]["2001"]["components"]["1_100"]
    mock_api.clear_requests()
    for facility_id, facility in api_responses["facilities"].items():
        for component_id, data in facility["components"].items():
            if (facility_id, component_id) == ("2001", "1_100"):
                data = _without_parameter(component, "3_0")
            mock_api.get(component_url(facility_id, component_id), json=data)
    register_api(mock_api, api_responses)  # rest of the API, components above win
    await _poll(hass, freezer)

    assert _state(hass, "sensor", "2001_1_100_3_0") == STATE_UNAVAILABLE
    assert _state(hass, "sensor", "2001_1_100_77_457") == "Heating"
    assert "KeyError" not in caplog.text
    assert "Unexpected error updating listener" not in caplog.text

    mock_api.clear_requests()
    register_api(mock_api, api_responses)
    await _poll(hass, freezer)
    assert _state(hass, "sensor", "2001_1_100_3_0") == "77"
