"""Chiffres de la section Résultats : volume, trous de collecte, prévision, CLI."""

import json
import sys
from datetime import timedelta

from tests.test_forecast import T0, build_db, step_bikes
from velov_pipeline.forecast import evaluate_baselines
from velov_pipeline.results import DataVolume, Gap, Results, data_volume, to_json, to_markdown
from velov_pipeline.results_cli import main
from velov_pipeline.storage import DuckDBStore

GAP_START = T0 + timedelta(hours=2)
GAP_END = T0 + timedelta(hours=2, minutes=30)


def gap_db(tmp_path):
    return build_db(
        tmp_path / "v.duckdb",
        hours=4,
        bikes_fn=step_bikes,
        skip=lambda sid, at: GAP_START <= at < GAP_END,
    )


def test_data_volume_counts_snapshots_and_stations(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=4, bikes_fn=step_bikes)
    with DuckDBStore(db) as s:
        v = data_volume(s.conn)

    assert v.first_utc == T0
    assert v.last_utc == T0 + timedelta(hours=4, minutes=-5)
    assert (v.n_snapshots, v.n_rows, v.n_stations) == (48, 48, 1)
    assert v.n_days == 1
    assert v.gaps == []  # un relevé toutes les 5 min : pas de trou


def test_gaps_come_from_missing_snapshots(tmp_path):
    with DuckDBStore(gap_db(tmp_path)) as s:
        v = data_volume(s.conn)

    assert v.gaps == [Gap(GAP_START - timedelta(minutes=5), GAP_END)]
    assert v.gap_total == timedelta(minutes=35)


def test_gap_threshold_is_configurable(tmp_path):
    with DuckDBStore(gap_db(tmp_path)) as s:
        assert data_volume(s.conn, gap_min=60).gaps == []


def test_markdown_is_deterministic_and_flags_short_history(tmp_path):
    with DuckDBStore(gap_db(tmp_path)) as s:
        results = Results(data_volume(s.conn), evaluate_baselines(s.conn))
        first, second = to_markdown(results), to_markdown(results)

    assert first == second
    assert first.startswith("> **Démo technique, non concluante**")
    assert "| Trous de collecte (> 15 min) | 1, 35 min au total |" in first
    assert "| 2026-11-30 01:55 | 2026-11-30 02:30 | 35 min |" in first
    assert "| persistance |" in first


def test_long_history_has_no_warning():
    volume = DataVolume(
        first_utc=T0,
        last_utc=T0 + timedelta(days=30),
        n_snapshots=1,
        n_rows=1,
        n_stations=1,
        n_days=31,
    )
    text = to_markdown(Results(volume, None))

    assert Results(volume, None).conclusive
    assert "non concluante" not in text
    assert "30.0 jours" in text


def test_empty_database(tmp_path):
    with DuckDBStore(tmp_path / "v.duckdb") as s:
        results = Results(data_volume(s.conn), evaluate_baselines(s.conn))

    assert "Aucun relevé" in to_markdown(results)
    assert to_json(results)["data"]["n_rows"] == 0


def test_json_payload(tmp_path):
    with DuckDBStore(gap_db(tmp_path)) as s:
        payload = to_json(Results(data_volume(s.conn), evaluate_baselines(s.conn)))

    assert payload["conclusive"] is False
    assert payload["data"]["gaps"] == [
        {"start_utc": "2026-11-30T01:55:00", "end_utc": "2026-11-30T02:30:00", "minutes": 35.0}
    ]
    assert [s["name"] for s in payload["forecast"]["scores"]] == [
        "persistance",
        "moyenne station x heure",
    ]


def test_cli_prints_markdown(tmp_path, capsys):
    db = gap_db(tmp_path)

    assert main(["--db", str(db)]) == 0
    assert "### Données" in capsys.readouterr().out


def test_cli_writes_json_file(tmp_path):
    db = gap_db(tmp_path)
    out = tmp_path / "sortie" / "resultats.json"

    assert main(["--db", str(db), "--json", "--no-forecast", "--output", str(out)]) == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["forecast"] is None
    assert payload["data"]["n_stations"] == 1


def test_cli_never_overwrites_the_readme(tmp_path):
    db = gap_db(tmp_path)
    readme = tmp_path / "README.md"

    assert main(["--db", str(db), "--output", str(readme)]) == 2
    assert not readme.exists()


def test_cli_missing_database(tmp_path):
    assert main(["--db", str(tmp_path / "absente.duckdb")]) == 2


def test_cli_model_without_sklearn(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "sklearn.ensemble", None)
    db = gap_db(tmp_path)

    assert main(["--db", str(db), "--model"]) == 2
    assert ".[ml]" in capsys.readouterr().out
