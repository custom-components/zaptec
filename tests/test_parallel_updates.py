"""Tests for the number of simultaneous actions per platform."""

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.zaptec.const import DOMAIN
from custom_components.zaptec.coordinator import ZaptecUpdateCoordinator
from tests.conftest import CHARGER_DATA, reseed, setup_integration


@pytest.mark.parametrize(
    ("platform", "service", "data", "keys"),
    [
        pytest.param(
            "button", "press", {}, ("resume_charging", "stop_charging_final"), id="button"
        ),
        pytest.param(
            "number",
            "set_value",
            {"value": 10},
            ("charger_min_current", "charger_max_current"),
            id="number",
        ),
        pytest.param(
            "switch",
            "turn_on",
            {},
            ("charger_operation_mode", "permanent_cable_lock"),
            id="switch",
        ),
    ],
)
async def test_actions_run_one_at_a_time(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    platform: str,
    service: str,
    data: dict[str, Any],
    keys: tuple[str, str],
) -> None:
    """An action on several entities sends its requests to Zaptec one by one."""
    charger = mock_zaptec.chargers[0]
    reseed(
        charger,
        CHARGER_DATA
        | {"ChargerMinCurrent": 6.0, "ChargerMaxCurrent": 16.0, "PermanentCableLock": False},
    )
    events: list[str] = []

    async def _request(*_args: Any) -> None:
        events.append("start")
        await asyncio.sleep(0)
        events.append("end")

    charger.command.side_effect = _request
    charger.set_settings.side_effect = _request
    charger.set_permanent_cable_lock.side_effect = _request
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    registry = er.async_get(hass)
    entity_ids = [
        registry.async_get_entity_id(platform, DOMAIN, f"{charger.id}_{key}") for key in keys
    ]

    with patch.object(ZaptecUpdateCoordinator, "trigger_poll"):
        await hass.services.async_call(
            platform, service, {"entity_id": entity_ids, **data}, blocking=True
        )

    assert events == ["start", "end", "start", "end"]
