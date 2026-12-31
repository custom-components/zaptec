"""Tests for custom_components.zaptec.manager."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.helpers.device_registry import DeviceInfo
import pytest
from pyzaptec import Charger, Installation

from custom_components.zaptec import manager as manager_module
from custom_components.zaptec.const import DOMAIN, MANUFACTURER
from custom_components.zaptec.manager import (
    STREAM_RECONNECT_INIT_DELAY,
    STREAM_RECONNECT_MAX_DELAY,
    STREAM_RECONNECT_STABLE_TIME,
    ZaptecEntityDescription,
    ZaptecManager,
    _stream_supervisor,
)

CHARGER_ID = "e6f5a1b2-0000-4000-8000-000000000001"
CHARGER_SERIAL = "ZAP123456"


class FakeCoordinator:
    """Records what the stream callback asks of a device coordinator."""

    def __init__(self) -> None:
        """Initialize the counters."""
        self.listener_updates = 0
        self.polls = 0

    def async_update_listeners(self) -> None:
        """Count a listener update."""
        self.listener_updates += 1

    async def trigger_poll(self) -> None:
        """Count a triggered poll."""
        self.polls += 1


def stream_event(state_id: int, value: str) -> dict[str, Any]:
    """Build a stream event as Zaptec sends it for a charger observation."""
    return {
        "ChargerId": CHARGER_ID,
        "StateId": state_id,
        "Timestamp": "2026-09-09T21:35:34.625569Z",
        "ValueAsString": value,
    }


@pytest.fixture
def coordinator() -> FakeCoordinator:
    """Return the coordinator standing in for the tracked charger."""
    return FakeCoordinator()


@pytest.fixture
def manager(coordinator: FakeCoordinator) -> ZaptecManager:
    """Return a manager with one charger coordinator registered."""
    manager = ZaptecManager(
        None,  # type: ignore[arg-type]
        entry=None,  # type: ignore[arg-type]
        zaptec=None,  # type: ignore[arg-type]
        tracked_devices={CHARGER_ID},
    )
    manager.device_coordinators[CHARGER_ID] = coordinator  # type: ignore[assignment]
    return manager


@pytest.mark.asyncio
async def test_session_identifier_event_triggers_poll(
    manager: ZaptecManager, coordinator: FakeCoordinator
) -> None:
    """A session start polls for the observations Zaptec never streams."""
    await manager.stream_callback(stream_event(721, "ad55f97c-9c53-4de5-8003-f323ebd02080"))

    assert coordinator.polls == 1


@pytest.mark.asyncio
async def test_charger_operation_mode_event_triggers_poll(
    manager: ZaptecManager, coordinator: FakeCoordinator
) -> None:
    """An operation mode change polls for the CompletedSession written with it."""
    await manager.stream_callback(stream_event(710, "1"))

    assert coordinator.polls == 1


@pytest.mark.asyncio
async def test_unrelated_observation_does_not_trigger_poll(
    manager: ZaptecManager, coordinator: FakeCoordinator
) -> None:
    """Observations that carry their own value need no poll to be up to date."""
    await manager.stream_callback(stream_event(201, "29.088"))

    assert coordinator.polls == 0


@pytest.mark.asyncio
async def test_event_without_state_id_does_not_trigger_poll(
    manager: ZaptecManager, coordinator: FakeCoordinator
) -> None:
    """An event that carries no observation id cannot mark a session boundary."""
    await manager.stream_callback({"ChargerId": CHARGER_ID})

    assert coordinator.polls == 0


@pytest.mark.parametrize("state_id", [201, 721])
@pytest.mark.asyncio
async def test_stream_event_updates_listeners(
    manager: ZaptecManager, coordinator: FakeCoordinator, state_id: int
) -> None:
    """Every event refreshes the entities, whether or not it also polls."""
    await manager.stream_callback(stream_event(state_id, "1"))

    assert coordinator.listener_updates == 1


@pytest.mark.asyncio
async def test_event_for_untracked_charger_is_ignored(
    manager: ZaptecManager, coordinator: FakeCoordinator
) -> None:
    """A charger without a coordinator has nothing to update or poll."""
    event = stream_event(721, "ad55f97c-9c53-4de5-8003-f323ebd02080")
    event["ChargerId"] = "e6f5a1b2-0000-4000-8000-000000000002"

    await manager.stream_callback(event)

    assert coordinator.listener_updates == 0
    assert coordinator.polls == 0


def _fake_install() -> SimpleNamespace:
    """Return a stand-in for Installation carrying only what _stream_supervisor uses."""
    return SimpleNamespace(qual_id="Installation[nst-1]", stream_main=AsyncMock())


@pytest.mark.asyncio
async def test_stream_supervisor_stops_when_stream_main_returns_normally() -> None:
    """stream_main() returning None (e.g. 403/Forbidden) is a permanent stop."""
    install = _fake_install()
    install.stream_main.return_value = None

    await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    install.stream_main.assert_awaited_once()


@pytest.mark.asyncio
async def test_stream_supervisor_retries_on_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """A raised exception is retried, not left dead, using the initial backoff delay."""
    install = _fake_install()
    install.stream_main.side_effect = [ConnectionError("boom"), None]
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)
    # Neutralize jitter so the first delay is deterministically the init delay.
    monkeypatch.setattr(manager_module.random, "normalvariate", lambda mu, sigma: mu)  # noqa: ARG005

    await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    assert install.stream_main.await_count == 2  # noqa: PLR2004
    sleep_mock.assert_awaited_once()
    (delay,), _ = sleep_mock.await_args
    assert delay == pytest.approx(STREAM_RECONNECT_INIT_DELAY)


@pytest.mark.asyncio
async def test_stream_supervisor_backoff_never_exceeds_max_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Across many consecutive failures, every sleep delay stays within the cap."""
    install = _fake_install()
    install.stream_main.side_effect = [ConnectionError("boom")] * 10 + [None]
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    assert install.stream_main.await_count == 11  # noqa: PLR2004
    assert sleep_mock.await_count == 10  # noqa: PLR2004
    for (delay,), _ in sleep_mock.await_args_list:
        assert delay <= STREAM_RECONNECT_MAX_DELAY


@pytest.mark.asyncio
async def test_stream_supervisor_propagates_cancelled_error_without_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task cancellation (integration unload/reload) is not treated as a retryable failure."""
    install = _fake_install()
    install.stream_main.side_effect = asyncio.CancelledError()
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    with pytest.raises(asyncio.CancelledError):
        await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    install.stream_main.assert_awaited_once()


@pytest.mark.asyncio
async def test_stream_supervisor_logs_warning_once_then_debug(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Only the first failure of an outage logs at warning; the rest log at debug."""
    install = _fake_install()
    install.stream_main.side_effect = [ConnectionError("1"), ConnectionError("2"), None]
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    with caplog.at_level(logging.DEBUG, logger="custom_components.zaptec.manager"):
        await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    debugs = [r for r in caplog.records if r.levelno == logging.DEBUG]
    assert len(warnings) == 1
    assert len(debugs) == 1


@pytest.mark.asyncio
async def test_stream_supervisor_resets_backoff_after_stable_connection(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A connection that stayed up past the stable time counts as a fresh outage.

    Verified via logging: a failure treated as a new outage warns again (see
    test_stream_supervisor_logs_warning_once_then_debug for the same-outage
    case, which stays at DEBUG).
    """
    install = _fake_install()
    now = 0.0
    # Fail, then hold a connection past the stable time before failing again.
    attempts = iter([False, True])

    async def stream_main(*, on_connect: Callable[[], None], **kwargs: object) -> None:
        nonlocal now
        connects = next(attempts, None)
        if connects is None:
            return  # permanent stop, ends the supervisor loop
        if connects:
            on_connect()
            now += STREAM_RECONNECT_STABLE_TIME + 1
        raise ConnectionError("boom")

    install.stream_main.side_effect = stream_main
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)
    monkeypatch.setattr(manager_module.time, "monotonic", lambda: now)
    monkeypatch.setattr(manager_module.random, "normalvariate", lambda mu, sigma: mu)  # noqa: ARG005

    with caplog.at_level(logging.DEBUG, logger="custom_components.zaptec.manager"):
        await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2  # noqa: PLR2004  # both failures counted as separate outages
    (last_delay,), _ = sleep_mock.await_args_list[-1]
    assert last_delay == pytest.approx(STREAM_RECONNECT_INIT_DELAY)  # backoff restarted too


@pytest.mark.asyncio
async def test_stream_supervisor_logs_reconnect_count_on_connect(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Reconnecting logs how many attempts it took; the first connect stays quiet."""
    install = _fake_install()
    outcomes = iter([ConnectionError("1"), ConnectionError("2")])

    async def stream_main(*, on_connect: Callable[[], None], **kwargs: object) -> None:
        outcome = next(outcomes, None)
        if isinstance(outcome, Exception):
            raise outcome
        on_connect()

    install.stream_main.side_effect = stream_main
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    with caplog.at_level(logging.DEBUG, logger="custom_components.zaptec.manager"):
        await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    infos = [r for r in caplog.records if r.levelno == logging.INFO]
    assert len(infos) == 1
    assert "after 2 reconnect attempt(s)" in infos[0].getMessage()


@pytest.mark.asyncio
async def test_stream_supervisor_logs_traceback_only_for_unexpected_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An expected disconnect warns without a traceback; anything else keeps one."""
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    for error, has_traceback in ((ConnectionError("boom"), False), (ValueError("boom"), True)):
        install = _fake_install()
        install.stream_main.side_effect = [error, None]
        caplog.clear()

        with caplog.at_level(logging.DEBUG, logger="custom_components.zaptec.manager"):
            await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

        (warning,) = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert bool(warning.exc_info) is has_traceback


@pytest.mark.asyncio
async def test_stream_supervisor_stays_quiet_when_the_first_connect_succeeds(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Connecting without ever having failed reports no reconnect count."""
    install = _fake_install()

    async def stream_main(*, on_connect: Callable[[], None], **kwargs: object) -> None:
        on_connect()

    install.stream_main.side_effect = stream_main
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    with caplog.at_level(logging.DEBUG, logger="custom_components.zaptec.manager"):
        await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    assert not [r for r in caplog.records if r.levelno == logging.INFO]


@pytest.mark.asyncio
async def test_stream_supervisor_does_not_reset_when_the_retry_never_connects(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The uptime of an earlier connection must not carry over to a later attempt."""
    install = _fake_install()
    now = 0.0
    # Connect and stay up past the stable time, then fail without connecting at all.
    attempts = iter([True, False])

    async def stream_main(*, on_connect: Callable[[], None], **kwargs: object) -> None:
        nonlocal now
        connects = next(attempts, None)
        if connects is None:
            return  # permanent stop, ends the supervisor loop
        if connects:
            on_connect()
        now += STREAM_RECONNECT_STABLE_TIME + 1
        raise ConnectionError("boom")

    install.stream_main.side_effect = stream_main
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(manager_module.time, "monotonic", lambda: now)

    with caplog.at_level(logging.DEBUG, logger="custom_components.zaptec.manager"):
        await _stream_supervisor(install, cb=AsyncMock(), ssl_context=None)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1  # the second failure never connected, so it is the same outage


class FakeEntity:
    """Records the device info an entity is created with."""

    def __init__(self, *, device_info: DeviceInfo, **kwargs: object) -> None:
        """Store the device info."""
        self.device_info = device_info


def _device_link_setup(
    monkeypatch: pytest.MonkeyPatch, tracked: set[str]
) -> tuple[ZaptecManager, Installation, Charger, MagicMock]:
    """Return a manager with one installation and charger, and a fake device registry."""
    zaptec = SimpleNamespace(redact=lambda v, **_: v, show_all_updates=False)
    install = Installation({"Id": "inst-1", "Name": "Home"}, zaptec)  # type: ignore[arg-type]
    charger = Charger(
        {"Id": CHARGER_ID, "Name": "Garage", "DeviceId": CHARGER_SERIAL},
        zaptec,  # type: ignore[arg-type]
        installation=install,
    )
    zaptec.objects = lambda: [install, charger]

    registry = MagicMock()
    registry.async_get_or_create.return_value = SimpleNamespace(id="install-device-id")
    monkeypatch.setattr(manager_module.dr, "async_get", lambda _hass: registry)

    manager = ZaptecManager(
        None,  # type: ignore[arg-type]
        entry=SimpleNamespace(entry_id="entry-1"),  # type: ignore[arg-type]
        zaptec=zaptec,  # type: ignore[arg-type]
        tracked_devices=tracked,
    )
    manager.device_coordinators = {install.id: None, CHARGER_ID: None}  # type: ignore[dict-item]
    return manager, install, charger, registry


def test_charger_device_links_to_installation_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chargers point at the installation's device registry id, not its identifiers."""
    manager, install, charger, registry = _device_link_setup(monkeypatch, {"inst-1", CHARGER_ID})
    description = ZaptecEntityDescription(key="test", api_field="Test", cls=FakeEntity)  # type: ignore[arg-type]

    _, charger_entity = manager.create_entities_from_zaptec([description], [description])

    registry.async_get_or_create.assert_called_once_with(
        config_entry_id="entry-1",
        manufacturer=MANUFACTURER,
        identifiers={(DOMAIN, install.id)},
        model=install.model,
        name="Home",
    )
    assert charger_entity.device_info == DeviceInfo(
        manufacturer=MANUFACTURER,
        identifiers={(DOMAIN, CHARGER_ID)},
        model=charger.model,
        name="Garage",
        serial_number=CHARGER_SERIAL,
        via_device_id="install-device-id",
    )


def test_charger_device_without_tracked_installation_has_no_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An untracked installation gets no device, so the charger is not linked to one."""
    manager, _, charger, registry = _device_link_setup(monkeypatch, {CHARGER_ID})
    description = ZaptecEntityDescription(key="test", api_field="Test", cls=FakeEntity)  # type: ignore[arg-type]

    (charger_entity,) = manager.create_entities_from_zaptec([description], [description])

    registry.async_get_or_create.assert_not_called()
    assert charger_entity.device_info == DeviceInfo(
        manufacturer=MANUFACTURER,
        identifiers={(DOMAIN, CHARGER_ID)},
        model=charger.model,
        name="Garage",
        serial_number=CHARGER_SERIAL,
    )


class FakeZaptec:
    """Stands in for the Zaptec account hierarchy built by first_time_setup."""

    def __init__(self, charger_ids: list[str], installation_id: str | None = None) -> None:
        """Initialize the hierarchy."""
        installation = SimpleNamespace(id=installation_id) if installation_id else None
        self.chargers = [
            SimpleNamespace(id=cid, installation=installation) for cid in charger_ids
        ]
        self.build = AsyncMock()
        self._ids = set(charger_ids) | ({installation_id} if installation_id else set())

    def __iter__(self) -> Iterator[str]:
        """Iterate over all object ids."""
        return iter(self._ids)


@pytest.mark.asyncio
async def test_first_time_setup_without_chargers_tracks_nothing() -> None:
    """An account that logs in but sees no devices tracks nothing."""
    tracked, _ = await ZaptecManager.first_time_setup(FakeZaptec([]), configured_chargers=None)

    assert tracked == set()


@pytest.mark.asyncio
async def test_first_time_setup_without_selected_chargers_tracks_nothing() -> None:
    """Manually selected chargers that are all gone track nothing."""
    tracked, _ = await ZaptecManager.first_time_setup(
        FakeZaptec(["other"], installation_id="inst"), configured_chargers={CHARGER_ID}
    )

    assert tracked == set()


@pytest.mark.asyncio
async def test_first_time_setup_tracks_charger_and_installation() -> None:
    """A selected charger is tracked together with its installation."""
    tracked, _ = await ZaptecManager.first_time_setup(
        FakeZaptec([CHARGER_ID], installation_id="inst"), configured_chargers={CHARGER_ID}
    )

    assert tracked == {CHARGER_ID, "inst"}


@pytest.mark.asyncio
async def test_first_time_setup_tracks_installation_without_chargers() -> None:
    """An installation without chargers is still set up."""
    tracked, _ = await ZaptecManager.first_time_setup(
        FakeZaptec([], installation_id="inst"), configured_chargers=None
    )

    assert tracked == {"inst"}
