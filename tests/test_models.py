from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from tests.conftest import LAST_UPDATED, station_status
from velov_pipeline.gbfs.models import StationInformation, StationStatus


def test_station_status_parses_counts_and_utc_timestamp():
    raw = station_status()["data"]["stations"][0]
    status = StationStatus.model_validate(raw)

    assert status.num_bikes_available == 14
    assert status.electrical_bikes == 14
    assert status.mechanical_bikes == 0
    assert status.last_reported == datetime.fromtimestamp(LAST_UPDATED - 120, tz=UTC)
    assert status.last_reported.tzinfo is not None


def test_station_status_rejects_negative_counts():
    raw = station_status()["data"]["stations"][2]
    with pytest.raises(ValidationError):
        StationStatus.model_validate(raw)


def test_optional_fields_have_defaults():
    raw = station_status()["data"]["stations"][1]
    status = StationStatus.model_validate(raw)
    assert status.num_bikes_disabled == 0
    assert status.vehicle_types_available == []
    assert status.electrical_bikes == 0


def test_is_stale_detects_frozen_station():
    reference = datetime.fromtimestamp(LAST_UPDATED, tz=UTC)
    fresh, frozen = (
        StationStatus.model_validate(s) for s in station_status()["data"]["stations"][:2]
    )

    assert not fresh.is_stale(reference, timedelta(hours=24))
    assert frozen.is_stale(reference, timedelta(hours=24))


def test_station_information_accepts_missing_capacity_and_ignores_extra_fields():
    info = StationInformation.model_validate(
        {"station_id": "1", "name": "X", "lat": 45.7, "lon": 4.8, "champ_inconnu": 42}
    )
    assert info.capacity is None


def test_station_information_rejects_out_of_range_coordinates():
    with pytest.raises(ValidationError):
        StationInformation.model_validate(
            {"station_id": "1", "name": "X", "lat": 145.0, "lon": 4.8}
        )
