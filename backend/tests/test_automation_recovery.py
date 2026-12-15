import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from apscheduler.schedulers.base import STATE_RUNNING

from investos.config import settings
from investos.core.provider_health import LLMProviderCooldownError, ProviderHealthStore
from investos.services.automation import AutomationCoordinator, JobTelemetry
from investos.services.pattern_discovery import PatternDiscoveryService
from tests.model_settings import fake_model_health
from tests.test_pattern_discovery import _registry, _result


@pytest.fixture
def coordinator(monkeypatch):
    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    value = AutomationCoordinator()
    monkeypatch.setattr(value.scheduler, "state", STATE_RUNNING)
    monkeypatch.setattr(value, "_log_job_action", Mock())
    return value


@pytest.mark.parametrize(
    "name", sorted(AutomationCoordinator.LLM_DEPENDENT_JOBS | {"future_research"})
)
def test_recovery_covers_every_declared_model_dependency(
    coordinator, monkeypatch, name
):
    monkeypatch.setattr(
        coordinator,
        "LLM_DEPENDENT_JOBS",
        coordinator.LLM_DEPENDENT_JOBS | {"future_research"},
    )
    coordinator.telemetry[name] = JobTelemetry(name, 21600, last_status="deferred")
    future = datetime.now(UTC) + timedelta(hours=6)
    monkeypatch.setattr(
        coordinator.scheduler, "get_job", lambda _: Mock(next_run_time=future)
    )
    modified = Mock()
    monkeypatch.setattr(coordinator.scheduler, "modify_job", modified)
    coordinator.signal_ready_work("provider_recovered")
    modified.assert_called_once()
    assert modified.call_args.args == (name,)
    assert modified.call_args.kwargs["next_run_time"] < future - timedelta(hours=5)
    assert coordinator.telemetry[name].last_status == "deferred"


@pytest.mark.parametrize(
    "status", ["ok", "idle", "error", "cancelled", "waiting_for_config"]
)
def test_recovery_does_not_repeat_non_deferred_model_work(
    coordinator, monkeypatch, status
):
    for name in coordinator.LLM_DEPENDENT_JOBS:
        coordinator.telemetry[name] = JobTelemetry(name, 3600, last_status=status)
    expedite = Mock()
    monkeypatch.setattr(coordinator, "_expedite_pending_job", expedite)
    coordinator.signal_ready_work("provider_recovered")
    expedite.assert_not_called()
    assert not coordinator._pending_signals


def test_recovery_retains_spacing_pause_and_shutdown(coordinator, monkeypatch):
    now = datetime.now(UTC)
    name = "agent_reflection"
    coordinator.telemetry[name] = JobTelemetry(name, 900, last_status="deferred")
    coordinator._last_model_attempt_at[name] = now
    monkeypatch.setattr(
        coordinator.scheduler,
        "get_job",
        lambda _: Mock(next_run_time=now + timedelta(hours=1)),
    )
    modified = Mock()
    monkeypatch.setattr(coordinator.scheduler, "modify_job", modified)
    coordinator.signal_ready_work("provider_recovered")
    assert modified.call_args.kwargs["next_run_time"] == now + timedelta(minutes=15)
    coordinator._pending_signals.clear()
    modified.reset_mock()
    coordinator.telemetry[name].enabled = False
    coordinator.signal_ready_work("provider_recovered")
    modified.assert_not_called()
    coordinator.telemetry[name].enabled = True
    coordinator._shutting_down = True
    coordinator.signal_ready_work("provider_recovered")
    modified.assert_not_called()


async def test_active_recovery_does_not_replay_completed_work_or_drop_new_evidence(
    coordinator, monkeypatch
):
    name = "agent_reflection"
    coordinator.telemetry[name] = JobTelemetry(name, 900, last_status="deferred")
    fake_model_health(monkeypatch, {"state": "healthy"})
    monkeypatch.setattr(
        coordinator.scheduler,
        "get_job",
        lambda _: Mock(next_run_time=datetime.now(UTC) + timedelta(hours=1)),
    )
    modified = Mock()
    monkeypatch.setattr(coordinator.scheduler, "modify_job", modified)

    async def worker():
        coordinator.signal_ready_work("provider_recovered")
        coordinator.telemetry[name].last_status = "ok"

    await coordinator._dispatch_job(name, worker, trigger="interval")
    modified.assert_not_called()
    assert name not in coordinator._pending_signals

    async def worker_with_new_evidence():
        coordinator.telemetry[name].last_status = "deferred"
        coordinator.signal_ready_work("provider_recovered")
        coordinator.signal_ready_work("evidence_ready")
        coordinator.telemetry[name].last_status = "ok"

    await coordinator._dispatch_job(name, worker_with_new_evidence, trigger="interval")
    assert coordinator._pending_signals[name] == "evidence_ready"
    assert name in [call.args[0] for call in modified.call_args_list]


async def test_real_scheduler_resumes_pattern_work_and_rechecks_provider(monkeypatch):
    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    value = AutomationCoordinator()
    monkeypatch.setattr(value, "_log_job_action", Mock())
    health = {"state": "open"}
    fake_model_health(monkeypatch, health)
    service = PatternDiscoveryService(None)
    for method, result in {
        "_tracked_universe": {"MEMA": {"ticker": "MEMA"}, "MEMB": {"ticker": "MEMB"}},
        "_recent_evidence_registry": _registry(),
        "_historical_episodes": [{"id": "episode-one"}],
        "_current_regime": None,
        "_find_duplicate": None,
    }.items():
        monkeypatch.setattr(service, method, AsyncMock(return_value=result))
    monkeypatch.setattr(
        "investos.services.pattern_discovery.PortfolioPeerContextService.peer_exposures",
        AsyncMock(return_value=[]),
    )
    model = AsyncMock(return_value=_result(evidence_refs=["signal:1", "signal:2"]))
    monkeypatch.setattr("investos.services.pattern_discovery.call_llm_json", model)
    completed = asyncio.Event()
    results = []

    async def worker():
        results.append(await service.discover(apply=False))
        value.telemetry["pattern_discovery"].last_status = "ok"
        completed.set()

    value._register_job("pattern_discovery", worker, 21600, True)
    value.telemetry["provider_health_probe"] = JobTelemetry(
        "provider_health_probe", 30, last_status="ok"
    )
    value.scheduler.start()
    try:
        await value._dispatch_job("pattern_discovery", worker, trigger="startup")
        model.assert_not_awaited()
        assert value.telemetry["pattern_discovery"].last_status == "deferred"
        health["state"] = "healthy"
        # A substantive retry already recovered before the probe could observe
        # the outage. Readiness must still wake the retained deferred work.
        await value._run_provider_health_probe()
        await asyncio.wait_for(completed.wait(), 5)
        model.assert_awaited_once()
        assert results[0]["detail"] == "validated_pattern_preview"
        assert results[0]["hypothesis"]["falsifier"]
        assert results[0]["hypothesis"]["next_test"]
        assert (
            value.telemetry["pattern_discovery"].last_trigger
            == "signal:provider_recovered"
        )
        await value._run_provider_health_probe()
        assert "pattern_discovery" not in value._pending_signals
    finally:
        await value.shutdown()


@pytest.mark.parametrize("provider_deferred", [False, True])
async def test_healthy_probe_only_reconciles_actual_provider_deferral(
    coordinator, monkeypatch, provider_deferred
):
    coordinator.telemetry["provider_health_probe"] = JobTelemetry(
        "provider_health_probe", 30, last_status="ok"
    )
    coordinator.telemetry["pattern_discovery"] = JobTelemetry(
        "pattern_discovery", 21600, last_status="deferred"
    )
    coordinator.telemetry["pattern_discovery"].provider_deferred = provider_deferred
    fake_model_health(monkeypatch, {"state": "healthy"})
    signal = Mock()
    monkeypatch.setattr(coordinator, "signal_ready_work", signal)
    await coordinator._run_provider_health_probe()
    if provider_deferred:
        signal.assert_called_once_with("provider_recovered")
    else:
        signal.assert_not_called()


async def test_provider_marker_survives_hold_and_clears_only_on_admission(
    coordinator, monkeypatch
):
    name = "pattern_discovery"
    coordinator.telemetry[name] = JobTelemetry(name, 21600)
    health = {"state": "open"}
    fake_model_health(monkeypatch, health)
    worker = AsyncMock()
    await coordinator._dispatch_job(name, worker, trigger="interval")
    assert coordinator.telemetry[name].provider_deferred
    health.update(
        state="recovering",
        lease_until=(datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
    )
    await coordinator._dispatch_job(name, worker, trigger="interval")
    worker.assert_not_awaited()
    assert coordinator.telemetry[name].provider_deferred
    health["state"] = "healthy"
    await coordinator._dispatch_job(name, worker, trigger="interval")
    worker.assert_awaited_once()
    assert not coordinator.telemetry[name].provider_deferred
    coordinator._record_job_failure(
        job_name=name,
        error=LLMProviderCooldownError("Synthetic hold"),
        summary="Deferred",
    )
    assert coordinator.telemetry[name].provider_deferred
    coordinator._record_job_failure(
        job_name=name, error=ValueError("Synthetic input error"), summary="Input error"
    )
    assert not coordinator.telemetry[name].provider_deferred


def test_a_full_model_queue_is_waiting_not_a_failure(coordinator):
    """Every job: a queue timeout, even wrapped, is shown as waiting for the
    provider, not as the job failing."""
    from investos.core.provider_health import LocalAdmissionTimeout

    name = "relation_review"
    coordinator.telemetry[name] = JobTelemetry(name, 1800)
    try:
        try:
            raise LocalAdmissionTimeout("Synthetic queue timeout")
        except LocalAdmissionTimeout as inner:
            raise RuntimeError("Synthetic wrapper") from inner
    except RuntimeError as wrapped:
        coordinator._record_job_failure(
            job_name=name, error=wrapped, summary="Synthetic"
        )
    assert coordinator.telemetry[name].last_status == "deferred"
    assert coordinator.telemetry[name].provider_deferred
    coordinator._record_job_failure(
        job_name=name, error=TimeoutError("Synthetic fetch timeout"), summary="x"
    )
    assert coordinator.telemetry[name].last_status == "error"


def test_a_failure_without_a_message_still_says_what_failed(coordinator, caplog):
    """A bare TimeoutError has an empty message. The job must still record its
    type, and log the traceback, rather than fail with an empty reason."""
    import logging

    from investos.core.provider_health import describe_failure

    assert describe_failure(TimeoutError()) == "TimeoutError"
    try:
        try:
            raise TimeoutError("synthetic slow call")
        except TimeoutError as inner:
            raise RuntimeError() from inner
    except RuntimeError as wrapped:
        assert describe_failure(wrapped) == (
            "RuntimeError (caused by TimeoutError: synthetic slow call)"
        )
    name = "pattern_discovery"
    coordinator.telemetry[name] = JobTelemetry(name, 21600)
    with caplog.at_level(logging.WARNING, logger="investos.services.automation"):
        try:
            raise ValueError()
        except ValueError as error:
            coordinator._record_job_failure(
                job_name=name, error=error, summary="Synthetic"
            )
    assert coordinator.telemetry[name].detail == "ValueError"
    assert any(r.exc_info and r.exc_info[0] is ValueError for r in caplog.records)


def _assessment_result(taken, answered, deferred):
    return {
        "scanned": 500,
        "due": taken,
        "proposed": answered,
        "applied": 0,
        "failed": 0,
        "provider_deferred": deferred,
    }


def _backfill_result(taken, answered, _deferred):
    return {
        "model_calls": taken,
        "errors": taken - answered,
        "metrics_created": 0,
        "setup_created": 0,
    }


BACKLOG_JOBS = [
    (
        "source_claim_assessment",
        "investos.services.automation.SourceService.assess_due_source_claims",
        "SOURCE_CLAIM_ASSESSMENT_BATCH_SIZE",
        "source_claims_due",
        _assessment_result,
    ),
    (
        "market_setup_assessment",
        "investos.services.automation.MarketSetupSignalService.assess_due_signals",
        "MARKET_SETUP_ASSESSMENT_BATCH_SIZE",
        "market_setups_due",
        _assessment_result,
    ),
    (
        "investment_object_backfill",
        "investos.services.automation.InvestmentObjectBackfillService.run",
        "INVESTMENT_OBJECT_BACKFILL_BATCH_SIZE",
        "older_documents_remaining",
        _backfill_result,
    ),
]


@pytest.mark.parametrize(
    ("taken", "answered", "deferred", "runs_again"),
    [
        (20, 20, False, True),  # a full batch answered: more is due
        (20, 0, False, False),  # nothing answered: wait for the interval
        (7, 7, False, False),  # the last of the due work
        (20, 3, True, False),  # model deferral: recovery wakes it instead
    ],
)
@pytest.mark.parametrize(
    ("job", "service_call", "batch_setting", "signal_name", "result_for"),
    BACKLOG_JOBS,
    ids=[item[0] for item in BACKLOG_JOBS],
)
@pytest.mark.asyncio
async def test_model_backlogs_run_again_while_work_is_due(
    coordinator,
    monkeypatch,
    job,
    service_call,
    batch_setting,
    signal_name,
    result_for,
    taken,
    answered,
    deferred,
    runs_again,
):
    if deferred and job == "investment_object_backfill":
        pytest.skip("the backfill reports model failures as errors")

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    monkeypatch.setattr(settings, batch_setting, 20)
    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", lambda: Session()
    )
    monkeypatch.setattr(
        service_call, AsyncMock(return_value=result_for(taken, answered, deferred))
    )
    coordinator.telemetry[job] = JobTelemetry(job, 21600)
    signal = Mock()
    monkeypatch.setattr(coordinator, "signal_ready_work", signal)

    await getattr(coordinator, f"_run_{job}")()

    if runs_again:
        signal.assert_called_once_with(signal_name)
    else:
        signal.assert_not_called()
    assert AutomationCoordinator.SIGNAL_JOBS[signal_name] == (job,)
