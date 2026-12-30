"""Zaptec integration manager."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Iterable
import contextlib
from copy import copy
from dataclasses import dataclass
import logging
import random
import ssl
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo, EntityDescription
from homeassistant.util.ssl import get_default_context
from pyzaptec import STREAM_TRANSIENT_ERRORS, Charger, Installation, Zaptec, ZaptecBase

from .const import (
    DOMAIN,
    KEYS_TO_SKIP_ENTITY_AVAILABILITY_CHECK,
    MANUFACTURER,
    STREAM_POLL_TRIGGER_OBSERVATIONS,
    STREAM_RECONNECT_FACTOR,
    STREAM_RECONNECT_INIT_DELAY,
    STREAM_RECONNECT_JITTER,
    STREAM_RECONNECT_MAX_DELAY,
    STREAM_RECONNECT_STABLE_TIME,
)
from .coordinator import ZaptecUpdateCoordinator
from .entity import KeyUnavailableError, ZaptecBaseEntity
from .statistics import ZaptecStatisticsCoordinator

_LOGGER = logging.getLogger(__name__)

type ZaptecConfigEntry = ConfigEntry[ZaptecManager]


@dataclass(frozen=True, kw_only=True)
class ZaptecEntityDescription(EntityDescription):
    """Class describing Zaptec entities."""

    cls: type[ZaptecBaseEntity[Any]]


async def _stream_supervisor(
    install: Installation,
    cb: Callable[[dict], Awaitable[None]],
    ssl_context: ssl.SSLContext | None,
) -> None:
    """Run install.stream_main(), reconnecting after a transient failure.

    stream_main() returning normally means a permanent stop; raising means
    a transient failure to retry with backoff. asyncio.CancelledError is a
    BaseException, not an Exception, so it's never caught here -- task
    cancellation still stops this immediately.
    """
    delay = STREAM_RECONNECT_INIT_DELAY
    reconnects = 0
    connected_at: float | None = None

    def on_connect() -> None:
        nonlocal connected_at
        connected_at = time.monotonic()
        if reconnects:
            _LOGGER.info(
                "Stream for %s connected after %s reconnect attempt(s)",
                install.qual_id,
                reconnects,
            )

    while True:
        connected_at = None
        try:
            await install.stream_main(cb=cb, ssl_context=ssl_context, on_connect=on_connect)
        except Exception as err:
            # A connection that stayed up counts as recovered, so the next
            # failure starts a fresh outage instead of continuing the last.
            if connected_at is not None and (
                time.monotonic() - connected_at >= STREAM_RECONNECT_STABLE_TIME
            ):
                delay = STREAM_RECONNECT_INIT_DELAY
                reconnects = 0
            unexpected = not isinstance(err, STREAM_TRANSIENT_ERRORS)
            if reconnects:
                _LOGGER.debug(
                    "Stream for %s still reconnecting (%r)", install.qual_id, err, exc_info=True
                )
            else:
                _LOGGER.warning(
                    "Stream for %s disconnected (%r), reconnecting",
                    install.qual_id,
                    err,
                    exc_info=unexpected,
                )
            reconnects += 1
            await asyncio.sleep(delay)
            delay = min(delay * STREAM_RECONNECT_FACTOR, STREAM_RECONNECT_MAX_DELAY)
            delay = random.normalvariate(delay, delay * STREAM_RECONNECT_JITTER)
            delay = min(delay, STREAM_RECONNECT_MAX_DELAY)
        else:
            return


class ZaptecManager:
    """Manager for Zaptec data."""

    zaptec: Zaptec
    """The Zaptec account object."""

    tracked_devices: set[str]
    """Set of tracked device that will be used by the integration."""

    name_prefix: str
    """Name prefix to use for the entities."""

    head_coordinator: ZaptecUpdateCoordinator
    """The account-level coordinator for the Zaptec account."""

    info_coordinator: ZaptecUpdateCoordinator
    """Coordinator for the device info updates."""

    device_coordinators: dict[str, ZaptecUpdateCoordinator]
    """Coordinators for the devices, both installation and chargers."""

    statistics_coordinators: dict[str, ZaptecStatisticsCoordinator]
    """Coordinators that backdate hourly energy statistics, one per tracked charger."""

    streams: list[tuple[asyncio.Task, Installation]]
    """List of active streams for the installations."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entry: ZaptecConfigEntry,
        zaptec: Zaptec,
        tracked_devices: set[str] | None = None,
        name_prefix: str = "",
    ) -> None:
        """Initialize the Zaptec manager."""
        self.hass = hass
        self.config_entry = entry
        self.zaptec = zaptec
        self.tracked_devices = tracked_devices or set()
        self.name_prefix = name_prefix
        self.device_coordinators = {}
        self.statistics_coordinators = {}
        self.streams = []

    @property
    def all_coordinators(self) -> Iterable[ZaptecUpdateCoordinator]:
        """Return all coordinators for the Zaptec objects."""
        return [
            self.head_coordinator,
            self.info_coordinator,
            *self.device_coordinators.values(),
        ]

    def _device_fields(self, zaptec_obj: ZaptecBase) -> dict[str, Any]:
        """Return the device fields shared by all entities of a Zaptec object."""
        fields: dict[str, Any] = {
            "manufacturer": MANUFACTURER,
            "identifiers": {(DOMAIN, zaptec_obj.id)},
            "model": zaptec_obj.model,
            "name": self.name_prefix + zaptec_obj.name,
        }
        if isinstance(zaptec_obj, Charger):
            # The Zaptec app shows the device id as the charger's serial number
            fields["serial_number"] = zaptec_obj.get("DeviceId")
        return fields

    def create_entities_from_descriptions(
        self,
        descriptions: Iterable[ZaptecEntityDescription],
        zaptec_obj: ZaptecBase,
        via_device_id: str | None = None,
    ) -> list[ZaptecBaseEntity]:
        """Create entities from EntityDescription objects."""

        fields = self._device_fields(zaptec_obj)
        if via_device_id is not None:
            fields["via_device_id"] = via_device_id
        dev_info = DeviceInfo(**fields)

        entities: list[ZaptecBaseEntity] = []
        for description in descriptions:
            # Make sure this zaptec object is tracked
            if zaptec_obj.id not in self.tracked_devices:
                continue

            # Use provided class if it exists, otherwise use the class this
            # function was called from
            cls: type[ZaptecBaseEntity[Any]] = description.cls
            entity = cls(
                coordinator=self.device_coordinators[zaptec_obj.id],
                zaptec_object=zaptec_obj,
                description=copy(description),
                device_info=dev_info,
            )

            # Check if the zaptec data for the object is available before
            # adding it to the list of entities. The caveat is that if the
            # entity have been added earlier, it will now be listed as
            # "This entity is no longer being provided by the zaptec integration."
            updater = getattr(entity, "_update_from_zaptec", lambda: None)
            try:
                updater()
            except KeyUnavailableError as exc:
                attr = f"'{zaptec_obj.qual_id}.{exc.key}'"
                if description.key in KEYS_TO_SKIP_ENTITY_AVAILABILITY_CHECK:
                    _LOGGER.info(
                        "%s is not available, but adding entity %s %r anyways",
                        attr,
                        cls.__name__,
                        description.key,
                    )
                else:
                    _LOGGER.info(
                        "%s is not available, skip add of entity %s %r",
                        attr,
                        cls.__name__,
                        description.key,
                    )
                    continue

            entities.append(entity)

        return entities

    def create_entities_from_zaptec(
        self,
        installation_descriptions: Iterable[ZaptecEntityDescription],
        charger_descriptions: Iterable[ZaptecEntityDescription],
    ) -> list[ZaptecBaseEntity]:
        """Create entities from the present Zaptec objects.

        Helper factory to populate the listed entities for the detected
        Zaptec devices. It sets the proper device info on the installation
        and charger objects in order for them to be grouped in HA.
        """
        entities = []

        # Iterate over every zaptec object in the account mapping and add
        # the listed entities for each object type
        for obj in self.zaptec.objects():
            if isinstance(obj, Installation):
                entities.extend(
                    self.create_entities_from_descriptions(
                        installation_descriptions,
                        obj,
                    )
                )

            elif isinstance(obj, Charger):
                via_device_id = None
                if (
                    obj.id in self.tracked_devices
                    and obj.installation is not None
                    and obj.installation.id in self.tracked_devices
                ):
                    # via_device_id needs the installation device to exist
                    # before the charger entities are added
                    device = dr.async_get(self.hass).async_get_or_create(
                        config_entry_id=self.config_entry.entry_id,
                        **self._device_fields(obj.installation),
                    )
                    via_device_id = device.id

                entities.extend(
                    self.create_entities_from_descriptions(
                        charger_descriptions,
                        obj,
                        via_device_id,
                    )
                )

            else:
                _LOGGER.error("Unknown zaptec object type: %s", type(obj).__qualname__)

        return entities

    def create_streams(self) -> None:
        """Create the streams for all installations."""
        for install in self.zaptec.installations:
            if install.id in self.zaptec:
                task = self.config_entry.async_create_background_task(
                    self.hass,
                    _stream_supervisor(
                        install,
                        cb=self.stream_callback,
                        ssl_context=get_default_context(),
                    ),
                    name=f"Zaptec Stream for {install.qual_id}",
                )
                self.streams.append((task, install))

    async def cancel_streams(self) -> None:
        """Cancel all streams for the account."""
        for task, install in self.streams:
            _LOGGER.debug("Cancelling stream for %s", install.qual_id)
            await install.stream_close()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def stream_callback(self, event: dict) -> None:
        """Handle new update event from the zaptec stream.

        The zaptec objects are updated in-place prior to this callback being called.
        """
        charger_id = event.get("ChargerId")
        coordinator = self.device_coordinators.get(charger_id)
        if coordinator is None:
            _LOGGER.debug(
                "Received stream update for unknown charger %s, ignoring",
                charger_id,
            )
            return
        coordinator.async_update_listeners()

        if str(event.get("StateId")) in STREAM_POLL_TRIGGER_OBSERVATIONS:
            await coordinator.trigger_poll()

    @staticmethod
    async def first_time_setup(
        zaptec: Zaptec, configured_chargers: Collection[str] | None
    ) -> tuple[set[str], bool]:
        """Run the first time setup for the account.

        Returns the tracked device ids, plus False if a selected charger was missing
        from the Zaptec API this session. Callers must not treat a device as
        user-deselected while that is False - a transient partial response would
        look identical to a deselection.
        """
        _LOGGER.debug("Running first time setup")

        # Build the Zaptec hierarchy
        await zaptec.build()

        all_objects = set(zaptec)
        tracked_devices = all_objects
        all_selected_present = True

        # Selected chargers to add
        if configured_chargers is not None:
            _LOGGER.debug("Configured chargers: %s", configured_chargers)
            want = set(configured_chargers)

            # Chargers, not every zaptec object: only chargers reach `keep`, so a
            # non-charger id would count as present but drop out of tracked_devices.
            if not_present := want - {charger.id for charger in zaptec.chargers}:
                _LOGGER.error("Charger objects %s not found", not_present)
                all_selected_present = False

            # Calculate the objects to keep. From the list of chargers we
            # want to keep, we also want to keep the installation objects.
            keep = set()
            for charger in zaptec.chargers:
                if charger.id in want:
                    keep.add(charger.id)
                    # `is not None`, not truthiness: ZaptecBase is a Mapping, so an
                    # attribute-less installation is falsy - and untracked means deleted.
                    if charger.installation is not None:
                        keep.add(charger.installation.id)

            # These objects will be updated by the coordinator
            tracked_devices = keep

        return tracked_devices, all_selected_present
