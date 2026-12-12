"""Dead-lettered interaction events (spec 002 · RF-22 to RF-26, plan 3.3).

An entry in ``events:dead`` keeps the original event fields, so it can be replayed,
plus where it came from, why and when it was set aside. The error text goes through
``redact`` before it is cut, so no secret survives even partially (RNF-4).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis

from recsys.events import DEAD_LETTER_STREAM, STREAM_MAXLEN, id_key, stream_for
from recsys.logs import redact
from recsys.rocchio import EventType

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


# The alert is a message for the operator, so it is in Spanish (D-32, an exception to D-01).
REASON_TEXT = {
    MALFORMED: "evento mal formado",
    MISSING_REFERENCE: "película o usuario inexistente",
    FAILED: "falló 5 veces, por ejemplo con la base caída",  # worker.MAX_ATTEMPTS
}
EXAMPLE_FIELD = "example"


def format_dead_letter_alert(
    counts: dict[str, int], example: str | None = None, now: datetime | None = None
) -> str:
    now = now or datetime.now(UTC)
    total = counts["total"]
    reasons = sorted(
        ((reason, n) for reason, n in counts.items() if reason != "total"),
        key=lambda item: (-item[1], item[0]),
    )
    what = (
        "1 interacción no se pudo aplicar"
        if total == 1
        else f"{total} interacciones no se pudieron aplicar"
    )
    lines = [
        f"⚠️ Recomendador: {what} ({now.astimezone(UTC):%H:%M} UTC)",
        "Motivo: " + " · ".join(f"{REASON_TEXT.get(r, r)} ({n})" for r, n in reasons),
    ]
    if example:
        lines.append(f"Ejemplo: {example}")
    lines += [
        "Quedaron guardadas; no se perdió nada.",
        "Cuando corrijas la causa: docker compose exec worker python -m recsys.worker --replay",
    ]
    return "\n".join(lines)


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

    async def record(self, reason: str, example: str | None = None) -> None:
        """Count one dead-letter; ``example`` (user and movie) shows in the next alert."""
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hincrby(PENDING_KEY, "total", 1)
            pipe.hincrby(PENDING_KEY, reason, 1)
            if example:
                pipe.hset(PENDING_KEY, EXAMPLE_FIELD, example)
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
        fields = {_text(k): _text(v) for k, v in raw.items()}
        example = fields.pop(EXAMPLE_FIELD, None)
        counts = {k: int(v) for k, v in fields.items()}
        if not counts.get("total"):
            return False  # another process took them between the two calls
        try:
            sent = await self._send(format_dead_letter_alert(counts, example))
        except Exception as exc:  # noqa: BLE001 - an alert never stops the worker
            log.error("dead-letter alert failed: %s", type(exc).__name__)
            sent = False
        if not sent:
            log.warning("dead-letter alert not sent; its %d events move to the next one", counts["total"])
            async with self._redis.pipeline(transaction=True) as pipe:
                for key, n in counts.items():
                    pipe.hincrby(PENDING_KEY, key, n)
                if example:  # a newer example, if one arrived meanwhile, wins
                    pipe.hsetnx(PENDING_KEY, EXAMPLE_FIELD, example)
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


@dataclass
class ReplaySummary:
    republished: int = 0
    superseded: int = 0
    kept: int = 0  # malformed: cannot be replayed


async def replay_dead_letters(
    redis: Redis, pool, partitions: int, dry_run: bool = False, page_size: int = 200
) -> ReplaySummary:
    """Send dead-letters back to their partition, oldest first (RF-30 to RF-32).

    An entry is skipped as superseded when the user already has a later event applied
    on the same movie (D-25). The others are republished with a new id, so they count
    as the most recent (D-26); republishing and removing from the dead-letters happen in
    one Redis transaction, so a crash in between neither duplicates nor loses one. If a
    replayed event fails again, the worker dead-letters it with its new reason.
    """
    summary = ReplaySummary()
    # Only the entries that exist now: the worker dead-letters some republished events
    # again while this runs, and those belong to the next replay, not to this one.
    newest = await redis.xrevrange(DEAD_LETTER_STREAM, count=1)
    if not newest:
        return summary
    end = _text(newest[0][0])
    start = "-"
    while True:
        page = await redis.xrange(DEAD_LETTER_STREAM, min=start, max=end, count=page_size)
        if not page:
            return summary
        start = "(" + _text(page[-1][0])
        entries = []
        for dead_id, raw in page:
            fields = {_text(k): _text(v) for k, v in raw.items()}
            try:
                event = int(fields["user_id"]), int(fields["movie_id"]), EventType(fields["type"])
            except (KeyError, ValueError):
                summary.kept += 1
                continue
            entries.append((dead_id, fields.get("source_id", "0-0"), *event))
        if not entries:
            continue

        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user_id, movie_id, last_event_id FROM user_movie_last_event
                WHERE (user_id, movie_id) IN (SELECT * FROM unnest($1::bigint[], $2::bigint[]))
                """,
                [e[2] for e in entries],
                [e[3] for e in entries],
            )
        last = {(r["user_id"], r["movie_id"]): r["last_event_id"] for r in rows}

        for dead_id, source_id, user_id, movie_id, kind in entries:
            later = last.get((user_id, movie_id))
            if later is not None and id_key(later) > id_key(source_id):
                summary.superseded += 1
                log.info(
                    "dead-letter %s superseded by %s%s",
                    source_id,
                    later,
                    "" if dry_run else "; dropped",
                )
                if not dry_run:
                    await redis.xdel(DEAD_LETTER_STREAM, dead_id)
                continue
            summary.republished += 1
            if not dry_run:
                async with redis.pipeline(transaction=True) as pipe:
                    pipe.xadd(
                        stream_for(user_id, partitions),
                        {"user_id": user_id, "movie_id": movie_id, "type": kind.value},
                        maxlen=STREAM_MAXLEN,
                        approximate=True,
                    )
                    pipe.xdel(DEAD_LETTER_STREAM, dead_id)
                    await pipe.execute()
