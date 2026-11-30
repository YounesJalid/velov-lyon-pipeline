-- Transformations analytiques (vues recalculées à chaque lecture).
--
-- Définitions retenues (justifiées dans le README, section « Indicateurs ») :
--   * En service      : is_installed ET is_renting ET is_returning.
--   * Taux de remplissage : vélos / (vélos + places libres), entre 0 et 1.
--     Dénominateur = bornes réellement utilisables à l'instant t (la capacité
--     déclarée ne correspond pas à la somme pour ~14 % des stations).
--   * Vide  : station en service avec 0 vélo disponible.
--   * Pleine : station en service avec 0 place libre.
--   * Épisode vide/plein : relevés consécutifs dans le même état, durée >= 15 min.
--     Un trou de collecte de plus de 15 min coupe l'épisode (on ne suppose rien
--     sur ce qu'on n'a pas observé). Les épisodes collés à un trou ou aux bords
--     des données sont marqués censurés (censored_start / censored_end) : leur
--     heure de début ou leur durée réelles sont inconnues.
--   * Heure locale : Europe/Paris (gère automatiquement l'heure d'été/hiver).

-- 1. Un relevé = une ligne, avec remplissage, état et repères temporels locaux.
CREATE OR REPLACE VIEW v_station_fill AS
WITH base AS (
    SELECT
        s.station_id,
        s.feed_last_updated_utc AS observed_at_utc,
        (s.feed_last_updated_utc AT TIME ZONE 'UTC') AT TIME ZONE 'Europe/Paris'
            AS observed_at_local,
        s.num_bikes_available,
        s.num_docks_available,
        s.num_mechanical,
        s.num_electrical,
        (s.is_installed AND s.is_renting AND s.is_returning) AS in_service
    FROM station_status AS s
)
SELECT
    *,
    CASE
        WHEN num_bikes_available + num_docks_available > 0
        THEN num_bikes_available::DOUBLE / (num_bikes_available + num_docks_available)
    END AS fill_rate,
    CASE
        WHEN NOT in_service THEN 'hors_service'
        WHEN num_bikes_available = 0 THEN 'vide'
        WHEN num_docks_available = 0 THEN 'pleine'
        ELSE 'normal'
    END AS state,
    hour(observed_at_local) AS hour_local,
    isodow(observed_at_local) AS iso_dow,  -- 1 = lundi ... 7 = dimanche
    CASE WHEN isodow(observed_at_local) >= 6 THEN 'weekend' ELSE 'semaine' END AS day_type
FROM base;

-- 2. Profil horaire : par station, type de jour et heure locale.
--    Les relevés hors service sont exclus des moyennes.
CREATE OR REPLACE VIEW v_hourly_profile AS
SELECT
    station_id,
    day_type,
    hour_local,
    count(*) AS n_snapshots,
    count(DISTINCT observed_at_local::DATE) AS n_days,
    avg(fill_rate) AS avg_fill_rate,
    avg(CASE WHEN state = 'vide' THEN 1.0 ELSE 0.0 END) AS share_empty,
    avg(CASE WHEN state = 'pleine' THEN 1.0 ELSE 0.0 END) AS share_full
FROM v_station_fill
WHERE in_service
GROUP BY station_id, day_type, hour_local;

-- 3. Épisodes vide/plein (méthode « gaps and islands »).
CREATE OR REPLACE VIEW v_empty_full_episodes AS
WITH ordered AS (
    SELECT
        station_id,
        observed_at_utc,
        state,
        lag(state) OVER w AS prev_state,
        lag(observed_at_utc) OVER w AS prev_at,
        lead(observed_at_utc) OVER w AS next_at
    FROM v_station_fill
    WINDOW w AS (PARTITION BY station_id ORDER BY observed_at_utc)
),
flagged AS (
    SELECT
        *,
        -- Nouvel « îlot » si l'état change ou si la collecte a eu un trou.
        CASE
            WHEN prev_state IS DISTINCT FROM state
              OR observed_at_utc - prev_at > INTERVAL 15 MINUTE
            THEN 1 ELSE 0
        END AS is_new_island,
        -- Fin possible de l'état observé à ce relevé : le relevé suivant s'il arrive
        -- sans trou, sinon ce relevé lui-même (on ne suppose rien au-delà).
        CASE
            WHEN next_at IS NOT NULL AND next_at - observed_at_utc <= INTERVAL 15 MINUTE
            THEN next_at
            ELSE observed_at_utc
        END AS end_candidate,
        -- Pas de relevé juste avant (début des données ou trou) : on ne sait pas
        -- depuis quand l'état durait.
        (prev_at IS NULL OR observed_at_utc - prev_at > INTERVAL 15 MINUTE) AS after_gap,
        -- Pas de relevé juste après (fin des données ou trou) : on ne sait pas
        -- combien de temps l'état a encore duré.
        (next_at IS NULL OR next_at - observed_at_utc > INTERVAL 15 MINUTE) AS before_gap
    FROM ordered
),
islands AS (
    SELECT
        *,
        sum(is_new_island) OVER (
            PARTITION BY station_id ORDER BY observed_at_utc
            ROWS UNBOUNDED PRECEDING
        ) AS island_id
    FROM flagged
),
episodes AS (
    SELECT
        station_id,
        state AS episode_type,
        min(observed_at_utc) AS start_utc,
        -- Les relevés d'un îlot sont consécutifs : le max est celui du dernier.
        -- (Pas de arg_max ici : il ignore les NULL et fausserait is_ongoing.)
        max(end_candidate) AS end_utc,
        bool_or(next_at IS NULL) AS is_ongoing,  -- dernier relevé connu de la station
        -- Censure : l'épisode a pu commencer avant / finir après ce qu'on a observé.
        -- (arg_min / arg_max sont sûrs ici : ces colonnes ne sont jamais NULL.)
        arg_min(after_gap, observed_at_utc) AS censored_start,
        arg_max(before_gap, observed_at_utc) AS censored_end,
        count(*) AS n_snapshots
    FROM islands
    WHERE state IN ('vide', 'pleine')
    GROUP BY station_id, island_id, state
)
SELECT
    station_id,
    episode_type,
    start_utc,
    end_utc,
    date_diff('minute', start_utc, end_utc) AS duration_min,
    n_snapshots,
    is_ongoing,
    censored_start,
    censored_end
FROM episodes
WHERE end_utc - start_utc >= INTERVAL 15 MINUTE;

-- 4. Classement des stations : fréquence des pénuries et heure la plus critique.
CREATE OR REPLACE VIEW v_station_ranking AS
WITH overall AS (
    SELECT
        station_id,
        count(*) AS n_snapshots,
        avg(CASE WHEN state = 'vide' THEN 1.0 ELSE 0.0 END) AS share_empty,
        avg(CASE WHEN state = 'pleine' THEN 1.0 ELSE 0.0 END) AS share_full
    FROM v_station_fill
    WHERE in_service
    GROUP BY station_id
),
worst_hour AS (
    SELECT
        station_id,
        -- NULL si la station n'a jamais été vide (resp. pleine) : pas d'heure « critique ».
        CASE WHEN max(share_empty) > 0 THEN arg_max(hour_local, share_empty) END
            AS worst_empty_hour,
        CASE WHEN max(share_full) > 0 THEN arg_max(hour_local, share_full) END
            AS worst_full_hour
    FROM (
        SELECT station_id, hour_local,
               avg(CASE WHEN state = 'vide' THEN 1.0 ELSE 0.0 END) AS share_empty,
               avg(CASE WHEN state = 'pleine' THEN 1.0 ELSE 0.0 END) AS share_full
        FROM v_station_fill
        WHERE in_service
        GROUP BY station_id, hour_local
    )
    GROUP BY station_id
),
episode_counts AS (
    SELECT
        station_id,
        count(*) FILTER (WHERE episode_type = 'vide') AS n_empty_episodes,
        count(*) FILTER (WHERE episode_type = 'pleine') AS n_full_episodes
    FROM v_empty_full_episodes
    GROUP BY station_id
)
SELECT
    st.station_id,
    st.name,
    o.n_snapshots,
    o.share_empty,
    o.share_full,
    w.worst_empty_hour,
    w.worst_full_hour,
    coalesce(e.n_empty_episodes, 0) AS n_empty_episodes,
    coalesce(e.n_full_episodes, 0) AS n_full_episodes
FROM overall AS o
JOIN stations AS st USING (station_id)
LEFT JOIN worst_hour AS w USING (station_id)
LEFT JOIN episode_counts AS e USING (station_id);
