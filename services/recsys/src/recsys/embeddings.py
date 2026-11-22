"""Multimodal embeddings with Gemini (text + poster in one vector).

Differences from the legacy ``generate_multimodal_embedding``:

* one shared async client instead of a new client per call;
* the token count comes from the embedding response when the API reports it,
  and only falls back to ``count_tokens`` when it does not;
* rate limits are retried with exponential backoff instead of fixed sleeps,
  and a semaphore caps how many calls run at the same time.
"""

from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass

import numpy as np
from google import genai
from google.genai import errors, types

log = logging.getLogger("recsys.embeddings")


class RateLimited(RuntimeError):
    """The per-minute rate limit outlasted the retries; only this call fails (RF-20)."""


class QuotaExhausted(RateLimited):
    """The daily quota is spent; retrying today will not help (RF-21)."""


@dataclass(frozen=True)
class Embedding:
    vector: np.ndarray  # L2-normalized
    tokens: int


class GeminiEmbedder:
    def __init__(
        self,
        api_key: str,
        model: str,
        dim: int,
        max_concurrency: int = 4,
        max_retries: int = 5,
    ) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model = model
        self._dim = dim
        self._limit = asyncio.Semaphore(max_concurrency)
        self._max_retries = max_retries

    async def embed(
        self,
        text: str | None,
        image: bytes | None = None,
        task_type: str = "RETRIEVAL_DOCUMENT",
    ) -> Embedding | None:
        parts = []
        if text:
            parts.append(types.Part.from_text(text=text))
        if image:
            parts.append(types.Part.from_bytes(data=image, mime_type="image/jpeg"))
        if not parts:
            return None

        config = types.EmbedContentConfig(output_dimensionality=self._dim, task_type=task_type)
        async with self._limit:
            response = await self._with_retries(
                lambda: self._client.aio.models.embed_content(
                    model=self._model, contents=[types.Content(parts=parts)], config=config
                )
            )
            tokens = _reported_tokens(response)
            if tokens is None:
                counted = await self._with_retries(
                    lambda: self._client.aio.models.count_tokens(
                        model=self._model, contents=[types.Content(parts=parts)]
                    )
                )
                tokens = counted.total_tokens or 0

        vector = np.asarray(response.embeddings[0].values, dtype=np.float64)
        return Embedding(vector / np.linalg.norm(vector), tokens)

    async def _with_retries(self, call):
        for attempt in range(self._max_retries + 1):
            try:
                return await call()
            except errors.APIError as exc:
                if exc.code != 429:
                    raise
                if "per day" in str(exc).lower():
                    raise QuotaExhausted(str(exc)) from exc
                if attempt == self._max_retries:
                    raise RateLimited(str(exc)) from exc
                delay = min(60.0, 2**attempt) + random.uniform(0, 1)
                log.warning("Gemini rate limit, retrying in %.1fs", delay)
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")


def _reported_tokens(response) -> int | None:
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return None
    return usage.total_token_count or usage.prompt_token_count
