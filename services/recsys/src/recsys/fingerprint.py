"""Fingerprint of what gets embedded (spec 001 · RF-17, RF-18).

A movie's vector is regenerated only when this changes. It hashes the rich text and
the poster *path*, not the image bytes: on TMDB a new image always gets a new path,
so the path detects a new poster without downloading every poster on every run.
"""

import hashlib


def embedding_fingerprint(rich_text: str, poster_path: str | None) -> str:
    # The NUL separator keeps ("ab", "/c") and ("a", "b/c") from hashing the same bytes.
    payload = f"{rich_text}\0{poster_path or ''}".encode()
    return hashlib.sha256(payload).hexdigest()
