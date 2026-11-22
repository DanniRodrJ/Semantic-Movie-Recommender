"""Spec 001 · bloque C (T12-T13): one run at a time, and every run fully recorded.

Runs ``run_ingestion`` end to end against a scratch database (``migrated_db``), a
throwaway Qdrant collection and Redis database 15, with fake TMDB and Gemini clients.
"""

import asyncio
import uuid

import asyncpg
import pytest
from pgvector.asyncpg import register_vector
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from test_ingest_pipeline import FakeEmbedder, FakeTMDB, details
from test_vector_index import drop_everything

from recsys.config import get_settings
from recsys.ingest import run_ingestion
from recsys.run_lock import RUN_LOCK_KEY

SETTINGS = get_settings()


class Env:
    def __init__(self, dsn, pool, qdrant, redis, collection):
        self.dsn = dsn
        self.pool = pool
        self.qdrant = qdrant
        self.redis = redis
        self.collection = collection

    async def ingest(self, tmdb, embedder=None, size=None, alert=None):
        return await run_ingestion(
            pool=self.pool,
            dsn=self.dsn,
            tmdb=tmdb,
            embedder=embedder or FakeEmbedder(),
            qdrant=self.qdrant,
            redis=self.redis,
            size=size or sum(len(p) for p in tmdb.pages),
            dim=SETTINGS.embedding_dim,
            collection=self.collection,
            cost_per_1k_tokens=SETTINGS.cost_per_1k_tokens,
            alert=alert,
        )

    async def runs(self):
        async with self.pool.acquire() as conn:
            return await conn.fetch("SELECT * FROM pipeline_runs ORDER BY id")


def run_env(dsn, body):
    async def wrapper():
        pool = await asyncpg.create_pool(dsn, init=register_vector, max_size=10)
        qdrant = AsyncQdrantClient(url=SETTINGS.qdrant_url)
        redis = Redis.from_url(SETTINGS.redis_url.rsplit("/", 1)[0] + "/15")
        collection = f"test_{uuid.uuid4().hex[:8]}"
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "TRUNCATE movies, actors, users, pipeline_runs RESTART IDENTITY CASCADE"
                )
            await body(Env(dsn, pool, qdrant, redis, collection))
        finally:
            await drop_everything(qdrant, collection)
            await redis.flushdb()
            await redis.aclose()
            await qdrant.close()
            await pool.close()

    asyncio.run(wrapper())


# ---------------------------------------------------------------- T12 · RF-8

class GatedTMDB(FakeTMDB):
    """Holds the first discover call until released, so a run stays in progress."""

    def __init__(self, pages):
        super().__init__(pages)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get_json(self, path, **params):
        if path == "/discover/movie":
            self.started.set()
            await self.release.wait()
        return await super().get_json(path, **params)


def test_a_second_run_while_one_is_in_progress_does_nothing(migrated_db):
    async def body(env):
        slow = GatedTMDB([[8001, 8002]])
        first = asyncio.create_task(env.ingest(slow))
        try:
            await asyncio.wait_for(slow.started.wait(), timeout=10)
            other = FakeTMDB([[8101]])
            second = await env.ingest(other)
            assert second.status == "skipped_concurrent_run"
            assert other.detail_calls == []
        finally:
            slow.release.set()  # never leave the first run blocked, even if an assert fails
        assert (await asyncio.wait_for(first, timeout=30)).status == "success"

        runs = await env.runs()
        assert [r["status"] for r in runs] == ["skipped_concurrent_run", "success"]
        assert runs[0]["movies_processed"] == 0

        # The lock died with the first run's connection: anyone can take it now.
        conn = await asyncpg.connect(env.dsn)
        try:
            assert await conn.fetchval("SELECT pg_try_advisory_lock($1)", RUN_LOCK_KEY) is True
        finally:
            await conn.close()

    run_env(migrated_db, body)


# ---------------------------------------------------------------- T13 · RF-29

def test_the_run_record_has_every_count(migrated_db):
    catalog = {9001: details(9001), 9002: details(9002)}  # 9003 does not exist in TMDB

    class FailsOnSecond(FakeEmbedder):
        async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
            if "Movie 9002" in text:
                raise RuntimeError("gemini error")
            return await super().embed(text, image, task_type)

    async def body(env):
        report = await env.ingest(FakeTMDB([[9001, 9002, 9003]], catalog), FailsOnSecond())
        assert report.status == "partial"

        (run,) = await env.runs()
        assert run["task_name"] == "ingest"
        assert run["movies_processed"] == 2
        assert run["movies_embedded"] == 1
        assert run["movies_without_vector"] == 1
        assert run["movies_failed"] == 1
        assert run["total_tokens"] == 10
        assert run["duration_seconds"] > 0
        assert run["status"] == "partial"

    run_env(migrated_db, body)


def test_a_run_that_crashes_is_still_recorded_as_failed(migrated_db):
    class DiscoverDown(FakeTMDB):
        async def get_json(self, path, **params):
            raise ConnectionError("TMDB unreachable")

    async def body(env):
        with pytest.raises(ConnectionError):
            await env.ingest(DiscoverDown([[1]]))
        (run,) = await env.runs()
        assert run["status"] == "failed"

    run_env(migrated_db, body)


def test_a_clean_run_indexes_its_movies(migrated_db):
    async def body(env):
        report = await env.ingest(FakeTMDB([[9101, 9102]]))
        assert report.status == "success"
        assert report.indexed == 2
        count = await env.qdrant.count(env.collection)
        assert count.count == 2

    run_env(migrated_db, body)


# ---------------------------------------------------------------- T19 · RF-30, RF-31

class Alerts:
    def __init__(self, works=True):
        self.works = works
        self.sent: list[str] = []

    async def __call__(self, text: str) -> bool:
        if not self.works:
            raise RuntimeError("telegram unreachable")
        self.sent.append(text)
        return True


def test_a_successful_run_sends_no_alert(migrated_db):
    async def body(env):
        alerts = Alerts()
        report = await env.ingest(FakeTMDB([[12001]]), alert=alerts)
        assert report.status == "success"
        assert alerts.sent == []

    run_env(migrated_db, body)


def test_a_run_out_of_quota_sends_one_alert_with_its_summary(migrated_db):
    from recsys.embeddings import QuotaExhausted

    class NoQuota(FakeEmbedder):
        async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
            raise QuotaExhausted("per day")

    async def body(env):
        alerts = Alerts()
        report = await env.ingest(FakeTMDB([[12101, 12102]]), NoQuota(), alert=alerts)
        assert report.status == "quota_reached"
        (text,) = alerts.sent
        (run,) = await env.runs()
        assert text.startswith(f"Ingest run {run['id']}: quota_reached")
        assert "without vector 2" in text

    run_env(migrated_db, body)


def test_a_crashed_run_still_alerts(migrated_db):
    class DiscoverDown(FakeTMDB):
        async def get_json(self, path, **params):
            raise ConnectionError("TMDB unreachable")

    async def body(env):
        alerts = Alerts()
        with pytest.raises(ConnectionError):
            await env.ingest(DiscoverDown([[1]]), alert=alerts)
        (text,) = alerts.sent
        assert ": failed" in text

    run_env(migrated_db, body)


def test_an_alert_that_fails_does_not_change_the_run(migrated_db):
    from recsys.embeddings import QuotaExhausted

    class NoQuota(FakeEmbedder):
        async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
            raise QuotaExhausted("per day")

    async def body(env):
        report = await env.ingest(FakeTMDB([[12201]]), NoQuota(), alert=Alerts(works=False))
        assert report.status == "quota_reached"
        (run,) = await env.runs()
        assert run["status"] == "quota_reached"

    run_env(migrated_db, body)


# ---------------------------------------------------------------- T22 · RF-5, RF-26

def test_a_movie_that_leaves_the_top_stays_in_the_catalog_and_the_index(migrated_db):
    catalog = {13001: details(13001), 13002: details(13002)}

    async def body(env):
        await env.ingest(FakeTMDB([[13001, 13002]], catalog))
        await env.ingest(FakeTMDB([[13001]], catalog))  # 13002 left the top

        async with env.pool.acquire() as conn:
            kept = await conn.fetchrow(
                "SELECT id, embedding IS NOT NULL AS has_vector FROM movies WHERE tmdb_id = 13002"
            )
        assert kept is not None and kept["has_vector"]
        (point,) = await env.qdrant.retrieve(env.collection, [kept["id"]])
        assert point.payload["title"] == "Movie 13002"
        assert (await env.qdrant.count(env.collection)).count == 2

    run_env(migrated_db, body)


def test_changed_movie_data_is_republished_without_a_new_vector(migrated_db):
    tmdb = FakeTMDB([[13101]])

    async def body(env):
        await env.ingest(tmdb)
        # The rating is not part of the embedded text: the vector stays, the payload changes.
        tmdb.catalog[13101] = {**details(13101), "vote_average": 9.1}
        embedder = FakeEmbedder()
        report = await env.ingest(tmdb, embedder)

        assert embedder.calls == 0
        assert report.indexed == 1
        async with env.pool.acquire() as conn:
            movie_id = await conn.fetchval("SELECT id FROM movies WHERE tmdb_id = 13101")
        (point,) = await env.qdrant.retrieve(env.collection, [movie_id])
        assert point.payload["vote_average"] == pytest.approx(9.1)

    run_env(migrated_db, body)
