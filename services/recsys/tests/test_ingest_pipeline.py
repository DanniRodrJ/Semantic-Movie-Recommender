"""Spec 001 · bloque B (T7-T10): what the ingestion lists, embeds and recounts.

Unit tests need nothing. Integration tests run against a scratch database migrated with
dbmate (``migrated_db``) and Redis database 15, with fake TMDB and Gemini clients, so they
never touch development data or spend quota.
"""

import asyncio
import zlib

import asyncpg
import numpy as np
import pytest
from pgvector.asyncpg import register_vector
from redis.asyncio import Redis

from recsys.config import get_settings
from recsys.embeddings import Embedding
from recsys.ingest import IngestionPipeline, needs_embedding, pages_for, refresh_tastes
from recsys.rocchio import recompute
from recsys.taste_store import load_state
from recsys.worker import fetch_vectors, load_membership, rebuild_users

DIM = get_settings().embedding_dim


# ---------------------------------------------------------------- unit

@pytest.mark.parametrize(("size", "pages"), [(1, 1), (20, 1), (21, 2), (45, 3), (500, 25)])
def test_pages_for_a_catalog_size(size, pages):
    assert pages_for(size) == pages


def test_needs_embedding_rules():
    assert needs_embedding(has_vector=False, stored=None, current="a") is True
    assert needs_embedding(has_vector=True, stored="a", current="a") is False
    assert needs_embedding(has_vector=True, stored="a", current="b") is True
    # Vector from before fingerprints existed: keep it, just record the fingerprint.
    assert needs_embedding(has_vector=True, stored=None, current="a") is False


# ---------------------------------------------------------------- fakes

def details(tmdb_id: int, overview: str = "An overview.", poster: str | None = "/p.jpg") -> dict:
    return {
        "id": tmdb_id,
        "title": f"Movie {tmdb_id}",
        "overview": overview,
        "release_date": "2020-01-01",
        "genres": [{"name": "Drama"}],
        "poster_path": poster,
        "credits": {"cast": [], "crew": []},
        "videos": {"results": []},
    }


class FakeTMDB:
    def __init__(self, pages: list[list[int]], catalog: dict[int, dict] | None = None):
        self.pages = pages
        self.catalog = catalog if catalog is not None else {
            i: details(i) for page in pages for i in page
        }
        self.discover_params: list[dict] = []
        self.detail_calls: list[int] = []

    async def get_json(self, path: str, **params) -> dict:
        if path == "/discover/movie":
            self.discover_params.append(params)
            index = params["page"] - 1
            ids = self.pages[index] if index < len(self.pages) else []
            return {"results": [{"id": i} for i in ids]}
        tmdb_id = int(path.rsplit("/", 1)[1])
        self.detail_calls.append(tmdb_id)
        if tmdb_id not in self.catalog:
            raise LookupError(f"movie {tmdb_id} not found")
        return self.catalog[tmdb_id]

    async def get_poster(self, poster_path: str) -> bytes:
        return poster_path.encode()


class FakeEmbedder:
    """Deterministic vector per (text, image); counts the calls."""

    def __init__(self):
        self.calls = 0

    async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
        self.calls += 1
        seed = zlib.crc32(f"{text}|{image!r}".encode())
        vector = np.random.default_rng(seed).normal(size=DIM)
        return Embedding(vector / np.linalg.norm(vector), tokens=10)


def run_with_db(dsn: str, body):
    async def wrapper():
        pool = await asyncpg.create_pool(dsn, init=register_vector, max_size=10)
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "TRUNCATE movies, actors, users, pipeline_runs RESTART IDENTITY CASCADE"
                )
            await body(pool)
        finally:
            await pool.close()

    asyncio.run(wrapper())


async def ingest(pool, tmdb, embedder, size):
    pipeline = IngestionPipeline(pool, tmdb, embedder)
    rows = await pipeline.run(size)
    return pipeline, rows


# ---------------------------------------------------------------- T7 · RF-1, RF-4

def test_selection_by_size_dedupes_and_cuts_at_n(migrated_db):
    # 3 pages of 20 with 5 repeated ids across pages: 55 distinct, cut at 45.
    page1 = list(range(1001, 1021))
    page2 = list(range(1016, 1036))  # 1016-1020 repeat page 1
    page3 = list(range(1036, 1056))
    tmdb = FakeTMDB([page1, page2, page3])

    async def body(pool):
        pipeline, rows = await ingest(pool, tmdb, FakeEmbedder(), size=45)
        assert [p["page"] for p in tmdb.discover_params] == [1, 2, 3]
        assert len(tmdb.detail_calls) == 45
        assert len(set(tmdb.detail_calls)) == 45
        assert pipeline.stats.processed == 45
        assert len(rows) == 45

    run_with_db(migrated_db, body)


def test_duplicates_across_pages_are_topped_up_with_more_pages(migrated_db):
    # The popularity order shifts while pages are fetched, so pages repeat movies. With
    # 10 repeats in the first 2 pages there are 30 distinct; a third page completes 40.
    page1 = list(range(1101, 1121))
    page2 = list(range(1111, 1131))  # 1111-1120 repeat page 1
    page3 = list(range(1131, 1151))
    tmdb = FakeTMDB([page1, page2, page3])

    async def body(pool):
        pipeline, _ = await ingest(pool, tmdb, FakeEmbedder(), size=40)
        assert [p["page"] for p in tmdb.discover_params] == [1, 2, 3]
        assert len(set(tmdb.detail_calls)) == 40
        assert pipeline.stats.processed == 40

    run_with_db(migrated_db, body)


def test_selection_stops_when_the_listing_runs_out(migrated_db):
    page1 = list(range(1201, 1221))
    page2 = list(range(1211, 1231))  # 30 distinct and no more pages
    tmdb = FakeTMDB([page1, page2])

    async def body(pool):
        pipeline, _ = await ingest(pool, tmdb, FakeEmbedder(), size=40)
        assert [p["page"] for p in tmdb.discover_params] == [1, 2, 3]
        assert pipeline.stats.processed == 30

    run_with_db(migrated_db, body)


def test_tmdb_is_asked_for_english_without_adult_content(migrated_db):
    tmdb = FakeTMDB([[2001]])

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=1)
        params = tmdb.discover_params[0]
        assert params["language"] == "en-US"  # RF-3
        assert params["include_adult"] == "false"  # RF-2
        assert params["sort_by"] == "popularity.desc"  # RF-1

    run_with_db(migrated_db, body)


# ---------------------------------------------------------------- T8 · RF-22

def test_catalog_movies_without_vector_get_one_even_outside_the_top(migrated_db):
    catalog = {3001: details(3001), 3002: details(3002)}
    first = FakeTMDB([[3001, 3002]], catalog)
    later = FakeTMDB([[3001]], catalog)  # 3002 left the top

    class QuotaAfterOne(FakeEmbedder):
        async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
            if self.calls >= 1:
                from recsys.embeddings import QuotaExhausted

                raise QuotaExhausted("per day")
            return await super().embed(text, image, task_type)

    async def body(pool):
        await ingest(pool, first, QuotaAfterOne(), size=2)
        async with pool.acquire() as conn:
            missing = await conn.fetchval("SELECT count(*) FROM movies WHERE embedding IS NULL")
        assert missing == 1

        embedder = FakeEmbedder()
        await ingest(pool, later, embedder, size=1)
        async with pool.acquire() as conn:
            missing = await conn.fetchval("SELECT count(*) FROM movies WHERE embedding IS NULL")
        assert missing == 0
        assert embedder.calls == 1  # only the pending one; 3001 already had its vector

    run_with_db(migrated_db, body)


def test_a_per_minute_limit_fails_one_movie_and_the_others_continue(migrated_db):
    # Spec 001 · RF-20: a movie whose rate-limit retries run out is stored without a
    # vector; the rest still get theirs and the run is partial, not quota_reached.
    from recsys.embeddings import RateLimited
    from recsys.ingest import final_status

    class LimitedOnFirst(FakeEmbedder):
        async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
            self.calls += 1
            if self.calls == 1:
                raise RateLimited("Resource exhausted, retry later")
            return await super().embed(text, image, task_type)

    tmdb = FakeTMDB([[3101, 3102, 3103, 3104]])

    async def body(pool):
        pipeline, _ = await ingest(pool, tmdb, LimitedOnFirst(), size=4)
        async with pool.acquire() as conn:
            missing = await conn.fetchval("SELECT count(*) FROM movies WHERE embedding IS NULL")
        assert missing == 1
        assert pipeline.stats.embedded == 3
        assert pipeline.stats.quota_hit is False
        assert final_status(pipeline.stats) == "partial"

    run_with_db(migrated_db, body)


# ---------------------------------------------------------------- T24 · RF-12, RF-14, RF-15, RF-16

def test_an_existing_movie_is_updated_without_a_duplicate(migrated_db):
    catalog = {3201: details(3201)}
    tmdb = FakeTMDB([[3201]], catalog)

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=1)
        catalog[3201] = {**details(3201), "title": "Renamed"}
        await ingest(pool, tmdb, FakeEmbedder(), size=1)
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT title FROM movies WHERE tmdb_id = 3201")
        assert [r["title"] for r in rows] == ["Renamed"]

    run_with_db(migrated_db, body)


def test_same_title_and_year_get_distinct_slugs(migrated_db):
    catalog = {i: {**details(i), "title": "Twin"} for i in (3301, 3302)}
    tmdb = FakeTMDB([[3301]], catalog)
    later = FakeTMDB([[3302]], catalog)

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=1)
        await ingest(pool, later, FakeEmbedder(), size=1)
        async with pool.acquire() as conn:
            slugs = dict(await conn.fetch("SELECT tmdb_id, slug FROM movies ORDER BY tmdb_id"))
        assert slugs == {3301: "twin-2020", 3302: "twin-2020-3302"}

    run_with_db(migrated_db, body)


def test_the_vector_combines_text_and_poster_and_falls_back_to_text(migrated_db):
    catalog = {
        3401: details(3401),  # poster downloads
        3402: details(3402, poster=None),  # no poster
        3403: details(3403, poster="/broken.jpg"),  # poster download fails
    }

    class PosterTMDB(FakeTMDB):
        async def get_poster(self, poster_path):
            return None if poster_path == "/broken.jpg" else poster_path.encode()

    class Recording(FakeEmbedder):
        def __init__(self):
            super().__init__()
            self.inputs = {}

        async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
            self.inputs[text.split(" (")[0]] = image
            return await super().embed(text, image, task_type)

    embedder = Recording()

    async def body(pool):
        await ingest(pool, PosterTMDB([[3401, 3402, 3403]], catalog), embedder, size=3)
        async with pool.acquire() as conn:
            missing = await conn.fetchval("SELECT count(*) FROM movies WHERE embedding IS NULL")
        assert missing == 0
        assert embedder.inputs == {
            "Title: Movie 3401": b"/p.jpg",
            "Title: Movie 3402": None,
            "Title: Movie 3403": None,
        }

    run_with_db(migrated_db, body)


# ---------------------------------------------------------------- T9 · RF-17, RF-18, RNF-1

def test_unchanged_movies_make_no_gemini_calls(migrated_db):
    tmdb = FakeTMDB([[4001, 4002, 4003]])

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=3)
        again = FakeEmbedder()
        pipeline, _ = await ingest(pool, tmdb, again, size=3)
        assert again.calls == 0
        assert pipeline.stats.embedded == 0
        assert pipeline.stats.tokens == 0

    run_with_db(migrated_db, body)


def test_a_changed_overview_regenerates_only_that_vector(migrated_db):
    tmdb = FakeTMDB([[5001, 5002]])

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=2)
        async with pool.acquire() as conn:
            before = await conn.fetchrow(
                "SELECT embedding, embedding_fingerprint FROM movies WHERE tmdb_id = 5001"
            )

        tmdb.catalog[5001] = details(5001, overview="A new overview.")
        embedder = FakeEmbedder()
        await ingest(pool, tmdb, embedder, size=2)
        async with pool.acquire() as conn:
            after = await conn.fetchrow(
                "SELECT embedding, embedding_fingerprint FROM movies WHERE tmdb_id = 5001"
            )

        assert embedder.calls == 1
        assert after["embedding_fingerprint"] != before["embedding_fingerprint"]
        assert not np.allclose(after["embedding"].to_numpy(), before["embedding"].to_numpy())

    run_with_db(migrated_db, body)


def test_a_new_poster_regenerates_the_vector(migrated_db):
    tmdb = FakeTMDB([[5101]])

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=1)
        tmdb.catalog[5101] = details(5101, poster="/new.jpg")
        embedder = FakeEmbedder()
        await ingest(pool, tmdb, embedder, size=1)
        assert embedder.calls == 1

    run_with_db(migrated_db, body)


def test_vectors_from_before_fingerprints_are_kept(migrated_db):
    tmdb = FakeTMDB([[6001]])

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=1)
        async with pool.acquire() as conn:
            before = await conn.fetchval("SELECT embedding FROM movies WHERE tmdb_id = 6001")
            await conn.execute("UPDATE movies SET embedding_fingerprint = NULL")

        embedder = FakeEmbedder()
        await ingest(pool, tmdb, embedder, size=1)
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT embedding, embedding_fingerprint FROM movies WHERE tmdb_id = 6001"
            )
        assert embedder.calls == 0
        assert row["embedding_fingerprint"] is not None
        np.testing.assert_array_equal(row["embedding"].to_numpy(), before.to_numpy())

    run_with_db(migrated_db, body)


def test_a_failed_regeneration_keeps_the_old_fingerprint_so_it_retries(migrated_db):
    tmdb = FakeTMDB([[6101]])

    class Broken(FakeEmbedder):
        async def embed(self, text, image=None, task_type="RETRIEVAL_DOCUMENT"):
            self.calls += 1
            raise RuntimeError("gemini down")

    async def body(pool):
        await ingest(pool, tmdb, FakeEmbedder(), size=1)
        tmdb.catalog[6101] = details(6101, overview="Changed.")
        await ingest(pool, tmdb, Broken(), size=1)

        retry = FakeEmbedder()
        await ingest(pool, tmdb, retry, size=1)
        assert retry.calls == 1

    run_with_db(migrated_db, body)


# ---------------------------------------------------------------- T10 · RF-19

def test_users_are_recounted_when_a_vector_is_regenerated(migrated_db):
    tmdb = FakeTMDB([[7001, 7002]])
    base = get_settings().redis_url.rsplit("/", 1)[0]

    async def body(pool):
        redis = Redis.from_url(f"{base}/15")
        try:
            await ingest(pool, tmdb, FakeEmbedder(), size=2)
            async with pool.acquire() as conn:
                user = await conn.fetchval(
                    "INSERT INTO users (username, password_hash) VALUES ('fan', 'x') RETURNING id"
                )
                movie = await conn.fetchval("SELECT id FROM movies WHERE tmdb_id = 7001")
                await conn.execute(
                    "INSERT INTO favorites (user_id, movie_id) VALUES ($1, $2)", user, movie
                )
            await rebuild_users(pool, redis, [user], DIM)
            async with pool.acquire() as conn, conn.transaction():
                before, _, _ = await load_state(conn, user, DIM)

            tmdb.catalog[7001] = details(7001, overview="Rewritten synopsis.")
            pipeline, _ = await ingest(pool, tmdb, FakeEmbedder(), size=2)
            rebuilt = await refresh_tastes(pool, redis, pipeline.stats.embedded_ids, DIM)
            assert rebuilt == 1

            async with pool.acquire() as conn, conn.transaction():
                after, window, _ = await load_state(conn, user, DIM)
                membership = await load_membership(conn, user, window)
                vectors = await fetch_vectors(conn, {movie})
            expected = recompute(membership, vectors, DIM)
            np.testing.assert_allclose(after.pos_sum, expected.pos_sum, atol=1e-6)
            assert after.pos_weight == expected.pos_weight
            assert not np.allclose(after.pos_sum, before.pos_sum)
        finally:
            await redis.flushdb()
            await redis.aclose()

    run_with_db(migrated_db, body)
