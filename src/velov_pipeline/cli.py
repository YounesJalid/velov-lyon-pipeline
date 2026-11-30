"""Point d'entrée en ligne de commande : ``velov-collect``.

Par défaut : collecte un relevé et l'enregistre dans la base DuckDB.
``--dry-run`` : collecte et affiche un résumé, sans rien écrire.
"""

import argparse
import logging
import sys
from datetime import timedelta

import duckdb

from velov_pipeline.config import get_settings
from velov_pipeline.gbfs.collector import GbfsCollector
from velov_pipeline.gbfs.http import GbfsHttpError
from velov_pipeline.logging_setup import setup_logging
from velov_pipeline.pipeline import run_collection, update_weather_if_due
from velov_pipeline.storage import DuckDBStore
from velov_pipeline.weather.client import WeatherClient

logger = logging.getLogger("velov_pipeline.cli")

STALE_AFTER = timedelta(hours=24)


def _dry_run(collector: GbfsCollector) -> int:
    try:
        status = collector.fetch_station_status()
    except (GbfsHttpError, ValueError) as exc:
        logger.error("Collecte échouée : %s", exc)
        return 1
    stations = status.stations
    stale = [s for s in stations if s.is_stale(status.fetched_at, STALE_AFTER)]
    print(
        f"station_status : {len(stations)} stations valides, {len(status.rejected)} rejetées, "
        f"{sum(s.num_bikes_available for s in stations)} vélos disponibles, "
        f"{len(stale)} stations sans relevé depuis plus de 24 h (rien n'a été écrit)"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collecte un relevé des stations Vélo'v (GBFS).")
    parser.add_argument("--dry-run", action="store_true", help="collecte sans écrire dans la base")
    parser.add_argument(
        "--skip-information",
        action="store_true",
        help="ne met pas à jour la table stations (seulement les relevés d'état)",
    )
    parser.add_argument("--skip-weather", action="store_true", help="ne met pas à jour la météo")
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_dir, settings.log_level)

    with GbfsCollector(settings) as collector:
        if args.dry_run:
            return _dry_run(collector)
        try:
            with DuckDBStore(settings.db_path) as store:
                result = run_collection(
                    collector, store, with_information=not args.skip_information
                )
                # Après les vélos, et sans effet sur le code de sortie : au plus une fois par heure.
                if not args.skip_weather:
                    with WeatherClient(settings) as weather:
                        update_weather_if_due(
                            weather,
                            store,
                            refresh_every=timedelta(minutes=settings.weather_refresh_min),
                        )
        except duckdb.Error as exc:
            # Ex. : base verrouillée par un autre programme, disque plein.
            logger.error("Erreur de base de données (%s) : %s", settings.db_path, exc)
            return 2

    if result.ok:
        print(
            f"{result.stations_received} stations reçues, "
            f"{result.status_rows_inserted} nouveaux relevés, "
            f"{result.stations_rejected} rejetées -> {settings.db_path}"
        )
    return 0 if result.ok else 1


if __name__ == "__main__":
    sys.exit(main())
