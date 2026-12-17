"""Disclosure text is conditional by the reader's own claim type (#330)."""

import importlib.util
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from investos.models.catalog import SourceClaimRecord
from investos.models.knowledge import (
    DISCLOSURE_CLAIM_TYPE,
    Claim,
    is_disclosure_claim_type,
)
from investos.services.source import NOT_TESTABLE
from investos.workers.extraction import ExtractionWorker
from tests.test_extraction_retention import extraction_payload
from tests.test_investor_workflows import workflow_session  # noqa: F401
from tests.test_source_relationships import source_fixture

PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic/versions/b2d4f6a8c0e1_classify_disclosure_claims.py"
)
spec = importlib.util.spec_from_file_location("disclosure_migration", PATH)
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)


def test_the_migration_uses_the_same_rule_and_note():
    assert migration.DISCLOSURE_CLAIM_TYPE == DISCLOSURE_CLAIM_TYPE
    assert migration.NOT_TESTABLE == NOT_TESTABLE


@pytest.mark.parametrize(
    "claim_type, disclosure",
    [
        ("risk_factor", True),
        ("Risk_Factors ", True),
        ("risk_disclosure", True),
        ("forward_looking_disclaimer", True),
        ("safe_harbor", True),
        ("risk_warning", True),
        # A judgment about a risk can be a forecast ("will likely reject").
        ("risk_assessment", False),
        ("regulatory_risk", False),
        ("guidance", False),
        (None, False),
    ],
)
def test_only_disclosure_types_are_matched(claim_type, disclosure):
    assert is_disclosure_claim_type(claim_type) is disclosure


async def stored_claim(session, claim_type, kind, assessment):
    _evidence, item = await source_fixture(session, "Synthetic disclosure.")
    now = datetime.now(UTC)
    claim = Claim(
        source_item_id=item.id,
        statement=f"Synthetic {claim_type} {uuid4().hex}",
        claim_type=claim_type,
        claim_kind=kind,
        confidence=0.7,
        tier="credible_interpretation",
        importance="medium",
        directness="direct",
        novelty="new",
        contradiction_role="neutral",
        created_at=now,
    )
    session.add(claim)
    await session.flush()
    record = SourceClaimRecord(
        source_id=item.source_id,
        claim_id=claim.id,
        claim_time=now,
        assessment=assessment,
    )
    session.add(record)
    await session.flush()
    return claim, record


async def test_migration_closes_pending_disclosures_and_keeps_given_verdicts(
    workflow_session,  # noqa: F811
):
    session = workflow_session
    pending = await stored_claim(session, "risk_factor", "forecast", "pending")
    judged = await stored_claim(session, "risk_disclosure", "assessment", "correct")
    forecast = await stored_claim(session, "regulatory_risk", "forecast", "pending")

    connection = await session.connection()
    await connection.execute(migration.CLOSE)
    await connection.execute(migration.CLASSIFY)
    for row in (*pending, *judged, *forecast):
        await session.refresh(row)

    claim, record = pending
    assert claim.claim_kind == "conditional"
    assert record.assessment == "indeterminate" and record.notes == NOT_TESTABLE
    assert record.next_assessment_at is None
    claim, record = judged
    assert claim.claim_kind == "conditional"
    assert record.assessment == "correct"  # a given verdict is not rewritten
    claim, record = forecast
    assert claim.claim_kind == "forecast" and record.assessment == "pending"

    await connection.execute(migration.REOPEN)
    await session.refresh(pending[1])
    assert pending[1].assessment == "pending" and pending[1].notes is None
    await session.rollback()


async def test_the_reader_treats_disclosure_types_as_conditional(
    workflow_session, monkeypatch  # noqa: F811
):
    subject = f"Synthetic issuer {uuid4().hex}"
    payload = extraction_payload(subject)
    claim = deepcopy(payload["claims"][1])
    # The model called it a forecast; its own type says it is a risk factor.
    claim.update(
        statement="Supply delays could harm the business in 2027.",
        claim_type="risk_factor",
        claim_kind="forecast",
    )
    payload["claims"] = [claim]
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
    evidence, item = await source_fixture(session, "Synthetic risk factors")
    evidence.is_processed = False
    evidence.raw_content_ref = "synthetic/risk.txt"
    evidence.public_time = datetime(2026, 6, 7, 14, tzinfo=UTC)
    evidence.ingest_time = datetime(2026, 6, 7, 14, 1, tzinfo=UTC)
    item.processing_status = "extraction_pending"
    worker = ExtractionWorker(session)
    worker.storage.get_object = AsyncMock(
        return_value=b"Supply delays could harm the business in 2027."
    )

    await worker.process_evidence(evidence.id)

    stored = (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).one()
    assert stored.claim_kind == "conditional"
    assert stored.valid_until is None
    assert (
        await session.scalar(
            select(SourceClaimRecord.id).where(SourceClaimRecord.claim_id == stored.id)
        )
    ) is None
    await session.rollback()
