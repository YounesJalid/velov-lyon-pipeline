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
