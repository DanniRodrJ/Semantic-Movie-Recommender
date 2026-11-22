"""One catalog run at a time (spec 001 · RF-8).

Ingestion and index rebuilds share a Postgres session-level advisory lock held on a
dedicated connection for the whole run. If the process dies, Postgres closes the
connection and the lock goes with it: there are no orphaned locks to clean up.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg

# Arbitrary fixed key ("RECSYS01" as bytes); any process using it excludes the others.
RUN_LOCK_KEY = 0x5245435359533031


@asynccontextmanager
async def exclusive_run(dsn: str) -> AsyncIterator[bool]:
    """Yield True when this process holds the lock, False when another run has it."""
    conn = await asyncpg.connect(dsn)
    try:
        yield await conn.fetchval("SELECT pg_try_advisory_lock($1)", RUN_LOCK_KEY)
    finally:
        await conn.close()  # releases the lock if it was taken
