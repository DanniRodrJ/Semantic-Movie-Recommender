"""Rebuild the search index from PostgreSQL (spec 001 · RF-28).

Fills a brand-new Qdrant collection with every movie that has a vector, then moves the
alias to it in one atomic operation and drops the old collection. No call to Gemini:
the vectors come from PostgreSQL, the source of truth.

Shares the ingestion's run lock, because an ingestion writing to the old collection
during a rebuild would lose those writes when the alias moves.

    uv run python -m recsys.reindex
"""

from __future__ import annotations

import asyncio
import logging
import time

import asyncpg
from pgvector.asyncpg import register_vector
from qdrant_client import AsyncQdrantClient

from recsys.config import get_settings
from recsys.ingest import RunReport, RunStats, record_run
from recsys.run_lock import exclusive_run
from recsys.vector_index import create_physical_collection, point_alias, sync_movies

log = logging.getLogger("recsys.reindex")

BATCH = 256


async def reindex(
    *, pool: asyncpg.Pool, dsn: str, qdrant: AsyncQdrantClient, alias: str, dim: int
) -> RunReport:
    started = time.perf_counter()
    async with exclusive_run(dsn) as acquired:
        if not acquired:
            report = RunReport(
                "skipped_concurrent_run", RunStats(), duration=time.perf_counter() - started
            )
            log.warning("another catalog run is in progress; the rebuild does nothing")
            await record_run(pool, report.stats, 0.0, report.duration, report.status, "reindex")
            return report

        report = RunReport("failed", RunStats())
        collection = None
        try:
            collection = await create_physical_collection(qdrant, alias, dim)
            async with pool.acquire() as conn, conn.transaction():
                batch = []
                async for row in conn.cursor(
                    """
                    SELECT id, slug, title, genres, vote_average, popularity, release_date,
                           is_available, embedding
                    FROM movies WHERE embedding IS NOT NULL ORDER BY id
                    """
                ):
                    batch.append(row)
                    if len(batch) == BATCH:
                        report.indexed += await sync_movies(qdrant, collection, batch)
                        batch = []
                report.indexed += await sync_movies(qdrant, collection, batch)

            previous = await point_alias(qdrant, alias, collection)
            collection = None  # now live: must not be cleaned up below
            if previous is not None:
                await qdrant.delete_collection(previous)
            report.stats.processed = report.indexed
            report.status = "success"
        finally:
            if collection is not None and await qdrant.collection_exists(collection):
                # The rebuild failed before going live; the old index keeps serving.
                await qdrant.delete_collection(collection)
            report.duration = time.perf_counter() - started
            await record_run(pool, report.stats, 0.0, report.duration, report.status, "reindex")
            log.info("reindex %s: %d movies in %.1fs", report.status, report.indexed, report.duration)
    return report


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    pool = await asyncpg.create_pool(settings.database_url, init=register_vector, min_size=1, max_size=4)
    qdrant = AsyncQdrantClient(url=settings.qdrant_url)
    try:
        await reindex(
            pool=pool,
            dsn=settings.database_url,
            qdrant=qdrant,
            alias=settings.qdrant_collection,
            dim=settings.embedding_dim,
        )
    finally:
        await qdrant.close()
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
