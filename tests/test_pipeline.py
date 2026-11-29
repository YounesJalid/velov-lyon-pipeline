import httpx

from velov_pipeline.gbfs.collector import GbfsCollector
from velov_pipeline.pipeline import run_collection
from velov_pipeline.storage import DuckDBStore


def test_run_collection_end_to_end(settings, make_transport):
    with (
        GbfsCollector(settings, make_transport()) as collector,
        DuckDBStore(settings.db_path) as store,
    ):
        first = run_collection(collector, store)
        second = run_collection(collector, store)  # même flux : aucun nouveau relevé

        assert first.ok and second.ok
        assert (first.stations_received, first.status_rows_inserted, first.stations_rejected) == (
            2,
            2,
            1,
        )
        assert second.status_rows_inserted == 0
        assert store.count("stations") == 2
        assert store.count("station_status") == 2
        runs = store.conn.execute(
            "SELECT status, status_rows_inserted FROM collection_runs ORDER BY run_id"
        ).fetchall()
        assert runs == [("success", 2), ("success", 0)]


def test_run_collection_records_failure(settings, make_transport):
    def handler(request):
        raise httpx.ConnectError("pas de réseau")

    with (
        GbfsCollector(settings, make_transport(handler=handler)) as collector,
        DuckDBStore(settings.db_path) as store,
    ):
        result = run_collection(collector, store)

        assert not result.ok
        assert store.count("station_status") == 0
        status, error = store.conn.execute(
            "SELECT status, error_message FROM collection_runs"
        ).fetchone()
        assert status == "error"
        assert "pas de réseau" in error
