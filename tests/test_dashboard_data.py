import duckdb
import pytest

from tests.dashboard_fixtures import STEP, T0, build_db
from velov_pipeline.dashboard.data import DashboardData


@pytest.fixture
def data(tmp_path):
    path = build_db(tmp_path / "d.duckdb")
    with duckdb.connect(str(path), read_only=True) as conn:
        yield DashboardData(conn)


def test_excludes_closed_and_workshop_stations(data):
    assert sorted(data.excluded) == ["C", "D"]
    assert set(data.stations()["station_id"]) == {"A", "B"}


def test_overview_uses_last_snapshot(data):
    o = data.overview()
    assert o.last_snapshot_utc == T0 + 5 * STEP
    assert o.first_snapshot_utc == T0
    assert o.n_snapshots == 6
    # Au dernier relevé : A (4 vélos) et B (3 vélos), aucune vide ni pleine.
    assert (o.n_stations, o.n_empty, o.n_full, o.n_out_of_service) == (2, 0, 0, 0)
    assert o.bikes_available == 7


def test_current_map_has_coordinates_and_state(data):
    m = data.current_map()
    assert list(m["station_id"]) == ["A", "B"]  # tri par nom
    assert m[["lat", "lon"]].notna().all().all()
    assert set(m["state"]) == {"normal"}


def test_ranking_orders_by_requested_state(data):
    r = data.ranking(by="vide")
    assert list(r["station_id"]) == ["B", "A"]
    assert r.iloc[0]["n_empty_episodes"] == 1
    with pytest.raises(KeyError):
        data.ranking(by="nimporte")


def test_hourly_profile_and_critical_hours(data):
    p = data.hourly_profile("B")
    assert list(p["hour_local"]) == [9]
    assert p.iloc[0]["share_empty"] == pytest.approx(4 / 6)

    c = data.critical_hours()
    assert list(c["hour_local"]) == [9]
    assert c.iloc[0]["share_empty"] == pytest.approx(4 / 12)  # A et B, 6 relevés chacune


def test_complete_episodes_filter(data):
    all_eps = data.complete_episodes()
    assert list(all_eps["station_id"]) == ["B"]
    assert all_eps.iloc[0]["duration_min"] == 20
    assert data.complete_episodes("A").empty
