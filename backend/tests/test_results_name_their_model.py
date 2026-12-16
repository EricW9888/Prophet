"""Every stored result names the model that produced it in one shape."""

import re
from pathlib import Path
from uuid import UUID

import investos
from investos.core.llm import SET_BY_PERSON, answered_by, answered_call, produced_by

# Reasoning runs keep a model label in a column of their own; moving them onto
# ``produced_by`` needs a schema change of its own. Nothing else may be added.
READ_DIRECTLY = {
    "investos/services/implication.py",
    "investos/services/reasoning.py",
}


def test_who_answered_is_read_only_through_produced_by():
    root = Path(investos.__file__).parent
    readers = {
        path.relative_to(root.parent).as_posix()
        for path in root.rglob("*.py")
        if path.name != "llm.py"
        and re.search(r"\b(answered_by|served_by)\.get\(", path.read_text("utf-8"))
    }
    assert readers == READ_DIRECTLY, (
        "Record who produced a result with core.llm.produced_by(), "
        "not by reading answered_by or served_by."
    )


def test_produced_by_names_the_model_and_its_call():
    identity, call = answered_by.set(None), answered_call.set(None)
    try:
        assert produced_by() is None
        answered_by.set(("connection-2", "openai_compatible", "vendor/model-a"))
        # A model named without a call record answered nothing in this task.
        assert produced_by() is None
        answered_call.set(UUID(int=3))
        assert produced_by() == {
            "model": "vendor/model-a",
            "connection": "connection-2",
            "provider": "openai_compatible",
            "model_call_id": str(UUID(int=3)),
        }
    finally:
        answered_by.reset(identity)
        answered_call.reset(call)


def test_a_verdict_given_by_hand_says_so():
    assert SET_BY_PERSON == {"person": True}


def _answered(model: str, call):
    answered_by.set(("connection-1", "synthetic", model))
    answered_call.set(call)


async def test_a_checkpoint_plan_names_its_model_and_keeps_it_out_of_the_next_prompt(
    monkeypatch,
):
    from types import SimpleNamespace

    from investos.services import shadow as shadow_module
    from investos.services.shadow import ShadowService

    prompts = []
    call = UUID(int=11)

    async def plan(**kwargs):
        prompts.append(kwargs["user_prompt"])
        _answered("synthetic-planner", call)
        return {"decisions": []}

    monkeypatch.setattr(shadow_module, "call_llm_json", plan)
    earlier = {"step_index": 1, "produced_by": {"model": "earlier-model"}}
    experiment = SimpleNamespace(
        id=None,
        name="Synthetic run",
        policy_description="Hold.",
        initial_portfolio_state_json={},
    )
    result = await ShadowService(session=None)._build_checkpoint_plan(
        experiment=experiment,
        positions=[],
        guidance={"guidance_mode": "x", "produced_by": {"model": "guide-model"}},
        checkpoint_log=[earlier],
        decision_history=[earlier],
        step_number=2,
    )
    assert result["_checkpoint_model"]["model"] == "synthetic-planner"
    assert result["_checkpoint_model"]["model_call_id"] == str(call)
    # Which model produced earlier records is for the reader, not the model.
    assert "earlier-model" not in prompts[0] and "guide-model" not in prompts[0]
    assert "produced_by" not in prompts[0]


async def test_a_claim_verdict_names_the_model_or_the_person_who_set_it(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from investos.services import source as source_module
    from investos.services.source import SourceService
    from tests.test_claim_kind_assessment import bundle

    data = bundle("forecast")
    call = UUID(int=12)

    async def fake_bundle(self, claim_record_id):
        return data

    async def assess(**kwargs):
        _answered("synthetic-assessor", call)
        return {}

    applied = []

    async def update(self, **kwargs):
        applied.append(kwargs)
        return {"performance_history": None}

    monkeypatch.setattr(SourceService, "_source_claim_assessment_bundle", fake_bundle)
    monkeypatch.setattr(source_module, "call_llm_json", assess)
    monkeypatch.setattr(
        SourceService,
        "_sanitize_claim_assessment_proposal",
        lambda self, raw, **kwargs: {
            "assessment": "correct",
            "confidence": 0.9,
            "rationale": "Directly tested.",
            "limitations": "",
            "assessment_evidence": [],
            "should_apply": True,
        },
    )
    monkeypatch.setattr(SourceService, "update_claim_assessment", update)
    monkeypatch.setattr(
        SourceService, "_record_claim_assessment_attempt", AsyncMock(return_value=None)
    )
    result = await SourceService(session=None).propose_claim_assessment(
        claim_record_id=data["record"].id, apply=True
    )
    assert result["produced_by"]["model"] == "synthetic-assessor"
    assert applied[0]["set_by"]["model_call_id"] == str(call)

    # Set by hand, through the same write: the verdict says a person set it.
    monkeypatch.undo()
    record = SimpleNamespace(
        id=data["record"].id,
        source_id=data["record"].source_id,
        claim_id=data["record"].claim_id,
        assessment_metadata={"produced_by": {"model": "synthetic-assessor"}},
        horizon_days=None,
        assessment_attempt_count=0,
        last_assessment_attempt_at=None,
        next_assessment_at=None,
    )

    class Result:
        def scalar_one_or_none(self):
            return record

    session = SimpleNamespace(
        execute=AsyncMock(return_value=Result()),
        flush=AsyncMock(),
        commit=AsyncMock(),
    )
    monkeypatch.setattr(
        SourceService, "recompute_source_performance", AsyncMock(return_value=None)
    )
    await SourceService(session=session).update_claim_assessment(
        claim_record_id=record.id, assessment="incorrect"
    )
    assert record.assessment_metadata["produced_by"] == SET_BY_PERSON
