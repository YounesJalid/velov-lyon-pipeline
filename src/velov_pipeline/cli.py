"""Point d'entrée en ligne de commande : ``velov-collect``.

Pour l'instant la commande collecte et affiche un résumé. L'écriture en base
arrivera avec la fonctionnalité ``storage``.
"""

import argparse
import logging
import sys
from datetime import timedelta

from velov_pipeline.config import get_settings
from velov_pipeline.gbfs.collector import GbfsCollector
from velov_pipeline.gbfs.http import GbfsHttpError
from velov_pipeline.logging_setup import setup_logging

logger = logging.getLogger("velov_pipeline.cli")

STALE_AFTER = timedelta(hours=24)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collecte un relevé des stations Vélo'v (GBFS).")
    parser.add_argument(
        "--with-information",
        action="store_true",
        help="récupère aussi station_information (caractéristiques des stations)",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_dir, settings.log_level)

    try:
        with GbfsCollector(settings) as collector:
            if args.with_information:
                info = collector.fetch_station_information()
                print(f"station_information : {len(info.stations)} stations")
            status = collector.fetch_station_status()
    except (GbfsHttpError, ValueError) as exc:
        # ValueError couvre GbfsFormatError (flux mal formé).
        logger.error("Collecte échouée : %s", exc)
        return 1

    stations = status.stations
    stale = [s for s in stations if s.is_stale(status.fetched_at, STALE_AFTER)]
    print(
        f"station_status : {len(stations)} stations valides, {len(status.rejected)} rejetées, "
        f"{sum(s.num_bikes_available for s in stations)} vélos disponibles, "
        f"{len(stale)} stations sans relevé depuis plus de 24 h"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
