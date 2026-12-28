"""Tests for statistics.py."""

from __future__ import annotations

from datetime import datetime, timezone

from custom_components.zaptec.statistics import (
    _floor_hour,
    bucket_sessions_hourly,
    first_session_hour,
)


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
