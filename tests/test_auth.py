"""Tests for token renewal, reauth and reconfigure (reload via update listener)."""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from froeling import Froeling, endpoints
from froeling.exceptions import AuthenticationError
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntryState,
)
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.froeling_connect.const import CONF_SEND_CHANGES, DOMAIN

from .test_scan_interval import (  # noqa: F401 - fixtures used via usefixtures
    auto_enable_custom_integrations,
    component,
    make_entry,
    mock_froeling,
    setup_entry,
)

UPDATE_LISTENER_WARNING = "should use it for scheduling a reload"


def fake_token(user_id: int, nonce: str) -> str:
    """Return a JWT-shaped token (the lib reads userId from its payload)."""
    payload = base64.b64encode(
        json.dumps({"userId": user_id, "jti": nonce}).encode()
    ).decode()
    return f"header.{payload.rstrip('=')}.signature"


# --- Library behaviour this integration relies on --------------------------


async def test_lib_renews_expired_token_and_retries_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """froeling-connect with auto_reauth: 401 -> login -> callback -> retry."""
    old, new = fake_token(7, "old"), fake_token(7, "new")
    url = endpoints.FACILITY.format(7)
    responses = iter([401, 200])
    sent_tokens: list[str] = []

    async def _facility(method: str, url_: Any, data: Any) -> Any:
        sent_tokens.append(client.session.token)
        status = next(responses)
        return AiohttpClientMockResponse(
            method,
            url_,
            status=status,
            json=[] if status == 200 else None,
            text=None if status == 200 else "security check failed",
        )

    aioclient_mock.get(url, side_effect=_facility)
    aioclient_mock.post(endpoints.LOGIN, headers={"Authorization": new}, json={})
    renewed: list[str] = []
    client = Froeling(
        "user@example.invalid",
        "fake-password",
        old,
        auto_reauth=True,
        token_callback=renewed.append,
        clientsession=aioclient_mock.create_session(hass.loop),
    )

    assert await client.get_facilities() == []

    await client.session.close()
    assert renewed == [new]
    assert client.session.token == new
    assert sent_tokens == [old, new]
    assert [c[0].lower() for c in aioclient_mock.mock_calls] == ["get", "post", "get"]


async def test_lib_gives_up_if_renewed_token_is_rejected(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A second 401 right after renewing raises AuthenticationError (no loop)."""
    aioclient_mock.get(
        endpoints.FACILITY.format(7), status=401, text="security check failed"
    )
    aioclient_mock.post(
        endpoints.LOGIN, headers={"Authorization": fake_token(7, "new")}, json={}
    )
    client = Froeling(
        "user@example.invalid",
        "fake-password",
        fake_token(7, "old"),
        auto_reauth=True,
        clientsession=aioclient_mock.create_session(hass.loop),
    )

    with pytest.raises(AuthenticationError):
        await client.get_facilities()
    await client.session.close()
    assert [c[0].lower() for c in aioclient_mock.mock_calls] == ["get", "post", "get"]


# --- Integration ----------------------------------------------------------


def froeling_class() -> MagicMock:
    """Return the patched Froeling class of the coordinator."""
    from custom_components.froeling_connect import coordinator

    return coordinator.Froeling  # type: ignore[return-value]


def api() -> MagicMock:
    """Return the patched Froeling client of the coordinator."""
    return froeling_class().return_value


@pytest.mark.usefixtures("mock_froeling")
async def test_client_renews_tokens_itself(hass: HomeAssistant) -> None:
    """The client is created with auto_reauth and a token callback."""
    entry = make_entry()
    await setup_entry(hass, entry)

    kwargs = froeling_class().call_args.kwargs
    assert kwargs["auto_reauth"] is True
    assert callable(kwargs["token_callback"])


@pytest.mark.usefixtures("mock_froeling")
async def test_renewed_token_is_stored_without_reload(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A token renewed by the client is saved, the integration keeps running."""
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = entry.runtime_data
    setups = api().get_facilities.await_count

    froeling_class().call_args.kwargs["token_callback"]("renewed-token")
    await hass.async_block_till_done()

    assert entry.data[CONF_TOKEN] == "renewed-token"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is coordinator
    assert api().get_facilities.await_count == setups


@pytest.fixture
def flow_client() -> Generator[MagicMock]:
    """Patch the Froeling client used by the config flow (login succeeds)."""
    client = MagicMock()
    logins = 0

    async def _login() -> MagicMock:
        # Like the API: every login returns a new token.
        nonlocal logins
        logins += 1
        client.session.token = (
            "token-from-reauth" if logins == 1 else f"token-from-reauth-{logins}"
        )
        return MagicMock(user_id=1)

    client.login = AsyncMock(side_effect=_login)
    with patch(
        "custom_components.froeling_connect.config_flow.Froeling",
        return_value=client,
    ):
        yield client


@pytest.mark.usefixtures("mock_froeling")
async def test_reauth_reloads_once_without_warning(
    hass: HomeAssistant,
    flow_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reauth stores the token; the update listener reloads the entry once."""
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = entry.runtime_data
    setups = api().get_facilities.await_count

    with caplog.at_level(logging.WARNING):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
            data=dict(entry.data),
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_TOKEN] == "token-from-reauth"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not coordinator
    assert api().get_facilities.await_count == setups + 1
    assert UPDATE_LISTENER_WARNING not in caplog.text


@pytest.mark.usefixtures("mock_froeling")
async def test_reauth_sets_up_entry_that_failed_auth(
    hass: HomeAssistant, flow_client: MagicMock
) -> None:
    """If setup failed (no update listener), reauth reloads the entry itself."""
    api().get_facilities.side_effect = AuthenticationError("expired")
    entry = make_entry()
    entry.add_to_hass(hass)
    # Keep HA from starting its own reauth flow, which would retry the still
    # failing setup; the flow is started below once the API works again.
    with patch.object(type(entry), "async_start_reauth"):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    api().get_facilities.side_effect = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
        data=dict(entry.data),
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.usefixtures("mock_froeling")
async def test_reconfigure_reloads_once(hass: HomeAssistant) -> None:
    """Changing send_changes reloads the entry exactly once."""
    entry = make_entry()
    await setup_entry(hass, entry)
    setups = api().get_facilities.await_count

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SEND_CHANGES: True}
    )
    await hass.async_block_till_done()

    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_SEND_CHANGES] is True
    assert entry.state is ConfigEntryState.LOADED
    assert api().get_facilities.await_count == setups + 1


@pytest.mark.usefixtures("mock_froeling")
async def test_reconfigure_unchanged_does_not_reload(hass: HomeAssistant) -> None:
    """Saving the unchanged setting does not reload."""
    entry = make_entry()
    await setup_entry(hass, entry)
    coordinator = entry.runtime_data

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SEND_CHANGES: False}
    )
    await hass.async_block_till_done()

    assert entry.runtime_data is coordinator
