"""Scoring a source claim also classifies a claim extracted before kinds existed."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from investos.services import source as source_module
from investos.services.source import SourceService


def bundle(claim_kind):
    clock = datetime(2026, 11, 1, tzinfo=timezone.utc)
    claim = SimpleNamespace(
        id=uuid4(),
        statement="Deliveries will double next year.",
        claim_type="forecast",
        claim_kind=claim_kind,
        confidence=0.7,
        target_horizon="strategic",
        importance="medium",
        contradiction_role="neutral",
    )
    record = SimpleNamespace(
        id=uuid4(),
        source_id=uuid4(),
        claim_id=claim.id,
        claim_time=clock,
        ticker=None,
        domain=None,
        sector=None,
        regime=None,
        horizon_days=None,
    )
    source = SimpleNamespace(id=record.source_id, name="Synthetic", source_type="web")
    evidence = {"id": str(uuid4()), "statement": "Deliveries rose 10%."}
    return {
        "record": record,
        "claim": claim,
        "source": source,
        "subjects": [],
        "follow_up_evidence": [evidence],
        "due_at": clock,
    }


@pytest.mark.parametrize(
    "stored, returned, apply, expected",
    [
        (None, "forecast", True, "forecast"),  # unclassified: filled in
        (None, "not-a-kind", True, None),  # invalid: left unknown
        (None, None, True, None),  # model unsure: left unknown
        ("reported_fact", "forecast", True, "reported_fact"),  # extraction kind stands
        (None, "forecast", False, None),  # a preview changes nothing
    ],
)
async def test_assessment_fills_only_a_missing_claim_kind(
    monkeypatch, stored, returned, apply, expected
):
    data = bundle(stored)
    prompts = []

    async def fake_bundle(self, claim_record_id):
        return data

    async def fake_llm(**kwargs):
        prompts.append(kwargs)
        return {
            "assessment": "indeterminate",
            "confidence": 0.2,
            "rationale": "Evidence is adjacent.",
            "limitations": "Magnitude unknown.",
            "assessment_evidence_ids": [],
            "claim_kind": returned,
        }

    async def no_record(self, **kwargs):
        return None

    monkeypatch.setattr(SourceService, "_source_claim_assessment_bundle", fake_bundle)
    monkeypatch.setattr(source_module, "call_llm_json", fake_llm)
    monkeypatch.setattr(SourceService, "_record_claim_assessment_attempt", no_record)

    await SourceService(session=None).propose_claim_assessment(
        claim_record_id=data["record"].id, apply=apply
    )

    assert data["claim"].claim_kind == expected
    assert "claim_kind" in prompts[0]["schema"]["required"]
