from datetime import UTC, datetime, timedelta, timezone

import pytest

from tests.conftest import LAST_UPDATED
from velov_pipeline.gbfs.collector import FeedSnapshot
from velov_pipeline.gbfs.models import StationInformation, StationStatus
from velov_pipeline.storage import DuckDBStore, RunRecord
from velov_pipeline.storage.duckdb_store import to_naive_utc

NOW = datetime.fromtimestamp(LAST_UPDATED, tz=UTC)


def info(station_id="1024", name="ROUVILLE", capacity=17) -> StationInformation:
    return StationInformation(
        station_id=station_id, name=name, lat=45.77, lon=4.82, address="PLACE", capacity=capacity
    )


def status(station_id="1024", bikes=14, last_reported=NOW) -> StationStatus:
    return StationStatus(
        station_id=station_id,
        num_bikes_available=bikes,
        num_docks_available=3,
        is_installed=True,
        is_renting=True,
        is_returning=True,
        last_reported=last_reported,
        vehicle_types_available=[{"vehicle_type_id": "electrical", "count": bikes}],
    )


def snapshot(stations, fetched_at=NOW, feed_updated=NOW) -> FeedSnapshot:
    return FeedSnapshot(
        feed_name="test", fetched_at=fetched_at, last_updated=feed_updated, stations=stations
    )


@pytest.fixture
def store(tmp_path):
    with DuckDBStore(tmp_path / "sub" / "test.duckdb") as s:
        yield s


def test_schema_creation_is_idempotent(tmp_path):
    path = tmp_path / "x.duckdb"
    with DuckDBStore(path):
        pass
    with DuckDBStore(path) as reopened:  # rejoue schema.sql sans erreur
        assert reopened.count("station_status") == 0


def test_same_feed_version_is_not_inserted_twice(store):
    first = store.insert_status(snapshot([status("1024"), status("2010")]))
    # Même version du flux relue (deux passages dans la même minute) : rien de nouveau.
    second = store.insert_status(
        snapshot([status("1024"), status("2010")], fetched_at=NOW + timedelta(seconds=30))
    )
    assert (first, second) == (2, 0)
    assert store.count("station_status") == 2


def test_new_feed_version_is_kept_even_if_last_reported_is_unchanged(store):
    # Cas réel observé : les compteurs changent sans que last_reported ne change.
    store.insert_status(snapshot([status("1024", bikes=14)]))
    later = NOW + timedelta(minutes=5)
    inserted = store.insert_status(
        snapshot([status("1024", bikes=12)], fetched_at=later, feed_updated=later)
    )

    assert inserted == 1
    bikes = store.conn.execute(
        "SELECT num_bikes_available FROM station_status ORDER BY feed_last_updated_utc"
    ).fetchall()
    assert bikes == [(14,), (12,)]


def test_insert_status_stores_naive_utc_and_vehicle_types(store):
    paris = timezone(timedelta(hours=1))
    store.insert_status(snapshot([status(last_reported=NOW.astimezone(paris), bikes=7)]))

    row = store.conn.execute(
        "SELECT last_reported_utc, num_bikes_available, num_electrical, num_mechanical "
        "FROM station_status"
    ).fetchone()
    assert row == (NOW.replace(tzinfo=None), 7, 7, 0)


def test_upsert_stations_updates_and_keeps_first_seen(store):
    store.upsert_stations(snapshot([info(capacity=17)], fetched_at=NOW))
    later = NOW + timedelta(days=1)
    store.upsert_stations(snapshot([info(capacity=20, name="ROUVILLE BIS")], fetched_at=later))

    row = store.conn.execute(
        "SELECT name, capacity, first_seen_utc, last_seen_utc FROM stations"
    ).fetchone()
    assert row == ("ROUVILLE BIS", 20, NOW.replace(tzinfo=None), later.replace(tzinfo=None))
    assert store.count("stations") == 1


def test_record_run(store):
    store.record_run(RunRecord(started_at=NOW, finished_at=NOW, status="error", error_message="x"))
    store.record_run(RunRecord(started_at=NOW, finished_at=NOW, status="success"))
    runs = store.conn.execute(
        "SELECT run_id, status FROM collection_runs ORDER BY run_id"
    ).fetchall()
    assert runs == [(1, "error"), (2, "success")]


def test_empty_snapshot_writes_nothing(store):
    assert store.insert_status(snapshot([])) == 0
    assert store.upsert_stations(snapshot([])) == 0


class HalfwayFailingConnection:
    """Proxy : insère réellement la 1re ligne, puis simule une panne."""

    def __init__(self, conn):
        self._conn = conn

    def executemany(self, sql, rows):
        self._conn.executemany(sql, rows[:1])
        raise RuntimeError("panne au milieu de l'insertion")

    def __getattr__(self, name):
        return getattr(self._conn, name)


def test_failed_insert_is_rolled_back(store):
    real_conn = store.conn
    store.conn = HalfwayFailingConnection(real_conn)
    with pytest.raises(RuntimeError):
        store.insert_status(snapshot([status("1024"), status("2010")]))
    store.conn = real_conn

    # La ligne déjà insérée a été annulée, et la connexion reste utilisable.
    assert store.count("station_status") == 0
    assert store.insert_status(snapshot([status("1024"), status("2010")])) == 2


def test_to_naive_utc_rejects_naive_dates():
    with pytest.raises(ValueError):
        to_naive_utc(datetime(2026, 1, 1))


def test_count_rejects_unknown_table(store):
    with pytest.raises(ValueError):
        store.count("stations; DROP TABLE stations")
