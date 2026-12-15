from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from investos.config import settings
from investos.services.agent import AgentService
from investos.services.agent_action_log import AgentActionLogService
from investos.services.automation import AutomationCoordinator, JobTelemetry
from investos.services.research import ResearchRunResult
from investos.services.runtime_settings import RuntimeSettingsStore


async def test_occupied_discovery_lease_wakes_only_its_pending_run_and_obeys_pause(
    monkeypatch,
):
    from apscheduler.schedulers.base import STATE_RUNNING

    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    coordinator = AutomationCoordinator()
    monkeypatch.setattr(coordinator.scheduler, "state", STATE_RUNNING)
    coordinator.scheduler.add_job = Mock()
    coordinator.telemetry["opportunity_discovery"] = JobTelemetry(
        "opportunity_discovery", 21600
    )
    monkeypatch.setattr(coordinator, "_log_job_action", Mock())
    monkeypatch.setattr(coordinator, "_provider_defers", lambda _: False)
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", lambda: session
    )
    runtime = SimpleNamespace(opportunity_discovery=SimpleNamespace(enabled=True))
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)
    run_id = uuid4()
    retry_at = datetime.now(UTC) + timedelta(minutes=5)
    result = {
        "id": run_id,
        "status": "busy",
        "retry_at": retry_at,
        "detail": "another_discovery_run_is_active",
    }
    work = AsyncMock(return_value=result)
    monkeypatch.setattr(
        "investos.services.automation.OpportunityDiscoveryService.run_discovery", work
    )
    await coordinator._run_opportunity_discovery()
    assert coordinator.telemetry["opportunity_discovery"].last_status == "busy"
    scheduled = coordinator.scheduler.add_job.call_args
    assert scheduled.kwargs["run_date"] == retry_at
    assert scheduled.kwargs["replace_existing"] is True
    resume = scheduled.args[0]
    runtime.opportunity_discovery.enabled = False
    await resume()
    assert work.await_count == 1
    runtime.opportunity_discovery.enabled = True
    monkeypatch.setattr(coordinator, "_provider_defers", lambda _: True)
    await resume()
    assert work.await_count == 1
    monkeypatch.setattr(coordinator, "_provider_defers", lambda _: False)
    result["status"] = "completed"
    await coordinator._run_opportunity_discovery()
    assert work.await_count == 2
    assert work.call_args.kwargs["resume_run_id"] == run_id


def test_activity_focus_filters_routine_success_before_the_feed_limit(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(
        AgentActionLogService,
        "_log_path",
        staticmethod(lambda: tmp_path / "actions.jsonl"),
    )
    for source, action, status in [
        ("research", "research_attempt", "ok"),
        ("automation", "research_loop", "deferred"),
        ("automation", "market_data_refresh", "error"),
        *[("automation", "market_data_refresh", "ok")] * 12,
        ("automation", "risk_refresh", "ok"),
    ]:
        AgentActionLogService.append(
            source=source, action_type=action, status=status, summary=action
        )
    visible = AgentActionLogService.recent(limit=3, include_routine=False)
    assert [item["status"] for item in visible] == ["error", "deferred", "ok"]
    assert [item["action_type"] for item in visible] == [
        "market_data_refresh",
        "research_loop",
        "research_attempt",
    ]
    full = AgentActionLogService.recent(limit=2)
    assert [item["action_type"] for item in full] == [
        "risk_refresh",
        "market_data_refresh",
    ]


@pytest.mark.parametrize(
    "result_status,expected",
    [("ok", "ok"), ("partial", "warning"), ("busy", "warning"), ("error", "error")],
)
async def test_mailbox_automation_preserves_incomplete_status(
    monkeypatch, result_status, expected
):
    from investos.services.mailbox import GmailMailboxService
    from investos.services.runtime_settings import RuntimeSettingsStore

    coordinator = AutomationCoordinator()
    coordinator.telemetry["gmail_sync"] = JobTelemetry(
        name="gmail_sync", interval_seconds=86400, enabled=True
    )
    coordinator._log_job_action = Mock()
    monkeypatch.setattr(
        RuntimeSettingsStore,
        "load",
        lambda: SimpleNamespace(gmail=SimpleNamespace(enabled=True, fetch_limit=25)),
    )
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", lambda: session
    )
    monkeypatch.setattr(
        GmailMailboxService,
        "sync_recent_messages",
        AsyncMock(return_value={"status": result_status, "detail": "synthetic result"}),
    )
    monkeypatch.setattr(
        GmailMailboxService,
        "classify_held_for_attention",
        AsyncMock(return_value={"taken": 0, "answered": 0, "deferred": False}),
    )
    await coordinator._run_gmail_sync()
    assert coordinator.telemetry["gmail_sync"].last_status == expected


def test_agent_result_error_is_not_reported_as_successful_automation():
    assert (
        AutomationCoordinator._result_telemetry_status(
            {"status": "error", "detail": "LLM strategy failed: ReadTimeout"}
        )
        == "error"
    )


def test_unknown_success_result_defaults_to_ok():
    assert (
        AutomationCoordinator._result_telemetry_status(
            {"status": "completed", "detail": "Finished"}
        )
        == "ok"
    )


async def test_deferred_opportunity_run_is_woken_on_recovery_but_completed_run_is_not(
    monkeypatch,
):
    from apscheduler.schedulers.base import STATE_RUNNING

    from investos.config import settings

    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    coordinator = AutomationCoordinator()
    monkeypatch.setattr(coordinator.scheduler, "state", STATE_RUNNING)
    coordinator.telemetry["opportunity_discovery"] = JobTelemetry(
        "opportunity_discovery", 3600, enabled=True
    )
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", lambda: session
    )
    result = {
        "status": "deferred",
        "inspected_count": 1,
        "universe_size": 2,
        "detail": "Synthetic provider cooldown",
    }
    monkeypatch.setattr(
        "investos.services.automation.OpportunityDiscoveryService.run_discovery",
        AsyncMock(return_value=result),
    )
    monkeypatch.setattr(coordinator, "_log_job_action", Mock())
    expedite = Mock()
    monkeypatch.setattr(coordinator, "_expedite_pending_job", expedite)
    await coordinator._run_opportunity_discovery()
    assert coordinator.telemetry["opportunity_discovery"].last_status == "deferred"
    coordinator.signal_ready_work("provider_recovered")
    expedite.assert_called_once_with("opportunity_discovery")
    coordinator._pending_signals.clear()
    expedite.reset_mock()
    result["status"] = "completed"
    await coordinator._run_opportunity_discovery()
    coordinator.signal_ready_work("provider_recovered")
    expedite.assert_not_called()


def test_internal_automation_state_does_not_displace_visible_activity(
    monkeypatch, tmp_path
):
    log_path = tmp_path / "agent-actions.jsonl"
    monkeypatch.setattr(
        AgentActionLogService,
        "_log_path",
        staticmethod(lambda: log_path),
    )
    AgentActionLogService.append(
        source="automation",
        action_type="research_loop",
        status="ok",
        summary="Material evidence was added.",
    )
    for index in range(5):
        AgentActionLogService.append(
            source="automation",
            action_type="strategist_cycle",
            status="idle",
            summary=f"No-op checkpoint {index}",
            metadata={"internal_state": True},
        )

    visible = AgentActionLogService.recent(limit=2)
    all_entries = AgentActionLogService.recent(limit=10, include_internal=True)

    assert [entry["summary"] for entry in visible] == ["Material evidence was added."]
    assert len(all_entries) == 6


def test_strategist_fingerprint_reads_hidden_checkpoint(monkeypatch, tmp_path):
    log_path = tmp_path / "agent-actions.jsonl"
    monkeypatch.setattr(
        AgentActionLogService,
        "_log_path",
        staticmethod(lambda: log_path),
    )
    AgentActionLogService.append(
        source="automation",
        action_type="strategist_cycle",
        status="idle",
        summary="Unchanged operating state.",
        metadata={
            "internal_state": True,
            "decision_fingerprint": "packet-123",
        },
    )

    assert AgentActionLogService.has_recent_fingerprint(
        "packet-123",
        action_type="strategist_cycle",
        within_seconds=60,
    )
    assert AgentActionLogService.recent(limit=5) == []


def test_strategist_planning_signal_is_not_triggered_by_inventory_alone():
    quiet_packet = {
        "review_queue": [],
        "priority_monitor": [],
        "recent_research_ids": [],
        "recent_lessons": [],
        "active_themes": ["AI infrastructure"],
        "tracked_tickers": ["MEMA"],
    }
    pressured_packet = {
        **quiet_packet,
        "review_queue": [{"item_type": "position", "priority_score": 82.0}],
    }

    assert not AgentService._has_strategic_planning_signal(quiet_packet)
    assert AgentService._has_strategic_planning_signal(pressured_packet)
    assert AgentService._strategic_planning_fingerprint(quiet_packet) == (
        AgentService._strategic_planning_fingerprint(dict(quiet_packet))
    )
    changed_packet = {
        **quiet_packet,
        "recent_evidence_changes": [
            {
                "evidence_id": "new-source",
                "processed_at": "2026-11-17T00:00:00Z",
                "assertion_ids": ["new-assertion"],
            }
        ],
    }
    assert AgentService._has_strategic_planning_signal(changed_packet)
    assert AgentService._strategic_planning_fingerprint(
        changed_packet
    ) != AgentService._strategic_planning_fingerprint(quiet_packet)
    assert AgentService._strategic_planning_fingerprint(
        changed_packet
    ) == AgentService._strategic_planning_fingerprint(dict(changed_packet))


@pytest.mark.asyncio
async def test_reflection_without_review_pressure_does_not_start_agent_turn():
    service = AgentService.__new__(AgentService)
    service._select_autonomous_candidate = AsyncMock(return_value=None)
    service.handle_turn = AsyncMock()

    result = await service.run_reflection_cycle()

    assert result == {
        "status": "idle",
        "detail": "no_autonomous_candidate",
        "actions": 0,
    }
    service.handle_turn.assert_not_awaited()


@pytest.mark.asyncio
async def test_scheduled_investment_review_reaches_evidence_planning():
    from uuid import uuid4

    class ReachedEvidencePlanning(Exception):
        pass

    subject_id = uuid4()
    service = AgentService(None)
    service._select_autonomous_candidate = AsyncMock(
        return_value=(
            None,
            SimpleNamespace(ticker="SYN", entity_id=subject_id),
            SimpleNamespace(trigger_reason="Test a material evidence gap"),
        )
    )
    service._classify_turn_intent = AsyncMock(return_value={"route": "operate"})
    service._maybe_operating_context_answer = AsyncMock(
        side_effect=AssertionError(
            "A scheduled review cannot return a status snapshot."
        )
    )
    service.conversation_history = AsyncMock(return_value=SimpleNamespace(entries=[]))
    service.resolve_context = AsyncMock(
        return_value=SimpleNamespace(
            subject_id=subject_id,
            subject_type="entity",
            subject_name="Synthetic issuer",
            candidates=[],
        )
    )
    service._plan_question_research = AsyncMock(side_effect=ReachedEvidencePlanning)

    with pytest.raises(ReachedEvidencePlanning):
        await service.run_reflection_cycle()

    service._classify_turn_intent.assert_not_awaited()
    service._maybe_operating_context_answer.assert_not_awaited()
    assert service.resolve_context.await_args.kwargs["subject_id"] == subject_id
    assert (
        service._plan_question_research.await_args.kwargs["subject_name"]
        == "Synthetic issuer"
    )


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (ResearchRunResult(started=True, reason="ok"), "no_new_evidence"),
        (
            ResearchRunResult(started=False, reason="research_provider_not_configured"),
            "waiting_for_config",
        ),
        (
            ResearchRunResult(started=False, reason="research_provider_limit_exceeded"),
            "warning",
        ),
        (
            ResearchRunResult(started=False, reason="duplicate_recent_research"),
            "skipped",
        ),
    ],
)
def test_research_result_exposes_operator_truth(result, expected):
    assert result.telemetry_status == expected


async def test_start_schedules_sequential_calibration_catchup_jobs(monkeypatch):
    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    listener = AsyncMock()
    monkeypatch.setattr(
        "investos.services.automation.listen_for_work_signals", listener
    )
    coordinator = AutomationCoordinator()
    coordinator._register_job = Mock()
    coordinator.scheduler.start = Mock()
    coordinator.sync_runtime_jobs = Mock()
    coordinator._schedule_startup_run = Mock()
    coordinator._schedule_startup_sequence = Mock()

    coordinator.start()
    await coordinator._signal_listener
    listener.assert_awaited_once_with(coordinator.signal_ready_work)
    await coordinator.shutdown()

    registered_names = [
        call.args[0] for call in coordinator._register_job.call_args_list
    ]
    assert "youtube_channel_review" in registered_names
    coordinator._schedule_startup_sequence.assert_called_once()
    jobs = coordinator._schedule_startup_sequence.call_args.args[0]
    assert [name for name, _func in jobs] == [
        "source_claim_assessment",
        "market_setup_assessment",
        "fundamental_freshness",
        "investment_object_backfill",
        "pattern_discovery",
    ]
    assert (
        coordinator._schedule_startup_sequence.call_args.kwargs["delay_seconds"]
        == settings.AUTOMATION_STARTUP_CATCHUP_DELAY_SECONDS
    )


def test_runtime_sync_applies_live_opportunity_discovery_controls(monkeypatch):
    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    runtime = SimpleNamespace(
        market_data=SimpleNamespace(
            enabled=True,
            refresh_interval_seconds=60,
        ),
        gmail=SimpleNamespace(enabled=False),
        plaid=SimpleNamespace(enabled=False, access_token=None),
        opportunity_discovery=SimpleNamespace(
            enabled=False,
            interval_seconds=43200,
            universe_scope="manual",
        ),
    )
    monkeypatch.setattr(
        "investos.services.automation.RuntimeSettingsStore.load",
        lambda: runtime,
    )
    coordinator = AutomationCoordinator()
    coordinator._sync_job = Mock()

    coordinator.sync_runtime_jobs()

    opportunity_call = next(
        call
        for call in coordinator._sync_job.call_args_list
        if call.args[0] == "opportunity_discovery"
    )
    assert opportunity_call.args[2:] == (43200, False)
    directory_call = next(
        call
        for call in coordinator._sync_job.call_args_list
        if call.args[0] == "listing_directory"
    )
    assert directory_call.args[3] is False
    runtime.opportunity_discovery.universe_scope = "us_listed"
    coordinator._sync_job.reset_mock()
    coordinator.sync_runtime_jobs()
    directory_call = next(
        call
        for call in coordinator._sync_job.call_args_list
        if call.args[0] == "listing_directory"
    )
    assert directory_call.args[3] is True


@pytest.mark.asyncio
async def test_startup_catchup_waits_for_each_job_before_starting_next():
    coordinator = AutomationCoordinator()
    coordinator.telemetry = {
        "first": JobTelemetry(name="first", interval_seconds=60),
        "second": JobTelemetry(name="second", interval_seconds=60),
    }
    coordinator.scheduler.add_job = Mock()
    execution_order: list[str] = []
    first = AsyncMock(side_effect=lambda: execution_order.append("first"))
    second = AsyncMock(side_effect=lambda: execution_order.append("second"))

    coordinator._schedule_startup_sequence(
        [("first", first), ("second", second)],
        delay_seconds=10,
    )
    runner = coordinator.scheduler.add_job.call_args.args[0]
    await runner()

    assert execution_order == ["first", "second"]


@pytest.mark.asyncio
async def test_a_review_without_a_model_answer_stays_due_and_says_so(monkeypatch):
    from uuid import uuid4

    from investos.services.agent_action_log import AgentActionLogService

    subject_id = uuid4()
    run_id = uuid4()
    session = AsyncMock()
    session.get = AsyncMock(
        return_value=SimpleNamespace(model_used="fallback:nvidia_nim_timeout")
    )
    service = AgentService(session)
    service._select_autonomous_candidate = AsyncMock(
        return_value=(
            None,
            SimpleNamespace(ticker="SYN", entity_id=subject_id),
            SimpleNamespace(id=uuid4(), trigger_reason="gap", priority_score=1.0),
        )
    )
    service.handle_turn = AsyncMock(
        return_value=SimpleNamespace(
            actions=[], stance="no_view", reasoning_run_id=run_id
        )
    )

    result = await service.run_reflection_cycle()
    assert result["status"] == "deferred"
    assert result["summary"] == (
        "Could not review SYN: no model answered, so it stays due and will be "
        "tried again."
    )

    session.get = AsyncMock(return_value=SimpleNamespace(model_used="nvidia_nim"))
    result = await service.run_reflection_cycle()
    assert result["status"] == "ok"
    assert (
        result["summary"] == "Reviewed SYN: the view is no view; nothing needed doing."
    )

    # A deferred attempt blocks only the next hour; a real review blocks the day.
    entries = []
    monkeypatch.setattr(
        AgentActionLogService,
        "_entries_since",
        classmethod(
            lambda cls, seconds: [entry for entry in entries if entry["age"] <= seconds]
        ),
    )

    def reviewed(status, age):
        entries[:] = [
            {
                "action_type": "agent_reflection",
                "status": status,
                "subject_id": str(subject_id),
                "subject_type": "entity",
                "age": age,
            }
        ]

    def blocked():
        return AgentService._holding_review_is_recent(str(subject_id))

    reviewed("deferred", 30 * 60)
    assert blocked()
    reviewed("deferred", 2 * 60 * 60)
    assert not blocked()
    reviewed("ok", 20 * 60 * 60)
    assert blocked()


@pytest.mark.parametrize(
    "result,continues",
    [
        ({"remaining_messages": 30}, True),
        ({"remaining_messages": 0}, False),
        ({"remaining_messages": 30, "deferred_messages": 1}, False),
        ({"remaining_messages": 30, "failed_messages": 1}, False),
        ({}, False),
    ],
)
async def test_mailbox_check_reads_the_next_batch_only_after_a_clean_one(
    monkeypatch, result, continues
):
    from apscheduler.schedulers.base import STATE_RUNNING

    from investos.services.mailbox import GmailMailboxService, more_mail_to_read

    assert more_mail_to_read(result) is continues
    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    coordinator = AutomationCoordinator()
    monkeypatch.setattr(coordinator.scheduler, "state", STATE_RUNNING)
    coordinator.telemetry["gmail_sync"] = JobTelemetry(
        name="gmail_sync", interval_seconds=86400, enabled=True
    )
    coordinator._log_job_action = Mock()
    monkeypatch.setattr(
        RuntimeSettingsStore,
        "load",
        lambda: SimpleNamespace(gmail=SimpleNamespace(enabled=True, fetch_limit=25)),
    )
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(
        "investos.services.automation.async_session_maker", lambda: session
    )
    monkeypatch.setattr(
        GmailMailboxService,
        "sync_recent_messages",
        AsyncMock(return_value={"status": "partial", "detail": "synthetic", **result}),
    )
    expedite = Mock()
    monkeypatch.setattr(coordinator, "_expedite_pending_job", expedite)
    monkeypatch.setattr(
        GmailMailboxService,
        "classify_held_for_attention",
        AsyncMock(return_value={"taken": 0, "answered": 0, "deferred": False}),
    )
    await coordinator._run_gmail_sync()
    if continues:
        expedite.assert_called_once_with("gmail_sync")
        assert coordinator._pending_signals["gmail_sync"] == "mail_remaining"
    else:
        expedite.assert_not_called()
