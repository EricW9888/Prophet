"""Portfolio history marks evidence about the portfolio's companies, nothing else."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.graph import Edge
from investos.models.knowledge import Fact
from investos.models.portfolio import Position
from investos.services.portfolio_history import PortfolioHistoryService
from tests.test_investor_workflows import source_records, workflow_session  # noqa: F401


async def test_only_evidence_about_held_companies_marks_the_history(workflow_session):
    session = workflow_session
    raw, _ = await source_records(session)
    now = datetime.now(UTC)
    held = Entity(name=f"Synthetic Held {uuid4().hex[:6]}", entity_type="company")
    session.add(held)
    await session.flush()
    security = Security(
        entity_id=held.id,
        ticker=f"SH{uuid4().hex[:4].upper()}",
        asset_class="equity",
        instrument_type="common_stock",
    )
    session.add(security)
    await session.flush()
    session.add(
        Position(
            security_id=security.id,
            direction="long",
            list_type="holding",
            quantity=1,
            market_value=10,
        )
    )

    def evidence(title, **extra):
        return RawEvidence(
            source_id=raw.source_id,
            source_item_type="news",
            title=title,
            ingest_time=now - timedelta(hours=1),
            **extra,
        )

    about = evidence("Held company signs a supply agreement")
    unrelated = evidence("How to apologize to your partner")
    own_filing = evidence(
        "10-Q - SYNTHETIC HELD INC", metadata_json={"entity_id": str(held.id)}
    )
    session.add_all([about, unrelated, own_filing])
    await session.flush()
    item = SourceItem(raw_evidence_id=about.id, source_id=raw.source_id)
    session.add(item)
    await session.flush()
    fact = Fact(
        statement="The company signed a supply agreement.",
        fact_type="operational",
        source_item_id=item.id,
        confidence=0.8,
        tier="hard_fact",
        importance="medium",
        directness="primary",
        novelty="new",
        contradiction_role="neutral",
    )
    session.add(fact)
    await session.flush()
    session.add(
        Edge(
            source_type="fact",
            source_id=fact.id,
            target_type="entity",
            target_id=held.id,
            relationship_type="about",
        )
    )
    await session.flush()

    events, _ = await PortfolioHistoryService(session)._events(
        [], now - timedelta(days=1), now
    )
    research = {event.label for event in events if event.kind == "research"}

    assert "Held company signs a supply agreement" in research
    assert "10-Q - SYNTHETIC HELD INC" in research
    assert "How to apologize to your partner" not in research
