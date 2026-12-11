"""Shared fixtures for the Fröling Connect tests.

The Fröling API is mocked at the HTTP level with responses from a real
(redacted) account in fixtures/api_responses.json, so the froeling-connect
library parses real data.
"""

from __future__ import annotations

import base64
from collections.abc import Generator
import json
from typing import Any
from unittest.mock import patch

from froeling import endpoints
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.froeling_connect.const import CONF_SEND_CHANGES, DOMAIN
from homeassistant.const import CONF_LANGUAGE, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME

USER_ID = 1000
USERNAME = "user@example.com"
PASSWORD = "hunter2"


def make_token(user_id: int = USER_ID) -> str:
    """Return a token the library can read the user id from (like a JWT)."""
    payload = base64.b64encode(json.dumps({"userId": user_id}).encode()).decode()
    return f"header.{payload.rstrip('=')}.signature"


TOKEN = make_token()


@pytest.fixture(autouse=True)
def no_request_delay() -> Generator[None]:
    """Skip the rate limit delay between component requests."""
    with patch("custom_components.froeling_connect.coordinator.REQUEST_DELAY", 0):
        yield


@pytest.fixture
def api_responses() -> dict[str, Any]:
    """Return the recorded API responses of the test account."""
    return load_json_object_fixture("api_responses.json")


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry as created by the config flow."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=USERNAME,
        unique_id=str(USER_ID),
        data={
            "user_id": USER_ID,
            CONF_TOKEN: TOKEN,
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_LANGUAGE: "en",
            CONF_SEND_CHANGES: True,
        },
    )


def component_url(facility_id: int | str, component_id: str) -> str:
    """Return the URL of a component."""
    return endpoints.COMPONENT.format(USER_ID, facility_id, component_id)


def register_api(
    aioclient_mock: AiohttpClientMocker, api_responses: dict[str, Any]
) -> None:
    """Register the recorded responses of the test account."""
    aioclient_mock.post(
        endpoints.LOGIN, json=api_responses["user"], headers={"Authorization": TOKEN}
    )
    aioclient_mock.get(endpoints.USER.format(USER_ID), json=api_responses["user"])
    aioclient_mock.get(
        endpoints.FACILITY.format(USER_ID),
        json=[f["facility"] for f in api_responses["facilities"].values()],
    )
    for facility_id, facility in api_responses["facilities"].items():
        aioclient_mock.get(
            endpoints.COMPONENT_LIST.format(USER_ID, facility_id),
            json=facility["component_list"],
        )
        for component_id, component in facility["components"].items():
            aioclient_mock.get(component_url(facility_id, component_id), json=component)
    aioclient_mock.get(
        endpoints.NOTIFICATION_LIST.format(USER_ID), json=api_responses["notifications"]
    )


@pytest.fixture
def mock_api(
    aioclient_mock: AiohttpClientMocker, api_responses: dict[str, Any]
) -> AiohttpClientMocker:
    """Mock the Fröling API with the recorded responses."""
    register_api(aioclient_mock, api_responses)
    return aioclient_mock
