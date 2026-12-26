"""Démo publique : mêmes écrans que le dashboard, mais données figées et rien de local."""

import tempfile
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
import streamlit as st  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

from tests.dashboard_fixtures import build_db  # noqa: E402
from velov_pipeline.config import get_settings  # noqa: E402
from velov_pipeline.demo_extract import EXTRACT_DIR, MAX_EXTRACT_BYTES, extract_size  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "demo" / "streamlit_app.py"
LOCAL_APP = ROOT / "src" / "velov_pipeline" / "dashboard" / "app.py"


@pytest.fixture
def clean_env(tmp_path, monkeypatch):
    """Isole les réglages : le point d'entrée écrit dans os.environ et dans Streamlit."""
    monkeypatch.setenv("VELOV_DEMO_MODE", "0")  # restauré par monkeypatch après le test
    monkeypatch.setenv("VELOV_ANALYSIS_DB_PATH", str(tmp_path / "absent.duckdb"))
    monkeypatch.setenv("VELOV_ANALYSIS_SOURCE_DB", str(tmp_path / "source.duckdb"))
    details = st.get_option("client.showErrorDetails")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()
    st.set_option("client.showErrorDetails", details)


@pytest.fixture
def demo(tmp_path, clean_env):
    clean_env.setenv("VELOV_ANALYSIS_DB_PATH", str(build_db(tmp_path / "demo.duckdb")))
    return AppTest.from_file(str(DEMO), default_timeout=30)


def visible_text(at: AppTest) -> str:
    """Tout le texte affiché, barre latérale comprise."""
    kinds = ("title", "header", "caption", "markdown", "info", "warning", "error", "success")
    return "\n".join(str(e.value) for kind in kinds for e in at.get(kind))


def test_demo_banner_gives_the_frozen_period(demo):
    at = demo.run()
    assert not at.exception
    banner = [i.value for i in at.info if "données figées" in i.value]
    assert len(banner) == 1
    assert "du 30/11/2026 09:00 au 30/11/2026 09:25" in banner[0]
    assert len(at.tabs) == 5


def test_demo_has_no_refresh_button_nor_local_path(demo, tmp_path):
    at = demo.run()
    assert len(at.button) == 0
    text = visible_text(at)
    for forbidden in ("Rafraîchir", "Copie d'analyse", ".duckdb", str(tmp_path), str(ROOT)):
        assert forbidden not in text


def test_demo_keeps_the_attributions(demo):
    text = visible_text(demo.run())
    assert "Métropole de Lyon / JCDecaux" in text
    assert "Open-Meteo" in text


def test_demo_interactions(demo):
    at = demo.run()
    at.radio(key="crit_day").set_value("weekend").run()
    at.selectbox[0].set_value("B").run()
    at.radio(key="rank_by").set_value("pleine").run()
    assert not at.exception
    assert any("données figées" in i.value for i in at.info)


def test_demo_without_data_shows_a_neutral_message(clean_env, tmp_path):
    at = AppTest.from_file(str(DEMO), default_timeout=30).run()
    assert not at.exception
    assert [e.value for e in at.error] == ["Les données de démonstration sont indisponibles."]
    assert "velov-snapshot" not in visible_text(at)
    assert str(tmp_path) not in visible_text(at)


def test_local_dashboard_is_not_in_demo_mode_by_default(clean_env, tmp_path):
    clean_env.delenv("VELOV_DEMO_MODE")
    clean_env.setenv("VELOV_ANALYSIS_DB_PATH", str(build_db(tmp_path / "local.duckdb")))
    at = AppTest.from_file(str(LOCAL_APP), default_timeout=30).run()
    assert [b.label for b in at.button] == ["Rafraîchir les données"]
    assert "Copie d'analyse" in visible_text(at)
    assert "données figées" not in visible_text(at)


def test_versioned_extract_stays_small():
    assert len(list(EXTRACT_DIR.glob("*.parquet"))) == 4
    assert extract_size(EXTRACT_DIR) <= MAX_EXTRACT_BYTES


def test_demo_rebuilds_the_database_from_the_versioned_extract(clean_env, tmp_path):
    clean_env.delenv("VELOV_ANALYSIS_DB_PATH")
    clean_env.setattr(tempfile, "tempdir", str(tmp_path))  # base créée dans le dossier du test
    st.cache_resource.clear()
    at = AppTest.from_file(str(DEMO), default_timeout=60).run()
    st.cache_resource.clear()
    assert not at.exception
    assert not at.error
    assert any("données figées du" in i.value for i in at.info)
    assert len(list(tmp_path.glob("velov-demo-*/velov_demo.duckdb"))) == 1
