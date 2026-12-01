"""Prévision du nombre de vélos à +1 h : jeu d'apprentissage, découpage temporel, baselines.

Tout est calculé en SQL dans DuckDB, en lecture seule, sans dépendance de plus.

Construction du jeu :
  * les relevés sont regroupés par créneau de ``slot_min`` minutes (15 par défaut) ;
    on garde le dernier relevé du créneau, étiqueté par la fin du créneau
    (``origin_utc``) : c'est l'instant où la valeur est connue ;
  * la cible est le nombre de vélos du créneau ``horizon_min`` plus tard
    (``target_utc = origin_utc + horizon``). Si ce créneau n'a pas été observé
    (trou de collecte), la ligne n'existe pas : rien n'est interpolé ;
  * la station doit être en service aux deux instants ; les stations écartées
    des analyses (ateliers, figées, jamais en service) sont exclues ;
  * météo : l'heure du relevé d'origine. Pour les heures passées, ce sont des
    sorties de modèle Open-Meteo, proches de ce qu'une prévision aurait donné.

Découpage temporel sans fuite : une date de coupure ``cutoff`` sépare
  * l'apprentissage : lignes dont la **cible** est connue au plus tard à ``cutoff`` ;
  * le test : lignes dont l'**origine** est postérieure à ``cutoff``.
Aucune valeur observée après la coupure ne sert à l'apprentissage.

Baselines comparées sur le test :
  * persistance : dans une heure, autant de vélos que maintenant ;
  * moyenne station x heure : moyenne de la cible sur l'apprentissage, par station,
    heure locale de la cible et semaine/week-end ; à défaut, moyenne de la station ;
    à défaut, persistance.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

import duckdb

from velov_pipeline.storage.exclusions import excluded_station_ids

DEFAULT_HORIZON_MIN = 60
DEFAULT_SLOT_MIN = 15
DEFAULT_TEST_SHARE = 0.2
# En dessous, les résultats sont une démonstration technique, pas une conclusion.
MIN_CONCLUSIVE_DAYS = 28
INSTALL_HINT = 'scikit-learn n\'est pas installé : pip install -e ".[ml]"'


class ModelUnavailable(RuntimeError):
    """Le modèle demande l'extra ``[ml]`` (scikit-learn), absent."""


def _local(ts: str) -> str:
    return f"(({ts} AT TIME ZONE 'UTC') AT TIME ZONE 'Europe/Paris')"


def _validate(horizon_min: int, slot_min: int) -> None:
    if slot_min <= 0 or 60 % slot_min != 0:
        raise ValueError("slot_min doit diviser 60 (5, 10, 15, 20, 30 ou 60)")
    if horizon_min <= 0 or horizon_min % slot_min != 0:
        raise ValueError("horizon_min doit être un multiple positif de slot_min")


def dataset_cte(horizon_min: int = DEFAULT_HORIZON_MIN, slot_min: int = DEFAULT_SLOT_MIN) -> str:
    """CTE SQL ``slots`` puis ``dataset`` (paramètre nommé ``$excluded``).

    Les entiers sont validés avant d'être insérés dans le texte SQL.
    """
    _validate(horizon_min, slot_min)
    horizon_min, slot_min = int(horizon_min), int(slot_min)
    return f"""
    slots AS (
        SELECT
            station_id,
            time_bucket(INTERVAL {slot_min} MINUTE, observed_at_utc)
                + INTERVAL {slot_min} MINUTE AS slot_end_utc,
            max(observed_at_utc) AS seen_at_utc,
            arg_max(num_bikes_available, observed_at_utc) AS bikes,
            arg_max(num_docks_available, observed_at_utc) AS docks,
            arg_max(in_service, observed_at_utc) AS in_service
        FROM v_station_fill
        WHERE station_id NOT IN (SELECT unnest($excluded::VARCHAR[]))
        GROUP BY station_id, slot_end_utc
    ),
    dataset AS (
        SELECT
            o.station_id,
            o.slot_end_utc AS origin_utc,
            t.slot_end_utc AS target_utc,
            hour({_local("o.seen_at_utc")}) AS hour_local,
            isodow({_local("o.seen_at_utc")}) AS iso_dow,
            hour({_local("t.seen_at_utc")}) AS target_hour_local,
            isodow({_local("t.seen_at_utc")}) >= 6 AS target_is_weekend,
            o.bikes AS bikes_now,
            o.docks AS docks_now,
            w.temperature_2m,
            w.precipitation,
            t.bikes AS bikes_target
        FROM slots AS o
        JOIN slots AS t
            ON t.station_id = o.station_id
           AND t.slot_end_utc = o.slot_end_utc + INTERVAL {horizon_min} MINUTE
        LEFT JOIN weather_hourly AS w
            ON w.time_utc = date_trunc('hour', o.seen_at_utc)
        WHERE o.in_service AND t.in_service
    )"""


# Suite de ``dataset_cte`` (paramètre nommé ``$cutoff``) : découpage temporel, puis
# moyennes calculées sur l'apprentissage seulement (baseline et variables du modèle).
SPLIT_CTE = """
    split AS (
        SELECT *, target_utc <= $cutoff AS is_train, origin_utc > $cutoff AS is_test
        FROM dataset
    ),
    station_hour AS (
        SELECT station_id, target_is_weekend, target_hour_local, avg(bikes_target) AS m
        FROM split WHERE is_train
        GROUP BY ALL
    ),
    station AS (
        SELECT station_id, avg(bikes_target) AS m
        FROM split WHERE is_train
        GROUP BY ALL
    )"""


def dataset_bounds(
    conn: duckdb.DuckDBPyConnection, cte: str, params: dict
) -> tuple[datetime | None, datetime | None, int]:
    """Première et dernière origine du jeu, nombre de stations."""
    return conn.execute(
        f"WITH {cte} SELECT min(origin_utc), max(origin_utc), count(DISTINCT station_id) "
        "FROM dataset",
        params,
    ).fetchone()


def fetch_dataset(
    conn: duckdb.DuckDBPyConnection,
    horizon_min: int = DEFAULT_HORIZON_MIN,
    slot_min: int = DEFAULT_SLOT_MIN,
) -> list[tuple]:
    """Toutes les lignes du jeu (à réserver aux petites bases : tests, inspection)."""
    sql = f"WITH {dataset_cte(horizon_min, slot_min)} SELECT * FROM dataset ORDER BY ALL"
    return conn.execute(sql, {"excluded": excluded_station_ids(conn)}).fetchall()


def temporal_cutoff(
    first_origin: datetime, last_origin: datetime, test_share: float, slot_min: int
) -> datetime:
    """Coupure placée à ``1 - test_share`` de la période, arrondie au créneau inférieur."""
    if not 0 < test_share < 1:
        raise ValueError("test_share doit être strictement entre 0 et 1")
    raw = first_origin + (last_origin - first_origin) * (1 - test_share)
    floored = raw.replace(second=0, microsecond=0)
    return floored - timedelta(minutes=floored.minute % slot_min)


@dataclass(frozen=True)
class BaselineScore:
    name: str
    mae: float | None
    rmse: float | None


@dataclass(frozen=True)
class BaselineReport:
    horizon_min: int
    slot_min: int
    first_origin_utc: datetime | None
    last_origin_utc: datetime | None
    cutoff_utc: datetime | None
    n_train: int
    n_test: int
    n_stations: int
    profile_coverage: float | None  # part du test où la moyenne station x heure existe
    scores: list[BaselineScore] = field(default_factory=list)

    @property
    def span_days(self) -> float:
        if self.first_origin_utc is None or self.last_origin_utc is None:
            return 0.0
        return (self.last_origin_utc - self.first_origin_utc).total_seconds() / 86400

    @property
    def conclusive(self) -> bool:
        return self.n_test > 0 and self.span_days >= MIN_CONCLUSIVE_DAYS


def evaluate_baselines(
    conn: duckdb.DuckDBPyConnection,
    horizon_min: int = DEFAULT_HORIZON_MIN,
    slot_min: int = DEFAULT_SLOT_MIN,
    test_share: float = DEFAULT_TEST_SHARE,
) -> BaselineReport:
    """Construit le jeu, coupe dans le temps et évalue les deux baselines sur le test."""
    cte = dataset_cte(horizon_min, slot_min)
    params = {"excluded": excluded_station_ids(conn)}
    first, last, n_stations = dataset_bounds(conn, cte, params)
    empty = BaselineReport(horizon_min, slot_min, first, last, None, 0, 0, n_stations, None)
    if first is None or first == last:
        return empty

    cutoff = temporal_cutoff(first, last, test_share, slot_min)
    row = conn.execute(
        f"""
        WITH {cte},
        {SPLIT_CTE},
        test AS (
            SELECT
                s.bikes_target,
                s.bikes_now::DOUBLE AS pred_persistence,
                coalesce(sh.m, st.m, s.bikes_now) AS pred_station_hour,
                sh.m IS NOT NULL AS has_profile
            FROM split AS s
            LEFT JOIN station_hour AS sh
                USING (station_id, target_is_weekend, target_hour_local)
            LEFT JOIN station AS st USING (station_id)
            WHERE s.is_test
        )
        SELECT
            (SELECT count(*) FROM split WHERE is_train),
            count(*),
            avg(abs(pred_persistence - bikes_target)),
            sqrt(avg(pow(pred_persistence - bikes_target, 2))),
            avg(abs(pred_station_hour - bikes_target)),
            sqrt(avg(pow(pred_station_hour - bikes_target, 2))),
            avg(has_profile::DOUBLE)
        FROM test
        """,
        {**params, "cutoff": cutoff},
    ).fetchone()
    n_train, n_test, p_mae, p_rmse, sh_mae, sh_rmse, coverage = row
    return BaselineReport(
        horizon_min=horizon_min,
        slot_min=slot_min,
        first_origin_utc=first,
        last_origin_utc=last,
        cutoff_utc=cutoff,
        n_train=n_train,
        n_test=n_test,
        n_stations=n_stations,
        profile_coverage=coverage,
        scores=[
            BaselineScore("persistance", p_mae, p_rmse),
            BaselineScore("moyenne station x heure", sh_mae, sh_rmse),
        ],
    )


def evaluate_with_model(
    conn: duckdb.DuckDBPyConnection,
    horizon_min: int = DEFAULT_HORIZON_MIN,
    slot_min: int = DEFAULT_SLOT_MIN,
    test_share: float = DEFAULT_TEST_SHARE,
) -> BaselineReport:
    """Baselines + modèle. Import à l'appel : numpy et scikit-learn (extra ``[ml]``)
    ne sont requis que si on demande le modèle."""
    try:
        from velov_pipeline.forecast_model import evaluate_model
    except ImportError as exc:
        raise ModelUnavailable(INSTALL_HINT) from exc
    return evaluate_model(conn, horizon_min, slot_min, test_share).report


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def format_baseline_report(report: BaselineReport) -> str:
    lines = [f"Prévision à +{report.horizon_min} min (créneaux de {report.slot_min} min)"]
    if report.cutoff_utc is None:
        lines.append("Pas assez de données pour construire un jeu d'apprentissage.")
        return "\n".join(lines)
    lines += [
        f"Période : {report.first_origin_utc:%Y-%m-%d %H:%M} -> "
        f"{report.last_origin_utc:%Y-%m-%d %H:%M} UTC ({report.span_days:.1f} jours), "
        f"{report.n_stations} stations",
        f"Coupure : {report.cutoff_utc:%Y-%m-%d %H:%M} UTC "
        f"(apprentissage {report.n_train} lignes, test {report.n_test} lignes)",
        "",
        f"{'Méthode':<26}{'MAE':>8}{'RMSE':>8}",
    ]
    lines += [f"{s.name:<26}{_fmt(s.mae):>8}{_fmt(s.rmse):>8}" for s in report.scores]
    if report.profile_coverage is not None:
        lines.append(
            f"Moyenne station x heure disponible pour {report.profile_coverage:.0%} du test "
            "(sinon repli sur la moyenne de la station, puis la persistance)."
        )
    if not report.conclusive:
        lines += [
            "",
            f"Démo technique, non concluante : moins de {MIN_CONCLUSIVE_DAYS} jours de données.",
        ]
    return "\n".join(lines)
