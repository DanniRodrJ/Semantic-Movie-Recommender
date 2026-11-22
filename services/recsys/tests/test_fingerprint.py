"""Spec 001 · RF-17, RF-18 (T6): fingerprint of what gets embedded."""

from recsys.fingerprint import embedding_fingerprint

TEXT = "Title: The Matrix (1999). Genres: Action. Actors: A. Director: B. Overview: X."


def test_same_input_gives_the_same_fingerprint():
    assert embedding_fingerprint(TEXT, "/p.jpg") == embedding_fingerprint(TEXT, "/p.jpg")


def test_a_changed_overview_changes_the_fingerprint():
    assert embedding_fingerprint(TEXT, "/p.jpg") != embedding_fingerprint(TEXT + " More.", "/p.jpg")


def test_a_new_poster_changes_the_fingerprint():
    assert embedding_fingerprint(TEXT, "/p.jpg") != embedding_fingerprint(TEXT, "/q.jpg")


def test_no_poster_is_stable_and_differs_from_having_one():
    assert embedding_fingerprint(TEXT, None) == embedding_fingerprint(TEXT, None)
    assert embedding_fingerprint(TEXT, None) != embedding_fingerprint(TEXT, "/p.jpg")


def test_text_and_poster_cannot_be_confused():
    # Without a separator, ("ab", "/c") and ("a", "b/c") would hash the same bytes.
    assert embedding_fingerprint("ab", "/c") != embedding_fingerprint("a", "b/c")


def test_fingerprint_is_a_sha256_hex_digest():
    value = embedding_fingerprint(TEXT, "/p.jpg")
    assert len(value) == 64
    int(value, 16)
