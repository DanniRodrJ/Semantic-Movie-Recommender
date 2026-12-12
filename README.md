# Semantic Movie Recommender

A movie recommender with semantic search and personal recommendations that update with
every interaction. It is a rebuild, from scratch, of an earlier single Django app into
concurrent services, each one specified, tested and measured before it is called done.

**Status:** in progress. The catalog ingestion and the taste worker are complete; the
accounts API, the read service and the frontend are next.

| Part | Status | Spec |
|---|---|---|
| Catalog ingestion (TMDB → Gemini embeddings → Postgres → Qdrant) | Done | [001](specs/001-ingesta-catalogo/spec.md) |
| Taste worker (interaction events → taste vector) | Done | [002](specs/002-worker-gustos/spec.md) |
| Accounts and interactions API (FastAPI, JWT) | Next | 003 |
| Read service: hybrid search and recommendations (Go) | Planned | 004 |
| Frontend | Planned | — |

## Architecture

```mermaid
flowchart LR
    TMDB[(TMDB)] --> ING[Ingestion<br/>weekly + on demand]
    GEM[(Gemini embeddings)] --> ING
    ING --> PG[(Postgres + pgvector<br/>source of truth)]
    ING --> QD[(Qdrant<br/>search index)]
    API[Accounts API<br/>planned] -- interaction events --> RS[(Redis Streams<br/>8 partitions)]
    RS --> W[Taste worker]
    W --> PG
    W -- taste vector --> RV[(Redis<br/>taste:user)]
    RV --> READ[Read service<br/>planned]
    QD --> READ
```

- **Postgres is the source of truth.** Qdrant and the Redis taste vectors are derived and
  can be rebuilt from it without calling any external API.
- **Concurrency is a requirement, not an optimization.** All I/O is async with explicit
  limits (pool sizes, semaphores, timeouts). Writes that depend on order are serialized
  per user, never globally, and nothing waits on a fixed sleep.

### Catalog ingestion (`services/recsys`, spec 001)

Selects the most popular movies on TMDB (500 by default), stores them in Postgres and
embeds each one with `gemini-embedding-2` from its descriptive text and its poster. A
movie is embedded again only when that text or poster changes, so a repeat run makes no
Gemini calls. It runs weekly on a scheduler container and on demand, records every run,
and sends a Telegram alert when a run fails or runs out of quota.

### Taste worker (`services/recsys`, spec 002)

Each interaction (favorite, dislike, watched) is an event on a Redis Stream partitioned
by user. The worker applies a user's events in order, in one transaction per user, and
updates the taste vector in constant time with Rocchio deltas (favorite +2.0, recent
watch +0.5, dislike −0.5). Users are processed concurrently.

- At-least-once delivery, applied exactly once: each user's state stores the last event
  applied, and events are acknowledged only after their transaction commits.
- A failing user is set aside with a growing, jittered delay while the rest of its
  partition keeps flowing. Attempts are counted in Redis, so a restart does not reset them.
- After five failures, or at once for a malformed event or a missing movie or user, the
  event goes to a dead-letter stream with its reason and time. Dead-letters raise one
  grouped Telegram alert at most every 15 minutes and can be replayed, skipping events a
  later one already superseded.
- `--rebuild` recomputes every user from Postgres when Redis loses its data.

## Measured

| What | Result |
|---|---|
| Taste freshness, publish → vector in Redis (load test: 200 events/s for 60 s, 1 000 users) | p50 70 ms · **p95 332 ms** · p99 510 ms |
| Incremental vectors vs. a full recompute (sample of 20 users after the load test) | 20 of 20 equal (1e-9) |
| Ingestion of the top 500 movies, 101 new embeddings | 95.7 s · 36,439 tokens · $0.0007 |
| Repeat ingestion with nothing changed | 15.5 s · 0 Gemini calls |

## Run it locally

Requirements: Docker, [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```powershell
cd services
Copy-Item .env.example .env   # then fill in the keys
docker compose up -d          # Postgres, Redis, Qdrant, migrations, worker, scheduler
```

From `services/recsys/`:

| Task | Command |
|---|---|
| Ingest the catalog (spends Gemini quota) | `uv run python -m recsys.ingest --size 500` |
| Rebuild the search index from Postgres | `uv run python -m recsys.reindex` |
| Recompute every taste vector | `uv run python -m recsys.worker --rebuild` |
| Replay dead-letters (preview with `--dry-run`) | `uv run python -m recsys.worker --replay` |
| Load test of the worker | `uv run python scripts/load_worker.py` |

## Tests

From `services/recsys/`, with the stack up:

```powershell
uv run pytest              # 146 tests; the integration ones use real Postgres and Redis
uvx ruff check src tests
.\scripts\mutate.ps1 -Mutate src/recsys/retry.py -Tests tests/test_retry.py
```

Integration tests use a scratch database for migrations, Redis database 15 and temporary
users, so they never touch real data. Mutation testing runs
[mutmut](https://github.com/boxed/mutmut) in a throwaway container, one mutant at a time.

## How it is built

Every change is classified before any code: a direct change, a short change document, or a
full spec. A spec states its requirements in EARS, gets a plan and a task list, and each
task closes with evidence: a test written before the code and, where it applies, a run
against the real services. Every functional requirement is traced to its tests in an
appendix of its spec. Product and architecture decisions live in
[decisions.md](decisions.md).

Tests are checked from outside the agent that writes them: one subagent lists the cases
from the spec alone before a block is built, and another reads the mutants that survive
once it is done.

## Repository layout

```
services/
  docker-compose.yml     Postgres, Redis, Qdrant, migrations, worker, scheduler
  postgres/migrations/   schema, versioned with dbmate
  recsys/                Python package: ingestion, search index, taste worker
specs/                   one folder per spec: spec.md, plan.md, tasks.md
changes/                 short change documents
decisions.md             decision log
constitution.md          the principles every change must meet
```
