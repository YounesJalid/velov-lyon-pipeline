"""Récupération de la météo horaire via l'API Open-Meteo.

L'API renvoie des tableaux parallèles (``hourly.time[i]`` va avec
``hourly.temperature_2m[i]``...). On les valide puis on les transforme en une
liste d'objets ``WeatherHour``, une par heure.

Attention : pour les heures passées, l'endpoint ``/v1/forecast`` renvoie des
sorties de modèle météo (prévisions archivées), pas des mesures de station.
"""

import logging
from datetime import datetime
from typing import Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from velov_pipeline.config import Settings
from velov_pipeline.gbfs.http import build_client, fetch_json

logger = logging.getLogger(__name__)

# Variables demandées à l'API (noms Open-Meteo). Choix modifiable : voir README.
HOURLY_VARIABLES = (
    "temperature_2m",  # °C
    "precipitation",  # mm sur l'heure précédente (pluie + neige)
    "wind_speed_10m",  # km/h
    "weather_code",  # code météo WMO (0 = ciel clair, 61 = pluie faible...)
    "cloud_cover",  # %
)


class WeatherFormatError(ValueError):
    """La réponse Open-Meteo n'a pas la structure attendue."""


class WeatherHour(BaseModel):
    model_config = ConfigDict(frozen=True)

    time: datetime  # début de l'heure, UTC
    temperature_2m: float | None
    precipitation: float | None = Field(ge=0)
    wind_speed_10m: float | None = Field(ge=0)
    weather_code: int | None
    cloud_cover: float | None = Field(ge=0, le=100)


class _HourlyArrays(BaseModel):
    model_config = ConfigDict(extra="ignore")

    time: list[datetime]
    temperature_2m: list[float | None]
    precipitation: list[float | None]
    wind_speed_10m: list[float | None]
    weather_code: list[int | None]
    cloud_cover: list[float | None]

    @model_validator(mode="after")
    def same_lengths(self) -> Self:
        lengths = {name: len(getattr(self, name)) for name in ("time", *HOURLY_VARIABLES)}
        if len(set(lengths.values())) != 1:
            raise ValueError(f"tableaux horaires de longueurs différentes : {lengths}")
        return self


class WeatherResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    latitude: float  # point de grille réellement utilisé par le modèle
    longitude: float
    utc_offset_seconds: int
    hourly: _HourlyArrays

    @model_validator(mode="after")
    def must_be_utc(self) -> Self:
        if self.utc_offset_seconds != 0:
            raise ValueError("la réponse n'est pas en UTC (paramètre timezone=UTC attendu)")
        return self

    def hours(self) -> list[WeatherHour]:
        h = self.hourly
        return [
            WeatherHour(
                time=h.time[i],
                temperature_2m=h.temperature_2m[i],
                precipitation=h.precipitation[i],
                wind_speed_10m=h.wind_speed_10m[i],
                weather_code=h.weather_code[i],
                cloud_cover=h.cloud_cover[i],
            )
            for i in range(len(h.time))
        ]


def build_params(settings: Settings, past_days: int, forecast_days: int = 1) -> dict:
    return {
        "latitude": settings.weather_lat,
        "longitude": settings.weather_lon,
        "hourly": ",".join(HOURLY_VARIABLES),
        "timezone": "UTC",
        "timeformat": "unixtime",
        "past_days": past_days,
        "forecast_days": forecast_days,
    }


class WeatherClient:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        self.settings = settings
        self._client = build_client(settings.user_agent, settings.http_timeout_s, transport)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "WeatherClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def fetch(self, past_days: int | None = None) -> WeatherResponse:
        days = self.settings.weather_past_days if past_days is None else past_days
        url = str(
            httpx.URL(str(self.settings.weather_url), params=build_params(self.settings, days))
        )
        payload = fetch_json(
            self._client,
            url,
            max_retries=self.settings.http_max_retries,
            backoff_s=self.settings.http_backoff_s,
        )
        try:
            response = WeatherResponse.model_validate(payload)
        except ValidationError as exc:
            raise WeatherFormatError(f"réponse Open-Meteo invalide : {exc}") from exc
        logger.info(
            "Météo : %d heures reçues (point de grille %.4f, %.4f)",
            len(response.hourly.time),
            response.latitude,
            response.longitude,
        )
        return response
