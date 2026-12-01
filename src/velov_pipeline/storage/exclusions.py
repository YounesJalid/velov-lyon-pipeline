"""Stations écartées des analyses (dashboard, prévision).

Mêmes critères que la section 1 du notebook d'exploration, recalculés à chaque
lecture : jamais en service, figées depuis plus de 7 jours, ateliers, sans nom.
"""

import duckdb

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


def excluded_station_ids(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Identifiants des stations à écarter."""
    return [row[0] for row in conn.execute(EXCLUDED_STATIONS_SQL).fetchall()]
