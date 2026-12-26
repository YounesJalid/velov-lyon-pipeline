"""Extrait Parquet de la démo : export, reconstruction et taille maximale."""

from datetime import datetime, timedelta

import duckdb
import pytest

from tests.dashboard_fixtures import STATIONS, STEP, T0, build_db
from velov_pipeline.dashboard.data import DashboardData
from velov_pipeline.demo_extract import (
    build_demo_db,
    export_extract,
    main,
    paris_midnight_to_utc,
)
from velov_pipeline.storage import DuckDBStore

# La base de test contient 6 relevés (T0, T0 + 5 min, ...). On garde les relevés 1 à 3.
START = T0 + STEP
END = T0 + 4 * STEP


@pytest.fixture
def source(tmp_path):
    """Base de test avec une adresse, des collectes (dont un échec) et de la météo."""
    path = build_db(tmp_path / "source.duckdb")
    with DuckDBStore(path) as store:
        store.conn.execute("UPDATE stations SET address = '1 rue du Test'")
        for i in range(6):
            store.conn.execute(
                "INSERT INTO collection_runs (started_at_utc, finished_at_utc, status, "
                "error_message) VALUES (?, ?, 'error', 'détail technique')",
                [T0 + i * STEP, T0 + i * STEP],
            )
        for hour in (START, END):
            store.conn.execute(
                "INSERT INTO weather_hourly VALUES (?, 5, 0, 10, 1, 50, 45.7, 4.8, ?)", [hour, T0]
            )
    return path


@pytest.fixture
def demo_db(source, tmp_path):
    """Export puis reconstruction, comme chez l'hébergeur."""
    export_extract(source, tmp_path / "extract", START, END)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    return build_demo_db(tmp_path / "extract", work_dir)


def test_period_includes_start_and_excludes_end(demo_db):
    with duckdb.connect(str(demo_db), read_only=True) as conn:
        for table, column in (
            ("station_status", "feed_last_updated_utc"),
            ("collection_runs", "started_at_utc"),
        ):
            query = f"SELECT min({column}), max({column}) FROM {table}"
            assert conn.execute(query).fetchone() == (START, END - STEP)
        assert conn.execute("SELECT time_utc FROM weather_hourly").fetchall() == [(START,)]


def test_private_columns_are_empty(demo_db):
    with duckdb.connect(str(demo_db), read_only=True) as conn:
        assert conn.execute("SELECT count(address) FROM stations").fetchone()[0] == 0
        assert conn.execute("SELECT count(error_message) FROM collection_runs").fetchone()[0] == 0


def test_round_trip_keeps_the_rows_and_feeds_the_dashboard(source, tmp_path, demo_db):
    counts = export_extract(source, tmp_path / "again", START, END)
    assert counts["stations"] == len(STATIONS)
    assert counts["station_status"] == 3 * len(STATIONS)
    with duckdb.connect(str(demo_db), read_only=True) as conn:
        for table, expected in counts.items():
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == expected
        assert DashboardData(conn).overview().n_snapshots == 3


def test_export_refuses_an_extract_that_is_too_big(source, tmp_path):
    with pytest.raises(ValueError, match="trop lourd"):
        export_extract(source, tmp_path / "extract", START, END, max_bytes=100)


def test_export_without_readings_writes_nothing(source, tmp_path):
    much_later = T0 + timedelta(days=30)
    with pytest.raises(ValueError, match="aucun relevé"):
        export_extract(source, tmp_path / "extract", much_later, much_later + STEP)
    assert not (tmp_path / "extract").exists()


def test_paris_midnight_in_winter_and_summer():
    assert paris_midnight_to_utc("2026-12-24") == datetime(2026, 12, 23, 23, 0)
    assert paris_midnight_to_utc("2026-07-01") == datetime(2026, 6, 30, 22, 0)


def test_command_line(source, tmp_path, capsys):
    args = ["--source", str(source), "--out", str(tmp_path / "extract")]
    assert main([*args, "--start", "2026-11-30", "--end", "2026-12-01"]) == 0
    assert "Taille totale" in capsys.readouterr().out
    assert main([*args, "--start", "2026-12-01", "--end", "2026-11-30"]) == 1
    assert "Export impossible" in capsys.readouterr().out
