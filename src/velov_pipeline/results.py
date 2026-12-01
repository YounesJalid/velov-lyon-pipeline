"""Chiffres de la section « Résultats » du README, régénérés depuis la base.

Lecture seule. La sortie ne dépend que des données (pas de l'heure d'exécution) :
deux exécutions sur la même base donnent le même texte. Rien n'est écrit dans le
README : la sortie est à relire puis à recopier à la main.

Les trous sont mesurés sur les relevés réellement présents (``station_status``),
pas sur le journal des exécutions : c'est ce qui manque vraiment pour l'analyse.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import duckdb

from velov_pipeline.forecast import MIN_CONCLUSIVE_DAYS, BaselineReport

DEFAULT_GAP_MIN = 15


@dataclass(frozen=True)
class Gap:
    start_utc: datetime  # dernier relevé avant le trou
    end_utc: datetime  # premier relevé après le trou

    @property
    def duration(self) -> timedelta:
        return self.end_utc - self.start_utc


@dataclass(frozen=True)
class DataVolume:
    first_utc: datetime | None
    last_utc: datetime | None
    n_snapshots: int  # versions distinctes du flux
    n_rows: int  # lignes station x relevé
    n_stations: int
    n_days: int  # jours (heure de Paris) avec au moins un relevé
    gaps: list[Gap] = field(default_factory=list)

    @property
    def span_days(self) -> float:
        if self.first_utc is None or self.last_utc is None:
            return 0.0
        return (self.last_utc - self.first_utc).total_seconds() / 86400

    @property
    def gap_total(self) -> timedelta:
        return sum((g.duration for g in self.gaps), timedelta())


@dataclass(frozen=True)
class Results:
    volume: DataVolume
    forecast: BaselineReport | None
    model_requested: bool = False

    @property
    def conclusive(self) -> bool:
        return self.volume.span_days >= MIN_CONCLUSIVE_DAYS


def data_volume(conn: duckdb.DuckDBPyConnection, gap_min: int = DEFAULT_GAP_MIN) -> DataVolume:
    first, last, n_snapshots, n_rows, n_stations, n_days = conn.execute(
        """
        SELECT
            min(feed_last_updated_utc),
            max(feed_last_updated_utc),
            count(DISTINCT feed_last_updated_utc),
            count(*),
            count(DISTINCT station_id),
            count(DISTINCT ((feed_last_updated_utc AT TIME ZONE 'UTC')
                            AT TIME ZONE 'Europe/Paris')::DATE)
        FROM station_status
        """
    ).fetchone()
    gap_rows = conn.execute(
        """
        WITH snaps AS (SELECT DISTINCT feed_last_updated_utc AS t FROM station_status),
        ordered AS (SELECT lag(t) OVER (ORDER BY t) AS prev, t FROM snaps)
        SELECT prev, t FROM ordered
        WHERE t - prev > to_minutes(?::BIGINT)
        ORDER BY prev
        """,
        [int(gap_min)],
    ).fetchall()
    return DataVolume(
        first_utc=first,
        last_utc=last,
        n_snapshots=n_snapshots,
        n_rows=n_rows,
        n_stations=n_stations,
        n_days=n_days,
        gaps=[Gap(a, b) for a, b in gap_rows],
    )


def _fmt_duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d}" if hours else f"{minutes} min"


def _fmt_num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def to_markdown(results: Results, gap_min: int = DEFAULT_GAP_MIN) -> str:
    v = results.volume
    lines: list[str] = []
    if not results.conclusive:
        lines += [
            f"> **Démo technique, non concluante** : {v.span_days:.1f} jour(s) de données "
            f"(moins de {MIN_CONCLUSIVE_DAYS}).",
            "",
        ]
    if v.first_utc is None:
        lines.append("Aucun relevé dans la base.")
        return "\n".join(lines)

    lines += [
        "### Données",
        "",
        "| Indicateur | Valeur |",
        "|---|---|",
        f"| Période | {v.first_utc:%Y-%m-%d %H:%M} -> {v.last_utc:%Y-%m-%d %H:%M} UTC "
        f"({v.span_days:.1f} jours) |",
        f"| Jours avec données (heure de Paris) | {v.n_days} |",
        f"| Relevés (versions du flux) | {v.n_snapshots} |",
        f"| Lignes station x relevé | {v.n_rows} |",
        f"| Stations | {v.n_stations} |",
        f"| Trous de collecte (> {gap_min} min) | {len(v.gaps)}, "
        f"{_fmt_duration(v.gap_total)} au total |",
    ]
    if v.gaps:
        lines += [
            "",
            "### Trous de collecte",
            "",
            "| Début (UTC) | Fin (UTC) | Durée |",
            "|---|---|---|",
        ]
        lines += [
            f"| {g.start_utc:%Y-%m-%d %H:%M} | {g.end_utc:%Y-%m-%d %H:%M} | "
            f"{_fmt_duration(g.duration)} |"
            for g in v.gaps
        ]

    if results.forecast is not None:
        lines += ["", forecast_markdown(results.forecast)]
    return "\n".join(lines)


def forecast_markdown(f: BaselineReport) -> str:
    """Section « Prévision » : coupure, volumes et tableau MAE/RMSE."""
    lines = [f"### Prévision à +{f.horizon_min} min", ""]
    if f.cutoff_utc is None or f.n_test == 0:
        lines.append("Pas assez de données pour évaluer une prévision.")
        return "\n".join(lines)
    lines += [
        f"Coupure {f.cutoff_utc:%Y-%m-%d %H:%M} UTC : apprentissage {f.n_train} lignes, "
        f"test {f.n_test} lignes, {f.n_stations} stations.",
        "",
        "| Méthode | MAE (vélos) | RMSE (vélos) |",
        "|---|---|---|",
    ]
    lines += [f"| {s.name} | {_fmt_num(s.mae)} | {_fmt_num(s.rmse)} |" for s in f.scores]
    if f.profile_coverage is not None:
        lines += [
            "",
            f"Moyenne station x heure disponible pour {f.profile_coverage:.0%} du test.",
        ]
    return "\n".join(lines)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def to_json(results: Results) -> dict:
    v = results.volume
    payload: dict = {
        "conclusive": results.conclusive,
        "data": {
            "first_utc": _iso(v.first_utc),
            "last_utc": _iso(v.last_utc),
            "span_days": round(v.span_days, 2),
            "n_days": v.n_days,
            "n_snapshots": v.n_snapshots,
            "n_rows": v.n_rows,
            "n_stations": v.n_stations,
            "gap_total_min": round(v.gap_total.total_seconds() / 60, 1),
            "gaps": [
                {
                    "start_utc": _iso(g.start_utc),
                    "end_utc": _iso(g.end_utc),
                    "minutes": round(g.duration.total_seconds() / 60, 1),
                }
                for g in v.gaps
            ],
        },
        "forecast": None,
    }
    f = results.forecast
    if f is not None:
        payload["forecast"] = {
            "horizon_min": f.horizon_min,
            "cutoff_utc": _iso(f.cutoff_utc),
            "n_train": f.n_train,
            "n_test": f.n_test,
            "n_stations": f.n_stations,
            "profile_coverage": f.profile_coverage,
            "scores": [{"name": s.name, "mae": s.mae, "rmse": s.rmse} for s in f.scores],
        }
    return payload
