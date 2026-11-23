"""Spec 002 · T4: growing retry delay and attempts that survive a restart (RF-20, RF-23)."""

import asyncio

import pytest
from redis.asyncio import Redis

from recsys.config import get_settings
from recsys.retry import BASE_DELAY, MAX_DELAY, AttemptLog, backoff_delay

TEST_REDIS_DB = 15


def test_the_delay_doubles_with_each_attempt():
    top = [backoff_delay(n, rand=lambda: 1.0) for n in range(1, 5)]
    assert top == [BASE_DELAY, BASE_DELAY * 2, BASE_DELAY * 4, BASE_DELAY * 8]


def test_the_delay_has_a_ceiling():
    assert backoff_delay(50, rand=lambda: 1.0) == MAX_DELAY


def test_the_delay_varies_between_half_and_the_full_step():
    assert backoff_delay(3, rand=lambda: 0.0) == BASE_DELAY * 4 / 2
    assert BASE_DELAY * 2 <= backoff_delay(3) <= BASE_DELAY * 4


def test_attempts_are_counted_in_redis_and_survive_a_new_log():
    async def body():
        base = get_settings().redis_url.rsplit("/", 1)[0]
        redis = Redis.from_url(f"{base}/{TEST_REDIS_DB}")
        try:
            await redis.ping()
        except OSError as exc:
            pytest.skip(f"redis not running: {exc}")
        await redis.flushdb()
        try:
            first = AttemptLog(redis)
            assert await first.record_failure("events:3", "1-0") == 1
            assert await first.record_failure("events:3", "1-0") == 2
            assert await first.record_failure("events:1", "1-0") == 1  # other partition

            restarted = AttemptLog(redis)
            assert await restarted.record_failure("events:3", "1-0") == 3

            await restarted.clear("events:3", ["1-0", "2-0"])
            assert await restarted.record_failure("events:3", "1-0") == 1
            assert await redis.exists("worker:attempts:3", "worker:attempts:1") == 2
        finally:
            await redis.flushdb()
            await redis.aclose()

    asyncio.run(body())
