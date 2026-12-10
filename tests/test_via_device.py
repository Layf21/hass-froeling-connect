"""Tests for linking component devices to their facility device."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_LANGUAGE, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.froeling_connect.const import CONF_SEND_CHANGES, DOMAIN

FACILITY_ID = 12345
COMPONENT_IDS = ("1_100", "2_200")


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading of custom integrations in all tests."""


def make_parameter(component_id: str) -> MagicMock:
    """Return a read-only temperature parameter."""
    parameter = MagicMock()
    parameter.id = f"p_{component_id}"
    parameter.name = f"temp_{component_id}"
    parameter.display_name = "Temperature"
    parameter.parameter_type = "NumValueObject"
    parameter.editable = False
    parameter.min_val = "0"
    parameter.max_val = "100"
    parameter.unit = "°C"
    parameter.value = "42"
    return parameter


def make_component(component_id: str) -> MagicMock:
    """Return a component with one sensor parameter."""
    component = MagicMock()
    component.facility_id = FACILITY_ID
    component.component_id = component_id
    component.display_name = f"Component {component_id}"
    component.type = "BOILER"
    parameter = make_parameter(component_id)
    component.update = AsyncMock(return_value={parameter.id: parameter})
    return component


@pytest.fixture
def mock_froeling() -> Generator[MagicMock]:
    """Patch the Froeling client with one facility and two components."""
    facility = MagicMock()
    facility.facility_id = FACILITY_ID
    facility.name = "Testanlage"
    facility.facility_generation = "GEN_3200"
    facility.equipment_number = 1
    facility.get_components = AsyncMock(
        return_value=[make_component(cid) for cid in COMPONENT_IDS]
    )
    client = MagicMock()
    client.get_facilities = AsyncMock(return_value=[facility])
    with (
        patch(
            "custom_components.froeling_connect.coordinator.Froeling",
            return_value=client,
        ),
        patch("custom_components.froeling_connect.coordinator.asyncio.sleep"),
    ):
        yield client


def make_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add a config entry for the integration."""
    entry = MockConfigEntry(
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
    )
    entry.add_to_hass(hass)
    return entry


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the integration."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def devices(hass: HomeAssistant) -> tuple[dr.DeviceEntry, list[dr.DeviceEntry]]:
    """Return the facility device and the component devices."""
    registry = dr.async_get(hass)
    by_identifier = {
        identifier: device
        for device in registry.devices
        for identifier in device.identifiers
    }
    facility = by_identifier[(DOMAIN, "facility", FACILITY_ID)]
    components = [
        by_identifier[(DOMAIN, "component", FACILITY_ID, cid)] for cid in COMPONENT_IDS
    ]
    return facility, components


@pytest.mark.usefixtures("mock_froeling")
async def test_components_are_linked_to_facility(hass: HomeAssistant) -> None:
    """Every component device is linked to the facility device."""
    await setup(hass, make_entry(hass))

    facility, components = devices(hass)
    assert facility.via_device_id is None
    assert [c.via_device_id for c in components] == [facility.id] * 2


@pytest.mark.usefixtures("mock_froeling")
async def test_no_deprecated_via_device(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Setting up the entities uses no deprecated device registry API.

    This covers ``via_device`` and, from Home Assistant 2026.12, unpacking a
    ``DeviceInfo`` or using it as a mapping.
    """
    await setup(hass, make_entry(hass))

    sensors = hass.states.async_entity_ids("sensor")
    for cid in COMPONENT_IDS:
        assert f"sensor.{FACILITY_ID}_component_{cid}_temp_{cid}" in sensors
    assert "via_device" not in caplog.text
    assert "DeviceInfo" not in caplog.text
    assert "Detected that custom integration" not in caplog.text


@pytest.mark.usefixtures("mock_froeling")
async def test_device_info_has_no_via_device(hass: HomeAssistant) -> None:
    """The device info handed to the entities carries no link at all."""
    entry = make_entry(hass)
    await setup(hass, entry)

    for info in entry.runtime_data.component_device_info.values():
        fields = info.as_dict() if hasattr(info, "as_dict") else dict(info)
        assert fields["identifiers"]
        assert "via_device" not in fields
        assert "via_device_id" not in fields


@pytest.mark.usefixtures("mock_froeling")
async def test_existing_link_is_kept(hass: HomeAssistant) -> None:
    """A reload keeps the existing link and the device ids."""
    entry = make_entry(hass)
    await setup(hass, entry)
    facility, components = devices(hass)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    facility_after, components_after = devices(hass)
    assert facility_after.id == facility.id
    assert [c.id for c in components_after] == [c.id for c in components]
    assert [c.via_device_id for c in components_after] == [facility.id] * 2


@pytest.mark.usefixtures("mock_froeling")
async def test_missing_link_is_repaired(hass: HomeAssistant) -> None:
    """A component device without link (or a stale one) is linked again."""
    entry = make_entry(hass)
    await setup(hass, entry)
    facility, components = devices(hass)
    registry = dr.async_get(hass)
    registry.async_update_device(components[0].id, via_device_id=None)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    _, components_after = devices(hass)
    assert [c.via_device_id for c in components_after] == [facility.id] * 2
