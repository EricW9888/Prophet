"""A pattern proposal attached to a Chat question travels as a record, the
way a Review concern does, instead of as instructions in the question."""

import pytest
from httpx import ASGITransport, AsyncClient

from investos.db import get_session
from investos.main import app
from investos.models.reasoning import ReasoningRun
from investos.schemas.agent import AgentTurnRequest
from investos.services.agent import AgentService
from tests.test_investor_workflows import source_records, workflow_session

__all__ = ["workflow_session"]


async def proposal(session, cited_evidence_id, *, run_type="pattern_discovery"):
    run = ReasoningRun(
        run_type=run_type,
        model_used="synthetic",
        structured_output_json={
            "proposal": {
                "hypothesis": {
                    "label": "Synthetic supply pattern",
                    "observation": "Two reports describe the same shortage.",
                    "proposed_mechanism": "Supply falls before demand does.",
                    "falsifier": "Inventories rise next quarter.",
                    "next_test": "Read the dated supplier filing.",
                    "evidence_refs": ["signal:1"],
                }
            },
            "snapshot": {
                "input": {
                    "source_dated_signals": [
                        {
                            "ref": "signal:1",
                            "source_name": "Synthetic workflow source",
                            "public_time": None,
                            "raw_evidence_id": str(cited_evidence_id),
                        },
                        {"ref": "signal:2", "source_name": "Not cited"},
                    ]
                }
            },
            "review": {"status": "rejected", "detail": "Synthetic"},
        },
    )
    session.add(run)
    await session.flush()
    return run


async def test_a_proposal_reads_as_a_record_with_its_cited_source(workflow_session):
    session = workflow_session
    raw, _ = await source_records(session)
    run = await proposal(session, raw.id)
    reference = await AgentService(session).read_review_reference(
        AgentTurnRequest(message="", pattern_run_id=run.id)
    )
    assert reference.kind == "pattern"
    assert reference.title == "Synthetic supply pattern"
    assert reference.next_action == "Read the dated supplier filing."
    assert "Would be disproved by: Inventories rise next quarter." in reference.summary
    assert "Synthetic workflow source (publication time unknown)" in reference.summary
    assert "Not cited" not in reference.summary
    # The cited source becomes the question's referenced source.
    assert reference.evidence_id == raw.id


async def test_only_pattern_runs_can_be_attached(workflow_session):
    session = workflow_session
    raw, _ = await source_records(session)
    other = await proposal(session, raw.id, run_type="analysis")
    app.dependency_overrides[get_session] = lambda: session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client:
            missing = await client.get(
                "/api/agent/references", params={"pattern_run_id": str(other.id)}
            )
            assert missing.status_code == 404
            assert "no longer available" in missing.json()["detail"]
            both = await client.get(
                "/api/agent/references",
                params={
                    "pattern_run_id": str(other.id),
                    "review_item_id": str(other.id),
                },
            )
            assert both.status_code == 422
    finally:
        app.dependency_overrides.pop(get_session, None)
    with pytest.raises(ValueError, match="either"):
        AgentTurnRequest(message="x", pattern_run_id=raw.id, review_item_id=raw.id)


async def test_a_question_with_a_proposal_gives_the_analysis_the_record(
    workflow_session, monkeypatch
):
    from tests.chat_turn_harness import mock_analysis_turn

    session = workflow_session
    raw, _ = await source_records(session)
    run = await proposal(session, raw.id)
    seen = mock_analysis_turn(monkeypatch)
    response = await AgentService(session).handle_turn(
        AgentTurnRequest(message="What would disprove it?", pattern_run_id=run.id)
    )
    context = seen["contexts"][0]
    assert context["referenced_review"]["kind"] == "pattern"
    assert context["referenced_review"]["id"] == str(run.id)
    assert context["referenced_source"]["id"] == str(raw.id)
    # The question is the user's own words, not a block of instructions.
    assert seen["router"][0]["review_reference"]["kind"] == "pattern"
    assert response.review_reference.kind == "pattern"
