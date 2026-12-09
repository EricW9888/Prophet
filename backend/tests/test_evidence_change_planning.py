import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from sqlalchemy import select

from investos.config import settings
from investos.models.evidence import EvidenceProcessingState
from investos.models.knowledge import Event, Fact
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.services.agent import AgentService
from investos.services.agent_action_log import AgentActionLogService
from investos.services.operating_state import OperatingStateService
from investos.services.research import ResearchService
from investos.workers.extraction import ExtractionWorker
from tests.test_extraction_retention import extraction_payload
from tests.test_investor_workflows import workflow_session
from tests.test_source_relationships import source_fixture


async def test_new_unheld_news_reaches_planner_with_original_qualification(
    workflow_session, monkeypatch
):
    session = workflow_session
    subject = f"Helix Delivery {uuid4().hex}"
    quote = f"{subject}'s operating license has not been granted."
    routine_details = [
        f"The notice gives {subject}'s mailing address.",
        f"{subject} names a contact for the notice.",
        f"{subject} publishes the notice without a fee.",
        f"The notice provides an index to {subject}'s other reports.",
    ]
    text = " ".join(
        [f"Earlier report: approval granted. Correction: {quote}", *routine_details]
    )
    evidence, item = await source_fixture(session, text)
    evidence.source_item_type = "news"
    evidence.url = "https://example.test/license-correction"
    evidence.is_processed = False
    evidence.raw_content_ref = "synthetic/news.txt"
    evidence.public_time = datetime.now(UTC) - timedelta(days=3)
    item.processing_status = "extraction_pending"
    await session.flush()
    payload = extraction_payload(subject)
    fact_fields = payload["facts"][0]
    payload["facts"] = [
        {
            **fact_fields,
            "statement": quote,
            "supporting_quote": quote,
            "importance": "critical",
        },
        *[
            {
                **fact_fields,
                "statement": detail,
                "supporting_quote": detail,
                "importance": "low",
            }
            for detail in routine_details
        ],
    ]
    for kind in ("events", "claims", "fundamental_metrics", "market_setup_signals"):
        payload[kind] = []
    monkeypatch.setattr(
        "investos.workers.extraction.call_llm_json", AsyncMock(return_value=payload)
    )
    for target in (
        "CoverageWorker.audit_subject_coverage",
        "SourceLearningService.learn_from_source",
        "OperatingLoopService.refresh_subject",
        "WatcherService.evaluate_new_evidence",
    ):
        monkeypatch.setattr(
            f"investos.workers.extraction.{target}", AsyncMock(return_value={})
        )
    worker = ExtractionWorker(session)
    worker.storage.get_object = AsyncMock(return_value=text.encode())
    extraction = await worker.process_evidence(evidence.id)
    await session.flush()
    state = await session.scalar(
        select(EvidenceProcessingState).where(
            EvidenceProcessingState.raw_evidence_id == evidence.id
        )
    )
    assert evidence.is_processed and state.extraction_status == "completed", extraction
    assert state.persisted_object_count > 0, extraction
    assert item.processing_status in (
        "processed",
        "processed_adjacent_context",
    ), item.processing_status
    monitor = await OperatingStateService(session).portfolio_monitor_payload()
    changes = monitor.get("recent_evidence_changes", [])
    assert str(evidence.id) in [row["evidence_id"] for row in changes]
    change = next(row for row in changes if row["evidence_id"] == str(evidence.id))
    assert change["source_item_type"] == "news"
    assert change["public_time"] == evidence.public_time.isoformat()
    assert change["observed_at"] != change["public_time"]
    assert change["assertions_available"] == len(routine_details) + 1
    assert len(change["assertions"]) == 3
    assertion = change["assertions"][0]
    assert assertion["source_passage"]["quote_selector"]["exact"] == quote
    assert "Correction:" in assertion["source_passage"]["quote_selector"]["prefix"]
    assert assertion["source_passage"]["semantic_verification"] is False

    monkeypatch.setattr(
        OperatingStateService,
        "portfolio_state_payload",
        AsyncMock(return_value={"top_holdings": [], "quantity_measurements": []}),
    )
    monkeypatch.setattr(
        OperatingStateService,
        "review_queue_payload",
        AsyncMock(return_value={"top_items": []}),
    )
    monkeypatch.setattr(
        OperatingStateService,
        "lessons_payload",
        AsyncMock(return_value={"recent_lessons": []}),
    )
    monkeypatch.setattr(
        AgentActionLogService, "has_recent_fingerprint", lambda *args, **kwargs: False
    )
    captured = []

    async def planner(**kwargs):
        assert "timeout_seconds" not in kwargs
        captured.append(json.loads(kwargs["user_prompt"]))
        return {
            "strategic_goals": [
                {
                    "goal_name": "Does the licensing correction delay the market opening?",
                    "target_ticker": None,
                    "action": "research",
                    "portfolio_connection": "independent_opportunity",
                    "lead_evidence_id": (
                        str(uuid4()) if len(captured) > 1 else str(evidence.id)
                    ),
                    "why_now": "A new correction changes the market entry premise.",
                    "rationale": "Verify the status on the licensing authority's docket.",
                    "quantity_bindings": [],
                }
            ]
        }

    monkeypatch.setattr("investos.services.agent.call_llm_json", planner)
    research = AsyncMock(return_value=SimpleNamespace(started=True, loop_detail=None))
    monkeypatch.setattr(ResearchService, "run_ad_hoc_request", research)
    first = await AgentService(session).run_strategic_planning_cycle()
    assert first["actions_taken"] == 1
    assert state.planning_seen_extraction_at == state.extraction_completed_at
    assert research.await_args.kwargs["metadata_json"]["lead_evidence_id"] == str(
        evidence.id
    )
    assert captured[0]["portfolio_monitor"]["recent_evidence_changes"] == changes
    assert await OperatingStateService(session)._recent_evidence_changes() == changes
    fact = await session.get(Fact, UUID(assertion["id"]))
    fact.statement += " Derived assertion edited."
    await session.flush()
    changed = await AgentService(session).run_strategic_planning_cycle()
    assert changed["actions_taken"] == 0
    assert research.await_count == 1
    assert changed["decision_fingerprint"] != first["decision_fingerprint"]
    assert (
        captured[-1]["portfolio_monitor"]["recent_evidence_changes"][0]["assertions"][
            0
        ]["source_passage"]["status"]
        == "assertion_changed"
    )
    fact.statement = quote
    await session.flush()

    deferred_planner = AsyncMock(side_effect=TimeoutError("Model timed out"))
    monkeypatch.setattr("investos.services.agent.call_llm_json", deferred_planner)
    deferred = await AgentService(session).run_strategic_planning_cycle()
    assert deferred["status"] == "deferred"
    assert "decision_fingerprint" not in deferred
    assert research.await_count == 1

    evidence.source_item_type = "conversation_turn"
    await session.flush()
    assert await OperatingStateService(session)._recent_evidence_changes() == []
    evidence.source_item_type = "news"
    item.processing_status = "quarantined_uncertain"
    await session.flush()
    assert await OperatingStateService(session)._recent_evidence_changes() == []
    item.processing_status = "processed"

    state = await session.scalar(
        select(EvidenceProcessingState).where(
            EvidenceProcessingState.raw_evidence_id == evidence.id
        )
    )
    state.extraction_status = "pending"
    await session.flush()
    pending = await OperatingStateService(session).portfolio_monitor_payload()
    assert str(evidence.id) not in [
        row["evidence_id"] for row in pending["recent_evidence_changes"]
    ]
    quiet = await AgentService(session).run_strategic_planning_cycle()
    assert quiet["detail"] == "no_material_planning_signal"
    assert len(captured) == 2


async def test_fresh_material_source_reaches_planner_during_extraction_backlog(
    workflow_session, monkeypatch
):
    session = workflow_session
    now = datetime.now(UTC)
    monkeypatch.setattr(settings, "NEWS_INTAKE_LOOKBACK_HOURS", 24)

    async def document(
        label, *, minutes_old, published, importance=None, deprecated=False
    ):
        evidence, item = await source_fixture(session, label)
        evidence.url = f"https://example.test/{label}"
        evidence.public_time = published
        session.add(
            EvidenceProcessingState(
                raw_evidence_id=evidence.id,
                extraction_status="completed",
                extraction_completed_at=now - timedelta(minutes=minutes_old),
                persisted_object_count=1,
            )
        )
        if importance is not None:
            event = Event(
                title=label,
                event_type="operating_update",
                importance=importance,
                is_deprecated=deprecated,
            )
            session.add(event)
            await session.flush()
            session.add(
                KnowledgeMutation(
                    node_type="event",
                    change_type="created",
                    node_id=event.id,
                    source_id=item.id,
                    source_type="source_item",
                )
            )
        return str(evidence.id)

    recent_publication = now - timedelta(hours=3)
    oldest = await document("oldest", minutes_old=120, published=None)
    material = await document(
        "current-supplier-change",
        minutes_old=80,
        published=recent_publication,
        importance="high",
    )
    controls = [
        await document(
            label,
            minutes_old=90,
            published=published,
            importance="critical",
            deprecated=deprecated,
        )
        for label, published, deprecated in (
            ("historical-release", now - timedelta(days=9), False),
            ("undated-release", None, False),
            ("future-release", now + timedelta(hours=5), False),
            ("withdrawn-release", recent_publication, True),
        )
    ]
    for age in reversed(range(12)):
        newest = await document(
            f"routine-{age}", minutes_old=age, published=recent_publication
        )
    await session.flush()

    operating = OperatingStateService(session)
    preview = await operating._recent_evidence_changes(include_unseen=True)
    ids = [row["evidence_id"] for row in preview]
    assert len(ids) == 5
    assert ids[0] == oldest
    assert material in ids
    assert newest in ids
    assert not set(controls).intersection(ids)
    material_row = next(row for row in preview if row["evidence_id"] == material)
    assert material_row["assertions"][0]["importance"] == "high"


async def test_planner_drains_unseen_extractions_without_acknowledging_deferral(
    workflow_session, monkeypatch
):
    session = workflow_session
    now = datetime.now(UTC)
    states = []
    for age in reversed(range(7)):
        evidence, _ = await source_fixture(session, f"Source change {age}.")
        evidence.url = f"https://example.test/source-change-{age}"
        state = EvidenceProcessingState(
            raw_evidence_id=evidence.id,
            extraction_status="completed",
            extraction_completed_at=now - timedelta(minutes=age),
            persisted_object_count=1,
        )
        session.add(state)
        states.append(state)
    await session.flush()
    operating = OperatingStateService(session)
    oldest = str(states[0].raw_evidence_id)
    ordinary_preview = await operating._recent_evidence_changes()
    assert oldest not in {row["evidence_id"] for row in ordinary_preview}
    pending = await operating._recent_evidence_changes(include_unseen=True)
    assert pending[0]["evidence_id"] == oldest
    assert str(states[-1].raw_evidence_id) in {row["evidence_id"] for row in pending}

    for target in (
        "portfolio_state_payload",
        "review_queue_payload",
        "lessons_payload",
    ):
        monkeypatch.setattr(OperatingStateService, target, AsyncMock(return_value={}))
    monkeypatch.setattr(
        AgentActionLogService, "has_recent_fingerprint", lambda *args, **kwargs: False
    )
    llm = AsyncMock(side_effect=TimeoutError("Model timed out"))
    monkeypatch.setattr("investos.services.agent.call_llm_json", llm)
    service = AgentService(session)
    assert (await service.run_strategic_planning_cycle())["status"] == "deferred"
    assert all(state.planning_seen_extraction_at is None for state in states)

    llm.side_effect = None
    llm.return_value = {
        "strategic_goals": [
            {
                "action": "research",
                "goal_name": "Check whether the supply change is operational",
                "portfolio_connection": "independent_opportunity",
                "lead_evidence_id": oldest,
                "why_now": "The reported change is new.",
                "rationale": "Verify shipping status with the supplier.",
            }
        ]
    }
    monkeypatch.setattr(
        ResearchService,
        "run_ad_hoc_request",
        AsyncMock(return_value=SimpleNamespace(started=False, reason="rate_limited")),
    )
    blocked = await service.run_strategic_planning_cycle()
    assert blocked["status"] == "warning"
    assert blocked["decision_fingerprint"] is None
    assert all(state.planning_seen_extraction_at is None for state in states)

    llm.return_value = {"strategic_goals": [{"action": "none"}]}
    assert (await service.run_strategic_planning_cycle())["status"] == "ok"
    assert sum(state.planning_seen_extraction_at is not None for state in states) == 5
    assert states[0].planning_seen_extraction_at == states[0].extraction_completed_at
    assert (await service.run_strategic_planning_cycle())["status"] == "ok"
    assert all(
        state.planning_seen_extraction_at == state.extraction_completed_at
        for state in states
    )

    states[-1].extraction_completed_at += timedelta(seconds=1)
    await session.flush()
    await operating.record_planning_inputs(pending)
    assert states[-1].planning_seen_extraction_at != states[-1].extraction_completed_at

    states[0].extraction_completed_at += timedelta(seconds=1)
    await session.flush()
    llm.return_value = {
        "strategic_goals": [
            {
                "action": "research",
                "goal_name": "Verify the source's operational change",
                "portfolio_connection": "independent_opportunity",
                "lead_evidence_id": str(state.raw_evidence_id),
                "why_now": "The release changed the timeline.",
                "rationale": "Check the original announcement.",
            }
            for state in (states[0], states[-1])
        ]
    }
    monkeypatch.setattr(
        ResearchService,
        "run_ad_hoc_request",
        AsyncMock(return_value=SimpleNamespace(started=True, loop_detail=None)),
    )
    assert (await service.run_strategic_planning_cycle())["actions_taken"] == 1
    assert states[0].planning_seen_extraction_at == states[0].extraction_completed_at
    assert states[-1].planning_seen_extraction_at != states[-1].extraction_completed_at


async def test_planner_can_verify_a_source_without_propagating_unsupported_figures(
    workflow_session, monkeypatch
):
    session = workflow_session
    evidence, _ = await source_fixture(session, "Arbor Power announces a supply deal.")
    evidence.url = "https://example.test/press/supply-deal"
    state = EvidenceProcessingState(
        raw_evidence_id=evidence.id,
        extraction_status="completed",
        extraction_completed_at=datetime.now(UTC),
        persisted_object_count=1,
    )
    session.add(state)
    await session.flush()

    for target in (
        "portfolio_state_payload",
        "review_queue_payload",
        "lessons_payload",
    ):
        monkeypatch.setattr(OperatingStateService, target, AsyncMock(return_value={}))
    monkeypatch.setattr(
        AgentActionLogService, "has_recent_fingerprint", lambda *args, **kwargs: False
    )
    question = (
        "What purchase obligations does Arbor Power's supply agreement establish?"
    )
    proposal = {
        "action": "prospect",
        "goal_name": "Arbor Power wins a $90 million deal",
        "portfolio_connection": "independent_opportunity",
        "lead_evidence_id": str(evidence.id),
        "why_now": "The deal will drive 20% sales growth.",
        "rationale": "The $90 million deal is binding.",
        "source_verification_question": "Is the $90 million deal binding?",
    }
    llm = AsyncMock(side_effect=lambda **_: {"strategic_goals": [dict(proposal)]})
    monkeypatch.setattr("investos.services.agent.call_llm_json", llm)
    research = AsyncMock(return_value=SimpleNamespace(started=True, loop_detail=None))
    monkeypatch.setattr(ResearchService, "run_ad_hoc_request", research)

    planner = AgentService(session)
    blocked = await planner.run_strategic_planning_cycle()
    assert blocked["status"] == "partial"
    assert blocked["actions_taken"] == 0
    assert state.planning_seen_extraction_at is None
    research.assert_not_awaited()

    proposal["source_verification_question"] = question
    verified_lead = await planner.run_strategic_planning_cycle()
    assert verified_lead["status"] == "partial"
    assert verified_lead["actions_taken"] == 1
    assert verified_lead["goals"][0]["quantity_verification"]["verified"] is False
    assert state.planning_seen_extraction_at == state.extraction_completed_at
    assert research.await_count == 1
    search = research.await_args.kwargs
    assert search["query"] == question
    assert search["metadata_json"]["lead_evidence_id"] == str(evidence.id)
    assert "$90 million" not in json.dumps(search)
    assert "20%" not in json.dumps(search)
    assert "why_now" not in search["metadata_json"]

    proposal["lead_evidence_id"] = str(uuid4())
    unknown_lead = await planner.run_strategic_planning_cycle()
    assert unknown_lead["actions_taken"] == 0
    assert research.await_count == 1


async def test_a_goal_with_unchecked_figures_is_researched_through_its_question(
    workflow_session, monkeypatch
):
    session = workflow_session
    evidence, _ = await source_fixture(session, "Arbor Power reports a quarter.")
    state = EvidenceProcessingState(
        raw_evidence_id=evidence.id,
        extraction_status="completed",
        extraction_completed_at=datetime.now(UTC),
        persisted_object_count=1,
    )
    session.add(state)
    await session.flush()
    for target in (
        "portfolio_state_payload",
        "review_queue_payload",
        "lessons_payload",
    ):
        monkeypatch.setattr(OperatingStateService, target, AsyncMock(return_value={}))
    monkeypatch.setattr(
        AgentActionLogService, "has_recent_fingerprint", lambda *args, **kwargs: False
    )
    question = "What did Arbor Power say about next year's orders?"
    # A holding's goal with figures from the news, and no lead source: before,
    # its question was dropped and nothing started.
    proposal = {
        "action": "research",
        "goal_name": "Arbor Power orders fell 12%",
        "portfolio_connection": "direct_holding",
        "lead_evidence_id": None,
        "why_now": "Orders fell 12% to $310 million.",
        "rationale": "A 12% fall could cut next year's sales.",
        "source_verification_question": question,
    }
    llm = AsyncMock(side_effect=lambda **_: {"strategic_goals": [dict(proposal)]})
    monkeypatch.setattr("investos.services.agent.call_llm_json", llm)
    research = AsyncMock(return_value=SimpleNamespace(started=True, loop_detail=None))
    monkeypatch.setattr(ResearchService, "run_ad_hoc_request", research)

    result = await AgentService(session).run_strategic_planning_cycle()

    assert result["actions_taken"] == 1
    assert result["goals"][0]["quantity_verification"]["verified"] is False
    search = research.await_args.kwargs
    assert search["query"] == question
    assert "12%" not in json.dumps(search)
    assert "$310 million" not in json.dumps(search)
    # The prompt asks every research goal for such a question.
    assert (
        "For every research or prospect goal" in llm.await_args.kwargs["system_prompt"]
    )
