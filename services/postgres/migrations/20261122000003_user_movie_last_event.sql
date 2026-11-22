-- migrate:up
-- Spec 002 · RF-31, D-25: last event applied per user and movie, so a replayed
-- dead-letter that a later event already superseded is skipped. favorites and dislikes
-- cannot answer this: removing one deletes its row. Existing users start with no rows,
-- so their older dead-letters are never treated as superseded (plan 3.2).
CREATE TABLE user_movie_last_event (
    user_id       BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    movie_id      BIGINT NOT NULL REFERENCES movies (id) ON DELETE CASCADE,
    last_event_id TEXT   NOT NULL,
    PRIMARY KEY (user_id, movie_id)
);

-- migrate:down
DROP TABLE user_movie_last_event;
