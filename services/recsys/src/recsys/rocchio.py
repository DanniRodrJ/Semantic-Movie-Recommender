"""Incremental Rocchio taste model.

Same formula as the original ``UserProfile.update_preference_vector``:

* favorites weigh +2.0,
* recently watched movies weigh +0.5 (only when they are not favorites),
* dislikes weigh -0.5 and are ignored while the user has no positive anchors,
* the centroid is L2-normalized.

What changes is how it is computed. The original reloaded every vector of the
user and recalculated the whole centroid inside the HTTP request, on every click.
Here each event produces small deltas (which movies changed weight, and by how
much) and the state is updated in O(1) with those deltas. ``recompute`` rebuilds
the same state from scratch and is used by the tests and by the rebuild job.

The recent-history window holds the last 50 *distinct* movies watched, so
watching the same movie several times cannot outweigh explicit feedback.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

import numpy as np

FAVORITE_WEIGHT = 2.0
RECENT_WATCH_WEIGHT = 0.5
DISLIKE_WEIGHT = 0.5  # subtracted
HISTORY_WINDOW = 50


class EventType(StrEnum):
    FAVORITE_ON = "favorite_on"
    FAVORITE_OFF = "favorite_off"
    DISLIKE_ON = "dislike_on"
    DISLIKE_OFF = "dislike_off"
    WATCHED = "watched"


@dataclass(frozen=True)
class Delta:
    """Weight change of one movie. Positive and negative parts are tracked apart."""

    movie_id: int
    pos_change: float
    neg_change: float


@dataclass
class Membership:
    """Which movies currently count for a user, and in which role."""

    favorites: set[int] = field(default_factory=set)
    dislikes: set[int] = field(default_factory=set)
    window: list[int] = field(default_factory=list)  # most recent first, distinct

    def positive_weight(self, movie_id: int) -> float:
        if movie_id in self.favorites:
            return FAVORITE_WEIGHT
        if movie_id in self.window:
            return RECENT_WATCH_WEIGHT
        return 0.0

    def negative_weight(self, movie_id: int) -> float:
        return DISLIKE_WEIGHT if movie_id in self.dislikes else 0.0

    def apply(self, event: EventType, movie_id: int) -> list[Delta]:
        """Mutate the membership and return the weight changes it caused."""
        affected = {movie_id}
        before = {m: (self.positive_weight(m), self.negative_weight(m)) for m in affected}

        # A movie is either a favorite or a dislike, never both (same as the original).
        if event is EventType.FAVORITE_ON:
            self.favorites.add(movie_id)
            self.dislikes.discard(movie_id)
        elif event is EventType.FAVORITE_OFF:
            self.favorites.discard(movie_id)
        elif event is EventType.DISLIKE_ON:
            self.dislikes.add(movie_id)
            self.favorites.discard(movie_id)
        elif event is EventType.DISLIKE_OFF:
            self.dislikes.discard(movie_id)
        elif event is EventType.WATCHED:
            if movie_id in self.window:
                self.window.remove(movie_id)
                self.window.insert(0, movie_id)
            else:
                self.window.insert(0, movie_id)
                if len(self.window) > HISTORY_WINDOW:
                    evicted = self.window[-1]
                    # The evicted movie still counts in "before", so compute it first.
                    before[evicted] = (self.positive_weight(evicted), self.negative_weight(evicted))
                    self.window.pop()
                    affected.add(evicted)
        else:  # pragma: no cover - StrEnum keeps this exhaustive
            raise ValueError(f"unknown event {event!r}")

        deltas = []
        for m in affected:
            old_pos, old_neg = before[m]
            pos_change = self.positive_weight(m) - old_pos
            neg_change = self.negative_weight(m) - old_neg
            if pos_change or neg_change:
                deltas.append(Delta(m, pos_change, neg_change))
        return deltas


@dataclass
class TasteState:
    pos_sum: np.ndarray
    pos_weight: float
    neg_sum: np.ndarray
    neg_weight: float

    @classmethod
    def empty(cls, dim: int) -> TasteState:
        return cls(np.zeros(dim), 0.0, np.zeros(dim), 0.0)

    def apply(self, deltas: Iterable[Delta], vectors: Mapping[int, np.ndarray]) -> None:
        """Add the deltas. Movies without an embedding do not count, as before."""
        for d in deltas:
            vector = vectors.get(d.movie_id)
            if vector is None:
                continue
            if d.pos_change:
                self.pos_sum += d.pos_change * vector
                self.pos_weight += d.pos_change
            if d.neg_change:
                self.neg_sum += d.neg_change * vector
                self.neg_weight += d.neg_change
        # Weights are multiples of 0.5, so they are exact in floating point.
        # Reset the sums when they reach zero so rounding drift cannot pile up.
        if self.pos_weight <= 0:
            self.pos_sum[:] = 0.0
            self.pos_weight = 0.0
        if self.neg_weight <= 0:
            self.neg_sum[:] = 0.0
            self.neg_weight = 0.0

    def centroid(self) -> np.ndarray | None:
        """Normalized preference vector, or None when there are no positive anchors."""
        if self.pos_weight <= 0:
            return None
        combined = (self.pos_sum - self.neg_sum) / (self.pos_weight + self.neg_weight)
        norm = np.linalg.norm(combined)
        if norm == 0:
            return None
        return combined / norm


def recompute(membership: Membership, vectors: Mapping[int, np.ndarray], dim: int) -> TasteState:
    """Rebuild the state from scratch (rebuild job and tests)."""
    state = TasteState.empty(dim)
    candidates = membership.favorites | set(membership.window) | membership.dislikes
    deltas = [
        Delta(m, membership.positive_weight(m), membership.negative_weight(m))
        for m in sorted(candidates)
    ]
    state.apply(deltas, vectors)
    return state
