"""Zaptec components services."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator
import logging
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import homeassistant.helpers.config_validation as cv
from pyzaptec import Charger, Installation
import voluptuous as vol

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import ZaptecUpdateCoordinator
    from .manager import ZaptecManager

_LOGGER = logging.getLogger(__name__)

TServiceHandler = Callable[[ServiceCall], Awaitable[None]]

CHARGER_ID_SCHEMA = vol.Schema(
    vol.All(
        vol.Schema(
            {
                vol.Required(
                    vol.Any("charger_id", "device_id", "entity_id"),
                    msg=(
                        "At leas one of 'charger_id', 'device_id' or "
                        "'entity_id' must be specified"
                    ),
                ): object,
            },
            extra=vol.ALLOW_EXTRA,
        ),
        vol.Schema(
            {
                vol.Optional("charger_id"): str,
                vol.Optional("device_id"): vol.All(cv.ensure_list, [str]),
                vol.Optional("entity_id"): vol.All(cv.ensure_list, [str]),
            }
        ),
    )
)

LIMIT_CURRENT_SCHEMA = vol.Schema(
    vol.All(
        vol.Schema(
            {
                vol.Required(
                    vol.Any("installation_id", "device_id", "entity_id"),
                    msg=(
                        "At least one of 'installation_id', 'device_id' or "
                        "'entity_id' must be specified"
                    ),
                ): object,
            },
            extra=vol.ALLOW_EXTRA,
        ),
        vol.Any(
            vol.Schema(
                {
                    vol.Optional("installation_id"): str,
                    vol.Optional("device_id"): vol.All(cv.ensure_list, [str]),
                    vol.Optional("entity_id"): vol.All(cv.ensure_list, [str]),
                    vol.Required("available_current"): int,
                },
            ),
            vol.Schema(
                {
                    vol.Optional("installation_id"): str,
                    vol.Optional("device_id"): vol.All(cv.ensure_list, [str]),
                    vol.Optional("entity_id"): vol.All(cv.ensure_list, [str]),
                    vol.Required("available_current_phase1"): int,
                    vol.Required("available_current_phase2"): int,
                    vol.Required("available_current_phase3"): int,
                },
            ),
            msg=(
                "Either 'available_current' or all three of "
                "'available_current_phase1', 'available_current_phase2' "
                "and 'available_current_phase3' must be set."
            ),
        ),
    )
)

SEND_COMMAND_SCHEMA = vol.Schema(
    vol.All(
        vol.Schema(
            {
                vol.Required(
                    vol.Any("charger_id", "device_id", "entity_id"),
                    msg=(
                        "At leas one of 'charger_id', 'device_id' or "
                        "'entity_id' must be specified"
                    ),
                ): object,
            },
            extra=vol.ALLOW_EXTRA,
        ),
        vol.Schema(
            {
                vol.Optional("charger_id"): str,
                vol.Optional("device_id"): vol.All(cv.ensure_list, [str]),
                vol.Optional("entity_id"): vol.All(cv.ensure_list, [str]),
                vol.Required("command"): vol.Union(str, int),
            }
        ),
    )
)


def _get_as_set(service_call: ServiceCall, key: str) -> set[str]:
    """Return the given service-call field as a set of strings."""
    data = service_call.data.get(key, [])
    if not isinstance(data, list):
        data = [data]
    return set(data)


def _iter_managers(hass: HomeAssistant) -> Generator[ZaptecManager]:
    """Yield the manager for every currently loaded zaptec config entry."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if hasattr(entry, "runtime_data"):
            yield entry.runtime_data


def _not_loaded_hint(hass: HomeAssistant) -> str:
    """Return an error message suffix naming the zaptec accounts that aren't loaded."""
    titles = [
        entry.title
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is not ConfigEntryState.LOADED
    ]
    return f". Zaptec accounts not loaded: {', '.join(titles)}" if titles else ""


def iter_objects[T](
    service_call: ServiceCall, mustbe: type[T]
) -> Generator[tuple[ZaptecUpdateCoordinator, T]]:
    """Resolve the devices/entities targeted by a service call to zaptec objects.

    Devices are looked up across every loaded zaptec config entry, not just
    one, so a service call still resolves correctly when multiple Zaptec
    accounts are configured.
    """
    hass = service_call.hass
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    device_ids = _get_as_set(service_call, "device_id")
    lookup: dict[str, str] = {}

    # Parse all entities and find their device ids which is appended to the
    # list of devices.
    for entity_id in _get_as_set(service_call, "entity_id"):
        entity_entry = ent_reg.async_get(entity_id)
        if entity_entry is None:
            raise HomeAssistantError(f"Unable to find entity '{entity_id}'")
        if not entity_entry.device_id:
            raise HomeAssistantError(f"Entity '{entity_id}' doesn't have a device")
        device_ids.add(entity_entry.device_id)
        lookup[entity_entry.device_id] = f"entity '{entity_id}'"

    # Parse all device ids and find the uid for each device
    uids: set[str] = set()
    for device_id in device_ids:
        device_entry = dev_reg.async_get(device_id)
        err_device = lookup.get(device_id, f"device '{device_id}'")
        if device_entry is None:
            raise HomeAssistantError(f"Unable to find device {err_device}")
        err_device = lookup.get(device_id, f"device {device_entry.name}")
        if not device_entry.identifiers:
            raise HomeAssistantError(f"Unable to find identifiers for {err_device}")
        for domain, uid in device_entry.identifiers:
            if domain != DOMAIN:
                raise HomeAssistantError(f"Non-zaptec device specified {err_device}")
            uids.add(uid)
            lookup[uid] = err_device

    # Append any legacy charger_id or installation_id that might be specified
    field = None
    if mustbe is Charger:
        field = "charger_id"
    elif mustbe is Installation:
        field = "installation_id"
    if field:
        uids.update(_get_as_set(service_call, field))

    # Any uid specified at all?
    if not uids:
        suffix = f". Missing field '{field}'" if field else ""
        raise HomeAssistantError(f"No zaptec devices specified{suffix}")

    managers = list(_iter_managers(hass))

    # Loop through every uid and find the object, searching every manager
    for uid in uids:
        # Set the human readable identifier for the error message
        err_device = f"{lookup[uid]} ({uid})" if uid in lookup else f"id {uid}"

        zaptec_object = None
        coordinator = None
        for manager in managers:
            if (found := manager.zaptec.get(uid)) is None:
                continue
            zaptec_object = found
            # Another account may see the same device without tracking it
            coordinator = manager.device_coordinators.get(uid)
            if coordinator is not None:
                break

        if zaptec_object is None:
            raise HomeAssistantError(
                f"Unable to find zaptec object for {err_device}{_not_loaded_hint(hass)}"
            )
        if not isinstance(zaptec_object, mustbe):
            raise HomeAssistantError(f"{err_device} is not a {mustbe.__name__}")
        if coordinator is None:
            raise HomeAssistantError(f"{err_device} is not available{_not_loaded_hint(hass)}")

        yield coordinator, zaptec_object


async def service_handle_stop_charging(service_call: ServiceCall) -> None:
    """Handle the stop_charging service call."""
    _LOGGER.debug("Called stop charging")
    _LOGGER.warning(
        "The 'stop_charging' action is deprecated and will be removed in a future release. "
        "Use the 'Stop charging' button entity instead"
    )
    for coordinator, obj in iter_objects(service_call, Charger):
        _LOGGER.debug("  >> to %s", obj.id)
        try:
            await obj.command("stop_charging_final")
        except Exception as exc:
            raise HomeAssistantError(f"Command 'stop_charging_final' failed: {exc}") from exc
        await coordinator.trigger_poll()


async def service_handle_resume_charging(service_call: ServiceCall) -> None:
    """Handle the resume_charging service call."""
    _LOGGER.debug("Called resume charging")
    _LOGGER.warning(
        "The 'resume_charging' action is deprecated and will be removed in a future release. "
        "Use the 'Resume charging' button entity instead"
    )
    for coordinator, obj in iter_objects(service_call, mustbe=Charger):
        _LOGGER.debug("  >> to %s", obj.id)
        try:
            await obj.command("resume_charging")
        except Exception as exc:
            raise HomeAssistantError(f"Command 'resume_charging' failed: {exc}") from exc
        await coordinator.trigger_poll()


async def service_handle_authorize_charging(service_call: ServiceCall) -> None:
    """Handle the authorize_charging service call."""
    _LOGGER.debug("Called authorize charging")
    _LOGGER.warning(
        "The 'authorize_charging' action is deprecated and will be removed in a future "
        "release. Use the 'Authorize charging' button entity instead"
    )
    for coordinator, obj in iter_objects(service_call, mustbe=Charger):
        _LOGGER.debug("  >> to %s", obj.id)
        try:
            await obj.authorize_charge()
        except Exception as exc:
            raise HomeAssistantError(f"Command 'authorize_charge' failed: {exc}") from exc
        await coordinator.trigger_poll()


async def service_handle_deauthorize_charging(service_call: ServiceCall) -> None:
    """Handle the deauthorize_charging service call."""
    _LOGGER.debug("Called deauthorize charging and stop")
    _LOGGER.warning(
        "The 'deauthorize_charging' action is deprecated and will be removed in a future "
        "release. Use the 'Deauthorize charging' button entity instead"
    )
    for coordinator, obj in iter_objects(service_call, mustbe=Charger):
        _LOGGER.debug("  >> to %s", obj.id)
        try:
            await obj.command("deauthorize_and_stop")
        except Exception as exc:
            raise HomeAssistantError(f"Command 'deauthorize_and_stop' failed: {exc}") from exc
        await coordinator.trigger_poll()


async def service_handle_restart_charger(service_call: ServiceCall) -> None:
    """Handle the restart_charger service call."""
    _LOGGER.debug("Called restart charger")
    _LOGGER.warning(
        "The 'restart_charger' action is deprecated and will be removed in a future release. "
        "Use the 'Restart charger' button entity instead"
    )
    for coordinator, obj in iter_objects(service_call, mustbe=Charger):
        _LOGGER.debug("  >> to %s", obj.id)
        try:
            await obj.command("restart_charger")
        except Exception as exc:
            raise HomeAssistantError(f"Command 'restart_charger' failed: {exc}") from exc
        await coordinator.trigger_poll()


async def service_handle_upgrade_firmware(service_call: ServiceCall) -> None:
    """Handle the upgrade_firmware service call."""
    _LOGGER.debug("Called update firmware")
    _LOGGER.warning(
        "The 'upgrade_firmware' action is deprecated and will be removed in a future "
        "release. Use the 'Upgrade firmware' button entity instead"
    )
    for coordinator, obj in iter_objects(service_call, mustbe=Charger):
        _LOGGER.debug("  >> to %s", obj.id)
        try:
            await obj.command("upgrade_firmware")
        except Exception as exc:
            raise HomeAssistantError(f"Command 'upgrade_firmware' failed: {exc}") from exc
        await coordinator.trigger_poll()


async def service_handle_limit_current(service_call: ServiceCall) -> None:
    """Handle the limit_current service call."""
    _LOGGER.debug("Called set current limit")
    limit_args = {}
    # only add the relevant arguments if they are not None
    if (available_current := service_call.data.get("available_current")) is not None:
        limit_args["availableCurrent"] = available_current
    if (
        available_current_phase1 := service_call.data.get("available_current_phase1")
    ) is not None:
        limit_args["availableCurrentPhase1"] = available_current_phase1
    if (
        available_current_phase2 := service_call.data.get("available_current_phase2")
    ) is not None:
        limit_args["availableCurrentPhase2"] = available_current_phase2
    if (
        available_current_phase3 := service_call.data.get("available_current_phase3")
    ) is not None:
        limit_args["availableCurrentPhase3"] = available_current_phase3
    for coordinator, obj in iter_objects(service_call, mustbe=Installation):
        _LOGGER.debug("  >> to %s", obj.id)
        try:
            await obj.set_limit_current(**limit_args)
        except Exception as exc:
            raise HomeAssistantError(f"Limit current failed: {exc}") from exc
        await coordinator.trigger_poll()


async def service_handle_send_command(service_call: ServiceCall) -> None:
    """Handle the send_command service call."""
    _LOGGER.debug("Called send command")
    for coordinator, obj in iter_objects(service_call, mustbe=Charger):
        _LOGGER.debug("  >> to %s", obj.id)
        command = service_call.data.get("command")
        if command is None:
            raise HomeAssistantError("No Command received")
        try:
            await obj.command(command)
        except Exception as exc:
            raise HomeAssistantError(f"Command '{command}' failed: {exc}") from exc
        await coordinator.trigger_poll()


async def async_setup_services(hass: HomeAssistant) -> None:
    """Set up services for zaptec."""
    services: list[tuple[str, vol.Schema, TServiceHandler]] = [
        ("stop_charging", CHARGER_ID_SCHEMA, service_handle_stop_charging),
        ("resume_charging", CHARGER_ID_SCHEMA, service_handle_resume_charging),
        ("authorize_charging", CHARGER_ID_SCHEMA, service_handle_authorize_charging),
        (
            "deauthorize_charging",
            CHARGER_ID_SCHEMA,
            service_handle_deauthorize_charging,
        ),
        ("restart_charger", CHARGER_ID_SCHEMA, service_handle_restart_charger),
        ("upgrade_firmware", CHARGER_ID_SCHEMA, service_handle_upgrade_firmware),
        ("limit_current", LIMIT_CURRENT_SCHEMA, service_handle_limit_current),
        ("send_command", SEND_COMMAND_SCHEMA, service_handle_send_command),
    ]

    # Register the services
    for name, schema, handler in services:
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, handler, schema=schema)
