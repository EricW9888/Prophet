from unittest.mock import AsyncMock

import pytest

from investos.config import settings
from investos.models.entity import Entity
from investos.models.knowledge import Fact
from investos.models.reasoning import ReasoningRun
from investos.schemas.agent import AgentResolveResponse, AgentTurnRequest
from investos.services.agent import PORTFOLIO_SUBJECT_ID, AgentService
from investos.services.answer_coverage import render_answer_coverage
from investos.services.chat_turn_state import ChatTurnState
from investos.services.corroboration import CorroborationService
from investos.services.reasoning import ReasoningService
from investos.services.research import ResearchRunResult, ResearchService
from investos.services.retrieval import RetrievalService
from tests.test_investor_workflows import source_records, workflow_session  # noqa: F401


@pytest.mark.parametrize(
    "scope", ["question_specific", "portfolio_wide", "market_wide"]
)
async def test_gap_search_uses_new_source_before_reply_and_replays_saved_rounds(
    workflow_session, monkeypatch, scope
):
    session = workflow_session
    monkeypatch.setattr(settings, "CHAT_RESEARCH_GAP_ROUNDS", 2)
    company = Entity(name="Example Grid Components", entity_type="company")
    session.add(company)
    await session.flush()
    raw, item = await source_records(session)
    raw.title = "Example Grid Components announces output schedule"
    statement = "The company will restore its output schedule in spring."
    fact = Fact(
        statement=statement,
        fact_type="operating",
        source_item_id=item.id,
        confidence=0.9,
        tier="hard_fact",
        importance="medium",
        directness="primary",
        novelty="breaking",
        contradiction_role="neutral",
    )
    # Freeze the original packet before the fixture source enters the graph.
    query = "Example Grid Components output schedule"
    retrieval = RetrievalService(session)
    subject_id, subject_type, subject_name = (
        (company.id, "entity", company.name)
        if scope == "question_specific"
        else (PORTFOLIO_SUBJECT_ID, "portfolio", "Portfolio")
    )
    portfolio_update = scope == "portfolio_wide"
    packet = await retrieval.retrieve_evidence(
        query, subject_id, subject_type, recent_portfolio_update=portfolio_update
    )
    context = await retrieval.hydrate_packet(packet)
    retrieve = RetrievalService.retrieve_evidence
    packet_reads = []

    async def track_scope(self, **kwargs):
        packet_reads.append(kwargs)
        return await retrieve(self, **kwargs)

    monkeypatch.setattr(RetrievalService, "retrieve_evidence", track_scope)
    initial_run = ReasoningRun(
        evidence_packet_id=packet.id, run_type="analysis", model_used="fixture"
    )
    session.add(initial_run)
    await session.flush()
    need = "When will output recover?"
    plan = {
        "original_question": need,
        "information_needs": [need],
        "retrieval_query": query,
        "coverage_scope": scope,
    }
    initial = {
        "stance": "no_view",
        "research_plan": plan,
        "answerability": {
            "status": "inadequate",
            "missing_information": ["A dated recovery schedule."],
        },
    }
    resolved = AgentResolveResponse(
        subject_type=subject_type,
        subject_id=subject_id,
        subject_name=subject_name,
        resolution_reason="Fixture scope",
    )
    observations = []

    async def search(self, **kwargs):
        observations.append(kwargs)
        assert kwargs["process_after_ingest"] is True
        if len(observations) == 1:
            return ResearchRunResult(started=False, reason="no_fetchable_source")
        session.add(fact)
        await session.flush()
        return ResearchRunResult(
            started=True, reason="ok", evidence_id=raw.id, processed=True
        )

    # The first round searches the gap the review named, with no planner
    # call; once it has been searched, the planner words the next search.
    gap = "A dated recovery schedule."
    queries = [
        gap if subject_type == "portfolio" else f"{subject_name}: {gap}",
        "Example Grid Components official output schedule",
    ]
    planner = AsyncMock(
        return_value={
            "should_research": True,
            "query": queries[1],
            "target_label": "Example Grid Components",
            "reason": "Dated recovery needed.",
        }
    )
    monkeypatch.setattr(AgentService, "_auto_research_plan", planner)
    monkeypatch.setattr(ResearchService, "run_ad_hoc_request", search)

    async def analyze(self, packet_id, *, evidence_context, **kwargs):
        assert str(evidence_context["direct_evidence"][0]["id"]) == str(fact.id)
        run = ReasoningRun(
            evidence_packet_id=packet_id, run_type="analysis", model_used="fixture"
        )
        session.add(run)
        await session.flush()
        return run, {"stance": "uncertain", "reasoning": statement}

    async def critique(self, run, context, candidate, **kwargs):
        proposal = {
            "statement": statement,
            "supporting_evidence_ids": [str(fact.id)],
            "scope_consistency": "matched",
        }
        review = {
            "material_assertions": [proposal],
            "question_answerability": "adequate",
            "information_need_reviews": [
                {
                    "need_index": 0,
                    "status": "answered",
                    "basis": "source_report",
                    "answer": statement,
                    "assertion_indices": [0],
                }
            ],
        }
        CorroborationService().assess_result(review, context)
        return review

    monkeypatch.setattr(ReasoningService, "run_analysis", analyze)
    monkeypatch.setattr(ReasoningService, "_create_critique", critique)
    extra_answer = AsyncMock(return_value=None)
    monkeypatch.setattr(AgentService, "_answer_from_review", extra_answer)
    service = AgentService(session)
    checkpoint = ChatTurnState.initial()
    request = AgentTurnRequest(message=need, auto_execute=False)
    original = (initial_run, initial, packet, context)

    async def run():
        service._turn_state = ChatTurnState(checkpoint, lambda: None)
        return await service._continue_reviewed_research(
            payload=request,
            resolved=resolved,
            best=original,
            corroboration=CorroborationService(),
        )

    assert (
        render_answer_coverage(
            initial["answerability"].get("information_need_coverage")
        )
        is None
    )
    first = await run()
    replay = await run()
    assert first[0].id == replay[0].id != initial_run.id
    assert statement in render_answer_coverage(
        first[1]["answerability"]["information_need_coverage"]
    )
    assert planner.await_count == 1
    assert planner.await_args.kwargs["prior_queries"] == (queries[0],)
    assert observations[0]["query"] == queries[0]
    assert (
        first[-1]
        == replay[-1]
        == [
            {
                "lane": "Follow-up research",
                "query": queries[0],
                "status": "no_fetchable_source",
                "result_count": 0,
                "evidence_id": None,
            },
            {
                "lane": "Follow-up research",
                "query": queries[1],
                "status": "answer_improved",
                "result_count": 1,
                "evidence_id": str(raw.id),
            },
        ]
    )
    assert len(observations) == 2
    assert len(packet_reads) == 1
    assert packet_reads[0]["subject_id"] == subject_id
    assert packet_reads[0]["recent_portfolio_update"] is portfolio_update
    extra_answer.assert_not_awaited()
    assert not first[1]["corroboration"]["can_promote"]


def test_follow_up_cannot_trade_away_an_answered_part_of_a_comparison():
    def result(*statuses):
        return {
            "answerability": {
                "information_need_coverage": {
                    "needs": [
                        {"need_index": index, "status": status}
                        for index, status in enumerate(statuses)
                    ]
                }
            }
        }

    original = result("answered", "unanswered")
    assert AgentService._improves_reviewed_answer(
        original, result("answered", "partial")
    )
    assert not AgentService._improves_reviewed_answer(
        original, result("partial", "answered")
    )
