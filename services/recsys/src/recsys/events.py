"""Interaction events on Redis Streams, partitioned by user.

Every event of a user lands in the same stream (``events:{user_id % partitions}``),
and each stream is consumed by a single owner, so a user's events are always
applied in the order they happened. Different users are processed concurrently.

The API only validates the request and publishes here; the worker is the single
writer of favorites, dislikes, watch history and the taste state.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis

from recsys.rocchio import EventType

STREAM_PREFIX = "events"
DEAD_LETTER_STREAM = "events:dead"
CONSUMER_GROUP = "taste-worker"
STREAM_MAXLEN = 1_000_000


def stream_for(user_id: int, partitions: int) -> str:
    return f"{STREAM_PREFIX}:{user_id % partitions}"


async def publish(
    redis: Redis, user_id: int, movie_id: int, event: EventType, partitions: int
) -> str:
    """Append an interaction and return its stream id."""
    entry_id = await redis.xadd(
        stream_for(user_id, partitions),
        {"user_id": user_id, "movie_id": movie_id, "type": event.value},
        maxlen=STREAM_MAXLEN,
        approximate=True,
    )
    return entry_id.decode() if isinstance(entry_id, bytes) else entry_id


@dataclass(frozen=True)
class Event:
    stream_id: str
    user_id: int
    movie_id: int
    type: EventType

    @property
    def occurred_at(self) -> datetime:
        """Stream ids start with the publish time in milliseconds."""
        return datetime.fromtimestamp(int(self.stream_id.split("-")[0]) / 1000, tz=UTC)


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def parse_event(stream_id, fields: dict | None) -> Event:
    """Raise ValueError for malformed entries so they go to the dead-letter stream."""
    if not fields:
        raise ValueError("entry has no fields")
    data = {_text(k): _text(v) for k, v in fields.items()}
    return Event(
        stream_id=_text(stream_id),
        user_id=int(data["user_id"]),
        movie_id=int(data["movie_id"]),
        type=EventType(data["type"]),
    )


def id_key(stream_id: str) -> tuple[int, int]:
    """Stream ids compare numerically by (milliseconds, sequence)."""
    ms, _, seq = stream_id.partition("-")
    return int(ms), int(seq or 0)
