"""« La collecte tourne-t-elle ? » : diagnostic à partir de la table ``collection_runs``."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import duckdb

EXPECTED_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True)
class Gap:
    start: datetime  # dernier succès avant le trou (UTC)
    end: datetime  # premier succès après le trou (UTC)

    @property
    def duration(self) -> timedelta:
        return self.end - self.start


@dataclass(frozen=True)
class HealthReport:
    now: datetime
    window: timedelta
    last_success: datetime | None
    successes: int
    errors: int
    last_error: str | None
    expected_runs: int
    gaps: list[Gap] = field(default_factory=list)

    @property
    def last_success_age(self) -> timedelta | None:
        return None if self.last_success is None else self.now - self.last_success

    def is_healthy(self, max_age: timedelta) -> bool:
        age = self.last_success_age
        return age is not None and age <= max_age


def build_report(
    conn: duckdb.DuckDBPyConnection,
    now: datetime,
    window: timedelta = timedelta(hours=24),
    gap_threshold: timedelta = timedelta(minutes=15),
) -> HealthReport:
    """Analyse les exécutions sur la fenêtre ``[now - window, now]``.

    ``now`` est une date UTC **sans fuseau**, comme les dates stockées en base.
    Un « trou » est un intervalle de plus de ``gap_threshold`` entre deux succès
    consécutifs (PC éteint, réseau coupé, tâche désactivée...).
    """
    since = now - window

    last_success = conn.execute(
        "SELECT max(started_at_utc) FROM collection_runs WHERE status = 'success'"
    ).fetchone()[0]

    successes, errors = conn.execute(
        """
        SELECT count(*) FILTER (WHERE status = 'success'),
               count(*) FILTER (WHERE status = 'error')
        FROM collection_runs
        WHERE started_at_utc >= ?
        """,
        [since],
    ).fetchone()

    last_error_row = conn.execute(
        """
        SELECT error_message FROM collection_runs
        WHERE status = 'error' AND started_at_utc >= ?
        ORDER BY started_at_utc DESC LIMIT 1
        """,
        [since],
    ).fetchone()

    gap_rows = conn.execute(
        """
        WITH ok AS (
            SELECT started_at_utc AS t,
                   lag(started_at_utc) OVER (ORDER BY started_at_utc) AS prev
            FROM collection_runs
            WHERE status = 'success' AND started_at_utc >= ?
        )
        SELECT prev, t FROM ok
        WHERE prev IS NOT NULL AND t - prev > ?
        ORDER BY prev
        """,
        [since, gap_threshold],
    ).fetchall()

    return HealthReport(
        now=now,
        window=window,
        last_success=last_success,
        successes=successes,
        errors=errors,
        last_error=last_error_row[0] if last_error_row else None,
        expected_runs=int(window / EXPECTED_INTERVAL),
        gaps=[Gap(start=a, end=b) for a, b in gap_rows],
    )


def _fmt_age(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    return f"{minutes} min" if minutes < 120 else f"{minutes / 60:.1f} h"


def format_report(report: HealthReport, max_age: timedelta) -> str:
    hours = report.window.total_seconds() / 3600
    lines = []
    if report.last_success is None:
        lines.append("Aucune collecte réussie enregistrée.")
    else:
        lines.append(
            f"Dernière collecte réussie : {report.last_success:%Y-%m-%d %H:%M} UTC "
            f"(il y a {_fmt_age(report.last_success_age)})"
        )
    lines.append(
        f"Sur les {hours:.0f} dernières heures : {report.successes} succès, "
        f"{report.errors} échecs (attendu : ~{report.expected_runs} exécutions)"
    )
    if report.last_error:
        lines.append(f"Dernière erreur : {report.last_error}")
    if report.gaps:
        total = sum((g.duration for g in report.gaps), timedelta())
        lines.append(f"{len(report.gaps)} trou(s) dans la collecte, {_fmt_age(total)} au total :")
        for gap in report.gaps[-10:]:
            lines.append(
                f"  - {gap.start:%Y-%m-%d %H:%M} -> {gap.end:%H:%M} UTC ({_fmt_age(gap.duration)})"
            )
    verdict = "OK" if report.is_healthy(max_age) else "ALERTE"
    lines.append(f"État : {verdict} (seuil : dernier succès il y a moins de {_fmt_age(max_age)})")
    return "\n".join(lines)
