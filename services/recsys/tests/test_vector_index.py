"""Spec 001 · bloque D (T15-T16): the search index lives behind an alias and can be rebuilt.

Uses the real Qdrant from docker compose with throwaway alias names, and a scratch
database (``migrated_db``). Skipped when the stack is down.
"""

import asyncio
import uuid

import asyncpg
import numpy as np
from pgvector.asyncpg import register_vector
from qdrant_client import AsyncQdrantClient, models
from test_ingest_pipeline import FakeEmbedder, FakeTMDB

from recsys.config import get_settings
from recsys.ingest import IngestionPipeline
from recsys.reindex import reindex
from recsys.vector_index import (
    PAYLOAD_INDEXES,
    ensure_collection,
    resolve_alias,
    sync_movies,
)

SETTINGS = get_settings()
DIM = SETTINGS.embedding_dim


async def drop_everything(qdrant: AsyncQdrantClient, alias: str) -> None:
    if await resolve_alias(qdrant, alias):
        await qdrant.update_collection_aliases(
            change_aliases_operations=[
                models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias))
            ]
        )
    for collection in (await qdrant.get_collections()).collections:
        if collection.name == alias or collection.name.startswith(f"{alias}_"):
            await qdrant.delete_collection(collection.name)


def run_env(dsn, body):
    async def wrapper():
        pool = await asyncpg.create_pool(dsn, init=register_vector, max_size=10)
        qdrant = AsyncQdrantClient(url=SETTINGS.qdrant_url)
        alias = f"test_{uuid.uuid4().hex[:8]}"
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "TRUNCATE movies, actors, users, pipeline_runs RESTART IDENTITY CASCADE"
                )
            await body(pool, qdrant, alias)
        finally:
            await drop_everything(qdrant, alias)
            await qdrant.close()
            await pool.close()

    asyncio.run(wrapper())


async def load(pool, ids):
    pipeline = IngestionPipeline(pool, FakeTMDB([ids]), FakeEmbedder())
    return await pipeline.run(len(ids))


# ---------------------------------------------------------------- T15 · RF-26, RF-27

def test_ingestion_publishes_through_an_alias_with_filter_indexes(migrated_db):
    async def body(pool, qdrant, alias):
        rows = await load(pool, [10001, 10002, 10003])
        await ensure_collection(qdrant, alias, DIM)
        assert await sync_movies(qdrant, alias, rows) == 3

        physical = await resolve_alias(qdrant, alias)
        assert physical is not None and physical.startswith(f"{alias}_")
        assert (await qdrant.count(alias)).count == 3

        info = await qdrant.get_collection(physical)
        assert set(PAYLOAD_INDEXES) <= set(info.payload_schema)
        assert {"genres", "vote_average", "popularity", "release_year", "is_available"} <= set(
            PAYLOAD_INDEXES
        )

    run_env(migrated_db, body)


def test_ensure_collection_is_idempotent(migrated_db):
    async def body(pool, qdrant, alias):
        await ensure_collection(qdrant, alias, DIM)
        first = await resolve_alias(qdrant, alias)
        await ensure_collection(qdrant, alias, DIM)
        assert await resolve_alias(qdrant, alias) == first

    run_env(migrated_db, body)


def test_a_plain_collection_with_the_alias_name_is_replaced_by_an_alias(migrated_db):
    async def body(pool, qdrant, alias):
        # The layout before aliases: a real collection called like the alias.
        await qdrant.create_collection(
            alias, vectors_config=models.VectorParams(size=DIM, distance=models.Distance.COSINE)
        )
        await ensure_collection(qdrant, alias, DIM)
        physical = await resolve_alias(qdrant, alias)
        assert physical is not None and physical != alias

    run_env(migrated_db, body)


# ---------------------------------------------------------------- T16 · RF-28

def test_reindex_rebuilds_from_postgres_and_swaps_the_alias(migrated_db):
    async def body(pool, qdrant, alias):
        rows = await load(pool, [11001, 11002, 11003, 11004])
        await ensure_collection(qdrant, alias, DIM)
        await sync_movies(qdrant, alias, rows[:2])  # index out of date: only 2 of 4
        old = await resolve_alias(qdrant, alias)

        report = await reindex(pool=pool, dsn=migrated_db, qdrant=qdrant, alias=alias, dim=DIM)

        new = await resolve_alias(qdrant, alias)
        assert report.status == "success"
        assert new != old
        assert not await qdrant.collection_exists(old)
        assert (await qdrant.count(alias)).count == 4 == report.indexed

        async with pool.acquire() as conn:
            stored = await conn.fetchrow(
                "SELECT id, embedding FROM movies WHERE tmdb_id = 11003"
            )
            run = await conn.fetchrow("SELECT task_name, status, total_tokens FROM pipeline_runs")
        (point,) = await qdrant.retrieve(alias, [stored["id"]], with_vectors=True)
        np.testing.assert_allclose(point.vector, stored["embedding"].to_numpy(), atol=1e-6)
        assert (run["task_name"], run["status"], run["total_tokens"]) == ("reindex", "success", 0)

    run_env(migrated_db, body)


def test_reindex_waits_its_turn_behind_a_running_ingestion(migrated_db):
    from recsys.run_lock import exclusive_run

    async def body(pool, qdrant, alias):
        async with exclusive_run(migrated_db) as held:
            assert held
            report = await reindex(pool=pool, dsn=migrated_db, qdrant=qdrant, alias=alias, dim=DIM)
        assert report.status == "skipped_concurrent_run"
        assert await resolve_alias(qdrant, alias) is None

    run_env(migrated_db, body)
