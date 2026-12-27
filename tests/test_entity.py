"""Behavior tests for ZaptecBaseEntity, driven through the real harness."""

import logging
from unittest.mock import AsyncMock, MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyzaptec import MISSING, ZaptecApiError

from custom_components.zaptec.const import DOMAIN, KEYS_TO_SKIP_ENTITY_AVAILABILITY_CHECK
from custom_components.zaptec.coordinator import ZaptecUpdateCoordinator
from custom_components.zaptec.entity import KeyUnavailableError, ZaptecBaseEntity
from tests.conftest import setup_integration


def _entity_from_coordinator(
    coordinator: ZaptecUpdateCoordinator, *, key_not_in_skip_list: bool = False
) -> ZaptecBaseEntity:
    """Return a real entity instance bound to `coordinator`.

    Reaches into the private `_listeners` dict since there's no public way to
    list entities subscribed to a coordinator. `hasattr(candidate, "_log_value")`
    filters out non-entity listeners (e.g. the coordinator's own
    `set_update_interval`, also registered as a listener).

    `key_not_in_skip_list=True` skips entities whose `.key` is in
    `KEYS_TO_SKIP_ENTITY_AVAILABILITY_CHECK`, needed when asserting on the
    "Getting value failed" log line those keys suppress.
    """
    for cb, _context in coordinator._listeners.values():  # noqa: SLF001
        candidate = cb.__self__
        if not hasattr(candidate, "_log_value"):
            continue
        if key_not_in_skip_list and candidate.key in KEYS_TO_SKIP_ENTITY_AVAILABILITY_CHECK:
            continue
        return candidate
    raise AssertionError("no matching zaptec entity found")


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
    """A single missing backing key does NOT mark the entity unavailable.

    `CoordinatorEntity.available` is driven by `coordinator.last_update_success`,
    not `_attr_available` — `_handle_coordinator_update` catches the
    `KeyUnavailableError` from `_update_from_zaptec`, so the poll still succeeds
    and the entity keeps its previous value/state.
    """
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
    """The entity reports 'unavailable' when its coordinator's poll fails.

    `CoordinatorEntity.available` reflects `coordinator.last_update_success`,
    not any per-key state.
    """
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    entity_id = _get_charger_mode_entity(hass)

    mock_zaptec.poll.side_effect = ZaptecApiError("boom")
    coordinator = manager.device_coordinators["chg-mock-1"]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "unavailable"


async def test_log_value_logs_on_change_then_skips_when_unchanged(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    caplog: pytest.LogCaptureFixture,
    enable_custom_integrations: None,
) -> None:
    """_log_value logs when the tracked value changes and stays quiet when it doesn't.

    `_log_value` reads an arbitrary attribute via `getattr` and dedups against
    `_prev_value`, purely to feed a debug log line — no `hass.states` to assert on.
    """
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)
    entity.some_attr = "value1"

    with caplog.at_level(logging.DEBUG):
        entity._log_value("some_attr")  # noqa: SLF001
    assert "value1" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        entity._log_value("some_attr")  # noqa: SLF001
    assert caplog.text == ""


async def test_get_zaptec_value_returns_default_when_key_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """_get_zaptec_value() returns the caller's default when the key isn't backed.

    Covers the one production call site that opts out of the `MISSING`-triggers-
    `KeyUnavailableError` default (`sensor.py`'s `default={}` for `completed_session`).
    """
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)

    sentinel = object()
    assert entity._get_zaptec_value(key="totally_missing_key", default=sentinel) is sentinel  # noqa: SLF001


async def test_get_zaptec_value_raises_when_intermediate_value_not_mapping(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """A dotted key whose first segment resolves to a non-Mapping value raises.

    No shipped entity uses a dotted key today, so this exercises
    `_get_zaptec_value`'s "obj isn't Mapping-like" branch directly, guarding it
    for whenever one does.
    """
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)

    # "operating_mode" is seeded as a plain string, which has no `.get()`.
    with pytest.raises(KeyUnavailableError):
        entity._get_zaptec_value(key="operating_mode.sub")  # noqa: SLF001


async def test_log_zaptec_attribute_formats_none_str_iterable_and_scalar_keys(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    enable_custom_integrations: None,
) -> None:
    """_log_zaptec_attribute formats None, a single key, an iterable, and a scalar.

    Pokes all four branches directly since the property only feeds a debug log
    line. `str` (default `description.key`) and `Iterable` (sensor.py/update.py's
    multi-key logging) are live; `None` and the scalar fallback are currently
    unreachable in production but worth guarding.
    """
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator)

    entity._log_zaptec_key = None  # noqa: SLF001
    assert entity._log_zaptec_attribute == ""  # noqa: SLF001

    entity._log_zaptec_key = "foo"  # noqa: SLF001
    assert entity._log_zaptec_attribute == ".foo"  # noqa: SLF001

    entity._log_zaptec_key = ["foo", "bar"]  # noqa: SLF001
    assert entity._log_zaptec_attribute == ".foo and .bar"  # noqa: SLF001

    entity._log_zaptec_key = 42  # noqa: SLF001
    assert entity._log_zaptec_attribute == ".42"  # noqa: SLF001


async def test_log_unavailable_logs_error_and_recovery_transitions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    caplog: pytest.LogCaptureFixture,
    enable_custom_integrations: None,
) -> None:
    """_log_unavailable logs the real exception on going unavailable, and logs recovery.

    Sets `_attr_available`/`_prev_available` directly since they're decoupled
    from `CoordinatorEntity.available` (which reads `last_update_success`) — no
    real coordinator refresh can drive both log transitions.
    """
    manager = await setup_integration(hass, mock_config_entry, mock_zaptec)
    coordinator = manager.device_coordinators["chg-mock-1"]
    entity = _entity_from_coordinator(coordinator, key_not_in_skip_list=True)

    entity._prev_available = True  # noqa: SLF001
    entity._attr_available = False  # noqa: SLF001
    with caplog.at_level(logging.DEBUG):
        entity._log_unavailable(RuntimeError("boom"))  # noqa: SLF001
    assert f"Entity {entity.entity_id} is unavailable" in caplog.text
    assert "Getting value failed" in caplog.text

    caplog.clear()
    entity._attr_available = True  # noqa: SLF001
    with caplog.at_level(logging.DEBUG):
        entity._log_unavailable()  # noqa: SLF001
    assert f"Entity {entity.entity_id} is available" in caplog.text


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
