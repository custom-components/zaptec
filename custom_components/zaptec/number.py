"""Zaptec component number entities."""

from __future__ import annotations

from dataclasses import dataclass, replace
import logging
from typing import cast

from homeassistant import const
from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from pyzaptec import Charger, Installation, ZaptecBase
from pyzaptec.const import DEFAULT_MIN_CURRENT

from .entity import ZaptecBaseEntity
from .errors import api_call_error
from .manager import ZaptecConfigEntry, ZaptecEntityDescription

_LOGGER = logging.getLogger(__name__)


class ZaptecNumber[ZaptecObjectT: ZaptecBase](ZaptecBaseEntity[ZaptecObjectT], NumberEntity):  # type: ignore[misc]
    """Base class for Zaptec number entities."""

    # What to log on entity update
    _log_attribute = "_attr_native_value"

    @callback
    def _update_from_zaptec(self) -> None:
        """Update the entity from Zaptec data."""
        # Called from ZaptecBaseEntity._handle_coordinator_update()
        self._attr_native_value = self._get_zaptec_value()
        self._attr_available = True

    def _log_number(self, value: float) -> None:
        """Log the number value change."""
        _LOGGER.debug(
            "Setting %s.%s to <%s> %s   (in %s)",
            self.__class__.__qualname__,
            self.zaptec_key,
            type(value).__qualname__,
            value,
            self.zaptec_obj.qual_id,
        )


class ZaptecAvailableCurrentNumber(ZaptecNumber[Installation]):
    """Zaptec available current number entity."""

    entity_description: ZaptecNumberEntityDescription

    def _post_init(self) -> None:
        # Get the max current rating from the reported max current
        self.entity_description = replace(  # type: ignore[assignment]
            self.entity_description,
            native_max_value=cast(int, self.zaptec_obj.get("MaxCurrent", 32)),
        )

    async def async_set_native_value(self, value: float) -> None:
        """Update to Zaptec."""
        self._log_number(value)
        try:
            await self.zaptec_obj.set_limit_current(availableCurrent=value)
        except Exception as exc:
            raise api_call_error(exc, f"Set current limit to {value}") from exc

        await self.trigger_poll()


class ZaptecThreeToOnePhaseSwitchCurrent(ZaptecNumber[Installation]):
    """Zaptec three to one phase switch current number entity."""

    entity_description: ZaptecNumberEntityDescription  # type: ignore[reportIncompatibleAssignment]

    async def async_set_native_value(self, value: float) -> None:
        """Update to Zaptec."""
        self._log_number(value)
        try:
            await self.zaptec_obj.set_three_to_one_phase_switch_current(value)
        except Exception as exc:
            raise api_call_error(
                exc, f"Setting three to one phase switch current to {value}"
            ) from exc

        await self.trigger_poll()


class ZaptecSettingNumber(ZaptecNumber[Charger]):
    """Zaptec setting number entity."""

    entity_description: ZaptecNumberEntityDescription

    def _post_init(self) -> None:
        # Get the max current rating from the reported max current
        self.entity_description = replace(  # type: ignore[assignment, reportIncompatibleAssignment]
            self.entity_description,
            native_max_value=cast(
                int, self.zaptec_obj.get("ChargeCurrentInstallationMaxLimit", 32)
            ),
        )

    async def async_set_native_value(self, value: float) -> None:
        """Update to Zaptec."""
        self._log_number(value)
        if not self.entity_description.setting:
            raise HomeAssistantError(
                f"No setting for {self.__class__.__qualname__}.{self.zaptec_key}"
            )
        try:
            await self.zaptec_obj.set_settings({self.entity_description.setting: value})
        except Exception as exc:
            raise api_call_error(
                exc, f"Setting {self.entity_description.setting} to {value}"
            ) from exc

        await self.trigger_poll()


class ZaptecHmiBrightness(ZaptecNumber[Charger]):
    """Zaptec HMI brightness number entity."""

    entity_description: ZaptecNumberEntityDescription  # type: ignore[reportIncompatibleAssignment]
    _log_attribute = "_attr_native_value"

    @callback
    def _update_from_zaptec(self) -> None:
        """Update the entity from Zaptec data."""
        # Called from ZaptecBaseEntity._handle_coordinator_update()
        self._attr_native_value = float(self._get_zaptec_value()) * 100
        self._attr_available = True

    async def async_set_native_value(self, value: float) -> None:
        """Update to Zaptec."""
        self._log_number(value)
        try:
            await self.zaptec_obj.set_hmi_brightness(value / 100)
        except Exception as exc:
            raise api_call_error(exc, f"Set HmiBrightness to {value}") from exc

        await self.trigger_poll()


@dataclass(frozen=True, kw_only=True)
class ZaptecNumberEntityDescription(ZaptecEntityDescription, NumberEntityDescription):
    """Class describing Zaptec number entities."""

    setting: str | None = None


INSTALLATION_ENTITIES: list[ZaptecEntityDescription] = [
    ZaptecNumberEntityDescription(
        key="available_current",
        zaptec_key="AvailableCurrent",
        translation_key="available_current",
        device_class=NumberDeviceClass.CURRENT,
        native_min_value=0,
        native_max_value=0,
        icon="mdi:waves",
        native_unit_of_measurement=const.UnitOfElectricCurrent.AMPERE,
        cls=ZaptecAvailableCurrentNumber,
    ),
    ZaptecNumberEntityDescription(
        key="three_to_one_phase_switch_current",
        zaptec_key="ThreeToOnePhaseSwitchCurrent",
        translation_key="three_to_one_phase_switch_current",
        device_class=NumberDeviceClass.CURRENT,
        native_min_value=0,
        native_max_value=32,
        icon="mdi:waves",
        native_unit_of_measurement=const.UnitOfElectricCurrent.AMPERE,
        cls=ZaptecThreeToOnePhaseSwitchCurrent,
    ),
]

CHARGER_ENTITIES: list[ZaptecEntityDescription] = [
    ZaptecNumberEntityDescription(
        key="charger_min_current",
        zaptec_key="ChargerMinCurrent",
        translation_key="charger_min_current",
        device_class=NumberDeviceClass.CURRENT,
        entity_category=EntityCategory.CONFIG,
        native_min_value=DEFAULT_MIN_CURRENT,
        native_max_value=32,
        icon="mdi:current-ac",
        native_unit_of_measurement=const.UnitOfElectricCurrent.AMPERE,
        cls=ZaptecSettingNumber,
        setting="minChargeCurrent",
    ),
    ZaptecNumberEntityDescription(
        key="charger_max_current",
        zaptec_key="ChargerMaxCurrent",
        translation_key="charger_max_current",
        device_class=NumberDeviceClass.CURRENT,
        entity_category=EntityCategory.CONFIG,
        native_min_value=0,
        native_max_value=32,
        icon="mdi:current-ac",
        native_unit_of_measurement=const.UnitOfElectricCurrent.AMPERE,
        cls=ZaptecSettingNumber,
        setting="maxChargeCurrent",
    ),
    ZaptecNumberEntityDescription(
        key="hmi_brightness",
        zaptec_key="HmiBrightness",
        translation_key="hmi_brightness",
        entity_category=EntityCategory.CONFIG,
        icon="mdi:brightness-6",
        native_unit_of_measurement=const.PERCENTAGE,
        cls=ZaptecHmiBrightness,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ZaptecConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Zaptec numbers."""
    entities = entry.runtime_data.create_entities_from_zaptec(
        INSTALLATION_ENTITIES,
        CHARGER_ENTITIES,
    )
    async_add_entities(entities, update_before_add=True)
