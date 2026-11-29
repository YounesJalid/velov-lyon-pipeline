"""Collecteur GBFS : auto-découverte puis lecture des flux de stations.

Le collecteur ne stocke rien : il renvoie des objets validés. Le stockage est
une responsabilité séparée (module ``storage``), ce qui permet de tester chaque
partie isolément.
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Generic, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from velov_pipeline.config import Settings
from velov_pipeline.gbfs.http import build_client, fetch_json
from velov_pipeline.gbfs.models import (
    GbfsDiscovery,
    GbfsEnvelope,
    StationInformation,
    StationStatus,
)

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

STATION_INFORMATION = "station_information"
STATION_STATUS = "station_status"


class GbfsFormatError(ValueError):
    """Le flux reçu ne respecte pas la structure GBFS attendue."""


@dataclass(frozen=True)
class FeedSnapshot(Generic[T]):
    """Résultat de la lecture d'un flux à un instant donné."""

    feed_name: str
    fetched_at: datetime  # heure de notre requête (UTC)
    last_updated: datetime  # heure de génération du flux annoncée par le serveur (UTC)
    stations: list[T]
    rejected: list[dict] = field(default_factory=list)  # stations invalides, écartées


def _parse_stations(
    payload: object, model: type[T], feed_name: str, fetched_at: datetime
) -> FeedSnapshot[T]:
    try:
        envelope = GbfsEnvelope.model_validate(payload)
    except ValidationError as exc:
        raise GbfsFormatError(f"{feed_name} : en-tête GBFS invalide : {exc}") from exc

    raw_stations = envelope.data.get("stations")
    if not isinstance(raw_stations, list):
        raise GbfsFormatError(f"{feed_name} : champ data.stations absent ou invalide")

    stations: list[T] = []
    rejected: list[dict] = []
    for raw in raw_stations:
        try:
            stations.append(model.model_validate(raw))
        except ValidationError as exc:
            # Une station mal formée ne doit pas faire échouer toute la collecte.
            rejected.append(raw if isinstance(raw, dict) else {"raw": raw})
            logger.warning(
                "%s : station rejetée (%s) : %s",
                feed_name,
                raw.get("station_id", "?") if isinstance(raw, dict) else "?",
                exc.errors(include_url=False),
            )

    return FeedSnapshot(
        feed_name=feed_name,
        fetched_at=fetched_at,
        last_updated=envelope.last_updated,
        stations=stations,
        rejected=rejected,
    )


class GbfsCollector:
    """Lit les flux GBFS à partir de l'URL d'auto-découverte."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.settings = settings
        self._client = build_client(settings.user_agent, settings.http_timeout_s, transport)
        self._feed_urls: dict[str, str] | None = None

    # -- gestion du client (utilisable avec "with GbfsCollector(...) as c:")
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GbfsCollector":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- HTTP
    def _get(self, url: str) -> object:
        return fetch_json(
            self._client,
            url,
            max_retries=self.settings.http_max_retries,
            backoff_s=self.settings.http_backoff_s,
        )

    # -- auto-découverte
    def discover(self) -> dict[str, str]:
        """Renvoie ``{nom_du_flux: url}`` lu dans ``gbfs.json`` (mis en cache)."""
        if self._feed_urls is None:
            payload = self._get(str(self.settings.gbfs_url))
            try:
                discovery = GbfsDiscovery.model_validate(payload)
            except ValidationError as exc:
                raise GbfsFormatError(f"gbfs.json invalide : {exc}") from exc

            language = self.settings.gbfs_language
            if language not in discovery.data:
                available = list(discovery.data)
                raise GbfsFormatError(
                    f"Langue {language!r} absente de gbfs.json (disponibles : {available})"
                )
            self._feed_urls = {f.name: f.url for f in discovery.data[language].feeds}
            logger.info("Auto-découverte GBFS : %d flux trouvés", len(self._feed_urls))
        return self._feed_urls

    def _feed_url(self, feed_name: str) -> str:
        urls = self.discover()
        if feed_name not in urls:
            raise GbfsFormatError(f"Flux {feed_name!r} absent de gbfs.json")
        return urls[feed_name]

    def _fetch_feed(self, feed_name: str, model: type[T]) -> FeedSnapshot[T]:
        url = self._feed_url(feed_name)
        fetched_at = datetime.now(UTC)
        snapshot = _parse_stations(self._get(url), model, feed_name, fetched_at)
        logger.info(
            "%s : %d stations valides, %d rejetées (flux généré à %s)",
            feed_name,
            len(snapshot.stations),
            len(snapshot.rejected),
            snapshot.last_updated.isoformat(),
        )
        return snapshot

    # -- flux de stations
    def fetch_station_information(self) -> FeedSnapshot[StationInformation]:
        return self._fetch_feed(STATION_INFORMATION, StationInformation)

    def fetch_station_status(self) -> FeedSnapshot[StationStatus]:
        return self._fetch_feed(STATION_STATUS, StationStatus)
