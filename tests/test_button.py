"""Tests for the Zaptec button entities."""

from typing import Any
from unittest.mock import MagicMock

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.zaptec.const import DOMAIN
from tests.conftest import setup_integration

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

AUTHORIZATION_BUTTONS = ["authorize_charge", "deauthorize_and_stop"]


def _set_authentication_required(charger: MagicMock, required: bool | None) -> None:
    """Make the charger double report the setting, on top of its own data."""
    original = charger.get.side_effect

    def _get(key: str, default: Any = None) -> Any:
        # Matched without case and underscores, so both naming styles work
        if key.replace("_", "").lower() == "authenticationrequired":
            return default if required is None else required
        return original(key, default)

    charger.get.side_effect = _get


def _is_available(hass: HomeAssistant, charger: MagicMock, key: str) -> bool:
    """Return whether the button for `key` is available."""
    entity_id = er.async_get(hass).async_get_entity_id(
        BUTTON_DOMAIN, DOMAIN, f"{charger.id}_{key}"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    return state.state != STATE_UNAVAILABLE


@pytest.mark.parametrize("key", AUTHORIZATION_BUTTONS)
@pytest.mark.parametrize(
    ("required", "available"),
    [
        pytest.param(True, True, id="required"),
        pytest.param(False, False, id="not_required"),
        pytest.param(None, True, id="unknown"),
    ],
)
async def test_authorization_button_availability(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    key: str,
    required: bool | None,
    available: bool,
) -> None:
    """The authorization buttons are only unavailable if authorization isn't required."""
    charger = mock_zaptec.chargers[0]
    _set_authentication_required(charger, required)

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert _is_available(hass, charger, key) is available


async def test_other_buttons_ignore_authorization(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """Buttons that don't concern authorization stay available without it."""
    charger = mock_zaptec.chargers[0]
    _set_authentication_required(charger, required=False)

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert _is_available(hass, charger, "stop_charging_final")


@pytest.mark.parametrize("key", AUTHORIZATION_BUTTONS)
async def test_authorization_button_follows_setting(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock, key: str
) -> None:
    """A changed setting is picked up on an update, without a reload."""
    charger = mock_zaptec.chargers[0]
    _set_authentication_required(charger, required=False)
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    assert not _is_available(hass, charger, key)

    _set_authentication_required(charger, required=True)
    for coordinator in manager.all_coordinators:
        coordinator.async_update_listeners()

    assert _is_available(hass, charger, key)
