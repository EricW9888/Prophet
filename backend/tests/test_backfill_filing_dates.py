"""The SEC filing date backfill fills only empty publication times."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text

from investos.models.evidence import RawEvidence, SourceItem
from investos.models.knowledge import Fact
from investos.models.source import Source
from tests.test_investor_workflows import workflow_session  # noqa: F401

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic/versions/d1f2a3b4c5e6_backfill_sec_filing_publication_time.py"
)


async def _filing(session, url, metadata, public_time=None):
    source = Source(name=f"Backfill {uuid4().hex}", source_type="official")
    session.add(source)
    await session.flush()
    evidence = RawEvidence(
        source_id=source.id,
        source_item_type="filing",
        title="Synthetic filing",
        url=url,
        metadata_json=metadata,
        public_time=public_time,
    )
    session.add(evidence)
    await session.flush()
    item = SourceItem(
        raw_evidence_id=evidence.id,
        source_id=source.id,
        extracted_text="x",
        summary="x",
        processing_status="processed",
    )
    session.add(item)
    await session.flush()
    fact = Fact(
        statement="Synthco has not decided.",
        fact_type="observation",
        source_item_id=item.id,
        tier="hard_fact",
        importance="high",
        directness="primary",
        novelty="breaking",
        contradiction_role="neutral",
        confidence=0.9,
    )
    session.add(fact)
    await session.flush()
    return evidence, fact


async def test_undated_sec_filings_and_their_facts_take_the_acceptance_time(
    monkeypatch, workflow_session  # noqa: F811
):
    sec = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/x-index.htm"
    accepted = {"feed_published_date": "2026-12-01T11:03:49+00:00"}
    undated, undated_fact = await _filing(workflow_session, sec, accepted)
    # Most SEC feed entries carry only "updated", in Eastern time.
    updated_only, updated_fact = await _filing(
        workflow_session,
        sec,
        {"feed_published_date": None, "feed_updated_date": "2026-12-01T06:03:49-05:00"},
    )
    dated, dated_fact = await _filing(
        workflow_session, sec, accepted, datetime(2026, 11, 30, tzinfo=UTC)
    )
    elsewhere, elsewhere_fact = await _filing(
        workflow_session, "https://example.test/filing", accepted
    )

    spec = importlib.util.spec_from_file_location("backfill", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    statements = []
    monkeypatch.setattr(migration.op, "execute", statements.append, raising=False)
    migration.upgrade()
    for statement in statements:
        await workflow_session.execute(text(statement))
    for row in (
        undated,
        undated_fact,
        updated_only,
        updated_fact,
        dated,
        dated_fact,
        elsewhere,
        elsewhere_fact,
    ):
        await workflow_session.refresh(row)

    expected = datetime(2026, 12, 1, 11, 3, 49, tzinfo=UTC)
    assert undated.public_time == expected and undated_fact.public_time == expected
    assert undated.metadata_json["publication_time_source"] == "sec_feed_entry"
    assert updated_only.public_time == expected and updated_fact.public_time == expected
    assert dated.public_time == datetime(2026, 11, 30, tzinfo=UTC)
    assert dated_fact.public_time is None
    assert elsewhere.public_time is None and elsewhere_fact.public_time is None
