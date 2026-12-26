import json
from datetime import UTC, datetime, timedelta

import pytest

from velov_pipeline import alert_cli, quality_cli
from velov_pipeline.config import Settings
from velov_pipeline.quality import (
    QualityThresholds,
    format_quality_report,
    format_summary_section,
    run_checks,
)
from velov_pipeline.storage import DuckDBStore

NOW = datetime(2026, 12, 1, 12, 0)


def by_name(report):
    return {c.name: c for c in report.checks}


class Db:
    """Petite base de test : stations, relevés, exécutions et météo saines par défaut."""

    def __init__(self, conn):
        self.conn = conn

    def station(self, sid, capacity=20):
        self.conn.execute(
            "INSERT INTO stations VALUES (?, ?, NULL, 45.75, 4.85, ?, ?, ?)",
            [sid, f"Station {sid}", capacity, NOW - timedelta(days=2), NOW],
        )

    def status(
        self,
        sid,
        feed,
        bikes=5,
        docks=10,
        mech=None,
        elec=0,
        disabled=0,
        reported=None,
        installed=True,
        renting=True,
    ):
        mech = bikes - elec if mech is None else mech
        self.conn.execute(
            "INSERT INTO station_status VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, TRUE, ?, ?)",
            [
                sid,
                reported or feed,
                bikes,
                mech,
                elec,
                disabled,
                docks,
                installed,
                renting,
                feed,
                feed + timedelta(seconds=30),
            ],
        )

    def run(self, started, feed=None, received=3, rejected=0, status="success"):
        self.conn.execute(
            "INSERT INTO collection_runs (started_at_utc, finished_at_utc, status, "
            "feed_last_updated_utc, stations_received, status_rows_inserted, stations_rejected) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                started,
                started,
                status,
                feed or started - timedelta(seconds=30),
                received,
                received,
                rejected,
            ],
        )

    def weather(self, hour, temp=5.0, fetched=None, wind=10.0, cloud=50.0):
        self.conn.execute(
            "INSERT INTO weather_hourly VALUES (?, ?, 0, ?, 1, ?, 45.76, 4.83, ?)",
            [hour, temp, wind, cloud, fetched or NOW - timedelta(minutes=30)],
        )

    def healthy(self, stations=("1", "2", "3"), snapshots=12, every=timedelta(minutes=5), now=None):
        now = now or NOW
        for sid in stations:
            self.station(sid)
        for i in range(snapshots):
            feed = now - every * (i + 1)
            self.run(feed + timedelta(seconds=30), feed=feed, received=len(stations))
            for k, sid in enumerate(stations):
                self.status(sid, feed, bikes=(i + k) % 7)
        start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=24)
        for h in range(26):
            self.weather(start + timedelta(hours=h), fetched=now - timedelta(minutes=30))


@pytest.fixture
def db(tmp_path):
    with DuckDBStore(tmp_path / "q.duckdb") as store:
        yield Db(store.conn)


# ------------------------------------------------------------ base saine
def test_healthy_database_has_only_ok_checks(db):
    db.healthy()
    report = run_checks(db.conn, NOW)
    assert len(report.checks) == 10
    assert [c.name for c in report.checks if c.severity != "ok"] == []
    assert report.worst == "ok"
    assert "10/10 contrôles OK" in format_quality_report(report)


def test_empty_window_is_not_evaluable_never_error(db):
    report = run_checks(db.conn, NOW)
    assert report.count("error") == 0
    assert all("non évaluable" in c.message for c in report.checks if c.severity == "warning")


# ------------------------------------------------------------ relevés
@pytest.mark.parametrize(
    "kwargs, fragment",
    [
        ({"bikes": -1, "mech": -1}, "négatif"),
        ({"bikes": 5, "mech": 1, "elec": 1}, "mécaniques + électriques"),
        ({"reported": NOW + timedelta(hours=1)}, "futur"),
    ],
)
def test_bounds_errors(db, kwargs, fragment):
    db.healthy()
    db.status("1", NOW - timedelta(seconds=10), **kwargs)
    check = by_name(run_checks(db.conn, NOW))["bornes des relevés"]
    assert check.severity == "error" and fragment in check.message


def test_unknown_station_is_an_error(db):
    db.healthy()
    db.status("999", NOW - timedelta(seconds=10))
    check = by_name(run_checks(db.conn, NOW))["bornes des relevés"]
    assert check.severity == "error" and "station inconnue" in check.message


def test_capacity_thresholds_and_zero_capacity_ignored(db):
    db.healthy()
    db.station("Z", capacity=0)
    db.status("Z", NOW - timedelta(seconds=10), bikes=50, docks=50)  # capacité 0 : ignorée
    assert by_name(run_checks(db.conn, NOW))["cohérence avec la capacité"].severity == "ok"

    # 2 dépassements sur 37 relevés avec capacité : ~5,4 % -> erreur
    db.status("1", NOW - timedelta(seconds=20), bikes=20, docks=3)
    db.status("2", NOW - timedelta(seconds=20), bikes=20, docks=3)
    check = by_name(run_checks(db.conn, NOW))["cohérence avec la capacité"]
    assert check.severity == "error" and "dépassement max 3" in check.message


def test_capacity_tolerance_is_respected(db):
    db.healthy()
    db.status("1", NOW - timedelta(seconds=20), bikes=12, docks=10)  # capacité 20 + 2 : toléré
    assert by_name(run_checks(db.conn, NOW))["cohérence avec la capacité"].severity == "ok"


def test_station_count_deviation(db):
    db.healthy(stations=[str(i) for i in range(50)])
    # Un relevé partiel : 48 stations sur 50 (4 %) -> avertissement
    feed = NOW - timedelta(seconds=15)
    for i in range(48):
        db.status(str(i), feed)
    check = by_name(run_checks(db.conn, NOW))["stations par relevé"]
    assert check.severity == "warning"

    feed = NOW - timedelta(seconds=5)
    for i in range(10):
        db.status(str(i), feed)  # 10 sur 50 : erreur
    assert by_name(run_checks(db.conn, NOW))["stations par relevé"].severity == "error"


def test_station_missing_from_recent_snapshots(db):
    db.healthy(stations=("1", "2", "3"), snapshots=24)
    # La station 3 disparaît des 40 dernières minutes.
    db.conn.execute(
        "DELETE FROM station_status WHERE station_id = '3' AND feed_last_updated_utc > ?",
        [NOW - timedelta(minutes=40)],
    )
    check = by_name(run_checks(db.conn, NOW))["stations disparues du flux"]
    assert check.severity == "warning" and "3" in check.message


def test_frozen_station_in_service_but_not_out_of_service(db):
    th = QualityThresholds(frozen_min_snapshots=10)
    db.healthy(stations=("1",), snapshots=12)
    for i in range(12):
        db.station("F") if i == 0 else None
        db.status("F", NOW - timedelta(minutes=5) * (i + 1), bikes=3)
    check = by_name(run_checks(db.conn, NOW, thresholds=th))["stations figées en service"]
    assert check.severity == "warning" and "F" in check.message

    db.conn.execute("UPDATE station_status SET is_renting = FALSE WHERE station_id = 'F'")
    check = by_name(run_checks(db.conn, NOW, thresholds=th))["stations figées en service"]
    assert check.severity == "ok"


# ------------------------------------------------------------ exécutions
def test_rejected_ratio(db):
    db.healthy()
    db.run(NOW - timedelta(minutes=1), received=100, rejected=15)
    check = by_name(run_checks(db.conn, NOW))["stations rejetées à l'ingestion"]
    assert check.severity == "error"


@pytest.mark.parametrize("lag, expected", [(15, "warning"), (45, "error")])
def test_feed_lag(db, lag, expected):
    db.healthy()
    db.run(NOW - timedelta(minutes=1), feed=NOW - timedelta(minutes=1 + lag))
    assert by_name(run_checks(db.conn, NOW))["fraîcheur du flux GBFS"].severity == expected


# ------------------------------------------------------------ météo
@pytest.mark.parametrize("age_h, expected", [(1, "ok"), (5, "warning"), (13, "error")])
def test_weather_age(db, age_h, expected):
    db.healthy()
    db.conn.execute("UPDATE weather_hourly SET fetched_at_utc = ?", [NOW - timedelta(hours=age_h)])
    assert by_name(run_checks(db.conn, NOW))["fraîcheur de la météo"].severity == expected


def test_weather_fetched_after_the_reference_date(db):
    db.healthy()
    db.conn.execute("UPDATE weather_hourly SET fetched_at_utc = ?", [NOW + timedelta(hours=16)])
    check = by_name(run_checks(db.conn, NOW))["fraîcheur de la météo"]
    assert check.severity == "ok"
    assert check.message == "récupérée après la dernière collecte"


@pytest.mark.parametrize("hours_removed, expected", [(1, "warning"), (6, "error")])
def test_weather_coverage(db, hours_removed, expected):
    db.healthy()
    first = NOW.replace(minute=0) - timedelta(hours=10)
    db.conn.execute(
        "DELETE FROM weather_hourly WHERE time_utc >= ? AND time_utc < ?",
        [first, first + timedelta(hours=hours_removed)],
    )
    check = by_name(run_checks(db.conn, NOW))["couverture météo"]
    assert check.severity == expected and f"{hours_removed} heure(s)" in check.message


def test_weather_bounds(db):
    db.healthy()
    db.conn.execute(
        "UPDATE weather_hourly SET cloud_cover = NULL WHERE time_utc = ?",
        [NOW.replace(minute=0) - timedelta(hours=2)],
    )
    assert by_name(run_checks(db.conn, NOW))["bornes météo"].severity == "warning"
    db.conn.execute(
        "UPDATE weather_hourly SET temperature_2m = 80 WHERE time_utc = ?",
        [NOW.replace(minute=0) - timedelta(hours=3)],
    )
    assert by_name(run_checks(db.conn, NOW))["bornes météo"].severity == "error"


# ------------------------------------------------------------ formats
def test_stale_stations_are_info_only(db):
    db.healthy()
    db.status("2", NOW - timedelta(seconds=5), reported=NOW - timedelta(days=400))
    db.status("1", NOW - timedelta(seconds=5))
    db.status("3", NOW - timedelta(seconds=5))
    report = run_checks(db.conn, NOW)
    assert report.info and "1 station(s)" in report.info[0]
    assert report.count("error") == 0


def test_summary_section_lists_only_problems_and_stays_short(db):
    db.healthy()
    db.conn.execute("UPDATE weather_hourly SET fetched_at_utc = ?", [NOW - timedelta(hours=13)])
    section = format_summary_section(run_checks(db.conn, NOW))
    lines = section.splitlines()
    assert lines[0].startswith("Qualité des données : 9/10 contrôles OK")
    assert len(lines) == 2 and "[ERREUR] fraîcheur de la météo" in lines[1]
    assert len(section) < 2000


# ------------------------------------------------------------ CLI
@pytest.fixture
def cli_settings(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "data" / "velov.duckdb",
        alert_state_path=tmp_path / "data" / "alert_state.json",
    )
    monkeypatch.setattr(quality_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(alert_cli, "get_settings", lambda: settings)
    return settings


def fill_recent(settings, weather_age=timedelta(minutes=30)):
    """Base saine calée sur l'heure réelle (la CLI utilise datetime.now)."""
    now = datetime.now(UTC).replace(tzinfo=None)
    with DuckDBStore(settings.db_path) as store:
        Db(store.conn).healthy(now=now)
        store.conn.execute("UPDATE weather_hourly SET fetched_at_utc = ?", [now - weather_age])


def test_cli_missing_database_exit_2(cli_settings, capsys):
    assert quality_cli.main([]) == 2
    assert "introuvable" in capsys.readouterr().out


def test_cli_exit_codes_and_strict(cli_settings, capsys):
    fill_recent(cli_settings, weather_age=timedelta(hours=5))  # avertissement seulement
    assert quality_cli.main([]) == 0
    assert quality_cli.main(["--strict"]) == 1
    capsys.readouterr()
    with DuckDBStore(cli_settings.db_path) as store:
        store.conn.execute(
            "UPDATE weather_hourly SET fetched_at_utc = ?",
            [datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=13)],
        )
    assert quality_cli.main(["--hours", "2"]) == 1
    assert "[ERREUR] fraîcheur de la météo" in capsys.readouterr().out


def test_cli_json_output(cli_settings, capsys):
    fill_recent(cli_settings)
    assert quality_cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["checks"]) == 10
    assert {c["severity"] for c in payload["checks"]} == {"ok"}


def test_daily_summary_contains_quality_section(cli_settings, capsys):
    fill_recent(cli_settings)
    alert_cli.main(["--summary", "--dry-run"])
    out = capsys.readouterr().out
    assert "Résumé quotidien" in out and "Qualité des données : 10/10 contrôles OK" in out
    assert len(out) < 2000


def test_daily_summary_still_sent_when_quality_crashes(cli_settings, capsys, monkeypatch):
    fill_recent(cli_settings)

    def boom(*args, **kwargs):
        raise RuntimeError("panne")

    monkeypatch.setattr(alert_cli, "run_checks", boom)
    alert_cli.main(["--summary", "--dry-run"])
    out = capsys.readouterr().out
    assert "Résumé quotidien" in out
    assert "contrôle indisponible (RuntimeError)" in out
