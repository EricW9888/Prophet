"""Source receipts shared by market attention and broad research."""

from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings
from investos.models.evidence import (
    RawEvidence,
    ResearchDiscoveryObservation,
    SourceItem,
)
from investos.models.graph import Edge
from investos.models.knowledge import Event
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.services.edgar_intake import (
    edgar_items_administrative,
    is_edgar_current_report,
    is_edgar_routine_filing,
)
from investos.services.evidence_processing import (
    government_publisher_receipt,
    publisher_feed_timing,
)
from investos.services.source_passages import SourcePassageService


def market_event_evidence():
    administrative_filing = and_(
        is_edgar_current_report(RawEvidence.url, RawEvidence.title),
        edgar_items_administrative(RawEvidence.metadata_json),
    )
    return (
        select(Edge.source_id.label("event_id"), RawEvidence.id.label("evidence_id"))
        .select_from(Edge)
        .join(SourceItem, SourceItem.id == Edge.target_id)
        .join(RawEvidence, RawEvidence.id == SourceItem.raw_evidence_id)
        .where(
            Edge.source_type == "event",
            Edge.target_type == "source_item",
            Edge.relationship_type == "extracted_from",
            RawEvidence.url.is_not(None),
            ~func.coalesce(
                is_edgar_routine_filing(
                    RawEvidence.source_item_type, RawEvidence.title
                ),
                False,
            ),
            ~func.coalesce(administrative_filing, False),
        )
    )


def government_release_evidence(now: datetime):
    observation = ResearchDiscoveryObservation
    earliest = now - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS)
    passage = KnowledgeMutation.metadata_json["source_passage"]
    canonical_url = RawEvidence.metadata_json["canonical_source_url"].astext
    return (
        market_event_evidence()
        .join(Event, Event.id == Edge.source_id)
        .join(
            KnowledgeMutation,
            and_(
                KnowledgeMutation.node_type == "event",
                KnowledgeMutation.node_id == Event.id,
                KnowledgeMutation.change_type == "created",
                KnowledgeMutation.source_type == "source_item",
                KnowledgeMutation.source_id == SourceItem.id,
            ),
        )
        .where(
            Event.is_deprecated.is_(False),
            Event.importance.in_(("critical", "high")),
            Event.tier == "hard_fact",
            Event.event_time.between(earliest, now),
            RawEvidence.source_item_type != "filing",
            passage["status"].astext == "bound",
            government_publisher_receipt(
                RawEvidence.id,
                canonical_url,
                observation.observed_at.between(earliest, now),
                or_(
                    RawEvidence.public_time.between(earliest, now),
                    RawEvidence.public_time.is_(None)
                    & publisher_feed_timing(observation),
                ),
            ),
        )
        .add_columns(
            Event.event_time.label("event_time"),
            Event.title.label("title"),
            Event.description.label("description"),
            SourceItem.id.label("source_item_id"),
            RawEvidence.url.label("url"),
            RawEvidence.public_time.label("public_time"),
        )
    )


async def government_release_context(
    session: AsyncSession, now: datetime, *, limit: int
) -> list[dict]:
    releases = government_release_evidence(now).subquery()
    per_document = select(
        releases,
        func.row_number()
        .over(
            partition_by=releases.c.evidence_id,
            order_by=(releases.c.event_time.desc(), releases.c.event_id),
        )
        .label("position"),
    ).subquery()
    rows = (
        await session.execute(
            select(per_document)
            .where(per_document.c.position == 1)
            .order_by(per_document.c.event_time.desc(), per_document.c.evidence_id)
            .limit(limit)
        )
    ).all()
    nodes = [
        {
            "id": row.event_id,
            "type": "event",
            "text": row.description or row.title,
            "source": {"source_item_id": row.source_item_id},
        }
        for row in rows
    ]
    await SourcePassageService(session).attach(nodes)
    return [
        {
            "title": row.title,
            "url": row.url,
            "content": node["source_passage"]["quote_selector"]["exact"],
            "published_date": row.public_time.isoformat() if row.public_time else None,
            "event_date": row.event_time.date().isoformat(),
            "time_basis": "stored_event_date",
            "evidence_id": str(row.evidence_id),
            "content_kind": "bound_source_passage",
            "lane": "Stored government releases",
        }
        for row, node in zip(rows, nodes, strict=True)
        if node["source_passage"]["status"] == "bound"
    ]
