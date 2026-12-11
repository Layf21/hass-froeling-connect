"""Tests for the Fröling Connect config flow."""

from __future__ import annotations

from typing import Any

from froeling import endpoints
import pytest
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.froeling_connect.const import CONF_SEND_CHANGES, DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_LANGUAGE, CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import PASSWORD, TOKEN, USER_ID, USERNAME, register_api

USER_INPUT = {
    CONF_USERNAME: USERNAME,
    CONF_PASSWORD: PASSWORD,
    CONF_LANGUAGE: "en",
    CONF_SEND_CHANGES: True,
}


async def test_user_flow(hass: HomeAssistant, mock_api: AiohttpClientMocker) -> None:
    """A valid login creates an entry with the token and user id."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USERNAME
    assert result["data"] == USER_INPUT | {"user_id": USER_ID, CONF_TOKEN: TOKEN}
    assert result["result"].unique_id == str(USER_ID)


def _fail_login(mock: AiohttpClientMocker) -> None:
    mock.post(endpoints.LOGIN, status=401, text="Bad credentials")


def _fail_facilities(mock: AiohttpClientMocker) -> None:
    mock.post(
        endpoints.LOGIN,
        json={"userData": {"userId": USER_ID}},
        headers={"Authorization": TOKEN},
    )
    mock.get(endpoints.FACILITY.format(USER_ID), status=500, text="Server error")


def _crash_login(mock: AiohttpClientMocker) -> None:
    mock.post(endpoints.LOGIN, exc=ValueError("unexpected"))


@pytest.mark.parametrize(
    ("register_failure", "error"),
    [
        (_fail_login, "invalid_auth"),
        (_fail_facilities, "cannot_connect"),
        (_crash_login, "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    api_responses: dict[str, Any],
    register_failure: Any,
    error: str,
) -> None:
    """Login errors are shown on the form, and the user can retry."""
    register_failure(aioclient_mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    aioclient_mock.clear_requests()
    register_api(aioclient_mock, api_responses)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
