"""Logging setup shared by every command (spec 001 · RNF-4).

httpx logs each request with its full URL, and HTTP exceptions repeat that URL in their
message and traceback. The TMDB key travels in the query string and the Telegram bot
token in the path, so the formatter redacts the *final* text of every record, message
and traceback included, before it reaches any output.
"""

import logging
import re
from typing import TextIO

FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

_SECRETS = [
    # Telegram: https://api.telegram.org/bot<token>/sendMessage
    (re.compile(r"(/bot)[^/\s?]+"), r"\1***"),
    # Query-string credentials: ?api_key=..., &key=..., &token=...
    (re.compile(r"(?i)([?&](?:api_key|key|token|access_token)=)[^&\s'\"]+"), r"\1***"),
    # Passwords in connection URLs: postgres://user:password@host (spec 002 · RNF-4)
    (re.compile(r"(://[^:/@\s]+:)[^@\s]+@"), r"\1***@"),
]


def redact(text: str) -> str:
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure_logging(
    level: int = logging.INFO, stream: TextIO | None = None, force: bool = False
) -> None:
    logging.basicConfig(level=level, stream=stream, format=FORMAT, force=force)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(RedactingFormatter(FORMAT))
