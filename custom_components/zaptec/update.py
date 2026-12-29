"""Zaptec component update."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any, Final

from homeassistant import const
from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyzaptec import Charger

from .entity import ZaptecBaseEntity, ZaptecEntityDescription
from .manager import ZaptecConfigEntry

_LOGGER = logging.getLogger(__name__)


class ZaptecUpdate(ZaptecBaseEntity[Charger], UpdateEntity):  # type: ignore[misc]
    """Base class for Zaptec update entities."""

    # What to log on entity update
    _log_attribute = "_attr_installed_version"
    # This entity use several attributes from Zaptec
    _log_zaptec_key: Final = ["FirmwareCurrentVersion", "FirmwareAvailableVersion"]  # type: ignore[misc]

    @callback
    def _update_from_zaptec(self) -> None:
        """Update the entity from Zaptec data."""
        # Called from ZaptecBaseEntity._handle_coordinator_update()
        self._attr_installed_version = self._get_zaptec_value(key="FirmwareCurrentVersion")
        self._attr_latest_version = self._get_zaptec_value(key="FirmwareAvailableVersion")
        self._attr_available = True

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        """Install the update."""
        _LOGGER.debug(
            "Updating firmware %s of %s",
            self.entity_id,
            self.zaptec_obj.qual_id,
        )

        try:
            await self.zaptec_obj.command("UpgradeFirmware")
        except Exception as exc:
            raise HomeAssistantError("Sending 'UpgradeFirmware' command failed") from exc

        await self.trigger_poll()


@dataclass(frozen=True, kw_only=True)
class ZapUpdateEntityDescription(ZaptecEntityDescription, UpdateEntityDescription):
    """Class describing Zaptec update entities."""


INSTALLATION_ENTITIES: list[ZaptecEntityDescription] = []

CHARGER_ENTITIES: list[ZaptecEntityDescription] = [
    ZapUpdateEntityDescription(
        key="firmware_update",
        zaptec_key="N/A",  # Unused
        translation_key="firmware_update",
        device_class=UpdateDeviceClass.FIRMWARE,
        entity_category=const.EntityCategory.CONFIG,
        cls=ZaptecUpdate,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZaptecConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Zaptec update entities."""
    entities = entry.runtime_data.create_entities_from_zaptec(
        INSTALLATION_ENTITIES,
        CHARGER_ENTITIES,
    )
    async_add_entities(entities, update_before_add=True)
