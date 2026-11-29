"""Point d'entrée ``velov-check`` : la collecte tourne-t-elle ?

Code de sortie 0 si la dernière collecte réussie est récente, 1 sinon
(utilisable plus tard par une alerte automatique).
"""

import argparse
import sys
import time
from datetime import UTC, datetime, timedelta

import duckdb

from velov_pipeline.config import get_settings
from velov_pipeline.monitoring import build_report, format_report


def _connect_read_only(path, attempts: int = 3, delay_s: float = 3.0):
    """Ouvre la base en lecture seule. Si le collecteur est en train d'écrire,
    DuckDB refuse l'accès : on réessaie quelques secondes plus tard."""
    for attempt in range(attempts):
        try:
            return duckdb.connect(str(path), read_only=True)
        except duckdb.IOException:
            if attempt == attempts - 1:
                raise
            time.sleep(delay_s)
    raise AssertionError("inaccessible")  # pragma: no cover


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Vérifie que la collecte Vélo'v tourne.")
    parser.add_argument("--hours", type=float, default=24, help="fenêtre analysée (défaut : 24)")
    parser.add_argument(
        "--max-age-min",
        type=float,
        default=15,
        help="alerte si le dernier succès est plus ancien (défaut : 15 min)",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    if not settings.db_path.exists():
        print(f"Base introuvable : {settings.db_path}. Aucune collecte n'a encore eu lieu ?")
        return 1

    max_age = timedelta(minutes=args.max_age_min)
    conn = _connect_read_only(settings.db_path)
    try:
        now = datetime.now(UTC).replace(tzinfo=None)
        report = build_report(conn, now, window=timedelta(hours=args.hours))
    finally:
        conn.close()

    print(format_report(report, max_age))
    return 0 if report.is_healthy(max_age) else 1


if __name__ == "__main__":
    sys.exit(main())
