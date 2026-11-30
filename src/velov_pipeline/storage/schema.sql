-- Schéma de la base Vélo'v.
-- Toutes les dates sont en UTC (colonnes suffixées _utc), sans fuseau stocké,
-- pour rester portable vers PostgreSQL. Les scripts sont idempotents
-- (IF NOT EXISTS) : on peut les rejouer à chaque démarrage.

-- Caractéristiques des stations (une ligne par station, mise à jour en place).
CREATE TABLE IF NOT EXISTS stations (
    station_id      VARCHAR PRIMARY KEY,
    name            VARCHAR NOT NULL,
    address         VARCHAR,
    lat             DOUBLE NOT NULL,
    lon             DOUBLE NOT NULL,
    capacity        INTEGER,
    first_seen_utc  TIMESTAMP NOT NULL,
    last_seen_utc   TIMESTAMP NOT NULL
);

-- Relevés d'état : une ligne par station et par version du flux.
-- La version du flux (feed_last_updated_utc, régénérée environ chaque minute)
-- sert de clé : lire deux fois la même version ne crée pas de doublon.
-- On n'utilise PAS last_reported_utc comme clé : vérifié le 2026-11-29, les
-- compteurs d'une station peuvent changer sans que last_reported ne change
-- (36 stations sur 467 en ~2 min). Cette clé aurait fait perdre des données.
CREATE TABLE IF NOT EXISTS station_status (
    station_id              VARCHAR NOT NULL,
    last_reported_utc       TIMESTAMP NOT NULL,
    num_bikes_available     INTEGER NOT NULL,
    num_mechanical          INTEGER NOT NULL,
    num_electrical          INTEGER NOT NULL,
    num_bikes_disabled      INTEGER NOT NULL,
    num_docks_available     INTEGER NOT NULL,
    num_docks_disabled      INTEGER NOT NULL,
    is_installed            BOOLEAN NOT NULL,
    is_renting              BOOLEAN NOT NULL,
    is_returning            BOOLEAN NOT NULL,
    feed_last_updated_utc   TIMESTAMP NOT NULL,
    fetched_at_utc          TIMESTAMP NOT NULL,
    PRIMARY KEY (station_id, feed_last_updated_utc)
);

-- Journal des exécutions du collecteur (succès comme échecs) :
-- sert à vérifier que la collecte tourne et à repérer les trous.
CREATE SEQUENCE IF NOT EXISTS collection_runs_id_seq START 1;

CREATE TABLE IF NOT EXISTS collection_runs (
    run_id                  INTEGER PRIMARY KEY DEFAULT nextval('collection_runs_id_seq'),
    started_at_utc          TIMESTAMP NOT NULL,
    finished_at_utc         TIMESTAMP NOT NULL,
    status                  VARCHAR NOT NULL,          -- 'success' ou 'error'
    feed_last_updated_utc   TIMESTAMP,
    stations_received       INTEGER,
    status_rows_inserted    INTEGER,
    stations_rejected       INTEGER,
    error_message           VARCHAR
);

-- Météo horaire Open-Meteo (licence CC BY 4.0, https://open-meteo.com/).
-- Une ligne par heure (time_utc = début de l'heure). Les heures récentes sont
-- réécrites à chaque mise à jour : une prévision devient une valeur plus fiable.
-- Pour les heures passées, ce sont des sorties de modèle, pas des mesures.
CREATE TABLE IF NOT EXISTS weather_hourly (
    time_utc            TIMESTAMP PRIMARY KEY,
    temperature_2m      DOUBLE,     -- °C
    precipitation       DOUBLE,     -- mm sur l'heure
    wind_speed_10m      DOUBLE,     -- km/h
    weather_code        INTEGER,    -- code WMO
    cloud_cover         DOUBLE,     -- %
    grid_lat            DOUBLE NOT NULL,
    grid_lon            DOUBLE NOT NULL,
    fetched_at_utc      TIMESTAMP NOT NULL
);

-- Relevés enrichis de la météo de l'heure correspondante.
-- LEFT JOIN : un relevé reste visible même si la météo de cette heure manque.
CREATE OR REPLACE VIEW v_status_weather AS
SELECT
    s.*,
    w.temperature_2m,
    w.precipitation,
    w.wind_speed_10m,
    w.weather_code,
    w.cloud_cover
FROM station_status AS s
LEFT JOIN weather_hourly AS w
    ON w.time_utc = date_trunc('hour', s.feed_last_updated_utc);
