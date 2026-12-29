"""Tests for custom_components.zaptec.__init__."""

from http import HTTPStatus
from unittest.mock import MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import issue_registry as ir
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import (
    AuthenticationError,
    RequestConnectionError,
    RequestError,
    RequestTimeoutError,
)

from custom_components.zaptec import _config_entry_error
from custom_components.zaptec.const import DOMAIN
from custom_components.zaptec.manager import ZaptecManager
from tests.conftest import INSTALLATION_DATA, reseed, setup_integration


@pytest.mark.parametrize(
    ("err", "expected"),
    [
        # Bad credentials are non-recoverable -> re-auth flow.
        (AuthenticationError("bad"), ConfigEntryAuthFailed),
        # Connection/timeout are recoverable -> HA retries setup.
        (RequestTimeoutError("slow"), ConfigEntryNotReady),
        (RequestConnectionError("down"), ConfigEntryNotReady),
        # Transient server statuses are recoverable -> HA retries setup.
        (RequestError("unavailable", HTTPStatus.SERVICE_UNAVAILABLE), ConfigEntryNotReady),
        (RequestError("too many", HTTPStatus.TOO_MANY_REQUESTS), ConfigEntryNotReady),
        # Other HTTP errors stay permanent.
        (RequestError("forbidden", HTTPStatus.FORBIDDEN), ConfigEntryError),
        (RequestError("not found", HTTPStatus.NOT_FOUND), ConfigEntryError),
    ],
)
def test_config_entry_error_mapping(err: Exception, expected: type[Exception]) -> None:
    """Setup login errors map to the right Home Assistant config-entry error."""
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


def _create_issue(hass: HomeAssistant, issue_id: str) -> None:
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="insufficient_role",
    )


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_role_issues_are_removed_with_the_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """A reload keeps an ignored issue, removing the entry deletes only its own."""
    reseed(mock_zaptec.installations[0], INSTALLATION_DATA | {"current_user_roles": "User"})
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    registry = ir.async_get(hass)
    issue_id = f"insufficient_role_mock_entry_1_{INSTALLATION_DATA['id']}"
    other_id = f"insufficient_role_other_entry_{INSTALLATION_DATA['id']}"
    _create_issue(hass, other_id)
    ir.async_ignore_issue(hass, DOMAIN, issue_id, ignore=True)

    with patch("custom_components.zaptec.Zaptec", return_value=mock_zaptec):
        assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, issue_id).dismissed_version is not None

    await hass.config_entries.async_remove(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get_issue(DOMAIN, issue_id) is None
    assert registry.async_get_issue(DOMAIN, other_id) is not None


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_setup_removes_role_issues_of_untracked_installations(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """An issue for an installation that is no longer tracked is deleted at setup."""
    issue_id = "insufficient_charger_role_mock_entry_1_inst-gone"
    _create_issue(hass, issue_id)

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
