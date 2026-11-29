"""Configuration des logs : console + fichier tournant dans ``log_dir``."""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s - %(message)s"


def setup_logging(log_dir: Path, level: str = "INFO", filename: str = "collector.log") -> None:
    """Installe les handlers une seule fois (appels répétés sans effet de bord)."""
    root = logging.getLogger()
    if getattr(root, "_velov_configured", False):
        return

    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(LOG_FORMAT)

    # 5 fichiers de 1 Mo maximum : les logs ne rempliront jamais le disque.
    file_handler = RotatingFileHandler(
        log_dir / filename, maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    root.setLevel(level.upper())
    root.addHandler(file_handler)
    # Lancé par le Planificateur de tâches avec pythonw.exe (sans fenêtre),
    # il n'y a pas de console : sys.stderr vaut None, on n'ajoute que le fichier.
    if sys.stderr is not None:
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        root.addHandler(console)
    # httpx logue chaque requête en INFO : trop bavard pour un relevé toutes les 5 min.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    root._velov_configured = True  # type: ignore[attr-defined]
