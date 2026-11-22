-- migrate:up
-- Spec 001 · RF-17, RF-18: fingerprint of what was embedded (rich text + poster path).
-- NULL for movies embedded before this column existed; the next ingestion fills it in
-- without regenerating the vector (plan 3.2).
ALTER TABLE movies ADD COLUMN embedding_fingerprint TEXT;

-- Spec 001 · RF-29: full counts of each run.
ALTER TABLE pipeline_runs
    ADD COLUMN movies_embedded       INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN movies_without_vector INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN movies_failed         INTEGER NOT NULL DEFAULT 0;

-- migrate:down
ALTER TABLE pipeline_runs
    DROP COLUMN movies_failed,
    DROP COLUMN movies_without_vector,
    DROP COLUMN movies_embedded;

ALTER TABLE movies DROP COLUMN embedding_fingerprint;
