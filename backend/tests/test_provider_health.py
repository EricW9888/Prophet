"""Persistent degradation, actual probe leases and domain counter reconciliation."""

import asyncio
import json
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from investos.config import settings
from investos.core import provider_health as provider_health_module
from investos.core.llm import call_llm_json
from investos.core.provider_health import (
    LATENCY_MIN_SAMPLES,
    BudgetBelowObservedLatency,
    LLMProviderCooldownError,
    LocalAdmissionTimeout,
    ProviderHealthRecord,
    ProviderHealthStore,
    finish_probability,
    probe_llm_provider,
    retry_after_seconds,
    retryable_provider_failure,
    typical_seconds,
)
from investos.core.providers import StructuredGenerationError
from investos.models.evidence import EvidenceProcessingState, RawEvidence
from investos.models.reasoning import CritiqueRun, ReasoningRun
from investos.models.source import Source
from investos.services.automation import AutomationCoordinator, JobTelemetry
from investos.services.dashboard import DashboardService
from investos.services.evidence_processing import EvidenceProcessingService
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from investos.services.work_outcomes import (
    evidence_work_outcome,
    group_research_operations,
    model_run_outcome,
)
from investos.workers.extraction import ExtractionWorker
from tests.model_settings import nim_connection


def with_main(connections, at=0):
    """The fixture's NVIDIA connection placed among other connections."""
    runtime = RuntimeSettingsStore.load()
    main = next(c for c in runtime.llm.connections if c.name == "connection-0")
    return [*connections[:at], main, *connections[at:]]


@pytest.fixture(autouse=True)
def isolated_health(monkeypatch, tmp_path):
    runtime = RuntimeSettings()
    runtime.llm.connections = [nim_connection("synthetic-secret-never-persisted")]
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)
    monkeypatch.setattr(
        ProviderHealthStore, "_path", staticmethod(lambda: tmp_path / "health.json")
    )
    return runtime


def open_health():
    key, provider = ProviderHealthStore.configuration()
    ProviderHealthStore.failed(
        key, provider, httpx.ReadTimeout("private provider diagnostic")
    )
    return key, provider


def make_probe_due():
    registry = ProviderHealthStore._read()
    for record in registry.records.values():
        record.next_probe_at = datetime.now(UTC) - timedelta(seconds=1)
    ProviderHealthStore._write(registry)


@pytest.mark.parametrize(
    "header,expected",
    [
        ("7200", 7200),
        ("0", 0),
        ("Sat, 14 Nov 2026 08:00:00 GMT", 7200),
        ("Saturday, 14-Nov-26 08:00:00 GMT", 7200),
        ("Sat Nov 14 08:00:00 2026", 7200),
        ("Sat, 14 Nov 2026 05:00:00 GMT", 0),
        ("not-a-date", None),
        ("-1", None),
        ("NaN", None),
        ("inf", None),
        ("9" * 400, None),
    ],
)
def test_retry_after_accepts_standard_dates_and_seconds_without_a_local_cap(
    header, expected
):
    assert (
        retry_after_seconds(
            httpx.Headers({"Retry-After": header}),
            now=datetime(2026, 11, 14, 6, tzinfo=UTC),
        )
        == expected
    )


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("date_form", [False, True])
async def test_server_requested_wait_survives_in_the_durable_circuit(
    monkeypatch, status, date_form
):
    deadline = datetime.now(UTC) + timedelta(hours=2)
    header = format_datetime(deadline, usegmt=True) if date_form else "7200"
    response = httpx.Response(
        status,
        headers={"Retry-After": header},
        request=httpx.Request("POST", "https://example.test"),
    )
    model = AsyncMock(
        side_effect=httpx.HTTPStatusError(
            "Synthetic provider maintenance",
            request=response.request,
            response=response,
        )
    )
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", model)
    with pytest.raises(httpx.HTTPStatusError):
        await call_llm_json("system", "work", {"type": "object"})
    record = ProviderHealthStore.read()
    assert record.next_probe_at >= deadline - timedelta(seconds=2)
    assert not ProviderHealthStore.can_admit_work(ProviderHealthStore.public_status())
    assert model.await_count == 1


# Gemini's free-tier daily quota refusal, trimmed (2026-12-08): no Retry-After
# header, the wait is a google.rpc.RetryInfo detail in the body.
GEMINI_DAILY_QUOTA = [
    {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                            "quotaValue": "20",
                        }
                    ],
                },
                {
                    "@type": "type.googleapis.com/google.rpc.RetryInfo",
                    "retryDelay": "57068s",
                },
            ],
        }
    }
]


def test_provider_retry_reads_retry_info_when_there_is_no_header():
    from investos.core.provider_health import provider_retry_seconds

    request = httpx.Request("POST", "https://example.test")
    assert (
        provider_retry_seconds(
            httpx.Response(429, json=GEMINI_DAILY_QUOTA, request=request)
        )
        == 57068
    )
    # The header wins when both are present; no wait named means None.
    assert (
        provider_retry_seconds(
            httpx.Response(
                429,
                json=GEMINI_DAILY_QUOTA,
                headers={"Retry-After": "30"},
                request=request,
            )
        )
        == 30
    )
    assert (
        provider_retry_seconds(httpx.Response(429, text="slow down", request=request))
        is None
    )
    assert (
        provider_retry_seconds(
            httpx.Response(
                429,
                json={
                    "error": {
                        "details": [
                            {"@type": "x.google.rpc.RetryInfo", "retryDelay": "soon"}
                        ]
                    }
                },
                request=request,
            )
        )
        is None
    )


async def test_a_daily_quota_refusal_closes_the_connection_until_the_quota_resets(
    monkeypatch,
):
    response = httpx.Response(
        429,
        json=GEMINI_DAILY_QUOTA,
        request=httpx.Request("POST", "https://example.test"),
    )
    model = AsyncMock(
        side_effect=httpx.HTTPStatusError(
            "Synthetic quota refusal", request=response.request, response=response
        )
    )
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", model)
    before = datetime.now(UTC)
    with pytest.raises(httpx.HTTPStatusError):
        await call_llm_json("system", "work", {"type": "object"})
    record = ProviderHealthStore.read()
    # Before: the 60 s doubling backoff, so the next minute's calls were refused
    # again by the same exhausted daily quota.
    assert record.next_probe_at >= before + timedelta(seconds=57000)
    assert model.await_count == 1


async def test_cancelled_probe_releases_its_lease_without_fabricating_success(
    monkeypatch,
):
    from investos.core.provider_health import probe_llm_provider

    open_health()
    make_probe_due()
    entered = asyncio.Event()

    async def pending(**kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("investos.core.llm.call_llm_json", pending)
    task = asyncio.create_task(probe_llm_provider())
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Still closed, and due again: the next request may try it.
    health = ProviderHealthStore.public_status()
    assert ProviderHealthStore.read().state == "open"
    assert health["state"] == "recovering" and health["trial_due"] is True
    assert health["lease_until"] is None
    assert health["last_success_at"] is None and health["failure_count"] == 1
    monkeypatch.setattr(
        "investos.core.llm.call_llm_json", AsyncMock(return_value={"ok": True})
    )
    assert (await probe_llm_provider())["state"] == "recovering"


@pytest.mark.parametrize(
    ("interrupt", "recorded_outcome"),
    [
        ("provider", "TimeoutError"),
        ("admission", "LocalAdmissionTimeout"),
        ("external", None),
    ],
)
async def test_probe_records_its_own_deadlines_without_counting_user_cancellation(
    monkeypatch, interrupt, recorded_outcome
):
    open_health()
    make_probe_due()
    check_request = {
        "system_prompt": "Read this example text.",
        "user_prompt": "Synthetic source",
        "schema": {"type": "object"},
        "role": "bulk",
        "timeout_seconds": 10,
    }

    async def pending(**_):
        if interrupt == "external":
            asyncio.current_task().cancel()
        else:
            timer, _, _ = provider_health_module.current_deadline.get()
            timer.reschedule(asyncio.get_running_loop().time())
        with (
            provider_health_module.observe_local_admission()
            if interrupt == "admission"
            else nullcontext()
        ):
            await asyncio.Future()

    record = AsyncMock()
    monkeypatch.setattr(
        provider_health_module,
        "_connection_check_request",
        AsyncMock(return_value=check_request),
    )
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", pending)
    monkeypatch.setattr("investos.core.llm._record_model_call", record)
    task = asyncio.create_task(
        provider_health_module.probe_connection("connection-0", manual=True)
    )
    if recorded_outcome is None:
        with pytest.raises(asyncio.CancelledError):
            await task
        record.assert_not_awaited()
        return
    await task
    record.assert_awaited_once()
    args = record.await_args.args
    assert args[1][0] == "connection-0"
    assert args[2] == "health_check"
    assert args[7] == recorded_outcome


def test_restart_retains_failure_and_configuration_change_does_not_erase_it(
    isolated_health,
):
    key, _ = open_health()
    assert ProviderHealthStore().read().state == "open"
    with pytest.raises(LLMProviderCooldownError):
        ProviderHealthStore.require_available()
    contents = ProviderHealthStore._path().read_text(encoding="utf-8")
    assert (
        "synthetic-secret" not in contents
        and "private provider diagnostic" not in contents
    )
    isolated_health.llm.connections[0].model = "synthetic-different-model"
    assert ProviderHealthStore.read().state == "unobserved"
    assert ProviderHealthStore._read().records[key].state == "open"


def test_old_success_cannot_clear_new_failure():
    key, provider = ProviderHealthStore.configuration()
    revision = ProviderHealthStore.require_available()
    open_health()
    ProviderHealthStore.succeeded(key, provider, revision)
    assert ProviderHealthStore.read().state == "open"


def test_changed_request_protocol_has_its_own_health_and_preserves_previous_failure(
    monkeypatch,
):
    key, _ = open_health()
    monkeypatch.setattr(
        "investos.core.provider_health.llm_structured_request_options",
        lambda *args: {"chat_template_kwargs": {"enable_thinking": False}},
    )
    assert ProviderHealthStore.configuration()[0] != key
    assert ProviderHealthStore.read().state == "unobserved"
    assert ProviderHealthStore._read().records[key].state == "open"


def test_structured_failure_clears_only_after_real_work_recovers():
    key, provider = ProviderHealthStore.configuration()
    ProviderHealthStore.failed(
        key,
        provider,
        StructuredGenerationError(
            "truncated_output",
            finish_reason="length",
            content_chars=0,
            completion_tokens=64,
            reasoning_tokens=64,
            max_tokens=64,
        ),
    )
    status = ProviderHealthStore.public_status()
    assert status["failure_code"] == "invalid_response"
    assert status["failure_detail"]["kind"] == "truncated_output"
    make_probe_due()
    _, _, token = ProviderHealthStore.claim_probe()
    assert ProviderHealthStore.complete_probe(key, token)
    assert (
        ProviderHealthStore.public_status()["failure_detail"]["kind"]
        == "truncated_output"
    )
    revision, _ = ProviderHealthStore.claim_work(key, provider, budget=120)
    ProviderHealthStore.succeeded(key, provider, revision)
    assert ProviderHealthStore.public_status()["failure_detail"] is None


async def test_open_circuit_does_not_call_provider(monkeypatch):
    open_health()
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    with pytest.raises(LLMProviderCooldownError):
        await call_llm_json("system", "user", {"type": "object"})
    request.assert_not_awaited()


async def test_waiting_request_rechecks_circuit_at_admission_without_inflating_backoff(
    monkeypatch,
):
    from investos.core import llm

    limiter = llm.AsyncRateLimiter(0, 1)
    await limiter.acquire()
    monkeypatch.setattr(llm, "_limiter_for_call", lambda: limiter)
    calls = []
    original_client = httpx.AsyncClient

    def transport(request):
        calls.append(request)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok":true}'}}]}
        )

    monkeypatch.setattr(
        llm.httpx,
        "AsyncClient",
        lambda **kwargs: original_client(
            transport=httpx.MockTransport(transport), **kwargs
        ),
    )
    task = asyncio.create_task(
        call_llm_json("Return JSON", "Synthetic input", {"type": "object"})
    )
    await asyncio.sleep(0)
    open_health()
    limiter.release()
    with pytest.raises(LLMProviderCooldownError):
        await task
    assert not calls
    assert ProviderHealthStore.read().failure_count == 1
    await asyncio.wait_for(limiter.acquire(), timeout=1)
    limiter.release()


async def test_probe_uses_one_transport_attempt_and_lease_covers_its_budget(
    monkeypatch,
):
    from investos.core import llm
    from investos.core.provider_health import _probe_call

    monkeypatch.setattr(llm, "_limiter_for_call", lambda: llm.AsyncRateLimiter(0, 1))
    attempts = []

    def transport(request):
        attempts.append(request)
        raise httpx.ReadTimeout("synthetic timeout")

    token = _probe_call.set(True)
    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(transport)
        ) as client:
            with pytest.raises(httpx.ReadTimeout):
                await llm._nvidia_chat_json_text(
                    client=client,
                    base_url="https://example.test",
                    api_key="synthetic",
                    payload={},
                    timeout_seconds=settings.LLM_TIMEOUT_SECONDS,
                )
    finally:
        _probe_call.reset(token)
    assert len(attempts) == 1
    ProviderHealthStore.claim_probe()
    assert (
        ProviderHealthStore.read().lease_until - datetime.now(UTC)
    ).total_seconds() >= settings.LLM_TIMEOUT_SECONDS


def test_unobserved_provider_defers_model_work_until_a_real_probe(monkeypatch):
    coordinator = AutomationCoordinator()
    coordinator.telemetry["research_loop"] = JobTelemetry("research_loop", 300)
    monkeypatch.setattr(coordinator, "_log_job_action", lambda **kwargs: None)
    assert coordinator._provider_defers("research_loop") is True
    assert coordinator._provider_defers("integrity_audit") is False


async def test_only_one_actual_generation_probe_resumes_work(monkeypatch):
    open_health()
    make_probe_due()
    calls = []

    async def request(**kwargs):
        calls.append(kwargs)
        await asyncio.sleep(0.01)
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    await asyncio.gather(probe_llm_provider(), probe_llm_provider())
    assert len(calls) == 1
    assert calls[0]["timeout_seconds"] == settings.LLM_TIMEOUT_SECONDS
    assert ProviderHealthStore.read().state == "recovering"
    assert ProviderHealthStore.read().last_probe_success_at is not None
    assert ProviderHealthStore.read().last_success_at is None
    assert ProviderHealthStore.require_available() >= 1


async def test_vision_model_probe_does_not_clear_an_unrelated_model_outage(monkeypatch):
    open_health()
    model = "synthetic-vision-model"
    key, provider = ProviderHealthStore.configuration(model=model)
    ProviderHealthStore.failed(key, provider, TimeoutError())
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    await probe_llm_provider(model=model, manual=True)
    assert request.await_args.kwargs["model"] == model
    assert ProviderHealthStore.public_status(model=model)["state"] == "recovering"
    assert ProviderHealthStore.public_status()["state"] == "open"


async def test_failed_probe_stays_open_and_backoff_prevents_retry_churn(monkeypatch):
    open_health()
    make_probe_due()
    request = AsyncMock(side_effect=httpx.ReadTimeout("private"))
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    await probe_llm_provider()
    await probe_llm_provider()
    assert request.await_count == 1
    assert ProviderHealthStore.read().state == "open"
    assert ProviderHealthStore.read().failure_count == 2


@pytest.mark.parametrize("explicit_retry_after", [False, True])
async def test_concurrent_failures_share_one_backoff_step(
    monkeypatch, explicit_retry_after
):
    entered = {key: asyncio.Event() for key in ("first", "second")}
    release = {key: asyncio.Event() for key in entered}
    response = httpx.Response(
        429,
        headers={"Retry-After": "900"},
        request=httpx.Request("POST", "https://example.test"),
    )

    async def generate(**kwargs):
        turn = kwargs["user_prompt"]
        entered[turn].set()
        await release[turn].wait()
        if turn == "second" and explicit_retry_after:
            response.raise_for_status()
        raise httpx.ReadTimeout("Synthetic stalled transport")

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", generate)
    first, second = [
        asyncio.create_task(call_llm_json("system", turn, {"type": "object"}))
        for turn in entered
    ]
    try:
        await asyncio.wait_for(
            asyncio.gather(*(event.wait() for event in entered.values())), timeout=2
        )
        release["first"].set()
        with pytest.raises(httpx.ReadTimeout):
            await first
        opened = ProviderHealthStore.read()
        assert opened.failure_count == 1

        release["second"].set()
        with pytest.raises(
            httpx.HTTPStatusError if explicit_retry_after else httpx.ReadTimeout
        ):
            await second
        final = ProviderHealthStore.read()
        assert final.failure_count == 1
        if explicit_retry_after:
            assert final.failure_code == "http_429"
            assert (final.next_probe_at - datetime.now(UTC)).total_seconds() > 899
        else:
            assert final.next_probe_at == opened.next_probe_at
    finally:
        for task in (first, second):
            if not task.done():
                task.cancel()
        await asyncio.gather(first, second, return_exceptions=True)


def test_persisted_lease_and_stale_probe_cannot_replace_new_health():
    open_health()
    make_probe_due()
    key, provider, token = ProviderHealthStore.claim_probe()
    assert ProviderHealthStore().claim_probe() is None
    registry = ProviderHealthStore._read()
    registry.records[key].lease_until = datetime.now(UTC) - timedelta(seconds=1)
    ProviderHealthStore._write(registry)
    _, _, second = ProviderHealthStore.claim_probe()
    assert ProviderHealthStore.complete_probe(key, second)
    assert not ProviderHealthStore.complete_probe(key, token)
    ProviderHealthStore.failed(key, provider, TimeoutError(), probe_token=token)
    assert ProviderHealthStore.read().state == "recovering"


async def test_recovery_admits_one_real_request_and_defers_competitors(monkeypatch):
    open_health()
    make_probe_due()
    key, _, token = ProviderHealthStore.claim_probe()
    ProviderHealthStore.complete_probe(key, token)
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def request(**kwargs):
        # The admitted request must also pass the transport's admission check.
        ProviderHealthStore.require_available()
        calls.append(kwargs)
        started.set()
        await release.wait()
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    task = asyncio.create_task(call_llm_json("system", "user", {"type": "object"}))
    await started.wait()
    try:
        with pytest.raises(LLMProviderCooldownError):
            await call_llm_json("system", "competing", {"type": "object"})
        assert len(calls) == 1
        assert ProviderHealthStore().claim_probe() is None
        coordinator = AutomationCoordinator()
        coordinator.telemetry["research_loop"] = JobTelemetry("research_loop", 300)
        monkeypatch.setattr(coordinator, "_log_job_action", lambda **kwargs: None)
        assert coordinator._provider_defers("research_loop")
    finally:
        release.set()
        await task
    record = ProviderHealthStore.read()
    assert record.state == "healthy"
    assert record.failure_count == 0
    assert record.last_success_at is not None
    assert record.lease_until is None


async def test_small_probes_cannot_erase_repeated_full_request_throttling(monkeypatch):
    key, provider = ProviderHealthStore.configuration()
    response = httpx.Response(
        429, request=httpx.Request("POST", "https://example.test")
    )
    failure = httpx.HTTPStatusError(
        "synthetic limit", request=response.request, response=response
    )
    ProviderHealthStore.failed(key, provider, failure)
    request = AsyncMock(side_effect=failure)
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    for count in range(2, 5):
        make_probe_due()
        _, _, token = ProviderHealthStore.claim_probe()
        ProviderHealthStore.complete_probe(key, token)
        with pytest.raises(httpx.HTTPStatusError):
            await call_llm_json("system", "real work", {"type": "object"})
        assert ProviderHealthStore.read().failure_count == count
    assert request.await_count == 3
    assert (
        ProviderHealthStore.read().next_probe_at - datetime.now(UTC)
    ).total_seconds() > 470


async def test_cancelled_recovery_trial_releases_lease_without_resetting_failures(
    monkeypatch,
):
    open_health()
    make_probe_due()
    key, _, token = ProviderHealthStore.claim_probe()
    ProviderHealthStore.complete_probe(key, token)
    started = asyncio.Event()

    async def request(**kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    task = asyncio.create_task(call_llm_json("system", "user", {"type": "object"}))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ProviderHealthStore.read().state == "recovering"
    assert ProviderHealthStore.read().lease_until is None
    assert ProviderHealthStore.read().failure_count == 1


@pytest.mark.parametrize(
    "error,status",
    [
        (LLMProviderCooldownError("synthetic shared recovery"), "deferred"),
        (RuntimeError("synthetic processing failure"), "error"),
    ],
)
async def test_extraction_worker_reports_capacity_deferral_separately_from_failure(
    monkeypatch, error, status
):
    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr("investos.services.automation.async_session_maker", session)
    monkeypatch.setattr(
        EvidenceProcessingService,
        "next_due_evidence",
        AsyncMock(return_value=SimpleNamespace(id="synthetic-evidence")),
    )
    monkeypatch.setattr(
        ExtractionWorker, "process_evidence", AsyncMock(side_effect=error)
    )
    coordinator = AutomationCoordinator()
    coordinator.telemetry["evidence_processing"] = JobTelemetry(
        "evidence_processing", 30
    )
    logged = []
    monkeypatch.setattr(
        coordinator, "_log_job_action", lambda **kwargs: logged.append(kwargs)
    )
    await coordinator._run_evidence_processing()
    assert coordinator.telemetry["evidence_processing"].last_status == status
    assert logged[-1]["status"] == status
    assert ("Waiting for the AI provider" in logged[-1]["summary"]) == (
        status == "deferred"
    )


def test_corrupt_health_storage_defers_instead_of_claiming_healthy():
    ProviderHealthStore._path().write_text("broken", encoding="utf-8")
    assert ProviderHealthStore.public_status()["state"] == "storage_unavailable"
    with pytest.raises(LLMProviderCooldownError):
        ProviderHealthStore.require_available()


def test_expired_trial_lease_is_fenced_after_restart():
    open_health()
    make_probe_due()
    key, provider, token = ProviderHealthStore.claim_probe()
    ProviderHealthStore.complete_probe(key, token)
    old_revision, _ = ProviderHealthStore.claim_work(key, provider, budget=120)
    registry = ProviderHealthStore._read()
    registry.records[key].lease_until = datetime.now(UTC) - timedelta(seconds=1)
    ProviderHealthStore._write(registry)
    new_revision, _ = ProviderHealthStore.claim_work(key, provider, budget=120)
    ProviderHealthStore.succeeded(key, provider, old_revision)
    ProviderHealthStore.release_trial(key, old_revision)
    assert ProviderHealthStore.read().state == "recovering"
    assert ProviderHealthStore.read().lease_until > datetime.now(UTC)
    ProviderHealthStore.succeeded(key, provider, new_revision)
    assert ProviderHealthStore.read().state == "healthy"


@pytest.mark.parametrize("admission", [False, True])
async def test_recovering_connection_keeps_its_only_slot_during_long_work(
    monkeypatch, admission
):
    from investos.core.llm import AsyncRateLimiter, note_model_progress

    class Clock(datetime):
        current = datetime.now(UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current

    monkeypatch.setattr(provider_health_module, "datetime", Clock)
    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 120)
    monkeypatch.setattr(settings, "LLM_BACKGROUND_QUEUE_SECONDS", 1800)
    open_health()
    make_probe_due()
    limiter = AsyncRateLimiter(rate_per_minute=0, max_concurrency=1)
    queued = admission
    if queued:
        await limiter.acquire()
    entered = asyncio.Event()
    generating = asyncio.Event()
    progress = asyncio.Event()
    progressed = asyncio.Event()
    finish = asyncio.Event()

    async def generate():
        generating.set()
        await progress.wait()
        note_model_progress()
        progressed.set()
        await finish.wait()

    async def read_document(**_):
        entered.set()
        if admission:
            async with limiter.admission():
                await generate()
        else:
            await generate()
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", read_document)
    request = asyncio.create_task(
        call_llm_json(
            "instructions", "document", {"type": "object"}, timeout_seconds=300
        )
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        generation_start = Clock.current
        Clock.current += timedelta(seconds=200)
        with pytest.raises(LLMProviderCooldownError):
            ProviderHealthStore.require_available()
        if admission:
            limiter.release()
            queued = False
            generation_start = Clock.current
        await asyncio.wait_for(generating.wait(), 2)
        original_lease = ProviderHealthStore.read().lease_until
        assert original_lease == generation_start + timedelta(seconds=330)
        Clock.current = generation_start + timedelta(seconds=295)
        progress.set()
        await asyncio.wait_for(progressed.wait(), 2)
        Clock.current += timedelta(seconds=60)
        assert Clock.current > original_lease
        with pytest.raises(LLMProviderCooldownError):
            ProviderHealthStore.require_available()
    finally:
        finish.set()
        progress.set()
        if queued:
            limiter.release()
        await request
    assert ProviderHealthStore.public_status()["state"] == "healthy"
    assert ProviderHealthStore.read().lease_until is None


async def test_dependent_automation_defers_but_deterministic_job_runs(monkeypatch):
    open_health()
    coordinator = AutomationCoordinator()
    coordinator.telemetry["strategist_cycle"] = JobTelemetry("strategist_cycle", 300)
    monkeypatch.setattr(coordinator, "_log_job_action", lambda **kwargs: None)
    dependent = AsyncMock()
    deterministic = AsyncMock()
    await coordinator._scheduled_job("strategist_cycle", dependent)()
    await coordinator._scheduled_job("market_data_refresh", deterministic)()
    dependent.assert_not_awaited()
    deterministic.assert_awaited_once()
    assert coordinator.telemetry["strategist_cycle"].last_status == "deferred"


@pytest.mark.parametrize(
    "detail,outcome",
    [
        ({"processing": {"extraction_status": "not_applicable"}}, "skipped"),
        ({"outcome": "provider_deferred"}, "deferred"),
        ({"quarantined": True}, "rejected"),
        ({"processing": {"extraction_status": "completed"}}, "enriched"),
        (
            {
                "processing": {
                    "persisted_object_count": 2,
                    "investment_object_status": "completed",
                }
            },
            "knowledge_promoted",
        ),
        ({}, "no_new_knowledge"),
    ],
)
def test_evidence_outcomes_are_not_method_completion(detail, outcome):
    assert evidence_work_outcome(detail) == outcome


def test_one_research_operation_retains_phases_and_separate_legacy_entries():
    newer = {
        "status": "retry_scheduled",
        "phase": "ingest",
        "metadata": {"operation_id": "synthetic"},
    }
    older = {
        "status": "ok",
        "phase": "discovery",
        "estimated_credits": 2,
        "metadata": {"operation_id": "synthetic"},
    }
    grouped = group_research_operations([newer, older, {"status": "ok"}])
    assert len(grouped) == 2 and grouped[0]["status"] == "retry_scheduled"
    assert grouped[0]["estimated_credits"] == 2
    assert [row["phase"] for row in grouped[0]["phases"]] == ["discovery", "ingest"]


def test_unrecognized_model_labels_cannot_claim_live_success():
    assert (
        model_run_outcome(SimpleNamespace(model_used="unexpected-new-label"))
        == "unclassified"
    )


async def test_usage_counters_reconcile_with_real_analysis_and_critique_records():
    engine = create_async_engine(settings.SQLALCHEMY_DATABASE_URI, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            async with AsyncSession(
                bind=connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as session:
                before = await DashboardService(session)._llm_usage()
                rows = [
                    ReasoningRun(
                        run_type="analysis",
                        model_used=label,
                        input_tokens=3,
                        output_tokens=2,
                    )
                    for label in [
                        "nvidia_nim",
                        "cache_hit:previous_analysis",
                        "fallback:nvidia_nim_timeout",
                        "deferred:provider",
                        "failed:invalid_response",
                    ]
                ]
                session.add_all(rows)
                await session.flush()
                session.add(
                    CritiqueRun(
                        reasoning_run_id=rows[0].id,
                        model_used="nvidia_nim",
                        critique_text="Synthetic critique",
                        severity="minor",
                        input_tokens=2,
                        output_tokens=1,
                    )
                )
                await session.flush()
                after = await DashboardService(session)._llm_usage()
                assert after.analysis_runs_24h - before.analysis_runs_24h == 5
                for field in [
                    "live_analysis_runs_24h",
                    "cached_runs_24h",
                    "fallback_runs_24h",
                    "deferred_runs_24h",
                    "failed_runs_24h",
                    "critique_runs_24h",
                    "live_critique_runs_24h",
                ]:
                    assert getattr(after, field) - getattr(before, field) == 1
                assert after.verification_runs_24h == before.verification_runs_24h
            await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "failure", [None, LLMProviderCooldownError, LocalAdmissionTimeout]
)
async def test_provider_hold_preserves_extraction_budget_and_operational_receipts(
    monkeypatch,
    failure,
):
    open_health()
    engine = create_async_engine(settings.SQLALCHEMY_DATABASE_URI, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            async with AsyncSession(
                bind=connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as session:
                source = Source(
                    name="Synthetic operational source", source_type="manual"
                )
                session.add(source)
                await session.flush()
                old = RawEvidence(
                    source_id=source.id,
                    source_item_type="article",
                    title="Synthetic pending content",
                    raw_content_ref="synthetic.txt",
                    is_processed=False,
                )
                operational = RawEvidence(
                    source_id=source.id,
                    source_item_type="conversation_turn",
                    title="Synthetic operational receipt",
                    raw_content_ref="synthetic-conversation.txt",
                    is_processed=False,
                )
                session.add_all([old, operational])
                await session.flush()
                worker = ExtractionWorker(session)
                network = AsyncMock(
                    side_effect=failure("Synthetic capacity limit") if failure else None
                )
                if failure:
                    monkeypatch.setattr(
                        ProviderHealthStore, "require_available", lambda: None
                    )
                    monkeypatch.setattr(
                        worker.storage,
                        "get_object",
                        AsyncMock(return_value=b"This source has readable content."),
                    )
                monkeypatch.setattr(worker, "_extract_structured_data", network)
                detail = await worker.process_evidence(old.id)
                assert detail["outcome"] == "provider_deferred"
                state = await session.scalar(
                    sa.select(EvidenceProcessingState).where(
                        EvidenceProcessingState.raw_evidence_id == old.id
                    )
                )
                assert state.extraction_attempt_count == 0 and not old.is_processed
                assert state.extraction_status == "pending"
                assert state.next_extraction_attempt_at is None
                assert (
                    await EvidenceProcessingService(session).next_due_evidence(
                        model_available=False
                    )
                ).id == operational.id
                skipped = await worker.process_evidence(operational.id)
                assert (
                    evidence_work_outcome(skipped) == "skipped"
                    and operational.is_processed
                )
                assert network.await_count == int(failure is not None)
            await transaction.rollback()
    finally:
        await engine.dispose()


async def test_disabled_coordinator_is_not_reported_as_enabled(monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from investos.api.routes.automation import router

    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", False)
    app = FastAPI()
    app.state.automation = AutomationCoordinator()
    app.include_router(router)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
    ) as client:
        status = await client.get("/automation/status")
        assert status.status_code == 200
        assert status.json()["automation_enabled"] is False
        assert (
            await client.post("/automation/run/strategist_cycle")
        ).status_code == 503


async def test_logical_deadline_includes_transport_retries(monkeypatch):
    from investos.core.llm import retry_with_backoff

    calls = 0
    cancelled = asyncio.Event()

    @retry_with_backoff(max_retries=3, base_delay=0, max_delay=0)
    async def delayed_adapter(**kwargs):
        nonlocal calls
        calls += 1
        try:
            await asyncio.sleep(4)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        raise httpx.ReadTimeout("synthetic per-attempt read deadline")

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", delayed_adapter)
    with pytest.raises(TimeoutError):
        await call_llm_json("system", "work", {"type": "object"}, timeout_seconds=6)
    assert calls == 2 and cancelled.is_set()
    health = ProviderHealthStore.read()
    assert health.caller_timeout_count == 1 and health.state == "unobserved"


async def test_logical_deadline_cancels_json_repair_and_releases_admission(monkeypatch):
    from investos.core import llm

    calls = 0
    repair_cancelled = asyncio.Event()
    client_type = httpx.AsyncClient
    limiter = llm.AsyncRateLimiter(0, 1)

    async def respond(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "malformed JSON"}}]}
            )
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            repair_cancelled.set()
            raise

    monkeypatch.setattr(llm, "_limiter_for_call", lambda: limiter)
    monkeypatch.setattr(
        llm.httpx,
        "AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(respond), **kwargs),
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            call_llm_json("system", "work", {"type": "object"}, timeout_seconds=0.5),
            timeout=3,
        )
    assert calls == 2 and repair_cancelled.is_set()
    assert ProviderHealthStore.read().caller_timeout_count == 1
    await asyncio.wait_for(limiter.acquire(), timeout=1)
    limiter.release()


async def test_logical_deadline_bounds_an_active_stream_and_closes_it(monkeypatch):
    import json

    from investos.core import llm

    closed = asyncio.Event()
    client_type = httpx.AsyncClient
    limiter = llm.AsyncRateLimiter(0, 1)
    on_chunk = AsyncMock()

    class ContinuousStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            prefix = {"choices": [{"delta": {"content": '{"reasoning":"'}}]}
            yield f"data: {json.dumps(prefix)}\n\n".encode()
            while True:
                yield b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
                await asyncio.sleep(0.01)

        async def aclose(self):
            closed.set()

    async def respond(request):
        return httpx.Response(200, stream=ContinuousStream())

    monkeypatch.setattr(llm, "_limiter_for_call", lambda: limiter)
    monkeypatch.setattr(
        llm.httpx,
        "AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(respond), **kwargs),
    )
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            call_llm_json(
                "system",
                "work",
                {"type": "object"},
                timeout_seconds=0.5,
                on_chunk=on_chunk,
            ),
            timeout=3,
        )
    assert on_chunk.await_count and closed.is_set()
    assert ProviderHealthStore.read().caller_timeout_count == 1
    await asyncio.wait_for(limiter.acquire(), timeout=1)
    limiter.release()


@pytest.mark.parametrize("requested_budget", [None, 0.05])
async def test_queued_deadline_does_not_open_provider_health(
    monkeypatch, requested_budget
):
    from investos.core import llm

    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 0.1)
    # Background work waits in the queue up to its own limit (2026-12-06).
    monkeypatch.setattr(settings, "LLM_BACKGROUND_QUEUE_SECONDS", 0.1)
    limiter = llm.AsyncRateLimiter(0, 1)
    await limiter.acquire()
    client_type = httpx.AsyncClient
    transport = AsyncMock(
        return_value=httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok":true}'}}]}
        )
    )
    monkeypatch.setattr(llm, "_limiter_for_call", lambda: limiter)
    monkeypatch.setattr(
        llm.httpx,
        "AsyncClient",
        lambda **kwargs: client_type(
            transport=httpx.MockTransport(transport), **kwargs
        ),
    )
    try:
        with pytest.raises(LocalAdmissionTimeout):
            await asyncio.wait_for(
                call_llm_json(
                    "system",
                    "queued",
                    {"type": "object"},
                    timeout_seconds=requested_budget,
                ),
                timeout=1,
            )
        transport.assert_not_awaited()
        health = ProviderHealthStore.read()
        assert health.state == "unobserved"
        assert health.failure_count == health.caller_timeout_count == 0
        assert health.admission_timeout_count == 1
        assert health.last_admission_timeout_at is not None
    finally:
        limiter.release()
    assert await call_llm_json("system", "next", {"type": "object"}) == {"ok": True}
    assert ProviderHealthStore.read().state == "healthy"


async def test_probe_waiting_for_local_capacity_does_not_increase_provider_backoff(
    monkeypatch,
):
    from investos.core import llm

    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 1)
    open_health()
    make_probe_due()
    limiter = llm.AsyncRateLimiter(0, 1)
    monkeypatch.setattr(llm, "_limiter_for_call", lambda: limiter)
    await limiter.acquire()
    try:
        probe = await probe_llm_provider()
    finally:
        limiter.release()
    assert ProviderHealthStore.read().state == "open" and probe["failure_count"] == 1
    assert probe["admission_timeout_count"] == 1
    assert probe["last_probe_success_at"] is None and probe["lease_until"] is None
    assert ProviderHealthStore.read().next_probe_at <= datetime.now(UTC)


@pytest.mark.parametrize("error", [httpx.ReadTimeout, TimeoutError])
async def test_short_caller_timeout_preserves_capacity_for_longer_work_and_records_failure(
    monkeypatch, error
):
    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 60)
    request = AsyncMock(side_effect=[error("synthetic deadline"), {"ok": True}])
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    with pytest.raises(error):
        await call_llm_json(
            "system", "short work", {"type": "object"}, timeout_seconds=8
        )
    health = ProviderHealthStore.read()
    assert health.state == "unobserved" and health.last_success_at is None
    assert health.failure_count == 0 and health.caller_timeout_count == 1
    assert health.last_caller_timeout_seconds == 8
    assert health.last_caller_timeout_at is not None
    assert health.next_probe_at is None
    assert await call_llm_json(
        "system", "longer work", {"type": "object"}, timeout_seconds=60
    ) == {"ok": True}
    assert ProviderHealthStore.read().state == "healthy"
    assert ProviderHealthStore.read().caller_timeout_count == 1
    assert request.await_count == 2


@pytest.mark.parametrize("budget", [None, 60, 120])
async def test_shared_budget_timeout_still_opens_health(monkeypatch, budget):
    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 60)
    monkeypatch.setattr(
        "investos.core.llm._call_nvidia_json",
        AsyncMock(side_effect=httpx.ReadTimeout("synthetic outage")),
    )
    with pytest.raises(httpx.ReadTimeout):
        await call_llm_json(
            "system", "work", {"type": "object"}, timeout_seconds=budget
        )
    record = ProviderHealthStore.read()
    assert record.state == "open" and record.failure_code == "provider_timeout"
    assert record.caller_timeout_count == 0


@pytest.mark.parametrize("status", [401, 429, 503])
async def test_short_deadline_does_not_hide_real_http_failures_or_retry_after(
    monkeypatch, status
):
    response = httpx.Response(
        status,
        headers={"Retry-After": "900"},
        request=httpx.Request("POST", "https://example.test"),
    )
    failure = httpx.HTTPStatusError(
        "synthetic failure", request=response.request, response=response
    )
    monkeypatch.setattr(
        "investos.core.llm._call_nvidia_json", AsyncMock(side_effect=failure)
    )
    with pytest.raises(httpx.HTTPStatusError):
        await call_llm_json("system", "work", {"type": "object"}, timeout_seconds=8)
    record = ProviderHealthStore.read()
    assert record.state == "open" and record.failure_code == f"http_{status}"
    assert record.caller_timeout_count == 0
    if status == 401:
        # A rejected key waits for a person, not a time (#631).
        assert record.next_probe_at is None
    else:
        assert (record.next_probe_at - datetime.now(UTC)).total_seconds() > 899


async def test_short_connection_timeout_remains_shared_network_failure(monkeypatch):
    monkeypatch.setattr(
        "investos.core.llm._call_nvidia_json",
        AsyncMock(side_effect=httpx.ConnectTimeout("synthetic connection failure")),
    )
    with pytest.raises(httpx.ConnectTimeout):
        await call_llm_json("system", "work", {"type": "object"}, timeout_seconds=8)
    assert ProviderHealthStore.read().state == "open"
    assert ProviderHealthStore.read().caller_timeout_count == 0


async def test_short_recovery_trial_failure_releases_lease_without_fabricating_recovery(
    monkeypatch,
):
    key, _ = open_health()
    make_probe_due()
    _, _, token = ProviderHealthStore.claim_probe()
    assert ProviderHealthStore.complete_probe(key, token)
    monkeypatch.setattr(
        "investos.core.llm._call_nvidia_json",
        AsyncMock(side_effect=httpx.ReadTimeout("synthetic short trial")),
    )
    with pytest.raises(httpx.ReadTimeout):
        await call_llm_json("system", "trial", {"type": "object"}, timeout_seconds=8)
    record = ProviderHealthStore.read()
    assert record.state == "recovering" and record.last_success_at is None
    assert record.lease_until is None and record.failure_count == 1
    assert record.caller_timeout_count == 1


async def test_mixed_foreground_and_unattended_work_survives_a_short_http_read_deadline(
    monkeypatch, isolated_health
):
    import json

    from investos.core import llm

    received = []
    handlers = set()
    short_received = asyncio.Event()
    release_short = asyncio.Event()

    async def serve(reader, writer):
        task = asyncio.current_task()
        handlers.add(task)
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            length = int(
                next(
                    line.split(b":", 1)[1].strip()
                    for line in headers.split(b"\r\n")
                    if line.lower().startswith(b"content-length:")
                )
            )
            data = json.loads(await reader.readexactly(length))
            received.append(data["messages"][-1]["content"])
            if data["messages"][-1]["content"] == "short_background":
                short_received.set()
                await release_short.wait()
            else:
                await asyncio.sleep(0.08)
            body = json.dumps(
                {
                    "choices": [
                        {"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}
                    ]
                }
            ).encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + body
            )
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass
            handlers.discard(task)

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    isolated_health.llm.connections[0].base_url = (
        f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    )
    limiter = llm.AsyncRateLimiter(0, 2)
    monkeypatch.setattr(llm, "_limiter_for_call", lambda: limiter)
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    try:
        short = asyncio.create_task(
            call_llm_json(
                "Return JSON",
                "short_background",
                schema,
                timeout_seconds=1,
            )
        )
        # Observe delivery before testing a read deadline. A 10ms total HTTPX
        # timeout can instead fail during TCP setup on a loaded Windows runner.
        await asyncio.wait_for(short_received.wait(), timeout=10)
        with pytest.raises((httpx.ReadTimeout, TimeoutError)):
            await short
        release_short.set()
        kinds = [
            "foreground_a",
            "background_deep_a",
            "foreground_b",
            "background_deep_b",
        ]
        outputs = await asyncio.gather(
            *(
                call_llm_json("Return JSON", kind, schema, timeout_seconds=2)
                for kind in kinds
            )
        )
        assert outputs == [{"ok": True}] * 4
        assert sorted(received) == sorted(["short_background", *kinds])
        assert ProviderHealthStore.read().state == "healthy"
        assert ProviderHealthStore.read().caller_timeout_count == 1
    finally:
        release_short.set()
        server.close()
        await server.wait_closed()
        if handlers:
            await asyncio.gather(*handlers)


async def test_a_kind_of_work_uses_its_own_model_with_its_own_health(
    monkeypatch, isolated_health
):
    calls = []

    async def request(**kwargs):
        calls.append(kwargs.get("model"))
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    main = isolated_health.llm.connections[0]
    await call_llm_json("system", "user", {"type": "object"}, role="chat")
    assert calls == [main.model]

    # A model for quick replies is a connection that takes only that work.
    fast = nim_connection(
        "synthetic-fast-key", name="fast", model="synthetic/fast-model", roles=["chat"]
    )
    isolated_health.llm.connections = [fast, main]
    await call_llm_json("system", "user", {"type": "object"}, role="chat")
    await call_llm_json("system", "user", {"type": "object"}, role="bulk")
    assert calls[1:] == ["synthetic/fast-model", main.model]

    # Its circuit is separate: its failure leaves the other model open.
    fast_key, provider = route_status_key(fast)
    main_key, _ = route_status_key(main)
    assert fast_key != main_key
    ProviderHealthStore.failed(fast_key, provider, httpx.ReadTimeout("synthetic"))
    await call_llm_json("system", "user", {"type": "object"}, role="chat")
    assert calls[-1] == main.model


def route_status_key(connection):
    from investos.core.provider_health import active_connection

    token = active_connection.set(connection)
    try:
        return ProviderHealthStore.configuration("nvidia_nim", connection.model)
    finally:
        active_connection.reset(token)


def seed_latencies(seconds):
    key, provider = ProviderHealthStore.configuration()
    registry = ProviderHealthStore._read()
    record = registry.records.setdefault(key, ProviderHealthRecord(provider=provider))
    record.recent_latency_seconds = list(seconds)
    ProviderHealthStore._write(registry)
    return key


async def test_a_short_limit_call_that_cannot_finish_is_not_sent(monkeypatch):
    seed_latencies([30.0 + n for n in range(20)])
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)

    with pytest.raises(BudgetBelowObservedLatency):
        await call_llm_json("system", "user", {"type": "object"}, timeout_seconds=5)
    request.assert_not_awaited()
    health = ProviderHealthStore.read()
    assert health.short_limit_skip_count == 1
    assert health.failure_count == health.caller_timeout_count == 0

    # A limit the fastest calls can meet, and the shared limit, are still sent.
    assert await call_llm_json(
        "system", "user", {"type": "object"}, timeout_seconds=45
    ) == {"ok": True}
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}
    assert request.await_count == 2


async def test_successful_calls_record_their_latency_and_too_few_never_skip(
    monkeypatch,
):
    seed_latencies([60.0] * 5)
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)

    # Five samples are not enough to judge; the call goes ahead.
    await call_llm_json("system", "user", {"type": "object"}, timeout_seconds=3)
    latencies = ProviderHealthStore.read().recent_latency_seconds
    assert len(latencies) == 6 and latencies[-1] < 5


def synthetic_connection(
    name="backup", roles=("chat", "bulk", "planning"), private_context=True
):
    from investos.services.runtime_settings import LLMConnection

    return LLMConnection(
        name=name,
        base_url=f"https://{name}.example.test/v1",
        model=f"synthetic/{name}-model",
        api_key=f"synthetic-{name}-key",
        roles=list(roles),
        private_context=private_context,
    )


async def test_work_fails_over_to_a_connection_when_the_main_provider_cools_down(
    monkeypatch, isolated_health
):
    from investos.core.provider_health import active_connection, hosted_runtime
    from investos.services.runtime_settings import RuntimeSettingsStore

    open_health()
    isolated_health.llm.connections = with_main([synthetic_connection()])
    seen = []

    async def request(**kwargs):
        runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
        seen.append((kwargs.get("model"), runtime.hosted_base_url, runtime.api_key))
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}
    assert seen == [
        (
            "synthetic/backup-model",
            "https://backup.example.test/v1",
            "synthetic-backup-key",
        )
    ]
    assert active_connection.get() is None
    # The connection has its own circuit; the main one is still open.
    main_key, _ = ProviderHealthStore.configuration()
    token = active_connection.set(isolated_health.llm.connections[0])
    try:
        backup_key, _ = ProviderHealthStore.configuration(
            None, "synthetic/backup-model"
        )
    finally:
        active_connection.reset(token)
    assert backup_key != main_key
    assert ProviderHealthStore.read().state == "open"


async def test_a_connection_only_takes_the_kinds_of_work_it_lists(
    monkeypatch, isolated_health
):
    open_health()
    isolated_health.llm.connections = with_main([synthetic_connection(roles=("bulk",))])
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)

    with pytest.raises(LLMProviderCooldownError):
        await call_llm_json("system", "user", {"type": "object"}, role="chat")
    request.assert_not_awaited()
    assert await call_llm_json("system", "user", {"type": "object"}, role="bulk") == {
        "ok": True
    }


async def test_a_connection_placed_above_the_main_provider_is_tried_first(
    monkeypatch, isolated_health
):
    from investos.core.provider_health import hosted_runtime
    from investos.services.runtime_settings import RuntimeSettingsStore

    isolated_health.llm.connections = with_main(
        [
            synthetic_connection("first"),
            synthetic_connection("last"),
        ],
        at=1,
    )
    seen = []

    async def request(**kwargs):
        seen.append(hosted_runtime(RuntimeSettingsStore.load().llm).hosted_base_url)
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}
    assert seen == ["https://first.example.test/v1"]

    # When it is cooling down, the main provider is next, before "last".
    async def first_limited(**kwargs):
        url = hosted_runtime(RuntimeSettingsStore.load().llm).hosted_base_url
        seen.append(url)
        if url == "https://first.example.test/v1":
            raise LLMProviderCooldownError("first is cooling down")
        return {"ok": True}

    seen.clear()
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", first_limited)
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}
    assert seen[0] == "https://first.example.test/v1"
    assert "last.example.test" not in seen[1]


async def test_private_work_skips_a_connection_above_the_main_provider_that_may_not_see_it(
    monkeypatch, isolated_health
):
    from investos.core.provider_health import hosted_runtime
    from investos.services.runtime_settings import RuntimeSettingsStore

    isolated_health.llm.connections = with_main(
        [synthetic_connection("public", private_context=False)], at=1
    )
    seen = []

    async def request(**kwargs):
        seen.append(hosted_runtime(RuntimeSettingsStore.load().llm).hosted_base_url)
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    await call_llm_json("system", "user", {"type": "object"})
    assert "public.example.test" not in seen[0]
    seen.clear()
    await call_llm_json("system", "user", {"type": "object"}, public=True)
    assert seen == ["https://public.example.test/v1"]


async def test_image_work_fails_over_only_to_a_connection_that_reads_images(
    monkeypatch, isolated_health
):
    from investos.core.llm import served_by
    from investos.core.provider_health import hosted_runtime
    from investos.services.runtime_settings import RuntimeSettingsStore

    open_health()
    text_only = synthetic_connection("text")
    reader = synthetic_connection("reader")
    reader.vision_model = "synthetic/reader-vision"
    isolated_health.llm.connections = with_main([text_only, reader])
    seen = []

    async def request(**kwargs):
        seen.append(
            (
                hosted_runtime(RuntimeSettingsStore.load().llm).hosted_base_url,
                kwargs.get("model"),
            )
        )
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    image = ["data:image/png;base64,AAAA"]
    assert await call_llm_json("system", "user", {"type": "object"}, images=image) == {
        "ok": True
    }
    # The text-only connection is skipped; the reader uses its image model.
    assert seen == [("https://reader.example.test/v1", "synthetic/reader-vision")]
    assert served_by.get() == "reader"

    # Text work still goes to the first connection, with its text model.
    seen.clear()
    await call_llm_json("system", "user", {"type": "object"})
    assert seen == [("https://text.example.test/v1", "synthetic/text-model")]
    assert served_by.get() == "text"


def test_saving_connections_keeps_a_blank_key_and_refuses_duplicate_names():
    from investos.schemas.integrations import (
        LLMConnectionUpdate,
        LLMIntegrationSettingsUpdate,
    )
    from investos.services.runtime_settings import (
        LLMRuntimeSettings,
        RuntimeSettingsStore,
    )

    current = LLMRuntimeSettings(connections=[synthetic_connection()])
    update = LLMIntegrationSettingsUpdate(
        connections=[
            LLMConnectionUpdate(
                name="backup",
                base_url="https://backup.example.test/v1/",
                model="synthetic/other",
                api_key="",
            )
        ]
    )
    saved = RuntimeSettingsStore._update_llm(current, update)
    assert saved.connections[0].api_key == "synthetic-backup-key"
    assert saved.connections[0].base_url == "https://backup.example.test/v1"
    duplicate = LLMIntegrationSettingsUpdate(
        connections=[
            LLMConnectionUpdate(name="x", base_url="https://a", model="m"),
            LLMConnectionUpdate(name="x", base_url="https://b", model="m"),
        ]
    )
    with pytest.raises(ValueError):
        RuntimeSettingsStore._update_llm(current, duplicate)
    incomplete = LLMIntegrationSettingsUpdate(
        connections=[LLMConnectionUpdate(name="blank", base_url="", model="")]
    )
    with pytest.raises(ValueError):
        RuntimeSettingsStore._update_llm(current, incomplete)


async def test_each_connection_has_its_own_status_and_test_checks_it(
    monkeypatch, isolated_health
):
    from investos.core.provider_health import (
        active_connection,
        connection_statuses,
        probe_connection,
    )

    connection = synthetic_connection()
    isolated_health.llm.connections = with_main([connection])
    token = active_connection.set(connection)
    try:
        key, provider = ProviderHealthStore.configuration(None, connection.model)
        ProviderHealthStore.failed(key, provider, httpx.ReadTimeout("synthetic"))
    finally:
        active_connection.reset(token)
    make_probe_due()

    status = next(s for s in connection_statuses() if s["name"] == "backup")
    # Its wait is over, so real work may try it; the main record is separate.
    assert status["state"] == "recovering" and status["available"] is True
    assert ProviderHealthStore.public_status()["state"] == "unobserved"

    models = []

    async def request(**kwargs):
        models.append(kwargs.get("model"))
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    probed = await probe_connection("backup", manual=True)
    assert models == ["synthetic/backup-model"]
    assert probed["state"] in {"healthy", "recovering"}
    assert await probe_connection("missing") is None


async def test_the_scheduled_run_checks_only_connections_never_used(
    monkeypatch, isolated_health
):
    from investos.core import provider_health
    from investos.services import automation as module

    isolated_health.llm.connections = with_main([synthetic_connection()])
    probed = []

    async def fake_probe_connection(name):
        probed.append(name)

    monkeypatch.setattr(
        provider_health,
        "connection_statuses",
        lambda: [
            {"name": "backup", "state": "open"},
            {"name": "new", "state": "unobserved"},
        ],
    )
    monkeypatch.setattr(provider_health, "probe_connection", fake_probe_connection)
    coordinator = module.AutomationCoordinator()
    coordinator._register_job(
        "provider_health_probe", coordinator._run_provider_health_probe, 300, True
    )
    await coordinator._run_provider_health_probe()
    assert probed == ["new"]


async def test_a_connection_without_private_context_only_takes_public_work(
    monkeypatch, isolated_health
):
    open_health()
    from investos.services.runtime_settings import LLMConnection

    assert (
        LLMConnection(name="n", base_url="https://x", model="m").private_context
        is False
    )
    connection = synthetic_connection(private_context=False)
    isolated_health.llm.connections = with_main([connection])
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)

    with pytest.raises(LLMProviderCooldownError):
        await call_llm_json("system", "user", {"type": "object"}, role="bulk")
    request.assert_not_awaited()
    assert await call_llm_json(
        "system", "user", {"type": "object"}, role="bulk", public=True
    ) == {"ok": True}

    connection.private_context = True
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}


async def test_extraction_is_public_only_for_public_sources_without_research_intent(
    monkeypatch,
):
    from investos.workers import extraction
    from investos.workers.extraction import PUBLIC_SOURCE_TYPES, ExtractionWorker

    assert {"email", "manual"}.isdisjoint(PUBLIC_SOURCE_TYPES)
    assert {"news", "filing", "official"} <= PUBLIC_SOURCE_TYPES
    seen = []

    async def fake_call(**kwargs):
        seen.append(kwargs.get("public"))
        raise RuntimeError("stop after recording")

    monkeypatch.setattr(extraction, "call_llm_json", fake_call)
    worker = ExtractionWorker.__new__(ExtractionWorker)
    for context in ({}, {"subject_name": "Synthetic Co"}):
        try:
            await worker._extract_structured_data(
                "Synthetic title", "Synthetic text", target_context=context, public=True
            )
        except Exception:
            pass
    assert seen == [True, False]


async def test_tool_calls_fail_over_like_structured_calls(monkeypatch, isolated_health):
    """Chat's tool step used to give up on a rate-limited main provider."""
    from investos.core.llm import call_llm_tools
    from investos.core.provider_health import active_connection, hosted_runtime
    from investos.services.runtime_settings import RuntimeSettingsStore

    open_health()
    isolated_health.llm.connections = with_main(
        [
            synthetic_connection("public-only", private_context=False),
            synthetic_connection("private-ok"),
        ]
    )
    seen = []

    async def request(**kwargs):
        runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
        seen.append(runtime.hosted_base_url)
        return {"role": "assistant", "tool_calls": []}

    monkeypatch.setattr("investos.core.llm._call_nvidia_tools", request)
    result = await call_llm_tools("system", "user", [], role="chat")
    assert result == {"role": "assistant", "tool_calls": []}
    # The chat prompt is private: only the connection allowed private context.
    assert seen == ["https://private-ok.example.test/v1"]
    assert active_connection.get() is None


async def test_a_rate_limit_without_retry_after_waits_about_a_minute(monkeypatch):
    # No Retry-After: a rate limit clears in seconds. Rejected credentials
    # wait for a person (test_a_refusal_that_needs_a_person_waits_for_test).
    status, low, high = 429, 55, 65
    response = httpx.Response(
        status, request=httpx.Request("POST", "https://example.test")
    )
    failure = httpx.HTTPStatusError(
        "synthetic failure", request=response.request, response=response
    )
    monkeypatch.setattr(
        "investos.core.llm._call_nvidia_json", AsyncMock(side_effect=failure)
    )
    with pytest.raises(httpx.HTTPStatusError):
        await call_llm_json("system", "work", {"type": "object"}, timeout_seconds=8)
    record = ProviderHealthStore.read()
    wait = (record.next_probe_at - datetime.now(UTC)).total_seconds()
    assert low < wait < high, wait


async def test_a_codex_connection_takes_work_when_the_main_provider_cools_down(
    monkeypatch, isolated_health
):
    from investos.services.runtime_settings import LLMConnection

    open_health()
    isolated_health.llm.connections = with_main(
        [LLMConnection(name="codex", provider="codex_cli", private_context=True)]
    )
    seen = []

    async def codex(**kwargs):
        seen.append(kwargs.get("model"))
        return {"ok": True}

    async def hosted(**kwargs):
        raise AssertionError("a Codex connection must not use the HTTP adapter")

    monkeypatch.setattr("investos.core.llm._call_codex_json", codex)
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", hosted)
    monkeypatch.setattr(
        "investos.core.llm._assert_llm_provider_allowed",
        lambda provider: type("C", (), {"supports_streaming": False})(),
    )
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}
    assert seen == [None]  # no model named: Codex uses its own default


def test_an_ollama_connection_is_used_only_when_local_models_are_allowed(monkeypatch):
    from investos.core.llm import connection_usable
    from investos.services.runtime_settings import LLMConnection

    local = LLMConnection(
        name="local", provider="ollama", base_url="http://127.0.0.1:11434", model="m"
    )
    monkeypatch.setattr("investos.core.llm.local_models_allowed", lambda: False)
    assert not connection_usable(local)
    monkeypatch.setattr("investos.core.llm.local_models_allowed", lambda: True)
    assert connection_usable(local)
    assert connection_usable(LLMConnection(name="codex", provider="codex_cli"))
    assert not connection_usable(
        synthetic_connection().model_copy(update={"api_key": None})
    )


def test_saving_checks_only_the_fields_each_kind_uses():
    from investos.schemas.integrations import (
        LLMConnectionUpdate,
        LLMIntegrationSettingsUpdate,
    )
    from investos.services.runtime_settings import (
        LLMRuntimeSettings,
        RuntimeSettingsStore,
    )

    current = LLMRuntimeSettings()
    codex = LLMIntegrationSettingsUpdate(
        connections=[LLMConnectionUpdate(name="codex", provider="codex_cli")]
    )
    saved = RuntimeSettingsStore._update_llm(current, codex)
    assert saved.connections[0].provider == "codex_cli"
    no_model = LLMIntegrationSettingsUpdate(
        connections=[
            LLMConnectionUpdate(
                name="local", provider="ollama", base_url="http://127.0.0.1:11434"
            )
        ]
    )
    with pytest.raises(ValueError):
        RuntimeSettingsStore._update_llm(current, no_model)


def test_claude_code_answer_comes_from_structured_output():
    from investos.core.llm import ClaudeCodeFailedError, _claude_code_result

    # The shape a real `claude -p --output-format json --json-schema` call
    # returned on 2026-12-02 (fields trimmed).
    ok = '{"type": "result", "subtype": "success", "is_error": false, "result": "", "structured_output": {"ok": true}}'
    assert _claude_code_result(ok) == {"ok": True}
    declined = '{"type": "result", "subtype": "success", "is_error": false, "result": "I cannot."}'
    with pytest.raises(ClaudeCodeFailedError):
        _claude_code_result(declined)
    failed = '{"type": "result", "subtype": "error_max_structured_output_retries", "is_error": true}'
    with pytest.raises(ClaudeCodeFailedError):
        _claude_code_result(failed)


async def test_a_claude_code_connection_runs_the_cli_without_tools_or_settings(
    monkeypatch, isolated_health
):
    from pathlib import Path
    from types import SimpleNamespace

    from investos.services.runtime_settings import LLMConnection

    open_health()
    isolated_health.llm.connections = with_main(
        [LLMConnection(name="claude", provider="claude_code", private_context=True)]
    )
    seen = {}

    async def fake_run(*cmd, input=None, timeout=None, cwd=None):
        assert not list(Path(cwd).iterdir())
        seen.update(cmd=list(cmd), input=input, cwd=cwd)
        return SimpleNamespace(
            returncode=0,
            stdout=b'{"is_error": false, "structured_output": {"ok": true}}',
            stderr=b"",
        )

    monkeypatch.setattr("investos.core.llm.run_process", fake_run)
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}
    cmd = seen["cmd"]
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert cmd[cmd.index("--setting-sources") + 1] == "local"
    assert seen["input"] == b"user"
    # Never the checkout, whose hooks and MCP servers would load.
    assert "prophet-claude-code" in seen["cwd"]
    assert not Path(seen["cwd"]).exists()


def test_gemini_and_claude_code_connections_need_only_their_own_fields():
    from investos.schemas.integrations import (
        LLMConnectionUpdate,
        LLMIntegrationSettingsUpdate,
    )
    from investos.services.runtime_settings import (
        LLMRuntimeSettings,
        RuntimeSettingsStore,
    )

    saved = RuntimeSettingsStore._update_llm(
        LLMRuntimeSettings(),
        LLMIntegrationSettingsUpdate(
            connections=[
                LLMConnectionUpdate(name="claude", provider="claude_code"),
                LLMConnectionUpdate(
                    name="gemini",
                    provider="gemini",
                    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                    model="synthetic-gemini-model",
                    api_key="synthetic-key",
                ),
            ]
        ),
    )
    assert [c.provider for c in saved.connections] == ["claude_code", "gemini"]
    with pytest.raises(ValueError):
        RuntimeSettingsStore._update_llm(
            LLMRuntimeSettings(),
            LLMIntegrationSettingsUpdate(
                connections=[LLMConnectionUpdate(name="g", provider="gemini")]
            ),
        )


async def test_a_gemini_connection_is_asked_for_a_json_schema_not_a_json_object(
    monkeypatch, isolated_health
):
    """Google documents JSON-schema output for its OpenAI-compatible endpoint,
    not the object form NVIDIA uses."""
    monkeypatch.setattr(
        "investos.core.llm._gemini_output_limit", AsyncMock(return_value=None)
    )
    from investos.services.runtime_settings import LLMConnection

    open_health()
    isolated_health.llm.connections = with_main(
        [
            LLMConnection(
                name="gemini",
                provider="gemini",
                base_url="https://synthetic.test/v1beta/openai",
                model="synthetic-gemini",
                api_key="synthetic-key",
                private_context=True,
            )
        ]
    )
    sent = []

    async def capture(*, client, base_url, api_key, payload, timeout_seconds=None):
        sent.append((base_url, payload))
        return '{"ok": true}'

    monkeypatch.setattr("investos.core.llm._nvidia_chat_json_text", capture)
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    assert await call_llm_json("system", "user", schema) == {"ok": True}
    base_url, payload = sent[0]
    assert base_url == "https://synthetic.test/v1beta/openai"
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["schema"] == schema


def test_nvidia_keeps_the_json_object_form():
    from investos.core.llm import _hosted_format_provider, _structured_response_format

    assert _structured_response_format(_hosted_format_provider(), {})["type"] == (
        "json_object"
    )


FIXED_ADDRESS_SERVICES = [
    ("ollama_cloud", "https://ollama.com/v1"),
    ("zai", "https://api.z.ai/api/paas/v4"),
]


@pytest.mark.parametrize("kind,address", FIXED_ADDRESS_SERVICES)
def test_a_fixed_address_service_uses_its_documented_endpoint_and_own_key(
    kind, address
):
    from investos.schemas.integrations import (
        LLMConnectionUpdate,
        LLMIntegrationSettingsUpdate,
    )

    runtime = RuntimeSettings()
    runtime.llm.connections = [synthetic_connection()]
    cloud = LLMConnectionUpdate(
        name="backup",
        provider=kind,
        base_url="https://elsewhere.example/v1",
        model="synthetic-cloud-model",
    )
    with pytest.raises(ValueError, match="Enter an API key for the new endpoint"):
        RuntimeSettingsStore._update_llm(
            runtime.llm, LLMIntegrationSettingsUpdate(connections=[cloud])
        )
    cloud.api_key = "synthetic-cloud-key"
    saved = RuntimeSettingsStore._update_llm(
        runtime.llm, LLMIntegrationSettingsUpdate(connections=[cloud])
    )
    assert saved.connections[0].base_url == address
    assert saved.connections[0].api_key == "synthetic-cloud-key"
    assert not saved.connections[0].private_context


@pytest.mark.parametrize("kind,address", FIXED_ADDRESS_SERVICES)
@pytest.mark.parametrize("streaming", [False, True])
async def test_a_fixed_address_service_requests_and_validates_prompt_json(
    monkeypatch, isolated_health, streaming, kind, address
):
    from investos.services.runtime_settings import LLMConnection

    isolated_health.llm.allow_local_models = False
    isolated_health.llm.connections = with_main(
        [
            LLMConnection(
                name="cloud",
                provider=kind,
                base_url=address,
                model="synthetic-cloud-model",
                api_key="synthetic-cloud-key",
            )
        ],
        at=1,
    )
    sent = []

    async def answer(request):
        assert request.url == f"{address}/chat/completions"
        assert request.headers["Authorization"] == "Bearer synthetic-cloud-key"
        sent.append(json.loads(request.content))
        result = '{"ok": true}'
        if streaming:
            chunk = {
                "choices": [{"delta": {"content": result}, "finish_reason": "stop"}]
            }
            return httpx.Response(
                200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": result}, "finish_reason": "stop"}]
            },
        )

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        "investos.core.llm.httpx.AsyncClient",
        lambda **kwargs: original_client(
            transport=httpx.MockTransport(answer), **kwargs
        ),
    )
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
    }
    result = await call_llm_json(
        "system",
        "public example",
        schema,
        on_chunk=AsyncMock() if streaming else None,
        public=True,
    )
    assert result == {"ok": True}
    assert len(sent) == 1
    assert sent[0]["model"] == "synthetic-cloud-model"
    assert "response_format" not in sent[0]
    assert json.dumps(schema) in sent[0]["messages"][0]["content"]


async def test_a_service_error_uses_the_next_connection_with_the_remaining_budget(
    monkeypatch, isolated_health
):
    backup = synthetic_connection()
    isolated_health.llm.connections = with_main([backup])
    attempts = []

    async def generate(**kwargs):
        attempts.append((kwargs.get("model"), kwargs["timeout_seconds"]))
        if kwargs.get("model") == backup.model:
            return {"ok": True}
        await asyncio.sleep(0.04)
        request = httpx.Request("POST", "https://example.test")
        raise httpx.HTTPStatusError(
            "unavailable",
            request=request,
            response=httpx.Response(503, request=request),
        )

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", generate)
    assert await call_llm_json(
        "system", "user", {"type": "object"}, timeout_seconds=30
    ) == {"ok": True}
    assert len(attempts) == 2
    assert attempts[0][1] == 30
    assert attempts[1][0] == backup.model
    assert 0 < attempts[1][1] < 30


@pytest.mark.parametrize("role", ["chat", "bulk", "planning"])
@pytest.mark.parametrize("budget", [60, 39])
async def test_a_slow_model_leaves_time_for_an_observed_fallback_when_both_fit(
    role,
    budget,
    monkeypatch,
    isolated_health,
):
    from investos.core.provider_health import active_connection

    backup = synthetic_connection()
    isolated_health.llm.connections = with_main([backup])
    registry = ProviderHealthStore._read()
    for connection, seconds in ((None, 30), (backup, 10)):
        token = active_connection.set(connection)
        try:
            key, provider = ProviderHealthStore.configuration(
                "nvidia_nim", connection.model if connection else None
            )
        finally:
            active_connection.reset(token)
        registry.records[key] = ProviderHealthRecord(
            provider=provider, state="healthy", recent_latency_seconds=[seconds] * 3
        )
    ProviderHealthStore._write(registry)
    clock = 0
    attempts = []

    async def generate(**kwargs):
        nonlocal clock
        timeout = kwargs["timeout_seconds"]
        attempts.append((kwargs["model"], timeout))
        if kwargs["model"] != backup.model:
            clock += timeout
            raise TimeoutError("first route took its whole allowance")
        clock += 10
        return {"ok": True}

    async def record(*_):
        nonlocal clock
        clock += 1

    monkeypatch.setattr(
        "investos.core.llm.time", SimpleNamespace(monotonic=lambda: clock)
    )
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", generate)
    monkeypatch.setattr("investos.core.llm._record_model_call", record)

    if budget == 39:
        with pytest.raises(TimeoutError):
            await call_llm_json(
                "system", "user", {"type": "object"}, timeout_seconds=budget, role=role
            )
        assert attempts == [(settings.NVIDIA_MODEL, budget)]
    else:
        assert await call_llm_json(
            "system", "user", {"type": "object"}, timeout_seconds=budget, role=role
        ) == {"ok": True}
        assert attempts == [(settings.NVIDIA_MODEL, 49), (backup.model, 10)]


async def test_a_service_error_does_not_replay_visible_stream_output(
    monkeypatch, isolated_health
):
    isolated_health.llm.connections = with_main([synthetic_connection()])
    calls = []
    emitted = []

    async def generate(**kwargs):
        calls.append(kwargs.get("model"))
        await kwargs["on_chunk"]("first progress update")
        request = httpx.Request("POST", "https://example.test")
        raise httpx.HTTPStatusError(
            "unavailable",
            request=request,
            response=httpx.Response(503, request=request),
        )

    async def on_chunk(chunk):
        emitted.append(chunk)

    monkeypatch.setattr("investos.core.llm._call_nvidia_json_streaming", generate)
    with pytest.raises(httpx.HTTPStatusError):
        await call_llm_json("system", "user", {"type": "object"}, on_chunk=on_chunk)
    assert len(calls) == 1
    assert emitted == ["first progress update"]


async def test_tools_use_a_compatible_fallback_from_a_non_tool_main_connection(
    monkeypatch,
    isolated_health,
):
    from investos.core.llm import call_llm_tools
    from investos.services.runtime_settings import LLMConnection

    backup = synthetic_connection()
    isolated_health.llm.connections = [
        LLMConnection(name="codex", provider="codex_cli", private_context=True),
        backup,
    ]
    generate = AsyncMock(return_value={"tool_calls": []})
    monkeypatch.setattr("investos.core.llm._call_nvidia_tools", generate)
    assert await call_llm_tools("system", "user", []) == {"tool_calls": []}
    assert generate.await_count == 1
    assert generate.await_args.kwargs["model"] == backup.model


async def test_scheduler_admits_a_ready_backup_only_for_eligible_context(
    monkeypatch, isolated_health
):
    from investos.core.llm import model_route_available
    from investos.core.provider_health import probe_connection
    from investos.services.automation import AutomationCoordinator

    open_health()
    backup = synthetic_connection(private_context=False)
    isolated_health.llm.connections = with_main([backup])

    async def generate(**kwargs):
        assert kwargs["model"] == backup.model
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", generate)
    assert (await probe_connection(backup.name))["state"] == "recovering"
    assert model_route_available(role="bulk", public=True, observed=True)
    assert not model_route_available(role="bulk", observed=True)
    coordinator = AutomationCoordinator()
    assert coordinator._provider_defers("research_loop")
    backup.private_context = True
    assert not coordinator._provider_defers("research_loop")


async def test_an_ollama_connection_is_checked_against_ollama_not_nvidia(
    monkeypatch, isolated_health
):
    """An Ollama connection has no key; checked as NVIDIA it showed "waiting
    for configuration" forever and was never tested."""
    from investos.core.provider_health import connection_statuses, probe_connection
    from investos.services.runtime_settings import LLMConnection

    isolated_health.llm.allow_local_models = True
    isolated_health.llm.connections = [
        LLMConnection(
            name="local",
            provider="ollama",
            base_url="http://127.0.0.1:59999",
            model="synthetic-local",
            private_context=True,
        )
    ]
    [status] = connection_statuses()
    assert status["kind"] == "ollama"
    assert status["state"] != "waiting_for_config"

    called = []

    async def ollama(**kwargs):
        called.append(kwargs.get("model"))
        return {"ok": True}

    async def hosted(**kwargs):
        raise AssertionError("an Ollama connection must not be probed through NVIDIA")

    monkeypatch.setattr("investos.core.llm._call_ollama_json", ollama)
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", hosted)
    isolated_health.llm.allow_local_models = False
    disabled = await probe_connection("local")
    assert disabled["state"] == "waiting_for_config"
    assert disabled["configuration_issue"] == "local_models_disabled"
    assert called == []

    isolated_health.llm.allow_local_models = True
    result = await probe_connection("local")
    assert called == ["synthetic-local"]
    # A good probe reopens it; real work then confirms it (existing design).
    assert result["state"] == "recovering"
    assert result["last_probe_success_at"] is not None
    assert result["last_success_at"] is None


async def test_a_pressed_test_runs_during_cooldown_and_a_scheduled_check_waits(
    monkeypatch, isolated_health
):
    """2026-12-03: the owner rotated a key and pressed Test; nothing ran,
    because the connection's next scheduled check was minutes away."""
    from investos.core.provider_health import probe_connection

    isolated_health.llm.connections = [synthetic_connection(name="rotated")]
    calls = []

    async def answer(**kwargs):
        calls.append(kwargs.get("model"))
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", answer)
    from investos.core.provider_health import active_connection

    token = active_connection.set(isolated_health.llm.connections[0])
    try:
        key, provider = ProviderHealthStore.configuration(
            "nvidia_nim", "synthetic/rotated-model"
        )
        request = httpx.Request("POST", "https://synthetic.test")
        ProviderHealthStore.failed(
            key,
            provider,
            httpx.HTTPStatusError(
                "limited",
                request=request,
                response=httpx.Response(429, request=request),
            ),
        )
    finally:
        active_connection.reset(token)

    scheduled = await probe_connection("rotated")
    assert calls == [] and scheduled["state"] == "open"
    pressed = await probe_connection("rotated", manual=True)
    assert calls == ["synthetic/rotated-model"]
    assert pressed["state"] == "recovering"


async def test_a_health_check_gets_the_real_work_token_budget(
    monkeypatch, isolated_health
):
    """A thinking model spends its reasoning inside max_tokens; a 64-token cap
    failed every health check of a connection that answered real work
    (2026-12-03, finish_reason "length" after 2 tokens of output)."""
    from investos.core.provider_health import probe_llm_provider

    open_health()
    make_probe_due()
    sent = []

    async def capture(*, client, base_url, api_key, payload, timeout_seconds=None):
        sent.append(payload)
        return '{"ok": true}'

    monkeypatch.setattr("investos.core.llm._nvidia_chat_json_text", capture)
    await probe_llm_provider()
    # The service's own maximum, the same as real work gets.
    assert sent and sent[0]["max_tokens"] == 1_048_576


def test_a_refused_request_keeps_the_providers_own_words():
    """2026-12-07: Groq refused this network, but the card showed only HTTP 403."""
    import httpx

    from investos.core.provider_health import provider_message

    request = httpx.Request("GET", "https://api.example.test/v1/models")
    refused = httpx.Response(
        403,
        json={
            "error": {"message": "Access denied. Please check your network settings."}
        },
        request=request,
    )
    assert provider_message(refused) == {
        "kind": "provider_message",
        "message": "Access denied. Please check your network settings.",
    }
    echoed = httpx.Response(
        401,
        json=[
            {
                "error": {
                    "message": "Incorrect API key provided: gsk_abcdefghijklmnopqrstuvwxyz0123"
                }
            }
        ],
        request=request,
    )
    assert "gsk_" not in provider_message(echoed)["message"]
    assert provider_message(httpx.Response(502, text="", request=request)) is None


async def test_an_open_connection_is_tried_by_the_next_real_request(monkeypatch):
    """Half-open (#631): when the wait ends, real work is the trial; no
    separate check request is sent."""
    open_health()
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    with pytest.raises(LLMProviderCooldownError):
        await call_llm_json("system", "user", {"type": "object"})
    request.assert_not_awaited()

    make_probe_due()
    assert ProviderHealthStore.public_status()["state"] == "recovering"
    assert ProviderHealthStore.public_status()["trial_due"] is True
    assert await call_llm_json("system", "real work", {"type": "object"}) == {
        "ok": True
    }
    assert [call.kwargs["user_prompt"] for call in request.await_args_list] == [
        "real work"
    ]
    record = ProviderHealthStore.read()
    assert record.state == "healthy"
    assert record.last_probe_success_at is None


async def test_a_failed_trial_closes_again_with_a_longer_wait(monkeypatch):
    open_health()
    make_probe_due()
    request = AsyncMock(side_effect=httpx.ReadTimeout("synthetic"))
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    with pytest.raises(httpx.ReadTimeout):
        await call_llm_json("system", "real work", {"type": "object"})
    record = ProviderHealthStore.read()
    assert record.state == "open"
    assert record.failure_count == 2
    assert (record.next_probe_at - datetime.now(UTC)).total_seconds() > 100


async def test_only_one_real_request_is_the_trial(monkeypatch):
    open_health()
    make_probe_due()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def request(**kwargs):
        entered.set()
        await release.wait()
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    trial = asyncio.create_task(call_llm_json("system", "first", {"type": "object"}))
    await asyncio.wait_for(entered.wait(), timeout=2)
    with pytest.raises(LLMProviderCooldownError):
        await call_llm_json("system", "second", {"type": "object"})
    release.set()
    assert await trial == {"ok": True}
    assert ProviderHealthStore.read().state == "healthy"


@pytest.mark.parametrize("status", [401, 402, 403])
async def test_a_refusal_that_needs_a_person_waits_for_test(monkeypatch, status):
    key, provider = ProviderHealthStore.configuration()
    ProviderHealthStore.failed(
        key,
        provider,
        httpx.HTTPStatusError(
            "refused",
            request=httpx.Request("POST", "https://example.test"),
            response=httpx.Response(
                status, request=httpx.Request("POST", "https://example.test")
            ),
        ),
    )
    record = ProviderHealthStore.read()
    assert record.next_probe_at is None
    assert ProviderHealthStore.public_status()["state"] == "open"
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    with pytest.raises(LLMProviderCooldownError):
        await call_llm_json("system", "real work", {"type": "object"})
    assert (await probe_llm_provider())["state"] == "open"
    request.assert_not_awaited()

    # Pressing Test checks it.
    assert (await probe_llm_provider(manual=True))["state"] == "recovering"
    request.assert_awaited_once()


# Testing a connection sends the document reader's real request (see
# test_connection_check.py for how that request is chosen).
CHECK_DOCUMENT = "Revenue rose on data-centre demand. " * 400


async def test_a_passed_check_that_read_a_document_is_recorded_as_real_work(
    monkeypatch,
):
    request = {
        "role": "bulk",
        "public": True,
        "system_prompt": "reader system prompt",
        "user_prompt": "Evidence text:\n" + CHECK_DOCUMENT,
        "schema": {"type": "object"},
        "timeout_seconds": 300,
    }

    async def real_request():
        return request

    sent = []

    async def answer(**kwargs):
        from investos.core.llm import _judged_by_progress

        sent.append({**kwargs, "by_progress": _judged_by_progress(300)})
        return {"primary_subject": "Example Co."}

    monkeypatch.setattr(
        provider_health_module, "_connection_check_request", real_request
    )
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", answer)
    status = await probe_llm_provider(manual=True)

    assert status["state"] == "recovering"
    assert status["last_probe_kind"] == "real_work"
    assert sent[0]["user_prompt"] == request["user_prompt"]
    assert sent[0]["timeout_seconds"] == 300
    assert sent[0]["by_progress"]  # timed as the real work is


async def test_without_a_stored_document_the_check_says_only_reachable(monkeypatch):
    async def nothing():
        return None

    timed_by_progress = []

    async def answer(**kwargs):
        from investos.core.llm import _judged_by_progress

        timed_by_progress.append(_judged_by_progress(300))
        return {"ok": True}

    monkeypatch.setattr(provider_health_module, "_connection_check_request", nothing)
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", answer)
    status = await probe_llm_provider(manual=True)

    assert status["state"] == "recovering"
    assert status["last_probe_kind"] == "reachability"
    assert ProviderHealthStore.read().last_probe_kind == "reachability"
    assert timed_by_progress == [False]


def test_a_stale_retry_time_is_not_shown_for_a_refusal_that_needs_a_person():
    """A record written before the rule kept its timer; it is not shown."""
    key, provider = ProviderHealthStore.configuration()
    ProviderHealthStore.failed(
        key,
        provider,
        httpx.HTTPStatusError(
            "refused",
            request=httpx.Request("POST", "https://example.test"),
            response=httpx.Response(
                403, request=httpx.Request("POST", "https://example.test")
            ),
        ),
    )
    make_probe_due()  # a stored time, as an older record had
    assert ProviderHealthStore.read().next_probe_at is not None
    status = ProviderHealthStore.public_status()
    assert status["state"] == "open" and status["next_probe_at"] is None


def zai_refusal(code: str, message: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.z.ai/api/paas/v4/chat/completions")
    response = httpx.Response(
        429, json={"error": {"code": code, "message": message}}, request=request
    )
    return httpx.HTTPStatusError("synthetic", request=request, response=response)


def test_a_refusal_only_a_person_can_fix_waits_for_them_even_under_http_429():
    key, provider = ProviderHealthStore.configuration()
    no_balance = zai_refusal(
        "1113", "Insufficient balance or no resource package. Please recharge."
    )
    assert not retryable_provider_failure(no_balance)
    ProviderHealthStore.failed(key, provider, no_balance)
    record = ProviderHealthStore.read()
    assert record.failure_code == "provider_refused"
    assert record.next_probe_at is None
    assert record.failure_detail["message"].startswith("Insufficient balance")


def test_an_overloaded_service_still_retries_on_its_own():
    key, provider = ProviderHealthStore.configuration()
    overloaded = zai_refusal(
        "1305", "The service may be temporarily overloaded, please try again later"
    )
    assert retryable_provider_failure(overloaded)
    ProviderHealthStore.failed(key, provider, overloaded)
    record = ProviderHealthStore.read()
    assert record.failure_code == "http_429"
    assert record.next_probe_at is not None


def test_a_provider_code_counts_only_for_the_provider_that_defined_it():
    request = httpx.Request("POST", "https://example.test/v1/chat/completions")
    response = httpx.Response(429, json={"error": {"code": "1113"}}, request=request)
    other = httpx.HTTPStatusError("synthetic", request=request, response=response)
    assert retryable_provider_failure(other)


# Seven of fifty answered, in 55 s; the rest ran out of time at 120 s. Measured
# on two connections on 2026-12-08.
MOSTLY_TIMEOUTS = [(55.0, True)] * 7 + [(120.0, False)] * 43


def test_timeouts_count_when_judging_how_long_a_connection_takes():
    # Counting only answers, this looks like a 55-second connection.
    assert finish_probability(MOSTLY_TIMEOUTS, 240) == pytest.approx(7 / 50)
    assert typical_seconds(MOSTLY_TIMEOUTS) is None
    # With no timeouts the estimate is the plain share of answers.
    answers = [(float(n), True) for n in range(1, 21)]
    assert finish_probability(answers, 10) == pytest.approx(10 / 20)
    assert typical_seconds(answers) == 10
    # A timeout at 30 s says nothing about whether a 20-second limit is met.
    censored = [(10.0, True)] * 10 + [(30.0, False)] * 10
    assert finish_probability(censored, 20) == pytest.approx(0.5)
    assert finish_probability(answers[: LATENCY_MIN_SAMPLES - 1], 10) is None


def seed_attempts(attempts, connection=None):
    from investos.core.provider_health import active_connection

    token = active_connection.set(connection)
    try:
        key, provider = ProviderHealthStore.configuration(
            "nvidia_nim", connection.model if connection else None
        )
    finally:
        active_connection.reset(token)
    registry = ProviderHealthStore._read()
    record = registry.records.setdefault(key, ProviderHealthRecord(provider=provider))
    record.state = "healthy"
    record.recent_attempts = list(attempts)
    ProviderHealthStore._write(registry)
    return key


async def test_a_timed_out_call_is_kept_among_the_connections_attempts(monkeypatch):
    async def generate(**_):
        raise TimeoutError("ran out of time")

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", generate)
    with pytest.raises(TimeoutError):
        await call_llm_json("system", "user", {"type": "object"}, timeout_seconds=5)
    attempts = ProviderHealthStore.read().recent_attempts
    assert len(attempts) == 1 and attempts[0][1] is False


async def test_a_short_limit_call_is_not_sent_where_calls_mostly_time_out(monkeypatch):
    # One answer in twenty: never judged before, because judging waited for
    # twenty answers.
    seed_attempts([(10.0, True)] + [(30.0, False)] * 19)
    request = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    with pytest.raises(BudgetBelowObservedLatency, match="only 5% of the time"):
        await call_llm_json("system", "user", {"type": "object"}, timeout_seconds=20)
    request.assert_not_awaited()


async def test_a_connection_that_mostly_times_out_is_tried_after_one_that_answers(
    monkeypatch, isolated_health
):
    from investos.core.llm import chosen_route

    backup = synthetic_connection()
    isolated_health.llm.connections = with_main([backup])
    seed_attempts(MOSTLY_TIMEOUTS)
    tried = []

    async def generate(**kwargs):
        tried.append(kwargs["model"])
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", generate)
    main_model = settings.NVIDIA_MODEL
    await call_llm_json("system", "user", {"type": "object"}, timeout_seconds=100)
    assert tried == [backup.model]

    # The model chosen in Chat keeps its place, however slow.
    tried.clear()
    token = chosen_route.set("connection-0")
    try:
        await call_llm_json("system", "user", {"type": "object"}, timeout_seconds=100)
    finally:
        chosen_route.reset(token)
    assert tried == [main_model]

    # Moved, not removed: when the one that answers fails, it is still tried.
    tried.clear()

    async def backup_fails(**kwargs):
        tried.append(kwargs["model"])
        if kwargs["model"] == backup.model:
            request = httpx.Request("POST", "https://backup.example.test")
            raise httpx.HTTPStatusError(
                "unavailable",
                request=request,
                response=httpx.Response(503, request=request),
            )
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", backup_fails)
    await call_llm_json("system", "user", {"type": "object"}, timeout_seconds=100)
    assert tried == [backup.model, main_model]


def test_waiting_reason_describes_the_situation_it_is_in():
    from datetime import UTC, datetime, timedelta

    from investos.core.provider_health import ProviderHealthRecord, ProviderHealthStore

    now = datetime(2026, 12, 9, 8, 31, tzinfo=UTC)

    def reason(**fields):
        record = ProviderHealthRecord(provider="ollama", state="open", **fields)
        return ProviderHealthStore.waiting_reason(record, now=now)

    in_flight = reason(
        failure_code="provider_timeout",
        next_probe_at=now - timedelta(minutes=2),
        lease_until=now + timedelta(minutes=1),
    )
    assert "a trial request to it is in progress" in in_flight
    assert "08:29" not in in_flight

    later = reason(failure_code="http_429", next_probe_at=now + timedelta(minutes=5))
    assert later.endswith("the next request after 08:36:00 UTC is its trial.")

    due = reason(failure_code="http_503", next_probe_at=now - timedelta(seconds=5))
    assert due.endswith("its next request is its trial.")

    refused = reason(failure_code="http_403", next_probe_at=now + timedelta(hours=1))
    assert "not retried on its own" in refused and "Test in Settings" in refused
    for text in (in_flight, later, due, refused):
        assert "health probe" not in text and "Error" not in text


@pytest.mark.parametrize(
    ("address", "body"),
    [
        # llama-server b12977's refusal type for a prompt over its window.
        (
            "https://first.example.test/v1",
            {
                "error": {
                    "code": 400,
                    "type": "exceed_context_size_error",
                    "message": "request (140000 tokens) exceeds the available context size (131072 tokens)",
                }
            },
        ),
        # Z.ai documents code 1261, "Prompt too long".
        (
            "https://api.z.ai/api/paas/v4",
            {"error": {"code": "1261", "message": "Prompt too long"}},
        ),
    ],
)
async def test_a_prompt_too_long_for_a_connection_goes_to_the_next_and_leaves_it_healthy(
    monkeypatch, isolated_health, address, body
):
    from investos.core.provider_health import active_connection, hosted_runtime
    from investos.services.runtime_settings import RuntimeSettingsStore

    isolated_health.llm.connections = with_main([synthetic_connection("first")], at=1)
    seen = []

    async def request(**kwargs):
        url = hosted_runtime(RuntimeSettingsStore.load().llm).hosted_base_url
        seen.append(url)
        if url == "https://first.example.test/v1":
            refusal = httpx.Request("POST", f"{address}/chat/completions")
            raise httpx.HTTPStatusError(
                "400",
                request=refusal,
                response=httpx.Response(400, json=body, request=refusal),
            )
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    assert await call_llm_json("system", "user", {"type": "object"}) == {"ok": True}
    assert seen[0] == "https://first.example.test/v1" and len(seen) == 2

    token = active_connection.set(isolated_health.llm.connections[0])
    try:
        assert ProviderHealthStore.read(None, "synthetic/first-model").state != "open"
    finally:
        active_connection.reset(token)


async def test_another_bad_request_still_stops_at_the_connection(
    monkeypatch, isolated_health
):
    isolated_health.llm.connections = with_main([synthetic_connection("first")], at=1)
    calls = []

    async def request(**kwargs):
        calls.append(1)
        refusal = httpx.Request(
            "POST", "https://first.example.test/v1/chat/completions"
        )
        raise httpx.HTTPStatusError(
            "400",
            request=refusal,
            response=httpx.Response(
                400, json={"error": {"message": "bad schema"}}, request=refusal
            ),
        )

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", request)
    with pytest.raises(httpx.HTTPStatusError):
        await call_llm_json("system", "user", {"type": "object"})
    assert len(calls) == 1


def test_a_cooling_connection_is_named_by_its_model_not_the_shared_adapter():
    record = provider_health_module.ProviderHealthRecord(
        provider="nvidia_nim",
        state="open",
        failure_code="http_429",
        next_probe_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    store = provider_health_module.ProviderHealthStore
    # Outside a connection's call there is only the adapter to name.
    assert store.waiting_reason(record).startswith("nvidia_nim is not taking work")
    connection = SimpleNamespace(provider="openai_compatible", model="example-flash")
    token = provider_health_module.active_connection.set(connection)
    try:
        assert store.waiting_reason(record).startswith(
            "example-flash is not taking work (http_429)"
        )
    finally:
        provider_health_module.active_connection.reset(token)
