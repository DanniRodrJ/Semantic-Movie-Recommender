import asyncio
from types import SimpleNamespace

import numpy as np
import pytest
from google.genai import errors

from recsys import embeddings
from recsys.embeddings import GeminiEmbedder, QuotaExhausted, RateLimited


def rate_limit(message="Resource exhausted, retry later"):
    return errors.APIError(429, {"error": {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED"}})


class FakeModels:
    def __init__(self, failures, usage=None, tokens=42):
        self.failures = list(failures)
        self.usage = usage
        self.tokens = tokens
        self.embed_calls = 0
        self.count_calls = 0

    async def embed_content(self, **kwargs):
        self.embed_calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[3.0, 4.0])], usage_metadata=self.usage
        )

    async def count_tokens(self, **kwargs):
        self.count_calls += 1
        return SimpleNamespace(total_tokens=self.tokens)


def embedder_with(models):
    e = GeminiEmbedder(api_key="test", model="m", dim=2)
    e._client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return e


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def instant(_):
        return None

    monkeypatch.setattr(embeddings.asyncio, "sleep", instant)


def test_vector_is_normalized_and_tokens_come_from_the_response():
    models = FakeModels([], usage=SimpleNamespace(total_token_count=7, prompt_token_count=7))
    result = asyncio.run(embedder_with(models).embed("text"))
    np.testing.assert_allclose(result.vector, [0.6, 0.8])
    assert result.tokens == 7
    assert models.count_calls == 0


def test_counts_tokens_only_when_the_response_has_no_usage():
    models = FakeModels([])
    result = asyncio.run(embedder_with(models).embed("text"))
    assert result.tokens == 42
    assert models.count_calls == 1


def test_rate_limits_are_retried():
    models = FakeModels([rate_limit(), rate_limit()])
    assert asyncio.run(embedder_with(models).embed("text")) is not None
    assert models.embed_calls == 3


def test_daily_quota_stops_immediately():
    models = FakeModels([rate_limit("Quota exceeded for requests per day")])
    with pytest.raises(QuotaExhausted):
        asyncio.run(embedder_with(models).embed("text"))
    assert models.embed_calls == 1


def test_a_per_minute_limit_that_outlasts_the_retries_is_not_the_daily_quota():
    # Spec 001 · RF-20: only this movie fails; RF-21 (stop the run) is for the daily quota.
    models = FakeModels([rate_limit()] * 6)
    with pytest.raises(RateLimited) as caught:
        asyncio.run(embedder_with(models).embed("text"))
    assert not isinstance(caught.value, QuotaExhausted)
    assert models.embed_calls == 6  # first try + 5 retries


def test_nothing_to_embed_returns_none():
    assert asyncio.run(embedder_with(FakeModels([])).embed(None, None)) is None
