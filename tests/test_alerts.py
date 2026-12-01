from datetime import UTC, datetime, timedelta

import httpx
import pytest

from velov_pipeline import alert_cli
from velov_pipeline.alerts import (
    AlertError,
    AlertState,
    DiscordNotifier,
    StdoutNotifier,
    TelegramNotifier,
    decide,
    load_state,
    make_notifier,
    save_state,
)
from velov_pipeline.config import Settings
from velov_pipeline.monitoring import Gap, HealthReport
from velov_pipeline.storage import DuckDBStore, RunRecord

NOW = datetime(2026, 12, 1, 12, 0)
MAX_AGE = timedelta(minutes=15)
REMINDER = timedelta(hours=6)
SECRET_URL = "https://discord.test/api/webhooks/123/super-secret-token"


def report(last_success_min_ago: float | None, gaps=(), now=NOW, error=None) -> HealthReport:
    last = None if last_success_min_ago is None else now - timedelta(minutes=last_success_min_ago)
    return HealthReport(
        now=now,
        window=timedelta(hours=24),
        last_success=last,
        successes=10,
        errors=0 if error is None else 1,
        last_error=error,
        expected_runs=288,
        gaps=list(gaps),
    )


def gap(start_min_ago: float, end_min_ago: float, now=NOW) -> Gap:
    return Gap(
        start=now - timedelta(minutes=start_min_ago), end=now - timedelta(minutes=end_min_ago)
    )


# --------------------------------------------------------------- décision
def test_healthy_collection_sends_nothing():
    messages, state = decide(report(3), AlertState("ok"), MAX_AGE, REMINDER)
    assert messages == []
    assert state.status == "ok"


def test_first_run_does_not_replay_old_gaps():
    old = gap(600, 400)
    messages, state = decide(report(3, [old]), None, MAX_AGE, REMINDER)
    assert messages == []
    assert state.last_gap_end_utc == old.end


def test_outage_alerts_once_then_reminds_after_delay():
    messages, state = decide(report(40, error="HTTP 401"), AlertState("ok"), MAX_AGE, REMINDER)
    assert len(messages) == 1
    assert "ALERTE" in messages[0] and "HTTP 401" in messages[0]
    assert state.status == "alert"

    # 10 min plus tard : toujours en panne, pas de doublon.
    later = NOW + timedelta(minutes=10)
    messages, state = decide(report(50, now=later), state, MAX_AGE, REMINDER)
    assert messages == []

    # Après le délai de rappel : un rappel.
    much_later = NOW + REMINDER
    messages, state = decide(report(400, now=much_later), state, MAX_AGE, REMINDER)
    assert len(messages) == 1 and "Rappel" in messages[0]
    assert state.last_sent_utc == much_later


def test_recovery_sends_one_message_and_no_duplicate_gap():
    state = AlertState("alert", last_sent_utc=NOW - timedelta(hours=1))
    closed = gap(70, 2)
    messages, state = decide(report(2, [closed]), state, MAX_AGE, REMINDER)
    assert len(messages) == 1 and "Rétabli" in messages[0]
    assert state.status == "ok"

    # Passage suivant : le trou est déjà couvert par « Rétabli ».
    messages, _ = decide(report(5, [closed]), state, MAX_AGE, REMINDER)
    assert messages == []


def test_short_gap_between_checks_is_reported_exactly_once():
    previous = AlertState("ok", last_gap_end_utc=NOW - timedelta(hours=5))
    short = gap(25, 3)  # 22 min sans succès, refermé avant la vérification
    messages, state = decide(report(3, [short]), previous, MAX_AGE, REMINDER)
    assert len(messages) == 1
    assert "Trou de collecte de 22 min" in messages[0]

    messages, _ = decide(report(8, [short]), state, MAX_AGE, REMINDER)
    assert messages == []


def test_empty_database_is_an_alert():
    messages, state = decide(report(None), None, MAX_AGE, REMINDER)
    assert len(messages) == 1 and "aucune collecte" in messages[0]
    assert state.status == "alert"


# ------------------------------------------------------------- état (JSON)
def test_state_round_trip(tmp_path):
    path = tmp_path / "sub" / "state.json"
    state = AlertState("alert", NOW, NOW - timedelta(hours=1))
    save_state(path, state)
    assert load_state(path) == state


@pytest.mark.parametrize("content", ["", "{pas du json", '{"status": "bizarre"}', "[]"])
def test_missing_or_corrupt_state_is_ignored(tmp_path, content):
    path = tmp_path / "state.json"
    assert load_state(path) is None
    path.write_text(content, encoding="utf-8")
    assert load_state(path) is None


# ------------------------------------------------------------------ envoi
def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def settings_for(tmp_path, **overrides) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "data" / "velov.duckdb",
        alert_state_path=tmp_path / "data" / "alert_state.json",
        **overrides,
    )


def test_channel_selection(tmp_path):
    client = make_client(lambda r: httpx.Response(204))
    assert isinstance(make_notifier(settings_for(tmp_path), client), StdoutNotifier)
    discord = settings_for(tmp_path, alert_channel="discord", alert_discord_webhook_url=SECRET_URL)
    assert isinstance(make_notifier(discord, client), DiscordNotifier)
    telegram = settings_for(
        tmp_path,
        alert_channel="telegram",
        alert_telegram_bot_token="123:abc",
        alert_telegram_chat_id="42",
    )
    assert isinstance(make_notifier(telegram, client), TelegramNotifier)


def test_incomplete_channel_config_is_an_explicit_error(tmp_path):
    client = make_client(lambda r: httpx.Response(204))
    with pytest.raises(AlertError, match="WEBHOOK_URL"):
        make_notifier(settings_for(tmp_path, alert_channel="discord"), client)
    with pytest.raises(AlertError, match="CHAT_ID"):
        make_notifier(
            settings_for(tmp_path, alert_channel="telegram", alert_telegram_bot_token="1:a"), client
        )


def test_discord_and_telegram_payloads():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.read()))
        return httpx.Response(200)

    client = make_client(handler)
    DiscordNotifier(SECRET_URL, client).send("bonjour")
    TelegramNotifier("123:abc", "42", client).send("salut")

    assert seen[0] == (SECRET_URL, b'{"content":"bonjour"}')
    assert seen[1][0] == "https://api.telegram.org/bot123:abc/sendMessage"
    assert b'"chat_id":"42"' in seen[1][1] and b'"text":"salut"' in seen[1][1]


@pytest.mark.parametrize(
    "handler",
    [
        lambda r: httpx.Response(401),
        lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout(f"timeout on {SECRET_URL}")),
    ],
)
def test_send_errors_never_leak_the_secret(handler):
    with pytest.raises(AlertError) as info:
        DiscordNotifier(SECRET_URL, make_client(handler)).send("x")
    assert "super-secret-token" not in str(info.value)


# -------------------------------------------------------------------- CLI
def add_run(store, when: datetime):
    t = when.replace(tzinfo=UTC)
    store.record_run(RunRecord(started_at=t, finished_at=t, status="success", error_message=None))


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    def setup(minutes_ago: list[int], **overrides) -> Settings:
        settings = settings_for(tmp_path, **overrides)
        now = datetime.now(UTC).replace(tzinfo=None)
        with DuckDBStore(settings.db_path) as store:
            for m in minutes_ago:
                add_run(store, now - timedelta(minutes=m))
        monkeypatch.setattr(alert_cli, "get_settings", lambda: settings)
        return settings

    return setup


def test_cli_dry_run_without_any_config(cli_env, capsys):
    settings = cli_env([30, 25])
    assert alert_cli.main(["--dry-run"]) == 1
    assert "ALERTE" in capsys.readouterr().out
    assert not settings.alert_state_path.exists()  # dry-run n'enregistre rien


DISCORD = {"alert_channel": "discord", "alert_discord_webhook_url": SECRET_URL}


def test_cli_alerts_once_then_stays_quiet(cli_env):
    settings = cli_env([30, 25], **DISCORD)
    sent = []
    client = make_client(lambda r: sent.append(r) or httpx.Response(204))

    assert alert_cli.main([], client=client) == 1
    assert alert_cli.main([], client=client) == 1
    assert len(sent) == 1
    assert load_state(settings.alert_state_path).status == "alert"


def test_cli_send_failure_keeps_state_for_retry(cli_env, capsys):
    settings = cli_env([30], **DISCORD)
    client = make_client(lambda r: httpx.Response(500))

    assert alert_cli.main([], client=client) == 2
    err = capsys.readouterr().err
    assert "HTTP 500" in err and "super-secret-token" not in err
    assert not settings.alert_state_path.exists()


def test_cli_summary_on_healthy_database(cli_env, capsys):
    cli_env([2, 7])
    assert alert_cli.main(["--summary", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Résumé quotidien" in out and "État : OK" in out


def test_cli_missing_database_is_an_alert(tmp_path, monkeypatch, capsys):
    settings = settings_for(tmp_path)
    monkeypatch.setattr(alert_cli, "get_settings", lambda: settings)
    assert alert_cli.main(["--dry-run"]) == 1
    assert "base introuvable" in capsys.readouterr().out
