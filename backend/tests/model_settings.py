"""Model connections for tests: Prophet has one ordered list of models."""

from investos.config import settings
from investos.services.runtime_settings import LLMConnection


def nim_connection(api_key="synthetic-key", *, name="connection-0", **fields):
    """An NVIDIA NIM connection that takes every kind of work."""
    values = {
        "name": name,
        "provider": "nvidia_nim",
        "base_url": settings.NVIDIA_BASE_URL,
        "model": settings.NVIDIA_MODEL,
        "api_key": api_key,
        "private_context": True,
        **fields,
    }
    return LLMConnection(**values)


def llm_settings(provider="nvidia_nim", api_key=None):
    """Model settings holding one connection of the given kind."""
    from investos.services.runtime_settings import LLMRuntimeSettings

    if provider == "nvidia_nim":
        connection = nim_connection(api_key)
    else:
        connection = LLMConnection(
            name="connection-0", provider=provider, private_context=True
        )
    return LLMRuntimeSettings(connections=[connection])


def fake_model_health(monkeypatch, health):
    """Every module that reads model health sees this; a dict can change later."""
    import sys

    status = health if isinstance(health, dict) else dict(health)

    def available(*, observed=False, **_):
        from investos.core.provider_health import ProviderHealthStore

        if observed and status["state"] == "unobserved":
            return False
        return ProviderHealthStore.can_admit_work(status)

    for name, module in list(sys.modules.items()):
        if not name.startswith("investos"):
            continue
        if hasattr(module, "overall_status"):
            monkeypatch.setattr(module, "overall_status", lambda: status)
        if hasattr(module, "model_route_available"):
            monkeypatch.setattr(module, "model_route_available", available)
