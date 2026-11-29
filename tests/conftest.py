"""Fixtures partagées : un faux serveur GBFS, sans aucun appel réseau.

Les réponses reproduisent la structure réelle des flux Vélo'v observée le
2026-11-29 (GBFS 2.3), réduite à quelques stations.
"""

from collections.abc import Callable

import httpx
import pytest

from velov_pipeline.config import Settings

BASE = "https://gbfs.test/velov"
GBFS_URL = f"{BASE}/gbfs.json"

# 2026-11-29 22:18:40 UTC
LAST_UPDATED = 1795990720


def gbfs_discovery() -> dict:
    return {
        "last_updated": LAST_UPDATED,
        "ttl": 3600,
        "version": "2.3",
        "data": {
            "fr": {
                "feeds": [
                    {"name": "station_information", "url": f"{BASE}/station_information.json"},
                    {"name": "station_status", "url": f"{BASE}/station_status.json"},
                    {"name": "system_information", "url": f"{BASE}/system_information.json"},
                ]
            }
        },
    }


def station_information() -> dict:
    return {
        "last_updated": LAST_UPDATED,
        "ttl": 300,
        "version": "2.3",
        "data": {
            "stations": [
                {
                    "station_id": "1024",
                    "name": "ROUVILLE",
                    "lat": 45.769684,
                    "lon": 4.824607,
                    "address": "PLACE ROUVILLE",
                    "capacity": 17,
                },
                {"station_id": "2010", "name": "SANS ADRESSE", "lat": 45.75, "lon": 4.85},
            ]
        },
    }


def station_status() -> dict:
    return {
        "last_updated": LAST_UPDATED,
        "ttl": 5,
        "version": "2.3",
        "data": {
            "stations": [
                {
                    "station_id": "1024",
                    "num_bikes_available": 14,
                    "vehicle_types_available": [
                        {"vehicle_type_id": "mechanical", "count": 0},
                        {"vehicle_type_id": "electrical", "count": 14},
                    ],
                    "num_bikes_disabled": 0,
                    "num_docks_available": 3,
                    "num_docks_disabled": 0,
                    "is_installed": True,
                    "is_renting": True,
                    "is_returning": True,
                    "last_reported": LAST_UPDATED - 120,
                },
                {
                    # Station figée : dernier relevé en 2022 (cas réel observé).
                    "station_id": "9999",
                    "num_bikes_available": 0,
                    "num_docks_available": 0,
                    "is_installed": False,
                    "is_renting": False,
                    "is_returning": False,
                    "last_reported": 1658887321,
                },
                {
                    # Station invalide : nombre de vélos négatif.
                    "station_id": "6666",
                    "num_bikes_available": -1,
                    "num_docks_available": 5,
                    "is_installed": True,
                    "is_renting": True,
                    "is_returning": True,
                    "last_reported": LAST_UPDATED,
                },
            ]
        },
    }


def default_routes() -> dict[str, dict]:
    return {
        GBFS_URL: gbfs_discovery(),
        f"{BASE}/station_information.json": station_information(),
        f"{BASE}/station_status.json": station_status(),
    }


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        gbfs_url=GBFS_URL,
        http_backoff_s=0,  # pas d'attente réelle dans les tests
        http_max_retries=2,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "test.duckdb",
        log_dir=tmp_path / "logs",
    )


@pytest.fixture
def make_transport() -> Callable[..., httpx.MockTransport]:
    """Fabrique un faux serveur. ``handler`` optionnel pour des scénarios d'erreur."""

    def factory(routes: dict[str, dict] | None = None, handler=None) -> httpx.MockTransport:
        routes = default_routes() if routes is None else routes

        def default_handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url in routes:
                return httpx.Response(200, json=routes[url])
            return httpx.Response(404)

        return httpx.MockTransport(handler or default_handler)

    return factory
