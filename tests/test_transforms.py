"""Tests des vues analytiques sur des relevés synthétiques contrôlés."""

from datetime import datetime, timedelta

import pytest

from velov_pipeline.storage import DuckDBStore

# Lundi 30/11/2026 08:00 UTC = 09:00 à Paris (heure d'hiver, UTC+1).
T0 = datetime(2026, 11, 30, 8, 0)
STEP = timedelta(minutes=5)


@pytest.fixture
def store(tmp_path):
    with DuckDBStore(tmp_path / "t.duckdb") as s:
        s.conn.execute(
            "INSERT INTO stations VALUES "
            "('A', 'Station A', NULL, 45.7, 4.8, 10, ?, ?), "
            "('B', 'Station B', NULL, 45.7, 4.8, 10, ?, ?)",
            [T0, T0, T0, T0],
        )
        yield s


def add(store, station, at, bikes, docks, in_service=True):
    store.conn.execute(
        "INSERT INTO station_status VALUES (?, ?, ?, 0, ?, 0, ?, 0, ?, ?, ?, ?, ?)",
        [station, at, bikes, bikes, docks, in_service, in_service, in_service, at, at],
    )


def add_series(store, station, start, bikes_list, docks=5):
    for i, bikes in enumerate(bikes_list):
        add(store, station, start + i * STEP, bikes, docks if bikes else 10)


def q(store, sql, params=None):
    return store.conn.execute(sql, params or []).fetchall()


# ------------------------------------------------------------------ v_station_fill


def test_fill_rate_and_states(store):
    add(store, "A", T0, bikes=3, docks=7)
    add(store, "A", T0 + STEP, bikes=0, docks=10)
    add(store, "A", T0 + 2 * STEP, bikes=10, docks=0)
    add(store, "A", T0 + 3 * STEP, bikes=0, docks=0)  # bornes toutes HS
    add(store, "A", T0 + 4 * STEP, bikes=0, docks=10, in_service=False)

    rows = q(store, "SELECT fill_rate, state FROM v_station_fill ORDER BY observed_at_utc")
    assert rows == [
        (0.3, "normal"),
        (0.0, "vide"),
        (1.0, "pleine"),
        (None, "vide"),  # pas de division par zéro
        (0.0, "hors_service"),
    ]


@pytest.mark.parametrize(
    "utc, hour_local, day_type",
    [
        (datetime(2026, 11, 30, 8, 0), 9, "semaine"),  # lundi, hiver UTC+1
        (datetime(2026, 11, 29, 23, 30), 0, "semaine"),  # dim. 23:30 UTC = lundi 00:30 Paris
        (datetime(2026, 11, 28, 22, 30), 23, "weekend"),  # samedi soir
        (datetime(2026, 7, 6, 8, 0), 10, "semaine"),  # été UTC+2
    ],
)
def test_local_time_and_day_type(store, utc, hour_local, day_type):
    add(store, "A", utc, bikes=1, docks=1)
    assert q(store, "SELECT hour_local, day_type FROM v_station_fill") == [(hour_local, day_type)]


# ------------------------------------------------------------------ v_hourly_profile


def test_hourly_profile_excludes_out_of_service(store):
    add(store, "A", T0, bikes=0, docks=10)  # 09:00 vide
    add(store, "A", T0 + STEP, bikes=5, docks=5)  # 09:05 normal
    add(store, "A", T0 + 2 * STEP, bikes=0, docks=10, in_service=False)  # exclu

    row = q(
        store,
        "SELECT n_snapshots, avg_fill_rate, share_empty, share_full "
        "FROM v_hourly_profile WHERE station_id = 'A' AND hour_local = 9",
    )
    assert row == [(2, 0.25, 0.5, 0.0)]


# ------------------------------------------------------------------ v_empty_full_episodes


def test_episode_needs_15_minutes(store):
    # Vide pendant 2 relevés (10 min) puis vide pendant 3 relevés (15 min).
    add_series(store, "A", T0, [3, 0, 0, 3, 0, 0, 0, 3])
    rows = q(
        store,
        "SELECT episode_type, start_utc, duration_min, n_snapshots, is_ongoing "
        "FROM v_empty_full_episodes",
    )
    assert rows == [("vide", T0 + 4 * STEP, 15, 3, False)]


def test_collection_gap_splits_episode(store):
    add_series(store, "A", T0, [0, 0, 0])  # 3 relevés vides
    gap_start = T0 + 2 * STEP + timedelta(minutes=40)  # trou de 40 min
    add_series(store, "A", gap_start, [0, 0, 0, 0, 5])

    rows = q(
        store,
        "SELECT start_utc, end_utc, duration_min FROM v_empty_full_episodes ORDER BY start_utc",
    )
    # 1er îlot : 0, 5, 10 min puis trou -> fin au dernier relevé (10 min) : écarté.
    # 2e îlot : 4 relevés vides puis un relevé normal 5 min après -> 20 min.
    assert rows == [(gap_start, gap_start + 4 * STEP, 20)]


def test_ongoing_episode_and_full_type(store):
    for i in range(4):
        add(store, "B", T0 + i * STEP, bikes=10, docks=0)
    rows = q(store, "SELECT episode_type, duration_min, is_ongoing FROM v_empty_full_episodes")
    assert rows == [("pleine", 15, True)]


def test_censoring_flags(store):
    # A : normal, vide x3, normal -> épisode observé en entier.
    add_series(store, "A", T0, [3, 0, 0, 0, 3])
    # B : vide dès le 1er relevé (début inconnu), puis trou après 4 relevés vides
    #     (fin inconnue), puis reprise.
    add_series(store, "B", T0, [0, 0, 0, 0])
    add_series(store, "B", T0 + 3 * STEP + timedelta(hours=2), [5])

    rows = q(
        store,
        "SELECT station_id, censored_start, censored_end, is_ongoing "
        "FROM v_empty_full_episodes ORDER BY station_id",
    )
    assert rows == [("A", False, False, False), ("B", True, True, False)]


# ------------------------------------------------------------------ v_station_ranking


def test_ranking(store):
    add_series(store, "A", T0, [0, 0, 0, 0, 5])  # vide à 09:00
    add_series(store, "B", T0, [5, 5, 5])  # jamais vide ni pleine

    rows = q(
        store,
        "SELECT station_id, name, share_empty, worst_empty_hour, worst_full_hour, "
        "n_empty_episodes FROM v_station_ranking ORDER BY station_id",
    )
    assert rows == [
        ("A", "Station A", 0.8, 9, None, 1),
        ("B", "Station B", 0.0, None, None, 0),
    ]
