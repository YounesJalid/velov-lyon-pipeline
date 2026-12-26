"""Extrait de données figé pour la démo publique.

Deux étapes :
1. ``export_extract`` (sur le PC) copie une période de la base dans quatre petits
   fichiers Parquet, versionnés dans ``demo/extract`` ;
2. ``build_demo_db`` (chez l'hébergeur) recrée une base DuckDB à partir de ces fichiers.

Lancer l'export :
    python -m velov_pipeline.demo_extract --source base.duckdb --start 2026-12-24 --end 2026-12-26
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

import duckdb

from velov_pipeline.config import PROJECT_ROOT
from velov_pipeline.storage import DuckDBStore

EXTRACT_DIR = PROJECT_ROOT / "demo" / "extract"
MAX_EXTRACT_BYTES = 5_000_000  # chaque version reste dans l'historique Git

# Une requête par table. L'adresse et le détail des erreurs ne sont pas publiés.
# Trier les relevés par station rapproche les valeurs semblables : fichier plus petit.
EXPORT_QUERIES = {
    "stations": """
        SELECT * REPLACE (NULL::VARCHAR AS address) FROM stations
        ORDER BY station_id
    """,
    "station_status": """
        SELECT * FROM station_status
        WHERE feed_last_updated_utc >= $start AND feed_last_updated_utc < $end
        ORDER BY station_id, feed_last_updated_utc
    """,
    "collection_runs": """
        SELECT * REPLACE (NULL::VARCHAR AS error_message) FROM collection_runs
        WHERE started_at_utc >= $start AND started_at_utc < $end
        ORDER BY run_id
    """,
    "weather_hourly": """
        SELECT * FROM weather_hourly
        WHERE time_utc >= $start AND time_utc < $end
        ORDER BY time_utc
    """,
}


def paris_midnight_to_utc(text: str) -> datetime:
    """Convertit une date « AAAA-MM-JJ » (minuit à Paris) en date UTC sans fuseau."""
    day = datetime.strptime(text, "%Y-%m-%d")
    query = "SELECT (?::TIMESTAMP AT TIME ZONE 'Europe/Paris') AT TIME ZONE 'UTC'"
    with duckdb.connect() as conn:
        return conn.execute(query, [day]).fetchone()[0]


def extract_size(extract_dir: Path) -> int:
    """Taille totale des fichiers Parquet, en octets."""
    return sum(path.stat().st_size for path in extract_dir.glob("*.parquet"))


def export_extract(
    source: Path,
    out_dir: Path,
    start: datetime,
    end: datetime,
    max_bytes: int = MAX_EXTRACT_BYTES,
) -> dict[str, int]:
    """Écrit un fichier Parquet par table, de ``start`` inclus à ``end`` exclu (UTC).

    Renvoie le nombre de lignes par table.
    """
    if not source.exists():
        raise FileNotFoundError(f"base source introuvable : {source}")
    if start >= end:
        raise ValueError("la date de début doit précéder la date de fin")

    period = {"start": start, "end": end}
    counts = {}
    with duckdb.connect(str(source), read_only=True) as conn:
        # Vérifié avant d'écrire : un mauvais appel ne doit pas écraser un bon extrait.
        if len(conn.sql(EXPORT_QUERIES["station_status"], params=period)) == 0:
            raise ValueError("aucun relevé dans la période demandée")

        out_dir.mkdir(parents=True, exist_ok=True)
        for table, query in EXPORT_QUERIES.items():
            # DuckDB refuse des paramètres inutilisés : les stations sont exportées en entier.
            rows = conn.sql(query, params=period if "$start" in query else None)
            counts[table] = len(rows)
            rows.write_parquet(str(out_dir / f"{table}.parquet"), compression="zstd")

    size = extract_size(out_dir)
    if size > max_bytes:
        raise ValueError(f"extrait trop lourd : {size} octets (maximum {max_bytes})")
    return counts


def build_demo_db(extract_dir: Path, work_dir: Path) -> Path:
    """Recrée la base de la démo dans ``work_dir`` (dossier vide) et renvoie son chemin."""
    db_path = work_dir / "velov_demo.duckdb"

    # DuckDBStore crée les tables et les vues : il reste à remplir les tables.
    with DuckDBStore(db_path) as store:
        for table in EXPORT_QUERIES:
            parquet = str(extract_dir / f"{table}.parquet")
            store.conn.execute(
                f"INSERT INTO {table} BY NAME SELECT * FROM read_parquet(?)", [parquet]
            )
    return db_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Exporte l'extrait Parquet de la démo.")
    parser.add_argument("--start", required=True, help="premier jour inclus (AAAA-MM-JJ, Paris)")
    parser.add_argument("--end", required=True, help="jour de fin exclu (AAAA-MM-JJ, Paris)")
    parser.add_argument("--source", type=Path, required=True, help="base DuckDB à lire")
    parser.add_argument("--out", type=Path, default=EXTRACT_DIR)
    args = parser.parse_args(argv)

    try:
        start = paris_midnight_to_utc(args.start)
        end = paris_midnight_to_utc(args.end)
        counts = export_extract(args.source, args.out, start, end)
    except (FileNotFoundError, ValueError, duckdb.Error) as exc:
        print(f"Export impossible : {exc}")
        return 1

    for table, n in counts.items():
        print(f"  {table:<16} {n:>8} lignes")
    print(f"Taille totale : {extract_size(args.out) / 1_000_000:.2f} Mo -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
