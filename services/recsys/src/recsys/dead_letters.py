"""Dead-lettered interaction events (spec 002 · RF-22 to RF-26, plan 3.3).

An entry in ``events:dead`` keeps the original event fields, so it can be replayed,
plus where it came from, why and when it was set aside. The error text goes through
``redact`` before it is cut, so no secret survives even partially (RNF-4).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from redis.asyncio import Redis

from recsys.logs import redact

log = logging.getLogger("recsys.dead_letters")

MALFORMED = "malformed"
MISSING_REFERENCE = "missing_reference"
FAILED = "failed"

MAX_ERROR_CHARS = 500

PENDING_KEY = "worker:dead:pending"
COOLDOWN_KEY = "worker:dead:cooldown"
ALERT_INTERVAL_SECONDS = 15 * 60


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def dead_letter_entry(
    fields,
    *,
    stream: str,
    entry_id,
    reason: str,
    error: str,
    attempts: int,
    now: datetime | None = None,
) -> dict:
    now = now or datetime.now(UTC)
    entry = {_text(k): v for k, v in (fields or {}).items()}
    entry.update(
        {
            "source_stream": stream,
            "source_id": _text(entry_id),
            "reason": reason,
            "error": redact(error)[:MAX_ERROR_CHARS],
            "attempts": str(attempts),
            "dead_at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )
    return entry


def format_dead_letter_alert(counts: dict[str, int]) -> str:
    reasons = sorted(
        ((reason, n) for reason, n in counts.items() if reason != "total"),
        key=lambda item: (-item[1], item[0]),
    )
    return (
        f"Taste worker: {counts['total']} events dead-lettered since the last alert\n"
        f"most frequent reason: {' · '.join(f'{r} ({n})' for r, n in reasons)}\n"
        "replay with: python -m recsys.worker --replay"
    )


class DeadLetterAlerts:
    """At most one Telegram alert per interval, shared by every worker process (RF-28).

    Counts wait in a Redis hash. Whoever sets the cooldown key first (``SET NX``) takes
    the counts and sends them; the others leave theirs for the next alert, which the
    ``run`` task sends when the cooldown expires. An alert that cannot be sent puts its
    counts back and never stops event processing (RF-29).
    """

    def __init__(
        self,
        redis: Redis,
        send: Callable[[str], Awaitable[bool]],
        interval_seconds: float = ALERT_INTERVAL_SECONDS,
    ) -> None:
        self._redis = redis
        self._send = send
        self._interval_ms = max(1, int(interval_seconds * 1000))
        self._wake = asyncio.Event()

    async def record(self, reason: str) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hincrby(PENDING_KEY, "total", 1)
            pipe.hincrby(PENDING_KEY, reason, 1)
            await pipe.execute()
        self._wake.set()

    async def flush(self) -> bool:
        """Send the pending counts if the interval allows it. True when an alert went out."""
        if not await self._redis.hget(PENDING_KEY, "total"):
            return False
        if not await self._redis.set(COOLDOWN_KEY, b"1", nx=True, px=self._interval_ms):
            return False
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hgetall(PENDING_KEY)
            pipe.delete(PENDING_KEY)
            raw, _ = await pipe.execute()
        counts = {_text(k): int(v) for k, v in raw.items()}
        if not counts.get("total"):
            return False  # another process took them between the two calls
        try:
            sent = await self._send(format_dead_letter_alert(counts))
        except Exception as exc:  # noqa: BLE001 - an alert never stops the worker
            log.error("dead-letter alert failed: %s", type(exc).__name__)
            sent = False
        if not sent:
            log.warning("dead-letter alert not sent; its %d events move to the next one", counts["total"])
            async with self._redis.pipeline(transaction=True) as pipe:
                for key, n in counts.items():
                    pipe.hincrby(PENDING_KEY, key, n)
                await pipe.execute()
        return sent

    async def run(self, stop: asyncio.Event) -> None:
        """Send held-back counts once the cooldown expires; idle while nothing is pending."""
        while not stop.is_set():
            due_in = await self._next_flush_in()
            if due_in is not None and due_in <= 0:
                await self.flush()
                continue
            self._wake.clear()
            await self._wait(stop, due_in)

    async def _next_flush_in(self) -> float | None:
        if not await self._redis.hget(PENDING_KEY, "total"):
            return None
        ttl_ms = await self._redis.pttl(COOLDOWN_KEY)  # -2: no cooldown, alert now
        return max(ttl_ms, 0) / 1000

    async def _wait(self, stop: asyncio.Event, timeout: float | None) -> None:
        """Wait for shutdown, a new dead-letter or the cooldown's end, whichever is first."""
        waiters = [asyncio.create_task(stop.wait()), asyncio.create_task(self._wake.wait())]
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
