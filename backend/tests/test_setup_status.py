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
from tests.model_settings import nim_connection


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
        page = step.href.split("?")[0].lstrip("/")
        assert (app / page / "page.tsx").is_file(), step.href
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
            connections=[SimpleNamespace(name="connection-0")],
            ready=True,
            status_message="1 of 1 models are set up.",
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


def test_setup_model_step_asks_for_a_model_when_there_is_none():
    step = SetupService._llm_provider_step(
        _runtime(
            llm=SimpleNamespace(
                connections=[], ready=False, status_message="Add a model."
            )
        )
    )

    assert step.id == "llm_provider"
    assert step.status == "pending"
    assert step.href == "/settings?tab=models"
    assert "Settings → Models" in step.hint


def test_setup_model_step_points_to_what_an_added_model_still_needs():
    step = SetupService._llm_provider_step(
        _runtime(
            llm=SimpleNamespace(
                connections=[SimpleNamespace(name="connection-0")],
                ready=False,
                status_message="No model is set up yet.",
            )
        )
    )

    assert step.status == "in_progress"
    assert "card" in step.hint


def test_setup_model_step_is_complete_when_a_model_is_set_up():
    step = SetupService._llm_provider_step(_runtime())

    assert step.status == "complete"
    assert step.detail == "1 of 1 models are set up."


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


def test_runtime_validation_allows_a_model_that_is_not_set_up_yet():
    runtime = RuntimeSettings(
        llm=LLMRuntimeSettings(connections=[nim_connection(None)])
    )

    RuntimeSettingsStore._validate(runtime)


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
        llm=LLMRuntimeSettings(connections=[nim_connection("test-key")])
    )
    runtime.research.api_key = "test-key"

    llm_ready, llm_message, research_ready, research_message = (
        RuntimeSettingsStore._configured_provider_status(runtime)
    )

    assert llm_ready is True
    assert research_ready is True
    assert llm_message.startswith("1 of 1 models are set up.")
    assert research_message == "Research discovery order: Tavily."


def test_configured_provider_status_reports_missing_keys():
    runtime = RuntimeSettings(
        llm=LLMRuntimeSettings(connections=[nim_connection(None)])
    )
    runtime.research.api_key = None

    llm_ready, llm_message, research_ready, research_message = (
        RuntimeSettingsStore._configured_provider_status(runtime)
    )

    assert llm_ready is False
    assert research_ready is False
    assert (
        llm_message == "No model is set up yet. Each model's card says what it needs."
    )
    assert research_message == "Configure a SearXNG endpoint or Tavily API key."
