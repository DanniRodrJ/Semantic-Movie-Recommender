"""Telegram alerts for catalog runs that need attention (spec 001 · RF-30, RF-31, D-19).

The bot token is part of the request URL, and httpx exceptions include that URL. So a
failure is logged only by its type or HTTP status, never by the exception text, and an
alert that cannot be sent never changes the outcome of the run.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from recsys.ingest import RunReport

log = logging.getLogger("recsys.alerts")

TELEGRAM_API = "https://api.telegram.org"
ALERT_STATUSES = frozenset({"failed", "quota_reached"})


def format_alert(report: RunReport) -> str:
    stats = report.stats
    return (
        f"Ingest run {report.run_id}: {report.status}\n"
        f"stored {stats.processed} · new vectors {stats.embedded} · "
        f"without vector {stats.without_vector} · failed {stats.failed}\n"
        f"tokens {stats.tokens:,} · cost ${report.cost:.4f} · {report.duration:.1f}s"
    )


async def send_alert(http: httpx.AsyncClient, token: str, chat_id: str, text: str) -> bool:
    """Send ``text`` to the chat. Returns False instead of raising on any failure."""
    if not token or not chat_id:
        log.warning("Telegram is not configured; alert not sent")
        return False
    try:
        response = await http.post(
            f"{TELEGRAM_API}/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=10,
        )
        response.raise_for_status()
        return True
    except httpx.HTTPStatusError as exc:
        log.error("Telegram alert failed: HTTP %s", exc.response.status_code)
    except httpx.HTTPError as exc:
        log.error("Telegram alert failed: %s", type(exc).__name__)
    return False
