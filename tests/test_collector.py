from datetime import UTC, datetime

import httpx
import pytest

from tests.conftest import BASE, GBFS_URL, LAST_UPDATED, default_routes
from velov_pipeline.gbfs.collector import GbfsCollector, GbfsFormatError
from velov_pipeline.gbfs.http import GbfsHttpError


def test_discover_resolves_feed_urls(settings, make_transport):
    with GbfsCollector(settings, make_transport()) as collector:
        urls = collector.discover()
    assert urls["station_status"] == f"{BASE}/station_status.json"
    assert urls["station_information"] == f"{BASE}/station_information.json"


def test_discovery_is_cached(settings, make_transport):
    calls = []
    routes = default_routes()

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, json=routes[str(request.url)])

    with GbfsCollector(settings, make_transport(handler=handler)) as collector:
        collector.fetch_station_status()
        collector.fetch_station_information()
    assert calls.count(GBFS_URL) == 1


def test_fetch_station_status_keeps_valid_and_reports_rejected(settings, make_transport):
    with GbfsCollector(settings, make_transport()) as collector:
        snapshot = collector.fetch_station_status()

    assert [s.station_id for s in snapshot.stations] == ["1024", "9999"]
    assert [r["station_id"] for r in snapshot.rejected] == ["6666"]
    assert snapshot.last_updated == datetime.fromtimestamp(LAST_UPDATED, tz=UTC)
    assert snapshot.fetched_at.tzinfo is not None


def test_fetch_station_information(settings, make_transport):
    with GbfsCollector(settings, make_transport()) as collector:
        snapshot = collector.fetch_station_information()
    assert {s.station_id: s.capacity for s in snapshot.stations} == {"1024": 17, "2010": None}
    assert snapshot.rejected == []


def test_missing_language_raises(settings, make_transport):
    settings = settings.model_copy(update={"gbfs_language": "en"})
    with (
        GbfsCollector(settings, make_transport()) as collector,
        pytest.raises(GbfsFormatError, match="Langue"),
    ):
        collector.discover()


def test_missing_feed_raises(settings, make_transport):
    routes = default_routes()
    routes[GBFS_URL]["data"]["fr"]["feeds"] = [
        f for f in routes[GBFS_URL]["data"]["fr"]["feeds"] if f["name"] != "station_status"
    ]
    with (
        GbfsCollector(settings, make_transport(routes)) as collector,
        pytest.raises(GbfsFormatError, match="station_status"),
    ):
        collector.fetch_station_status()


def test_malformed_envelope_raises(settings, make_transport):
    routes = default_routes()
    routes[f"{BASE}/station_status.json"] = {"data": {"stations": []}}  # pas de last_updated
    with (
        GbfsCollector(settings, make_transport(routes)) as collector,
        pytest.raises(GbfsFormatError, match="en-tête"),
    ):
        collector.fetch_station_status()


def test_unreachable_server_raises_http_error(settings, make_transport):
    def handler(request):
        raise httpx.ConnectError("pas de réseau")

    with (
        GbfsCollector(settings, make_transport(handler=handler)) as collector,
        pytest.raises(GbfsHttpError),
    ):
        collector.discover()
