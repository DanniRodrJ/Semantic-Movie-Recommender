"""Qdrant collection for the movie embeddings.

Qdrant is a derived index: PostgreSQL keeps the embeddings, so the collection can
always be dropped and rebuilt with ``sync_movies`` without calling Gemini again.
"""

from collections.abc import Iterable

import numpy as np
from qdrant_client import AsyncQdrantClient, models

PAYLOAD_INDEXES = {
    "genres": models.PayloadSchemaType.KEYWORD,
    "vote_average": models.PayloadSchemaType.FLOAT,
    "popularity": models.PayloadSchemaType.FLOAT,
    "is_available": models.PayloadSchemaType.BOOL,
}


async def ensure_collection(client: AsyncQdrantClient, name: str, dim: int) -> None:
    if not await client.collection_exists(name):
        await client.create_collection(
            collection_name=name,
            vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
            hnsw_config=models.HnswConfigDiff(m=16, ef_construct=64),
        )
    for field, schema in PAYLOAD_INDEXES.items():
        await client.create_payload_index(name, field_name=field, field_schema=schema)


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
