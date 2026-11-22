"""Taste worker: consumes interaction events and keeps each user's taste vector fresh.

For every batch read from a partition stream:

1. events are grouped by user, keeping their order;
2. users are processed concurrently, each in one transaction that holds an
   advisory lock on the user, writes the interactions and applies the Rocchio
   deltas in O(1) per event;
3. the new centroid is published to Redis for the Go read service;
4. entries are acknowledged only after their transaction committed.

Delivery is at least once. Each user's state stores the last stream id applied,
so a redelivered event is skipped instead of counted twice. While a partition has
failed entries, only its pending entries are retried, so a user's later events
can never be applied before an earlier one. An entry that keeps failing goes to
the dead-letter stream after ``MAX_ATTEMPTS``.

    uv run python -m recsys.worker                 # all partitions
    uv run python -m recsys.worker --partitions 0-3
    uv run python -m recsys.worker --rebuild       # recompute every user from scratch
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from collections import defaultdict

import asyncpg
import numpy as np
from pgvector.asyncpg import register_vector
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from recsys.config import get_settings
from recsys.events import (
    CONSUMER_GROUP,
    DEAD_LETTER_STREAM,
    Event,
    id_key,
    parse_event,
)
from recsys.logs import configure_logging
from recsys.rocchio import EventType, Membership, TasteState, recompute
from recsys.taste_store import load_state, publish_centroid, save_state

log = logging.getLogger("recsys.worker")

MAX_ATTEMPTS = 5
RETRY_DELAY_SECONDS = 1.0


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


async def rebuild_users(pool: asyncpg.Pool, redis: Redis, user_ids, dim: int) -> int:
    """Used after movies gain an embedding, so users who already rated them count them."""

    async def one(user_id: int) -> None:
        async with pool.acquire() as conn, conn.transaction():
            state = await rebuild_user(conn, user_id, dim)
        await publish_centroid(redis, user_id, state)

    user_ids = list(user_ids)
    await asyncio.gather(*(one(u) for u in user_ids))
    return len(user_ids)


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
    ) -> None:
        self._pool = pool
        self._redis = redis
        self._dim = dim
        self._partitions = partitions
        self._total = total_partitions
        self._batch = batch_size
        self._block_ms = block_ms
        self._attempts: dict[str, int] = defaultdict(int)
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
        await asyncio.gather(*(self._consume(p, stop) for p in self._partitions))

    async def _consume(self, partition: int, stop: asyncio.Event) -> None:
        stream = f"events:{partition}"
        # One fixed consumer name per partition: after a restart it gets its own
        # pending entries back, which are read first ("0") before new ones (">").
        consumer = f"partition-{partition}"
        cursor = "0"
        while not stop.is_set():
            response = await self._redis.xreadgroup(
                CONSUMER_GROUP,
                consumer,
                {stream: cursor},
                count=self._batch,
                block=None if cursor == "0" else self._block_ms,
            )
            entries = response[0][1] if response else []
            if cursor == "0" and not entries:
                cursor = ">"  # nothing pending, switch to new entries
                continue
            if not entries:
                continue
            failed = await self.handle_batch(stream, entries)
            if failed:
                cursor = "0"
                await asyncio.sleep(RETRY_DELAY_SECONDS)
            elif cursor == "0":
                continue  # keep draining pending entries

    async def handle_batch(self, stream: str, entries) -> bool:
        """Process one batch. Returns True when some entries must be retried."""
        by_user: dict[int, list[Event]] = defaultdict(list)
        to_ack: list[str] = []
        for raw_id, fields in entries:
            try:
                event = parse_event(raw_id, fields)
            except (KeyError, ValueError) as exc:
                await self._dead_letter(stream, raw_id, fields, f"malformed: {exc}")
                to_ack.append(raw_id)
                continue
            by_user[event.user_id].append(event)

        results = await asyncio.gather(
            *(self._process_user(uid, events) for uid, events in by_user.items()),
            return_exceptions=True,
        )

        failed = False
        for (user_id, events), result in zip(by_user.items(), results, strict=True):
            ids = [e.stream_id for e in events]
            if not isinstance(result, BaseException):
                to_ack.extend(ids)
                for i in ids:
                    self._attempts.pop(i, None)
                self.processed += len(ids)
                continue
            first = ids[0]
            self._attempts[first] += 1
            if self._attempts[first] >= MAX_ATTEMPTS:
                log.error("user %s: event %s dead-lettered: %s", user_id, first, result)
                head = events[0]
                await self._dead_letter(
                    stream,
                    first,
                    {"user_id": head.user_id, "movie_id": head.movie_id, "type": head.type.value},
                    repr(result),
                )
                self._attempts.pop(first, None)
                to_ack.append(first)
                # The user's later events were not applied; retry them without the poison one.
            else:
                log.warning("user %s: attempt %d failed: %s", user_id, self._attempts[first], result)
            failed = True

        if to_ack:
            await self._redis.xack(stream, CONSUMER_GROUP, *to_ack)
        return failed

    async def _process_user(self, user_id: int, events: list[Event]) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            state = await apply_user_events(conn, user_id, events, self._dim)
        # Published even when every event was a redelivery: the previous attempt may
        # have committed and then failed before reaching Redis.
        await publish_centroid(self._redis, user_id, state)

    async def _dead_letter(self, stream: str, entry_id, fields, error: str) -> None:
        payload = {k if isinstance(k, str) else k.decode(): v for k, v in (fields or {}).items()}
        payload.update({"source_stream": stream, "source_id": str(entry_id), "error": error[:500]})
        await self._redis.xadd(DEAD_LETTER_STREAM, payload)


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
    args = parser.parse_args()

    configure_logging()
    settings = get_settings()
    pool = await asyncpg.create_pool(settings.database_url, init=register_vector, max_size=20)
    redis = Redis.from_url(settings.redis_url)
    try:
        if args.rebuild:
            async with pool.acquire() as conn:
                users = [r["id"] for r in await conn.fetch("SELECT id FROM users")]
            count = await rebuild_users(pool, redis, users, settings.embedding_dim)
            log.info("rebuilt %d users", count)
            return

        partitions = parse_partitions(args.partitions, settings.event_partitions)
        worker = TasteWorker(
            pool, redis, settings.embedding_dim, partitions, settings.event_partitions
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
        await redis.aclose()
        await pool.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
