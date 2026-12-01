"""Modèle de prévision (gradient boosting) : données, absence de fuite, reproductibilité."""

import json
import sys
from datetime import timedelta

import numpy as np
import pytest

from tests.test_forecast import HORIZON, SLOT, T0, build_db, step_bikes
from velov_pipeline.forecast import ModelUnavailable, evaluate_baselines, temporal_cutoff
from velov_pipeline.forecast_cli import main
from velov_pipeline.forecast_model import (
    FEATURES,
    MODEL_NAME,
    evaluate_model,
    load_model_data,
)
from velov_pipeline.storage import DuckDBStore


def _has_sklearn() -> bool:
    try:
        import sklearn  # noqa: F401
    except ImportError:
        return False
    return True


needs_sklearn = pytest.mark.skipif(not _has_sklearn(), reason='pip install -e ".[ml]"')


def daily(sid, at):
    """Motif quotidien : 2 à 13 vélos selon l'heure, répété chaque jour."""
    return 2 + int((at - T0).total_seconds() // 3600) % 24 // 2


def test_model_data_split_has_no_leakage(tmp_path):
    hours = 48
    cutoff = temporal_cutoff(T0 + SLOT, T0 + timedelta(hours=hours) - HORIZON, 0.2, 15)
    db = build_db(
        tmp_path / "v.duckdb", hours=hours, bikes_fn=lambda s, at: 5 if at < cutoff else 15
    )

    with DuckDBStore(db) as s:
        baselines = evaluate_baselines(s.conn)
        data = load_model_data(s.conn, baselines.cutoff_utc)

    assert baselines.cutoff_utc == cutoff
    # Aucune cible d'apprentissage après la coupure, aucune origine de test avant.
    assert data.train_target_max_utc <= cutoff < data.test_origin_min_utc
    assert len(data.y_train) == baselines.n_train
    assert len(data.y_test) == baselines.n_test
    assert data.x_train.shape[1] == data.x_test.shape[1] == len(FEATURES)
    # Les moyennes passées au modèle ne viennent que de l'apprentissage (que des 5).
    hour_mean = data.x_test[:, FEATURES.index("station_hour_mean")]
    assert np.allclose(hour_mean, 5)
    assert set(data.y_train) == {5.0}
    assert set(data.y_test) == {15.0}


@needs_sklearn
def test_model_learns_a_daily_pattern_better_than_persistence(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=24 * 4, bikes_fn=daily)
    with DuckDBStore(db) as s:
        result = evaluate_model(s.conn)

    assert result.model_trained
    scores = {sc.name: sc for sc in result.report.scores}
    assert list(scores) == ["persistance", "moyenne station x heure", MODEL_NAME]
    assert scores[MODEL_NAME].mae < scores["persistance"].mae


@needs_sklearn
def test_model_is_reproducible(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=24 * 3, bikes_fn=step_bikes)
    with DuckDBStore(db) as s:
        first = evaluate_model(s.conn).report.scores[-1]
        second = evaluate_model(s.conn).report.scores[-1]

    assert first == second


@needs_sklearn
def test_model_is_skipped_without_enough_data(tmp_path):
    db = build_db(tmp_path / "v.duckdb", hours=1, bikes_fn=step_bikes)
    with DuckDBStore(db) as s:
        result = evaluate_model(s.conn)

    assert not result.model_trained
    assert [sc.name for sc in result.report.scores] == []


def test_missing_sklearn_gives_a_clear_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "sklearn.ensemble", None)
    db = build_db(tmp_path / "v.duckdb", hours=24, bikes_fn=step_bikes)

    with DuckDBStore(db) as s, pytest.raises(ModelUnavailable, match=r"\.\[ml\]"):
        evaluate_model(s.conn)

    assert main(["--db", str(db), "--model"]) == 2
    assert 'pip install -e ".[ml]"' in capsys.readouterr().out


def test_baselines_still_work_without_the_model_module(tmp_path, monkeypatch):
    """Sans --model, la commande n'importe ni numpy ni scikit-learn."""
    monkeypatch.setitem(sys.modules, "velov_pipeline.forecast_model", None)
    db = build_db(tmp_path / "v.duckdb", hours=24, bikes_fn=step_bikes)

    assert main(["--db", str(db)]) == 0


@needs_sklearn
def test_cli_model_json(tmp_path, capsys):
    db = build_db(tmp_path / "v.duckdb", hours=24 * 2, bikes_fn=daily)

    assert main(["--db", str(db), "--model", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["scores"][-1]["name"] == MODEL_NAME
    assert payload["scores"][-1]["mae"] is not None
    assert payload["conclusive"] is False
