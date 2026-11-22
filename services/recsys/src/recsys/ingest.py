"""Ingestion pipeline: TMDB -> Gemini multimodal embedding -> PostgreSQL + Qdrant.

The legacy Celery task processed one movie at a time with about 4 seconds of
``time.sleep`` per movie. Here every movie is an independent task: TMDB calls and
poster downloads run concurrently under their own limit, Gemini calls under the
embedder's limit, and rate limits are handled with backoff instead of fixed sleeps.

If the daily Gemini quota runs out, the remaining movies are still stored with
their metadata and no vector, and the next run embeds only those.

    uv run python -m recsys.ingest --pages 5
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date

import asyncpg
import httpx
from pgvector.asyncpg import register_vector
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis

from recsys.config import get_settings
from recsys.embeddings import GeminiEmbedder, QuotaExhausted
from recsys.vector_index import ensure_collection, sync_movies
from recsys.worker import rebuild_users, users_referencing

log = logging.getLogger("recsys.ingest")

TMDB_API = "https://api.themoviedb.org/3"
POSTER_URL = "https://image.tmdb.org/t/p/w500{path}"
CAST_SIZE = 5


@dataclass(frozen=True)
class CastMember:
    tmdb_id: int
    name: str
    profile_path: str | None
    popularity: float


@dataclass(frozen=True)
class MovieRecord:
    tmdb_id: int
    title: str
    overview: str
    release_date: date | None
    runtime: int | None
    director: str | None
    genres: list[str]
    vote_average: float
    popularity: float
    poster_path: str | None
    backdrop_path: str | None
    video_url: str | None
    cast: list[CastMember] = field(default_factory=list)

    @property
    def rich_text(self) -> str:
        """Same text the legacy pipeline embedded, so vectors stay comparable."""
        year = self.release_date.year if self.release_date else "Unknown"
        return (
            f"Title: {self.title} ({year}). Genres: {', '.join(self.genres)}. "
            f"Actors: {', '.join(c.name for c in self.cast)}. Director: {self.director or ''}. "
            f"Overview: {self.overview}."
        )

    @property
    def slug(self) -> str:
        base = f"{self.title} {self.release_date.year}" if self.release_date else self.title
        return slugify(base) or f"movie-{self.tmdb_id}"


def slugify(value: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def pick_trailer(videos: list[dict]) -> str | None:
    """Official YouTube trailer first, otherwise the first YouTube trailer."""
    trailers = [v for v in videos if v.get("site") == "YouTube" and v.get("type") == "Trailer"]
    if not trailers:
        return None
    chosen = next((v for v in trailers if v.get("official")), trailers[0])
    return f"https://www.youtube.com/embed/{chosen['key']}"


def parse_details(details: dict) -> MovieRecord:
    credits = details.get("credits") or {}
    director = next(
        (c.get("name") for c in credits.get("crew", []) if c.get("job") == "Director"), None
    )
    raw_date = details.get("release_date") or None
    return MovieRecord(
        tmdb_id=details["id"],
        title=details.get("title") or "",
        overview=details.get("overview") or "",
        release_date=date.fromisoformat(raw_date) if raw_date else None,
        runtime=details.get("runtime"),
        director=director,
        genres=[g["name"] for g in details.get("genres", []) if g.get("name")],
        vote_average=float(details.get("vote_average") or 0),
        popularity=float(details.get("popularity") or 0),
        poster_path=details.get("poster_path") or None,
        backdrop_path=details.get("backdrop_path") or None,
        video_url=pick_trailer((details.get("videos") or {}).get("results", [])),
        cast=[
            CastMember(c["id"], c["name"], c.get("profile_path"), float(c.get("popularity") or 0))
            for c in credits.get("cast", [])[:CAST_SIZE]
            if c.get("name")
        ],
    )


class TMDBClient:
    def __init__(self, http: httpx.AsyncClient, api_key: str, max_concurrency: int = 10) -> None:
        self._http = http
        self._api_key = api_key
        self._limit = asyncio.Semaphore(max_concurrency)

    async def get_json(self, path: str, **params) -> dict:
        return (await self._get(f"{TMDB_API}{path}", api_key=self._api_key, **params)).json()

    async def get_poster(self, poster_path: str) -> bytes | None:
        try:
            return (await self._get(POSTER_URL.format(path=poster_path))).content
        except httpx.HTTPError as exc:
            log.warning("poster %s not downloaded: %s", poster_path, exc)
            return None

    async def _get(self, url: str, **params) -> httpx.Response:
        for attempt in range(5):
            async with self._limit:
                response = await self._http.get(url, params=params or None)
            if response.status_code != 429:
                response.raise_for_status()
                return response
            wait = float(response.headers.get("Retry-After", 2**attempt))
            await asyncio.sleep(wait)
        response.raise_for_status()
        return response


@dataclass
class RunStats:
    processed: int = 0
    embedded: int = 0
    tokens: int = 0
    failed: int = 0
    embed_failed: int = 0
    quota_hit: bool = False
    embedded_ids: list[int] = field(default_factory=list)


class IngestionPipeline:
    def __init__(self, pool: asyncpg.Pool, tmdb: TMDBClient, embedder: GeminiEmbedder) -> None:
        self._pool = pool
        self._tmdb = tmdb
        self._embedder = embedder
        self._quota = asyncio.Event()
        self.stats = RunStats()

    async def run(self, pages: int, language: str) -> list[asyncpg.Record]:
        listings = await asyncio.gather(
            *(
                self._tmdb.get_json(
                    "/discover/movie",
                    language=language,
                    sort_by="popularity.desc",
                    include_adult="false",
                    page=page,
                )
                for page in range(1, pages + 1)
            )
        )
        tmdb_ids = list(dict.fromkeys(m["id"] for page in listings for m in page.get("results", [])))
        async with self._pool.acquire() as conn:
            embedded = {
                r["tmdb_id"]
                for r in await conn.fetch(
                    "SELECT tmdb_id FROM movies WHERE embedding IS NOT NULL AND tmdb_id = ANY($1)",
                    tmdb_ids,
                )
            }
        log.info("%d movies listed, %d already embedded", len(tmdb_ids), len(embedded))

        rows = await asyncio.gather(
            *(self._process(tmdb_id, language, tmdb_id not in embedded) for tmdb_id in tmdb_ids)
        )
        return [r for r in rows if r is not None]

    async def _process(self, tmdb_id: int, language: str, needs_embedding: bool):
        try:
            details = await self._tmdb.get_json(
                f"/movie/{tmdb_id}", language=language, append_to_response="credits,videos"
            )
            record = parse_details(details)

            embedding = None
            if needs_embedding and not self._quota.is_set():
                poster = await self._tmdb.get_poster(record.poster_path) if record.poster_path else None
                try:
                    embedding = await self._embedder.embed(record.rich_text, poster)
                except QuotaExhausted:
                    if not self._quota.is_set():
                        log.error("Gemini daily quota reached; remaining movies are stored without a vector")
                    self._quota.set()
                    self.stats.quota_hit = True
                except Exception as exc:  # noqa: BLE001 - any embedding error keeps the metadata
                    # Keep the metadata; the next run retries the embedding.
                    log.warning("movie %s stored without a vector: %s", tmdb_id, exc)
                    self.stats.embed_failed += 1

            async with self._pool.acquire() as conn, conn.transaction():
                row = await store_movie(conn, record, embedding)

            self.stats.processed += 1
            if embedding is not None:
                self.stats.embedded += 1
                self.stats.tokens += embedding.tokens
                self.stats.embedded_ids.append(row["id"])
            return row
        except Exception:
            self.stats.failed += 1
            log.exception("movie %s failed", tmdb_id)
            return None


async def store_movie(conn, record: MovieRecord, embedding) -> asyncpg.Record:
    slug = record.slug
    taken = await conn.fetchval(
        "SELECT 1 FROM movies WHERE slug = $1 AND tmdb_id <> $2", slug, record.tmdb_id
    )
    if taken:
        slug = f"{slug}-{record.tmdb_id}"

    row = await conn.fetchrow(
        """
        INSERT INTO movies (tmdb_id, slug, title, overview, release_date, runtime, director,
                            genres, vote_average, popularity, poster_path, backdrop_path,
                            video_url, embedding, embedding_tokens)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15)
        ON CONFLICT (tmdb_id) DO UPDATE SET
            title = EXCLUDED.title, overview = EXCLUDED.overview,
            release_date = EXCLUDED.release_date, runtime = EXCLUDED.runtime,
            director = EXCLUDED.director, genres = EXCLUDED.genres,
            vote_average = EXCLUDED.vote_average, popularity = EXCLUDED.popularity,
            poster_path = EXCLUDED.poster_path, backdrop_path = EXCLUDED.backdrop_path,
            video_url = EXCLUDED.video_url,
            embedding = COALESCE(EXCLUDED.embedding, movies.embedding),
            embedding_tokens = CASE WHEN EXCLUDED.embedding IS NULL
                                    THEN movies.embedding_tokens ELSE EXCLUDED.embedding_tokens END,
            updated_at = now()
        RETURNING id, slug, title, genres, vote_average, popularity, release_date,
                  is_available, embedding
        """,
        record.tmdb_id,
        slug,
        record.title,
        record.overview,
        record.release_date,
        record.runtime,
        record.director,
        record.genres,
        record.vote_average,
        record.popularity,
        record.poster_path,
        record.backdrop_path,
        record.video_url,
        embedding.vector.astype("float32") if embedding is not None else None,
        embedding.tokens if embedding is not None else 0,
    )

    for member in record.cast:
        actor_id = await conn.fetchval(
            """
            INSERT INTO actors (tmdb_id, name, profile_path, popularity) VALUES ($1,$2,$3,$4)
            ON CONFLICT (tmdb_id) DO UPDATE SET
                name = EXCLUDED.name, profile_path = EXCLUDED.profile_path,
                popularity = EXCLUDED.popularity
            RETURNING id
            """,
            member.tmdb_id,
            member.name,
            member.profile_path,
            member.popularity,
        )
        await conn.execute(
            "INSERT INTO movie_actors VALUES ($1,$2) ON CONFLICT DO NOTHING", row["id"], actor_id
        )
    return row


async def record_run(pool: asyncpg.Pool, stats: RunStats, cost: float, duration: float, status: str):
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO pipeline_runs (task_name, movies_processed, total_tokens,
                                       estimated_cost_usd, duration_seconds, status)
            VALUES ('ingest', $1, $2, $3, $4, $5)
            """,
            stats.processed,
            stats.tokens,
            cost,
            duration,
            status,
        )


async def main() -> None:
    parser = argparse.ArgumentParser(description="Load movies from TMDB and embed them")
    parser.add_argument("--pages", type=int, default=3)
    parser.add_argument("--language", default="en-US")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    started = time.perf_counter()

    pool = await asyncpg.create_pool(settings.database_url, init=register_vector, max_size=10)
    qdrant = AsyncQdrantClient(url=settings.qdrant_url)
    redis = Redis.from_url(settings.redis_url)
    embedder = GeminiEmbedder(
        settings.gemini_api_key, settings.embedding_model, settings.embedding_dim
    )
    stats = RunStats()
    status = "failed"
    indexed = rebuilt = 0
    try:
        async with httpx.AsyncClient(timeout=20) as http:
            pipeline = IngestionPipeline(pool, TMDBClient(http, settings.tmdb_api_key), embedder)
            stats = pipeline.stats
            rows = await pipeline.run(args.pages, args.language)

        await ensure_collection(qdrant, settings.qdrant_collection, settings.embedding_dim)
        indexed = await sync_movies(qdrant, settings.qdrant_collection, rows)

        # Users who rated a movie before it had a vector did not count it; recount them.
        if stats.embedded_ids:
            async with pool.acquire() as conn:
                users = await users_referencing(conn, stats.embedded_ids)
            rebuilt = await rebuild_users(pool, redis, users, settings.embedding_dim)

        if stats.quota_hit:
            status = "quota_reached"
        elif stats.failed or stats.embed_failed:
            status = "partial"
        else:
            status = "success"
    finally:
        # Recorded even when the run crashes, so spent tokens are never lost from the log.
        duration = time.perf_counter() - started
        cost = stats.tokens / 1000 * settings.cost_per_1k_tokens
        try:
            await record_run(pool, stats, cost, duration, status)
        finally:
            log.info(
                "%s: %d stored, %d embedded, %d without vector, %d failed, %d indexed in Qdrant, "
                "%d users rebuilt, %d tokens ($%.4f), %.1fs",
                status,
                stats.processed,
                stats.embedded,
                stats.embed_failed,
                stats.failed,
                indexed,
                rebuilt,
                stats.tokens,
                cost,
                duration,
            )
            await pool.close()
            await qdrant.close()
            await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
