"""Prophet unloads a local model when it stops using it.

A fake Ollama server stands in for the real one, so no test reaches a model
running on this machine.
"""

from __future__ import annotations

import httpx

from investos.config import settings
from investos.core import local_models
from investos.core.local_models import release_local_models
from investos.schemas.integrations import (
    IntegrationSettingsUpdate,
    LLMConnectionUpdate,
    LLMIntegrationSettingsUpdate,
)
from investos.services.runtime_settings import (
    LLMConnection,
    LLMRuntimeSettings,
    RuntimeSettingsStore,
)

SERVER = "http://127.0.0.1:11434"


def fake_ollama(monkeypatch, loaded, *, reachable=True):
    """Record unload requests; answer /api/ps with ``loaded``."""
    unloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not reachable:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": m} for m in loaded]})
        if request.url.path == "/api/generate":
            body = __import__("json").loads(request.content)
            assert body == {"model": body["model"], "keep_alive": 0}
            unloads.append(body["model"])
            loaded.discard(body["model"])
            return httpx.Response(200, json={"done_reason": "unload"})
        return httpx.Response(404)

    monkeypatch.setattr(
        local_models,
        "_client",
        lambda server: httpx.AsyncClient(
            base_url=server, transport=httpx.MockTransport(handler)
        ),
    )
    return unloads


def local(name, model, *, enabled=True, vision_model=""):
    return LLMConnection(
        name=name,
        provider="ollama",
        base_url=SERVER,
        model=model,
        enabled=enabled,
        vision_model=vision_model,
    )


def llm(*connections, allow=True):
    return LLMRuntimeSettings(connections=list(connections), allow_local_models=allow)


async def test_switching_a_connection_off_unloads_its_model(monkeypatch):
    unloads = fake_ollama(monkeypatch, {"qwen3.5:9b", "other:latest"})
    before = llm(local("local", "qwen3.5:9b"))
    after = llm(local("local", "qwen3.5:9b", enabled=False))
    assert await release_local_models(before, after) == ["qwen3.5:9b"]
    # A model Prophet never named is left alone.
    assert unloads == ["qwen3.5:9b"]


async def test_a_model_another_connection_still_uses_stays_loaded(monkeypatch):
    unloads = fake_ollama(monkeypatch, {"qwen3.5:9b"})
    before = llm(local("a", "qwen3.5:9b"), local("b", "qwen3.5:9b"))
    after = llm(local("a", "qwen3.5:9b", enabled=False), local("b", "qwen3.5:9b"))
    assert await release_local_models(before, after) == []
    assert unloads == []


async def test_changing_the_model_or_turning_local_models_off_releases_it(monkeypatch):
    unloads = fake_ollama(monkeypatch, {"qwen3.5:9b", "llava:latest"})
    before = llm(local("local", "qwen3.5:9b", vision_model="llava"))
    # An untagged name means :latest, as Ollama names it.
    assert await release_local_models(
        before, llm(local("local", "gemma3:4b", vision_model="llava"))
    ) == ["qwen3.5:9b"]
    assert await release_local_models(
        llm(local("local", "gemma3:4b", vision_model="llava")),
        llm(local("local", "gemma3:4b", vision_model="llava"), allow=False),
    ) == ["llava:latest"]
    assert unloads == ["qwen3.5:9b", "llava:latest"]


async def test_prophet_stopping_releases_every_local_model(monkeypatch):
    unloads = fake_ollama(monkeypatch, {"qwen3.5:9b"})
    assert await release_local_models(llm(local("local", "qwen3.5:9b")), None) == [
        "qwen3.5:9b"
    ]
    assert unloads == ["qwen3.5:9b"]


async def test_an_unreachable_ollama_is_skipped(monkeypatch):
    fake_ollama(monkeypatch, {"qwen3.5:9b"}, reachable=False)
    before = llm(local("local", "qwen3.5:9b"))
    assert await release_local_models(before, None) == []


async def test_saving_settings_that_switch_the_model_off_unloads_it(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        settings, "RUNTIME_SETTINGS_PATH", str(tmp_path / "runtime_settings.json")
    )
    unloads = fake_ollama(monkeypatch, {"qwen3.5:9b"})
    connection = {
        "name": "local",
        "provider": "ollama",
        "base_url": SERVER,
        "model": "qwen3.5:9b",
    }
    await RuntimeSettingsStore.update(
        IntegrationSettingsUpdate(
            llm=LLMIntegrationSettingsUpdate(
                allow_local_models=True,
                connections=[LLMConnectionUpdate(**connection)],
            )
        )
    )
    assert unloads == []
    await RuntimeSettingsStore.update(
        IntegrationSettingsUpdate(
            llm=LLMIntegrationSettingsUpdate(
                connections=[LLMConnectionUpdate(**connection, enabled=False)]
            )
        )
    )
    assert unloads == ["qwen3.5:9b"]
