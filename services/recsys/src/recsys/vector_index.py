"""Qdrant index for the movie embeddings (spec 001 · RF-26 to RF-28).

Qdrant is a derived index: PostgreSQL keeps the embeddings, so the index can always be
rebuilt without calling Gemini again (``recsys.reindex``).

Readers and writers use an *alias* (``movies``) that points to a physical collection
(``movies_<timestamp>``). A rebuild fills a new collection and moves the alias in one
atomic operation, so nobody ever sees a half-filled index.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

import numpy as np
from qdrant_client import AsyncQdrantClient, models

PAYLOAD_INDEXES = {
    "genres": models.PayloadSchemaType.KEYWORD,
    "vote_average": models.PayloadSchemaType.FLOAT,
    "popularity": models.PayloadSchemaType.FLOAT,
    "release_year": models.PayloadSchemaType.INTEGER,
    "is_available": models.PayloadSchemaType.BOOL,
}


async def resolve_alias(client: AsyncQdrantClient, alias: str) -> str | None:
    """Physical collection the alias points to, or None."""
    for item in (await client.get_aliases()).aliases:
        if item.alias_name == alias:
            return item.collection_name
    return None


async def create_physical_collection(client: AsyncQdrantClient, alias: str, dim: int) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    name = f"{alias}_{stamp}_{uuid.uuid4().hex[:6]}"
    await client.create_collection(
        collection_name=name,
        vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
        hnsw_config=models.HnswConfigDiff(m=16, ef_construct=64),
    )
    for field, schema in PAYLOAD_INDEXES.items():
        await client.create_payload_index(name, field_name=field, field_schema=schema)
    return name


async def point_alias(client: AsyncQdrantClient, alias: str, collection: str) -> str | None:
    """Move the alias to ``collection`` atomically. Returns the collection it left."""
    previous = await resolve_alias(client, alias)
    operations = []
    if previous is not None:
        operations.append(
            models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=alias))
        )
    elif await client.collection_exists(alias):
        # Layout from before aliases: a real collection with the alias name. A name
        # cannot be both, so it goes first (the only moment without an index).
        await client.delete_collection(alias)
    operations.append(
        models.CreateAliasOperation(
            create_alias=models.CreateAlias(collection_name=collection, alias_name=alias)
        )
    )
    await client.update_collection_aliases(change_aliases_operations=operations)
    return previous


async def ensure_collection(client: AsyncQdrantClient, alias: str, dim: int) -> None:
    """Make sure ``alias`` points to a usable collection."""
    if await resolve_alias(client, alias) is not None:
        return
    await point_alias(client, alias, await create_physical_collection(client, alias, dim))


def movie_payload(row) -> dict:
    release = row["release_date"]
    return {
        "title": row["title"],
        "slug": row["slug"],
        "genres": list(row["genres"]),
        "vote_average": float(row["vote_average"]),
        "popularity": float(row["popularity"]),
        "release_year": release.year if release else None,
        "is_available": bool(row["is_available"]),
    }


def as_list(embedding) -> list[float]:
    """pgvector returns a Vector object (0.4+) or a numpy array depending on the codec."""
    if hasattr(embedding, "to_numpy"):
        embedding = embedding.to_numpy()
    return np.asarray(embedding, dtype=np.float32).tolist()


async def sync_movies(client: AsyncQdrantClient, name: str, rows: Iterable, batch: int = 256) -> int:
    """Upsert every movie that has an embedding. Returns how many were written."""
    points = [
        models.PointStruct(
            id=int(row["id"]),
            vector=as_list(row["embedding"]),
            payload=movie_payload(row),
        )
        for row in rows
        if row["embedding"] is not None
    ]
    for start in range(0, len(points), batch):
        await client.upsert(name, points=points[start : start + batch], wait=True)
    return len(points)
