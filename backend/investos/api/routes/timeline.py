from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from investos.config import settings
from investos.db import get_session
from investos.models.catalog import SourceClaimRecord
from investos.models.entity import Security
from investos.models.evidence import (
    RawEvidence,
    ResearchDiscoveryObservation,
    SourceItem,
)
from investos.models.graph import Edge
from investos.models.knowledge import Claim, Event, Fact
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.models.portfolio import Position
from investos.models.source import Source
from investos.schemas.provenance import EvidenceSourceReferenceResponse
from investos.services.edgar_intake import (
    edgar_items_administrative,
    is_edgar_current_report,
    is_edgar_routine_filing,
)
from investos.services.evidence_processing import (
    government_publisher_receipt,
    publisher_feed_timing,
)
from investos.services.evidence_provenance import build_evidence_source_reference
from investos.services.followed_subjects import followed_companies
from investos.services.knowledge_time import (
    CURRENT_WINDOW_DAYS,
    KnowledgeTemporalContext,
    assess_knowledge_time,
    is_legacy_synthetic_event_time,
    supported_fact_event_time,
)
from investos.services.operating_state import OperatingStateService
from investos.services.source_claim_policy import (
    source_claim_due_at,
    source_claim_next_review_at,
)

router = APIRouter(prefix="/timeline", tags=["timeline"])


def _display_time(item, *, now: datetime | None = None) -> tuple[datetime, str]:
    event_time = _effective_event_time(item)
    if isinstance(item, Claim):
        if item.public_time is not None:
            return item.public_time, "published"
        if event_time is not None:
            return event_time, "claim reference date"
    if event_time is not None:
        # A projection dated ahead has not happened yet.
        future = event_time > (now or datetime.now(UTC))
        return event_time, "expected" if future else "happened"
    if getattr(item, "public_time", None) is not None:
        return item.public_time, "published"
    if getattr(item, "ingest_time", None) is not None:
        return item.ingest_time, "ingested"
    return item.created_at, "recorded"


OPEN_OUTCOMES = {"pending", "scheduled", "retry_scheduled"}


def _in_view(view: str, temporal: KnowledgeTemporalContext, outcome: str | None):
    """Which Feed view an item belongs to.

    Needs attention: an outcome review is due, or the item is current,
    scheduled or breaking. An item without a date is not news by that fact
    alone; it is shown there only when it is breaking.
    """
    if view == "all":
        return True
    past = temporal.status in {"historical", "outcome_due"}
    resolved = outcome is not None and outcome not in OPEN_OUTCOMES
    if view == "history":
        return past or resolved
    if view == "briefing" and past:
        return False
    if outcome == "pending":
        return True
    if past or resolved:
        return False
    return temporal.status != "undated" or temporal.novelty == "breaking"


def _effective_event_time(item) -> datetime | None:
    event_time = getattr(item, "event_time", None)
    if isinstance(item, (Fact, Claim)) and is_legacy_synthetic_event_time(
        event_time,
        public_time=getattr(item, "public_time", None),
        ingest_time=getattr(item, "ingest_time", None),
    ):
        return None
    if isinstance(item, Fact):
        # Earlier captures can contain a generated calendar day for a period
        # named only by month, quarter, or year in the retained statement.
        return supported_fact_event_time(
            event_time,
            public_time=item.public_time,
            ingest_time=item.ingest_time,
            date_evidence=item.statement,
        )
    return event_time


def _temporal_context(
    item, *, item_type: str, now: datetime | None = None
) -> KnowledgeTemporalContext:
    text = (
        getattr(item, "statement", None)
        or getattr(item, "description", None)
        or getattr(item, "title", None)
    )
    return assess_knowledge_time(
        text,
        event_time=_effective_event_time(item),
        public_time=getattr(item, "public_time", None),
        ingest_time=getattr(item, "ingest_time", None),
        valid_until=getattr(item, "valid_until", None),
        item_type=item_type,
        now=now,
    )


class TimelineItemResponse(BaseModel):
    id: UUID
    item_type: str  # fact|claim|event
    claim_kind: str | None = None
    text: str
    tier: str
    importance: str | None = None
    directness: str | None = None
    novelty: str | None = None
    contradiction_role: str | None = None
    signal_score: float = 0.0
    subject_name: str | None = None
    subject_id: UUID | None = None
    subject_type: str | None = None
    source_name: str | None = None
    source_type: str | None = None
    sources: list[EvidenceSourceReferenceResponse] = Field(default_factory=list)
    event_time: datetime | None = None
    public_time: datetime | None = None
    ingest_time: datetime | None = None
    display_time: datetime
    display_time_label: str
    temporal_status: str
    temporal_explanation: str
    referenced_years: list[int] = Field(default_factory=list)
    valid_until: datetime | None = None
    outcome_status: str | None = None
    outcome_due_at: datetime | None = None
    outcome_next_review_at: datetime | None = None
    outcome_assessed_at: datetime | None = None
    outcome_notes: str | None = None
    created_at: datetime


class KnowledgeChangeResponse(BaseModel):
    id: UUID
    change_id: UUID | None = None
    node_type: str
    text: str
    change_type: str
    change_source: str = "derived_state"
    changed_at: datetime
    created_at: datetime
    updated_at: datetime
    is_deprecated: bool
    deprecated_reason: str | None = None
    superseded_by_id: UUID | None = None
    reason: str | None = None
    actor: str | None = None
    source_type: str | None = None
    source_id: UUID | None = None
    subject_type: str | None = None
    subject_id: UUID | None = None
    metadata: dict | None = None


class KnowledgeChangeSummaryResponse(BaseModel):
    active_facts: int
    active_claims: int
    active_events: int
    deprecated_facts: int
    deprecated_claims: int
    deprecated_events: int
    changes: list[KnowledgeChangeResponse]


# An item about a company the owner holds or watches outranks an equally
# labelled item about one he does not follow. The model's own labels alone
# saturate (most facts arrive "high" or "critical") and say nothing about him.
# Measured 2026-11-28: 0.15 puts 14 of the top 20 on followed companies and
# keeps 6 critical items about others; 0.2 or more pushed every other out.
FOLLOWED_SUBJECT_BONUS = 0.15
# Your money in an item's subject, as a share of your holdings, raises its
# rank: a third of that share, so the largest position (about 35% today) lifts
# a routine item by about one importance step (medium to high: 0.1125).
EXPOSURE_WEIGHT = 1 / 3
# Attention shows at most this many items from one source document, the same
# number a story shows; one press release cannot crowd out other news.
ITEMS_PER_DOCUMENT = 3

IMPORTANCE_SCORE = {
    "critical": 1.0,
    "high": 0.8,
    "medium": 0.55,
    "low": 0.3,
    "trivial": 0.1,
}

DIRECTNESS_SCORE = {
    "primary": 1.0,
    "secondary": 0.65,
    "tertiary": 0.35,
}

NOVELTY_SCORE = {
    "breaking": 1.0,
    "confirming": 0.55,
    "redundant": 0.2,
    "stale": 0.1,
    "historical": 0.1,
}

CONTRADICTION_BONUS = {
    "contradicts_consensus": 0.25,
    "ambiguous": 0.1,
    "supports_consensus": 0.0,
    "neutral": 0.0,
}


def _fact_signal_score(
    item: Fact | Claim | Event,
    temporal: KnowledgeTemporalContext | None = None,
    *,
    directness: str | None = None,
) -> float:
    """One scale for every item the Feed ranks. An event has no contradiction
    role; its importance, directness and tier come from extraction (#482)."""
    novelty = temporal.novelty if temporal is not None else item.novelty
    contradiction_role = getattr(item, "contradiction_role", "neutral")
    return round(
        (IMPORTANCE_SCORE.get(item.importance, 0.35) * 0.45)
        + (DIRECTNESS_SCORE.get(directness or item.directness, 0.35) * 0.25)
        + (NOVELTY_SCORE.get(novelty, 0.2) * 0.2)
        # Disagreement matters while the news is new: an old or background
        # item that contradicts consensus no longer leads the Feed.
        + CONTRADICTION_BONUS.get(contradiction_role, 0.0)
        * NOVELTY_SCORE.get(novelty, 0.2)
        + (0.1 if item.tier in {"hard_fact", "strong_derived"} else 0.0),
        3,
    )


def _event_signal_score(item: Event) -> float:
    """Events extracted before #482 have no importance; they keep this score."""
    return round(
        (0.8 if item.is_evolving else 0.45)
        + (
            0.15
            if item.event_type in {"earnings", "filing", "guidance", "regulatory"}
            else 0.0
        ),
        3,
    )


def _knowledge_change_type(item: Fact | Claim | Event) -> str:
    if getattr(item, "is_deprecated", False):
        return "deprecated"
    if getattr(item, "updated_at", None) and item.updated_at > item.created_at:
        return "updated"
    return "created"


def _knowledge_change_payload(
    node_type: str,
    item: Fact | Claim | Event,
    *,
    mutation: KnowledgeMutation | None = None,
) -> KnowledgeChangeResponse:
    text = (
        getattr(item, "statement", None)
        or getattr(item, "description", None)
        or getattr(item, "title", "")
    )
    change_type = (
        mutation.change_type if mutation is not None else _knowledge_change_type(item)
    )
    changed_at = (
        mutation.created_at
        if mutation is not None
        else item.updated_at if change_type != "created" else item.created_at
    )
    return KnowledgeChangeResponse(
        id=item.id,
        change_id=mutation.id if mutation is not None else None,
        node_type=node_type,
        text=text,
        change_type=change_type,
        change_source="audit_event" if mutation is not None else "derived_state",
        changed_at=changed_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
        is_deprecated=bool(getattr(item, "is_deprecated", False)),
        deprecated_reason=getattr(item, "deprecated_reason", None),
        superseded_by_id=getattr(item, "superseded_by_id", None),
        reason=mutation.reason if mutation is not None else None,
        actor=mutation.actor if mutation is not None else None,
        source_type=mutation.source_type if mutation is not None else None,
        source_id=mutation.source_id if mutation is not None else None,
        subject_type=mutation.subject_type if mutation is not None else None,
        subject_id=mutation.subject_id if mutation is not None else None,
        metadata=mutation.metadata_json if mutation is not None else None,
    )


def _mutation_tombstone_payload(mutation: KnowledgeMutation) -> KnowledgeChangeResponse:
    metadata = mutation.metadata_json or {}
    label = (
        metadata.get("label")
        or metadata.get("relationship_type")
        or metadata.get("summary")
        or mutation.reason
        or f"{mutation.node_type} {mutation.change_type}"
    )
    if mutation.node_type == "edge" and metadata.get("relationship_type"):
        label = (
            f"{metadata.get('source_type')}:{metadata.get('source_id')} "
            f"{metadata.get('relationship_type')} "
            f"{metadata.get('target_type')}:{metadata.get('target_id')}"
        )
    return KnowledgeChangeResponse(
        id=mutation.node_id,
        change_id=mutation.id,
        node_type=mutation.node_type,
        text=str(label),
        change_type=mutation.change_type,
        change_source="audit_event",
        changed_at=mutation.created_at,
        created_at=mutation.created_at,
        updated_at=mutation.created_at,
        is_deprecated=mutation.change_type
        in {
            "deprecated",
            "deleted",
            "deleted_orphan",
            "deleted_duplicate",
            "deleted_artifact",
            "deleted_unusable",
            "obsoleted_artifact",
            "closed_stale_zero_holding",
            "reset_corrupt",
        },
        deprecated_reason=mutation.reason,
        superseded_by_id=None,
        reason=mutation.reason,
        actor=mutation.actor,
        source_type=mutation.source_type,
        source_id=mutation.source_id,
        subject_type=mutation.subject_type,
        subject_id=mutation.subject_id,
        metadata=metadata,
    )


@dataclass
class _TimelineContextReads:
    sources: dict[
        tuple[UUID, ...], list[tuple[EvidenceSourceReferenceResponse, dict]]
    ] = field(default_factory=dict)
    subjects: dict[tuple[UUID, str], str | None] = field(default_factory=dict)
    # The subject each item was attributed to, by (node type, node id).
    item_subjects: dict[tuple[str, UUID], tuple[UUID, str]] = field(
        default_factory=dict
    )


async def _source_context(
    session: AsyncSession,
    *,
    node_type: str,
    node_id: UUID,
    source_item_id: UUID | None,
    reads: _TimelineContextReads | None = None,
) -> tuple[str | None, list[EvidenceSourceReferenceResponse]]:
    reads = reads if reads is not None else _TimelineContextReads()
    if source_item_id is None:
        source_item_ids = list(
            (
                await session.execute(
                    select(Edge.target_id).where(
                        Edge.source_type == node_type,
                        Edge.source_id == node_id,
                        Edge.target_type == "source_item",
                        Edge.relationship_type == "extracted_from",
                    )
                )
            ).scalars()
        )
    else:
        source_item_ids = [source_item_id]
    if not source_item_ids:
        return None, []

    key = tuple(source_item_ids)
    if key not in reads.sources:
        rows = (
            await session.execute(
                select(SourceItem, RawEvidence, Source)
                .join(RawEvidence, SourceItem.raw_evidence_id == RawEvidence.id)
                .join(Source, RawEvidence.source_id == Source.id)
                .where(SourceItem.id.in_(source_item_ids))
            )
        ).all()
        reads.sources[key] = [
            (
                build_evidence_source_reference(
                    source_item_id=resolved_source_item.id,
                    raw_evidence=raw_evidence,
                    source=source,
                ),
                raw_evidence.metadata_json or {},
            )
            for resolved_source_item, raw_evidence, source in rows
        ]
    contexts = reads.sources[key]
    if not contexts:
        return None, []

    sources = [source for source, _ in contexts]
    subject_name = None
    subject_edge = (
        await session.execute(
            select(Edge.target_type, Edge.target_id)
            .where(
                Edge.source_type == node_type,
                Edge.source_id == node_id,
                Edge.target_type.in_(("entity", "theme")),
                Edge.relationship_type.in_(("supports", "contradicts", "mentions")),
            )
            .order_by(desc(Edge.confidence), Edge.created_at.asc())
            .limit(1)
        )
    ).first()
    raw_subject_type = subject_edge[0] if subject_edge is not None else None
    raw_subject_id = subject_edge[1] if subject_edge is not None else None
    if raw_subject_id is None or raw_subject_type is None:
        for _, metadata in contexts:
            raw_subject_id = metadata.get("subject_id")
            raw_subject_type = metadata.get("subject_type")
            if raw_subject_id and raw_subject_type:
                break
    if raw_subject_id and raw_subject_type:
        try:
            subject_key = (UUID(str(raw_subject_id)), str(raw_subject_type))
            if subject_key not in reads.subjects:
                reads.subjects[subject_key] = await OperatingStateService(
                    session
                ).subject_name(*subject_key)
            subject_name = reads.subjects[subject_key]
            reads.item_subjects[(node_type, node_id)] = subject_key
        except Exception as exc:
            import logging

            logging.getLogger(__name__).exception("Masked failure caught")
            subject_name = None

    return subject_name, sources


async def _knowledge_count(session: AsyncSession, model, deprecated: bool) -> int:
    return int(
        (
            await session.execute(
                select(func.count())
                .select_from(model)
                .where(model.is_deprecated.is_(deprecated))
            )
        ).scalar_one()
    )


async def _node_for_mutation(
    session: AsyncSession,
    mutation: KnowledgeMutation,
) -> Fact | Claim | Event | None:
    model_map = {"fact": Fact, "claim": Claim, "event": Event}
    model = model_map.get(mutation.node_type)
    if model is None:
        return None
    return (
        await session.execute(select(model).where(model.id == mutation.node_id))
    ).scalar_one_or_none()


async def _derived_knowledge_changes(
    session: AsyncSession,
    *,
    limit: int,
    skip: set[tuple[str, UUID]] | None = None,
) -> list[KnowledgeChangeResponse]:
    skip = skip or set()
    raw_changes: list[KnowledgeChangeResponse] = []
    for node_type, model in (("fact", Fact), ("claim", Claim), ("event", Event)):
        rows = (
            (
                await session.execute(
                    select(model)
                    .order_by(desc(model.updated_at), desc(model.created_at))
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        raw_changes.extend(
            _knowledge_change_payload(node_type, item)
            for item in rows
            if (node_type, item.id) not in skip
        )

    raw_changes.sort(key=lambda item: item.changed_at, reverse=True)
    return raw_changes[:limit]


@router.get("/knowledge-changes", response_model=KnowledgeChangeSummaryResponse)
async def get_knowledge_changes(
    limit: int = 30,
    session: AsyncSession = Depends(get_session),
):
    """Recent knowledge lifecycle events with a fallback for pre-ledger rows."""
    audit_rows = (
        (
            await session.execute(
                select(KnowledgeMutation)
                .order_by(desc(KnowledgeMutation.created_at))
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    changes: list[KnowledgeChangeResponse] = []
    seen: set[tuple[str, UUID]] = set()
    for mutation in audit_rows:
        node = await _node_for_mutation(session, mutation)
        if node is None:
            changes.append(_mutation_tombstone_payload(mutation))
        else:
            changes.append(
                _knowledge_change_payload(mutation.node_type, node, mutation=mutation)
            )
        seen.add((mutation.node_type, mutation.node_id))

    if len(changes) < limit:
        changes.extend(
            await _derived_knowledge_changes(
                session,
                limit=limit - len(changes),
                skip=seen,
            )
        )

    changes.sort(key=lambda item: item.changed_at, reverse=True)
    return KnowledgeChangeSummaryResponse(
        active_facts=await _knowledge_count(session, Fact, False),
        active_claims=await _knowledge_count(session, Claim, False),
        active_events=await _knowledge_count(session, Event, False),
        deprecated_facts=await _knowledge_count(session, Fact, True),
        deprecated_claims=await _knowledge_count(session, Claim, True),
        deprecated_events=await _knowledge_count(session, Event, True),
        changes=changes[:limit],
    )


@dataclass(frozen=True)
class _TimelineCandidate:
    node: Fact | Claim | Event
    temporal: KnowledgeTemporalContext
    outcome: SourceClaimRecord | None
    outcome_status: str | None
    due_at: datetime | None
    next_review_at: datetime | None


async def _timeline_candidates_for_rows(
    session: AsyncSession, rows, *, kind: str, view: str, now: datetime
) -> list[_TimelineCandidate]:
    claim_records = {}
    if kind == "claim" and rows:
        claim_records = {
            record.claim_id: record
            for record in await session.scalars(
                select(SourceClaimRecord).where(
                    SourceClaimRecord.claim_id.in_([node.id for node in rows])
                )
            )
        }
    candidates = []
    for node in rows:
        temporal = _temporal_context(node, item_type=kind, now=now)
        outcome = claim_records.get(node.id)
        due_at = source_claim_due_at(outcome, node) if outcome else None
        next_review_at = source_claim_next_review_at(outcome, node) if outcome else None
        outcome_status = outcome.assessment if outcome else None
        if (
            outcome_status == "pending"
            and next_review_at is not None
            and next_review_at > now
        ):
            outcome_status = (
                "retry_scheduled" if next_review_at != due_at else "scheduled"
            )
        if _in_view(view, temporal, outcome_status):
            candidates.append(
                _TimelineCandidate(
                    node, temporal, outcome, outcome_status, due_at, next_review_at
                )
            )
    return candidates


async def _load_timeline_candidates(
    session: AsyncSession,
    query,
    *,
    model,
    kind: str,
    view: str,
    limit: int,
    now: datetime,
) -> list[_TimelineCandidate]:
    order = (desc(model.created_at), desc(model.id))
    if kind == "event" and view in {"attention", "briefing"}:
        # Apply recorded event importance before the candidate limit. Ranking
        # a newest-only slice misses significant events already read earlier.
        order = (
            case(
                IMPORTANCE_SCORE,
                value=model.importance,
                else_=IMPORTANCE_SCORE["medium"],
            ).desc(),
            *order,
        )
    query = query.order_by(*order)
    if view == "all":
        rows = (await session.scalars(query.limit(limit))).all()
        return await _timeline_candidates_for_rows(
            session, rows, kind=kind, view=view, now=now
        )

    if view in {"attention", "briefing"} and kind != "claim":
        # A fact or event with neither a current event date nor a current
        # publication date cannot qualify. Due claims can qualify at any age.
        current_since = now - timedelta(days=CURRENT_WINDOW_DAYS)
        query = query.where(
            or_(model.event_time >= current_since, model.public_time >= current_since)
        )

    # The view predicate uses the shared temporal policy and claim outcomes.
    # Read bounded batches until the window has enough eligible records.
    result = await session.stream_scalars(query.execution_options(yield_per=limit))
    candidates = []
    try:
        async for rows in result.partitions(limit):
            candidates.extend(
                await _timeline_candidates_for_rows(
                    session, rows, kind=kind, view=view, now=now
                )
            )
            if len(candidates) >= limit:
                break
    finally:
        await result.close()
    return candidates[:limit]


RELATIONSHIP_ROLES = ("relationship_subject", "relationship_object")


async def _your_world(session: AsyncSession, followed: list) -> set:
    """The companies held or watched, and every company a cited relationship
    joins to one of them."""
    if not followed:
        return set()
    mine = aliased(Edge)
    other = aliased(Edge)
    shared = (
        select(mine.source_id)
        .join(Claim, Claim.id == mine.source_id)
        .where(
            mine.source_type == "claim",
            mine.target_type == "entity",
            mine.relationship_type.in_(RELATIONSHIP_ROLES),
            mine.target_id.in_(followed),
            Claim.is_deprecated.is_(False),
        )
    )
    related = await session.scalars(
        select(other.target_id)
        .where(
            other.source_type == "claim",
            other.target_type == "entity",
            other.relationship_type.in_(RELATIONSHIP_ROLES),
            other.source_id.in_(shared),
        )
        .distinct()
    )
    return set(followed) | set(related)


async def _exposure_by_entity(session: AsyncSession) -> dict:
    """Each held issuer's measured share of the portfolio."""
    rows = (
        await session.execute(
            select(Security.entity_id, func.sum(Position.market_value))
            .join(Position, Position.security_id == Security.id)
            .where(Position.list_type == "holding", Security.entity_id.is_not(None))
            .group_by(Security.entity_id)
        )
    ).all()
    values = {entity: float(value or 0) for entity, value in rows}
    total = sum(value for value in values.values() if value > 0)
    if total <= 0:
        return {}
    return {entity: value / total for entity, value in values.items() if value > 0}


async def _subjects_by_node(session: AsyncSession, kind: str, node_ids: list) -> dict:
    subjects: dict = {}
    if not node_ids:
        return subjects
    for node_id, entity_id in await session.execute(
        select(Edge.source_id, Edge.target_id).where(
            Edge.source_type == kind,
            Edge.target_type == "entity",
            Edge.source_id.in_(node_ids),
        )
    ):
        subjects.setdefault(node_id, set()).add(entity_id)
    return subjects


def _market_event_receipt(*conditions):
    administrative_filing = and_(
        is_edgar_current_report(RawEvidence.url, RawEvidence.title),
        edgar_items_administrative(RawEvidence.metadata_json),
    )
    return (
        select(1)
        .select_from(Edge)
        .join(SourceItem, SourceItem.id == Edge.target_id)
        .join(RawEvidence, RawEvidence.id == SourceItem.raw_evidence_id)
        .where(
            Edge.source_id == Event.id,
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
            *conditions,
        )
        .exists()
    )


def _confirmed_market_event(now: datetime):
    return and_(
        Event.importance == "critical",
        Event.directness == "primary",
        Event.tier == "hard_fact",
        Event.event_time <= now,
        _market_event_receipt(),
    )


def _current_government_release(now: datetime):
    observation = ResearchDiscoveryObservation
    earliest = now - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS)
    return and_(
        Event.importance.in_(("critical", "high")),
        Event.tier == "hard_fact",
        Event.event_time.between(earliest, now),
        _market_event_receipt(
            RawEvidence.source_item_type != "filing",
            select(1)
            .where(
                KnowledgeMutation.node_type == "event",
                KnowledgeMutation.node_id == Event.id,
                KnowledgeMutation.source_type == "source_item",
                KnowledgeMutation.source_id == SourceItem.id,
                KnowledgeMutation.metadata_json["source_passage"]["status"].astext
                == "bound",
            )
            .correlate(Event, SourceItem)
            .exists(),
            government_publisher_receipt(
                RawEvidence.id,
                RawEvidence.metadata_json["canonical_source_url"].astext,
                observation.observed_at.between(earliest, now),
                or_(
                    RawEvidence.public_time.between(earliest, now),
                    RawEvidence.public_time.is_(None)
                    & publisher_feed_timing(observation),
                ),
            ),
        ),
    )


@router.get("", response_model=list[TimelineItemResponse])
async def get_timeline(
    limit: int = 50,
    item_type: Optional[str] = None,  # fact|claim|event
    view: Literal["all", "attention", "history", "briefing"] = "all",
    session: AsyncSession = Depends(get_session),
):
    """Returns a unified timeline of recent knowledge extracted from evidence.

    ``view`` filters before ``limit``, so a view is never limited to whatever
    happened to rank in the first page of everything.
    """
    if limit <= 0:
        return []
    now = datetime.now(UTC)
    candidates = []
    publisher_release_ids = set()
    followed = [entity.id for entity, _ in await followed_companies(session)]
    # With nothing followed yet, everything stays eligible.
    world = await _your_world(session, followed) if view == "attention" else set()
    exposure = (
        await _exposure_by_entity(session) if view in {"attention", "history"} else {}
    )
    for kind, model in (("event", Event), ("fact", Fact), ("claim", Claim)):
        if item_type not in (None, kind):
            continue
        newest = select(model).where(model.is_deprecated.is_(False))
        publisher_rows = []
        if kind == "event" and view in {"attention", "briefing"}:
            publisher_rows = await _load_timeline_candidates(
                session,
                newest.where(_current_government_release(now)),
                model=model,
                kind=kind,
                view=view,
                limit=limit,
                now=now,
            )
            publisher_release_ids = {row.node.id for row in publisher_rows}
        if world:
            # Keep portfolio and broad market context. A confirmed critical
            # event can also earn attention before a portfolio link is known.
            issuers = select(Security.entity_id).where(Security.entity_id.is_not(None))
            relevant = model.id.in_(
                select(Edge.source_id).where(
                    Edge.source_type == kind,
                    or_(
                        and_(
                            Edge.target_type == "entity",
                            or_(
                                Edge.target_id.in_(world),
                                Edge.target_id.not_in(issuers),
                            ),
                        ),
                        Edge.target_type == "theme",
                    ),
                )
            )
            if kind == "event":
                relevant = or_(relevant, _confirmed_market_event(now))
            newest = newest.where(relevant)
        about_followed = (
            select(Edge.source_id)
            .where(
                Edge.source_type == kind,
                Edge.target_type == "entity",
                Edge.target_id.in_(followed),
            )
            .distinct()
        )
        followed_ids = set()
        if followed:
            # The newest items about followed companies are candidates even
            # when general intake is busier.
            followed_rows = await _load_timeline_candidates(
                session,
                newest.where(model.id.in_(about_followed)),
                model=model,
                kind=kind,
                view=view,
                limit=limit,
                now=now,
            )
            followed_ids = {row.node.id for row in followed_rows}
        else:
            followed_rows = []
        general_rows = await _load_timeline_candidates(
            session, newest, model=model, kind=kind, view=view, limit=limit, now=now
        )
        if followed and general_rows:
            followed_ids |= set(
                await session.scalars(
                    about_followed.where(
                        Edge.source_id.in_([row.node.id for row in general_rows])
                    )
                )
            )
        seen_nodes: set = set()
        subjects = (
            await _subjects_by_node(
                session,
                kind,
                [row.node.id for row in publisher_rows + followed_rows + general_rows],
            )
            if exposure
            else {}
        )
        for row in publisher_rows + followed_rows + general_rows:
            node = row.node
            if node.id in seen_nodes:
                continue
            seen_nodes.add(node.id)
            display_time, label = _display_time(node, now=now)
            item_exposure = max(
                (exposure.get(entity, 0.0) for entity in subjects.get(node.id, ())),
                default=0.0,
            )
            score = (
                (
                    _event_signal_score(node)
                    if isinstance(node, Event) and not node.importance
                    else _fact_signal_score(
                        node,
                        row.temporal,
                        directness=(
                            "primary" if node.id in publisher_release_ids else None
                        ),
                    )
                )
                + (
                    FOLLOWED_SUBJECT_BONUS
                    if view != "briefing" and node.id in followed_ids
                    else 0.0
                )
                + EXPOSURE_WEIGHT * item_exposure
            )
            candidates.append((score, display_time, kind, label, row))

    # Rank before reading receipt and subject detail. Enrichment is still
    # required for the deduplication key, so stop only after enough unique rows.
    # "all" is the Newest view: the order Prophet received items, so new
    # arrivals are always on top (2026-12-02: a ranked "all" put an afternoon
    # filing's boilerplate first and intake looked stopped).
    if view == "all":
        candidates.sort(key=lambda row: row[4].node.created_at, reverse=True)
    else:
        candidates.sort(
            key=lambda row: (row[4].node.id in publisher_release_ids, row[0], row[1]),
            reverse=True,
        )
    items = []
    reads = _TimelineContextReads()
    seen: set[tuple[str, str, str | None, str | None]] = set()
    per_document: dict = {}
    for score, display_time, kind, display_label, row in candidates:
        node, temporal = row.node, row.temporal
        event = isinstance(node, Event)
        text = (node.description or node.title) if event else node.statement
        subject, sources = await _source_context(
            session,
            node_type=kind,
            node_id=node.id,
            source_item_id=None if event else node.source_item_id,
            reads=reads,
        )
        source = sources[0] if sources else None
        subject_id, subject_type = reads.item_subjects.get(
            (kind, node.id), (None, None)
        )
        source_name = source.source_name if source else None
        fingerprint = (kind, text.strip().lower(), subject, source_name)
        if fingerprint in seen:
            continue
        document = source.raw_evidence_id if source else None
        if (
            view in {"attention", "briefing"}
            and document is not None
            and per_document.get(document, 0) >= ITEMS_PER_DOCUMENT
        ):
            continue
        seen.add(fingerprint)
        if document is not None:
            per_document[document] = per_document.get(document, 0) + 1
        outcome = row.outcome
        outcome_status = row.outcome_status
        items.append(
            TimelineItemResponse(
                id=node.id,
                item_type=kind,
                claim_kind=node.claim_kind if isinstance(node, Claim) else None,
                text=text,
                tier="event" if event else node.tier,
                importance=(
                    (node.importance or ("high" if node.is_evolving else "medium"))
                    if event
                    else node.importance
                ),
                directness=(
                    "primary"
                    if node.id in publisher_release_ids
                    else ((node.directness or "primary") if event else node.directness)
                ),
                novelty=temporal.novelty,
                contradiction_role="neutral" if event else node.contradiction_role,
                signal_score=score,
                subject_name=subject,
                subject_id=subject_id,
                subject_type=subject_type,
                source_name=source_name,
                source_type=source.source_type if source else None,
                sources=sources,
                event_time=_effective_event_time(node),
                public_time=node.public_time,
                ingest_time=node.ingest_time,
                display_time=display_time,
                display_time_label=display_label,
                temporal_status=temporal.status,
                temporal_explanation=temporal.explanation,
                referenced_years=list(temporal.referenced_years),
                valid_until=node.valid_until,
                outcome_status=outcome_status,
                outcome_due_at=row.due_at,
                outcome_next_review_at=(
                    row.next_review_at
                    if outcome_status in {"pending", "scheduled", "retry_scheduled"}
                    else None
                ),
                outcome_assessed_at=outcome.assessment_time if outcome else None,
                outcome_notes=outcome.notes if outcome else None,
                created_at=node.created_at,
            )
        )
        if len(items) >= limit:
            break
    return items
