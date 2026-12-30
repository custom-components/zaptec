"""Zaptec component binary sensors."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant import const
from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyzaptec import Charger

from .entity import ZaptecBaseEntity
from .errors import api_call_error
from .manager import ZaptecConfigEntry, ZaptecEntityDescription

_LOGGER = logging.getLogger(__name__)


class ZaptecButton(ZaptecBaseEntity[Charger], ButtonEntity):  # type: ignore[misc]
    """Base class for Zaptec buttons."""

    @property
    def available(self) -> bool:  # type: ignore[reportIncompatibleMethodOverride]
        """Return True if entity is available."""
        return super().available and self.zaptec_obj.is_command_valid(self.api_field)

    async def async_press(self) -> None:
        """Press the button."""
        _LOGGER.debug(
            "Press button of %s in %s",
            self.entity_id,
            self.zaptec_obj.qual_id,
        )

        try:
            await self.zaptec_obj.command(self.api_field)
        except Exception as exc:
            raise api_call_error(exc, f"Running command '{self.api_field}'") from exc

        await self.trigger_poll()


@dataclass(frozen=True, kw_only=True)
class ZaptecButtonEntityDescription(ZaptecEntityDescription, ButtonEntityDescription):
    """Class describing Zaptec button entities."""


INSTALLATION_ENTITIES: list[ZaptecEntityDescription] = []

CHARGER_ENTITIES: list[ZaptecEntityDescription] = [
    ZaptecButtonEntityDescription(
        key="resume_charging",
        api_field="ResumeCharging",
        translation_key="resume_charging",
        icon="mdi:play-circle-outline",
        cls=ZaptecButton,
    ),
    ZaptecButtonEntityDescription(
        key="stop_charging_final",
        api_field="StopChargingFinal",
        translation_key="stop_charging",
        icon="mdi:pause-circle-outline",
        cls=ZaptecButton,
    ),
    ZaptecButtonEntityDescription(
        key="authorize_charge",
        api_field="AuthorizeCharge",
        translation_key="authorize_charge",
        icon="mdi:lock-check-outline",
        cls=ZaptecButton,
    ),
    ZaptecButtonEntityDescription(
        key="deauthorize_and_stop",
        api_field="DeauthorizeAndStop",
        translation_key="deauthorize_and_stop",
        icon="mdi:lock-remove-outline",
        cls=ZaptecButton,
    ),
    ZaptecButtonEntityDescription(
        key="restart_charger",
        api_field="RestartCharger",
        translation_key="restart_charger",
        entity_category=const.EntityCategory.CONFIG,
        icon="mdi:restart",
        cls=ZaptecButton,
    ),
    ZaptecButtonEntityDescription(
        key="upgrade_firmware",
        api_field="UpgradeFirmware",
        translation_key="upgrade_firmware",
        entity_category=const.EntityCategory.CONFIG,
        icon="mdi:memory",
        cls=ZaptecButton,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZaptecConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Zaptec buttons."""
    entities = entry.runtime_data.create_entities_from_zaptec(
        INSTALLATION_ENTITIES,
        CHARGER_ENTITIES,
    )
    async_add_entities(entities, update_before_add=True)
