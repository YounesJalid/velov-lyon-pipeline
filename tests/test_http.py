import httpx
import pytest

from velov_pipeline.gbfs.http import GbfsHttpError, build_client, fetch_json

URL = "https://gbfs.test/feed.json"


def client_with(handler) -> httpx.Client:
    return build_client("test-agent/1.0", 5, transport=httpx.MockTransport(handler))


def sequence_handler(responses):
    """Renvoie les réponses (ou lève les exceptions) dans l'ordre, et compte les appels."""
    calls = []

    def handler(request: httpx.Request):
        calls.append(request)
        item = responses[len(calls) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    return handler, calls


def test_sends_user_agent_and_returns_json():
    handler, calls = sequence_handler([httpx.Response(200, json={"ok": True})])
    assert fetch_json(client_with(handler), URL, sleep=lambda _: None) == {"ok": True}
    assert calls[0].headers["User-Agent"] == "test-agent/1.0"


def test_retries_on_server_error_with_exponential_backoff():
    handler, calls = sequence_handler(
        [httpx.Response(503), httpx.Response(502), httpx.Response(200, json={"ok": True})]
    )
    delays = []
    result = fetch_json(client_with(handler), URL, max_retries=3, backoff_s=2, sleep=delays.append)

    assert result == {"ok": True}
    assert len(calls) == 3
    assert delays == [2, 4]


def test_retries_on_timeout_then_gives_up():
    handler, calls = sequence_handler([httpx.ReadTimeout("trop lent")] * 3)
    with pytest.raises(GbfsHttpError, match="3 tentative"):
        fetch_json(client_with(handler), URL, max_retries=2, backoff_s=0, sleep=lambda _: None)
    assert len(calls) == 3


def test_does_not_retry_on_client_error():
    handler, calls = sequence_handler([httpx.Response(404)])
    with pytest.raises(GbfsHttpError, match="404"):
        fetch_json(client_with(handler), URL, max_retries=3, sleep=lambda _: None)
    assert len(calls) == 1


def test_retries_on_invalid_json():
    handler, calls = sequence_handler(
        [httpx.Response(200, content=b"<html>maintenance</html>"), httpx.Response(200, json=[1])]
    )
    assert fetch_json(client_with(handler), URL, max_retries=1, sleep=lambda _: None) == [1]
    assert len(calls) == 2
