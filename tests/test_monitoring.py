from datetime import UTC, datetime, timedelta

import pytest

from velov_pipeline.monitoring import build_report, format_report
from velov_pipeline.storage import DuckDBStore, RunRecord

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
NOW_NAIVE = NOW.replace(tzinfo=None)


@pytest.fixture
def store(tmp_path):
    with DuckDBStore(tmp_path / "m.duckdb") as s:
        yield s


def add_run(store, minutes_ago, status="success", error=None):
    t = NOW - timedelta(minutes=minutes_ago)
    store.record_run(RunRecord(started_at=t, finished_at=t, status=status, error_message=error))


def test_empty_database_is_unhealthy(store):
    report = build_report(store.conn, NOW_NAIVE)
    assert report.last_success is None
    assert not report.is_healthy(timedelta(minutes=15))
    assert "Aucune collecte" in format_report(report, timedelta(minutes=15))


def test_regular_runs_are_healthy_without_gaps(store):
    for m in range(0, 60, 5):
        add_run(store, m)
    report = build_report(store.conn, NOW_NAIVE, window=timedelta(hours=1))

    assert report.is_healthy(timedelta(minutes=15))
    assert report.successes == 12
    assert report.gaps == []
    assert report.expected_runs == 12


def test_detects_gap_and_errors(store):
    add_run(store, 120)
    add_run(store, 115)
    add_run(store, 100, status="error", error="timeout")
    add_run(store, 40)  # trou de 75 min entre -115 et -40
    add_run(store, 35)

    report = build_report(store.conn, NOW_NAIVE, window=timedelta(hours=3))

    assert report.errors == 1
    assert report.last_error == "timeout"
    assert len(report.gaps) == 1
    assert report.gaps[0].duration == timedelta(minutes=75)
    # Dernier succès il y a 35 min : au-delà du seuil de 15 min.
    assert not report.is_healthy(timedelta(minutes=15))
    text = format_report(report, timedelta(minutes=15))
    assert "ALERTE" in text and "1 trou(s)" in text


def test_runs_outside_window_are_ignored(store):
    add_run(store, 60 * 30)  # il y a 30 h
    add_run(store, 5)
    report = build_report(store.conn, NOW_NAIVE, window=timedelta(hours=24))
    assert report.successes == 1
    assert report.gaps == []
