"""Une exécution complète : collecte GBFS -> écriture en base -> journal d'exécution."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from velov_pipeline.gbfs.collector import GbfsCollector
from velov_pipeline.gbfs.http import GbfsHttpError
from velov_pipeline.storage import DuckDBStore, RunRecord

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunResult:
    ok: bool
    stations_received: int = 0
    status_rows_inserted: int = 0
    stations_rejected: int = 0
    error: str | None = None


def run_collection(
    collector: GbfsCollector, store: DuckDBStore, *, with_information: bool = True
) -> RunResult:
    """Collecte un relevé et l'enregistre. Ne lève pas d'exception pour une erreur attendue
    (réseau, flux mal formé) : l'échec est journalisé dans ``collection_runs``."""
    started = datetime.now(UTC)
    try:
        if with_information:
            store.upsert_stations(collector.fetch_station_information())
        status = collector.fetch_station_status()
        inserted = store.insert_status(status)
    except (GbfsHttpError, ValueError) as exc:
        logger.error("Collecte échouée : %s", exc)
        store.record_run(
            RunRecord(
                started_at=started,
                finished_at=datetime.now(UTC),
                status="error",
                error_message=str(exc)[:1000],
            )
        )
        return RunResult(ok=False, error=str(exc))

    result = RunResult(
        ok=True,
        stations_received=len(status.stations),
        status_rows_inserted=inserted,
        stations_rejected=len(status.rejected),
    )
    store.record_run(
        RunRecord(
            started_at=started,
            finished_at=datetime.now(UTC),
            status="success",
            feed_last_updated=status.last_updated,
            stations_received=result.stations_received,
            status_rows_inserted=result.status_rows_inserted,
            stations_rejected=result.stations_rejected,
        )
    )
    logger.info(
        "Relevé enregistré : %d stations reçues, %d nouvelles lignes, %d rejetées",
        result.stations_received,
        result.status_rows_inserted,
        result.stations_rejected,
    )
    return result
