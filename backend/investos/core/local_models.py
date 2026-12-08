"""Release the local models Prophet no longer uses.

Ollama keeps a model in memory (often video memory) after its last request,
for its ``keep_alive`` time. Its API documentation: "If an empty prompt is
provided and the `keep_alive` parameter is set to `0`, a model will be
unloaded from memory." Prophet loads a local model through a connection, so
when that connection is switched off, removed, pointed at another model, or
local models are turned off, or Prophet stops, Prophet unloads it. Ollama
itself keeps running: other programs may use it.
"""

from __future__ import annotations

import logging

import httpx

from investos.config import settings

logger = logging.getLogger(__name__)


def _server(base_url: str) -> str:
    return (
        (base_url or settings.OLLAMA_BASE_URL)
        .rstrip("/")
        .removesuffix("/v1")
        .rstrip("/")
    )


def _tagged(model: str) -> str:
    """Ollama's own naming: a model without a tag is ``:latest``."""
    model = model.strip()
    return model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"


def local_models_in_use(llm) -> set[tuple[str, str]]:
    """(server, model) for every local model an enabled connection may load."""
    if not llm.allow_local_models:
        return set()
    used = set()
    for connection in llm.connections:
        if connection.provider != "ollama" or not connection.enabled:
            continue
        for model in (connection.model, connection.vision_model):
            if model and model.strip():
                used.add((_server(connection.base_url), _tagged(model)))
    return used


def _client(server: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=server, timeout=10)


async def release_local_models(before, after) -> list[str]:
    """Unload the models ``before`` used and ``after`` does not.

    ``after`` is None when Prophet stops: every local model is released. Only
    models Ollama reports as loaded are unloaded. A server that cannot be
    reached is logged and skipped; the model then expires on Ollama's own timer.
    """
    still_used = local_models_in_use(after) if after is not None else set()
    released = local_models_in_use(before) - still_used
    by_server: dict[str, set[str]] = {}
    for server, model in released:
        by_server.setdefault(server, set()).add(model)
    unloaded = []
    for server, models in sorted(by_server.items()):
        try:
            async with _client(server) as client:
                response = await client.get("/api/ps")
                response.raise_for_status()
                loaded = {
                    str(item.get("name") or item.get("model"))
                    for item in response.json().get("models") or []
                    if isinstance(item, dict)
                }
                for model in sorted(models & loaded):
                    unload = await client.post(
                        "/api/generate", json={"model": model, "keep_alive": 0}
                    )
                    unload.raise_for_status()
                    unloaded.append(model)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Could not release local models at %s: %s", server, exc)
    if unloaded:
        logger.info("Released local models no longer in use: %s", ", ".join(unloaded))
    return unloaded
