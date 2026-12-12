"""Spec 002 · T11: grouped dead-letter alerts (RF-27, RF-28, RF-29, RNF-4).

Run against the real Redis (database 15). The 15-minute interval is shortened so the
tests never wait long, and sending is a fake that records texts: Telegram is never called.
"""

import asyncio
from datetime import UTC, datetime

import pytest
from redis.asyncio import Redis

from recsys.config import get_settings
from recsys.dead_letters import (
    COOLDOWN_KEY,
    FAILED,
    MALFORMED,
    MISSING_REFERENCE,
    PENDING_KEY,
    DeadLetterAlerts,
    format_dead_letter_alert,
)

TEST_REDIS_DB = 15


class Outbox:
    def __init__(self, works: bool = True) -> None:
        self.texts: list[str] = []
        self.works = works

    async def __call__(self, text: str) -> bool:
        if not self.works:
            return False
        self.texts.append(text)
        return True


def with_redis(test):
    async def wrapper():
        base = get_settings().redis_url.rsplit("/", 1)[0]
        redis = Redis.from_url(f"{base}/{TEST_REDIS_DB}")
        try:
            await redis.ping()
        except OSError as exc:
            pytest.skip(f"redis not running: {exc}")
        await redis.flushdb()
        try:
            await test(redis)
        finally:
            await redis.flushdb()
            await redis.aclose()

    asyncio.run(wrapper())


NOW = datetime(2026, 12, 6, 12, 45, tzinfo=UTC)


def test_the_alert_explains_itself_in_spanish():
    """D-32: what happened, an example, that nothing was lost and how to replay."""
    text = format_dead_letter_alert(
        {"total": 12, FAILED: 9, MISSING_REFERENCE: 3}, "usuario 7, película 42", NOW
    )
    assert text.splitlines() == [
        "⚠️ Recomendador: 12 interacciones no se pudieron aplicar (12:45 UTC)",
        (
            "Motivo: falló 5 veces, por ejemplo con la base caída (9) · "
            "película o usuario inexistente (3)"
        ),
        "Ejemplo: usuario 7, película 42",
        "Quedaron guardadas; no se perdió nada.",
        "Cuando corrijas la causa: docker compose exec worker python -m recsys.worker --replay",
    ]


def test_one_interaction_reads_in_singular_and_needs_no_example():
    text = format_dead_letter_alert({"total": 1, MALFORMED: 1}, None, NOW)
    assert text.splitlines()[:2] == [
        "⚠️ Recomendador: 1 interacción no se pudo aplicar (12:45 UTC)",
        "Motivo: evento mal formado (1)",
    ]
    assert "Ejemplo" not in text


def test_dead_letters_of_one_batch_produce_one_alert():
    async def body(redis):
        outbox = Outbox()
        alerts = DeadLetterAlerts(redis, outbox, interval_seconds=60)
        for reason in (FAILED, FAILED, MISSING_REFERENCE):
            await alerts.record(reason, "usuario 7, película 42")
        await alerts.flush()
        await alerts.flush()  # nothing new: nothing sent

        assert len(outbox.texts) == 1
        assert outbox.texts[0].startswith("⚠️ Recomendador: 3 interacciones")
        assert "Motivo: falló 5 veces, por ejemplo con la base caída (2)" in outbox.texts[0]
        assert "Ejemplo: usuario 7, película 42" in outbox.texts[0]

    with_redis(body)


def test_dead_letters_during_the_interval_arrive_in_the_next_alert():
    async def body(redis):
        outbox = Outbox()
        alerts = DeadLetterAlerts(redis, outbox, interval_seconds=0.3)
        await alerts.record(FAILED)
        await alerts.flush()
        await alerts.record(MISSING_REFERENCE)
        await alerts.record(MISSING_REFERENCE)
        await alerts.flush()  # inside the interval: held back
        assert len(outbox.texts) == 1

        stop = asyncio.Event()
        task = asyncio.create_task(alerts.run(stop))
        try:
            for _ in range(60):
                if len(outbox.texts) == 2:
                    break
                await asyncio.sleep(0.05)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2)

        assert len(outbox.texts) == 2
        assert outbox.texts[1].startswith("⚠️ Recomendador: 2 interacciones")
        assert "película o usuario inexistente (2)" in outbox.texts[1]

    with_redis(body)


def test_two_workers_sharing_redis_send_a_single_alert():
    async def body(redis):
        outbox = Outbox()
        first = DeadLetterAlerts(redis, outbox, interval_seconds=60)
        second = DeadLetterAlerts(redis, outbox, interval_seconds=60)
        await first.record(FAILED)
        await first.flush()
        await second.record(FAILED)
        await second.flush()

        assert len(outbox.texts) == 1
        assert await redis.hget(PENDING_KEY, "total") == b"1"  # waits for the next alert

    with_redis(body)


def test_an_alert_that_cannot_be_sent_keeps_its_count_for_the_next_one():
    async def body(redis):
        outbox = Outbox(works=False)
        alerts = DeadLetterAlerts(redis, outbox, interval_seconds=60)
        await alerts.record(FAILED, "usuario 7, película 42")
        assert await alerts.flush() is False
        assert await redis.hget(PENDING_KEY, "total") == b"1"
        assert await redis.hget(PENDING_KEY, "example") == "usuario 7, película 42".encode()
        assert await redis.exists(COOLDOWN_KEY) == 1

    with_redis(body)


def test_a_send_that_raises_does_not_escape():
    async def body(redis):
        async def broken(text: str) -> bool:
            raise RuntimeError("network down")

        alerts = DeadLetterAlerts(redis, broken, interval_seconds=60)
        await alerts.record(FAILED)
        assert await alerts.flush() is False
        assert await redis.hget(PENDING_KEY, "total") == b"1"

    with_redis(body)
