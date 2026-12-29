"""Tests for custom_components.zaptec.__init__."""

from http import HTTPStatus
from unittest.mock import MagicMock, patch

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import (
    AuthenticationError,
    RequestConnectionError,
    RequestError,
    RequestRetryError,
    RequestTimeoutError,
)

from custom_components.zaptec import _config_entry_error
from custom_components.zaptec.manager import ZaptecManager
from tests.conftest import setup_integration


@pytest.mark.parametrize(
    ("err", "expected"),
    [
        pytest.param(AuthenticationError("bad"), ConfigEntryAuthFailed, id="auth-error"),
        pytest.param(RequestTimeoutError("slow"), ConfigEntryNotReady, id="timeout"),
        pytest.param(RequestConnectionError("down"), ConfigEntryNotReady, id="connection"),
        pytest.param(RequestRetryError("exhausted"), ConfigEntryNotReady, id="retries-exhausted"),
        pytest.param(
            RequestError("internal", HTTPStatus.INTERNAL_SERVER_ERROR),
            ConfigEntryNotReady,
            id="http-500",
        ),
        pytest.param(
            RequestError("unavailable", HTTPStatus.SERVICE_UNAVAILABLE),
            ConfigEntryNotReady,
            id="http-503",
        ),
        pytest.param(
            RequestError("too many", HTTPStatus.TOO_MANY_REQUESTS),
            ConfigEntryNotReady,
            id="http-429",
        ),
        pytest.param(
            RequestError("forbidden", HTTPStatus.FORBIDDEN),
            ConfigEntryError,
            id="http-403",
        ),
        pytest.param(
            RequestError("not found", HTTPStatus.NOT_FOUND),
            ConfigEntryError,
            id="http-404",
        ),
    ],
)
def test_config_entry_error_mapping(err: Exception, expected: type[Exception]) -> None:
    """Setup API errors map to the right Home Assistant config-entry error."""
    assert isinstance(_config_entry_error(err), expected)


async def test_setup_entry_creates_manager_and_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A full setup wires up the manager and registers at least one entity."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert isinstance(manager, ZaptecManager)
    assert manager.zaptec is mock_zaptec
    assert set(manager.device_coordinators) == {"inst-mock-1", "chg-mock-1"}
    # The names in mock_zaptec start with "Mock"
    states = [s for s in hass.states.async_all() if s.entity_id.split(".")[1].startswith("mock")]
    assert states, "expected at least one zaptec entity to be created"


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    ("err", "state", "reauth"),
    [
        pytest.param(
            RequestRetryError("exhausted"), ConfigEntryState.SETUP_RETRY, False, id="retry"
        ),
        pytest.param(AuthenticationError("bad"), ConfigEntryState.SETUP_ERROR, True, id="auth"),
        pytest.param(
            RequestError("forbidden", HTTPStatus.FORBIDDEN),
            ConfigEntryState.SETUP_ERROR,
            False,
            id="permanent",
        ),
    ],
)
async def test_first_time_setup_maps_api_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    err: Exception,
    state: ConfigEntryState,
    reauth: bool,
) -> None:
    """API errors while building the hierarchy give the right config entry state."""
    mock_zaptec.build.side_effect = err
    mock_config_entry.add_to_hass(hass)

    with patch("custom_components.zaptec.Zaptec", return_value=mock_zaptec):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    mock_zaptec.build.assert_awaited_once()
    assert mock_config_entry.state is state
    assert any(mock_config_entry.async_get_active_flows(hass, {SOURCE_REAUTH})) is reauth
