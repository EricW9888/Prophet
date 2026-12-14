"""Synthetic material events for discovery-order tests."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from investos.models.evidence import RawEvidence, SourceItem
from investos.models.graph import Edge
from investos.models.knowledge import Event
from investos.models.source import Source


async def material_event(session, entity_id, *, researched=False):
    """A confirmed critical event about a company, received or researched."""
    now = datetime.now(UTC)
    source = Source(name=f"Synthetic desk {uuid4().hex[:6]}", source_type="news")
    session.add(source)
    await session.flush()
    evidence = RawEvidence(
        source_id=source.id,
        source_item_type="web_research" if researched else "news",
        title="Synthetic development",
        url=f"https://news.example.test/{uuid4().hex}",
        metadata_json={"operation_id": str(uuid4())} if researched else {},
    )
    session.add(evidence)
    await session.flush()
    item = SourceItem(
        raw_evidence_id=evidence.id,
        source_id=source.id,
        processing_status="processed",
        extracted_text="The company signed a definitive agreement.",
    )
    event = Event(
        title="Synthetic definitive agreement",
        event_type="acquisition",
        event_time=now - timedelta(hours=2),
        public_time=now - timedelta(hours=2),
        importance="critical",
        directness="primary",
        tier="hard_fact",
    )
    session.add_all([item, event])
    await session.flush()
    session.add_all(
        [
            Edge(
                source_type="event",
                source_id=event.id,
                target_type="source_item",
                target_id=item.id,
                relationship_type="extracted_from",
            ),
            Edge(
                source_type="event",
                source_id=event.id,
                target_type="entity",
                target_id=entity_id,
                relationship_type="mentions",
            ),
        ]
    )
    await session.flush()
