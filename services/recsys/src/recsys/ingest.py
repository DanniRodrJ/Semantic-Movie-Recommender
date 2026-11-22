"""Ingestion pipeline: TMDB -> Gemini multimodal embedding -> PostgreSQL + Qdrant.

The legacy Celery task processed one movie at a time with about 4 seconds of
``time.sleep`` per movie. Here every movie is an independent task: TMDB calls and
poster downloads run concurrently under their own limit, Gemini calls under the
embedder's limit, and rate limits are handled with backoff instead of fixed sleeps.

If the daily Gemini quota runs out, the remaining movies are still stored with
their metadata and no vector, and the next run embeds only those.

    uv run python -m recsys.ingest            # catalog_size from settings (500)
    uv run python -m recsys.ingest --size 45
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date

import asyncpg
import httpx
from pgvector.asyncpg import register_vector
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis

from recsys.alerts import ALERT_STATUSES, format_alert, send_alert
from recsys.config import get_settings
from recsys.embeddings import GeminiEmbedder, QuotaExhausted
from recsys.fingerprint import embedding_fingerprint
from recsys.logs import configure_logging
from recsys.run_lock import exclusive_run
from recsys.vector_index import ensure_collection, sync_movies
from recsys.worker import rebuild_users, users_referencing

log = logging.getLogger("recsys.ingest")

TMDB_API = "https://api.themoviedb.org/3"
POSTER_URL = "https://image.tmdb.org/t/p/w500{path}"
CAST_SIZE = 5
LANGUAGE = "en-US"  # spec 001 · RF-3
PAGE_SIZE = 20  # results per TMDB discover page
MAX_DISCOVER_PAGES = 500  # TMDB does not serve discover pages beyond this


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
    without_vector: int = 0
    quota_hit: bool = False
    embedded_ids: list[int] = field(default_factory=list)


def pages_for(size: int) -> int:
    """Discover pages needed for the ``size`` most popular movies (spec 001 · RF-1)."""
    return max(1, math.ceil(size / PAGE_SIZE))


def needs_embedding(*, has_vector: bool, stored: str | None, current: str) -> bool:
    """Spec 001 · RF-17, RF-18: embed when there is no vector or what is embedded changed.

    A vector without a stored fingerprint predates fingerprints: it was built from the
    same text, so it is kept and only the fingerprint is recorded (plan 3.2).
    """
    if not has_vector:
        return True
    if stored is None:
        return False
    return stored != current


@dataclass(frozen=True)
class KnownMovie:
    has_vector: bool
    fingerprint: str | None


class IngestionPipeline:
    def __init__(self, pool: asyncpg.Pool, tmdb: TMDBClient, embedder: GeminiEmbedder) -> None:
        self._pool = pool
        self._tmdb = tmdb
        self._embedder = embedder
        self._quota = asyncio.Event()
        self.stats = RunStats()

    async def _discover(self, size: int) -> list[int]:
        """The ``size`` most popular distinct movie ids (RF-1, RF-4).

        Pages are fetched concurrently, and the popularity order can shift between them,
        so pages repeat movies. Duplicates are dropped and more pages are fetched until
        there are ``size`` distinct ids or the listing runs out.
        """
        seen: dict[int, None] = {}
        next_page, last_page = 1, MAX_DISCOVER_PAGES
        while len(seen) < size and next_page <= last_page:
            batch = range(next_page, min(last_page, next_page + pages_for(size - len(seen)) - 1) + 1)
            listings = await asyncio.gather(
                *(
                    self._tmdb.get_json(
                        "/discover/movie",
                        language=LANGUAGE,
                        sort_by="popularity.desc",
                        include_adult="false",
                        page=page,
                    )
                    for page in batch
                )
            )
            next_page = batch.stop
            if not any(listing.get("results") for listing in listings):
                break
            for listing in listings:
                last_page = min(last_page, listing.get("total_pages") or last_page)
                seen.update(dict.fromkeys(m["id"] for m in listing.get("results", [])))
        return list(seen)[:size]

    async def run(self, size: int) -> list[asyncpg.Record]:
        listed = await self._discover(size)

        async with self._pool.acquire() as conn:
            # Movies stored without a vector (quota ran out, Gemini failed) get one even
            # if they left the top (RF-22).
            pending = [
                r["tmdb_id"]
                for r in await conn.fetch(
                    "SELECT tmdb_id FROM movies WHERE embedding IS NULL AND NOT (tmdb_id = ANY($1))",
                    listed,
                )
            ]
            targets = listed + pending
            known = {
                r["tmdb_id"]: KnownMovie(r["has_vector"], r["embedding_fingerprint"])
                for r in await conn.fetch(
                    """
                    SELECT tmdb_id, embedding IS NOT NULL AS has_vector, embedding_fingerprint
                    FROM movies WHERE tmdb_id = ANY($1)
                    """,
                    targets,
                )
            }
        log.info(
            "%d movies listed, %d pending from earlier runs, %d already stored",
            len(listed),
            len(pending),
            len(known),
        )

        rows = await asyncio.gather(
            *(self._process(tmdb_id, known.get(tmdb_id)) for tmdb_id in targets)
        )
        return [r for r in rows if r is not None]

    async def _process(self, tmdb_id: int, known: KnownMovie | None):
        try:
            details = await self._tmdb.get_json(
                f"/movie/{tmdb_id}", language=LANGUAGE, append_to_response="credits,videos"
            )
            record = parse_details(details)
            current = embedding_fingerprint(record.rich_text, record.poster_path)
            embed = needs_embedding(
                has_vector=known is not None and known.has_vector,
                stored=known.fingerprint if known else None,
                current=current,
            )

            embedding = None
            if embed and not self._quota.is_set():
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

            # The fingerprint is stored only when it describes the stored vector: a new
            # vector, or one that did not need regenerating. A failed regeneration keeps
            # the old fingerprint, so the next run retries it.
            fingerprint = current if (embedding is not None or not embed) else None
            async with self._pool.acquire() as conn, conn.transaction():
                row = await store_movie(conn, record, embedding, fingerprint)

            self.stats.processed += 1
            if row["embedding"] is None:
                self.stats.without_vector += 1
            if embedding is not None:
                self.stats.embedded += 1
                self.stats.tokens += embedding.tokens
                self.stats.embedded_ids.append(row["id"])
            return row
        except Exception:
            self.stats.failed += 1
            log.exception("movie %s failed", tmdb_id)
            return None


async def store_movie(
    conn, record: MovieRecord, embedding, fingerprint: str | None = None
) -> asyncpg.Record:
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
                            video_url, embedding, embedding_tokens, embedding_fingerprint)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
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
            embedding_fingerprint = COALESCE(EXCLUDED.embedding_fingerprint,
                                             movies.embedding_fingerprint),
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
        fingerprint,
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


async def refresh_tastes(pool: asyncpg.Pool, redis: Redis, movie_ids, dim: int) -> int:
    """Spec 001 · RF-19: recount every user who rated a movie whose vector is new."""
    movie_ids = list(movie_ids)
    if not movie_ids:
        return 0
    async with pool.acquire() as conn:
        users = await users_referencing(conn, movie_ids)
    return await rebuild_users(pool, redis, users, dim)


async def record_run(
    pool: asyncpg.Pool,
    stats: RunStats,
    cost: float,
    duration: float,
    status: str,
    task_name: str = "ingest",
) -> int:
    """Spec 001 · RF-29: one row per run, whatever its outcome. Returns its id."""
    async with pool.acquire() as conn:
        return await conn.fetchval(
            """
            INSERT INTO pipeline_runs (task_name, movies_processed, movies_embedded,
                                       movies_without_vector, movies_failed, total_tokens,
                                       estimated_cost_usd, duration_seconds, status)
            VALUES ($9, $1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING id
            """,
            stats.processed,
            stats.embedded,
            stats.without_vector,
            stats.failed,
            stats.tokens,
            cost,
            duration,
            status,
            task_name,
        )


@dataclass
class RunReport:
    status: str
    stats: RunStats
    indexed: int = 0
    rebuilt: int = 0
    cost: float = 0.0
    duration: float = 0.0
    run_id: int | None = None


def final_status(stats: RunStats) -> str:
    if stats.quota_hit:
        return "quota_reached"
    if stats.failed or stats.embed_failed:
        return "partial"
    return "success"


async def run_ingestion(
    *,
    pool: asyncpg.Pool,
    dsn: str,
    tmdb,
    embedder,
    qdrant: AsyncQdrantClient,
    redis: Redis,
    size: int,
    dim: int,
    collection: str,
    cost_per_1k_tokens: float,
    alert: Callable[[str], Awaitable[bool]] | None = None,
) -> RunReport:
    """One complete ingestion: lock, load, index, recount tastes and record the run.

    The run row is written even if the run raises, so spent tokens are never lost from
    the log; the exception still propagates. Runs that fail or run out of quota send
    ``alert`` a summary (RF-30); an alert that fails changes nothing (RF-31).
    """
    started = time.perf_counter()
    async with exclusive_run(dsn) as acquired:
        if not acquired:
            report = RunReport("skipped_concurrent_run", RunStats(), duration=time.perf_counter() - started)
            log.warning("another catalog run is in progress; this one does nothing")
            await record_run(pool, report.stats, 0.0, report.duration, report.status)
            return report

        report = RunReport("failed", RunStats())
        try:
            pipeline = IngestionPipeline(pool, tmdb, embedder)
            report.stats = pipeline.stats
            rows = await pipeline.run(size)

            await ensure_collection(qdrant, collection, dim)
            report.indexed = await sync_movies(qdrant, collection, rows)
            # Users who rated a movie before its vector existed or changed (RF-19).
            report.rebuilt = await refresh_tastes(pool, redis, report.stats.embedded_ids, dim)
            report.status = final_status(report.stats)
        finally:
            report.duration = time.perf_counter() - started
            report.cost = report.stats.tokens / 1000 * cost_per_1k_tokens
            report.run_id = await record_run(
                pool, report.stats, report.cost, report.duration, report.status
            )
            if alert is not None and report.status in ALERT_STATUSES:
                try:
                    await alert(format_alert(report))
                except Exception as exc:  # noqa: BLE001 - an alert never changes the run
                    log.error("alert could not be sent: %s", type(exc).__name__)
            log.info(
                "%s: %d stored, %d embedded, %d without vector, %d failed, %d indexed, "
                "%d users rebuilt, %d tokens ($%.4f), %.1fs",
                report.status,
                report.stats.processed,
                report.stats.embedded,
                report.stats.without_vector,
                report.stats.failed,
                report.indexed,
                report.rebuilt,
                report.stats.tokens,
                report.cost,
                report.duration,
            )
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description="Load movies from TMDB and embed them")
    parser.add_argument(
        "--size", type=int, default=None, help="most popular movies to cover (default: settings)"
    )
    args = parser.parse_args()

    configure_logging()
    settings = get_settings()
    pool = await asyncpg.create_pool(settings.database_url, init=register_vector, max_size=10)
    qdrant = AsyncQdrantClient(url=settings.qdrant_url)
    redis = Redis.from_url(settings.redis_url)
    try:
        async with httpx.AsyncClient(timeout=20) as http:

            async def alert(text: str) -> bool:
                return await send_alert(
                    http, settings.telegram_bot_token, settings.telegram_chat_id, text
                )

            await run_ingestion(
                pool=pool,
                dsn=settings.database_url,
                tmdb=TMDBClient(http, settings.tmdb_api_key),
                embedder=GeminiEmbedder(
                    settings.gemini_api_key, settings.embedding_model, settings.embedding_dim
                ),
                qdrant=qdrant,
                redis=redis,
                size=args.size or settings.catalog_size,
                dim=settings.embedding_dim,
                collection=settings.qdrant_collection,
                cost_per_1k_tokens=settings.cost_per_1k_tokens,
                alert=alert,
            )
    finally:
        await pool.close()
        await qdrant.close()
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
