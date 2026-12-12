"""Worker tests against the real Postgres and Redis from docker-compose.

They use Redis database 15 and temporary users and movies that are deleted at the
end, so they never touch real data. Skipped when the services are not running.
"""

import asyncio
import uuid
from collections import defaultdict

import asyncpg
import numpy as np
import pytest
from pgvector.asyncpg import register_vector
from redis.asyncio import Redis

from recsys import worker as worker_module
from recsys.config import get_settings
from recsys.events import CONSUMER_GROUP, DEAD_LETTER_STREAM, publish, stream_for
from recsys.retry import MAX_DELAY
from recsys.rocchio import EventType, recompute
from recsys.taste_store import redis_key
from recsys.worker import (
    MAX_ATTEMPTS,
    TasteWorker,
    load_membership,
    rebuild_users,
    users_referencing,
)

PARTITIONS = 4
DIM = get_settings().embedding_dim
TEST_REDIS_DB = 15


def redis_test_url() -> str:
    base = get_settings().redis_url.rsplit("/", 1)[0]
    return f"{base}/{TEST_REDIS_DB}"


class Env:
    """Pool, Redis and cleanup of everything a test created."""

    def __init__(self, pool, redis):
        self.pool = pool
        self.redis = redis
        self.users: list[int] = []
        self.movies: list[int] = []

    async def new_user(self) -> int:
        async with self.pool.acquire() as conn:
            user_id = await conn.fetchval(
                "INSERT INTO users (username, password_hash) VALUES ($1, 'x') RETURNING id",
                f"test-{uuid.uuid4().hex[:12]}",
            )
        self.users.append(user_id)
        return user_id

    async def embedded_movies(self, n: int) -> list[int]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id FROM movies WHERE embedding IS NOT NULL ORDER BY id LIMIT $1", n
            )
        if len(rows) < n:
            pytest.skip("run the ingestion first: not enough embedded movies")
        return [r["id"] for r in rows]

    async def movie_without_vector(self) -> int:
        async with self.pool.acquire() as conn:
            movie_id = await conn.fetchval(
                """
                INSERT INTO movies (tmdb_id, slug, title)
                VALUES ($1, $2, 'Test movie') RETURNING id
                """,
                -int(uuid.uuid4().int % 1_000_000_000),
                f"test-{uuid.uuid4().hex[:12]}",
            )
        self.movies.append(movie_id)
        return movie_id

    def worker(self, **kwargs) -> TasteWorker:
        return TasteWorker(self.pool, self.redis, DIM, list(range(PARTITIONS)), PARTITIONS, **kwargs)

    async def read_batch(self, user_id: int):
        """Read new entries of the user's partition the way the worker does."""
        stream = stream_for(user_id, PARTITIONS)
        response = await self.redis.xreadgroup(
            CONSUMER_GROUP, f"partition-{stream.split(':')[1]}", {stream: ">"}, count=1000
        )
        return stream, (response[0][1] if response else [])

    async def expected_state(self, user_id: int):
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT window_ids FROM user_taste_state WHERE user_id = $1", user_id
            )
            membership = await load_membership(conn, user_id, list(row["window_ids"]) if row else [])
            ids = membership.favorites | membership.dislikes | set(membership.window)
            vectors = await worker_module.fetch_vectors(conn, ids)
        return membership, recompute(membership, vectors, DIM)

    async def stored_centroid(self, user_id: int):
        raw = await self.redis.get(redis_key(user_id))
        return None if raw is None else np.frombuffer(raw, dtype="<f4")

    async def close(self):
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM users WHERE id = ANY($1)", self.users)
            await conn.execute("DELETE FROM movies WHERE id = ANY($1)", self.movies)
        await self.redis.flushdb()
        await self.redis.aclose()
        await self.pool.close()


def run(test):
    """Run an async test body with a fresh environment."""

    async def wrapper():
        try:
            pool = await asyncpg.create_pool(
                get_settings().database_url, init=register_vector, max_size=20, timeout=3
            )
            redis = Redis.from_url(redis_test_url())
            await redis.ping()
        except (OSError, asyncpg.PostgresError, Exception) as exc:  # noqa: BLE001
            pytest.skip(f"services not running: {exc}")
        await redis.flushdb()
        env = Env(pool, redis)
        try:
            await env.worker().setup()
            await test(env)
        finally:
            await env.close()

    asyncio.run(wrapper())


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(worker_module, "backoff_delay", lambda attempt: 0.0)


def assert_matches(env_state, expected, centroid):
    np.testing.assert_allclose(env_state.pos_sum, expected.pos_sum, atol=1e-9)
    assert env_state.pos_weight == expected.pos_weight
    np.testing.assert_allclose(env_state.neg_sum, expected.neg_sum, atol=1e-9)
    assert env_state.neg_weight == expected.neg_weight
    want = expected.centroid()
    if want is None:
        assert centroid is None
    else:
        np.testing.assert_allclose(centroid, want, atol=1e-6)


async def current_state(env, user_id):
    async with env.pool.acquire() as conn, conn.transaction():
        state, window, last_id = await worker_module.load_state(conn, user_id, DIM)
    return state, window, last_id


def test_events_update_tables_state_and_redis():
    async def body(env):
        user = await env.new_user()
        a, b, c = await env.embedded_movies(3)
        for event, movie in [
            (EventType.FAVORITE_ON, a),
            (EventType.WATCHED, b),
            (EventType.DISLIKE_ON, c),
            (EventType.WATCHED, a),
        ]:
            await publish(env.redis, user, movie, event, PARTITIONS)

        stream, entries = await env.read_batch(user)
        assert await env.worker().handle_batch(stream, entries) is False

        membership, expected = await env.expected_state(user)
        assert membership.favorites == {a}
        assert membership.dislikes == {c}
        assert membership.window == [a, b]
        state, _, last_id = await current_state(env, user)
        assert last_id == entries[-1][0].decode()
        assert_matches(state, expected, await env.stored_centroid(user))
        async with env.pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM watch_events WHERE user_id=$1", user) == 2
        pending = await env.redis.xpending(stream, CONSUMER_GROUP)
        assert pending["pending"] == 0

    run(body)


def test_redelivered_events_are_not_counted_twice():
    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, a, EventType.WATCHED, PARTITIONS)
        stream, entries = await env.read_batch(user)

        worker = env.worker()
        await worker.handle_batch(stream, entries)
        first, _, _ = await current_state(env, user)
        await worker.handle_batch(stream, entries)  # same entries delivered again
        second, _, _ = await current_state(env, user)

        assert second.pos_weight == first.pos_weight == 2.0
        np.testing.assert_array_equal(second.pos_sum, first.pos_sum)
        async with env.pool.acquire() as conn:
            assert await conn.fetchval("SELECT count(*) FROM watch_events WHERE user_id=$1", user) == 1

    run(body)


def test_order_within_a_user_is_kept():
    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, b, EventType.DISLIKE_ON, PARTITIONS)
        await publish(env.redis, user, a, EventType.FAVORITE_OFF, PARTITIONS)
        await publish(env.redis, user, b, EventType.FAVORITE_ON, PARTITIONS)  # replaces the dislike
        stream, entries = await env.read_batch(user)
        await env.worker().handle_batch(stream, entries)

        membership, expected = await env.expected_state(user)
        assert membership.favorites == {b}
        assert membership.dislikes == set()
        state, _, _ = await current_state(env, user)
        assert_matches(state, expected, await env.stored_centroid(user))

    run(body)


def test_removing_the_last_favorite_clears_the_redis_vector():
    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        worker = env.worker()
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, b, EventType.DISLIKE_ON, PARTITIONS)
        await worker.handle_batch(*await env.read_batch(user))
        assert await env.stored_centroid(user) is not None

        await publish(env.redis, user, a, EventType.FAVORITE_OFF, PARTITIONS)
        await worker.handle_batch(*await env.read_batch(user))
        # Only a dislike is left: no positive anchors, so nothing to recommend from.
        assert await env.stored_centroid(user) is None

    run(body)


def test_many_users_in_one_batch_are_processed_concurrently_and_correctly():
    async def body(env):
        movies = await env.embedded_movies(10)
        users = [await env.new_user() for _ in range(40)]
        rng = np.random.default_rng(7)
        kinds = list(EventType)
        for _ in range(400):
            user = int(rng.choice(users))
            await publish(
                env.redis, user, int(rng.choice(movies)), kinds[rng.integers(len(kinds))], PARTITIONS
            )

        worker = env.worker()
        for p in range(PARTITIONS):
            stream = f"events:{p}"
            response = await env.redis.xreadgroup(
                CONSUMER_GROUP, f"partition-{p}", {stream: ">"}, count=1000
            )
            if response:
                assert await worker.handle_batch(stream, response[0][1]) is False
        assert worker.processed == 400

        for user in users:
            _, expected = await env.expected_state(user)
            state, _, _ = await current_state(env, user)
            assert_matches(state, expected, await env.stored_centroid(user))

    run(body)


def test_a_failing_event_is_retried_then_dead_lettered_and_later_events_still_apply(monkeypatch):
    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        bad = await publish(env.redis, user, b, EventType.FAVORITE_ON, PARTITIONS)
        fail_on(monkeypatch, {bad})
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        stream = stream_for(user, PARTITIONS)
        consumer = f"partition-{stream.split(':')[1]}"

        worker = env.worker()
        _, entries = await env.read_batch(user)
        for _ in range(MAX_ATTEMPTS):
            assert await worker.handle_batch(stream, entries, retrying=True) is True
            response = await env.redis.xreadgroup(CONSUMER_GROUP, consumer, {stream: "0"})
            entries = response[0][1]

        assert await env.redis.xlen(DEAD_LETTER_STREAM) == 1
        assert len(entries) == 1  # only the good event is left pending
        assert await worker.handle_batch(stream, entries, retrying=True) is False

        membership, _ = await env.expected_state(user)
        assert membership.favorites == {a}

    run(body)


def test_malformed_entries_go_to_the_dead_letter_stream():
    async def body(env):
        user = await env.new_user()
        stream = stream_for(user, PARTITIONS)
        await env.redis.xadd(stream, {"user_id": user, "type": "teleported"})
        _, entries = await env.read_batch(user)
        assert await env.worker().handle_batch(stream, entries) is False
        assert await env.redis.xlen(DEAD_LETTER_STREAM) == 1
        assert (await env.redis.xpending(stream, CONSUMER_GROUP))["pending"] == 0

    run(body)


def test_worker_loop_consumes_published_events():
    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        worker = env.worker(block_ms=50)
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop))

        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, b, EventType.WATCHED, PARTITIONS)
        for _ in range(100):
            if worker.processed == 2:
                break
            await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, timeout=5)

        assert worker.processed == 2
        _, expected = await env.expected_state(user)
        np.testing.assert_allclose(await env.stored_centroid(user), expected.centroid(), atol=1e-6)

    run(body)


def test_rebuild_counts_a_movie_that_got_its_vector_later():
    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        late = await env.movie_without_vector()
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, late, EventType.FAVORITE_ON, PARTITIONS)
        await env.worker().handle_batch(*await env.read_batch(user))
        before, _, _ = await current_state(env, user)
        assert before.pos_weight == 2.0  # the movie without a vector did not count

        async with env.pool.acquire() as conn:
            await conn.execute(
                "UPDATE movies SET embedding = (SELECT embedding FROM movies WHERE id = $1) WHERE id = $2",
                a,
                late,
            )
            assert user in await users_referencing(conn, [late])
        await rebuild_users(env.pool, env.redis, [user], DIM)

        after, _, _ = await current_state(env, user)
        assert after.pos_weight == 4.0
        _, expected = await env.expected_state(user)
        assert_matches(after, expected, await env.stored_centroid(user))

    run(body)


async def last_events(env, user_id) -> dict[int, str]:
    async with env.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT movie_id, last_event_id FROM user_movie_last_event WHERE user_id = $1", user_id
        )
    return {r["movie_id"]: r["last_event_id"] for r in rows}


def test_the_last_event_per_movie_is_recorded_with_the_interaction():
    """Spec 002 · T2 · RF-5, RF-31: needed to skip superseded dead-letters on replay."""

    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, b, EventType.WATCHED, PARTITIONS)
        last_a = await publish(env.redis, user, a, EventType.FAVORITE_OFF, PARTITIONS)
        stream, entries = await env.read_batch(user)
        assert await env.worker().handle_batch(stream, entries) is False

        ids = [e[0].decode() if isinstance(e[0], bytes) else e[0] for e in entries]
        assert await last_events(env, user) == {a: last_a, b: ids[1]}

    run(body)


def test_a_failed_transaction_records_no_last_event(monkeypatch):
    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        bad = await publish(env.redis, user, b, EventType.FAVORITE_ON, PARTITIONS)
        fail_on(monkeypatch, {bad})
        stream, entries = await env.read_batch(user)
        assert await env.worker().handle_batch(stream, entries) is True

        assert await last_events(env, user) == {}

    run(body)


class Clock:
    """Monotonic clock the test moves by hand, so no test waits for a real delay."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def fail_on(monkeypatch, entry_ids: set[str]) -> set[str]:
    """Fail every transaction that includes one of ``entry_ids``, until the set is emptied.

    The failure belongs to the event, not to the user: a later event of the same user
    applied on its own would succeed, which is what an ordering bug would do.
    """
    real = worker_module.apply_user_events

    async def apply(conn, user_id, events, dim):
        if any(e.stream_id in entry_ids for e in events):
            raise RuntimeError("injected failure")
        return await real(conn, user_id, events, dim)

    monkeypatch.setattr(worker_module, "apply_user_events", apply)
    return entry_ids


async def users_in_one_partition(env, n: int) -> list[int]:
    by_partition: dict[int, list[int]] = defaultdict(list)
    while True:
        user = await env.new_user()
        same = by_partition[user % PARTITIONS]
        same.append(user)
        if len(same) == n:
            return same


async def pending_count(env, stream: str) -> int:
    return (await env.redis.xpending(stream, CONSUMER_GROUP))["pending"]


def test_a_failing_user_does_not_hold_back_others_in_its_partition(monkeypatch):
    """Spec 002 · T5 · RF-21."""

    async def body(env):
        x, y = await users_in_one_partition(env, 2)
        a, b = await env.embedded_movies(2)
        worker = env.worker(clock=Clock())

        bad = await publish(env.redis, x, a, EventType.FAVORITE_ON, PARTITIONS)
        fail_on(monkeypatch, {bad})
        await publish(env.redis, y, a, EventType.FAVORITE_ON, PARTITIONS)
        stream, entries = await env.read_batch(y)
        assert await worker.handle_batch(stream, entries) is True

        await publish(env.redis, y, b, EventType.FAVORITE_ON, PARTITIONS)
        stream, entries = await env.read_batch(y)
        assert await worker.handle_batch(stream, entries) is False

        membership, _ = await env.expected_state(y)
        assert membership.favorites == {a, b}
        assert await pending_count(env, stream) == 1  # only x's event waits

    run(body)


def test_later_events_of_a_failing_user_wait_behind_it_and_keep_their_order(monkeypatch):
    """Spec 002 · T5 · RF-2, RF-20."""

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        clock = Clock()
        worker = env.worker(clock=clock)
        monkeypatch.setattr(worker_module, "backoff_delay", lambda attempt: 5.0)

        bad = await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        failing = fail_on(monkeypatch, {bad})
        stream, entries = await env.read_batch(user)
        assert await worker.handle_batch(stream, entries) is True

        await publish(env.redis, user, a, EventType.DISLIKE_ON, PARTITIONS)
        stream, entries = await env.read_batch(user)
        await worker.handle_batch(stream, entries)
        await worker.drain_pending(stream)  # not due yet: nothing is retried
        membership, _ = await env.expected_state(user)
        assert (membership.favorites, membership.dislikes) == (set(), set())
        assert await pending_count(env, stream) == 2

        failing.clear()
        clock.now += 5.0
        await worker.drain_pending(stream)
        membership, _ = await env.expected_state(user)
        assert (membership.favorites, membership.dislikes) == (set(), {a})  # favorite, then dislike
        assert await pending_count(env, stream) == 0

    run(body)


def test_attempts_keep_counting_after_the_worker_restarts(monkeypatch):
    """Spec 002 · T5 · RF-22, RF-23."""

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        clock = Clock()
        monkeypatch.setattr(worker_module, "backoff_delay", lambda attempt: MAX_DELAY)

        bad = await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        fail_on(monkeypatch, {bad})
        stream, entries = await env.read_batch(user)
        before = env.worker(clock=clock)
        await before.handle_batch(stream, entries)
        clock.now += MAX_DELAY
        await before.drain_pending(stream)  # 2 attempts

        after = env.worker(clock=clock)  # a restart forgets which users were waiting
        for _ in range(MAX_ATTEMPTS - 2):
            await after.drain_pending(stream)
            clock.now += MAX_DELAY

        assert await env.redis.xlen(DEAD_LETTER_STREAM) == 1
        assert await pending_count(env, stream) == 0

    run(body)


def test_the_running_loop_keeps_serving_other_users_while_one_waits(monkeypatch):
    """Spec 002 · T5 · RF-21, end to end through the consume loop.

    The waiting user's delay is far longer than the test, so other users of the same
    partition can only be served if the loop does not stop for it.
    """

    async def body(env):
        x, y = await users_in_one_partition(env, 2)
        a, b = await env.embedded_movies(2)
        monkeypatch.setattr(worker_module, "backoff_delay", lambda attempt: 60.0)
        worker = env.worker(block_ms=50)
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop))
        try:
            bad = await publish(env.redis, x, a, EventType.FAVORITE_ON, PARTITIONS)
            fail_on(monkeypatch, {bad})
            await publish(env.redis, y, a, EventType.FAVORITE_ON, PARTITIONS)
            await publish(env.redis, y, b, EventType.FAVORITE_ON, PARTITIONS)
            for _ in range(60):
                if worker.processed == 2:
                    break
                await asyncio.sleep(0.05)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=5)

        membership, _ = await env.expected_state(y)
        assert membership.favorites == {a, b}
        assert await pending_count(env, stream_for(x, PARTITIONS)) == 1

    run(body)


def test_pending_events_are_applied_before_new_ones_after_a_restart(monkeypatch):
    """Spec 002 · T6 · RF-8."""

    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        first = await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        second = await publish(env.redis, user, b, EventType.WATCHED, PARTITIONS)
        await env.read_batch(user)  # delivered to the previous run, never acknowledged
        third = await publish(env.redis, user, a, EventType.FAVORITE_OFF, PARTITIONS)

        applied: list[str] = []
        real = worker_module.apply_user_events

        async def record(conn, user_id, events, dim):
            applied.extend(e.stream_id for e in events)
            return await real(conn, user_id, events, dim)

        monkeypatch.setattr(worker_module, "apply_user_events", record)
        worker = env.worker(block_ms=50)
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop))
        try:
            for _ in range(60):
                if worker.processed == 3:
                    break
                await asyncio.sleep(0.05)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=5)

        assert applied == [first, second, third]

    run(body)


def test_a_user_with_nothing_left_pending_stops_waiting(monkeypatch):
    """Spec 002 · T5: after its only event is dead-lettered the user must not stay due,
    or the loop would re-read the pending list forever."""

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        bad = await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        fail_on(monkeypatch, {bad})
        stream, entries = await env.read_batch(user)
        worker = env.worker()
        await worker.handle_batch(stream, entries)
        for _ in range(MAX_ATTEMPTS - 1):
            await worker.drain_pending(stream)
        assert await env.redis.xlen(DEAD_LETTER_STREAM) == 1

        await worker.drain_pending(stream)
        assert worker.waiting(stream) == {}

    run(body)


async def dead_letters(env) -> list[dict]:
    entries = await env.redis.xrange(DEAD_LETTER_STREAM)
    return [{k.decode(): v.decode() for k, v in fields.items()} for _, fields in entries]


def test_every_dead_letter_records_reason_attempts_and_time(monkeypatch):
    """Spec 002 · T8 · RF-24, RF-26."""

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        stream = stream_for(user, PARTITIONS)
        await env.redis.xadd(stream, {"user_id": user, "type": "teleported"})
        bad = await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        fail_on(monkeypatch, {bad})
        _, entries = await env.read_batch(user)
        worker = env.worker()
        await worker.handle_batch(stream, entries)
        for _ in range(MAX_ATTEMPTS - 1):
            await worker.drain_pending(stream)

        malformed, failed = await dead_letters(env)
        assert (malformed["reason"], malformed["attempts"]) == ("malformed", "1")
        assert (failed["reason"], failed["attempts"]) == ("failed", str(MAX_ATTEMPTS))
        assert failed["source_id"] == bad and failed["movie_id"] == str(a)
        assert "injected failure" in failed["error"]
        for entry in (malformed, failed):
            assert entry["source_stream"] == stream
            assert entry["dead_at"].endswith("Z") and entry["dead_at"][:4] >= "2026"

    run(body)


def test_events_with_a_missing_user_or_movie_are_dead_lettered_at_once():
    """Spec 002 · T9 · RF-25, D-24."""

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        ghost_user, ghost_movie = 999_999_999, 999_999_998
        await publish(env.redis, ghost_user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, ghost_movie, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, ghost_movie, EventType.FAVORITE_OFF, PARTITIONS)  # inserts nothing
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)

        worker = env.worker()
        streams = {stream_for(u, PARTITIONS) for u in (user, ghost_user)}
        for stream in streams:
            _, entries = await env.read_batch(int(stream.rsplit(":", 1)[1]))
            assert await worker.handle_batch(stream, entries) is False  # nothing to retry

        dead = await dead_letters(env)
        assert len(dead) == 3
        assert {(d["reason"], d["attempts"]) for d in dead} == {("missing_reference", "1")}
        membership, _ = await env.expected_state(user)
        assert membership.favorites == {a}  # the user's valid event still applied
        for stream in streams:
            assert await pending_count(env, stream) == 0

    run(body)


def test_dead_letters_alert_once_and_a_failed_alert_never_stops_the_worker(caplog):
    """Spec 002 · T11 · RF-27, RF-29, RNF-4: the real Telegram sender, with a network that
    always fails, so the token-bearing URL is in every exception the sender sees."""
    import functools

    import httpx

    from recsys.alerts import send_alert
    from recsys.dead_letters import PENDING_KEY, DeadLetterAlerts

    token = "123456789:AAH-fake-telegram-token"

    def refuse(request):
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        await publish(env.redis, user, 999_999_999, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, 999_999_998, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as http:
            alerts = DeadLetterAlerts(env.redis, functools.partial(send_alert, http, token, "42"))
            worker = env.worker(alerts=alerts)
            stream, entries = await env.read_batch(user)
            assert await worker.handle_batch(stream, entries) is False

        membership, _ = await env.expected_state(user)
        assert membership.favorites == {a}
        assert await pending_count(env, stream) == 0
        assert await env.redis.hget(PENDING_KEY, "total") == b"2"  # kept for the next alert
        assert "Telegram alert failed: ConnectError" in caplog.text
        assert token not in caplog.text

    run(body)


async def dead_letter_ids(env) -> list[str]:
    return [i.decode() for i, _ in await env.redis.xrange(DEAD_LETTER_STREAM)]


async def drain_user(env, worker, user):
    stream, entries = await env.read_batch(user)
    if entries:
        await worker.handle_batch(stream, entries)


def test_replay_republishes_a_dead_letter_that_then_applies(monkeypatch):
    """Spec 002 · T13 · RF-30."""
    from recsys.dead_letters import replay_dead_letters

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        bad = await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        failing = fail_on(monkeypatch, {bad})
        worker = env.worker()
        await drain_user(env, worker, user)
        stream = stream_for(user, PARTITIONS)
        for _ in range(MAX_ATTEMPTS):  # the last pass is the loop's: nothing left to retry
            await worker.drain_pending(stream)
        assert len(await dead_letter_ids(env)) == 1

        failing.clear()  # the cause was fixed
        summary = await replay_dead_letters(env.redis, env.pool, PARTITIONS)
        assert (summary.republished, summary.superseded, summary.kept) == (1, 0, 0)
        assert await dead_letter_ids(env) == []
        await drain_user(env, worker, user)
        membership, _ = await env.expected_state(user)
        assert membership.favorites == {a}

    run(body)


def test_replay_skips_an_event_superseded_by_a_later_one(monkeypatch):
    """Spec 002 · T13 · RF-31, D-25."""
    from recsys.dead_letters import replay_dead_letters

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        bad = await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        failing = fail_on(monkeypatch, {bad})
        await publish(env.redis, user, a, EventType.DISLIKE_ON, PARTITIONS)
        worker = env.worker()
        await drain_user(env, worker, user)
        stream = stream_for(user, PARTITIONS)
        for _ in range(MAX_ATTEMPTS - 1):
            await worker.drain_pending(stream)
        await worker.drain_pending(stream)  # the dislike, once the favorite is set aside
        failing.clear()

        summary = await replay_dead_letters(env.redis, env.pool, PARTITIONS)
        assert (summary.republished, summary.superseded, summary.kept) == (0, 1, 0)
        assert await dead_letter_ids(env) == []
        assert await env.redis.xlen(stream) == 2  # nothing republished
        membership, _ = await env.expected_state(user)
        assert (membership.favorites, membership.dislikes) == (set(), {a})

    run(body)


def test_replay_keeps_malformed_entries_and_dry_run_changes_nothing():
    """Spec 002 · T13 · RF-30."""
    from recsys.dead_letters import replay_dead_letters

    async def body(env):
        user = await env.new_user()
        (a,) = await env.embedded_movies(1)
        stream = stream_for(user, PARTITIONS)
        await env.redis.xadd(stream, {"user_id": user, "type": "teleported"})
        await drain_user(env, env.worker(), user)
        await env.redis.xadd(
            DEAD_LETTER_STREAM,
            {"user_id": user, "movie_id": a, "type": "favorite_on", "source_stream": stream,
             "source_id": "1-0", "reason": "failed", "error": "x", "attempts": "5",
             "dead_at": "2026-11-22T00:00:00Z"},
        )
        before = await dead_letter_ids(env)
        length = await env.redis.xlen(stream)

        dry = await replay_dead_letters(env.redis, env.pool, PARTITIONS, dry_run=True)
        assert (dry.republished, dry.superseded, dry.kept) == (1, 0, 1)
        assert await dead_letter_ids(env) == before
        assert await env.redis.xlen(stream) == length

        done = await replay_dead_letters(env.redis, env.pool, PARTITIONS)
        assert (done.republished, done.kept) == (1, 1)
        assert len(await dead_letter_ids(env)) == 1  # the malformed one stays

    run(body)


def test_a_replayed_event_that_fails_again_is_dead_lettered_with_the_new_reason():
    """Spec 002 · T13 · RF-32."""
    from recsys.dead_letters import replay_dead_letters

    async def body(env):
        user = await env.new_user()
        stream = stream_for(user, PARTITIONS)
        await env.redis.xadd(
            DEAD_LETTER_STREAM,
            {"user_id": user, "movie_id": 999_999_999, "type": "favorite_on",
             "source_stream": stream, "source_id": "1-0", "reason": "failed", "error": "x",
             "attempts": "5", "dead_at": "2026-11-22T00:00:00Z"},
        )
        await replay_dead_letters(env.redis, env.pool, PARTITIONS)
        await drain_user(env, env.worker(), user)

        (entry,) = await dead_letters(env)
        assert entry["reason"] == "missing_reference"

    run(body)


async def favorite(env, worker, user, *movies):
    for movie in movies:
        await publish(env.redis, user, movie, EventType.FAVORITE_ON, PARTITIONS)
    await drain_user(env, worker, user)


def test_rebuild_republishes_every_vector_from_postgres_and_retires_stale_ones():
    """Spec 002 · T15 · RF-33: Redis lost or wrong, Postgres is the source of truth."""

    async def body(env):
        a, b, c = await env.embedded_movies(3)
        first, second, only_dislikes = [await env.new_user() for _ in range(3)]
        worker = env.worker()
        await favorite(env, worker, first, a, b)
        await favorite(env, worker, second, c)
        await publish(env.redis, only_dislikes, a, EventType.DISLIKE_ON, PARTITIONS)
        await drain_user(env, worker, only_dislikes)

        await env.redis.delete(redis_key(first))  # lost
        await env.redis.set(redis_key(second), np.ones(DIM, dtype="<f4").tobytes())  # wrong
        await env.redis.set(redis_key(only_dislikes), np.ones(DIM, dtype="<f4").tobytes())  # stale

        await worker_module.rebuild_all(env.pool, env.redis, DIM)

        for user in (first, second):
            _, expected = await env.expected_state(user)
            np.testing.assert_allclose(await env.stored_centroid(user), expected.centroid(), atol=1e-6)
        assert await env.stored_centroid(only_dislikes) is None

    run(body)


def test_rebuild_removes_vectors_of_users_that_no_longer_exist(monkeypatch):
    """Spec 002 · T15 · RF-33, D-29: but never one of a user created while it runs."""

    async def body(env):
        ghost = 999_999_999
        await env.redis.set(redis_key(ghost), np.ones(DIM, dtype="<f4").tobytes())
        born_during: list[int] = []
        real = worker_module.rebuild_users

        async def rebuild_then_sign_up(*args, **kwargs):
            result = await real(*args, **kwargs)
            user = await env.new_user()  # signs up after the user list was read
            await env.redis.set(redis_key(user), np.ones(DIM, dtype="<f4").tobytes())
            born_during.append(user)
            return result

        monkeypatch.setattr(worker_module, "rebuild_users", rebuild_then_sign_up)
        await worker_module.rebuild_all(env.pool, env.redis, DIM)

        assert await env.redis.exists(redis_key(ghost)) == 0
        assert await env.redis.exists(redis_key(born_during[0])) == 1

    run(body)


def test_rebuild_never_runs_more_users_at_once_than_its_limit(monkeypatch):
    """Spec 002 · T15 · constitution #3: explicit concurrency limit."""

    async def body(env):
        users = [await env.new_user() for _ in range(6)]
        running = peak = 0
        real = worker_module.rebuild_user

        async def tracked(conn, user_id, dim):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            try:
                await asyncio.sleep(0.02)  # test only: keeps the calls overlapping
                return await real(conn, user_id, dim)
            finally:
                running -= 1

        monkeypatch.setattr(worker_module, "rebuild_user", tracked)
        assert await rebuild_users(env.pool, env.redis, users, DIM, concurrency=2) == 6
        assert peak == 2

    run(body)


def test_events_and_a_rebuild_of_the_same_user_never_interleave():
    """Spec 002 · T15 · RF-34, RNF-3: in either order the result equals a recompute."""

    async def body(env):
        user = await env.new_user()
        movies = await env.embedded_movies(5)
        worker = env.worker()
        kinds = [EventType.FAVORITE_ON, EventType.WATCHED, EventType.DISLIKE_ON,
                 EventType.FAVORITE_OFF, EventType.WATCHED]
        for movie, kind in zip(movies, kinds, strict=True):
            await publish(env.redis, user, movie, kind, PARTITIONS)
            stream, entries = await env.read_batch(user)
            await asyncio.gather(
                worker.handle_batch(stream, entries),
                rebuild_users(env.pool, env.redis, [user], DIM),
            )
            state, _, _ = await current_state(env, user)
            _, expected = await env.expected_state(user)
            assert_matches(state, expected, await env.stored_centroid(user))

    run(body)


def test_a_movie_that_gets_its_vector_recounts_everyone_who_marked_it():
    """Spec 002 · T15 · RF-17, D-06: favorite, dislike and recent watch all count."""

    async def body(env):
        late = await env.movie_without_vector()
        (a,) = await env.embedded_movies(1)
        fan, hater, viewer, stranger = [await env.new_user() for _ in range(4)]
        worker = env.worker()
        for user, kind in ((fan, EventType.FAVORITE_ON), (hater, EventType.DISLIKE_ON),
                           (viewer, EventType.WATCHED), (stranger, EventType.FAVORITE_ON)):
            await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
            if user != stranger:
                await publish(env.redis, user, late, kind, PARTITIONS)
            await drain_user(env, worker, user)

        async with env.pool.acquire() as conn:
            assert set(await users_referencing(conn, [late])) == {fan, hater, viewer}

    run(body)


def test_rebuild_keeps_recent_watches_and_waits_for_the_users_lock():
    """Spec 002 · T15 · RF-33, RF-34 (capa 3, gap 1): fixed weights, not a re-read."""

    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, b, EventType.WATCHED, PARTITIONS)
        await drain_user(env, env.worker(), user)

        async with env.pool.acquire() as holder, holder.transaction():
            await holder.execute("SELECT pg_advisory_xact_lock($1)", user)
            rebuild = asyncio.create_task(rebuild_users(env.pool, env.redis, [user], DIM))
            done, _ = await asyncio.wait({rebuild}, timeout=0.5)
            assert not done  # held back by the user's lock
        await asyncio.wait_for(rebuild, timeout=5)

        state, window, _ = await current_state(env, user)
        assert window == [b]
        assert (state.pos_weight, state.neg_weight) == (2.5, 0.0)  # favorite +2.0, watch +0.5

    run(body)


def test_rebuild_leaves_keys_that_are_not_taste_vectors_alone():
    """Spec 002 · T15 · RF-33, D-29 (capa 3, gaps 2 and 3)."""

    async def body(env):
        others = ["session:999999999", "other:42", redis_key("abc")]
        for key in others:
            await env.redis.set(key, b"keep")
        await worker_module.rebuild_all(env.pool, env.redis, DIM)
        for key in others:
            assert await env.redis.get(key) == b"keep"

    run(body)


def test_a_movie_that_gets_its_vector_counts_with_its_weight_for_each_kind_of_mark():
    """Spec 002 · T15 · RF-17, D-06 (capa 3, gap 4)."""

    async def body(env):
        late = await env.movie_without_vector()
        (a,) = await env.embedded_movies(1)
        viewer, hater, only_fan = [await env.new_user() for _ in range(3)]
        worker = env.worker()
        for user, events in (
            (viewer, [(a, EventType.FAVORITE_ON), (late, EventType.WATCHED)]),
            (hater, [(a, EventType.FAVORITE_ON), (late, EventType.DISLIKE_ON)]),
            (only_fan, [(late, EventType.FAVORITE_ON)]),
        ):
            for movie, kind in events:
                await publish(env.redis, user, movie, kind, PARTITIONS)
            await drain_user(env, worker, user)
        assert await env.stored_centroid(only_fan) is None  # nothing with a vector yet

        async with env.pool.acquire() as conn:
            await conn.execute(
                "UPDATE movies SET embedding = (SELECT embedding FROM movies WHERE id = $1) WHERE id = $2",
                a,
                late,
            )
            users = await users_referencing(conn, [late])
        await rebuild_users(env.pool, env.redis, users, DIM)

        weights = {}
        for user in (viewer, hater, only_fan):
            state, _, _ = await current_state(env, user)
            weights[user] = (state.pos_weight, state.neg_weight)
        assert weights == {viewer: (2.5, 0.0), hater: (2.0, 0.5), only_fan: (2.0, 0.0)}
        assert await env.stored_centroid(only_fan) is not None

    run(body)


def test_every_applied_event_records_its_latency():
    """Spec 002 · T17 · RNF-1, D-31: only events applied with success are measured."""
    from recsys.worker import LATENCY_KEY

    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        await publish(env.redis, user, a, EventType.FAVORITE_ON, PARTITIONS)
        await publish(env.redis, user, b, EventType.WATCHED, PARTITIONS)
        await publish(env.redis, user, 999_999_999, EventType.FAVORITE_ON, PARTITIONS)  # dead-lettered
        await drain_user(env, env.worker(), user)

        latencies = [float(v) for v in await env.redis.lrange(LATENCY_KEY, 0, -1)]
        assert len(latencies) == 2
        assert all(-1000 < ms < 10_000 for ms in latencies)  # milliseconds, allowing clock skew

    run(body)


def test_replay_only_takes_the_dead_letters_that_existed_when_it_started():
    """Spec 002 · T18 · RF-30, RF-32: entries dead-lettered again while a replay runs
    belong to the next replay; otherwise a replay could chase its own tail."""
    from recsys.dead_letters import replay_dead_letters

    async def body(env):
        user = await env.new_user()
        a, b = await env.embedded_movies(2)
        for movie in (a, b):
            await env.redis.xadd(
                DEAD_LETTER_STREAM,
                {"user_id": user, "movie_id": movie, "type": "favorite_on", "source_stream": "x",
                 "source_id": "1-0", "reason": "failed", "error": "x", "attempts": "5",
                 "dead_at": "2026-12-06T00:00:00Z"},
            )
        real_xrange = env.redis.xrange
        calls = 0

        async def xrange_while_worker_dead_letters(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:  # between pages, the worker dead-letters a republished event again
                await env.redis.xadd(DEAD_LETTER_STREAM, {"user_id": user, "movie_id": a,
                                                          "type": "favorite_on", "reason": "failed"})
            return await real_xrange(*args, **kwargs)

        env.redis.xrange = xrange_while_worker_dead_letters
        summary = await replay_dead_letters(env.redis, env.pool, PARTITIONS, page_size=1)

        assert summary.republished == 2
        assert len(await dead_letter_ids(env)) == 1  # the new one waits for the next replay

    run(body)
