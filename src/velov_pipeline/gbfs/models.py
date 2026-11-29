"""Modèles pydantic des flux GBFS 2.3 utilisés par le pipeline.

Seuls les champs dont on a besoin sont déclarés ; les champs supplémentaires
envoyés par l'API sont ignorés (``extra="ignore"``), ce qui rend le collecteur
tolérant aux évolutions mineures du flux.
"""

from datetime import datetime, timedelta

from pydantic import BaseModel, ConfigDict, Field


class _GbfsModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


# --------------------------------------------------------------------------- gbfs.json


class GbfsFeed(_GbfsModel):
    name: str
    url: str


class GbfsLanguageFeeds(_GbfsModel):
    feeds: list[GbfsFeed]


class GbfsDiscovery(_GbfsModel):
    """Fichier d'auto-découverte ``gbfs.json`` : liste des flux par langue."""

    last_updated: datetime
    ttl: int = Field(ge=0)
    version: str | None = None
    data: dict[str, GbfsLanguageFeeds]


# --------------------------------------------------------------------------- enveloppe


class GbfsEnvelope(_GbfsModel):
    """En-tête commun à tous les flux GBFS. ``data`` est validé station par station."""

    last_updated: datetime
    ttl: int = Field(ge=0)
    version: str | None = None
    data: dict


# --------------------------------------------------------------------------- stations


class StationInformation(_GbfsModel):
    """Caractéristiques (quasi) fixes d'une station."""

    station_id: str
    name: str
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    address: str | None = None
    capacity: int | None = Field(default=None, ge=0)


class VehicleTypeCount(_GbfsModel):
    vehicle_type_id: str
    count: int = Field(ge=0)


class StationStatus(_GbfsModel):
    """État d'une station à un instant donné."""

    station_id: str
    num_bikes_available: int = Field(ge=0)
    num_docks_available: int = Field(ge=0)
    num_bikes_disabled: int = Field(default=0, ge=0)
    num_docks_disabled: int = Field(default=0, ge=0)
    is_installed: bool
    is_renting: bool
    is_returning: bool
    # pydantic convertit le timestamp Unix (secondes) en datetime UTC.
    last_reported: datetime
    vehicle_types_available: list[VehicleTypeCount] = Field(default_factory=list)

    def bikes_of_type(self, vehicle_type_id: str) -> int:
        """Nombre de vélos disponibles d'un type (``mechanical``, ``electrical``...)."""
        return sum(
            v.count for v in self.vehicle_types_available if v.vehicle_type_id == vehicle_type_id
        )

    @property
    def mechanical_bikes(self) -> int:
        return self.bikes_of_type("mechanical")

    @property
    def electrical_bikes(self) -> int:
        return self.bikes_of_type("electrical")

    def is_stale(self, reference: datetime, max_age: timedelta) -> bool:
        """Vrai si la station n'a rien remonté depuis plus de ``max_age``.

        Le flux contient des stations dont le dernier relevé date de plusieurs
        années : on les signale, mais c'est à l'analyse de décider quoi en faire.
        """
        return reference - self.last_reported > max_age
