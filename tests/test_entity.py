"""Behavior tests for ZaptecBaseEntity, driven through the real harness."""

import logging
from unittest.mock import AsyncMock, MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import MISSING, ZaptecApiError

from custom_components.zaptec.const import DOMAIN
from custom_components.zaptec.coordinator import ZaptecUpdateCoordinator
from custom_components.zaptec.entity import KeyUnavailableError, ZaptecBaseEntity
from tests.conftest import setup_integration


def _entity_from_coordinator(coordinator: ZaptecUpdateCoordinator) -> ZaptecBaseEntity:
    """Return an entity that listens to `coordinator`."""
    for cb, _context in coordinator._listeners.values():  # noqa: SLF001
        # The coordinator's own set_update_interval is also a listener
        if isinstance(cb.__self__, ZaptecBaseEntity):
            return cb.__self__
    raise AssertionError("no zaptec entity found")


def _get_charger_mode_entity(hass: HomeAssistant) -> str:
    """Return the entity_id of the charger mode sensor, which `mock_zaptec` seeds."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, "chg-mock-1_charger_operation_mode"
    )
    assert entity_id is not None
    return entity_id


async def test_entity_reports_value_from_zaptec(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """The value from Zaptec surfaces as the entity's state."""
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    assert hass.states.get(_get_charger_mode_entity(hass)).state == "connected_requesting"


async def test_entity_stays_available_when_single_key_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An entity keeps its state when its key is missing but the poll succeeds."""
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = _get_charger_mode_entity(hass)

    assert hass.states.get(entity_id).state == "connected_requesting"

    # Make every key lookup miss, then re-run a refresh so entities re-read.
    mock_zaptec.chargers[0].get.side_effect = lambda _key, default=MISSING: default
    manager = mock_config_entry.runtime_data
    for coordinator in manager.all_coordinators:
        await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "connected_requesting"
    assert "Unexpected error updating listener" not in caplog.text

    # Only the KeyUnavailableError path sets this, so the entity did re-read its key
    listeners = manager.device_coordinators["chg-mock-1"]._listeners.values()  # noqa: SLF001
    entity = next(
        cb.__self__ for cb, _ in listeners if getattr(cb.__self__, "entity_id", None) == entity_id
    )
    assert entity._attr_available is False  # noqa: SLF001


async def test_entity_unavailable_when_coordinator_poll_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """The entity reports 'unavailable' when its coordinator's poll fails."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = _get_charger_mode_entity(hass)

    mock_zaptec.poll.side_effect = ZaptecApiError("boom")
    coordinator = manager.device_coordinators["chg-mock-1"]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "unavailable"


async def test_value_is_logged_only_when_it_changes(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    caplog: pytest.LogCaptureFixture,
    enable_custom_integrations: None,
) -> None:
    """A new value is logged once, not on every refresh."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity_id = _get_charger_mode_entity(hass)
    caplog.set_level(logging.DEBUG)

    mock_zaptec.chargers[0].get.side_effect = {"ChargerOperationMode": "Connected_Charging"}.get
    await coordinator.async_refresh()
    assert f"{entity_id}  =  'connected_charging'" in caplog.text

    caplog.clear()
    await coordinator.async_refresh()
    assert f"{entity_id}  =" not in caplog.text


async def test_get_zaptec_value_returns_default_when_key_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """_get_zaptec_value() returns the caller's default when the key is missing."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)

    sentinel = object()
    assert entity._get_zaptec_value(api_field="totally_missing_key", default=sentinel) is sentinel  # noqa: SLF001


async def test_get_zaptec_value_raises_when_intermediate_value_not_mapping(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A dotted key raises when its first part isn't a mapping."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)

    # "OperatingMode" is a plain string, which has no `.get()`
    with pytest.raises(KeyUnavailableError):
        entity._get_zaptec_value(api_field="OperatingMode.sub")  # noqa: SLF001


async def test_log_zaptec_attribute_formats_none_str_iterable_and_scalar_keys(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """_log_zaptec_attribute formats None, a single key, an iterable, and a scalar."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)

    entity._log_api_fields = None  # noqa: SLF001
    assert entity._log_zaptec_attribute == ""  # noqa: SLF001

    entity._log_api_fields = "foo"  # noqa: SLF001
    assert entity._log_zaptec_attribute == ".foo"  # noqa: SLF001

    entity._log_api_fields = ["foo", "bar"]  # noqa: SLF001
    assert entity._log_zaptec_attribute == ".foo and .bar"  # noqa: SLF001

    entity._log_api_fields = 42  # noqa: SLF001
    assert entity._log_zaptec_attribute == ".42"  # noqa: SLF001


async def test_missing_key_and_recovery_are_logged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    caplog: pytest.LogCaptureFixture,
    enable_custom_integrations: None,
) -> None:
    """An entity logs when its key goes missing and when it returns."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity_id = _get_charger_mode_entity(hass)
    charger = mock_zaptec.chargers[0]
    original_get = charger.get.side_effect
    caplog.set_level(logging.INFO)

    charger.get.side_effect = lambda _key, default=MISSING: default
    await coordinator.async_refresh()
    assert f"Entity {entity_id} is unavailable" in caplog.text

    caplog.clear()
    charger.get.side_effect = original_get
    await coordinator.async_refresh()
    assert f"Entity {entity_id} is available" in caplog.text


async def test_entity_trigger_poll_delegates_to_coordinator(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """ZaptecBaseEntity.trigger_poll() awaits the bound coordinator's trigger_poll()."""
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)

    coordinator.trigger_poll = AsyncMock()
    await entity.trigger_poll()

    coordinator.trigger_poll.assert_awaited_once()
