"""Tests météo : réponses Open-Meteo simulées (structure réelle observée le 2026-11-30)."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from tests.conftest import LAST_UPDATED
from velov_pipeline.gbfs.collector import FeedSnapshot
from velov_pipeline.gbfs.models import StationStatus
from velov_pipeline.pipeline import update_weather_if_due
from velov_pipeline.storage import DuckDBStore
from velov_pipeline.weather.client import WeatherClient, WeatherFormatError

# Début de l'heure qui contient LAST_UPDATED (2026-11-29 22:18:40 UTC -> 22:00).
HOUR = LAST_UPDATED - LAST_UPDATED % 3600
NOW = datetime.fromtimestamp(LAST_UPDATED, tz=UTC)


def open_meteo_payload(n_hours=3, start=HOUR - 3600, temperature=None) -> dict:
    times = [start + 3600 * i for i in range(n_hours)]
    return {
        "latitude": 45.755363,
        "longitude": 4.852546,
        "generationtime_ms": 0.1,
        "utc_offset_seconds": 0,
        "timezone": "GMT",
        "elevation": 184.0,
        "hourly_units": {"time": "unixtime", "temperature_2m": "°C"},
        "hourly": {
            "time": times,
            "temperature_2m": temperature or [0.6, 0.1, -0.4][:n_hours],
            "precipitation": [0.0, 0.2, 0.0][:n_hours],
            "wind_speed_10m": [0.8, 2.7, 1.8][:n_hours],
            "weather_code": [2, 61, 45][:n_hours],
            "cloud_cover": [64, 99, 93][:n_hours],
        },
    }


def transport_returning(payload, calls=None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return httpx.Response(200, json=payload)

    return httpx.MockTransport(handler)


@pytest.fixture
def store(settings):
    with DuckDBStore(settings.db_path) as s:
        yield s


def test_fetch_sends_expected_parameters_and_parses_hours(settings):
    calls = []
    with WeatherClient(settings, transport_returning(open_meteo_payload(), calls)) as client:
        response = client.fetch(past_days=3)

    params = calls[0].url.params
    assert params["timezone"] == "UTC"
    assert params["timeformat"] == "unixtime"
    assert params["past_days"] == "3"
    assert "temperature_2m" in params["hourly"].split(",")
    assert calls[0].headers["User-Agent"].startswith("velov-lyon-pipeline/")

    hours = response.hours()
    assert len(hours) == 3
    assert hours[1].time == datetime.fromtimestamp(HOUR, tz=UTC)
    assert hours[1].precipitation == 0.2
    assert hours[1].weather_code == 61


def test_rejects_arrays_of_different_lengths(settings):
    payload = open_meteo_payload()
    payload["hourly"]["temperature_2m"] = [1.0]
    with (
        WeatherClient(settings, transport_returning(payload)) as client,
        pytest.raises(WeatherFormatError),
    ):
        client.fetch()


def test_rejects_non_utc_response(settings):
    payload = open_meteo_payload()
    payload["utc_offset_seconds"] = 3600
    with (
        WeatherClient(settings, transport_returning(payload)) as client,
        pytest.raises(WeatherFormatError),
    ):
        client.fetch()


def test_upsert_replaces_existing_hours(settings, store):
    with WeatherClient(settings, transport_returning(open_meteo_payload())) as client:
        store.upsert_weather(client.fetch(), fetched_at=NOW)
    revised = open_meteo_payload(temperature=[5.0, 6.0, 7.0])
    with WeatherClient(settings, transport_returning(revised)) as client:
        store.upsert_weather(client.fetch(), fetched_at=NOW + timedelta(hours=1))

    rows = store.conn.execute(
        "SELECT temperature_2m FROM weather_hourly ORDER BY time_utc"
    ).fetchall()
    assert rows == [(5.0,), (6.0,), (7.0,)]
    assert store.last_weather_fetch() == (NOW + timedelta(hours=1)).replace(tzinfo=None)


def test_view_joins_status_with_weather_of_the_same_hour(settings, store):
    with WeatherClient(settings, transport_returning(open_meteo_payload())) as client:
        store.upsert_weather(client.fetch(), fetched_at=NOW)
    status = StationStatus(
        station_id="1024",
        num_bikes_available=3,
        num_docks_available=10,
        is_installed=True,
        is_renting=True,
        is_returning=True,
        last_reported=NOW,
    )
    # Relevé à 22:18 -> doit recevoir la météo de 22:00 (2e heure de la réponse).
    store.insert_status(
        FeedSnapshot(feed_name="t", fetched_at=NOW, last_updated=NOW, stations=[status])
    )
    # Relevé sans météo disponible (un jour plus tard) : reste visible, météo NULL.
    later = NOW + timedelta(days=1)
    store.insert_status(
        FeedSnapshot(feed_name="t", fetched_at=later, last_updated=later, stations=[status])
    )

    rows = store.conn.execute(
        "SELECT temperature_2m, precipitation FROM v_status_weather ORDER BY feed_last_updated_utc"
    ).fetchall()
    assert rows == [(0.1, 0.2), (None, None)]


def test_update_if_due_respects_refresh_interval(settings, store):
    calls = []
    with WeatherClient(settings, transport_returning(open_meteo_payload(), calls)) as client:
        first = update_weather_if_due(client, store, refresh_every=timedelta(hours=1), now=NOW)
        too_soon = update_weather_if_due(
            client, store, refresh_every=timedelta(hours=1), now=NOW + timedelta(minutes=30)
        )
        due = update_weather_if_due(
            client, store, refresh_every=timedelta(hours=1), now=NOW + timedelta(minutes=61)
        )

    assert (first, too_soon, due) == (3, None, 3)
    assert len(calls) == 2


def test_weather_failure_is_swallowed(settings, store):
    def handler(request):
        raise httpx.ConnectError("pas de réseau")

    with WeatherClient(settings, httpx.MockTransport(handler)) as client:
        result = update_weather_if_due(client, store, refresh_every=timedelta(0), now=NOW)

    assert result is None
    assert store.count("weather_hourly") == 0
