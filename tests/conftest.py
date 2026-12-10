"""Shared fixtures for the Fröling Connect tests."""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from froeling.datamodels import NotificationDetails, NotificationOverview
from homeassistant.const import CONF_LANGUAGE, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.froeling_connect.config_flow import ConfigFlow
from custom_components.froeling_connect.const import CONF_SEND_CHANGES, DOMAIN

FIXTURES = Path(__file__).parent / "fixtures"

FACILITY_ID = 12345
FACILITY_NAME = "Testanlage"


def load_json(name: str) -> Any:
    """Load a JSON fixture file."""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def make_notification(raw: dict[str, Any]) -> NotificationOverview:
    """Build a real NotificationOverview from raw API data."""
    return NotificationOverview(raw, session=MagicMock())


def make_details(raw: dict[str, Any]) -> NotificationDetails:
    """Build real NotificationDetails from raw API data (as the lib does)."""
    return NotificationDetails._from_dict(raw)


def make_notifications(raws: list[dict[str, Any]]) -> list[NotificationOverview]:
    """Build a list of real NotificationOverview objects."""
    return [make_notification(raw) for raw in raws]


def new_notification_raw(**overrides: Any) -> dict[str, Any]:
    """Return the raw data of the 'new' notification, optionally modified."""
    return load_json("notification_new.json") | overrides


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    enable_custom_integrations: None,
) -> None:
    """Enable loading of custom integrations in all tests."""


@pytest.fixture
def config_entry() -> MockConfigEntry:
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
    )


@pytest.fixture
def initial_notifications_raw() -> list[dict[str, Any]]:
    """Raw notifications already present when the integration starts."""
    return load_json("notifications_initial.json")


@pytest.fixture
def mock_froeling(
    initial_notifications_raw: list[dict[str, Any]],
) -> Generator[MagicMock]:
    """Patch the Froeling client used by the main coordinator."""
    facility = MagicMock()
    facility.facility_id = FACILITY_ID
    facility.name = FACILITY_NAME
    facility.facility_generation = "X"
    facility.equipment_number = 1
    facility.get_components = AsyncMock(return_value=[])

    client = MagicMock()
    client.get_facilities = AsyncMock(return_value=[facility])
    client.get_notifications = AsyncMock(
        return_value=make_notifications(initial_notifications_raw)
    )
    # Raw detail payloads per notification id; ids without an entry get details
    # without body. Tests add entries to `client.details_raw`.
    client.details_raw = {}

    async def _get_notification(notification_id: int) -> NotificationDetails:
        return make_details(
            client.details_raw.get(notification_id, {"id": notification_id})
        )

    client.get_notification = AsyncMock(side_effect=_get_notification)

    with patch(
        "custom_components.froeling_connect.coordinator.Froeling",
        return_value=client,
    ):
        yield client


@pytest.fixture
def mock_reauth_step() -> Generator[None]:
    """Keep a started reauth flow open instead of contacting the API."""

    async def _show_form(self: ConfigFlow, entry_data: Any) -> Any:
        return self.async_show_form(step_id="reauth")

    with patch.object(ConfigFlow, "async_step_reauth", _show_form):
        yield


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add the config entry to hass and set it up."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_froeling: MagicMock
) -> MockConfigEntry:
    """Set up the integration with the initial notifications."""
    await setup_integration(hass, config_entry)
    return config_entry
