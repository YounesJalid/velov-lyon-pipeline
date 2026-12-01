"""Prévision à +1 h : jeu d'apprentissage, découpage temporel et baselines."""

import json
from datetime import datetime, timedelta

import pytest

from velov_pipeline.forecast import (
    MIN_CONCLUSIVE_DAYS,
    evaluate_baselines,
    fetch_dataset,
    format_baseline_report,
    temporal_cutoff,
)
from velov_pipeline.forecast_cli import main
from velov_pipeline.storage import DuckDBStore

# Lundi 30/11/2026 00:00 UTC.
T0 = datetime(2026, 11, 30, 0, 0)
STEP = timedelta(minutes=5)
SLOT = timedelta(minutes=15)
HORIZON = timedelta(minutes=60)


def build_db(path, hours: float, bikes_fn, skip=lambda sid, at: False, extra_stations=()):
    """Base synthétique : un relevé toutes les 5 min pour chaque station.

    ``bikes_fn(sid, at)`` donne le nombre de vélos, ``skip`` simule un trou de collecte.
    ``extra_stations`` : (id, nom, en_service) en plus de la station normale ``A``.
    """
    stations = [("A", "STATION NORMALE", True), *extra_stations]
    with DuckDBStore(path) as s:
        for sid, name, _ in stations:
            s.conn.execute(
                "INSERT INTO stations VALUES (?, ?, NULL, 45.76, 4.83, 20, ?, ?)",
                [sid, name, T0, T0],
            )
        for i in range(int(hours * 12)):
            at = T0 + i * STEP
            for sid, _, ok in stations:
                if skip(sid, at):
                    continue
                bikes = bikes_fn(sid, at)
                s.conn.execute(
                    "INSERT INTO station_status VALUES (?, ?, ?, 0, ?, 0, ?, 0, ?, ?, ?, ?, ?)",
                    [sid, at, bikes, bikes, 20 - bikes, ok, ok, ok, at, at],
                )
    return path


def step_bikes(sid, at):
    """Valeur différente à chaque relevé, pour repérer le relevé utilisé."""
    return int((at - T0) / STEP) % 20


def rows_by_origin(rows):
    return {(r[0], r[1]): r for r in rows}


# Colonnes de fetch_dataset (ordre du SELECT de la CTE ``dataset``).
STATION, ORIGIN, TARGET, BIKES_NOW, BIKES_TARGET = 0, 1, 2, 7, 11


def test_target_is_the_value_observed_one_hour_later(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=4, bikes_fn=step_bikes)
    with DuckDBStore(db) as s:
        rows = fetch_dataset(s.conn)

    assert rows
    for r in rows:
        assert r[TARGET] - r[ORIGIN] == HORIZON
        # Dernier relevé du créneau = fin du créneau - 5 min.
        assert r[BIKES_NOW] == step_bikes("A", r[ORIGIN] - STEP)
        assert r[BIKES_TARGET] == step_bikes("A", r[ORIGIN] - STEP + HORIZON)
    # 4 h de données = 16 créneaux, dont les 4 derniers n'ont pas de cible.
    assert len(rows) == 16 - 4


def test_collection_gap_removes_rows_instead_of_interpolating(tmp_path):
    gap_start, gap_end = T0 + timedelta(hours=2), T0 + timedelta(hours=2, minutes=30)
    db = build_db(
        tmp_path / "v.duckdb",
        hours=4,
        bikes_fn=step_bikes,
        skip=lambda sid, at: gap_start <= at < gap_end,
    )
    with DuckDBStore(db) as s:
        rows = fetch_dataset(s.conn)

    times = {r[ORIGIN] for r in rows} | {r[TARGET] for r in rows}
    # Les deux créneaux du trou (fins à 2h15 et 2h30) n'apparaissent nulle part.
    assert T0 + timedelta(hours=2, minutes=15) not in times
    assert T0 + timedelta(hours=2, minutes=30) not in times
    assert len(rows) == 12 - 4  # 2 origines et 2 cibles perdues


def test_excluded_and_out_of_service_stations_are_left_out(tmp_path):
    db = build_db(
        tmp_path / "v.duckdb",
        hours=3,
        bikes_fn=step_bikes,
        extra_stations=[("W", "555 - ATELIER VELO'V", True), ("C", "STATION FERMEE", False)],
    )
    with DuckDBStore(db) as s:
        rows = fetch_dataset(s.conn)

    assert {r[STATION] for r in rows} == {"A"}


def test_temporal_cutoff_is_floored_to_the_slot():
    first = datetime(2026, 11, 30, 0, 15)
    last = datetime(2026, 12, 1, 23, 0)
    cutoff = temporal_cutoff(first, last, test_share=0.2, slot_min=15)

    assert cutoff.minute % 15 == 0 and cutoff.second == 0
    assert first + (last - first) * 0.8 - SLOT < cutoff <= first + (last - first) * 0.8


@pytest.mark.parametrize("share", [0, 1, -0.1, 1.5])
def test_temporal_cutoff_rejects_invalid_share(share):
    with pytest.raises(ValueError):
        temporal_cutoff(T0, T0 + timedelta(days=1), share, 15)


@pytest.mark.parametrize(("horizon", "slot"), [(60, 7), (50, 15), (0, 15), (60, 0)])
def test_invalid_horizon_or_slot_is_rejected(tmp_path, horizon, slot):
    db = build_db(tmp_path / "v.duckdb", hours=2, bikes_fn=step_bikes)
    with DuckDBStore(db) as s, pytest.raises(ValueError):
        fetch_dataset(s.conn, horizon_min=horizon, slot_min=slot)


def test_no_leakage_station_hour_mean_ignores_test_period(tmp_path):
    """5 vélos avant la coupure, 15 après : si la moyenne voyait le test, elle bougerait."""
    hours = 48
    # Origines de 00:15 (fin du 1er créneau) à T0 + 47 h (la cible doit exister).
    first = T0 + SLOT
    last = T0 + timedelta(hours=hours) - HORIZON
    cutoff = temporal_cutoff(first, last, 0.2, 15)

    db = build_db(
        tmp_path / "v.duckdb",
        hours=hours,
        bikes_fn=lambda sid, at: 5 if at < cutoff else 15,
    )
    with DuckDBStore(db) as s:
        rows = fetch_dataset(s.conn)
        report = evaluate_baselines(s.conn)

    assert report.first_origin_utc == first
    assert report.last_origin_utc == last
    assert report.cutoff_utc == cutoff

    train = [r for r in rows if r[TARGET] <= cutoff]
    test = [r for r in rows if r[ORIGIN] > cutoff]
    assert max(r[TARGET] for r in train) <= cutoff < min(r[ORIGIN] for r in test)
    assert report.n_train == len(train)
    assert report.n_test == len(test)

    scores = {sc.name: sc for sc in report.scores}
    # Tous les relevés du test sont après la coupure : la persistance est parfaite.
    assert scores["persistance"].mae == pytest.approx(0)
    # La moyenne n'a vu que des 5 : erreur de 10 partout.
    assert scores["moyenne station x heure"].mae == pytest.approx(10)
    assert scores["moyenne station x heure"].rmse == pytest.approx(10)
    assert report.profile_coverage == pytest.approx(1)
    assert not report.conclusive  # 2 jours < 28


def test_station_hour_baseline_beats_persistence_on_a_daily_pattern(tmp_path):
    """Motif quotidien répété : la moyenne par heure prévoit le changement, pas la persistance."""

    def daily(sid, at):
        return 2 + int((at - T0).total_seconds() // 3600) % 24 // 2

    db = build_db(tmp_path / "v.duckdb", hours=24 * 4, bikes_fn=daily)
    with DuckDBStore(db) as s:
        report = evaluate_baselines(s.conn)

    scores = {sc.name: sc for sc in report.scores}
    assert scores["moyenne station x heure"].mae < scores["persistance"].mae
    assert scores["moyenne station x heure"].mae == pytest.approx(0)


def test_empty_database_gives_an_empty_report(tmp_path):
    with DuckDBStore(tmp_path / "v.duckdb") as s:
        report = evaluate_baselines(s.conn)

    assert report.n_test == 0 and report.cutoff_utc is None
    assert "Pas assez de données" in format_baseline_report(report)


def test_report_text_flags_short_history(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=24, bikes_fn=step_bikes)
    with DuckDBStore(db) as s:
        text = format_baseline_report(evaluate_baselines(s.conn))

    assert "persistance" in text
    assert f"moins de {MIN_CONCLUSIVE_DAYS} jours" in text


def test_cli_missing_database_returns_2(tmp_path, capsys):
    assert main(["--db", str(tmp_path / "absente.duckdb")]) == 2
    assert "introuvable" in capsys.readouterr().out


def test_cli_without_enough_data_returns_1(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=1, bikes_fn=step_bikes)
    assert main(["--db", str(db)]) == 1


def test_cli_json_output(tmp_path, capsys):
    db = build_db(tmp_path / "v.duckdb", hours=24, bikes_fn=step_bikes)

    assert main(["--db", str(db), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["n_test"] > 0
    assert payload["conclusive"] is False
    assert [s["name"] for s in payload["scores"]] == ["persistance", "moyenne station x heure"]


def test_cli_rejects_invalid_slot(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=2, bikes_fn=step_bikes)
    with pytest.raises(SystemExit):
        main(["--db", str(db), "--slot-min", "7"])
