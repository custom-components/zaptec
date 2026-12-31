"""Import Zaptec charge history into Home Assistant's long-term statistics."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime, timedelta
from http import HTTPStatus
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.recorder import get_instance
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter
from pyzaptec import (
    AuthenticationError,
    Charger,
    InsufficientRoleError,
    RequestError,
    ZaptecApiError,
)

from .const import (
    DOMAIN,
    ZAPTEC_STATISTICS_BACKFILL_DAYS,
    ZAPTEC_STATISTICS_LATE_DAYS,
    ZAPTEC_STATISTICS_POLL_INTERVAL,
)

if TYPE_CHECKING:
    from .manager import ZaptecConfigEntry

_LOGGER = logging.getLogger(__name__)

_HOUR = timedelta(hours=1)

_HOUR_BOUNDARY_TOLERANCE = timedelta(seconds=5)
"""Hourly reports can arrive slightly early; this keeps them in the intended hour."""


def _floor_hour(value: datetime) -> datetime:
    """Floor to the UTC hour, or snap up if just before the next hour."""
    value = dt_util.as_utc(value)
    floor = value.replace(minute=0, second=0, microsecond=0)
    if value - floor >= _HOUR - _HOUR_BOUNDARY_TOLERANCE:
        floor += _HOUR
    return floor


def _energy_points(session: dict[str, Any]) -> list[tuple[datetime, float]]:
    """Return the timestamps and energy increments of a session.

    Zaptec documents the energy as cumulative, but it is the increment since
    the previous point (verified against signed meter values and session totals).
    """
    points = session.get("energyDetails")
    if not points:
        # Firmware before 3.2 only reports the session total
        points = [{"timestamp": session.get("endDateTime"), "energy": session.get("energy")}]
    return [
        (timestamp, point["energy"])
        for point in points
        if point["timestamp"]
        and point["energy"] is not None
        and (timestamp := dt_util.parse_datetime(point["timestamp"]))
    ]


def first_session_hour(sessions: Iterable[dict[str, Any]]) -> datetime | None:
    """Return the first hour that any of the sessions covers.

    Includes voided sessions, as they may have been imported before.
    """
    times: list[datetime] = []
    for session in sessions:
        times.extend(timestamp for timestamp, _ in _energy_points(session))
        if start := dt_util.parse_datetime(session.get("startDateTime") or ""):
            times.append(start)
    return _floor_hour(min(times)) if times else None


def bucket_sessions_hourly(
    sessions: Iterable[dict[str, Any]],
    *,
    since: datetime | None,
    running_sum: float,
    stored_hours: Iterable[datetime] = (),
) -> list[StatisticData]:
    """Convert archived charge sessions into hourly statistics.

    A report covers the hour before its timestamp, also after a gap in the
    reports. The final report of a session is irregular, so energy is never
    placed before the hour of the previous report.

    Hours before `since` are skipped, and `running_sum` is the total up to
    there. `stored_hours` are included even without energy, so that their
    outdated values are overwritten.
    """
    hourly: dict[datetime, float] = defaultdict(float)
    for hour in stored_hours:
        hourly[hour] = 0.0

    for session in sessions:
        if session.get("voided") or session.get("aborted"):
            continue
        previous: datetime | None = None
        for timestamp, energy in _energy_points(session):
            hour = _floor_hour(timestamp)
            if previous is not None:
                hour = max(hour - _HOUR, _floor_hour(previous))
            previous = timestamp
            hourly[hour] += energy

    statistics: list[StatisticData] = []
    for hour in sorted(hourly):
        if since is not None and hour < since:
            continue
        running_sum += hourly[hour]
        statistics.append(StatisticData(start=hour, state=hourly[hour], sum=running_sum))
    return statistics


class ZaptecStatisticsCoordinator(DataUpdateCoordinator[None]):
    """Imports one charger's archived sessions into HA long-term statistics.

    Independent of the live-state coordinators, so a failure here only affects
    the Energy Dashboard feed.
    """

    config_entry: ZaptecConfigEntry

    def __init__(
        self, hass: HomeAssistant, *, entry: ZaptecConfigEntry, charger: Charger, name_prefix: str
    ) -> None:
        """Initialize the statistics coordinator for one charger."""
        self.charger = charger
        self.statistic_id = f"{DOMAIN}:energy_{charger.id.replace('-', '')}"
        self.statistic_name = f"{name_prefix}{charger.name} Energy"
        self._role_warning_logged = False
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}-statistics-{charger.qual_id}",
            update_interval=timedelta(seconds=ZAPTEC_STATISTICS_POLL_INTERVAL),
        )

    async def _get_stored_sums(self, count: int) -> dict[datetime, float]:
        """Return the sum of the last `count` imported hours."""
        rows = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics,
            self.hass,
            count,
            self.statistic_id,
            True,  # noqa: FBT003
            {"sum"},
        )
        return {
            dt_util.utc_from_timestamp(row["start"]): row.get("sum") or 0.0
            for row in rows.get(self.statistic_id, [])
        }

    async def _get_sessions(
        self, last_hour: datetime | None
    ) -> tuple[list[dict[str, Any]], datetime | None]:
        """Return the sessions to import, and the hour from which they are complete."""
        now = dt_util.utcnow()
        oldest = _floor_hour(now - timedelta(days=ZAPTEC_STATISTICS_BACKFILL_DAYS))
        from_time = oldest
        if last_hour is not None:
            from_time = last_hour - timedelta(days=ZAPTEC_STATISTICS_LATE_DAYS)

        async def fetch(from_time: datetime) -> list[dict[str, Any]]:
            return [
                session
                async for session in self.charger.get_archived_sessions(
                    from_time=from_time, to_time=now
                )
            ]

        sessions = await fetch(from_time)
        since = first_session_hour(sessions)
        if since is None:
            return [], None
        since = max(since, oldest)

        # A long session can start before the fetched period. Get the other
        # sessions from that time too, as those hours will be overwritten.
        if since - _HOUR < from_time:
            sessions = await fetch(since - _HOUR)
        return sessions, since

    async def _async_update_data(self) -> None:
        """Import the archived sessions, overwriting the hours they cover.

        Overwriting instead of appending picks up sessions that share an hour
        with an imported session, arrive late or are changed afterwards.
        """
        last_hour = max(await self._get_stored_sums(1), default=None)
        try:
            sessions, since = await self._get_sessions(last_hour)
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed(err) from err
        except ZaptecApiError as err:
            if isinstance(err, InsufficientRoleError) or (
                isinstance(err, RequestError) and err.error_code == HTTPStatus.FORBIDDEN
            ):
                _LOGGER.log(
                    logging.DEBUG if self._role_warning_logged else logging.WARNING,
                    "No permission to read charge history for %s (requires Owner role), "
                    "skipping energy statistics import",
                    self.charger.qual_id,
                )
                self._role_warning_logged = True
                return
            raise UpdateFailed(err) from err
        if since is None:
            return

        # All stored hours from `since`, and the one before for the running sum.
        # Counted from now, as newer hours may have been stored in the meantime.
        stored = await self._get_stored_sums((dt_util.utcnow() - since) // _HOUR + 3)
        previous_hour = max((hour for hour in stored if hour < since), default=None)

        statistics = bucket_sessions_hourly(
            sessions,
            since=since,
            running_sum=stored[previous_hour] if previous_hour else 0.0,
            stored_hours=stored,
        )
        if not statistics:
            return

        metadata = StatisticMetaData(
            mean_type=StatisticMeanType.NONE,
            has_sum=True,
            name=self.statistic_name,
            source=DOMAIN,
            statistic_id=self.statistic_id,
            unit_class=EnergyConverter.UNIT_CLASS,
            unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        )
        async_add_external_statistics(self.hass, metadata, statistics)
