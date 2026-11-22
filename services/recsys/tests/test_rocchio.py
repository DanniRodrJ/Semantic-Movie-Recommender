import random

import numpy as np
import pytest

from recsys.rocchio import (
    DISLIKE_WEIGHT,
    FAVORITE_WEIGHT,
    HISTORY_WINDOW,
    RECENT_WATCH_WEIGHT,
    Delta,
    EventType,
    Membership,
    TasteState,
    recompute,
)

DIM = 16


def unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v)


@pytest.fixture
def vectors():
    rng = np.random.default_rng(7)
    return {m: unit(rng.normal(size=DIM)) for m in range(1, 121)}


def legacy_centroid(favorites, history_rows, dislikes, vectors):
    """Reference copy of the original Django formula, with distinct history."""
    vecs, weights = [], []
    for m in favorites:
        vecs.append(vectors[m])
        weights.append(2.0)
    for m in history_rows:
        if m not in favorites:
            vecs.append(vectors[m])
            weights.append(0.5)
    if vecs:
        for m in dislikes:
            vecs.append(vectors[m])
            weights.append(-0.5)
    if not vecs:
        return None
    total = sum(abs(w) for w in weights)
    c = sum(v * w for v, w in zip(vecs, weights)) / total
    return c / np.linalg.norm(c)


def run(events, vectors):
    membership = Membership()
    state = TasteState.empty(DIM)
    for event, movie in events:
        state.apply(membership.apply(event, movie), vectors)
    return membership, state


def test_favorites_and_recent_watches_use_original_weights(vectors):
    membership, state = run(
        [(EventType.FAVORITE_ON, 1), (EventType.WATCHED, 2), (EventType.WATCHED, 1)], vectors
    )
    assert membership.positive_weight(1) == FAVORITE_WEIGHT
    assert membership.positive_weight(2) == RECENT_WATCH_WEIGHT
    assert state.pos_weight == FAVORITE_WEIGHT + RECENT_WATCH_WEIGHT
    expected = legacy_centroid({1}, [2, 1], set(), vectors)
    np.testing.assert_allclose(state.centroid(), expected, atol=1e-12)


def test_dislikes_are_ignored_without_positive_anchors(vectors):
    _, state = run([(EventType.DISLIKE_ON, 5)], vectors)
    assert state.centroid() is None


def test_dislikes_apply_once_an_anchor_exists(vectors):
    _, state = run([(EventType.DISLIKE_ON, 5), (EventType.FAVORITE_ON, 1)], vectors)
    expected = legacy_centroid({1}, [], {5}, vectors)
    np.testing.assert_allclose(state.centroid(), expected, atol=1e-12)


def test_repeated_watches_count_once(vectors):
    _, once = run([(EventType.FAVORITE_ON, 1), (EventType.WATCHED, 2)], vectors)
    _, many = run([(EventType.FAVORITE_ON, 1)] + [(EventType.WATCHED, 2)] * 10, vectors)
    np.testing.assert_allclose(once.centroid(), many.centroid(), atol=1e-12)


def test_window_evicts_the_oldest_distinct_movie(vectors):
    events = [(EventType.WATCHED, m) for m in range(1, HISTORY_WINDOW + 2)]
    membership, state = run(events, vectors)
    assert len(membership.window) == HISTORY_WINDOW
    assert 1 not in membership.window
    assert state.pos_weight == HISTORY_WINDOW * RECENT_WATCH_WEIGHT


def test_removing_everything_returns_to_empty(vectors):
    _, state = run(
        [
            (EventType.FAVORITE_ON, 1),
            (EventType.DISLIKE_ON, 2),
            (EventType.FAVORITE_OFF, 1),
            (EventType.DISLIKE_OFF, 2),
        ],
        vectors,
    )
    assert state.centroid() is None
    assert state.pos_weight == 0 and state.neg_weight == 0
    assert not state.pos_sum.any() and not state.neg_sum.any()


def test_movies_without_embedding_do_not_count(vectors):
    partial = {m: v for m, v in vectors.items() if m != 3}
    _, state = run([(EventType.FAVORITE_ON, 3)], partial)
    assert state.centroid() is None


@pytest.mark.parametrize("seed", range(25))
def test_incremental_matches_full_recompute(vectors, seed):
    rng = random.Random(seed)
    events = [
        (rng.choice(list(EventType)), rng.randint(1, 120))
        for _ in range(rng.randint(50, 400))
    ]
    membership, incremental = run(events, vectors)
    rebuilt = recompute(membership, vectors, DIM)

    assert incremental.pos_weight == rebuilt.pos_weight
    assert incremental.neg_weight == rebuilt.neg_weight
    if rebuilt.centroid() is None:
        assert incremental.centroid() is None
    else:
        np.testing.assert_allclose(incremental.centroid(), rebuilt.centroid(), atol=1e-9)
        expected = legacy_centroid(
            membership.favorites, membership.window, membership.dislikes, vectors
        )
        np.testing.assert_allclose(incremental.centroid(), expected, atol=1e-9)


def test_favorite_and_dislike_are_mutually_exclusive():
    m = Membership()
    m.apply(EventType.DISLIKE_ON, 1)
    deltas = m.apply(EventType.FAVORITE_ON, 1)
    assert m.favorites == {1} and m.dislikes == set()
    assert deltas == [Delta(1, FAVORITE_WEIGHT, -DISLIKE_WEIGHT)]
    deltas = m.apply(EventType.DISLIKE_ON, 1)
    assert m.favorites == set() and m.dislikes == {1}
    assert deltas == [Delta(1, -FAVORITE_WEIGHT, DISLIKE_WEIGHT)]
