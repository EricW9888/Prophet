"""A conditional statement is kept, but its source is never scored on it (#330)."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import fastjsonschema
import pytest
from sqlalchemy import select

from investos.models.catalog import SourceClaimRecord
from investos.models.knowledge import Claim
from investos.services import source as source_module
from investos.services.source import NOT_TESTABLE, SourceService
from investos.workers.extraction import EXTRACTION_SCHEMA, ExtractionWorker
from tests.test_claim_kind_assessment import bundle
from tests.test_extraction_retention import extraction_payload
from tests.test_investor_workflows import workflow_session  # noqa: F401
from tests.test_source_relationships import source_fixture


async def test_a_conditional_claim_is_kept_without_a_scoring_record(
    workflow_session, monkeypatch  # noqa: F811
):
    subject = f"Synthetic lender {uuid4().hex}"
    payload = extraction_payload(subject)
    forecast, conditional = deepcopy(payload["claims"][:2])
    forecast.update(statement="Deliveries will double in 2027.", claim_kind="forecast")
    conditional.update(
        statement="Failure to refinance could impair results through 2027.",
        claim_kind="conditional",
    )
    payload["claims"] = [forecast, conditional]
    fastjsonschema.validate(EXTRACTION_SCHEMA, payload)
    for target in [
        "CoverageWorker.audit_subject_coverage",
        "SourceLearningService.learn_from_source",
        "OperatingLoopService.refresh_subject",
        "WatcherService.evaluate_new_evidence",
    ]:
        monkeypatch.setattr(f"investos.workers.extraction.{target}", AsyncMock())
    monkeypatch.setattr(
        "investos.workers.extraction.call_llm_json",
        AsyncMock(return_value=deepcopy(payload)),
    )
    session = workflow_session
    evidence, item = await source_fixture(session, "Synthetic lender disclosures")
    evidence.is_processed = False
    evidence.raw_content_ref = "synthetic/lender.txt"
    evidence.public_time = datetime(2026, 6, 7, 14, tzinfo=UTC)
    evidence.ingest_time = datetime(2026, 6, 7, 14, 1, tzinfo=UTC)
    item.processing_status = "extraction_pending"
    worker = ExtractionWorker(session)
    worker.storage.get_object = AsyncMock(
        return_value=b"Deliveries will double in 2027. Failure to refinance could impair results through 2027."
    )

    await worker.process_evidence(evidence.id)

    claims = {
        claim.claim_kind: claim
        for claim in await session.scalars(
            select(Claim).where(Claim.source_item_id == item.id)
        )
    }
    assert set(claims) == {"forecast", "conditional"}
    # It names no period that settles it, even when it mentions a year.
    assert claims["conditional"].valid_until is None
    scored = set(
        await session.scalars(
            select(SourceClaimRecord.claim_id).where(
                SourceClaimRecord.claim_id.in_([c.id for c in claims.values()])
            )
        )
    )
    assert scored == {claims["forecast"].id}
    await session.rollback()


async def test_assessment_that_finds_a_conditional_claim_closes_it_unscored(
    monkeypatch,
):
    data = bundle(None)
    record = data["record"]
    record.assessment = "pending"
    record.next_assessment_at = data["due_at"]
    session = SimpleNamespace(commit=AsyncMock())
    service = SourceService(session)
    service._source_claim_assessment_bundle = AsyncMock(return_value=data)
    service.update_claim_assessment = AsyncMock()
    monkeypatch.setattr(
        source_module,
        "call_llm_json",
        AsyncMock(
            return_value={
                # Even a confident verdict is not applied to a conditional.
                "assessment": "correct",
                "confidence": 0.95,
                "rationale": "The risk materialized.",
                "limitations": "",
                "assessment_evidence_ids": [],
                "claim_kind": "conditional",
            }
        ),
    )

    result = await service.propose_claim_assessment(
        claim_record_id=record.id, apply=True
    )

    assert data["claim"].claim_kind == "conditional"
    assert record.assessment == "indeterminate"
    assert record.next_assessment_at is None
    assert record.notes == NOT_TESTABLE
    assert result["applied"] and not result["should_apply"]
    assert result["recommended_research_query"] is None
    service.update_claim_assessment.assert_not_awaited()
    session.commit.assert_awaited()


NOW = datetime.now(UTC)


@pytest.mark.parametrize(
    "kind, valid_until, researched",
    [
        ("forecast", NOW - timedelta(days=1), True),  # names its date, now passed
        ("forecast", None, False),  # names no date: nothing to settle
        ("reported_fact", NOW - timedelta(days=1), False),
        ("assessment", NOW - timedelta(days=1), False),
        (None, NOW - timedelta(days=1), False),  # unclassified
    ],
)
async def test_outcome_research_is_spent_only_on_a_forecast_that_has_come_due(
    kind, valid_until, researched
):
    data = bundle(kind)
    record, claim = data["record"], data["claim"]
    record.claim_time = NOW - timedelta(days=90)
    record.next_assessment_at = None
    claim.valid_until = valid_until
    claim.stale_after = None
    claim.public_time = claim.ingest_time = claim.created_at = record.claim_time
    claim.is_original = False
    session = Mock()
    session.execute = AsyncMock(
        side_effect=[
            Mock(**{"scalar_one.return_value": 0}),
            Mock(**{"all.return_value": [(record, claim)]}),
            Mock(**{"all.return_value": []}),
        ]
    )
    service = SourceService(session)
    service._portfolio_claim_relevance = AsyncMock(return_value={})
    service._record_claim_assessment_attempt = AsyncMock()
    service.propose_claim_assessment = AsyncMock(
        return_value={
            "assessment": "indeterminate",
            "should_apply": False,
            "applied": False,
            "recommended_research_query": "Did deliveries double?",
        }
    )
    service._run_source_claim_followup_research = AsyncMock(
        return_value={"started": True}
    )

    result = await service.assess_due_source_claims(research_missing_evidence=True)

    assert result["due"] == 1
    assert service._run_source_claim_followup_research.await_count == int(researched)
