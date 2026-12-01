"""Configuration centralisée du pipeline.

Les valeurs par défaut conviennent pour un usage local. Chaque valeur peut être
surchargée par une variable d'environnement préfixée par ``VELOV_`` ou par un
fichier ``.env`` à la racine du projet (voir ``.env.example``).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from velov_pipeline import __version__

# Racine du dépôt : src/velov_pipeline/config.py -> remonter de 3 niveaux.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# URL d'auto-découverte GBFS, relevée sur la fiche du jeu de données
# transport.data.gouv.fr « VLS Vélo'v Lyon » et vérifiée le 2026-11-29.
DEFAULT_GBFS_URL = "https://download.data.grandlyon.com/files/rdata/jcd_jcdecaux.jcdvelov/gbfs.json"

DEFAULT_USER_AGENT = (
    f"velov-lyon-pipeline/{__version__} (+https://github.com/YounesJalid/velov-lyon-pipeline)"
)


class Settings(BaseSettings):
    """Paramètres du pipeline, validés par pydantic au démarrage."""

    model_config = SettingsConfigDict(
        env_prefix="VELOV_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Source de données
    gbfs_url: HttpUrl = HttpUrl(DEFAULT_GBFS_URL)
    gbfs_language: str = "fr"

    # --- Météo (Open-Meteo, gratuit sans clé pour un usage non commercial, CC BY 4.0)
    weather_url: HttpUrl = HttpUrl("https://api.open-meteo.com/v1/forecast")
    # Point unique au centre de Lyon (place Bellecour) : approximation pour toute la métropole.
    weather_lat: float = Field(default=45.7578, ge=-90, le=90)
    weather_lon: float = Field(default=4.8320, ge=-180, le=180)
    weather_refresh_min: int = Field(default=60, ge=5)
    weather_past_days: int = Field(default=2, ge=0, le=92)

    # --- Client HTTP
    user_agent: str = DEFAULT_USER_AGENT
    http_timeout_s: float = Field(default=20.0, gt=0)
    http_max_retries: int = Field(default=3, ge=0, le=10)
    http_backoff_s: float = Field(default=2.0, ge=0)

    # --- Stockage et logs
    data_dir: Path = PROJECT_ROOT / "data"
    db_path: Path = PROJECT_ROOT / "data" / "velov.duckdb"
    log_dir: Path = PROJECT_ROOT / "logs"
    log_level: str = "INFO"

    # --- Analyse : base de production à copier (dossier de déploiement) et copie locale
    analysis_source_db: Path = (
        PROJECT_ROOT.parent / "velov-lyon-pipeline-deploy" / "data" / "velov.duckdb"
    )
    analysis_db_path: Path = PROJECT_ROOT / "data" / "analysis.duckdb"

    # --- Alertes de collecte (velov-alert). Les secrets restent dans .env, jamais dans Git.
    alert_channel: Literal["stdout", "discord", "telegram"] = "stdout"
    alert_discord_webhook_url: SecretStr | None = None
    alert_telegram_bot_token: SecretStr | None = None
    alert_telegram_chat_id: str | None = None
    alert_max_age_min: float = Field(default=15, gt=0)
    alert_reminder_h: float = Field(default=6, gt=0)
    alert_state_path: Path = PROJECT_ROOT / "data" / "alert_state.json"


@lru_cache
def get_settings() -> Settings:
    """Renvoie une instance unique (mise en cache) des paramètres."""
    return Settings()
