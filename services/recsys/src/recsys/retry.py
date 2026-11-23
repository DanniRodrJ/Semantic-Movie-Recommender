"""Retry policy of the taste worker (spec 002 · RF-20, RF-23, RNF-2).

A failed event is retried after a delay that doubles with each attempt, with random
jitter so users that failed together do not retry in lockstep. The worker never sleeps
for it: the delay only sets when the user becomes due again.

Attempts are counted in Redis, one hash per partition, so a restart between two
attempts does not reset the count. Redis runs with ``appendonly yes``.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Iterable

from redis.asyncio import Redis

BASE_DELAY = 0.5
MAX_DELAY = 30.0


def backoff_delay(attempt: int, rand: Callable[[], float] = random.random) -> float:
    """Seconds to wait after failed attempt number ``attempt`` (1-based).

    The step doubles from ``BASE_DELAY`` up to ``MAX_DELAY``; the delay is drawn between
    half the step and the full step.
    """
    step = min(MAX_DELAY, BASE_DELAY * 2 ** (attempt - 1))
    return step * (0.5 + 0.5 * rand())


def attempts_key(stream: str) -> str:
    return f"worker:attempts:{stream.rsplit(':', 1)[-1]}"


class AttemptLog:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def record_failure(self, stream: str, entry_id: str) -> int:
        """Count one more failed attempt of ``entry_id`` and return the total."""
        return await self._redis.hincrby(attempts_key(stream), entry_id, 1)

    async def clear(self, stream: str, entry_ids: Iterable[str]) -> None:
        ids = list(entry_ids)
        if ids:
            await self._redis.hdel(attempts_key(stream), *ids)
