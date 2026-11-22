"""Persistence of the taste state: PostgreSQL is durable, Redis is the hot copy.

The Go read service only reads ``taste:{user_id}`` from Redis (768 float32, little
endian). A missing key means the user has no positive anchors yet.
"""

import numpy as np
from redis.asyncio import Redis

from recsys.rocchio import TasteState


def redis_key(user_id: int) -> str:
    return f"taste:{user_id}"


async def publish_centroid(redis: Redis, user_id: int, state: TasteState) -> None:
    centroid = state.centroid()
    if centroid is None:
        await redis.delete(redis_key(user_id))
    else:
        await redis.set(redis_key(user_id), centroid.astype("<f4").tobytes())


async def load_state(conn, user_id: int, dim: int) -> tuple[TasteState, list[int], str | None]:
    """Lock the user for this transaction and return (state, window, last_event_id).

    An advisory lock is used instead of only ``FOR UPDATE`` because a new user has no
    row to lock yet, and the worker and the rebuild job must never interleave.
    """
    await conn.execute("SELECT pg_advisory_xact_lock($1)", user_id)
    row = await conn.fetchrow(
        """
        SELECT pos_sum, pos_weight, neg_sum, neg_weight, window_ids, last_event_id
        FROM user_taste_state WHERE user_id = $1 FOR UPDATE
        """,
        user_id,
    )
    if row is None:
        return TasteState.empty(dim), [], None
    state = TasteState(
        np.asarray(row["pos_sum"], dtype=np.float64),
        row["pos_weight"],
        np.asarray(row["neg_sum"], dtype=np.float64),
        row["neg_weight"],
    )
    return state, list(row["window_ids"]), row["last_event_id"]


async def save_state(
    conn, user_id: int, state: TasteState, window: list[int], last_event_id: str | None = None
) -> None:
    await conn.execute(
        """
        INSERT INTO user_taste_state (user_id, pos_sum, pos_weight, neg_sum, neg_weight,
                                      window_ids, last_event_id, version)
        VALUES ($1, $2, $3, $4, $5, $6, $7, 1)
        ON CONFLICT (user_id) DO UPDATE SET
            pos_sum = EXCLUDED.pos_sum,
            pos_weight = EXCLUDED.pos_weight,
            neg_sum = EXCLUDED.neg_sum,
            neg_weight = EXCLUDED.neg_weight,
            window_ids = EXCLUDED.window_ids,
            last_event_id = COALESCE(EXCLUDED.last_event_id, user_taste_state.last_event_id),
            version = user_taste_state.version + 1,
            updated_at = now()
        """,
        user_id,
        state.pos_sum.tolist(),
        state.pos_weight,
        state.neg_sum.tolist(),
        state.neg_weight,
        window,
        last_event_id,
    )
