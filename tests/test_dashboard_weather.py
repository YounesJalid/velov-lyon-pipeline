"""Onglet « Météo & collecte » : requêtes (sans navigateur) et rendu Streamlit."""

from datetime import timedelta
from pathlib import Path

import duckdb
import pytest

from tests.dashboard_fixtures import T0, build_db
from velov_pipeline.config import get_settings
from velov_pipeline.dashboard.data import MIN_WEATHER_HOURS, DashboardData

APP = Path(__file__).resolve().parents[1] / "src" / "velov_pipeline" / "dashboard" / "app.py"
HOUR = timedelta(hours=1)


def add_hours(path: Path, temps_by_hour: dict[int, tuple[float, float]]) -> None:
    """Ajoute, pour chaque heure (décalage depuis T0), un relevé de A et B et la météo.

    A : 4 vélos / 6 places (40 %), B : 0 vélo / 10 places (vide, 0 %).
    """
    with duckdb.connect(str(path)) as conn:
        for offset, (temp, rain) in temps_by_hour.items():
            hour = T0 + offset * HOUR
            at = hour + timedelta(minutes=30)
            for sid, bikes, docks in (("A", 4, 6), ("B", 0, 10)):
                conn.execute(
                    "INSERT INTO station_status VALUES "
                    "(?, ?, ?, 0, ?, 0, ?, 0, TRUE, TRUE, TRUE, ?, ?)",
                    [sid, at, bikes, bikes, docks, at, at],
                )
            conn.execute(
                "INSERT INTO weather_hourly VALUES (?, ?, ?, 5, 3, 50, 45.76, 4.83, ?)",
                [hour, temp, rain, at],
            )
            conn.execute(
                "INSERT INTO collection_runs (started_at_utc, finished_at_utc, status, "
                "feed_last_updated_utc, stations_received, status_rows_inserted, "
                "stations_rejected) VALUES (?, ?, 'success', ?, 4, 4, 0)",
                [at, at, at],
            )
        conn.execute(
            "INSERT INTO collection_runs (started_at_utc, finished_at_utc, status, error_message) "
            "VALUES (?, ?, 'error', 'HTTP 401')",
            [T0 + timedelta(minutes=50), T0 + timedelta(minutes=50)],
        )


@pytest.fixture
def weather_db(tmp_path):
    path = build_db(tmp_path / "w.duckdb")
    # Heures 1 à 4 à 5 °C sans pluie, heures 5 à 7 à 11 °C avec pluie, heure 8 à 21 °C.
    hours = {h: (5.0, 0.0) for h in range(1, 5)}
    hours |= {h: (11.0, 1.2) for h in range(5, 8)}
    hours[8] = (21.0, 0.0)
    add_hours(path, hours)
    return path


def test_weather_by_temperature_bins_and_sample_size(weather_db):
    with duckdb.connect(str(weather_db), read_only=True) as conn:
        df = DashboardData(conn).weather_by_temperature()
    assert list(df["label"]) == ["4 à 6 °C", "10 à 12 °C", "20 à 22 °C"]
    assert list(df["n_hours"]) == [4, 3, 1]
    assert list(df["enough"]) == [True, True, False]
    # Une station à 40 % et une vide à 0 % : moyenne 20 %, moitié des relevés vides.
    assert df["avg_fill_rate"].tolist() == pytest.approx([0.2, 0.2, 0.2])
    assert df["share_empty"].tolist() == pytest.approx([0.5, 0.5, 0.5])


def test_weather_by_rain(weather_db):
    with duckdb.connect(str(weather_db), read_only=True) as conn:
        df = DashboardData(conn).weather_by_rain()
    assert dict(zip(df["label"], df["n_hours"], strict=True)) == {"Sans pluie": 5, "Pluie": 3}
    assert df["enough"].all()


def test_weather_period_and_runs_per_day(weather_db):
    with duckdb.connect(str(weather_db), read_only=True) as conn:
        data = DashboardData(conn)
        start, end, n_hours = data.weather_period()
        runs = data.runs_per_day()
        report = data.quality()
    assert (start, end, n_hours) == (T0 + HOUR, T0 + 8 * HOUR, 8)
    assert runs[["successes", "errors"]].values.tolist() == [[8, 1]]
    assert report is not None and len(report.checks) == 10
    assert report.now == T0 + 8 * HOUR + timedelta(minutes=30)


def test_no_weather_and_no_runs_is_empty_not_an_error(tmp_path):
    with duckdb.connect(str(build_db(tmp_path / "e.duckdb")), read_only=True) as conn:
        data = DashboardData(conn)
        assert data.weather_by_temperature().empty
        assert data.weather_by_rain().empty
        assert data.weather_period()[0] is None
        assert data.runs_per_day().empty
        assert data.quality() is None


def test_min_sample_constant_is_sane():
    assert MIN_WEATHER_HOURS >= 2


# ------------------------------------------------------------------ rendu Streamlit
streamlit = pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402


def run_app(db: Path, monkeypatch, tmp_path):
    monkeypatch.setenv("VELOV_ANALYSIS_DB_PATH", str(db))
    monkeypatch.setenv("VELOV_ANALYSIS_SOURCE_DB", str(tmp_path / "absent.duckdb"))
    get_settings.cache_clear()
    try:
        return AppTest.from_file(str(APP), default_timeout=30).run()
    finally:
        get_settings.cache_clear()


def texts(at) -> str:
    parts = [
        e.value for kind in ("caption", "info", "warning", "markdown") for e in getattr(at, kind)
    ]
    return "\n".join(str(p) for p in parts)


def test_tab_renders_with_weather(weather_db, monkeypatch, tmp_path):
    at = run_app(weather_db, monkeypatch, tmp_path)
    assert not at.exception
    assert len(at.tabs) == 5
    out = texts(at)
    assert "Corrélation n'est pas causalité" in out
    assert "sur 8 heures observées" in out
    assert "Échantillon insuffisant, non affiché : 20 à 22 °C (1 h)" in out
    assert "Contrôles de qualité" in out


def test_tab_renders_without_weather(tmp_path, monkeypatch):
    at = run_app(build_db(tmp_path / "e.duckdb"), monkeypatch, tmp_path)
    assert not at.exception
    out = texts(at)
    assert "Pas encore de relevés couverts par la météo" in out
    assert "Aucune collecte enregistrée" in out
