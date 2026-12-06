"""Load test of the taste worker: freshness p95 (spec 002 · RNF-1, D-31).

Creates temporary users named loadtest-<run>-<n>, publishes events straight to the
partition streams at a fixed rate (the API of spec 003 does not exist yet), and reads the
latency the worker records for each event applied (worker:latency_ms). A sample of users
is compared with a recompute from scratch (RNF-3). At the end it waits until the worker
has nothing pending and deletes its users, their data (cascade) and their vectors.

The worker must be running (docker compose up -d worker). From services/recsys:

    uv run python scripts/load_worker.py                     # 200 events/s, 60 s, 1000 users
    uv run python scripts/load_worker.py --rate 50 --seconds 10 --users 100

Pacing sleeps on purpose: this is a load generator, not part of the service, so
constitution #3 (no fixed waits to control pace) does not apply to it.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import time

import asyncpg
import numpy as np
from pgvector.asyncpg import register_vector
from redis.asyncio import Redis

from recsys.config import get_settings
from recsys.events import CONSUMER_GROUP, publish
from recsys.rocchio import EventType, recompute
from recsys.taste_store import redis_key
from recsys.worker import LATENCY_KEY, fetch_vectors, load_membership, load_state

KINDS = [EventType.FAVORITE_ON, EventType.WATCHED, EventType.WATCHED, EventType.DISLIKE_ON,
         EventType.FAVORITE_OFF]
SAMPLE = 20


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q / 100 * (len(ordered) - 1)))]


async def nothing_pending(redis: Redis, partitions: int) -> bool:
    for p in range(partitions):
        for group in await redis.xinfo_groups(f"events:{p}"):
            if group["name"] in (CONSUMER_GROUP, CONSUMER_GROUP.encode()) and (
                group["pending"] or group.get("lag")
            ):
                return False
    return True


async def matches_recompute(pool, redis: Redis, user_id: int, dim: int) -> bool:
    async with pool.acquire() as conn, conn.transaction():
        state, window, _ = await load_state(conn, user_id, dim)
        membership = await load_membership(conn, user_id, window)
        ids = membership.favorites | membership.dislikes | set(membership.window)
        expected = recompute(membership, await fetch_vectors(conn, ids), dim)
    stored = await redis.get(redis_key(user_id))
    want = expected.centroid()
    same_state = np.allclose(state.pos_sum, expected.pos_sum, atol=1e-9) and np.allclose(
        state.neg_sum, expected.neg_sum, atol=1e-9
    )
    if want is None:
        return same_state and stored is None
    return same_state and stored is not None and np.allclose(
        np.frombuffer(stored, dtype="<f4"), want, atol=1e-6
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rate", type=int, default=200, help="events per second")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--users", type=int, default=1000)
    args = parser.parse_args()

    settings = get_settings()
    run = f"loadtest-{int(time.time())}"
    pool = await asyncpg.create_pool(settings.database_url, init=register_vector, max_size=10)
    redis = Redis.from_url(settings.redis_url)
    users: list[int] = []
    try:
        async with pool.acquire() as conn:
            users = [r["id"] for r in await conn.fetch(
                "INSERT INTO users (username, password_hash) "
                "SELECT $1 || '-' || n, 'x' FROM generate_series(1, $2) AS n RETURNING id",
                run, args.users,
            )]
            movies = [r["id"] for r in await conn.fetch(
                "SELECT id FROM movies WHERE embedding IS NOT NULL"
            )]
        await redis.delete(LATENCY_KEY)
        print(f"{run}: {len(users)} users, {len(movies)} movies, "
              f"{args.rate} events/s for {args.seconds} s")

        total = args.rate * args.seconds
        start = time.monotonic()
        sent = 0
        while sent < total:
            user = random.choice(users)
            for _ in range(min(random.choice([1, 1, 2, 3]), total - sent)):  # bursts per user
                delay = start + sent / args.rate - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                await publish(redis, user, random.choice(movies), random.choice(KINDS),
                              settings.event_partitions)
                sent += 1
        print(f"published {sent} events in {time.monotonic() - start:.1f} s")

        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not await nothing_pending(
            redis, settings.event_partitions
        ):
            await asyncio.sleep(0.2)
        latencies = [float(v) for v in await redis.lrange(LATENCY_KEY, 0, -1)]
        print(f"applied {len(latencies)} of {sent}")
        if latencies:
            print("latency ms: " + " · ".join(
                f"p{q} {percentile(latencies, q):.0f}" for q in (50, 95, 99)
            ) + f" · max {max(latencies):.0f}")
            print("RNF-1 p95 <= 2000 ms: " + ("OK" if percentile(latencies, 95) <= 2000 else "FAILED"))

        sample = random.sample(users, min(SAMPLE, len(users)))
        good = [await matches_recompute(pool, redis, u, settings.embedding_dim) for u in sample]
        print(f"RNF-3 sample: {sum(good)} of {len(sample)} users equal to a recompute")
    finally:
        if not await nothing_pending(redis, settings.event_partitions):
            print("warning: the worker still has pending events; deleting the users may "
                  "dead-letter them")
        async with pool.acquire() as conn:
            deleted = await conn.execute("DELETE FROM users WHERE username LIKE $1", f"{run}-%")
        if users:
            await redis.delete(*(redis_key(u) for u in users))
        print(f"cleanup: {deleted.split()[-1]} users deleted with their data and vectors")
        await redis.aclose()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
