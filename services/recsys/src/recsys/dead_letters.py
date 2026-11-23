"""Dead-lettered interaction events (spec 002 · RF-22 to RF-26, plan 3.3).

An entry in ``events:dead`` keeps the original event fields, so it can be replayed,
plus where it came from, why and when it was set aside. The error text goes through
``redact`` before it is cut, so no secret survives even partially (RNF-4).
"""

from __future__ import annotations

from datetime import UTC, datetime

from recsys.logs import redact

MALFORMED = "malformed"
MISSING_REFERENCE = "missing_reference"
FAILED = "failed"

MAX_ERROR_CHARS = 500


def _text(value) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


def dead_letter_entry(
    fields,
    *,
    stream: str,
    entry_id,
    reason: str,
    error: str,
    attempts: int,
    now: datetime | None = None,
) -> dict:
    now = now or datetime.now(UTC)
    entry = {_text(k): v for k, v in (fields or {}).items()}
    entry.update(
        {
            "source_stream": stream,
            "source_id": _text(entry_id),
            "reason": reason,
            "error": redact(error)[:MAX_ERROR_CHARS],
            "attempts": str(attempts),
            "dead_at": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
    )
    return entry
