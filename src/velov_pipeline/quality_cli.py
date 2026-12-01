"""Point d'entrée ``velov-quality`` : les données collectées sont-elles plausibles ?

Codes de sortie : 0 aucune erreur (avertissements possibles), 1 au moins une erreur
(ou un avertissement avec ``--strict``), 2 base absente ou illisible.
"""

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta

import duckdb

from velov_pipeline.check_cli import _connect_read_only
from velov_pipeline.config import get_settings
from velov_pipeline.quality import format_quality_report, run_checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Contrôles de qualité des données Vélo'v.")
    parser.add_argument("--hours", type=float, default=24, help="fenêtre analysée (défaut : 24)")
    parser.add_argument(
        "--strict", action="store_true", help="les avertissements comptent comme des erreurs"
    )
    parser.add_argument("--json", action="store_true", help="sortie JSON")
    args = parser.parse_args(argv)

    settings = get_settings()
    if not settings.db_path.exists():
        print(f"Base introuvable : {settings.db_path}")
        return 2
    try:
        conn = _connect_read_only(settings.db_path)
    except duckdb.Error as exc:
        print(f"Base illisible : {exc}")
        return 2
    try:
        now = datetime.now(UTC).replace(tzinfo=None)
        report = run_checks(conn, now, window=timedelta(hours=args.hours))
    finally:
        conn.close()

    if args.json:
        payload = {
            "now_utc": report.now.isoformat(),
            "window_hours": args.hours,
            "checks": [
                {"name": c.name, "severity": c.severity, "message": c.message, "value": c.value}
                for c in report.checks
            ],
            "info": report.info,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(format_quality_report(report))

    failing = {"error", "warning"} if args.strict else {"error"}
    return 1 if any(c.severity in failing for c in report.checks) else 0


if __name__ == "__main__":
    sys.exit(main())
