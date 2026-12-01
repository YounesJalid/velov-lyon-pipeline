"""Point d'entrée ``velov-results`` : chiffres de la section Résultats, en Markdown ou JSON.

Codes de sortie : 0 sortie produite, 2 base absente ou illisible, fichier refusé
(le README n'est jamais écrasé) ou scikit-learn absent avec ``--model``.
"""

import argparse
import json
import sys
from pathlib import Path

import duckdb

from velov_pipeline.check_cli import _connect_read_only
from velov_pipeline.config import get_settings
from velov_pipeline.forecast import (
    ModelUnavailable,
    evaluate_baselines,
    evaluate_with_model,
)
from velov_pipeline.results import DEFAULT_GAP_MIN, Results, data_volume, to_json, to_markdown


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chiffres de la section Résultats.")
    parser.add_argument("--db", type=Path, help="base à lire (défaut : copie d'analyse)")
    parser.add_argument("--model", action="store_true", help="inclure le modèle (extra [ml])")
    parser.add_argument("--no-forecast", action="store_true", help="sans la prévision")
    parser.add_argument("--gap-min", type=int, default=DEFAULT_GAP_MIN, help="seuil d'un trou")
    parser.add_argument("--json", action="store_true", help="sortie JSON")
    parser.add_argument("--output", type=Path, help="fichier de sortie (défaut : écran)")
    args = parser.parse_args(argv)

    if args.output is not None and args.output.name.lower() == "readme.md":
        print("Refusé : le README se met à jour à la main, après relecture.")
        return 2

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
        volume = data_volume(conn, args.gap_min)
        forecast = None
        if not args.no_forecast:
            forecast = evaluate_with_model(conn) if args.model else evaluate_baselines(conn)
    except ModelUnavailable as exc:
        print(exc)
        return 2
    finally:
        conn.close()

    results = Results(volume, forecast, model_requested=args.model)
    text = (
        json.dumps(to_json(results), ensure_ascii=False, indent=2)
        if args.json
        else to_markdown(results, args.gap_min)
    )
    if args.output is None:
        print(text)
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
        print(f"Écrit : {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
