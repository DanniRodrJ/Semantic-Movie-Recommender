-- migrate:up
-- Baseline: the schema that existed before migrations (D-07). Every statement is
-- idempotent, so this migration also runs on the development database created by the
-- old init script without changing it, and dbmate just records it as applied.


CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS movies (
    id               BIGINT PRIMARY KEY,
    tmdb_id          INTEGER UNIQUE NOT NULL,
    slug             TEXT UNIQUE NOT NULL,
    title            TEXT NOT NULL,
    overview         TEXT NOT NULL DEFAULT '',
    release_date     DATE,
    runtime          INTEGER,
    director         TEXT,
    poster_path      TEXT,
    backdrop_path    TEXT,
    video_url        TEXT,
    genres           TEXT[] NOT NULL DEFAULT '{}',
    vote_average     REAL NOT NULL DEFAULT 0,
    popularity       REAL NOT NULL DEFAULT 0,
    is_available     BOOLEAN NOT NULL DEFAULT TRUE,
    embedding        vector(768),
    embedding_tokens INTEGER NOT NULL DEFAULT 0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE SEQUENCE IF NOT EXISTS movies_id_seq OWNED BY movies.id;
ALTER TABLE movies ALTER COLUMN id SET DEFAULT nextval('movies_id_seq');

-- Lexical search: trigram index on the title (replaces the unindexed icontains scan).
CREATE INDEX IF NOT EXISTS movies_title_trgm_idx ON movies USING gin (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS movies_genres_idx ON movies USING gin (genres);
CREATE INDEX IF NOT EXISTS movies_popularity_idx ON movies (popularity DESC);
CREATE INDEX IF NOT EXISTS movies_vote_idx ON movies (vote_average DESC);
CREATE INDEX IF NOT EXISTS movies_release_idx ON movies (release_date DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS actors (
    id           BIGSERIAL PRIMARY KEY,
    tmdb_id      INTEGER UNIQUE,
    name         TEXT NOT NULL,
    profile_path TEXT,
    popularity   REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS movie_actors (
    movie_id BIGINT NOT NULL REFERENCES movies (id) ON DELETE CASCADE,
    actor_id BIGINT NOT NULL REFERENCES actors (id) ON DELETE CASCADE,
    PRIMARY KEY (movie_id, actor_id)
);

CREATE TABLE IF NOT EXISTS users (
    id               BIGSERIAL PRIMARY KEY,
    username         TEXT UNIQUE NOT NULL,
    email            TEXT UNIQUE,
    password_hash    TEXT NOT NULL,
    avatar_style     TEXT NOT NULL DEFAULT 'bottts',
    onboarding_done  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS favorites (
    user_id    BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    movie_id   BIGINT NOT NULL REFERENCES movies (id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, movie_id)
);

CREATE TABLE IF NOT EXISTS dislikes (
    user_id    BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    movie_id   BIGINT NOT NULL REFERENCES movies (id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, movie_id)
);

CREATE TABLE IF NOT EXISTS watch_events (
    id         BIGSERIAL PRIMARY KEY,
    user_id    BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    movie_id   BIGINT NOT NULL REFERENCES movies (id) ON DELETE CASCADE,
    watched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS watch_events_user_time_idx ON watch_events (user_id, watched_at DESC);

-- Incremental Rocchio state, one row per user (see recsys/rocchio.py).
-- The positive and negative sums are kept apart so dislikes can be ignored
-- while the user has no positive anchors, exactly like the original formula.
-- Sums are float64 arrays (pgvector is float32) so repeated updates do not drift.
CREATE TABLE IF NOT EXISTS user_taste_state (
    user_id     BIGINT PRIMARY KEY REFERENCES users (id) ON DELETE CASCADE,
    pos_sum     DOUBLE PRECISION[] NOT NULL,
    pos_weight  DOUBLE PRECISION NOT NULL DEFAULT 0,
    neg_sum     DOUBLE PRECISION[] NOT NULL,
    neg_weight  DOUBLE PRECISION NOT NULL DEFAULT 0,
    window_ids  BIGINT[] NOT NULL DEFAULT '{}',
    version     BIGINT NOT NULL DEFAULT 0,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS search_analytics (
    id                 BIGSERIAL PRIMARY KEY,
    user_id            BIGINT REFERENCES users (id) ON DELETE SET NULL,
    query              TEXT NOT NULL,
    latency_ms         DOUBLE PRECISION NOT NULL,
    lexical_count      INTEGER NOT NULL DEFAULT 0,
    semantic_count     INTEGER NOT NULL DEFAULT 0,
    results_count      INTEGER NOT NULL DEFAULT 0,
    embedding_cached   BOOLEAN NOT NULL DEFAULT FALSE,
    semantic_timed_out BOOLEAN NOT NULL DEFAULT FALSE,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id                 BIGSERIAL PRIMARY KEY,
    task_name          TEXT NOT NULL,
    movies_processed   INTEGER NOT NULL DEFAULT 0,
    total_tokens       INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,
    duration_seconds   DOUBLE PRECISION NOT NULL,
    status             TEXT NOT NULL,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Last Redis Stream entry applied; redelivered events at or before it are skipped.
-- Added with ALTER (not in CREATE TABLE) so a fresh database gets the same column
-- order as the development database, where it was added by hand before migrations.
ALTER TABLE user_taste_state ADD COLUMN IF NOT EXISTS last_event_id TEXT;

-- migrate:down
DROP TABLE IF EXISTS pipeline_runs, search_analytics, user_taste_state, watch_events,
    dislikes, favorites, users, movie_actors, actors, movies CASCADE;
DROP SEQUENCE IF EXISTS movies_id_seq;
