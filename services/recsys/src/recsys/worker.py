"""Taste worker: consumes interaction events and keeps each user's taste vector fresh.

For every batch read from a partition stream:

1. events are grouped by user, keeping their order;
2. users are processed concurrently, each in one transaction that holds an
   advisory lock on the user, writes the interactions and applies the Rocchio
   deltas in O(1) per event;
3. the new centroid is published to Redis for the Go read service;
4. entries are acknowledged only after their transaction committed.

Delivery is at least once. Each user's state stores the last stream id applied,
so a redelivered event is skipped instead of counted twice.

When a user's transaction fails, only that user is set aside until a growing delay
passes (``recsys.retry``); the partition keeps reading and applying other users. New
events of a user set aside stay pending behind the failed one, and are retried
together and in order once the user is due, so a later event can never be applied
before an earlier one. An entry that keeps failing goes to the dead-letter stream
after ``MAX_ATTEMPTS``, counted in Redis so a restart does not reset it.

    uv run python -m recsys.worker                 # all partitions
    uv run python -m recsys.worker --partitions 0-3
    uv run python -m recsys.worker --rebuild       # recompute every user from scratch
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import logging
import signal
import time
from collections import defaultdict
from collections.abc import Callable

import asyncpg
import httpx
import numpy as np
from pgvector.asyncpg import register_vector
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from recsys.alerts import send_alert
from recsys.config import get_settings
from recsys.dead_letters import (
    FAILED,
    MALFORMED,
    MISSING_REFERENCE,
    DeadLetterAlerts,
    dead_letter_entry,
    replay_dead_letters,
)
from recsys.events import (
    CONSUMER_GROUP,
    DEAD_LETTER_STREAM,
    Event,
    id_key,
    parse_event,
)
from recsys.logs import configure_logging
from recsys.retry import AttemptLog, backoff_delay
from recsys.rocchio import EventType, Membership, TasteState, recompute
from recsys.taste_store import load_state, publish_centroid, redis_key, save_state

log = logging.getLogger("recsys.worker")

MAX_ATTEMPTS = 5
LATENCY_KEY = "worker:latency_ms"
LATENCY_SAMPLES = 100_000  # enough for a 60 s load test at 200 events/s, many times over


def to_vector(embedding) -> np.ndarray:
    if hasattr(embedding, "to_numpy"):
        embedding = embedding.to_numpy()
    return np.asarray(embedding, dtype=np.float64)


async def fetch_vectors(conn, movie_ids) -> dict[int, np.ndarray]:
    if not movie_ids:
        return {}
    rows = await conn.fetch(
        "SELECT id, embedding FROM movies WHERE id = ANY($1) AND embedding IS NOT NULL",
        list(movie_ids),
    )
    return {r["id"]: to_vector(r["embedding"]) for r in rows}


async def load_membership(conn, user_id: int, window: list[int]) -> Membership:
    favorites = await conn.fetch("SELECT movie_id FROM favorites WHERE user_id = $1", user_id)
    dislikes = await conn.fetch("SELECT movie_id FROM dislikes WHERE user_id = $1", user_id)
    return Membership(
        favorites={r["movie_id"] for r in favorites},
        dislikes={r["movie_id"] for r in dislikes},
        window=list(window),
    )


async def record_interaction(conn, event: Event) -> None:
    user, movie = event.user_id, event.movie_id
    if event.type is EventType.FAVORITE_ON:
        await conn.execute(
            "INSERT INTO favorites (user_id, movie_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            user,
            movie,
        )
        await conn.execute("DELETE FROM dislikes WHERE user_id = $1 AND movie_id = $2", user, movie)
    elif event.type is EventType.DISLIKE_ON:
        await conn.execute(
            "INSERT INTO dislikes (user_id, movie_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
            user,
            movie,
        )
        await conn.execute("DELETE FROM favorites WHERE user_id = $1 AND movie_id = $2", user, movie)
    elif event.type is EventType.FAVORITE_OFF:
        await conn.execute("DELETE FROM favorites WHERE user_id = $1 AND movie_id = $2", user, movie)
    elif event.type is EventType.DISLIKE_OFF:
        await conn.execute("DELETE FROM dislikes WHERE user_id = $1 AND movie_id = $2", user, movie)
    elif event.type is EventType.WATCHED:
        await conn.execute(
            "INSERT INTO watch_events (user_id, movie_id, watched_at) VALUES ($1, $2, $3)",
            user,
            movie,
            event.occurred_at,
        )
    # Spec 002 · RF-31: lets a replayed dead-letter know a later event superseded it.
    await conn.execute(
        """
        INSERT INTO user_movie_last_event (user_id, movie_id, last_event_id)
        VALUES ($1, $2, $3)
        ON CONFLICT (user_id, movie_id) DO UPDATE SET last_event_id = EXCLUDED.last_event_id
        """,
        user,
        movie,
        event.stream_id,
    )


async def apply_user_events(conn, user_id: int, events: list[Event], dim: int) -> TasteState:
    """Apply one user's events in order. Must run inside a transaction."""
    state, window, last_id = await load_state(conn, user_id, dim)
    membership = await load_membership(conn, user_id, window)

    deltas = []
    applied_up_to = None
    for event in events:
        if last_id is not None and id_key(event.stream_id) <= id_key(last_id):
            continue  # redelivery of an event already applied
        await record_interaction(conn, event)
        deltas.extend(membership.apply(event.type, event.movie_id))
        applied_up_to = event.stream_id

    if applied_up_to is not None:
        vectors = await fetch_vectors(conn, {d.movie_id for d in deltas})
        state.apply(deltas, vectors)
        await save_state(conn, user_id, state, membership.window, applied_up_to)
    return state


async def rebuild_user(conn, user_id: int, dim: int) -> TasteState:
    """Recompute a user's state from the stored interactions. Must run in a transaction."""
    _, window, _ = await load_state(conn, user_id, dim)
    membership = await load_membership(conn, user_id, window)
    candidates = membership.favorites | membership.dislikes | set(membership.window)
    state = recompute(membership, await fetch_vectors(conn, candidates), dim)
    await save_state(conn, user_id, state, membership.window)
    return state


REBUILD_CONCURRENCY = 20  # the worker's pool size: one connection per user at most


async def rebuild_users(
    pool: asyncpg.Pool, redis: Redis, user_ids, dim: int, concurrency: int = REBUILD_CONCURRENCY
) -> int:
    """Recompute and republish these users (RF-17, RF-33), at most ``concurrency`` at once.

    Each user takes the same advisory lock as event processing, so a rebuild and an
    event of the same user never interleave (RF-34).
    """
    limit = asyncio.Semaphore(concurrency)

    async def one(user_id: int) -> None:
        async with limit:
            async with pool.acquire() as conn, conn.transaction():
                state = await rebuild_user(conn, user_id, dim)
            await publish_centroid(redis, user_id, state)

    user_ids = list(user_ids)
    await asyncio.gather(*(one(u) for u in user_ids))
    return len(user_ids)


async def rebuild_all(pool: asyncpg.Pool, redis: Redis, dim: int) -> int:
    """Rebuild every user from Postgres and drop vectors of users that no longer exist.

    RF-33, D-29. A vector is only dropped if its user is missing when checked at the end,
    so a user who signs up while the rebuild runs keeps the vector the worker published.
    """
    async with pool.acquire() as conn:
        users = [r["id"] for r in await conn.fetch("SELECT id FROM users")]
    count = await rebuild_users(pool, redis, users, dim)

    known = set(users)
    candidates = []
    async for key in redis.scan_iter(match=redis_key("*"), count=1000):
        suffix = (key.decode() if isinstance(key, bytes) else key).rsplit(":", 1)[-1]
        if suffix.isdigit() and int(suffix) not in known:
            candidates.append(int(suffix))
    if candidates:
        async with pool.acquire() as conn:
            alive = {
                r["id"]
                for r in await conn.fetch("SELECT id FROM users WHERE id = ANY($1)", candidates)
            }
        orphans = [redis_key(u) for u in candidates if u not in alive]
        if orphans:
            await redis.delete(*orphans)
            log.info("rebuild removed %d vectors of users that no longer exist", len(orphans))
    return count


async def users_referencing(conn, movie_ids) -> list[int]:
    rows = await conn.fetch(
        """
        SELECT user_id FROM favorites WHERE movie_id = ANY($1)
        UNION SELECT user_id FROM dislikes WHERE movie_id = ANY($1)
        UNION SELECT user_id FROM user_taste_state WHERE window_ids && $1::bigint[]
        """,
        list(movie_ids),
    )
    return [r["user_id"] for r in rows]


class TasteWorker:
    def __init__(
        self,
        pool: asyncpg.Pool,
        redis: Redis,
        dim: int,
        partitions: list[int],
        total_partitions: int,
        batch_size: int = 200,
        block_ms: int = 2000,
        clock: Callable[[], float] = time.monotonic,
        alerts: DeadLetterAlerts | None = None,
    ) -> None:
        self._pool = pool
        self._redis = redis
        self._dim = dim
        self._partitions = partitions
        self._total = total_partitions
        self._batch = batch_size
        self._block_ms = block_ms
        self._clock = clock
        self._alerts = alerts
        self._dead_in_batch = False
        self._attempts = AttemptLog(redis)
        # stream -> user -> monotonic time when the user may be retried. In memory only:
        # after a restart every pending entry is retried first anyway (RF-8).
        self._waiting: dict[str, dict[int, float]] = defaultdict(dict)
        self.processed = 0

    async def setup(self) -> None:
        for p in self._partitions:
            try:
                await self._redis.xgroup_create(
                    f"events:{p}", CONSUMER_GROUP, id="0", mkstream=True
                )
            except ResponseError as exc:
                if "BUSYGROUP" not in str(exc):
                    raise

    async def run(self, stop: asyncio.Event) -> None:
        await self.setup()
        tasks = [self._consume(p, stop) for p in self._partitions]
        if self._alerts is not None:
            tasks.append(self._alerts.run(stop))
        await asyncio.gather(*tasks)

    async def _consume(self, partition: int, stop: asyncio.Event) -> None:
        stream = f"events:{partition}"
        waiting = self._waiting[stream]
        await self.drain_pending(stream)  # entries left pending by a previous run first
        while not stop.is_set():
            block_ms = self._block_ms
            if waiting:
                due_in = min(waiting.values()) - self._clock()
                if due_in <= 0:
                    await self.drain_pending(stream)
                    continue
                # A deadline for the read, not a pause: new entries still arrive at once.
                block_ms = max(1, min(block_ms, int(due_in * 1000)))
            response = await self._redis.xreadgroup(
                CONSUMER_GROUP,
                consumer_for(stream),
                {stream: ">"},
                count=self._batch,
                block=block_ms,
            )
            entries = response[0][1] if response else []
            if entries:
                await self.handle_batch(stream, entries)

    async def drain_pending(self, stream: str) -> None:
        """Retry this partition's pending entries whose user is due, oldest first.

        Reads the pending list page by page. Users still waiting are skipped, and their
        entries stay pending.
        """
        waiting = self._waiting[stream]
        due = {user for user, at in waiting.items() if at <= self._clock()}
        cursor = "0"
        while True:
            response = await self._redis.xreadgroup(
                CONSUMER_GROUP, consumer_for(stream), {stream: cursor}, count=self._batch
            )
            entries = response[0][1] if response else []
            if not entries:
                break
            due -= {user_of(fields) for _, fields in entries}
            await self.handle_batch(stream, entries, retrying=True)
            last = entries[-1][0]
            cursor = last.decode() if isinstance(last, bytes) else last
        # A due user with nothing pending (its last entry was dead-lettered) is done;
        # left in ``waiting`` it would make the loop re-read the pending list forever.
        for user in due:
            waiting.pop(user, None)

    def waiting(self, stream: str) -> dict[int, float]:
        """Users of ``stream`` set aside after a failure, with the time they are due."""
        return dict(self._waiting[stream])

    async def handle_batch(self, stream: str, entries, retrying: bool = False) -> bool:
        """Process one batch. Returns True when some user failed and must be retried.

        ``retrying`` is set when the batch comes from the pending list. New entries
        (``retrying`` False) of a user that is waiting are never applied: the user's
        earlier failed entry has to go first.
        """
        waiting = self._waiting[stream]
        now = self._clock()
        by_user: dict[int, list[Event]] = defaultdict(list)
        to_ack: list[str] = []
        for raw_id, fields in entries:
            try:
                event = parse_event(raw_id, fields)
            except (KeyError, ValueError) as exc:
                await self._dead_letter(stream, raw_id, fields, MALFORMED, repr(exc), 1)
                to_ack.append(raw_id)
                continue
            by_user[event.user_id].append(event)

        runnable = {
            user_id: events
            for user_id, events in by_user.items()
            if user_id not in waiting or (retrying and waiting[user_id] <= now)
        }
        await self._set_aside_missing_references(stream, runnable, to_ack)
        results = await asyncio.gather(
            *(self._process_user(uid, events) for uid, events in runnable.items()),
            return_exceptions=True,
        )

        failed = False
        applied_ms: list[int] = []  # publish time of each event applied with success
        for (user_id, events), result in zip(runnable.items(), results, strict=True):
            ids = [e.stream_id for e in events]
            if not isinstance(result, BaseException):
                to_ack.extend(ids)
                applied_ms.extend(id_key(i)[0] for i in ids)
                if waiting.pop(user_id, None) is not None or retrying:
                    await self._attempts.clear(stream, ids)
                self.processed += len(ids)
                continue
            failed = True
            head = events[0]
            attempts = await self._attempts.record_failure(stream, head.stream_id)
            if attempts >= MAX_ATTEMPTS:
                log.error("user %s: event %s dead-lettered: %s", user_id, head.stream_id, result)
                await self._dead_letter(
                    stream, head.stream_id, event_fields(head), FAILED, repr(result), attempts
                )
                to_ack.append(head.stream_id)
                await self._attempts.clear(stream, [head.stream_id])
                waiting[user_id] = now  # retry the user's later events right away
            else:
                waiting[user_id] = now + backoff_delay(attempts)
                log.warning("user %s: attempt %d failed: %s", user_id, attempts, result)

        if to_ack:
            await self._redis.xack(stream, CONSUMER_GROUP, *to_ack)
        if applied_ms:
            await self._record_latency(applied_ms)
        if self._alerts is not None and self._dead_in_batch:
            self._dead_in_batch = False
            await self._alerts.flush()  # one alert for the whole batch (RF-27, RF-28)
        return failed

    async def _record_latency(self, published_ms: list[int]) -> None:
        """Milliseconds from publish to published vector, for the load test (RNF-1, D-31).

        Recorded after the vectors were published, in a capped list: one round trip per
        batch. Stream ids carry the publish time.
        """
        now_ms = time.time() * 1000
        async with self._redis.pipeline(transaction=False) as pipe:
            pipe.lpush(LATENCY_KEY, *(f"{now_ms - ms:.1f}" for ms in published_ms))
            pipe.ltrim(LATENCY_KEY, 0, LATENCY_SAMPLES - 1)
            await pipe.execute()

    async def _process_user(self, user_id: int, events: list[Event]) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            state = await apply_user_events(conn, user_id, events, self._dim)
        # Published even when every event was a redelivery: the previous attempt may
        # have committed and then failed before reaching Redis.
        await publish_centroid(self._redis, user_id, state)

    async def _set_aside_missing_references(
        self, stream: str, runnable: dict[int, list[Event]], to_ack: list[str]
    ) -> None:
        """Dead-letter at once the events whose user or movie does not exist (RF-25).

        Checked before the transaction because removing a favorite or a dislike inserts
        nothing, so a missing movie would never raise a foreign key error. Modifies
        ``runnable`` in place; a user left without events is no longer waiting.
        """
        events = [e for evs in runnable.values() for e in evs]
        if not events:
            return
        async with self._pool.acquire() as conn:
            users = await conn.fetch(
                "SELECT id FROM users WHERE id = ANY($1)", list({e.user_id for e in events})
            )
            movies = await conn.fetch(
                "SELECT id FROM movies WHERE id = ANY($1)", list({e.movie_id for e in events})
            )
        known_users = {r["id"] for r in users}
        known_movies = {r["id"] for r in movies}
        for user_id in list(runnable):
            keep = []
            for event in runnable[user_id]:
                if event.user_id in known_users and event.movie_id in known_movies:
                    keep.append(event)
                    continue
                missing = "user" if event.user_id not in known_users else "movie"
                log.error("user %s: event %s refers to a missing %s", user_id, event.stream_id, missing)
                await self._dead_letter(
                    stream,
                    event.stream_id,
                    event_fields(event),
                    MISSING_REFERENCE,
                    f"{missing} does not exist",
                    1,
                )
                await self._attempts.clear(stream, [event.stream_id])
                to_ack.append(event.stream_id)
            if keep:
                runnable[user_id] = keep
            else:
                del runnable[user_id]
                self._waiting[stream].pop(user_id, None)

    async def _dead_letter(
        self, stream: str, entry_id, fields, reason: str, error: str, attempts: int
    ) -> None:
        entry = dead_letter_entry(
            fields, stream=stream, entry_id=entry_id, reason=reason, error=error, attempts=attempts
        )
        await self._redis.xadd(DEAD_LETTER_STREAM, entry)
        if self._alerts is not None:
            user, movie = entry.get("user_id"), entry.get("movie_id")
            example = None
            if user is not None and movie is not None:
                example = f"usuario {_text(user)}, película {_text(movie)}"
            await self._alerts.record(reason, example)
            self._dead_in_batch = True


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def event_fields(event: Event) -> dict:
    return {"user_id": event.user_id, "movie_id": event.movie_id, "type": event.type.value}


def user_of(fields) -> int | None:
    """User id of a raw entry, or None when it is malformed."""
    for key, value in (fields or {}).items():
        if (key.decode() if isinstance(key, bytes) else key) == "user_id":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def consumer_for(stream: str) -> str:
    """One fixed consumer per partition: after a restart it gets its own pending back."""
    return f"partition-{stream.rsplit(':', 1)[-1]}"


def parse_partitions(spec: str | None, total: int) -> list[int]:
    if not spec:
        return list(range(total))
    result: set[int] = set()
    for part in spec.split(","):
        if "-" in part:
            lo, hi = part.split("-")
            result.update(range(int(lo), int(hi) + 1))
        else:
            result.add(int(part))
    if not result or max(result) >= total or min(result) < 0:
        raise ValueError(f"partitions must be within 0..{total - 1}")
    return sorted(result)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Apply interaction events to taste vectors")
    parser.add_argument("--partitions", help="e.g. 0-3 or 0,2,5 (default: all)")
    parser.add_argument("--rebuild", action="store_true", help="recompute every user and exit")
    parser.add_argument("--replay", action="store_true", help="replay dead-letters and exit")
    parser.add_argument("--dry-run", action="store_true", help="with --replay: only report")
    args = parser.parse_args()

    configure_logging()
    settings = get_settings()
    pool = await asyncpg.create_pool(settings.database_url, init=register_vector, max_size=20)
    redis = Redis.from_url(settings.redis_url)
    http = httpx.AsyncClient()
    try:
        if args.rebuild:
            count = await rebuild_all(pool, redis, settings.embedding_dim)
            log.info("rebuilt %d users", count)
            return
        if args.replay:
            summary = await replay_dead_letters(
                redis, pool, settings.event_partitions, dry_run=args.dry_run
            )
            log.info(
                "%sreplay: %d republished, %d superseded, %d kept (malformed)",
                "dry-run " if args.dry_run else "",
                summary.republished,
                summary.superseded,
                summary.kept,
            )
            return

        partitions = parse_partitions(args.partitions, settings.event_partitions)
        alerts = None
        if settings.telegram_bot_token and settings.telegram_chat_id:
            send = functools.partial(
                send_alert, http, settings.telegram_bot_token, settings.telegram_chat_id
            )
            alerts = DeadLetterAlerts(redis, send, settings.alert_interval_seconds)
        else:
            log.warning("Telegram is not configured; dead-letters will not be alerted")
        worker = TasteWorker(
            pool,
            redis,
            settings.embedding_dim,
            partitions,
            settings.event_partitions,
            alerts=alerts,
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # Windows: Ctrl+C raises KeyboardInterrupt instead
                pass
        log.info("consuming partitions %s", partitions)
        await worker.run(stop)
    finally:
        await http.aclose()
        await redis.aclose()
        await pool.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
