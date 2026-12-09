"""Hosted requests ask for the model's real output limit, not a fixed cap."""

from types import SimpleNamespace

import pytest

from investos.config import settings
from investos.core import llm
from investos.core.provider_health import active_connection


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch):
    monkeypatch.setattr(llm, "_named_output_limits", {})
    monkeypatch.setattr(llm, "_gemini_output_limits", {})


def _as(provider):
    return active_connection.set(SimpleNamespace(provider=provider))


async def test_a_local_server_gets_no_cap():
    assert await llm._output_cap("http://127.0.0.1:8080/v1", "m") == {}


@pytest.mark.parametrize(
    ("provider", "url", "limit"),
    [
        ("nvidia_nim", "https://integrate.api.nvidia.com/v1", 1_048_576),
        ("zai", "https://api.z.ai/api/paas/v4", 131_072),
        (
            "openai_compatible",
            "https://api.example.com/v1",
            settings.LLM_STRUCTURED_MAX_TOKENS,
        ),
    ],
)
async def test_a_hosted_service_gets_its_documented_maximum(provider, url, limit):
    token = _as(provider)
    try:
        assert await llm._output_cap(url, "m") == {"max_tokens": limit}
    finally:
        active_connection.reset(token)


@pytest.mark.parametrize(
    "refusal",
    [
        '{"message":"Validation: Max tokens must not exceed 4096, got 1048576"}',
        '{"error":{"code":"1210","message":"The max_tokens parameter is illegal.：限制数值范围[1,4096]"}}',
    ],
)
async def test_a_limit_named_in_a_refusal_is_used_next_time(refusal):
    url = "https://integrate.api.nvidia.com/v1"
    llm._learn_output_limit(url, "m", 1_048_576, refusal)
    token = _as("nvidia_nim")
    try:
        assert await llm._output_cap(url, "m") == {"max_tokens": 4096}
        assert await llm._output_cap(url, "other") == {"max_tokens": 1_048_576}
    finally:
        active_connection.reset(token)


def test_a_refusal_naming_no_lower_limit_teaches_nothing():
    llm._learn_output_limit("https://x.test/v1", "m", 100, "must not exceed 500")
    llm._learn_output_limit("https://x.test/v1", "m", 100, "bad request")
    assert llm._named_output_limits == {}


async def test_gemini_uses_the_limit_google_reports_for_the_model(monkeypatch):
    seen = []

    async def fake_limit(model, api_key):
        seen.append(model)
        return 65_536

    monkeypatch.setattr(llm, "_gemini_output_limit", fake_limit)
    token = _as("gemini")
    try:
        cap = await llm._output_cap(
            "https://generativelanguage.googleapis.com/v1beta/openai", "g-model", "k"
        )
    finally:
        active_connection.reset(token)
    assert cap == {"max_tokens": 65_536} and seen == ["g-model"]
