"""Spec 001 · RF-30, RF-31, RNF-4 (T18): Telegram alerts that never leak a secret.

The Telegram bot token travels in the URL path and the TMDB key in the query string,
and both httpx's request log and exception messages include the full URL. These tests
go through the same logging setup the commands use and check what actually comes out.
"""

import asyncio
import io
import logging

import httpx
import pytest
import respx

from recsys.alerts import TELEGRAM_API, format_alert, send_alert
from recsys.ingest import RunReport, RunStats
from recsys.logs import configure_logging, redact

TOKEN = "123456789:AAH-secret_bot_token_value"
CHAT = "987654"
TMDB_KEY = "tmdbsecretkey0123456789abcdef"


@pytest.fixture
def log_output():
    """Capture everything the production logging setup writes."""
    stream = io.StringIO()
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    configure_logging(stream=stream, force=True)
    try:
        yield stream
    finally:
        root.handlers, level = saved
        root.setLevel(level)


def report(status="quota_reached"):
    stats = RunStats(processed=500, embedded=180, tokens=64_800, failed=0, without_vector=320)
    return RunReport(status, stats, cost=0.001296, duration=41.23, run_id=42)


def test_alert_text_summarizes_the_run():
    assert format_alert(report()) == (
        "Ingest run 42: quota_reached\n"
        "stored 500 · new vectors 180 · without vector 320 · failed 0\n"
        "tokens 64,800 · cost $0.0013 · 41.2s"
    )


@respx.mock
def test_sends_the_message_to_the_chat(log_output):
    route = respx.post(f"{TELEGRAM_API}/bot{TOKEN}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )

    async def call():
        async with httpx.AsyncClient() as http:
            return await send_alert(http, TOKEN, CHAT, "hello")

    assert asyncio.run(call()) is True
    assert route.called
    assert route.calls.last.request.read() == b'{"chat_id":"987654","text":"hello"}'
    assert TOKEN not in log_output.getvalue()


@pytest.mark.parametrize(
    "failure",
    [httpx.Response(500, text="boom"), httpx.ConnectError("cannot connect")],
    ids=["http-500", "no-connection"],
)
@respx.mock
def test_a_failed_alert_returns_false_and_never_logs_the_token(log_output, failure):
    route = respx.post(f"{TELEGRAM_API}/bot{TOKEN}/sendMessage")
    if isinstance(failure, Exception):
        route.mock(side_effect=failure)
    else:
        route.mock(return_value=failure)

    async def call():
        async with httpx.AsyncClient() as http:
            return await send_alert(http, TOKEN, CHAT, "hello")

    assert asyncio.run(call()) is False
    output = log_output.getvalue()
    assert "Telegram alert failed" in output
    assert TOKEN not in output
    assert TOKEN.split(":")[1] not in output


def test_without_configuration_nothing_is_sent(log_output):
    async def call():
        async with httpx.AsyncClient() as http:
            return await send_alert(http, "", "", "hello")

    assert asyncio.run(call()) is False
    assert "not configured" in log_output.getvalue()


@respx.mock
def test_tmdb_key_is_redacted_from_request_logs_and_tracebacks(log_output):
    respx.get("https://api.themoviedb.org/3/movie/1").mock(return_value=httpx.Response(404))

    async def call():
        async with httpx.AsyncClient() as http:
            response = await http.get(
                "https://api.themoviedb.org/3/movie/1", params={"api_key": TMDB_KEY}
            )
            response.raise_for_status()

    try:
        asyncio.run(call())
    except httpx.HTTPStatusError:
        logging.getLogger("recsys.test").exception("movie 1 failed")

    output = log_output.getvalue()
    assert "api.themoviedb.org" in output  # the request and the traceback were logged
    assert TMDB_KEY not in output


def test_redact_hides_known_secret_shapes():
    text = (
        f"GET https://api.themoviedb.org/3/movie/1?api_key={TMDB_KEY}&language=en-US "
        f"POST https://api.telegram.org/bot{TOKEN}/sendMessage"
    )
    cleaned = redact(text)
    assert TMDB_KEY not in cleaned and TOKEN not in cleaned
    assert "api_key=***&language=en-US" in cleaned
    assert "/bot***/sendMessage" in cleaned
