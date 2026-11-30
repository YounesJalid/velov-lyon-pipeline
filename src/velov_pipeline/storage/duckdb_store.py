"""Accès à la base DuckDB.

Tout le SQL du stockage est ici. Le reste du code ne parle qu'à ``DuckDBStore`` :
pour passer à PostgreSQL, il suffira d'écrire une classe équivalente avec les
mêmes méthodes (le SQL utilisé, ``ON CONFLICT``, est compatible PostgreSQL).
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import duckdb

from velov_pipeline.gbfs.collector import FeedSnapshot
from velov_pipeline.gbfs.models import StationInformation, StationStatus
from velov_pipeline.weather.client import WeatherResponse


def to_naive_utc(value: datetime) -> datetime:
    """Convertit une date avec fuseau en date UTC sans fuseau (format stocké)."""
    if value.tzinfo is None:
        raise ValueError("date sans fuseau horaire : impossible de garantir qu'elle est en UTC")
    return value.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class RunRecord:
    """Une ligne de ``collection_runs``."""

    started_at: datetime
    finished_at: datetime
    status: str
    feed_last_updated: datetime | None = None
    stations_received: int | None = None
    status_rows_inserted: int | None = None
    stations_rejected: int | None = None
    error_message: str | None = None


class DuckDBStore:
    """Ouvre (et crée si besoin) la base, puis expose les opérations d'écriture."""

    def __init__(self, db_path: Path | str) -> None:
        if str(db_path) != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(str(db_path))
        self.create_schema()

    # -- cycle de vie
    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "DuckDBStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def create_schema(self) -> None:
        """Crée les tables (schema.sql) puis les vues analytiques (transforms.sql)."""
        package = files("velov_pipeline.storage")
        for name in ("schema.sql", "transforms.sql"):
            self.conn.execute(package.joinpath(name).read_text(encoding="utf-8"))

    # -- écritures
    def upsert_stations(self, snapshot: FeedSnapshot[StationInformation]) -> int:
        """Insère les nouvelles stations et met à jour les autres. Renvoie le nombre traité."""
        seen = to_naive_utc(snapshot.fetched_at)
        rows = [
            (s.station_id, s.name, s.address, s.lat, s.lon, s.capacity, seen, seen)
            for s in snapshot.stations
        ]
        if not rows:
            return 0
        with self._transaction():
            self.conn.executemany(
                """
                INSERT INTO stations (station_id, name, address, lat, lon, capacity,
                                      first_seen_utc, last_seen_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (station_id) DO UPDATE SET
                    name = excluded.name,
                    address = excluded.address,
                    lat = excluded.lat,
                    lon = excluded.lon,
                    capacity = excluded.capacity,
                    last_seen_utc = excluded.last_seen_utc
                """,
                rows,
            )
        return len(rows)

    def insert_status(self, snapshot: FeedSnapshot[StationStatus]) -> int:
        """Insère les relevés sans doublon. Renvoie le nombre de lignes réellement ajoutées."""
        feed_updated = to_naive_utc(snapshot.last_updated)
        fetched = to_naive_utc(snapshot.fetched_at)
        rows = [
            (
                s.station_id,
                to_naive_utc(s.last_reported),
                s.num_bikes_available,
                s.mechanical_bikes,
                s.electrical_bikes,
                s.num_bikes_disabled,
                s.num_docks_available,
                s.num_docks_disabled,
                s.is_installed,
                s.is_renting,
                s.is_returning,
                feed_updated,
                fetched,
            )
            for s in snapshot.stations
        ]
        if not rows:
            return 0
        with self._transaction():
            before = self.count("station_status")
            self.conn.executemany(
                """
                INSERT INTO station_status VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (station_id, feed_last_updated_utc) DO NOTHING
                """,
                rows,
            )
            return self.count("station_status") - before

    def record_run(self, run: RunRecord) -> None:
        self.conn.execute(
            """
            INSERT INTO collection_runs (started_at_utc, finished_at_utc, status,
                feed_last_updated_utc, stations_received, status_rows_inserted,
                stations_rejected, error_message)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                to_naive_utc(run.started_at),
                to_naive_utc(run.finished_at),
                run.status,
                to_naive_utc(run.feed_last_updated) if run.feed_last_updated else None,
                run.stations_received,
                run.status_rows_inserted,
                run.stations_rejected,
                run.error_message,
            ],
        )

    def upsert_weather(self, response: WeatherResponse, fetched_at: datetime) -> int:
        """Insère ou remplace les heures reçues. Renvoie le nombre d'heures écrites."""
        fetched = to_naive_utc(fetched_at)
        rows = [
            (
                to_naive_utc(h.time),
                h.temperature_2m,
                h.precipitation,
                h.wind_speed_10m,
                h.weather_code,
                h.cloud_cover,
                response.latitude,
                response.longitude,
                fetched,
            )
            for h in response.hours()
        ]
        if not rows:
            return 0
        with self._transaction():
            self.conn.executemany(
                """
                INSERT INTO weather_hourly VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (time_utc) DO UPDATE SET
                    temperature_2m = excluded.temperature_2m,
                    precipitation = excluded.precipitation,
                    wind_speed_10m = excluded.wind_speed_10m,
                    weather_code = excluded.weather_code,
                    cloud_cover = excluded.cloud_cover,
                    grid_lat = excluded.grid_lat,
                    grid_lon = excluded.grid_lon,
                    fetched_at_utc = excluded.fetched_at_utc
                """,
                rows,
            )
        return len(rows)

    def last_weather_fetch(self) -> datetime | None:
        """Date (UTC, sans fuseau) de la dernière mise à jour météo, ou None."""
        return self.conn.execute("SELECT max(fetched_at_utc) FROM weather_hourly").fetchone()[0]

    # -- lectures utilitaires
    def count(self, table: str) -> int:
        if table not in {"stations", "station_status", "collection_runs", "weather_hourly"}:
            raise ValueError(f"table inconnue : {table}")  # évite toute injection SQL
        return self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    # -- interne
    def _transaction(self):
        return _Transaction(self.conn)


class _Transaction:
    """Tout ou rien : en cas d'erreur, aucune ligne partielle n'est gardée."""

    def __init__(self, conn: duckdb.DuckDBPyConnection) -> None:
        self.conn = conn

    def __enter__(self) -> None:
        self.conn.execute("BEGIN TRANSACTION")

    def __exit__(self, exc_type, exc, tb) -> None:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
