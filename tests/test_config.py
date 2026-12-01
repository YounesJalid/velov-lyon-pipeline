from pathlib import Path

import pytest
from pydantic import ValidationError

from velov_pipeline.config import DEFAULT_GBFS_URL, Settings


def make_settings(**overrides) -> Settings:
    # _env_file=None : le test ne doit pas dépendre d'un éventuel .env local.
    return Settings(_env_file=None, **overrides)


def test_defaults_point_to_official_gbfs_feed(monkeypatch):
    monkeypatch.delenv("VELOV_GBFS_URL", raising=False)
    settings = make_settings()
    assert str(settings.gbfs_url) == DEFAULT_GBFS_URL
    assert settings.user_agent.startswith("velov-lyon-pipeline/")
    assert settings.db_path.suffix == ".duckdb"


def test_environment_variables_override_defaults(monkeypatch):
    monkeypatch.setenv("VELOV_HTTP_TIMEOUT_S", "5")
    monkeypatch.setenv("VELOV_DB_PATH", "tmp/test.duckdb")
    settings = make_settings()
    assert settings.http_timeout_s == 5.0
    assert settings.db_path == Path("tmp/test.duckdb")


@pytest.mark.parametrize(
    "field, value",
    [("http_timeout_s", 0), ("http_max_retries", -1), ("gbfs_url", "pas-une-url")],
)
def test_invalid_values_are_rejected(field, value):
    with pytest.raises(ValidationError):
        make_settings(**{field: value})


def test_analysis_source_prefers_explicit_value_then_vm_mirror(tmp_path, monkeypatch):
    from velov_pipeline.config import LEGACY_DEPLOY_DB

    monkeypatch.delenv("VELOV_ANALYSIS_SOURCE_DB", raising=False)
    mirror = tmp_path / "vm" / "velov.duckdb"

    # Pas de miroir VM : l'ancien dossier de déploiement du PC.
    assert make_settings(vm_mirror_db=mirror).resolved_analysis_source() == LEGACY_DEPLOY_DB

    # Miroir VM présent : il devient la source par défaut.
    mirror.parent.mkdir()
    mirror.touch()
    assert make_settings(vm_mirror_db=mirror).resolved_analysis_source() == mirror

    # Une valeur explicite gagne toujours.
    explicit = tmp_path / "autre.duckdb"
    settings = make_settings(vm_mirror_db=mirror, analysis_source_db=explicit)
    assert settings.resolved_analysis_source() == explicit
