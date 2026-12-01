"""Point d'entrée ``velov-forecast`` : baselines de prévision à +1 h sur la copie d'analyse.

``--model`` ajoute un modèle de gradient boosting (extra ``[ml]``, scikit-learn).

Codes de sortie : 0 évaluation faite, 1 pas assez de données, 2 base absente ou illisible
(ou scikit-learn absent avec ``--model``).
La base est ouverte en lecture seule ; la copie d'analyse se rafraîchit avec ``velov-snapshot``.
"""

import argparse
import json
import sys
from pathlib import Path

import duckdb

from velov_pipeline.check_cli import _connect_read_only
from velov_pipeline.config import get_settings
from velov_pipeline.forecast import (
    DEFAULT_HORIZON_MIN,
    DEFAULT_SLOT_MIN,
    DEFAULT_TEST_SHARE,
    INSTALL_HINT,
    BaselineReport,
    ModelUnavailable,
    evaluate_baselines,
    format_baseline_report,
)


def _evaluate_model(conn, horizon_min, slot_min, test_share) -> BaselineReport:
    """Import à l'appel : numpy et scikit-learn ne sont requis qu'avec ``--model``."""
    try:
        from velov_pipeline.forecast_model import evaluate_model
    except ImportError as exc:
        raise ModelUnavailable(INSTALL_HINT) from exc
    return evaluate_model(conn, horizon_min, slot_min, test_share).report


def _iso(value) -> str | None:
    return None if value is None else value.isoformat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Baselines de prévision Vélo'v (+1 h).")
    parser.add_argument("--db", type=Path, help="base à lire (défaut : copie d'analyse)")
    parser.add_argument("--horizon-min", type=int, default=DEFAULT_HORIZON_MIN)
    parser.add_argument("--slot-min", type=int, default=DEFAULT_SLOT_MIN)
    parser.add_argument("--test-share", type=float, default=DEFAULT_TEST_SHARE)
    parser.add_argument(
        "--model", action="store_true", help='ajouter le modèle (pip install -e ".[ml]")'
    )
    parser.add_argument("--json", action="store_true", help="sortie JSON")
    args = parser.parse_args(argv)

    db_path = args.db or get_settings().analysis_db_path
    if not db_path.exists():
        print(f"Base introuvable : {db_path} (lancer velov-snapshot)")
        return 2
    try:
        conn = _connect_read_only(db_path)
    except duckdb.Error as exc:
        print(f"Base illisible : {exc}")
        return 2
    try:
        if args.model:
            report = _evaluate_model(conn, args.horizon_min, args.slot_min, args.test_share)
        else:
            report = evaluate_baselines(conn, args.horizon_min, args.slot_min, args.test_share)
    except ModelUnavailable as exc:
        print(exc)
        return 2
    except ValueError as exc:
        parser.error(str(exc))
    finally:
        conn.close()

    if args.json:
        payload = {
            "horizon_min": report.horizon_min,
            "slot_min": report.slot_min,
            "first_origin_utc": _iso(report.first_origin_utc),
            "last_origin_utc": _iso(report.last_origin_utc),
            "cutoff_utc": _iso(report.cutoff_utc),
            "span_days": round(report.span_days, 2),
            "n_train": report.n_train,
            "n_test": report.n_test,
            "n_stations": report.n_stations,
            "profile_coverage": report.profile_coverage,
            "conclusive": report.conclusive,
            "scores": [{"name": s.name, "mae": s.mae, "rmse": s.rmse} for s in report.scores],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_baseline_report(report))
    return 0 if report.n_test > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
