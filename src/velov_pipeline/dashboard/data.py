"""Requêtes du dashboard : uniquement de la lecture, sur la copie d'analyse.

Séparées de l'interface Streamlit pour être testées sans navigateur.
Les stations exclues sont celles retenues dans le notebook d'exploration
(jamais en service, figées depuis plus de 7 jours, ateliers, sans nom).
"""

from dataclasses import dataclass
from datetime import datetime

import duckdb
import pandas as pd

from velov_pipeline.quality import QualityReport, run_checks

# Une tranche météo n'est commentée qu'avec au moins ce nombre d'heures distinctes.
MIN_WEATHER_HOURS = 3
TEMP_STEP_C = 2

# Mêmes critères que la section 1 du notebook, mais recalculés à chaque copie.
EXCLUDED_STATIONS_SQL = """
    WITH etat AS (
        SELECT station_id, bool_or(in_service) AS deja_en_service
        FROM v_station_fill GROUP BY station_id
    ),
    dernier AS (
        SELECT station_id, last_reported_utc, feed_last_updated_utc
        FROM station_status
        WHERE feed_last_updated_utc = (SELECT max(feed_last_updated_utc) FROM station_status)
    )
    SELECT s.station_id
    FROM stations AS s
    LEFT JOIN etat AS e USING (station_id)
    LEFT JOIN dernier AS d USING (station_id)
    WHERE NOT coalesce(e.deja_en_service, FALSE)
       OR d.last_reported_utc < d.feed_last_updated_utc - INTERVAL 7 DAY
       OR s.name ILIKE '%atelier%'
       OR trim(s.name) = ''
"""


@dataclass(frozen=True)
class Overview:
    last_snapshot_utc: datetime | None
    n_stations: int
    n_empty: int
    n_full: int
    n_out_of_service: int
    bikes_available: int
    first_snapshot_utc: datetime | None
    n_snapshots: int


class DashboardData:
    """Accès en lecture seule à la copie d'analyse."""

    def __init__(self, conn: duckdb.DuckDBPyConnection) -> None:
        self.conn = conn
        self.excluded = [r[0] for r in conn.execute(EXCLUDED_STATIONS_SQL).fetchall()]

    def _df(self, query: str, params: list | None = None) -> pd.DataFrame:
        return self.conn.execute(query, params or []).df()

    def overview(self) -> Overview:
        row = self.conn.execute(
            """
            WITH last AS (
                SELECT * FROM v_station_fill
                WHERE observed_at_utc = (SELECT max(observed_at_utc) FROM v_station_fill)
                  AND station_id NOT IN (SELECT unnest(?::VARCHAR[]))
            )
            SELECT
                (SELECT max(observed_at_utc) FROM v_station_fill),
                count(*),
                count(*) FILTER (WHERE state = 'vide'),
                count(*) FILTER (WHERE state = 'pleine'),
                count(*) FILTER (WHERE state = 'hors_service'),
                coalesce(sum(num_bikes_available), 0),
                (SELECT min(observed_at_utc) FROM v_station_fill),
                (SELECT count(DISTINCT observed_at_utc) FROM v_station_fill)
            FROM last
            """,
            [self.excluded],
        ).fetchone()
        return Overview(*row)

    def current_map(self) -> pd.DataFrame:
        """Dernier relevé de chaque station, avec position et état."""
        return self._df(
            """
            SELECT f.station_id, s.name, s.lat, s.lon, f.state, f.fill_rate,
                   f.num_bikes_available, f.num_docks_available
            FROM v_station_fill AS f
            JOIN stations AS s USING (station_id)
            WHERE f.observed_at_utc = (SELECT max(observed_at_utc) FROM v_station_fill)
              AND f.station_id NOT IN (SELECT unnest(?::VARCHAR[]))
            ORDER BY s.name
            """,
            [self.excluded],
        )

    def ranking(self, limit: int = 20, by: str = "vide") -> pd.DataFrame:
        order = {"vide": "share_empty", "pleine": "share_full"}[
            by
        ]  # liste fermée : pas d'injection
        return self._df(
            f"""
            SELECT station_id, name, n_snapshots, share_empty, share_full,
                   worst_empty_hour, worst_full_hour, n_empty_episodes, n_full_episodes
            FROM v_station_ranking
            WHERE station_id NOT IN (SELECT unnest(?::VARCHAR[]))
            ORDER BY {order} DESC, n_snapshots DESC, name
            LIMIT ?
            """,
            [self.excluded, limit],
        )

    def stations(self) -> pd.DataFrame:
        return self._df(
            """
            SELECT station_id, name FROM stations
            WHERE station_id NOT IN (SELECT unnest(?::VARCHAR[])) AND trim(name) <> ''
            ORDER BY name
            """,
            [self.excluded],
        )

    def hourly_profile(self, station_id: str) -> pd.DataFrame:
        return self._df(
            """
            SELECT day_type, hour_local, avg_fill_rate, share_empty, share_full, n_days
            FROM v_hourly_profile
            WHERE station_id = ?
            ORDER BY day_type, hour_local
            """,
            [station_id],
        )

    def critical_hours(self) -> pd.DataFrame:
        """Part des stations vides / pleines par heure locale et type de jour."""
        return self._df(
            """
            SELECT day_type, hour_local,
                   avg(CASE WHEN state = 'vide' THEN 1.0 ELSE 0.0 END) AS share_empty,
                   avg(CASE WHEN state = 'pleine' THEN 1.0 ELSE 0.0 END) AS share_full,
                   count(DISTINCT observed_at_local::DATE) AS n_days
            FROM v_station_fill
            WHERE in_service AND station_id NOT IN (SELECT unnest(?::VARCHAR[]))
            GROUP BY day_type, hour_local
            ORDER BY day_type, hour_local
            """,
            [self.excluded],
        )

    # ------------------------------------------------------------ météo
    def _weather_groups(self, group_sql: str, label_sql: str) -> pd.DataFrame:
        """Remplissage des stations en service, regroupé selon la météo de l'heure.

        ``n_hours`` (heures distinctes) mesure la taille réelle de l'échantillon :
        les relevés d'une même heure ne sont pas indépendants.
        """
        df = self._df(
            f"""
            SELECT {group_sql} AS grp, {label_sql} AS label,
                   avg(f.fill_rate) AS avg_fill_rate,
                   avg(CASE WHEN f.state = 'vide' THEN 1.0 ELSE 0.0 END) AS share_empty,
                   count(*) AS n_obs,
                   count(DISTINCT date_trunc('hour', f.observed_at_utc)) AS n_hours
            FROM v_station_fill AS f
            JOIN weather_hourly AS w ON w.time_utc = date_trunc('hour', f.observed_at_utc)
            WHERE f.in_service AND f.fill_rate IS NOT NULL
              AND f.station_id NOT IN (SELECT unnest(?::VARCHAR[]))
              AND {group_sql} IS NOT NULL
            GROUP BY ALL
            ORDER BY grp
            """,
            [self.excluded],
        )
        df["enough"] = df["n_hours"] >= MIN_WEATHER_HOURS
        return df

    def weather_by_temperature(self, step_c: int = TEMP_STEP_C) -> pd.DataFrame:
        """Tranches de ``step_c`` °C (borne basse incluse)."""
        low = f"(floor(w.temperature_2m / {int(step_c)}) * {int(step_c)})::INTEGER"
        return self._weather_groups(low, f"{low} || ' à ' || ({low} + {int(step_c)}) || ' °C'")

    def weather_by_rain(self) -> pd.DataFrame:
        flag = "(w.precipitation > 0)"
        return self._weather_groups(flag, f"CASE WHEN {flag} THEN 'Pluie' ELSE 'Sans pluie' END")

    def weather_period(self) -> tuple[datetime | None, datetime | None, int]:
        """Première et dernière heure couvertes par relevés ET météo, nombre d'heures."""
        return self.conn.execute(
            """
            SELECT min(w.time_utc), max(w.time_utc), count(*)
            FROM weather_hourly AS w
            WHERE w.time_utc IN (SELECT DISTINCT date_trunc('hour', observed_at_utc)
                                 FROM v_station_fill)
            """
        ).fetchone()

    # ------------------------------------------------------------ santé de la collecte
    def runs_per_day(self) -> pd.DataFrame:
        """Collectes réussies et en échec par jour (UTC), sur la copie."""
        return self._df(
            """
            SELECT started_at_utc::DATE AS day,
                   count(*) FILTER (WHERE status = 'success') AS successes,
                   count(*) FILTER (WHERE status = 'error') AS errors
            FROM collection_runs
            GROUP BY ALL
            ORDER BY day
            """
        )

    def quality(self) -> QualityReport | None:
        """Contrôles de ``velov-quality`` évalués à la date de la dernière collecte de la copie.

        On ne prend pas l'heure actuelle : une copie ancienne paraîtrait sinon
        « périmée » alors que ses données étaient saines au moment de la copie.
        """
        ref = self.conn.execute("SELECT max(started_at_utc) FROM collection_runs").fetchone()[0]
        return None if ref is None else run_checks(self.conn, ref)

    def complete_episodes(self, station_id: str | None = None) -> pd.DataFrame:
        """Épisodes observés en entier (non censurés), les plus récents d'abord."""
        return self._df(
            """
            SELECT e.station_id, s.name, e.episode_type, e.start_utc, e.end_utc, e.duration_min
            FROM v_empty_full_episodes AS e
            JOIN stations AS s USING (station_id)
            WHERE NOT e.censored_start AND NOT e.censored_end
              AND e.station_id NOT IN (SELECT unnest(?::VARCHAR[]))
              AND (? IS NULL OR e.station_id = ?)
            ORDER BY e.start_utc DESC
            """,
            [self.excluded, station_id, station_id],
        )
