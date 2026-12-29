"""Tests that failed writes from entities and actions show the reason."""

from typing import Any
from unittest.mock import MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import InsufficientRoleError

from custom_components.zaptec.const import DOMAIN
from tests.conftest import setup_integration

REASON = "requires the Owner or Service role"

# Matched without case and underscores, so both naming styles work
ATTRIBUTES = {
    "availablecurrent": 16,
    "threetoonephaseswitchcurrent": 16,
    "chargermincurrent": 6,
    "chargeroperationmode": "Connected_Requesting",
    "hmibrightness": 0.5,
    "permanentcablelock": False,
}


def _get(key: str, default: Any = None) -> Any:
    return ATTRIBUTES.get(key.replace("_", "").lower(), default)


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    ("devices", "entity", "service", "data", "method"),
    [
        pytest.param(
            "installations",
            "number.available_current",
            "set_value",
            {"value": 16},
            "set_limit_current",
            id="available_current",
        ),
        pytest.param(
            "installations",
            "number.three_to_one_phase_switch_current",
            "set_value",
            {"value": 16},
            "set_three_to_one_phase_switch_current",
            id="phase_switch_current",
        ),
        pytest.param(
            "chargers",
            "number.charger_min_current",
            "set_value",
            {"value": 10},
            "set_settings",
            id="charger_min_current",
        ),
        pytest.param(
            "chargers",
            "number.hmi_brightness",
            "set_value",
            {"value": 50},
            "set_hmi_brightness",
            id="hmi_brightness",
        ),
        pytest.param(
            "chargers", "button.restart_charger", "press", {}, "command", id="restart_charger"
        ),
        pytest.param(
            "chargers", "switch.charger_operation_mode", "turn_on", {}, "command", id="resume"
        ),
        pytest.param(
            "chargers", "switch.charger_operation_mode", "turn_off", {}, "command", id="stop"
        ),
        pytest.param(
            "chargers",
            "switch.permanent_cable_lock",
            "turn_on",
            {},
            "set_permanent_cable_lock",
            id="lock_cable",
        ),
        pytest.param(
            "chargers",
            "switch.permanent_cable_lock",
            "turn_off",
            {},
            "set_permanent_cable_lock",
            id="unlock_cable",
        ),
    ],
)
async def test_failed_entity_write_shows_the_reason(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    devices: str,
    entity: str,
    service: str,
    data: dict[str, Any],
    method: str,
) -> None:
    """The error from an entity includes the message from pyzaptec."""
    for device in (*mock_zaptec.installations, *mock_zaptec.chargers):
        device.get.side_effect = _get
    obj = getattr(mock_zaptec, devices)[0]
    getattr(obj, method).side_effect = InsufficientRoleError(REASON)
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    domain, key = entity.split(".")
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{obj.id}_{key}")
    assert entity_id is not None

    with pytest.raises(HomeAssistantError, match=REASON):
        await hass.services.async_call(
            domain, service, {"entity_id": entity_id, **data}, blocking=True
        )


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    ("action", "data", "method"),
    [
        pytest.param("stop_charging", {}, "command", id="stop_charging"),
        pytest.param("resume_charging", {}, "command", id="resume_charging"),
        pytest.param("authorize_charging", {}, "authorize_charge", id="authorize_charging"),
        pytest.param("deauthorize_charging", {}, "command", id="deauthorize_charging"),
        pytest.param("restart_charger", {}, "command", id="restart_charger"),
        pytest.param("upgrade_firmware", {}, "command", id="upgrade_firmware"),
        pytest.param("send_command", {"command": "x"}, "command", id="send_command"),
    ],
)
async def test_failed_charger_action_shows_the_reason(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    action: str,
    data: dict[str, Any],
    method: str,
) -> None:
    """The error from a charger action includes the message from pyzaptec."""
    charger = mock_zaptec.chargers[0]
    mock_zaptec.get.return_value = charger
    getattr(charger, method).side_effect = InsufficientRoleError(REASON)
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    with pytest.raises(HomeAssistantError, match=REASON):
        await hass.services.async_call(
            DOMAIN, action, {"charger_id": charger.id, **data}, blocking=True
        )


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_failed_limit_current_action_shows_the_reason(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """The error from the limit_current action includes the message from pyzaptec."""
    installation = mock_zaptec.installations[0]
    mock_zaptec.get.return_value = installation
    installation.set_limit_current.side_effect = InsufficientRoleError(REASON)
    await setup_integration(hass, mock_config_entry, mock_zaptec)

    with pytest.raises(HomeAssistantError, match=REASON):
        await hass.services.async_call(
            DOMAIN,
            "limit_current",
            {"installation_id": installation.id, "available_current": 16},
            blocking=True,
        )
