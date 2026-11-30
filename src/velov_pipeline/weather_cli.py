"""Point d'entrée ``velov-weather`` : mise à jour manuelle (ou rattrapage) de la météo.

La collecte planifiée met déjà la météo à jour une fois par heure ; cette commande
sert à remplir l'historique (``--past-days``, 92 jours maximum pour cette API).
"""

import argparse
import logging
import sys
from datetime import timedelta

import duckdb

from velov_pipeline.config import get_settings
from velov_pipeline.logging_setup import setup_logging
from velov_pipeline.pipeline import update_weather_if_due
from velov_pipeline.storage import DuckDBStore
from velov_pipeline.weather.client import WeatherClient

logger = logging.getLogger("velov_pipeline.weather_cli")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Met à jour la météo horaire (Open-Meteo).")
    parser.add_argument(
        "--past-days",
        type=int,
        default=None,
        choices=range(0, 93),
        metavar="0-92",
        help="nombre de jours passés à récupérer (défaut : réglage weather_past_days)",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_dir, settings.log_level)

    try:
        with DuckDBStore(settings.db_path) as store, WeatherClient(settings) as weather:
            written = update_weather_if_due(
                weather, store, refresh_every=timedelta(0), past_days=args.past_days
            )
            total = store.count("weather_hourly")
    except duckdb.Error as exc:
        logger.error("Erreur de base de données (%s) : %s", settings.db_path, exc)
        return 2

    if written is None:
        return 1
    print(f"{written} heures écrites ; {total} heures de météo en base -> {settings.db_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
