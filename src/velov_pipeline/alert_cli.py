"""Point d'entrée ``velov-alert`` : prévient quand la collecte s'arrête ou reprend.

À lancer régulièrement (minuteur systemd, toutes les 10 min) : n'envoie un message
que lorsque l'état change (voir ``velov_pipeline.alerts``). ``--summary`` envoie
un résumé quotidien. Sans configuration, les messages s'affichent dans la console.

Codes de sortie : 0 collecte saine, 1 collecte en panne (comme ``velov-check``),
2 envoi impossible (l'état n'est alors pas enregistré : nouvel essai au passage suivant).
"""

import argparse
import sys
from datetime import UTC, datetime, timedelta

import httpx

from velov_pipeline.alerts import (
    AlertError,
    StdoutNotifier,
    decide,
    format_summary,
    load_state,
    make_notifier,
    save_state,
)
from velov_pipeline.check_cli import _connect_read_only
from velov_pipeline.config import Settings, get_settings
from velov_pipeline.monitoring import EXPECTED_INTERVAL, HealthReport, build_report
from velov_pipeline.quality import format_summary_section, run_checks

WINDOW = timedelta(hours=24)


def _report(settings: Settings, now: datetime) -> HealthReport:
    """Diagnostic de la base. Base absente : rapport « aucune collecte » (donc en panne)."""
    if not settings.db_path.exists():
        return HealthReport(
            now=now,
            window=WINDOW,
            last_success=None,
            successes=0,
            errors=0,
            last_error=f"base introuvable : {settings.db_path}",
            expected_runs=int(WINDOW / EXPECTED_INTERVAL),
        )
    conn = _connect_read_only(settings.db_path)
    try:
        return build_report(conn, now, window=WINDOW)
    finally:
        conn.close()


def _quality_section(settings: Settings, now: datetime) -> str:
    """Section « qualité » du résumé. Un échec ici ne doit jamais bloquer le résumé."""
    if not settings.db_path.exists():
        return "Qualité des données : contrôle indisponible (base introuvable)"
    try:
        conn = _connect_read_only(settings.db_path)
        try:
            return format_summary_section(run_checks(conn, now, window=WINDOW))
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 - le résumé doit partir quoi qu'il arrive
        return f"Qualité des données : contrôle indisponible ({type(exc).__name__})"


def main(argv: list[str] | None = None, client: httpx.Client | None = None) -> int:
    parser = argparse.ArgumentParser(description="Alertes de collecte Vélo'v.")
    parser.add_argument("--summary", action="store_true", help="envoie le résumé quotidien")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="affiche les messages sans les envoyer ni enregistrer l'état",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    max_age = timedelta(minutes=settings.alert_max_age_min)
    now = datetime.now(UTC).replace(tzinfo=None)
    report = _report(settings, now)
    healthy_code = 0 if report.is_healthy(max_age) else 1

    if args.summary:
        quality = _quality_section(settings, now)
        messages = [f"{format_summary(report, max_age)}\n\n{quality}"]
        new_state = None
    else:
        previous = load_state(settings.alert_state_path)
        reminder = timedelta(hours=settings.alert_reminder_h)
        messages, new_state = decide(report, previous, max_age, reminder)

    if args.dry_run:
        for text in messages:
            print(text)
        if not messages:
            print("Aucun message à envoyer.")
        return healthy_code

    own_client = client is None
    http = client or httpx.Client(timeout=settings.http_timeout_s)
    try:
        notifier = make_notifier(settings, http)
        for text in messages:
            notifier.send(text)
    except AlertError as exc:
        print(f"Alerte non envoyée : {exc}", file=sys.stderr)
        # Le message reste visible dans le journal du service, même sans canal.
        for text in messages:
            StdoutNotifier().send(text)
        return 2
    finally:
        if own_client:
            http.close()

    if new_state is not None:
        save_state(settings.alert_state_path, new_state)
    return healthy_code


if __name__ == "__main__":
    sys.exit(main())
