"""Base synthétique commune aux tests du dashboard."""

from datetime import datetime, timedelta
from pathlib import Path

from velov_pipeline.storage import DuckDBStore

# Lundi 30/11/2026 08:00 UTC = 09:00 à Paris.
T0 = datetime(2026, 11, 30, 8, 0)
STEP = timedelta(minutes=5)

STATIONS = [
    # id, nom, lat, lon
    ("A", "STATION NORMALE", 45.76, 4.83),
    ("B", "STATION SOUVENT VIDE", 45.75, 4.84),
    ("C", "STATION FERMEE", 45.74, 4.85),  # jamais en service -> exclue
    ("D", "555 - ATELIER VELO'V", 45.73, 4.86),  # atelier -> exclue
]


def build_db(path: Path) -> Path:
    with DuckDBStore(path) as s:
        for sid, name, lat, lon in STATIONS:
            s.conn.execute(
                "INSERT INTO stations VALUES (?, ?, NULL, ?, ?, 10, ?, ?)",
                [sid, name, lat, lon, T0, T0],
            )
        # 6 relevés : B vide du 2e au 5e (épisode complet de 20 min), A normale.
        b_bikes = [3, 0, 0, 0, 0, 3]
        for i, bikes_b in enumerate(b_bikes):
            at = T0 + i * STEP
            for sid, bikes, docks, ok in (
                ("A", 4, 6, True),
                ("B", bikes_b, 10 - bikes_b, True),
                ("C", 0, 0, False),
                ("D", 2, 1, True),
            ):
                s.conn.execute(
                    "INSERT INTO station_status VALUES (?, ?, ?, 0, ?, 0, ?, 0, ?, ?, ?, ?, ?)",
                    [sid, at, bikes, bikes, docks, ok, ok, ok, at, at],
                )
    return path
