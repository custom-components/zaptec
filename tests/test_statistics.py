"""Tests for statistics.py."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
import logging
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    list_statistic_ids,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.recorder import get_instance
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.recorder.common import async_recorder_block_till_done
from pyzaptec import InsufficientRoleError, RequestConnectionError, RequestError, ZaptecApiError

from custom_components.zaptec.const import (
    CONF_PREFIX,
    DOMAIN,
    ZAPTEC_STATISTICS_BACKFILL_DAYS,
    ZAPTEC_STATISTICS_POLL_INTERVAL,
)
from custom_components.zaptec.statistics import (
    _floor_hour,
    bucket_sessions_hourly,
    first_session_hour,
)
from tests.conftest import CHARGER_DATA, make_charger, setup_integration

NOW = "2026-01-15T12:30:00+00:00"
STATISTIC_ID = f"{DOMAIN}:energy_chgmock1"


def _session(
    session_id: str,
    points: list[tuple[str, float]],
    *,
    end: str | None = None,
    energy: float = 0.0,
) -> dict:
    """Build a raw archived-session dict with the given energyDetails points."""
    return {
        "id": session_id,
        "endDateTime": end,
        "energy": energy,
        "energyDetails": [{"timestamp": ts, "energy": e} for ts, e in points],
    }


def test_single_session_within_one_hour() -> None:
    """A session with all points inside one hour produces a single bucket.

    Each point's `energy` is already the delta for that interval (confirmed
    live against OCMF-signed meter readings), so same-hour points sum
    directly rather than differencing against the previous point.
    """
    session = _session(
        "s1", [("2026-01-01T10:10:00+00:00", 1.0), ("2026-01-01T10:40:00+00:00", 2.5)]
    )

    result = bucket_sessions_hourly([session], since=None, running_sum=0.0)

    assert len(result) == 1
    assert result[0]["start"] == datetime(2026, 1, 1, 10, tzinfo=timezone.utc)  # noqa: UP017
    assert result[0]["state"] == 3.5  # noqa: PLR2004
    assert result[0]["sum"] == 3.5  # noqa: PLR2004


def test_session_spanning_two_hours_creates_two_buckets() -> None:
    """Successive points landing in different hours produce separate buckets.

    For back-to-back hourly reports (no gap), "the hour before this point"
    and "the previous point's hour" are the same hour, so this is the
    baseline case both attribution rules agree on.
    """
    session = _session(
        "s1",
        [
            ("2026-01-01T10:05:00+00:00", 0.0),
            ("2026-01-01T11:00:00+00:00", 1.0),
            ("2026-01-01T12:00:00+00:00", 1.6),
        ],
    )

    result = bucket_sessions_hourly([session], since=None, running_sum=0.0)

    assert [r["start"] for r in result] == [
        datetime(2026, 1, 1, 10, tzinfo=timezone.utc),  # noqa: UP017
        datetime(2026, 1, 1, 11, tzinfo=timezone.utc),  # noqa: UP017
    ]
    assert result[0]["state"] == 1.0
    assert result[0]["sum"] == 1.0
    assert result[1]["state"] == 1.6  # noqa: PLR2004
    assert result[1]["sum"] == 2.6  # noqa: PLR2004


def test_delta_after_a_multi_hour_gap_is_attributed_to_the_hour_before_the_report() -> None:
    """A report following a multi-hour gap attributes to the hour before it.

    Live-confirmed (2026-07-12, cross-checked against the charger's power
    sensor): a report at 14:00 following a gap since 10:00 actually described
    charging that happened around 13:00, not 10:00 (the gap's start hour).
    """
    session = _session(
        "s1",
        [
            ("2026-01-01T09:00:00+00:00", 0.0),
            ("2026-01-01T10:00:00+00:00", 0.184),
            ("2026-01-01T14:00:00+00:00", 0.212),  # 4-hour gap since the last report
        ],
    )

    result = bucket_sessions_hourly([session], since=None, running_sum=0.0)

    assert [r["start"] for r in result] == [
        datetime(2026, 1, 1, 9, tzinfo=timezone.utc),  # noqa: UP017
        datetime(2026, 1, 1, 13, tzinfo=timezone.utc),  # noqa: UP017
    ]
    assert result[0]["state"] == 0.184  # noqa: PLR2004
    assert result[0]["sum"] == 0.184  # noqa: PLR2004
    assert result[1]["state"] == 0.212  # noqa: PLR2004
    assert result[1]["sum"] == 0.396  # noqa: PLR2004


def test_session_end_is_not_walked_back_past_the_previous_report() -> None:
    """A session's real end must use the previous report's hour, not its own.

    Unlike a report on a scheduled hourly tick, an irregular end timestamp
    isn't a tick to walk back an hour from.
    """
    session = _session(
        "s1",
        [
            ("2026-01-01T14:00:00+00:00", 0.835),
            ("2026-01-01T14:18:54+00:00", 0.279),
        ],
    )

    result = bucket_sessions_hourly([session], since=None, running_sum=0.0)

    assert len(result) == 1
    assert result[0]["start"] == datetime(2026, 1, 1, 14, tzinfo=timezone.utc)  # noqa: UP017
    assert result[0]["state"] == 0.835 + 0.279


def test_hours_before_since_are_skipped() -> None:
    """Hours before `since` are already in the running sum."""
    session = _session(
        "s1",
        [
            ("2026-01-01T11:50:00+00:00", 0.0),
            ("2026-01-01T12:50:00+00:00", 1.5),
            ("2026-01-01T13:50:00+00:00", 2.0),
        ],
    )
    noon = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)  # noqa: UP017

    result = bucket_sessions_hourly([session], since=noon, running_sum=3.0)

    assert [(r["start"], r["sum"]) for r in result] == [(noon, 5.0)]


def test_new_session_in_an_imported_hour_is_added() -> None:
    """A session in the same hour as an imported session doesn't lose energy."""
    first = _session(
        "s1", [("2026-01-01T10:00:00+00:00", 0.0), ("2026-01-01T10:20:00+00:00", 5.0)]
    )
    second = _session(
        "s2",
        [
            ("2026-01-01T10:40:00+00:00", 0.0),
            ("2026-01-01T11:00:00+00:00", 3.0),
            ("2026-01-01T11:30:00+00:00", 4.0),
        ],
    )
    imported = bucket_sessions_hourly([first], since=None, running_sum=0.0)

    result = bucket_sessions_hourly(
        [first, second],
        since=first_session_hour([first, second]),
        running_sum=0.0,
        stored_hours=[r["start"] for r in imported],
    )

    assert [(r["start"].hour, r["sum"]) for r in result] == [(10, 8.0), (11, 12.0)]


def test_late_session_raises_the_sum_of_later_hours() -> None:
    """A session that arrives after a newer one is added in its own hour."""
    late = _session(
        "s1", [("2026-01-01T06:10:00+00:00", 0.0), ("2026-01-01T06:50:00+00:00", 2.0)]
    )
    newer = _session("s2", [("2026-01-01T10:10:00+00:00", 5.0)])

    result = bucket_sessions_hourly([newer, late], since=None, running_sum=1.0)

    assert [(r["start"].hour, r["sum"]) for r in result] == [(6, 3.0), (10, 8.0)]


def test_stored_hour_without_energy_is_overwritten() -> None:
    """The energy of a session that was voided after the import is removed."""
    voided = _session("s1", [("2026-01-01T10:10:00+00:00", 5.0)])
    voided["voided"] = True
    ten = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)  # noqa: UP017

    result = bucket_sessions_hourly([voided], since=ten, running_sum=1.0, stored_hours=[ten])

    assert [(r["start"], r["state"], r["sum"]) for r in result] == [(ten, 0.0, 1.0)]


def test_first_session_hour() -> None:
    """The first hour comes from the start time or the points, also if voided."""
    session = _session("s1", [("2026-01-01T09:59:50+00:00", 0.0)])
    session["startDateTime"] = "2026-01-01T10:00:01+00:00"
    voided = {"voided": True, "startDateTime": "2026-01-01T07:30:00+00:00"}

    assert first_session_hour([]) is None
    assert first_session_hour([session]) == datetime(2026, 1, 1, 9, tzinfo=timezone.utc)  # noqa: UP017
    assert first_session_hour([session, voided]) == datetime(2026, 1, 1, 7, tzinfo=timezone.utc)  # noqa: UP017


def test_session_without_energy_details_falls_back_to_total() -> None:
    """A legacy session with no energyDetails uses its total energy at endDateTime."""
    session = {
        "id": "s1",
        "endDateTime": "2026-01-01T10:45:00+00:00",
        "energy": 3.0,
        "energyDetails": [],
    }

    result = bucket_sessions_hourly([session], since=None, running_sum=0.0)

    assert len(result) == 1
    assert result[0]["start"] == datetime(2026, 1, 1, 10, tzinfo=timezone.utc)  # noqa: UP017
    assert result[0]["state"] == 3.0  # noqa: PLR2004


def test_running_sum_carries_across_sessions() -> None:
    """The running sum accumulates across multiple sessions, oldest first."""
    session1 = _session("s1", [("2026-01-01T10:10:00+00:00", 1.0)])
    session2 = _session("s2", [("2026-01-01T12:10:00+00:00", 2.0)])

    result = bucket_sessions_hourly([session1, session2], since=None, running_sum=10.0)

    assert [r["sum"] for r in result] == [11.0, 13.0]


def test_voided_and_aborted_sessions_are_skipped() -> None:
    """Voided/aborted sessions have no meaningful energy and must not be counted."""
    voided = _session("s1", [("2026-01-01T10:10:00+00:00", 1.0)])
    voided["voided"] = True
    aborted = _session("s2", [("2026-01-01T11:10:00+00:00", 2.0)])
    aborted["aborted"] = True
    real = _session("s3", [("2026-01-01T12:10:00+00:00", 3.0)])

    result = bucket_sessions_hourly([voided, aborted, real], since=None, running_sum=0.0)

    assert len(result) == 1
    assert result[0]["start"] == datetime(2026, 1, 1, 12, tzinfo=timezone.utc)  # noqa: UP017
    assert result[0]["state"] == 3.0  # noqa: PLR2004


def test_bucket_sessions_hourly_uses_camelcase_keys() -> None:
    """Regression test: /api/sessions/archived genuinely returns camelCase (confirmed live 2026-07-12), unlike every other Zaptec endpoint's PascalCase - this must keep working."""
    session = {
        "id": "b9b00000-0000-0000-0000-000000000000",
        "chargerId": "c1",
        "startDateTime": "2026-01-01T09:00:00+00:00",
        "endDateTime": "2026-01-01T10:00:00+00:00",
        "energy": 1.5,
        "energyDetails": [{"timestamp": "2026-01-01T09:30:00+00:00", "energy": 1.5}],
        "voided": False,
        "aborted": False,
    }

    result = bucket_sessions_hourly([session], since=None, running_sum=0.0)

    assert len(result) == 1
    assert result[0]["state"] == 1.5  # noqa: PLR2004


def test_floor_hour_snaps_reports_a_few_seconds_early_to_the_next_hour() -> None:
    """A report a few seconds early still floors to its intended hour.

    Zaptec reports land within ~200ms of the hour in practice, but nothing
    guarantees that across all firmware/devices.
    """
    noon = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)  # noqa: UP017
    eleven = datetime(2026, 1, 1, 11, tzinfo=timezone.utc)  # noqa: UP017

    # Comfortably inside the hour: floors normally, no snapping.
    assert _floor_hour(datetime(2026, 1, 1, 12, 0, 3, tzinfo=timezone.utc)) == noon  # noqa: UP017
    # A few seconds early: within tolerance, snaps up to the intended hour.
    assert _floor_hour(datetime(2026, 1, 1, 11, 59, 58, tzinfo=timezone.utc)) == noon  # noqa: UP017
    # Comfortably early (outside tolerance): floors down as normal.
    assert _floor_hour(datetime(2026, 1, 1, 11, 59, 50, tzinfo=timezone.utc)) == eleven  # noqa: UP017


def _charge(hour: str, energy: float, **extra: bool) -> dict:
    """Build an archived session that charged within one hour, such as "2026-01-14T10"."""
    end = f"{hour}:50:00+00:00"
    session = _session(hour, [(end, energy)], end=end, energy=energy)
    return {**session, "startDateTime": f"{hour}:10:00+00:00", **extra}


def _serve(archive: list[dict]) -> Callable[..., AsyncGenerator[dict]]:
    """Return a `get_archived_sessions` that filters `archive` on end time, like Zaptec."""

    async def _get(*, from_time: datetime, to_time: datetime) -> AsyncGenerator[dict]:
        for session in list(archive):
            if from_time <= datetime.fromisoformat(session["endDateTime"]) <= to_time:
                yield session

    return _get


def _fail(err: ZaptecApiError) -> Callable[..., AsyncGenerator[dict]]:
    """Return a `get_archived_sessions` that raises on the first iteration, like Zaptec."""

    async def _get(**_period: datetime) -> AsyncGenerator[dict]:
        raise err
        yield  # Makes this a generator

    return _get


@pytest.fixture
def archive() -> list[dict]:
    """The sessions in Zaptec's archive. Tests can change it between imports."""
    return []


@pytest.fixture
def charger(
    mock_zaptec: MagicMock, archive: list[dict], freezer: FrozenDateTimeFactory
) -> MagicMock:
    """The charger from `mock_zaptec`, serving `archive`, with the time set to `NOW`."""
    freezer.move_to(NOW)
    # The stream task never ends, so waiting for the background import would hang
    mock_zaptec.installations = []
    charger = mock_zaptec.chargers[0]
    charger.get_archived_sessions.side_effect = _serve(archive)
    return charger


async def _setup_and_import(
    hass: HomeAssistant, entry: MockConfigEntry, mock_zaptec: MagicMock
) -> None:
    """Set the integration up and wait for the first import."""
    await setup_integration(hass, entry, mock_zaptec)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _next_import(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Move the time to the next hourly import and wait for it."""
    # The next read must see what the previous import stored
    await async_recorder_block_till_done(hass)
    freezer.tick(timedelta(seconds=ZAPTEC_STATISTICS_POLL_INTERVAL + 1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _stored_sums(
    hass: HomeAssistant, statistic_id: str = STATISTIC_ID
) -> list[tuple[str, float]]:
    """Return the stored hours, such as "2026-01-14T10", with their sums."""
    await async_recorder_block_till_done(hass)
    rows = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {statistic_id},
        "hour",
        None,
        {"sum"},
    )
    return [
        (dt_util.utc_from_timestamp(row["start"]).strftime("%Y-%m-%dT%H"), row["sum"])
        for row in rows.get(statistic_id, [])
    ]


async def _stored_metadata(hass: HomeAssistant) -> list[dict]:
    """Return the metadata of the energy statistics, which is empty if none exist."""
    await async_recorder_block_till_done(hass)
    return await get_instance(hass).async_add_executor_job(
        list_statistic_ids, hass, {STATISTIC_ID}
    )


@pytest.mark.usefixtures("recorder_mock", "charger")
async def test_setup_imports_the_archive(
    hass: HomeAssistant, mock_zaptec: MagicMock, archive: list[dict]
) -> None:
    """The first import stores the archived sessions as an energy statistic."""
    archive += [_charge("2026-01-02T10", 2.0), _charge("2026-01-14T11", 5.0)]
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_USERNAME: "user", CONF_PASSWORD: "pass", CONF_PREFIX: "Home"}
    )

    await _setup_and_import(hass, entry, mock_zaptec)

    assert await _stored_sums(hass) == [("2026-01-02T10", 2.0), ("2026-01-14T11", 7.0)]
    (metadata,) = await _stored_metadata(hass)
    assert metadata["name"] == "Home Mock Charger Energy"
    assert metadata["statistics_unit_of_measurement"] == UnitOfEnergy.KILO_WATT_HOUR
    assert metadata["has_sum"]


@pytest.mark.parametrize(
    "sessions",
    [
        pytest.param([], id="empty-archive"),
        pytest.param([_charge("2026-01-14T10", 2.0, voided=True)], id="only-voided"),
    ],
)
@pytest.mark.usefixtures("recorder_mock")
async def test_nothing_is_stored_without_energy(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    archive: list[dict],
    sessions: list[dict],
) -> None:
    """No statistic is created for a charger that has no energy to report."""
    archive += sessions

    await _setup_and_import(hass, mock_config_entry, mock_zaptec)

    charger.get_archived_sessions.assert_called()
    assert await _stored_metadata(hass) == []


@pytest.mark.usefixtures("recorder_mock", "charger")
async def test_backfill_is_limited(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    archive: list[dict],
) -> None:
    """Hours before the backfill period are left out of a session that ends in it."""
    oldest = datetime.fromisoformat(NOW).replace(minute=0) - timedelta(
        days=ZAPTEC_STATISTICS_BACKFILL_DAYS
    )
    ends = [(oldest + timedelta(hours=n)).isoformat() for n in (-1, 0, 1)]
    session = _session("s1", [(end, 1.0) for end in ends], end=ends[-1])
    archive.append(session)

    await _setup_and_import(hass, mock_config_entry, mock_zaptec)

    assert await _stored_sums(hass) == [(oldest.strftime("%Y-%m-%dT%H"), 1.0)]


@pytest.mark.usefixtures("recorder_mock")
async def test_import_does_not_block_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    archive: list[dict],
) -> None:
    """Setup completes while the first import is still waiting for Zaptec."""
    archive.append(_charge("2026-01-14T10", 2.0))
    respond = asyncio.Event()

    async def _slow(**period: datetime) -> AsyncGenerator[dict]:
        await respond.wait()
        async for session in _serve(archive)(**period):
            yield session

    charger.get_archived_sessions.side_effect = _slow

    await setup_integration(hass, mock_config_entry, mock_zaptec)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert await _stored_sums(hass) == []

    respond.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert await _stored_sums(hass) == [("2026-01-14T10", 2.0)]


@pytest.mark.usefixtures("recorder_mock", "charger")
async def test_new_sessions_are_imported_hourly(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    archive: list[dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Every hourly import adds the sessions that were archived since."""
    await _setup_and_import(hass, mock_config_entry, mock_zaptec)

    archive.append(_charge("2026-01-15T12", 2.0))
    await _next_import(hass, freezer)
    assert await _stored_sums(hass) == [("2026-01-15T12", 2.0)]

    archive.append(_charge("2026-01-15T13", 3.0))
    await _next_import(hass, freezer)
    assert await _stored_sums(hass) == [("2026-01-15T12", 2.0), ("2026-01-15T13", 5.0)]


@pytest.mark.usefixtures("recorder_mock")
async def test_unload_stops_the_hourly_import(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Zaptec is no longer asked for sessions after an unload."""
    await _setup_and_import(hass, mock_config_entry, mock_zaptec)
    charger.get_archived_sessions.assert_called_once()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await _next_import(hass, freezer)

    charger.get_archived_sessions.assert_called_once()


@pytest.mark.usefixtures("recorder_mock")
async def test_unload_cancels_a_running_import(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
) -> None:
    """An unload doesn't wait for a running import, and nothing is stored afterwards."""
    started = asyncio.Event()
    respond = asyncio.Event()

    async def _slow(**_period: datetime) -> AsyncGenerator[dict]:
        started.set()
        await respond.wait()
        yield _charge("2026-01-14T10", 2.0)

    charger.get_archived_sessions.side_effect = _slow
    await setup_integration(hass, mock_config_entry, mock_zaptec)
    await started.wait()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    respond.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await _stored_sums(hass) == []


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        pytest.param(
            [
                _charge("2026-01-10T10", 2.0),
                _charge("2026-01-12T10", 1.0),
                _charge("2026-01-14T10", 5.0),
            ],
            [("2026-01-10T10", 2.0), ("2026-01-12T10", 3.0), ("2026-01-14T10", 8.0)],
            id="late-session",
        ),
        pytest.param(
            [
                _charge("2026-01-10T10", 2.0),
                _charge("2026-01-14T10", 5.0),
                _charge("2026-01-14T10", 3.0),
            ],
            [("2026-01-10T10", 2.0), ("2026-01-14T10", 10.0)],
            id="session-in-an-imported-hour",
        ),
        pytest.param(
            [_charge("2026-01-10T10", 2.0, voided=True), _charge("2026-01-14T10", 5.0)],
            [("2026-01-10T10", 0.0), ("2026-01-14T10", 5.0)],
            id="voided-session",
        ),
    ],
)
@pytest.mark.usefixtures("recorder_mock", "charger")
async def test_archive_changes_correct_the_imported_hours(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    archive: list[dict],
    freezer: FrozenDateTimeFactory,
    changed: list[dict],
    expected: list[tuple[str, float]],
) -> None:
    """Hours that were already imported follow later changes in the archive."""
    archive += [_charge("2026-01-10T10", 2.0), _charge("2026-01-14T10", 5.0)]
    await _setup_and_import(hass, mock_config_entry, mock_zaptec)
    assert await _stored_sums(hass) == [("2026-01-10T10", 2.0), ("2026-01-14T10", 7.0)]

    archive[:] = changed
    await _next_import(hass, freezer)

    assert await _stored_sums(hass) == expected


@pytest.mark.usefixtures("recorder_mock", "charger")
async def test_long_session_keeps_older_sessions(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    archive: list[dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """A session that started before the re-read week doesn't erase others from that time."""
    archive += [
        _charge("2025-12-31T10", 4.0),
        _charge("2026-01-01T10", 1.0),
        _charge("2026-01-05T10", 2.0),
        _charge("2026-01-14T10", 5.0),
    ]
    await _setup_and_import(hass, mock_config_entry, mock_zaptec)

    long_session = _session(
        "long",
        [
            ("2026-01-04T10:05:00+00:00", 0.0),
            ("2026-01-04T11:00:00+00:00", 10.0),
            ("2026-01-15T12:00:00+00:00", 20.0),
        ],
        end="2026-01-15T12:00:00+00:00",
    )
    archive.append({**long_session, "startDateTime": "2026-01-04T10:05:00+00:00"})
    await _next_import(hass, freezer)

    assert await _stored_sums(hass) == [
        ("2025-12-31T10", 4.0),
        ("2026-01-01T10", 5.0),
        ("2026-01-04T10", 15.0),
        ("2026-01-05T10", 17.0),
        ("2026-01-14T10", 22.0),
        ("2026-01-15T11", 42.0),
    ]


@pytest.mark.usefixtures("recorder_mock")
async def test_sum_continues_when_hours_are_stored_during_an_import(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    archive: list[dict],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Newer hours that appear while fetching don't make the sum restart from zero."""
    archive += [_charge("2026-01-01T10", 10.0), _charge("2026-01-14T10", 5.0)]
    await _setup_and_import(hass, mock_config_entry, mock_zaptec)
    newer = [f"2026-01-14T{hour}" for hour in range(12, 20)]

    async def _store_newer_hours(**period: datetime) -> AsyncGenerator[dict]:
        async_add_external_statistics(
            hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name="Mock Charger Energy",
                source=DOMAIN,
                statistic_id=STATISTIC_ID,
                unit_class="energy",
                unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            ),
            [
                StatisticData(
                    start=datetime.fromisoformat(f"{hour}:00:00+00:00"), state=1.0, sum=15.0 + n
                )
                for n, hour in enumerate(newer, start=1)
            ],
        )
        await async_recorder_block_till_done(hass)
        async for session in _serve(archive)(**period):
            yield session

    archive += [_charge(hour, 1.0) for hour in newer]
    charger.get_archived_sessions.side_effect = _store_newer_hours
    await _next_import(hass, freezer)

    assert await _stored_sums(hass) == [
        ("2026-01-01T10", 10.0),
        ("2026-01-14T10", 15.0),
        *((hour, 15.0 + n) for n, hour in enumerate(newer, start=1)),
    ]


MISSING_ROLE_ERRORS = [
    pytest.param(InsufficientRoleError("not an owner"), id="insufficient-role"),
    pytest.param(RequestError("forbidden", HTTPStatus.FORBIDDEN), id="http-403"),
]
OTHER_ERRORS = [
    pytest.param(RequestError("internal", HTTPStatus.INTERNAL_SERVER_ERROR), id="http-500"),
    pytest.param(RequestConnectionError("down"), id="connection"),
]


@pytest.mark.parametrize("err", MISSING_ROLE_ERRORS)
@pytest.mark.usefixtures("recorder_mock")
async def test_missing_owner_role_warns_once(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    err: ZaptecApiError,
) -> None:
    """Without the Owner role there is one warning, not one every hour."""
    charger.get_archived_sessions.side_effect = _fail(err)

    await _setup_and_import(hass, mock_config_entry, mock_zaptec)
    await _next_import(hass, freezer)

    assert charger.get_archived_sessions.call_count == 2  # noqa: PLR2004
    levels = [r.levelno for r in caplog.records if "requires Owner role" in r.message]
    assert levels == [logging.WARNING, logging.DEBUG]
    assert "Error fetching zaptec-statistics" not in caplog.text


@pytest.mark.parametrize("err", OTHER_ERRORS)
@pytest.mark.usefixtures("recorder_mock")
async def test_other_errors_are_reported_as_failed_update(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    caplog: pytest.LogCaptureFixture,
    err: ZaptecApiError,
) -> None:
    """Other API errors are logged as such, and don't affect the rest of the integration."""
    charger.get_archived_sessions.side_effect = _fail(err)

    await _setup_and_import(hass, mock_config_entry, mock_zaptec)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Error fetching zaptec-statistics" in caplog.text
    assert "requires Owner role" not in caplog.text


@pytest.mark.parametrize("err", [*MISSING_ROLE_ERRORS, *OTHER_ERRORS])
@pytest.mark.usefixtures("recorder_mock")
async def test_import_resumes_after_an_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    archive: list[dict],
    freezer: FrozenDateTimeFactory,
    err: ZaptecApiError,
) -> None:
    """The next hourly import still runs after a failed one."""
    archive.append(_charge("2026-01-14T10", 2.0))
    charger.get_archived_sessions.side_effect = _fail(err)
    await _setup_and_import(hass, mock_config_entry, mock_zaptec)
    assert await _stored_sums(hass) == []

    charger.get_archived_sessions.side_effect = _serve(archive)
    await _next_import(hass, freezer)

    assert await _stored_sums(hass) == [("2026-01-14T10", 2.0)]


async def test_setup_without_recorder(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    charger: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without the recorder only the energy statistics are skipped."""
    await _setup_and_import(hass, mock_config_entry, mock_zaptec)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    charger.get_archived_sessions.assert_not_called()
    assert "fetching zaptec-statistics" not in caplog.text


@pytest.mark.usefixtures("recorder_mock", "charger")
async def test_each_charger_has_its_own_statistic(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_zaptec: MagicMock,
    archive: list[dict],
) -> None:
    """The energy of several chargers is stored separately."""
    archive.append(_charge("2026-01-14T10", 2.0))
    second = make_charger({**CHARGER_DATA, "Id": "chg-mock-2", "Name": "Second Charger"})
    second.get_archived_sessions.side_effect = _serve([_charge("2026-01-14T11", 3.0)])
    objects = {obj.id: obj for obj in [*mock_zaptec.objects(), second]}
    mock_zaptec.__getitem__.side_effect = objects.__getitem__
    mock_zaptec.__iter__.side_effect = lambda: iter(objects)
    mock_zaptec.objects.return_value = list(objects.values())
    mock_zaptec.chargers.append(second)

    await _setup_and_import(hass, mock_config_entry, mock_zaptec)

    assert await _stored_sums(hass) == [("2026-01-14T10", 2.0)]
    assert await _stored_sums(hass, f"{DOMAIN}:energy_chgmock2") == [("2026-01-14T11", 3.0)]
