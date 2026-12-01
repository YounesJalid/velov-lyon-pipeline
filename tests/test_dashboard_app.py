"""Exécute la vraie application Streamlit sans navigateur (streamlit.testing)."""

from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.dashboard_fixtures import build_db  # noqa: E402
from velov_pipeline.config import get_settings  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "src" / "velov_pipeline" / "dashboard" / "app.py"


@pytest.fixture
def app_with_db(tmp_path, monkeypatch):
    db = build_db(tmp_path / "analysis.duckdb")
    monkeypatch.setenv("VELOV_ANALYSIS_DB_PATH", str(db))
    monkeypatch.setenv("VELOV_ANALYSIS_SOURCE_DB", str(tmp_path / "absent.duckdb"))
    get_settings.cache_clear()
    yield AppTest.from_file(str(APP), default_timeout=30)
    get_settings.cache_clear()


def test_dashboard_renders_with_data(app_with_db):
    at = app_with_db.run()
    assert not at.exception

    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Stations suivies"] == "2"
    assert metrics["Vélos disponibles"] == "7"
    assert metrics["Stations vides"] == "0"
    assert len(at.tabs) == 5
    assert any("2 stations exclues" in c.value for c in at.caption)


def test_dashboard_interactions(app_with_db):
    at = app_with_db.run()
    at.radio(key="crit_day").set_value("weekend").run()
    assert not at.exception
    assert any("Aucun relevé en weekend" in i.value for i in at.info)

    at.selectbox[0].set_value("B").run()
    assert not at.exception
    at.radio(key="rank_by").set_value("pleine").run()
    assert not at.exception


def test_refresh_reports_missing_source(app_with_db):
    at = app_with_db.run()
    at.button[0].click().run()
    assert any("Copie impossible" in e.value for e in at.error)


def test_dashboard_without_database(tmp_path, monkeypatch):
    monkeypatch.setenv("VELOV_ANALYSIS_DB_PATH", str(tmp_path / "absent.duckdb"))
    get_settings.cache_clear()
    try:
        at = AppTest.from_file(str(APP), default_timeout=30).run()
    finally:
        get_settings.cache_clear()
    assert not at.exception
    assert any("Aucune copie d'analyse" in i.value for i in at.info)


def test_launcher_defaults_to_localhost_without_usage_stats():
    from velov_pipeline.dashboard.launch import build_argv

    argv = build_argv([])
    assert argv[argv.index("--server.address") + 1] == "localhost"
    assert argv[argv.index("--browser.gatherUsageStats") + 1] == "false"
    # Une option explicite de l'utilisateur n'est pas écrasée.
    custom = build_argv(["--server.address", "0.0.0.0"])
    assert custom.count("--server.address") == 1


def test_sidebar_shows_refresh_source(app_with_db):
    at = app_with_db.run()
    assert any(
        "Source du rafraîchissement" in c.value
        and "absent.duckdb" in c.value
        and "introuvable" in c.value
        for c in at.sidebar.caption
    )
