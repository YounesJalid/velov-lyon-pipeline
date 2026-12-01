"""Copie sûre de la base de production pour l'analyse (``velov-snapshot``).

Pourquoi une copie ? DuckDB accepte un seul processus écrivain OU plusieurs
lecteurs. Un notebook qui garde la vraie base ouverte ferait échouer la collecte.
On ouvre donc la source en lecture seule une fraction de seconde, on copie tout
(tables et vues) dans un fichier séparé, puis on referme : le notebook ne
travaille que sur la copie.
"""

import argparse
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from velov_pipeline.config import get_settings
from velov_pipeline.storage import DuckDBStore


def _sql_path(path: Path) -> str:
    """Chemin utilisable dans une instruction SQL (barres obliques, apostrophes échappées)."""
    return path.resolve().as_posix().replace("'", "''")


def make_snapshot(
    source: Path, dest: Path, attempts: int = 5, delay_s: float = 3.0
) -> dict[str, int]:
    """Copie ``source`` vers ``dest`` (remplacé s'il existe). Renvoie le nombre de lignes par table.

    Si le collecteur est en train d'écrire, l'ouverture en lecture seule échoue :
    on réessaie quelques secondes plus tard.
    """
    if not source.exists():
        raise FileNotFoundError(f"base source introuvable : {source}")
    if source.resolve() == dest.resolve():
        raise ValueError("la copie ne peut pas remplacer la base source")

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp.duckdb")
    tmp.unlink(missing_ok=True)

    for attempt in range(attempts):
        try:
            with duckdb.connect() as conn:
                conn.execute(f"ATTACH '{_sql_path(source)}' AS src (READ_ONLY)")
                conn.execute(f"ATTACH '{_sql_path(tmp)}' AS dst")
                conn.execute("COPY FROM DATABASE src TO dst")
            break
        except duckdb.IOException:
            tmp.unlink(missing_ok=True)
            if attempt == attempts - 1:
                raise
            time.sleep(delay_s)

    # Les vues copiées sont celles de la version déployée : on réapplique le schéma
    # et les vues du code actuel, pour analyser avec les définitions en cours.
    with DuckDBStore(tmp):
        pass

    # Remplacement en une étape : jamais de copie à moitié écrite à la place de dest.
    tmp.replace(dest)

    with duckdb.connect(str(dest), read_only=True) as conn:
        tables = [r[0] for r in conn.execute("SHOW TABLES").fetchall()]
        return {t: conn.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description="Copie la base de production pour l'analyse.")
    parser.add_argument("--source", type=Path, default=settings.resolved_analysis_source())
    parser.add_argument("--dest", type=Path, default=settings.analysis_db_path)
    args = parser.parse_args(argv)

    try:
        counts = make_snapshot(args.source, args.dest)
    except (FileNotFoundError, ValueError, duckdb.Error) as exc:
        print(f"Copie impossible : {exc}")
        return 1

    print(f"Copie créée le {datetime.now(UTC):%Y-%m-%d %H:%M} UTC -> {args.dest}")
    for table, n in sorted(counts.items()):
        print(f"  {table:<16} {n:>10} lignes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
