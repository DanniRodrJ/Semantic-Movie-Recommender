"""Spec 002 · T8: what a dead-lettered entry records (RF-24, RF-26, RNF-4)."""

from datetime import UTC, datetime

from recsys.dead_letters import FAILED, MALFORMED, MISSING_REFERENCE, dead_letter_entry

NOW = datetime(2026, 11, 22, 18, 4, 11, tzinfo=UTC)


def test_the_entry_keeps_the_event_and_adds_reason_time_and_attempts():
    entry = dead_letter_entry(
        {b"user_id": b"7", b"movie_id": b"42", b"type": b"favorite_on"},
        stream="events:3",
        entry_id=b"1795000000000-0",
        reason=FAILED,
        error="RuntimeError('boom')",
        attempts=5,
        now=NOW,
    )
    assert entry == {
        "user_id": b"7",
        "movie_id": b"42",
        "type": b"favorite_on",
        "source_stream": "events:3",
        "source_id": "1795000000000-0",
        "reason": "failed",
        "error": "RuntimeError('boom')",
        "attempts": "5",
        "dead_at": "2026-11-22T18:04:11Z",
    }


def test_the_reasons_are_the_three_of_the_plan():
    assert (MALFORMED, MISSING_REFERENCE, FAILED) == ("malformed", "missing_reference", "failed")


def test_the_error_is_cut_and_never_carries_secrets():
    token = "123456789:AAH-fake-telegram-token"
    error = (
        f"ConnectError for https://api.telegram.org/bot{token}/sendMessage "
        "and postgres://recsys:s3cr3t-pass@postgres:5432/recsys " + "x" * 1000
    )
    entry = dead_letter_entry(
        None, stream="events:0", entry_id="1-0", reason=FAILED, error=error, attempts=5, now=NOW
    )
    assert token not in entry["error"]
    assert "s3cr3t-pass" not in entry["error"]
    assert len(entry["error"]) == 500
