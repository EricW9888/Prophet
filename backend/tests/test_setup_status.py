from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from investos.schemas.integrations import OpportunityDiscoveryIntegrationSettingsUpdate
from investos.services.runtime_settings import (
    LLMRuntimeSettings,
    OpportunityDiscoveryRuntimeSettings,
    RuntimeSettings,
    RuntimeSettingsStore,
)
from investos.services.setup import SetupService


@pytest.mark.parametrize(
    "folder, expected", [("", "in_progress"), ("Receipts", "complete")]
)
async def test_setup_actions_exist_and_empty_folder_is_not_safe_scope(
    monkeypatch, folder, expected
):
    runtime = _runtime()
    runtime.gmail = SimpleNamespace(
        folder=folder,
        username="test",
        password_set=True,
        enabled=True,
        allowed_senders=[],
        allowed_domains=[],
        required_subject_keywords=[],
    )
    runtime.plaid = SimpleNamespace(
        enabled=False, ready=False, status_message="Optional"
    )
    runtime.market_data = SimpleNamespace(enabled=True)
    runtime.portfolio = SimpleNamespace(default_benchmark_ticker="SPY")
    monkeypatch.setattr(
        RuntimeSettingsStore, "get_public_settings", AsyncMock(return_value=runtime)
    )
    service = SetupService(AsyncMock())
    service._count = AsyncMock(return_value=1)
    status = await service.status([])
    app = Path(__file__).resolve().parents[2] / "frontend" / "src" / "app"
    for step in status.steps:
        assert (app / step.href.lstrip("/") / "page.tsx").is_file(), step.href
    assert (
        next(step for step in status.steps if step.id == "gmail_scope").status
        == expected
    )


def _runtime(
    *, llm: SimpleNamespace | None = None, research: SimpleNamespace | None = None
):
    return SimpleNamespace(
        llm=llm
        or SimpleNamespace(
            provider="nvidia_nim",
            api_key_set=True,
            ready=True,
            status_message="LLM ready.",
        ),
        research=research
        or SimpleNamespace(
            provider="tavily",
            provider_order=["searxng", "tavily"],
            searxng_base_url="",
            api_key_set=True,
            ready=True,
            status_message="Research ready.",
        ),
    )


def test_setup_llm_step_surfaces_missing_hosted_key():
    step = SetupService._llm_provider_step(
        _runtime(
            llm=SimpleNamespace(
                provider="nvidia_nim",
                api_key_set=False,
                ready=False,
                status_message="LLM API key is missing.",
            )
        )
    )

    assert step.id == "llm_provider"
    assert step.status == "pending"
    assert step.status_label == "Needs setup"
    assert "API key" in step.detail
    assert "Paste" in step.hint


def test_setup_llm_step_does_not_imply_prophet_starts_local_providers():
    step = SetupService._llm_provider_step(
        _runtime(
            llm=SimpleNamespace(
                provider="ollama",
                api_key_set=False,
                ready=False,
                status_message="Connection refused.",
            )
        )
    )

    assert step.status == "in_progress"
    assert "will not start local providers automatically" in step.hint


def test_setup_llm_step_keeps_config_complete_during_provider_cooldown():
    step = SetupService._llm_provider_step(
        _runtime(
            llm=SimpleNamespace(
                provider="nvidia_nim",
                api_key_set=True,
                ready=False,
                status_message="NVIDIA NIM is cooling down for 12s.",
            )
        )
    )

    assert step.status == "complete"
    assert step.status_label == "Complete"
    assert "cooling down" in step.detail
    assert "resume" in step.hint


def test_setup_research_step_surfaces_missing_discovery_provider():
    step = SetupService._research_provider_step(
        _runtime(
            research=SimpleNamespace(
                provider="tavily",
                provider_order=["searxng", "tavily"],
                searxng_base_url="",
                api_key_set=False,
                ready=False,
                status_message="Configure a SearXNG endpoint or Tavily API key.",
            )
        )
    )

    assert step.id == "research_provider"
    assert step.status == "pending"
    assert step.status_label == "Needs setup"
    assert "No web discovery provider" in step.detail
    assert "SearXNG endpoint" in step.hint


def test_setup_research_step_allows_rate_limited_but_configured_provider():
    step = SetupService._research_provider_step(
        _runtime(
            research=SimpleNamespace(
                provider="tavily",
                provider_order=["searxng", "tavily"],
                searxng_base_url="",
                api_key_set=True,
                ready=True,
                status_message="Research connector is configured; Tavily usage checks are currently rate-limited.",
            )
        )
    )

    assert step.status == "complete"
    assert step.status_label == "Complete"
    assert "rate-limited" in step.detail


def test_runtime_validation_allows_partial_hosted_llm_setup_without_key():
    runtime = RuntimeSettings(
        llm=LLMRuntimeSettings(
            provider="nvidia_nim",
            hosted_base_url="https://integrate.api.nvidia.com/v1",
            hosted_model="nvidia/nemotron-3-ultra-550b-a55b",
            api_key=None,
        )
    )

    RuntimeSettingsStore._validate(runtime)


def test_runtime_validation_rejects_local_provider_until_the_owner_allows_it():
    runtime = RuntimeSettings(
        llm=LLMRuntimeSettings(
            provider="ollama",
            hosted_base_url="http://localhost:11434",
            hosted_model="local-model",
            api_key=None,
            allow_local_models=False,
        )
    )

    with pytest.raises(ValueError, match="Local models are off"):
        RuntimeSettingsStore._validate(runtime)
    allowed = runtime.model_copy(
        update={"llm": runtime.llm.model_copy(update={"allow_local_models": True})}
    )
    RuntimeSettingsStore._validate(allowed)


def test_the_allow_local_models_switch_is_saved_from_settings():
    from investos.schemas.integrations import LLMIntegrationSettingsUpdate

    current = LLMRuntimeSettings(allow_local_models=False)
    saved = RuntimeSettingsStore._update_llm(
        current, LLMIntegrationSettingsUpdate(allow_local_models=True)
    )
    assert saved.allow_local_models is True
    kept = RuntimeSettingsStore._update_llm(saved, LLMIntegrationSettingsUpdate())
    assert kept.allow_local_models is True


def test_opportunity_discovery_runtime_update_is_partial_and_bounded():
    current = OpportunityDiscoveryRuntimeSettings(
        enabled=True,
        interval_seconds=21600,
        max_subjects_per_run=4,
        revisit_hours=24,
        candidate_ttl_days=14,
    )

    updated = RuntimeSettingsStore._update_opportunity_discovery(
        current,
        OpportunityDiscoveryIntegrationSettingsUpdate(
            enabled=False,
            max_subjects_per_run=12,
            candidate_ttl_days=30,
        ),
    )

    assert updated.enabled is False
    assert updated.interval_seconds == 21600
    assert updated.max_subjects_per_run == 12
    assert updated.revisit_hours == 24
    assert updated.candidate_ttl_days == 30


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("interval_seconds", 299),
        ("max_subjects_per_run", 101),
        ("revisit_hours", 0),
        ("candidate_ttl_days", 366),
    ],
)
def test_opportunity_discovery_runtime_validation_rejects_unsafe_limits(
    field,
    value,
):
    runtime = RuntimeSettings()
    setattr(runtime.opportunity_discovery, field, value)

    with pytest.raises(ValueError, match="Opportunity"):
        RuntimeSettingsStore._validate(runtime)


def test_configured_provider_status_does_not_require_network_probe():
    runtime = RuntimeSettings(
        llm=LLMRuntimeSettings(
            provider="nvidia_nim",
            hosted_base_url="https://integrate.api.nvidia.com/v1",
            hosted_model="nvidia/nemotron-3-ultra-550b-a55b",
            api_key="test-key",
        )
    )
    runtime.research.api_key = "test-key"

    llm_ready, llm_message, research_ready, research_message = (
        RuntimeSettingsStore._configured_provider_status(runtime)
    )

    assert llm_ready is True
    assert research_ready is True
    assert "Live availability" in llm_message
    assert research_message == "Research discovery order: Tavily."


def test_configured_provider_status_reports_missing_keys():
    runtime = RuntimeSettings(
        llm=LLMRuntimeSettings(
            provider="nvidia_nim",
            hosted_base_url="https://integrate.api.nvidia.com/v1",
            hosted_model="nvidia/nemotron-3-ultra-550b-a55b",
            api_key=None,
        )
    )
    runtime.research.api_key = None

    llm_ready, llm_message, research_ready, research_message = (
        RuntimeSettingsStore._configured_provider_status(runtime)
    )

    assert llm_ready is False
    assert research_ready is False
    assert llm_message == "LLM API key is missing."
    assert research_message == "Configure a SearXNG endpoint or Tavily API key."
