"""Modèle de prévision à +1 h (gradient boosting), comparé aux baselines.

Dépendance optionnelle : ``pip install -e ".[ml]"`` (scikit-learn). Le reste du
pipeline n'en a pas besoin : l'import est fait à l'appel.

Même jeu, même coupure temporelle et mêmes métriques que les baselines
(``velov_pipeline.forecast``). Modèle : ``HistGradientBoostingRegressor`` avec ses
paramètres par défaut et une graine fixe, sans réglage d'hyperparamètres.

Variables, toutes connues à l'instant de la prévision :
  * vélos et places disponibles maintenant ;
  * heure locale de la cible (sinus et cosinus), jour de la semaine, week-end ;
  * température et pluie de l'heure (NaN si absentes, géré nativement) ;
  * moyenne de la station et moyenne station x heure, calculées sur
    l'apprentissage seulement.
La station n'est pas passée comme variable catégorielle : le modèle accepte au plus
255 catégories et il y a plus de 450 stations. Les deux moyennes la remplacent.
Limite : pour les lignes d'apprentissage, ces moyennes incluent leur propre cible,
ce qui peut rendre le modèle trop confiant envers elles quand l'historique est court.
"""

from dataclasses import dataclass, replace
from datetime import datetime

import duckdb
import numpy as np

from velov_pipeline.forecast import (
    DEFAULT_HORIZON_MIN,
    DEFAULT_SLOT_MIN,
    DEFAULT_TEST_SHARE,
    INSTALL_HINT,
    SPLIT_CTE,
    BaselineReport,
    BaselineScore,
    ModelUnavailable,
    dataset_cte,
    evaluate_baselines,
)
from velov_pipeline.storage.exclusions import excluded_station_ids

MODEL_NAME = "gradient boosting"
RANDOM_STATE = 0

FEATURES = [
    "bikes_now",
    "docks_now",
    "target_hour_sin",
    "target_hour_cos",
    "iso_dow",
    "target_is_weekend",
    "temperature_2m",
    "precipitation",
    "station_mean",
    "station_hour_mean",
]

_NAN = "'NaN'::DOUBLE"
_FEATURES_SQL = f"""
    SELECT
        s.is_train,
        s.target_utc,
        s.origin_utc,
        s.bikes_now::DOUBLE AS bikes_now,
        s.docks_now::DOUBLE AS docks_now,
        sin(2 * pi() * s.target_hour_local / 24) AS target_hour_sin,
        cos(2 * pi() * s.target_hour_local / 24) AS target_hour_cos,
        s.iso_dow::DOUBLE AS iso_dow,
        s.target_is_weekend::DOUBLE AS target_is_weekend,
        coalesce(s.temperature_2m, {_NAN}) AS temperature_2m,
        coalesce(s.precipitation, {_NAN}) AS precipitation,
        coalesce(st.m, {_NAN}) AS station_mean,
        coalesce(sh.m, {_NAN}) AS station_hour_mean,
        s.bikes_target::DOUBLE AS bikes_target
    FROM split AS s
    LEFT JOIN station_hour AS sh USING (station_id, target_is_weekend, target_hour_local)
    LEFT JOIN station AS st USING (station_id)
    WHERE s.is_train OR s.is_test
    ORDER BY s.station_id, s.origin_utc
"""


@dataclass(frozen=True)
class ModelData:
    x_train: np.ndarray
    y_train: np.ndarray
    x_test: np.ndarray
    y_test: np.ndarray
    train_target_max_utc: datetime | None
    test_origin_min_utc: datetime | None


@dataclass(frozen=True)
class ModelReport:
    report: BaselineReport  # baselines + ligne du modèle dans ``scores``
    model_trained: bool


def load_model_data(
    conn: duckdb.DuckDBPyConnection,
    cutoff: datetime,
    horizon_min: int = DEFAULT_HORIZON_MIN,
    slot_min: int = DEFAULT_SLOT_MIN,
) -> ModelData:
    """Matrices d'apprentissage et de test, coupées à ``cutoff`` comme les baselines."""
    sql = f"WITH {dataset_cte(horizon_min, slot_min)}, {SPLIT_CTE} {_FEATURES_SQL}"
    params = {"excluded": excluded_station_ids(conn), "cutoff": cutoff}
    cols = conn.execute(sql, params).fetchnumpy()

    is_train = np.asarray(cols["is_train"], dtype=bool)
    x = np.column_stack([np.asarray(cols[f], dtype=float) for f in FEATURES])
    y = np.asarray(cols["bikes_target"], dtype=float)
    targets = np.asarray(cols["target_utc"])
    origins = np.asarray(cols["origin_utc"])
    return ModelData(
        x_train=x[is_train],
        y_train=y[is_train],
        x_test=x[~is_train],
        y_test=y[~is_train],
        train_target_max_utc=_to_datetime(targets[is_train].max()) if is_train.any() else None,
        test_origin_min_utc=_to_datetime(origins[~is_train].min()) if (~is_train).any() else None,
    )


def _to_datetime(value: np.datetime64) -> datetime:
    return value.astype("datetime64[us]").astype(datetime)


def _regressor(random_state: int):
    try:
        from sklearn.ensemble import HistGradientBoostingRegressor
    except ImportError as exc:
        raise ModelUnavailable(INSTALL_HINT) from exc
    return HistGradientBoostingRegressor(random_state=random_state)


def evaluate_model(
    conn: duckdb.DuckDBPyConnection,
    horizon_min: int = DEFAULT_HORIZON_MIN,
    slot_min: int = DEFAULT_SLOT_MIN,
    test_share: float = DEFAULT_TEST_SHARE,
    random_state: int = RANDOM_STATE,
) -> ModelReport:
    """Entraîne le modèle sur l'apprentissage et l'évalue sur le test, à côté des baselines."""
    regressor = _regressor(random_state)  # échoue tôt si scikit-learn manque
    baselines = evaluate_baselines(conn, horizon_min, slot_min, test_share)
    if baselines.cutoff_utc is None or baselines.n_train == 0 or baselines.n_test == 0:
        return ModelReport(baselines, model_trained=False)

    data = load_model_data(conn, baselines.cutoff_utc, horizon_min, slot_min)
    # Une variable entièrement vide sur l'apprentissage (ex. météo jamais collectée)
    # n'apporte rien et fait échouer le découpage en classes de scikit-learn.
    used = ~np.isnan(data.x_train).all(axis=0)
    regressor.fit(data.x_train[:, used], data.y_train)
    error = regressor.predict(data.x_test[:, used]) - data.y_test
    score = BaselineScore(
        MODEL_NAME,
        mae=float(np.mean(np.abs(error))),
        rmse=float(np.sqrt(np.mean(error**2))),
    )
    return ModelReport(replace(baselines, scores=[*baselines.scores, score]), model_trained=True)
