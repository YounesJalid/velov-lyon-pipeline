"""Contrôles de qualité des données collectées (``velov-quality``).

Complément de ``monitoring`` : celui-ci répond à « la collecte tourne-t-elle ? »,
ces contrôles répondent à « les données collectées sont-elles plausibles ? ».

Chaque contrôle est une requête SQL en lecture seule sur une fenêtre glissante
(24 h par défaut). Les seuils ont été calibrés sur les données réelles du
2026-12-01 (112 544 relevés, 467 stations) pour ne pas sonner en permanence :
ce sont des seuils initiaux, à réviser avec plus d'historique.

Volontairement absents :
- doublons de relevés : impossibles, la clé primaire (station, version du flux) les refuse ;
- vélos + bornettes + désactivés < capacité : 23 % des relevés réels, la capacité
  déclarée n'est pas une somme exacte ;
- stations muettes depuis longtemps (``last_reported`` ancien) : comportement connu
  du flux (9 stations, dont 6 depuis plus d'un an), affiché pour information seulement ;
- trous et échecs de collecte : rôle de ``velov-check`` et ``velov-alert``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

import duckdb

Severity = Literal["ok", "warning", "error"]
LABELS = {"ok": "OK", "warning": "AVERT", "error": "ERREUR"}
_RANK = {"ok": 0, "warning": 1, "error": 2}


@dataclass(frozen=True)
class QualityThresholds:
    capacity_tolerance: int = 2  # vélos + bornettes > capacité + tolérance
    capacity_warn_pct: float = 1.0
    capacity_error_pct: float = 5.0
    station_count_warn_pct: float = 2.0  # écart au nombre médian de stations par relevé
    station_count_error_pct: float = 20.0
    missing_station_after: timedelta = timedelta(minutes=30)
    rejected_warn_pct: float = 1.0
    rejected_error_pct: float = 10.0
    feed_lag_warn: timedelta = timedelta(minutes=10)
    feed_lag_error: timedelta = timedelta(minutes=30)
    frozen_min_snapshots: int = 100
    weather_age_warn: timedelta = timedelta(hours=3)
    weather_age_error: timedelta = timedelta(hours=12)
    weather_missing_warn_h: int = 1
    weather_missing_error_h: int = 6
    stale_station_info_after: timedelta = timedelta(hours=24)


@dataclass(frozen=True)
class CheckResult:
    name: str
    severity: Severity
    message: str
    value: float | None = None


@dataclass(frozen=True)
class QualityReport:
    now: datetime
    window: timedelta
    checks: list[CheckResult]
    info: list[str] = field(default_factory=list)

    @property
    def worst(self) -> Severity:
        return max((c.severity for c in self.checks), key=_RANK.__getitem__, default="ok")

    def count(self, severity: Severity) -> int:
        return sum(c.severity == severity for c in self.checks)


def _grade(value: float, warn: float, error: float) -> Severity:
    if value > error:
        return "error"
    if value > warn:
        return "warning"
    return "ok"


def _not_evaluable(name: str, what: str) -> CheckResult:
    return CheckResult(name, "warning", f"non évaluable ({what})")


def _fmt_td(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 7200:
        return f"{seconds // 60} min"
    return f"{seconds / 3600:.1f} h"


# ------------------------------------------------------------ relevés d'état
def _check_bounds(conn, since) -> CheckResult:
    name = "bornes des relevés"
    total, negative, split, future, orphan = conn.execute(
        """
        SELECT count(*),
               count(*) FILTER (WHERE least(num_bikes_available, num_mechanical, num_electrical,
                                            num_bikes_disabled, num_docks_available,
                                            num_docks_disabled) < 0),
               count(*) FILTER (WHERE num_mechanical + num_electrical <> num_bikes_available),
               count(*) FILTER (WHERE last_reported_utc > fetched_at_utc + INTERVAL 5 MINUTE),
               count(*) FILTER (WHERE station_id NOT IN (SELECT station_id FROM stations))
        FROM station_status WHERE fetched_at_utc >= ?
        """,
        [since],
    ).fetchone()
    if total == 0:
        return _not_evaluable(name, "aucun relevé dans la fenêtre")
    bad = negative + split + future + orphan
    if bad == 0:
        return CheckResult(name, "ok", f"{total} relevés, aucune valeur impossible", 0)
    details = ", ".join(
        f"{n} {label}"
        for n, label in [
            (negative, "compteur(s) négatif(s)"),
            (split, "mécaniques + électriques ≠ vélos"),
            (future, "date de relevé dans le futur"),
            (orphan, "station inconnue"),
        ]
        if n
    )
    return CheckResult(name, "error", f"{bad} relevé(s) invalides : {details}", bad)


def _check_capacity(conn, since, t: QualityThresholds) -> CheckResult:
    name = "cohérence avec la capacité"
    total, over, worst = conn.execute(
        """
        SELECT count(*),
               count(*) FILTER (WHERE s.num_bikes_available + s.num_docks_available
                                      > st.capacity + ?),
               max(s.num_bikes_available + s.num_docks_available - st.capacity)
        FROM station_status s JOIN stations st USING (station_id)
        WHERE s.fetched_at_utc >= ? AND st.capacity > 0
        """,
        [t.capacity_tolerance, since],
    ).fetchone()
    if total == 0:
        return _not_evaluable(name, "aucun relevé avec capacité connue")
    pct = 100 * over / total
    severity = _grade(pct, t.capacity_warn_pct, t.capacity_error_pct)
    msg = f"{over} relevé(s) sur {total} dépassent la capacité de plus de {t.capacity_tolerance}"
    if over:
        msg += f" ({pct:.3f} %, dépassement max {worst})"
    return CheckResult(name, severity, msg, pct)


def _check_station_count(conn, since, t: QualityThresholds) -> CheckResult:
    name = "stations par relevé"
    median, lowest, highest, snapshots = conn.execute(
        """
        WITH per AS (
            SELECT feed_last_updated_utc, count(*) AS n FROM station_status
            WHERE fetched_at_utc >= ? GROUP BY ALL
        )
        SELECT median(n), min(n), max(n), count(*) FROM per
        """,
        [since],
    ).fetchone()
    if not snapshots:
        return _not_evaluable(name, "aucun relevé dans la fenêtre")
    deviation = 100 * max(median - lowest, highest - median) / median
    severity = _grade(deviation, t.station_count_warn_pct, t.station_count_error_pct)
    msg = f"{snapshots} relevés, médiane {median:.0f} stations (min {lowest}, max {highest})"
    return CheckResult(name, severity, msg, deviation)


def _check_missing_stations(conn, since, t: QualityThresholds) -> CheckResult:
    name = "stations disparues du flux"
    missing, examples = conn.execute(
        """
        WITH last AS (
            SELECT station_id, max(feed_last_updated_utc) AS t FROM station_status
            WHERE fetched_at_utc >= ? GROUP BY ALL
        ), ref AS (SELECT max(t) AS t FROM last)
        SELECT count(*), string_agg(station_id, ', ' ORDER BY station_id)
        FROM last, ref WHERE last.t < ref.t - ?
        """,
        [since, t.missing_station_after],
    ).fetchone()
    if missing == 0:
        return CheckResult(name, "ok", "toutes les stations de la fenêtre sont encore publiées", 0)
    shown = ", ".join(examples.split(", ")[:10])
    return CheckResult(
        name,
        "warning",
        f"{missing} station(s) absente(s) des {_fmt_td(t.missing_station_after)} les plus "
        f"récentes : {shown}",
        missing,
    )


def _check_frozen(conn, since, t: QualityThresholds) -> CheckResult:
    name = "stations figées en service"
    frozen, examples = conn.execute(
        """
        WITH per AS (
            SELECT station_id,
                   count(*) AS n,
                   count(DISTINCT (num_bikes_available, num_mechanical, num_electrical,
                                   num_bikes_disabled, num_docks_available,
                                   num_docks_disabled)) AS states,
                   bool_and(is_installed AND is_renting) AS in_service
            FROM station_status WHERE fetched_at_utc >= ? GROUP BY ALL
        )
        SELECT count(*), string_agg(station_id, ', ' ORDER BY station_id) FROM per
        WHERE in_service AND states = 1 AND n >= ?
        """,
        [since, t.frozen_min_snapshots],
    ).fetchone()
    if frozen == 0:
        return CheckResult(name, "ok", "aucune station en service aux compteurs immobiles", 0)
    shown = ", ".join(examples.split(", ")[:10])
    return CheckResult(
        name,
        "warning",
        f"{frozen} station(s) en service aux compteurs inchangés sur toute la fenêtre : {shown}",
        frozen,
    )


# ------------------------------------------------------------ exécutions
def _check_rejected(conn, since, t: QualityThresholds) -> CheckResult:
    name = "stations rejetées à l'ingestion"
    received, rejected = conn.execute(
        """
        SELECT sum(stations_received), sum(stations_rejected) FROM collection_runs
        WHERE status = 'success' AND started_at_utc >= ?
        """,
        [since],
    ).fetchone()
    if not received:
        return _not_evaluable(name, "aucune collecte réussie dans la fenêtre")
    pct = 100 * (rejected or 0) / received
    severity = _grade(pct, t.rejected_warn_pct, t.rejected_error_pct)
    return CheckResult(
        name,
        severity,
        f"{rejected or 0} rejet(s) sur {received} stations reçues ({pct:.3f} %)",
        pct,
    )


def _check_feed_lag(conn, since, t: QualityThresholds) -> CheckResult:
    name = "fraîcheur du flux GBFS"
    lag = conn.execute(
        """
        SELECT max(started_at_utc - feed_last_updated_utc) FROM collection_runs
        WHERE status = 'success' AND started_at_utc >= ? AND feed_last_updated_utc IS NOT NULL
        """,
        [since],
    ).fetchone()[0]
    if lag is None:
        return _not_evaluable(name, "aucune collecte réussie dans la fenêtre")
    if lag > t.feed_lag_error:
        severity: Severity = "error"
    elif lag > t.feed_lag_warn:
        severity = "warning"
    else:
        severity = "ok"
    return CheckResult(
        name,
        severity,
        f"flux publié au plus {_fmt_td(lag)} avant sa lecture",
        lag.total_seconds(),
    )


# ------------------------------------------------------------ météo
def _check_weather_age(conn, now, t: QualityThresholds) -> CheckResult:
    name = "fraîcheur de la météo"
    last = conn.execute("SELECT max(fetched_at_utc) FROM weather_hourly").fetchone()[0]
    if last is None:
        return _not_evaluable(name, "aucune donnée météo")
    age = now - last
    if age.total_seconds() < 0:
        # Copie ou extrait figé : ``now`` est la dernière collecte, la météo a été lue ensuite.
        return CheckResult(name, "ok", "récupérée après la dernière collecte", 0.0)
    if age > t.weather_age_error:
        severity: Severity = "error"
    elif age > t.weather_age_warn:
        severity = "warning"
    else:
        severity = "ok"
    return CheckResult(
        name, severity, f"dernière récupération il y a {_fmt_td(age)}", age.total_seconds()
    )


def _check_weather_coverage(conn, since, now, t: QualityThresholds) -> CheckResult:
    name = "couverture météo"
    if conn.execute("SELECT count(*) FROM weather_hourly").fetchone()[0] == 0:
        return _not_evaluable(name, "aucune donnée météo")
    expected, missing = conn.execute(
        """
        WITH hours AS (
            SELECT unnest(generate_series(date_trunc('hour', ?::TIMESTAMP) + INTERVAL 1 HOUR,
                                          date_trunc('hour', ?::TIMESTAMP) - INTERVAL 1 HOUR,
                                          INTERVAL 1 HOUR)) AS h
        )
        SELECT count(*), count(*) FILTER (WHERE h NOT IN (SELECT time_utc FROM weather_hourly))
        FROM hours
        """,
        [since, now],
    ).fetchone()
    if expected == 0:
        return _not_evaluable(name, "fenêtre trop courte")
    severity: Severity = (
        "error"
        if missing >= t.weather_missing_error_h
        else "warning"
        if missing >= t.weather_missing_warn_h
        else "ok"
    )
    return CheckResult(
        name, severity, f"{missing} heure(s) manquante(s) sur {expected} heures complètes", missing
    )


def _check_weather_bounds(conn, since) -> CheckResult:
    name = "bornes météo"
    total, out_of_range, nulls = conn.execute(
        """
        SELECT count(*),
               count(*) FILTER (WHERE temperature_2m NOT BETWEEN -40 AND 50
                                   OR precipitation < 0 OR wind_speed_10m < 0
                                   OR cloud_cover NOT BETWEEN 0 AND 100),
               count(*) FILTER (WHERE temperature_2m IS NULL OR precipitation IS NULL
                                   OR wind_speed_10m IS NULL OR cloud_cover IS NULL)
        FROM weather_hourly WHERE time_utc >= ?
        """,
        [since],
    ).fetchone()
    if total == 0:
        return _not_evaluable(name, "aucune heure de météo dans la fenêtre")
    if out_of_range:
        return CheckResult(
            name, "error", f"{out_of_range} heure(s) hors bornes physiques", out_of_range
        )
    if nulls:
        return CheckResult(name, "warning", f"{nulls} heure(s) avec valeur manquante", nulls)
    return CheckResult(name, "ok", f"{total} heures dans les bornes physiques", 0)


# ------------------------------------------------------------ ensemble
def _stale_station_info(conn, now, t: QualityThresholds) -> list[str]:
    n = conn.execute(
        """
        WITH last AS (
            SELECT station_id, arg_max(last_reported_utc, feed_last_updated_utc) AS reported
            FROM station_status
            WHERE feed_last_updated_utc = (SELECT max(feed_last_updated_utc) FROM station_status)
            GROUP BY ALL
        )
        SELECT count(*) FROM last WHERE reported < ?
        """,
        [now - t.stale_station_info_after],
    ).fetchone()[0]
    if not n:
        return []
    return [
        f"{n} station(s) n'ont rien remonté depuis plus de "
        f"{_fmt_td(t.stale_station_info_after)} (comportement connu du flux, pas une erreur)"
    ]


def run_checks(
    conn: duckdb.DuckDBPyConnection,
    now: datetime,
    window: timedelta = timedelta(hours=24),
    thresholds: QualityThresholds | None = None,
) -> QualityReport:
    """Lance les 10 contrôles sur ``[now - window, now]``.

    ``now`` est une date UTC **sans fuseau**, comme les dates stockées en base.
    """
    t = thresholds or QualityThresholds()
    since = now - window
    checks = [
        _check_bounds(conn, since),
        _check_capacity(conn, since, t),
        _check_station_count(conn, since, t),
        _check_missing_stations(conn, since, t),
        _check_rejected(conn, since, t),
        _check_feed_lag(conn, since, t),
        _check_frozen(conn, since, t),
        _check_weather_age(conn, now, t),
        _check_weather_coverage(conn, since, now, t),
        _check_weather_bounds(conn, since),
    ]
    return QualityReport(now, window, checks, _stale_station_info(conn, now, t))


def _verdict(report: QualityReport) -> str:
    ok, warn, err = (report.count(s) for s in ("ok", "warning", "error"))
    return f"{ok}/{len(report.checks)} contrôles OK, {warn} avertissement(s), {err} erreur(s)"


def format_quality_report(report: QualityReport) -> str:
    hours = report.window.total_seconds() / 3600
    lines = [f"Qualité des données sur les {hours:.0f} dernières heures :"]
    lines += [f"[{LABELS[c.severity]}] {c.name} : {c.message}" for c in report.checks]
    lines += [f"Info : {line}" for line in report.info]
    lines.append(f"Bilan : {_verdict(report)}")
    return "\n".join(lines)


def format_summary_section(report: QualityReport, max_lines: int = 10) -> str:
    """Version compacte pour le résumé quotidien : seulement ce qui n'est pas OK."""
    lines = [f"Qualité des données : {_verdict(report)}"]
    problems = [c for c in report.checks if c.severity != "ok"]
    problems.sort(key=lambda c: -_RANK[c.severity])
    for c in problems[:max_lines]:
        message = c.message if len(c.message) <= 160 else c.message[:157] + "..."
        lines.append(f"  [{LABELS[c.severity]}] {c.name} : {message}")
    return "\n".join(lines)
