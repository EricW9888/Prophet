"""An outcome is judged by later evidence from somewhere other than the claim's own document."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from investos.config import settings
from investos.models.catalog import SourceClaimRecord
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.graph import Edge
from investos.models.knowledge import Claim, Event, Fact
from investos.models.source import Source
from investos.models.theme import Theme
from investos.services.source import SourceService


@pytest.fixture
async def session():
    engine = create_async_engine(settings.SQLALCHEMY_DATABASE_URI, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(bind=connection, expire_on_commit=False) as active:
            yield active
        if transaction.is_active:
            await transaction.rollback()
    await engine.dispose()


async def _document(session, source, title):
    evidence = RawEvidence(source_id=source.id, source_item_type="news", title=title)
    session.add(evidence)
    await session.flush()
    item = SourceItem(
        raw_evidence_id=evidence.id,
        source_id=source.id,
        extracted_text=title,
        processing_status="processed",
    )
    session.add(item)
    await session.flush()
    return item


def _fact(statement, item):
    return Fact(
        statement=statement,
        fact_type="observation",
        confidence=0.9,
        source_item_id=item.id,
        tier="hard_fact",
        importance="high",
        directness="primary",
        novelty="breaking",
        contradiction_role="neutral",
        promotion_eligible=True,
        target_horizon="near_term",
    )


async def test_a_claims_own_document_is_not_its_later_evidence(session) -> None:
    source = Source(name=f"independence-{uuid4().hex}.example", source_type="news")
    session.add(source)
    await session.flush()
    own = await _document(session, source, "Guidance and the reasons for it")
    other = await _document(session, source, "The quarter as reported")
    subject = Theme(name=f"Independence {uuid4().hex}", status="monitoring")
    session.add(subject)
    await session.flush()

    same_document = _fact("Guidance implies 15% growth.", own)
    later_report = _fact("Reported growth was 12%.", other)
    own_event = Event(
        title="Guidance issued",
        description="From the same release.",
        event_type="guidance",
    )
    session.add_all([same_document, later_report, own_event])
    await session.flush()
    session.add_all(
        [
            Edge(
                source_type=kind,
                source_id=node.id,
                target_type="theme",
                target_id=subject.id,
                relationship_type="supports",
            )
            for kind, node in (
                ("fact", same_document),
                ("fact", later_report),
                ("event", own_event),
            )
        ]
        + [
            Edge(
                source_type="event",
                source_id=own_event.id,
                target_type="source_item",
                target_id=own.id,
                relationship_type="extracted_from",
            )
        ]
    )
    await session.flush()
    subjects = [{"subject_type": "theme", "subject_id": str(subject.id)}]
    service = SourceService(session)

    everything = await service.follow_up_graph_evidence(
        subjects=subjects, after_time=None
    )
    independent = await service.follow_up_graph_evidence(
        subjects=subjects, after_time=None, exclude_source_items={own.id}
    )

    assert {node["id"] for node in everything} == {
        str(same_document.id),
        str(later_report.id),
        str(own_event.id),
    }
    assert [node["id"] for node in independent] == [str(later_report.id)]


def _claim(statement, item):
    return Claim(
        statement=statement,
        claim_type="source_claim",
        confidence=0.7,
        source_item_id=item.id,
        tier="weak_signal",
        importance="medium",
        directness="primary",
        novelty="breaking",
        contradiction_role="neutral",
        promotion_eligible=False,
        target_horizon="near_term",
    )


async def test_verdicts_confirmed_only_by_their_own_document_are_reopened(
    session,
) -> None:
    """The migration's own SQL, run on synthetic records."""
    path = (
        Path(__file__).resolve().parents[1]
        / "alembic/versions/f3a4b5c6d7e8_reopen_self_confirmed_claim_verdicts.py"
    )
    spec = importlib.util.spec_from_file_location("reopen_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    source = Source(name=f"reopen-{uuid4().hex}.example", source_type="news")
    session.add(source)
    await session.flush()
    own = await _document(session, source, "Guidance")
    other = await _document(session, source, "Results")
    self_confirmed = _claim("Growth will reach 15%.", own)
    also_checked = _claim("Margins will widen.", own)
    same_document = _fact("Guidance implies 15% growth.", own)
    later_report = _fact("Margins widened.", other)
    session.add_all([self_confirmed, also_checked, same_document, later_report])
    await session.flush()
    now = datetime.now(UTC)
    reopened = SourceClaimRecord(
        source_id=source.id,
        claim_id=self_confirmed.id,
        claim_time=now,
        assessment="correct",
        assessment_time=now,
        notes="Confirmed.",
        assessment_evidence=[same_document.id],
        assessment_attempt_count=1,
    )
    kept = SourceClaimRecord(
        source_id=source.id,
        claim_id=also_checked.id,
        claim_time=now,
        assessment="correct",
        assessment_time=now,
        assessment_evidence=[same_document.id, later_report.id],
        assessment_attempt_count=1,
    )
    session.add_all([reopened, kept])
    await session.flush()

    connection = await session.connection()
    await connection.exec_driver_sql(migration.REOPEN)
    await session.refresh(reopened)
    await session.refresh(kept)

    assert reopened.assessment == "pending"
    assert reopened.assessment_attempt_count == 0
    assert reopened.assessment_evidence is None
    superseded = reopened.assessment_metadata["superseded_verdict"]
    assert superseded["assessment"] == "correct"
    assert superseded["notes"] == "Confirmed."
    assert superseded["assessment_evidence"] == [str(same_document.id)]
    assert kept.assessment == "correct"
