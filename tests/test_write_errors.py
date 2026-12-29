"""Tests that failed writes from entities show the reason."""

from typing import Any
from unittest.mock import MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import InsufficientRoleError

from custom_components.zaptec.const import DOMAIN
from tests.conftest import _backed_get, setup_integration

REASON = "requires the Owner or Service role"


@pytest.mark.parametrize(
    ("devices", "domain", "key", "service", "data", "method"),
    [
        (
            "installations",
            "number",
            "available_current",
            "set_value",
            {"value": 16},
            "set_limit_current",
        ),
        (
            "installations",
            "number",
            "three_to_one_phase_switch_current",
            "set_value",
            {"value": 16},
            "set_three_to_one_phase_switch_current",
        ),
        (
            "chargers",
            "number",
            "hmi_brightness",
            "set_value",
            {"value": 50},
            "set_hmi_brightness",
        ),
        ("chargers", "button", "restart_charger", "press", {}, "command"),
        ("chargers", "switch", "charger_operation_mode", "turn_on", {}, "command"),
        ("chargers", "switch", "charger_operation_mode", "turn_off", {}, "command"),
        ("chargers", "switch", "permanent_cable_lock", "turn_on", {}, "set_permanent_cable_lock"),
        (
            "chargers",
            "switch",
            "permanent_cable_lock",
            "turn_off",
            {},
            "set_permanent_cable_lock",
        ),
    ],
)
async def test_failed_write_shows_the_reason(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
    devices: str,
    domain: str,
    key: str,
    service: str,
    data: dict[str, Any],
    method: str,
) -> None:
    """The error raised to the user includes the message from pyzaptec."""
    installation, charger = mock_zaptec.installations[0], mock_zaptec.chargers[0]
    installation.get.side_effect = _backed_get(
        {"available_current": 16, "three_to_one_phase_switch_current": 16}
    )
    charger.get.side_effect = _backed_get(
        {
            "charger_operation_mode": "Connected_Requesting",
            "hmi_brightness": 0.5,
            "permanent_cable_lock": False,
        }
    )
    obj = getattr(mock_zaptec, devices)[0]
    getattr(obj, method).side_effect = InsufficientRoleError(REASON)
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{obj.id}_{key}")
    assert entity_id is not None

    with pytest.raises(HomeAssistantError, match=REASON):
        await hass.services.async_call(
            domain, service, {"entity_id": entity_id, **data}, blocking=True
        )
