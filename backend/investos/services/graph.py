from __future__ import annotations

import re
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from itertools import zip_longest
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import (
    and_,
    case,
    column,
    desc,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    union_all,
    values,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from investos.models.catalog import (
    HistoricalEpisode,
    SourceProfile,
    SourceTrustProfile,
    SourceValueProfile,
)
from investos.models.conclusion import ConclusionState
from investos.models.coverage import CoverageMap, UnresolvedQuestion
from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.fundamental import FundamentalMetric
from investos.models.graph import Edge
from investos.models.knowledge import Claim, Event, Fact
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.models.lesson import Lesson, LessonObservation
from investos.models.market_setup import MarketSetupSignal
from investos.models.portfolio import Position
from investos.models.profile import Profile
from investos.models.review import ReviewQueueItem
from investos.models.shadow import ExperimentResult, ShadowAction, ShadowExperiment
from investos.models.source import Source
from investos.models.theme import Theme
from investos.schemas.graph import (
    GraphBusinessEvidence,
    GraphCitationResponse,
    GraphConnectionResponse,
    GraphNeighborhoodResponse,
    GraphNodeDetailResponse,
    GraphNodeLayoutItem,
    GraphRelationResponse,
    GraphSearchResultResponse,
    GraphSubjectKindCount,
    GraphSubjectListItem,
    GraphSubjectListResponse,
    GraphWebEdgeResponse,
    GraphWebNodeResponse,
)
from investos.services.canonical_state import CanonicalStateService
from investos.services.evidence_provenance import build_evidence_source_reference
from investos.services.graph_registry import durable_graph_model_map
from investos.services.knowledge_time import supported_fact_event_time
from investos.services.sec_industry import company_name_key
from investos.services.shadow_metrics import result_metrics
from investos.services.source import SourceService
from investos.services.source_assessment_state import (
    assessment_note_available,
    trust_assessment_available,
    value_assessment_available,
)
from investos.services.source_passages import SourcePassageService, text_digest

CONVERSATION_SOURCE_NAME = "Prophet Agent Conversation"
SYNTHETIC_PORTFOLIO_ID = UUID("00000000-0000-0000-0000-000000000000")
PORTFOLIO_WEB_SEED_LIMIT = 40
EXPANDED_WEB_SEED_LIMIT = 100
WEB_NEIGHBORHOOD_DEPTH = 2
WEB_NEIGHBORHOOD_LIMIT = 20
# Companies named together in at least this many stored facts, claims or events
# are linked on the map, keeping each company's strongest links (six degrees).
# A link needs at least two items naming both subjects. An item naming more
# than SHARED_EVIDENCE_MAX_SUBJECTS subjects is a list, not a relationship.
SHARED_EVIDENCE_MIN_ITEMS = 2
SHARED_EVIDENCE_MAX_SUBJECTS = 4
SHARED_EVIDENCE_LINKS_PER_SUBJECT = 6
# Companies on the map in the same industry link to that industry's
# best-connected member, so an industry reads as one group (not a hairball).
EXPLICIT_NODE_EDGE_LIMIT = 40
CLAIM_ENDPOINT_ROLES = ("relationship_subject", "relationship_object")

# Internal job/run labels that leaked into the entity table as if they were
# real subjects. They are pipeline bookkeeping, not knowledge, and should never
# surface as graph nodes.
_ARTIFACT_LABEL_RE = re.compile(
    r"^\s*(auto research|autonomous reflection|autonomous discovery)\s*:",
    re.IGNORECASE,
)
_RECLASSIFIED_THEME_DESCRIPTION = (
    "Reclassified from a generic topic label that was previously stored as an entity."
)


_IDENTIFIER_NAME_RE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)+")
_NAME_ABBREVIATIONS = {
    word: word.upper()
    for word in (
        "ai",
        "ebit",
        "ebitda",
        "eps",
        "etf",
        "ev",
        "fcf",
        "fy",
        "gaap",
        "ipo",
        "pe",
        "q1",
        "q2",
        "q3",
        "q4",
        "roa",
        "roe",
        "roic",
        "sec",
        "ttm",
        "us",
    )
} | {"qoq": "QoQ", "yoy": "YoY"}


# A conclusion without a summary yet is named by its stance, in words.
STANCE_LABELS = {
    "bullish": "Bullish view",
    "bearish": "Bearish view",
    "neutral": "Neutral view",
    "uncertain": "Uncertain view",
    "no_view": "No view yet",
}


def readable_name(name: str | None) -> str | None:
    """Turn an identifier-style name (``customer_deposits_qoq``) into words.

    Extraction stores some metric and setup names as identifiers and others
    as written. Written names are returned unchanged.
    """
    if not name or not _IDENTIFIER_NAME_RE.fullmatch(name):
        return name
    words = [_NAME_ABBREVIATIONS.get(word, word) for word in name.split("_")]
    first = words[0]
    words[0] = (
        first
        if first in _NAME_ABBREVIATIONS.values()
        else first[:1].upper() + first[1:]
    )
    return " ".join(words)


def _is_artifact_label(label: str | None) -> bool:
    return bool(label) and bool(_ARTIFACT_LABEL_RE.match(label or ""))


async def _top_per_key(
    session: AsyncSession,
    model,
    key_column,
    keys,
    order_by: list,
    limit: int,
    *filters,
    join=None,
) -> dict[Any, list[Any]]:
    """Rows of ``model`` per key, ordered and limited as a per-key query would be."""
    keys = list(dict.fromkeys(keys))
    if not keys:
        return {}
    rank = (
        func.row_number().over(partition_by=key_column, order_by=order_by).label("rank")
    )
    inner = select(model, key_column.label("batch_key"), rank)
    if join is not None:
        inner = inner.join(*join)
    inner = inner.where(key_column.in_(keys), *filters).subquery()
    row = aliased(model, inner)
    statement = (
        select(row, inner.c.batch_key)
        .where(inner.c.rank <= limit)
        .order_by(inner.c.batch_key, inner.c.rank)
    )
    grouped: dict[Any, list[Any]] = {}
    for item, key in (await session.execute(statement)).all():
        grouped.setdefault(key, []).append(item)
    return grouped


def _merge_top(items: list[Any], sort_key, limit: int) -> list[Any]:
    """Merge per-condition top lists as one ``ORDER BY ... DESC`` query would.

    PostgreSQL sorts NULL first in descending order, so a missing value ranks
    above any present one.
    """
    unique = list({item.id: item for item in items}.values())

    def descending(item):
        return tuple(
            part
            for value in sort_key(item)
            for part in (value is None, value if value is not None else 0)
        )

    return sorted(unique, key=descending, reverse=True)[:limit]


def _shadow_experiments_holding(
    experiments: list[ShadowExperiment], security_ids: set[str]
) -> list[ShadowExperiment]:
    if not security_ids:
        return []
    matched = [
        experiment
        for experiment in experiments
        if any(
            position.get("security_id") in security_ids
            for position in (experiment.initial_portfolio_state_json or {}).get(
                "positions"
            )
            or []
        )
    ]
    return matched[:6]


class _NeighborhoodReads:
    """Reuse overlapping seed reads within one graph request."""

    def __init__(self, service: GraphService):
        self.service = service
        self.nodes: dict[str, Any] = {}
        self.layers: dict[str, str] = {}
        self.autonomy: dict[str, bool] = {}
        self.adjacency: dict[str, list[GraphWebEdgeResponse]] = {}
        self.explicit_edges: dict[tuple[str, UUID], list[Edge]] = {}
        self.conclusions: dict[tuple[str, UUID], ConclusionState | None] = {}
        self.coverage_maps: dict[tuple[str, UUID], CoverageMap | None] = {}
        self.siblings: dict[UUID, list[tuple[str, UUID, str, float, str]]] = {}
        self.event_source_items: dict[UUID, list[SourceItem]] = {}
        self.entity_rows: dict[UUID, dict[str, list[Any]]] = {}
        self.recent_shadow_experiments: list[ShadowExperiment] | None = None

    async def node(self, node_type: str, node_id: UUID | str):
        key = self.service._node_key(node_type, node_id)
        if key not in self.nodes:
            self.nodes[key] = await self.service._load_node(node_type, node_id)
        return self.nodes[key]

    async def prefetch_nodes(self, keys: list[str]) -> None:
        pending: dict[str, set[UUID]] = {}
        for key in keys:
            if key in self.nodes:
                continue
            node_type, _, value = key.partition(":")
            if node_type == "portfolio":
                continue
            try:
                node_id = UUID(value)
            except ValueError:
                continue
            pending.setdefault(node_type, set()).add(node_id)

        models = durable_graph_model_map()
        dependencies = []
        for node_type, ids in pending.items():
            model = Position if node_type == "position" else models.get(node_type)
            if model is None:
                continue
            statement = select(model).where(model.id.in_(ids))
            if node_type == "position":
                statement = statement.options(
                    selectinload(Position.security).selectinload(Security.entity)
                )
            rows = {
                node.id: node
                for node in await self.service.session.scalars(statement)
                if not getattr(node, "is_deprecated", False)
            }
            for node_id in ids:
                self.nodes[self.service._node_key(node_type, node_id)] = rows.get(
                    node_id
                )
            for node in rows.values():
                if node_type == "source_item":
                    dependencies.append(f"raw_evidence:{node.raw_evidence_id}")
                elif node_type == "raw_evidence":
                    dependencies.append(f"source:{node.source_id}")
                elif getattr(node, "source_item_id", None):
                    dependencies.append(f"source_item:{node.source_item_id}")
            if node_type == "entity":
                profiles = await self.service.session.scalars(
                    select(Profile).where(
                        Profile.subject_type == "entity", Profile.subject_id.in_(ids)
                    )
                )
                autonomous = {}
                ambiguous = set()
                for profile in profiles:
                    if profile.subject_id in autonomous:
                        ambiguous.add(profile.subject_id)
                    autonomous[profile.subject_id] = profile.is_autonomous
                # Duplicate profiles retain the existing single-row validation
                # when admitted, rather than selecting an arbitrary profile.
                for node_id in ids - ambiguous:
                    self.autonomy[f"entity:{node_id}"] = bool(autonomous.get(node_id))
            if node_type in {"entity", "theme"}:
                await self.prefetch_subject_state(
                    [(node_type, node_id) for node_id in ids]
                )
        if dependencies:
            await self.prefetch_nodes(dependencies)

    async def layer(self, node_type: str, node) -> str:
        key = self.service._node_key(node_type, node.id)
        if key not in self.layers:
            self.layers[key] = await self.service._node_layer(
                node_type, node, reads=self
            )
        return self.layers[key]

    async def is_autonomous(self, node_type: str, node) -> bool:
        key = self.service._node_key(node_type, node.id)
        if key not in self.autonomy:
            self.autonomy[key] = await self.service._node_is_autonomous(node_type, node)
        return self.autonomy[key]

    async def prefetch_edges(self, frontier: list[tuple[str, UUID | str]]) -> None:
        pending = [
            (node_type, node_id)
            for node_type, node_id in frontier
            if isinstance(node_id, UUID)
            and (node_type, node_id) not in self.explicit_edges
            and self.service._node_key(node_type, node_id) not in self.adjacency
        ]
        if len(pending) > 1:
            self.explicit_edges.update(
                await self.service._explicit_edges_for_nodes(pending)
            )

    async def prefetch_subject_state(self, subjects: list[tuple[str, UUID]]) -> None:
        subjects = [subject for subject in subjects if subject not in self.conclusions]
        if not subjects:
            return
        conclusions = await self.service.canonical.conclusions_for_subjects(subjects)
        coverage_maps = await self.service.canonical.coverage_maps_for_subjects(
            subjects
        )
        self.conclusions.update({key: conclusions.get(key) for key in subjects})
        self.coverage_maps.update({key: coverage_maps.get(key) for key in subjects})

    async def prefetch_synthetic(self, frontier: list[tuple[str, UUID | str]]) -> None:
        """Batch the per-node reads behind synthetic connections for a frontier.

        Each batched query returns, per key, the rows (same filters, order and
        limit) that the single-node helpers would read one node at a time.
        """
        pending = [
            (node_type, node_id)
            for node_type, node_id in frontier
            if isinstance(node_id, UUID)
            and self.service._node_key(node_type, node_id) not in self.adjacency
        ]
        events = [
            node_id
            for node_type, node_id in pending
            if node_type == "event" and node_id not in self.event_source_items
        ]
        if events:
            await self._prefetch_event_source_items(events)
        source_item_ids: set[UUID] = set()
        for node_type, node_id in pending:
            node = self.nodes.get(self.service._node_key(node_type, node_id))
            if node is None:
                continue
            if node_type == "event":
                source_item_ids.update(
                    item.id for item in self.event_source_items.get(node_id, [])[:2]
                )
            elif node_type in {
                "fact",
                "claim",
                "fundamental_metric",
                "market_setup_signal",
            } and getattr(node, "source_item_id", None):
                source_item_ids.add(node.source_item_id)
        missing = [item for item in source_item_ids if item not in self.siblings]
        if missing:
            self.siblings.update(
                await self.service._sibling_evidence_candidates_for(missing)
            )
        entities = [
            node_id
            for node_type, node_id in pending
            if node_type == "entity"
            and node_id not in self.entity_rows
            and self.nodes.get(self.service._node_key(node_type, node_id)) is not None
        ]
        if entities:
            await self.prefetch_subject_state([("entity", item) for item in entities])
            await self._prefetch_entity_rows(entities)

    async def _prefetch_event_source_items(self, event_ids: list[UUID]) -> None:
        session = self.service.session
        edges = (
            await session.scalars(
                select(Edge).where(
                    Edge.source_type == "event",
                    Edge.source_id.in_(event_ids),
                    Edge.target_type == "source_item",
                )
            )
        ).all()
        target_ids = {edge.target_id for edge in edges}
        items = (
            {
                item.id: item
                for item in await session.scalars(
                    select(SourceItem).where(SourceItem.id.in_(target_ids))
                )
            }
            if target_ids
            else {}
        )
        grouped: dict[UUID, list[SourceItem]] = {item: [] for item in event_ids}
        for edge in edges:
            item = items.get(edge.target_id)
            if item is not None:
                grouped[edge.source_id].append(item)
        self.event_source_items.update(grouped)

    async def _prefetch_entity_rows(self, entity_ids: list[UUID]) -> None:
        session = self.service.session
        coverage_by_entity = {
            entity_id: self.coverage_maps.get(("entity", entity_id))
            for entity_id in entity_ids
        }
        conclusions = {
            entity_id: self.conclusions.get(("entity", entity_id))
            for entity_id in entity_ids
        }
        questions = await _top_per_key(
            session,
            UnresolvedQuestion,
            UnresolvedQuestion.coverage_map_id,
            [item.id for item in coverage_by_entity.values() if item],
            [desc(UnresolvedQuestion.urgency), desc(UnresolvedQuestion.created_at)],
            6,
            UnresolvedQuestion.status.in_(["open", "investigating"]),
        )
        review_order = [
            desc(ReviewQueueItem.priority_score),
            desc(ReviewQueueItem.created_at),
        ]
        entity_reviews = await _top_per_key(
            session,
            ReviewQueueItem,
            ReviewQueueItem.item_id,
            entity_ids,
            review_order,
            8,
            ReviewQueueItem.item_type == "entity",
        )
        conclusion_reviews = await _top_per_key(
            session,
            ReviewQueueItem,
            ReviewQueueItem.item_id,
            [item.id for item in conclusions.values() if item],
            review_order,
            8,
            ReviewQueueItem.item_type == "conclusion",
        )
        positions = await _top_per_key(
            session,
            Position,
            Security.entity_id,
            entity_ids,
            [desc(Position.market_value), desc(Position.added_at)],
            6,
            Position.list_type.in_(["holding", "watchlist", "considering"]),
            join=(Security, Position.security_id == Security.id),
        )
        metric_order = [
            desc(FundamentalMetric.as_of),
            desc(FundamentalMetric.public_time),
            desc(FundamentalMetric.created_at),
        ]
        metric_live = FundamentalMetric.is_deprecated.is_(False)
        metrics_by_entity = await _top_per_key(
            session,
            FundamentalMetric,
            FundamentalMetric.entity_id,
            entity_ids,
            metric_order,
            8,
            metric_live,
        )
        metrics_by_subject = await _top_per_key(
            session,
            FundamentalMetric,
            FundamentalMetric.subject_id,
            entity_ids,
            metric_order,
            8,
            metric_live,
            FundamentalMetric.subject_type == "entity",
        )
        setup_order = [
            desc(MarketSetupSignal.public_time),
            desc(MarketSetupSignal.created_at),
        ]
        setup_live = MarketSetupSignal.is_deprecated.is_(False)
        setups_by_entity = await _top_per_key(
            session,
            MarketSetupSignal,
            MarketSetupSignal.entity_id,
            entity_ids,
            setup_order,
            6,
            setup_live,
        )
        setups_by_subject = await _top_per_key(
            session,
            MarketSetupSignal,
            MarketSetupSignal.subject_id,
            entity_ids,
            setup_order,
            6,
            setup_live,
            MarketSetupSignal.subject_type == "entity",
        )
        security_ids: dict[UUID, set[str]] = {item: set() for item in entity_ids}
        for security in await session.scalars(
            select(Security).where(Security.entity_id.in_(entity_ids))
        ):
            security_ids[security.entity_id].add(str(security.id))
        if self.recent_shadow_experiments is None and any(security_ids.values()):
            self.recent_shadow_experiments = (
                await self.service._recent_shadow_experiments()
            )

        for entity_id in entity_ids:
            coverage = coverage_by_entity[entity_id]
            conclusion = conclusions[entity_id]
            self.entity_rows[entity_id] = {
                "questions": questions.get(coverage.id, []) if coverage else [],
                "reviews": _merge_top(
                    entity_reviews.get(entity_id, [])
                    + (conclusion_reviews.get(conclusion.id, []) if conclusion else []),
                    lambda item: (item.priority_score, item.created_at),
                    8,
                ),
                "positions": positions.get(entity_id, []),
                "metrics": _merge_top(
                    metrics_by_entity.get(entity_id, [])
                    + metrics_by_subject.get(entity_id, []),
                    lambda item: (item.as_of, item.public_time, item.created_at),
                    8,
                ),
                "setups": _merge_top(
                    setups_by_entity.get(entity_id, [])
                    + setups_by_subject.get(entity_id, []),
                    lambda item: (item.public_time, item.created_at),
                    6,
                ),
                "experiments": _shadow_experiments_holding(
                    self.recent_shadow_experiments or [], security_ids[entity_id]
                ),
            }

    async def edges(
        self, node_type: str, node_id: UUID | str, node
    ) -> list[GraphWebEdgeResponse]:
        key = self.service._node_key(node_type, node_id)
        if key not in self.adjacency:
            self.adjacency[key] = await self.service._web_edges_touching_node(
                node_type=node_type,
                node_id=node_id,
                node=node,
                reads=self,
                explicit=(
                    self.explicit_edges.pop((node_type, node_id), None)
                    if isinstance(node_id, UUID)
                    else None
                ),
            )
        return self.adjacency[key]


class GraphService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.canonical = CanonicalStateService(session)

    async def get_node_detail(
        self, *, node_type: str, node_id: UUID | str
    ) -> GraphNodeDetailResponse | None:
        node = await self._load_node(node_type, node_id)
        if node is None:
            return None
        citations = await self._citations_for_node(node_type, node)
        connections = await self._connections_for_node(
            node_type=node_type, node_id=node_id
        )
        attachment = await self._portfolio_attachment_summary(
            node_type=node_type,
            node_id=node_id,
            node=node,
            connections=connections,
        )
        relevance = self._calculate_relevance(node_type, node, attachment)
        passage = await self._source_passage_for_node(
            node_type, node_id, node, citations
        )
        properties = await self._node_properties(node_type, node_id, node, attachment)
        business_evidence = (
            await self._business_evidence(node.id)
            if node_type == "entity"
            and node.entity_type == "company"
            and not str(properties.get("profile_business_model") or "").strip()
            else []
        )
        return GraphNodeDetailResponse(
            id=node_id,
            node_type=node_type,
            label=self._node_label(node_type, node),
            layer=await self._node_layer(node_type, node),
            body=self._node_body(node_type, node),
            source_passage=passage,
            tier=getattr(node, "tier", None),
            created_at=getattr(node, "created_at", None),
            is_autonomous=await self._node_is_autonomous(node_type, node),
            properties=properties,
            business_evidence=business_evidence,
            relevance=relevance,
            relevance_reasoning=self._generate_relevance_reasoning(
                node_type,
                node,
                relevance,
                attachment,
                connections=connections,
                citations=citations,
            ),
            citations=citations,
            connections=connections,
        )

    async def _business_evidence(self, entity_id: UUID) -> list[GraphBusinessEvidence]:
        rows = await self.session.execute(
            select(Fact, SourceItem.id, RawEvidence, Source)
            .join(Edge, Edge.source_id == Fact.id)
            .join(SourceItem, SourceItem.id == Fact.source_item_id)
            .join(RawEvidence, RawEvidence.id == SourceItem.raw_evidence_id)
            .join(Source, Source.id == RawEvidence.source_id)
            .where(
                Edge.source_type == "fact",
                Edge.target_type == "entity",
                Edge.target_id == entity_id,
                Edge.relationship_type == "supports",
                Fact.fact_type.in_(("business_model", "business_segmentation")),
                Fact.is_deprecated.is_(False),
                Fact.superseded_by_id.is_(None),
                or_(Fact.valid_until.is_(None), Fact.valid_until > datetime.now(UTC)),
            )
            .order_by(
                Fact.is_verified.desc(),
                (Fact.fact_type == "business_model").desc(),
                Fact.created_at.desc(),
                Fact.id.desc(),
            )
            .limit(8)
        )
        evidence: list[GraphBusinessEvidence] = []
        seen: set[str] = set()
        for fact, item_id, raw, source in rows:
            statement = self._compact_body(fact.statement, max_chars=600)
            if not statement or statement in seen:
                continue
            citation = self._build_graph_citation(raw, source, item_id)
            if citation.is_system:
                continue
            seen.add(statement)
            evidence.append(
                GraphBusinessEvidence(
                    fact_id=fact.id,
                    statement=statement,
                    is_verified=fact.is_verified,
                    citation=citation,
                )
            )
            if len(evidence) == 2:
                break
        return evidence

    async def _source_passage_for_node(
        self, node_type, node_id, node, citations
    ) -> dict | None:
        if node_type not in {"fact", "claim", "event"}:
            return None
        descriptor = {
            "id": node_id,
            "type": node_type,
            "text": getattr(node, "statement", None)
            or getattr(node, "description", None)
            or getattr(node, "title", None)
            or "",
            "sources": [citation.model_dump() for citation in citations],
        }
        await SourcePassageService(self.session).attach([descriptor])
        return descriptor.get("source_passage")

    async def list_subjects(
        self,
        *,
        kind: str | None = None,
        sort: Literal["connected", "recent", "name"] = "connected",
        offset: int = 0,
        limit: int = 20,
    ) -> GraphSubjectListResponse:
        """Page through every stored subject (entity or theme).

        Connections are counted over all stored relationships, not over the
        records a map happens to have loaded. Links that only say two records
        came from the same document are not counted, as on the map.
        """
        offset = max(0, offset)
        limit = max(1, min(limit, 100))
        counted = Edge.relationship_type != "shares_source_context"
        ends = union_all(
            select(
                Edge.source_type.label("node_type"),
                Edge.source_id.label("node_id"),
                Edge.created_at.label("at"),
            ).where(counted, Edge.source_type.in_(("entity", "theme"))),
            select(
                Edge.target_type.label("node_type"),
                Edge.target_id.label("node_id"),
                Edge.created_at.label("at"),
            ).where(counted, Edge.target_type.in_(("entity", "theme"))),
        ).subquery()
        degree = (
            select(
                ends.c.node_type,
                ends.c.node_id,
                func.count().label("connections"),
                func.max(ends.c.at).label("last_connected_at"),
            )
            .group_by(ends.c.node_type, ends.c.node_id)
            .subquery()
        )

        def rows(node_type: str, model, kind_column):
            return (
                select(
                    literal(node_type).label("node_type"),
                    model.id.label("node_id"),
                    model.name.label("label"),
                    kind_column.label("kind"),
                    func.coalesce(degree.c.connections, 0).label("connections"),
                    degree.c.last_connected_at,
                )
                .select_from(model)
                .outerjoin(
                    degree,
                    and_(
                        degree.c.node_type == node_type,
                        degree.c.node_id == model.id,
                    ),
                )
            )

        subjects = union_all(
            rows("entity", Entity, func.coalesce(Entity.entity_type, "entity")),
            rows("theme", Theme, literal("theme")),
        ).subquery()
        kinds = (
            await self.session.execute(
                select(subjects.c.kind, func.count())
                .group_by(subjects.c.kind)
                .order_by(desc(func.count()), subjects.c.kind)
            )
        ).all()
        chosen = select(subjects)
        if kind:
            chosen = chosen.where(subjects.c.kind == kind)
        chosen = chosen.subquery()
        total = int(
            await self.session.scalar(select(func.count()).select_from(chosen)) or 0
        )
        order = {
            "connected": (desc(chosen.c.connections),),
            "recent": (desc(chosen.c.last_connected_at).nulls_last(),),
            "name": (),
        }[sort]
        page = (
            await self.session.execute(
                select(chosen)
                .order_by(
                    *order,
                    func.lower(chosen.c.label),
                    chosen.c.node_id,
                )
                .offset(offset)
                .limit(limit)
            )
        ).all()
        return GraphSubjectListResponse(
            total=total,
            kinds=[GraphSubjectKindCount(kind=k, count=int(n)) for k, n in kinds],
            items=[
                GraphSubjectListItem(
                    node_type=row.node_type,
                    node_id=row.node_id,
                    label=row.label,
                    kind=row.kind,
                    connections=int(row.connections),
                    last_connected_at=row.last_connected_at,
                )
                for row in page
            ],
        )

    async def search_nodes(
        self,
        *,
        query: str,
        limit: int = 20,
    ) -> list[GraphSearchResultResponse]:
        """Search durable graph nodes through their user-facing text fields."""
        search = " ".join((query or "").split())
        if len(search) < 2:
            return []

        capped_limit = max(1, min(limit, 50))
        pattern = f"%{search}%"
        definitions = (
            (
                "market_setup_signal",
                MarketSetupSignal,
                (
                    MarketSetupSignal.signal_name,
                    MarketSetupSignal.setup_context,
                    MarketSetupSignal.investment_relevance,
                ),
                (MarketSetupSignal.is_deprecated.is_(False),),
            ),
            (
                "fundamental_metric",
                FundamentalMetric,
                (
                    FundamentalMetric.metric_name,
                    FundamentalMetric.value_text,
                    FundamentalMetric.investment_relevance,
                ),
                (FundamentalMetric.is_deprecated.is_(False),),
            ),
            ("fact", Fact, (Fact.statement,), (Fact.is_deprecated.is_(False),)),
            ("claim", Claim, (Claim.statement,), (Claim.is_deprecated.is_(False),)),
            (
                "event",
                Event,
                (Event.title, Event.description),
                (Event.is_deprecated.is_(False),),
            ),
            ("entity", Entity, (Entity.name, Entity.description), ()),
            ("theme", Theme, (Theme.name, Theme.description), ()),
            (
                "unresolved_question",
                UnresolvedQuestion,
                (UnresolvedQuestion.question_text,),
                (UnresolvedQuestion.status != "obsolete",),
            ),
            (
                "conclusion",
                ConclusionState,
                (ConclusionState.current_thesis_summary,),
                (),
            ),
            ("lesson", Lesson, (Lesson.title, Lesson.summary), ()),
            (
                "historical_episode",
                HistoricalEpisode,
                (
                    HistoricalEpisode.name,
                    HistoricalEpisode.description,
                    HistoricalEpisode.dominant_channel,
                    HistoricalEpisode.notes,
                ),
                (),
            ),
            ("source_item", SourceItem, (SourceItem.summary,), ()),
            (
                "raw_evidence",
                RawEvidence,
                (RawEvidence.display_title, RawEvidence.title),
                (),
            ),
            ("source", Source, (Source.name,), ()),
            ("shadow_experiment", ShadowExperiment, (ShadowExperiment.name,), ()),
        )

        candidates: list[tuple[int, datetime, str, object]] = []
        normalized_search = search.casefold()
        # A ticker finds its company.
        for entity in (
            await self.session.scalars(
                select(Entity)
                .join(Security, Security.entity_id == Entity.id)
                .where(func.upper(Security.ticker) == search.upper())
            )
        ).all():
            candidates.append(
                (
                    -1,
                    getattr(entity, "created_at", None)
                    or datetime.min.replace(tzinfo=UTC),
                    "entity",
                    entity,
                )
            )
        for node_type, model, text_fields, filters in definitions:
            statement = select(model).where(
                or_(*(field.ilike(pattern) for field in text_fields)),
                *filters,
            )
            # Exact, then prefix, then contained matches of the main text come
            # first; a per-type limit must not cut the best match for newer ones.
            main = text_fields[0]
            match_quality = case(
                (func.lower(main) == normalized_search, 0),
                (main.ilike(f"{search}%"), 1),
                (main.ilike(pattern), 2),
                else_=3,
            )
            created_at = getattr(model, "created_at", None)
            # Within a quality, shorter text is the closer match.
            statement = statement.order_by(
                match_quality,
                func.length(main),
                *((desc(created_at),) if created_at is not None else ()),
            )
            rows = (
                (await self.session.execute(statement.limit(capped_limit)))
                .scalars()
                .all()
            )
            for node in rows:
                label = self._node_label(node_type, node)
                normalized_label = " ".join(label.casefold().split())
                # "Tesla, Inc." is an exact match for "tesla": legal suffixes
                # and punctuation do not count (the SEC matching rule).
                same_company = (
                    node_type == "entity"
                    and company_name_key(label) == company_name_key(search)
                    and bool(company_name_key(search))
                )
                label_rank = (
                    0
                    if normalized_label == normalized_search or same_company
                    else (
                        1
                        if normalized_label.startswith(normalized_search)
                        else 2 if normalized_search in normalized_label else 3
                    )
                )
                candidates.append(
                    (
                        label_rank,
                        getattr(node, "created_at", None)
                        or datetime.min.replace(tzinfo=UTC),
                        node_type,
                        node,
                    )
                )

        # Subjects (companies, themes) lead at equal match quality.
        # Then the closest match: the shortest label ("Tesla, Inc." before
        # "Tesla Energy Storage Business").
        subject_first = {"entity": 0, "theme": 1}
        candidates.sort(
            key=lambda item: (
                item[0],
                subject_first.get(item[2], 2),
                len(self._node_label(item[2], item[3]) or ""),
                -item[1].timestamp(),
            )
        )
        results: list[GraphSearchResultResponse] = []
        seen: set[str] = set()
        for _rank, created_at, node_type, node in candidates:
            node_id = getattr(node, "id", None)
            key = self._node_key(node_type, node_id)
            if node_id is None or key in seen:
                continue
            seen.add(key)
            results.append(
                GraphSearchResultResponse(
                    node_type=node_type,
                    node_id=node_id,
                    label=self._node_label(node_type, node),
                    subtitle=self._node_subtitle(node_type, node),
                    layer=await self._node_layer(node_type, node),
                    created_at=created_at,
                )
            )
            if len(results) >= capped_limit:
                break
        return results

    async def get_neighborhood(
        self,
        *,
        node_type: str,
        node_id: UUID | str,
        depth: int = 3,
        limit: int = 60,
        include_system_nodes: bool = False,
        _reads: _NeighborhoodReads | None = None,
        _include_layouts: bool = True,
    ) -> GraphNeighborhoodResponse | None:
        reads = _reads if _reads is not None else _NeighborhoodReads(self)
        root = await reads.node(node_type, node_id)
        if root is None:
            return None
        root_key = self._node_key(node_type, node_id)
        node_map: OrderedDict[str, GraphWebNodeResponse] = OrderedDict()
        node_map[root_key] = GraphWebNodeResponse(
            key=root_key,
            id=node_id,
            node_type=node_type,
            label=self._node_label(node_type, root),
            layer=await reads.layer(node_type, root),
            subtitle=self._node_subtitle(node_type, root),
            tier=getattr(root, "tier", None),
            created_at=getattr(root, "created_at", None),
            is_root=True,
            is_autonomous=await reads.is_autonomous(node_type, root),
        )
        edge_map: OrderedDict[UUID, GraphWebEdgeResponse] = OrderedDict()
        # Prophet's notes annotate nodes already in view. They take no place in
        # the view's budget and the walk does not continue through them, so
        # showing them can only add to the map, never push a company out.
        note_map: OrderedDict[str, GraphWebNodeResponse] = OrderedDict()
        frontier: list[tuple[str, UUID | str]] = [(node_type, node_id)]
        effective_depth = max(1, min(depth, 4))
        for _level in range(effective_depth):
            await reads.prefetch_edges(frontier)
            await reads.prefetch_synthetic(frontier)
            neighbors = []
            branches = []
            for current_type, current_id in frontier:
                current = await reads.node(current_type, current_id)
                if current is not None:
                    edges = await reads.edges(current_type, current_id, current)
                    neighbors.extend(edges)
                    branches.append((self._node_key(current_type, current_id), edges))
            if len(node_map) < limit or include_system_nodes:
                await reads.prefetch_nodes(
                    [
                        key
                        for edge in neighbors
                        for key in (edge.source_key, edge.target_key)
                    ]
                )
            next_frontier: list[tuple[str, UUID | str]] = []
            # Share the bounded view across this breadth-first frontier. A large
            # first branch must not consume every slot before its siblings run.
            for wave in zip_longest(*(edges for _, edges in branches)):
                for branch_index, edge in enumerate(wave):
                    if edge is None:
                        continue
                    current_key = branches[branch_index][0]
                    if edge.id not in edge_map:
                        edge_map[edge.id] = edge
                    other_type = (
                        edge.target_key.split(":", 1)[0]
                        if edge.source_key == current_key
                        else edge.source_key.split(":", 1)[0]
                    )
                    try:
                        other_id = (
                            UUID(edge.target_key.split(":", 1)[1])
                            if edge.source_key == current_key
                            else UUID(edge.source_key.split(":", 1)[1])
                        )
                    except (ValueError, IndexError):
                        continue
                    other_key = self._node_key(other_type, other_id)
                    if other_key in node_map or other_key in note_map:
                        continue
                    full = len(node_map) >= limit
                    if full and not include_system_nodes:
                        continue
                    other_node = await reads.node(other_type, other_id)
                    if other_node is None:
                        continue

                    layer = await reads.layer(other_type, other_node)
                    other_label = self._node_label(other_type, other_node)
                    if layer == "system" or _is_artifact_label(other_label):
                        if include_system_nodes and len(note_map) < limit:
                            note_map[other_key] = GraphWebNodeResponse(
                                key=other_key,
                                id=other_id,
                                node_type=other_type,
                                label=other_label,
                                layer=layer,
                                subtitle=self._node_subtitle(other_type, other_node),
                                tier=getattr(other_node, "tier", None),
                                created_at=getattr(other_node, "created_at", None),
                                is_root=False,
                                is_autonomous=await reads.is_autonomous(
                                    other_type, other_node
                                ),
                            )
                        continue
                    if full:
                        continue

                    node_map[other_key] = GraphWebNodeResponse(
                        key=other_key,
                        id=other_id,
                        node_type=other_type,
                        label=other_label,
                        layer=layer,
                        subtitle=self._node_subtitle(other_type, other_node),
                        tier=getattr(other_node, "tier", None),
                        created_at=getattr(other_node, "created_at", None),
                        is_root=False,
                        is_autonomous=await reads.is_autonomous(other_type, other_node),
                    )
                    next_frontier.append((other_type, other_id))
            frontier = next_frontier
            if not frontier or len(node_map) >= limit:
                break

        node_map.update(note_map)
        node_keys = set(node_map.keys())
        for edge_id, edge in list(edge_map.items()):
            if edge.source_key not in node_keys or edge.target_key not in node_keys:
                edge_map.pop(edge_id, None)

        await self._project_source_relationships(node_map, edge_map, reads=reads)

        if _include_layouts:
            await self._attach_layouts(node_map)

        return GraphNeighborhoodResponse(
            root_key=root_key,
            depth=effective_depth,
            nodes=list(node_map.values()),
            edges=list(edge_map.values()),
        )

    async def get_workspace_web(
        self,
        *,
        scope: Literal["portfolio", "expanded"],
        include_system_nodes: bool = False,
    ) -> GraphNeighborhoodResponse | None:
        from investos.services.profile import ProfileService

        expanded = scope == "expanded"
        profiles = await ProfileService(self.session).list_seed_profiles(
            show_all=expanded
        )
        portfolio_profile = next(
            (profile for profile in profiles if profile.subject_type == "portfolio"),
            None,
        )
        preferred_root = (
            self._node_key("portfolio", portfolio_profile.subject_id)
            if portfolio_profile
            else None
        )
        seeds: list[tuple[str, UUID]] = []
        # Holdings are always part of the map; "everything" adds to them.
        if portfolio_profile:
            seeds.append(("portfolio", portfolio_profile.subject_id))
        holding_ids = await self.session.scalars(
            select(Position.id)
            .where(Position.list_type == "holding")
            .order_by(Position.id)
            .limit(PORTFOLIO_WEB_SEED_LIMIT)
        )
        seeds.extend(("position", holding_id) for holding_id in holding_ids)
        seed_limit = EXPANDED_WEB_SEED_LIMIT if expanded else PORTFOLIO_WEB_SEED_LIMIT
        seeds.extend(
            (profile.subject_type, profile.subject_id)
            for profile in profiles[:seed_limit]
        )

        reads = _NeighborhoodReads(self)
        seeds = list(dict.fromkeys(seeds))
        await reads.prefetch_nodes([self._node_key(*seed) for seed in seeds])
        await reads.prefetch_edges(seeds)
        await reads.prefetch_subject_state(
            [seed for seed in seeds if seed[0] in {"entity", "theme"}]
        )
        await reads.prefetch_synthetic(seeds)
        seed_edges = []
        for node_type, node_id in seeds:
            node = await reads.node(node_type, node_id)
            if node is not None:
                seed_edges.extend(await reads.edges(node_type, node_id, node))
        await reads.prefetch_nodes(
            [key for edge in seed_edges for key in (edge.source_key, edge.target_key)]
        )
        neighborhoods = []
        for node_type, node_id in seeds:
            neighborhood = await self.get_neighborhood(
                node_type=node_type,
                node_id=node_id,
                depth=WEB_NEIGHBORHOOD_DEPTH,
                limit=WEB_NEIGHBORHOOD_LIMIT,
                include_system_nodes=include_system_nodes,
                _reads=reads,
                _include_layouts=False,
            )
            if neighborhood is not None:
                neighborhoods.append(neighborhood)
        if not neighborhoods:
            return None

        # Keep diagnostic roots out of the investment overview when there is a
        # real knowledge or portfolio root, as in the individual seed views.
        usable = [item for item in neighborhoods if item.nodes[0].layer != "system"]
        usable = usable or neighborhoods
        nodes: OrderedDict[str, GraphWebNodeResponse] = OrderedDict()
        edges: dict[tuple[UUID, str, str, str], GraphWebEdgeResponse] = {}
        for item in usable:
            for node in item.nodes:
                nodes.setdefault(node.key, node)
            for edge in item.edges:
                edges.setdefault(
                    (edge.id, edge.source_key, edge.target_key, edge.relationship_type),
                    edge,
                )
        root_key = (
            preferred_root
            if preferred_root in nodes
            else next(
                (node.key for node in nodes.values() if node.node_type == "portfolio"),
                usable[0].root_key,
            )
        )
        for node in nodes.values():
            node.is_root = node.key == root_key
        edge_projection = OrderedDict((edge.id, edge) for edge in edges.values())
        await self._project_source_relationships(nodes, edge_projection, reads=reads)
        await self._project_shared_evidence(nodes, edge_projection)
        await self._attach_layouts(nodes)
        return GraphNeighborhoodResponse(
            root_key=root_key,
            depth=WEB_NEIGHBORHOOD_DEPTH,
            nodes=list(nodes.values()),
            edges=list(edge_projection.values()),
        )

    async def _project_shared_evidence(
        self,
        nodes: dict[str, GraphWebNodeResponse],
        edges: dict[UUID, GraphWebEdgeResponse],
    ) -> list[GraphWebEdgeResponse]:
        """Link companies on the map that stored evidence names together.

        Facts, claims or events about both companies connect them. Pairs
        sharing at least SHARED_EVIDENCE_MIN_ITEMS focused items (each naming
        at most SHARED_EVIDENCE_MAX_SUBJECTS subjects) are linked, each company
        keeping its strongest SHARED_EVIDENCE_LINKS_PER_SUBJECT links. Like
        claim projections, nothing is stored: the link exists while the
        evidence does.
        """
        by_id = {
            str(node.id): key
            for key, node in nodes.items()
            if node.node_type == "entity"
        }
        if len(by_id) < 2:
            return []
        ids = [UUID(value) for value in by_id]
        first, second = aliased(Edge), aliased(Edge)
        evidence_types = ("fact", "claim", "event")
        focused = (
            select(Edge.source_type, Edge.source_id)
            .where(
                Edge.source_type.in_(evidence_types),
                Edge.target_type == "entity",
            )
            .group_by(Edge.source_type, Edge.source_id)
            .having(
                func.count(func.distinct(Edge.target_id))
                <= SHARED_EVIDENCE_MAX_SUBJECTS
            )
            .subquery()
        )
        shared = func.count(func.distinct(first.source_id)).label("shared")
        rows = (
            await self.session.execute(
                select(first.target_id, second.target_id, shared)
                .join(
                    second,
                    (second.source_type == first.source_type)
                    & (second.source_id == first.source_id),
                )
                .join(
                    focused,
                    (focused.c.source_type == first.source_type)
                    & (focused.c.source_id == first.source_id),
                )
                .where(
                    first.source_type.in_(evidence_types),
                    first.target_type == "entity",
                    second.target_type == "entity",
                    first.target_id.in_(ids),
                    second.target_id.in_(ids),
                    first.target_id < second.target_id,
                )
                .group_by(first.target_id, second.target_id)
                .having(shared >= SHARED_EVIDENCE_MIN_ITEMS)
                .order_by(desc(shared))
            )
        ).all()
        kept: dict[str, int] = {}
        projected = []
        for left, right, count in rows:
            left_key, right_key = by_id[str(left)], by_id[str(right)]
            if (
                kept.get(left_key, 0) >= SHARED_EVIDENCE_LINKS_PER_SUBJECT
                or kept.get(right_key, 0) >= SHARED_EVIDENCE_LINKS_PER_SUBJECT
            ):
                continue
            kept[left_key] = kept.get(left_key, 0) + 1
            kept[right_key] = kept.get(right_key, 0) + 1
            edge_id = self._synthetic_edge_id(
                source_type="entity",
                source_id=left,
                target_type="entity",
                target_id=right,
                relationship_type="mentioned_together",
            )
            edge = GraphWebEdgeResponse(
                id=edge_id,
                source_key=left_key,
                target_key=right_key,
                relationship_type="mentioned_together",
                confidence=min(1.0, count / 10),
                shared_evidence_count=int(count),
            )
            edges[edge_id] = edge
            projected.append(edge)
        return projected

    async def _project_source_relationships(
        self,
        nodes: dict[str, GraphWebNodeResponse],
        edges: dict[UUID, GraphWebEdgeResponse],
        *,
        reads: _NeighborhoodReads | None = None,
    ) -> list[GraphWebEdgeResponse]:
        """Expose a direct view of an admitted, cited two-endpoint assertion.

        The claim remains authoritative; its projection disappears when the
        claim is withdrawn or outside the admitted view. No second durable
        relationship is written that could outlive the source assertion.
        """
        roles: dict[str, dict[str, set[str]]] = {}
        for edge in list(edges.values()):
            if edge.source_key not in nodes or edge.target_key not in nodes:
                continue
            if nodes[edge.source_key].node_type != "claim":
                continue
            if edge.relationship_type in CLAIM_ENDPOINT_ROLES:
                role = edge.relationship_type.removeprefix("relationship_")
                roles.setdefault(edge.source_key, {}).setdefault(role, set()).add(
                    edge.target_key
                )
        if not roles:
            return []
        reads = reads or _NeighborhoodReads(self)
        await reads.prefetch_nodes(list(roles))
        bindings = await SourcePassageService(self.session).creation_bindings(
            [UUID(str(nodes[key].id)) for key in roles]
        )
        projected = []
        for key, endpoints in roles.items():
            if set(endpoints) != {"subject", "object"}:
                continue
            if any(len(values) != 1 for values in endpoints.values()):
                continue
            claim = await reads.node("claim", nodes[key].id)
            if (
                claim is None
                or claim.is_deprecated
                or not claim.claim_type.startswith("relationship:")
            ):
                continue
            binding = bindings.get(("claim", str(claim.id)))
            if binding and (
                binding.get("status") != "bound"
                or binding.get("assertion_hash") != text_digest(claim.statement)
                or binding.get("source_item_id") != str(claim.source_item_id)
            ):
                continue
            source_key, target_key = next(iter(endpoints["subject"])), next(
                iter(endpoints["object"])
            )
            if source_key == target_key:
                continue
            predicate = claim.claim_type.removeprefix("relationship:")
            edge_id = self._synthetic_edge_id(
                source_type=nodes[source_key].node_type,
                source_id=nodes[source_key].id,
                target_type=nodes[target_key].node_type,
                target_id=nodes[target_key].id,
                relationship_type=f"{predicate}:{claim.id}",
            )
            edge = GraphWebEdgeResponse(
                id=edge_id,
                source_key=source_key,
                target_key=target_key,
                relationship_type=predicate,
                confidence=float(claim.confidence or 0),
                supporting_claim_id=claim.id,
                supporting_claim_verified=bool(claim.is_verified),
            )
            edges[edge_id] = edge
            projected.append(edge)
        return projected

    async def compare_nodes(
        self,
        *,
        node_a_type: str,
        node_a_id: UUID | str,
        node_b_type: str,
        node_b_id: UUID | str,
    ) -> GraphRelationResponse | None:
        node_a = await self._load_node(node_a_type, node_a_id)
        node_b = await self._load_node(node_b_type, node_b_id)
        if node_a is None or node_b is None:
            return None

        key_a = self._node_key(node_a_type, node_a_id)
        key_b = self._node_key(node_b_type, node_b_id)
        connections_a = await self._connections_for_node(
            node_type=node_a_type, node_id=node_a_id
        )
        connections_b = await self._connections_for_node(
            node_type=node_b_type, node_id=node_b_id
        )
        neighbors_a = {
            self._node_key(item.node_type, item.node_id): item for item in connections_a
        }
        neighbors_b = {
            self._node_key(item.node_type, item.node_id): item for item in connections_b
        }
        shared_keys = [key for key in neighbors_a.keys() if key in neighbors_b.keys()][
            :8
        ]

        direct_edges = (
            (
                await self.session.execute(
                    select(Edge)
                    .where(
                        or_(
                            (
                                (Edge.source_type == node_a_type)
                                & (Edge.source_id == node_a_id)
                                & (Edge.target_type == node_b_type)
                                & (Edge.target_id == node_b_id)
                            ),
                            (
                                (Edge.source_type == node_b_type)
                                & (Edge.source_id == node_b_id)
                                & (Edge.target_type == node_a_type)
                                & (Edge.target_id == node_a_id)
                            ),
                        )
                    )
                    .order_by(desc(Edge.created_at))
                )
            )
            .scalars()
            .all()
        )
        synthetic_direct = [
            item
            for item in connections_a
            if item.node_type == node_b_type and item.node_id == node_b_id
        ]

        nodes: OrderedDict[str, GraphWebNodeResponse] = OrderedDict()
        nodes[key_a] = GraphWebNodeResponse(
            key=key_a,
            id=node_a_id,
            node_type=node_a_type,
            label=self._node_label(node_a_type, node_a),
            layer=await self._node_layer(node_a_type, node_a),
            subtitle=self._node_subtitle(node_a_type, node_a),
            tier=getattr(node_a, "tier", None),
            created_at=getattr(node_a, "created_at", None),
            is_root=True,
        )
        nodes[key_b] = GraphWebNodeResponse(
            key=key_b,
            id=node_b_id,
            node_type=node_b_type,
            label=self._node_label(node_b_type, node_b),
            layer=await self._node_layer(node_b_type, node_b),
            subtitle=self._node_subtitle(node_b_type, node_b),
            tier=getattr(node_b, "tier", None),
            created_at=getattr(node_b, "created_at", None),
            is_root=True,
        )
        for shared_key in shared_keys:
            shared = neighbors_a[shared_key]
            shared_node = await self._load_node(shared.node_type, shared.node_id)
            if shared_node is None:
                continue
            nodes[shared_key] = GraphWebNodeResponse(
                key=shared_key,
                id=shared.node_id,
                node_type=shared.node_type,
                label=self._node_label(shared.node_type, shared_node),
                layer=await self._node_layer(shared.node_type, shared_node),
                subtitle=self._node_subtitle(shared.node_type, shared_node),
                tier=getattr(shared_node, "tier", None),
                created_at=getattr(shared_node, "created_at", None),
                is_root=False,
            )

        node_keys = set(nodes.keys())
        edge_candidates = (
            (
                await self.session.execute(
                    select(Edge)
                    .where(
                        or_(
                            Edge.source_id.in_([node.id for node in nodes.values()]),
                            Edge.target_id.in_([node.id for node in nodes.values()]),
                        )
                    )
                    .order_by(desc(Edge.created_at))
                    .limit(120)
                )
            )
            .scalars()
            .all()
        )
        edge_map: OrderedDict[UUID, GraphWebEdgeResponse] = OrderedDict()
        for edge in edge_candidates:
            source_key = self._node_key(edge.source_type, edge.source_id)
            target_key = self._node_key(edge.target_type, edge.target_id)
            if source_key not in node_keys or target_key not in node_keys:
                continue
            if edge.id in edge_map:
                continue
            edge_map[edge.id] = self._stored_web_edge(edge)
        source_relationships = await self._project_source_relationships(nodes, edge_map)
        source_direct = [
            edge
            for edge in source_relationships
            if {edge.source_key, edge.target_key} == {key_a, key_b}
        ]
        direct_relation_names = [edge.relationship_type for edge in direct_edges]
        summary_parts: list[str] = []
        if direct_relation_names:
            summary_parts.append(
                f"Direct links: {', '.join(dict.fromkeys(direct_relation_names))}."
            )
        elif synthetic_direct:
            synthetic_names = [item.relationship_type for item in synthetic_direct]
            summary_parts.append(
                f"Direct links: {', '.join(dict.fromkeys(synthetic_names))}."
            )
        if source_direct:
            names = ", ".join(
                dict.fromkeys(edge.relationship_type for edge in source_direct)
            )
            summary_parts.append(f"Source-attributed relationships: {names}.")
        if shared_keys:
            shared_labels = [nodes[key].label for key in shared_keys if key in nodes]
            summary_parts.append(f"Shared context: {', '.join(shared_labels[:4])}.")
        if not summary_parts:
            summary_parts.append(
                "No direct edge is stored yet, but the two nodes do not currently share a visible neighborhood."
            )
        nodes_dict = OrderedDict(nodes)
        await self._attach_layouts(nodes_dict)

        return GraphRelationResponse(
            node_a_key=key_a,
            node_b_key=key_b,
            direct_relationships=[self._stored_web_edge(edge) for edge in direct_edges]
            + source_direct,
            shared_neighbor_keys=shared_keys,
            summary=" ".join(summary_parts),
            nodes=list(nodes_dict.values()),
            edges=list(edge_map.values()),
        )

    async def sync_layout(self, layouts: list[GraphNodeLayoutItem]) -> None:
        from sqlalchemy.dialects.postgresql import insert

        from investos.models.graph import GraphNodeLayout

        if not layouts:
            return

        values = []
        for l in layouts:
            values.append(
                {
                    "node_key": l.node_key,
                    "x": float(l.x),
                    "y": float(l.y),
                    "vx": float(l.vx),
                    "vy": float(l.vy),
                }
            )

        stmt = insert(GraphNodeLayout).values(values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["node_key"],
            set_={
                "x": stmt.excluded.x,
                "y": stmt.excluded.y,
                "vx": stmt.excluded.vx,
                "vy": stmt.excluded.vy,
                "updated_at": datetime.now(UTC),
            },
        )
        await self.session.execute(stmt)
        await self.session.commit()

    async def _attach_layouts(self, nodes: OrderedDict[str, GraphWebNodeResponse]):
        from investos.models.graph import GraphNodeLayout

        if not nodes:
            return
        keys = list(nodes.keys())
        layouts = (
            (
                await self.session.execute(
                    select(GraphNodeLayout).where(GraphNodeLayout.node_key.in_(keys))
                )
            )
            .scalars()
            .all()
        )
        for layout in layouts:
            if layout.node_key in nodes:
                node = nodes[layout.node_key]
                node.x = float(layout.x)
                node.y = float(layout.y)
                node.vx = float(layout.vx)
                node.vy = float(layout.vy)

    async def _load_node(self, node_type: str, node_id: UUID | str):
        if node_type == "portfolio":
            node_id = SYNTHETIC_PORTFOLIO_ID
        if isinstance(node_id, str):
            try:
                node_id = UUID(node_id)
            except ValueError:
                # Keep as string for synthetic nodes like 'ENT-ROOT'
                pass

        if node_type == "portfolio":

            class SyntheticPortfolioNode:
                id = node_id
                title = "Portfolio"
                tier = "core"
                created_at = None
                is_autonomous = False

            return SyntheticPortfolioNode()

        if node_type == "position" and isinstance(node_id, UUID):
            return (
                await self.session.execute(
                    select(Position)
                    .options(
                        selectinload(Position.security).selectinload(Security.entity)
                    )
                    .where(Position.id == node_id)
                )
            ).scalar_one_or_none()

        model_map = durable_graph_model_map()
        model = model_map.get(node_type)
        if model is None or not isinstance(node_id, UUID):
            return None
        node = (
            await self.session.execute(select(model).where(model.id == node_id))
        ).scalar_one_or_none()
        if bool(getattr(node, "is_deprecated", False)):
            return None
        return node

    async def _connections_for_node(
        self, *, node_type: str, node_id: UUID | str
    ) -> list[GraphConnectionResponse]:
        node = await self._load_node(node_type, node_id)
        if node is None:
            return []
        resolved_node_id = getattr(node, "id", node_id)
        edges = await self._edges_touching_node(node_type=node_type, node_id=node_id)

        connection_map: OrderedDict[tuple[str, UUID, str], GraphConnectionResponse] = (
            OrderedDict()
        )
        for edge in edges:
            is_outgoing = (
                edge.source_type == node_type and edge.source_id == resolved_node_id
            )
            other_type = edge.target_type if is_outgoing else edge.source_type
            other_id = edge.target_id if is_outgoing else edge.source_id
            other_node = await self._load_node(other_type, other_id)
            if other_node is None:
                continue
            key = ("out" if is_outgoing else "in", other_id, edge.relationship_type)
            if key in connection_map:
                continue
            connection_map[key] = GraphConnectionResponse(
                edge_id=edge.id,
                direction="outgoing" if is_outgoing else "incoming",
                relationship_type=edge.relationship_type,
                confidence=float(edge.confidence or 0.0),
                node_id=other_id,
                node_type=other_type,
                label=self._node_label(other_type, other_node),
                subtitle=self._node_subtitle(other_type, other_node),
                tier=getattr(other_node, "tier", None),
                created_at=getattr(other_node, "created_at", None),
            )
        for synthetic in await self._synthetic_connections(
            node_type=node_type, node_id=node_id, node=node
        ):
            key = (synthetic.direction, synthetic.node_id, synthetic.relationship_type)
            if key in connection_map:
                continue
            connection_map[key] = synthetic
        return list(connection_map.values())[:18]

    async def _edges_touching_node(
        self, *, node_type: str, node_id: UUID | str
    ) -> list[Edge]:
        real_id: UUID | None = None
        if isinstance(node_id, UUID):
            real_id = node_id
        else:
            try:
                real_id = UUID(node_id)
            except ValueError:
                pass

        if real_id is None:
            return []

        return list(
            await self.session.scalars(self._explicit_edge_query(node_type, real_id))
        )

    @staticmethod
    def _explicit_edge_query(node_type, node_id):
        return (
            select(Edge)
            .where(
                or_(
                    (Edge.source_type == node_type) & (Edge.source_id == node_id),
                    (Edge.target_type == node_type) & (Edge.target_id == node_id),
                )
            )
            .order_by(desc(Edge.created_at), desc(Edge.id))
            .limit(EXPLICIT_NODE_EDGE_LIMIT)
        )

    async def _explicit_edges_for_nodes(
        self, nodes: list[tuple[str, UUID]]
    ) -> dict[tuple[str, UUID], list[Edge]]:
        frontier = values(
            column("node_type", Edge.__table__.c.source_type.type),
            column("node_id", Edge.__table__.c.source_id.type),
            name="frontier",
        ).data(nodes)
        # Keep the existing per-node cap while fetching the frontier in one read.
        neighbors = (
            self._explicit_edge_query(frontier.c.node_type, frontier.c.node_id)
            .correlate(frontier)
            .lateral()
        )
        edge = aliased(Edge, neighbors)
        rows = await self.session.execute(
            select(frontier.c.node_type, frontier.c.node_id, edge)
            .select_from(frontier.join(neighbors, true()))
            .order_by(desc(edge.created_at), desc(edge.id))
        )
        grouped: dict[tuple[str, UUID], list[Edge]] = {key: [] for key in nodes}
        for node_type, node_id, item in rows:
            grouped[node_type, node_id].append(item)
        return grouped

    async def _citations_for_node(
        self, node_type: str, node
    ) -> list[GraphCitationResponse]:
        source_items: list[SourceItem] = []
        if node_type in {"fact", "claim"}:
            source_item = (
                await self.session.execute(
                    select(SourceItem).where(SourceItem.id == node.source_item_id)
                )
            ).scalar_one_or_none()
            if source_item is not None:
                source_items.append(source_item)
        elif node_type == "event":
            edge_rows = (
                (
                    await self.session.execute(
                        select(Edge)
                        .where(
                            Edge.source_type == "event",
                            Edge.source_id == node.id,
                            Edge.target_type == "source_item",
                        )
                        .order_by(desc(Edge.created_at))
                    )
                )
                .scalars()
                .all()
            )
            for edge in edge_rows:
                source_item = (
                    await self.session.execute(
                        select(SourceItem).where(SourceItem.id == edge.target_id)
                    )
                ).scalar_one_or_none()
                if source_item is not None:
                    source_items.append(source_item)
        elif node_type == "source_item":
            source_items.append(node)
        elif node_type in {"fundamental_metric", "market_setup_signal"}:
            if node.source_item_id is not None:
                source_item = (
                    await self.session.execute(
                        select(SourceItem).where(SourceItem.id == node.source_item_id)
                    )
                ).scalar_one_or_none()
                if source_item is not None:
                    source_items.append(source_item)
            elif node.raw_evidence_id is not None:
                raw = (
                    await self.session.execute(
                        select(RawEvidence).where(
                            RawEvidence.id == node.raw_evidence_id
                        )
                    )
                ).scalar_one_or_none()
                return [await self._citation_from_raw(raw)] if raw is not None else []
        elif node_type == "raw_evidence":
            return await self._raw_evidence_citation(node)
        elif node_type in {"entity", "theme"}:
            edge_rows = (
                (
                    await self.session.execute(
                        select(Edge)
                        .where(
                            Edge.target_type == node_type,
                            Edge.target_id == node.id,
                            Edge.source_type.in_(["fact", "claim", "event"]),
                        )
                        .order_by(desc(Edge.created_at))
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            for edge in edge_rows:
                related = await self._load_node(edge.source_type, edge.source_id)
                source_items.extend(
                    await self._source_items_for_extracted_node(
                        edge.source_type, related
                    )
                )
        elif node_type == "source":
            raw_items = (
                (
                    await self.session.execute(
                        select(RawEvidence)
                        .where(RawEvidence.source_id == node.id)
                        .order_by(desc(RawEvidence.created_at))
                        .limit(6)
                    )
                )
                .scalars()
                .all()
            )
            return [
                await self._citation_from_raw(raw)
                for raw in raw_items
                if raw is not None
            ]
        elif node_type == "conclusion":
            evidence_ids = (node.key_supporting_evidence_ids or []) + (
                node.key_contradicting_evidence_ids or []
            )
            source_items.extend(
                await self._source_items_for_evidence_ids(evidence_ids[:10])
            )
        elif node_type == "unresolved_question" and node.originating_evidence_id:
            source_items.extend(
                await self._source_items_for_evidence_ids(
                    [node.originating_evidence_id]
                )
            )
        elif node_type == "review_item" and node.item_type == "conclusion":
            conclusion = await self._load_node("conclusion", node.item_id)
            if conclusion is not None:
                evidence_ids = (conclusion.key_supporting_evidence_ids or []) + (
                    conclusion.key_contradicting_evidence_ids or []
                )
                source_items.extend(
                    await self._source_items_for_evidence_ids(evidence_ids[:8])
                )
        elif node_type == "experiment_result":
            experiment = await self._load_node("shadow_experiment", node.experiment_id)
            if experiment is not None:
                context = (experiment.initial_portfolio_state_json or {}).get(
                    "experiment_context"
                ) or {}
                trigger_reason = context.get("trigger_reason")
                if trigger_reason:
                    source_items.extend(
                        await self._source_items_matching_text(trigger_reason)
                    )

        citations: OrderedDict[UUID, GraphCitationResponse] = OrderedDict()
        for source_item in source_items:
            raw = (
                await self.session.execute(
                    select(RawEvidence).where(
                        RawEvidence.id == source_item.raw_evidence_id
                    )
                )
            ).scalar_one_or_none()
            if raw is None:
                continue
            citations[raw.id] = await self._citation_from_raw(
                raw, source_item_id=source_item.id
            )
        return list(citations.values())[:6]

    async def _source_items_for_extracted_node(
        self, node_type: str, node
    ) -> list[SourceItem]:
        if node is None:
            return []
        if node_type in {"fundamental_metric", "market_setup_signal"}:
            if getattr(node, "source_item_id", None):
                source_item = (
                    await self.session.execute(
                        select(SourceItem).where(SourceItem.id == node.source_item_id)
                    )
                ).scalar_one_or_none()
                return [source_item] if source_item is not None else []
            raw_evidence_id = getattr(node, "raw_evidence_id", None)
            if raw_evidence_id:
                items = (
                    (
                        await self.session.execute(
                            select(SourceItem)
                            .where(SourceItem.raw_evidence_id == raw_evidence_id)
                            .limit(1)
                        )
                    )
                    .scalars()
                    .all()
                )
                return list(items)
            return []
        if node_type in {"fact", "claim"}:
            source_item = (
                await self.session.execute(
                    select(SourceItem).where(SourceItem.id == node.source_item_id)
                )
            ).scalar_one_or_none()
            return [source_item] if source_item is not None else []
        if node_type == "event":
            edges = (
                (
                    await self.session.execute(
                        select(Edge).where(
                            Edge.source_type == "event",
                            Edge.source_id == node.id,
                            Edge.target_type == "source_item",
                        )
                    )
                )
                .scalars()
                .all()
            )
            items: list[SourceItem] = []
            for edge in edges:
                source_item = (
                    await self.session.execute(
                        select(SourceItem).where(SourceItem.id == edge.target_id)
                    )
                ).scalar_one_or_none()
                if source_item is not None:
                    items.append(source_item)
            return items
        return []

    async def _raw_evidence_citation(
        self, raw: RawEvidence
    ) -> list[GraphCitationResponse]:
        return [await self._citation_from_raw(raw)]

    async def _citation_from_raw(
        self, raw: RawEvidence, *, source_item_id: UUID | None = None
    ) -> GraphCitationResponse:
        source = (
            await self.session.execute(select(Source).where(Source.id == raw.source_id))
        ).scalar_one()
        return self._build_graph_citation(raw, source, source_item_id)

    def _build_graph_citation(
        self, raw: RawEvidence, source: Source, source_item_id: UUID | None
    ) -> GraphCitationResponse:
        is_system, system_reason = self._raw_is_system(raw, source)
        reference = build_evidence_source_reference(
            source_item_id=source_item_id,
            raw_evidence=raw,
            source=source,
        )
        return GraphCitationResponse(
            **reference.model_dump(),
            layer="system" if is_system else "knowledge",
            is_system=is_system,
            system_reason=system_reason,
        )

    def _source_is_system(self, source: Source) -> tuple[bool, str | None]:
        if source.name == CONVERSATION_SOURCE_NAME:
            return True, "internal_conversation_memory"

        # Flag internal operating memory from the platform itself
        if source.source_type in {"operating", "system"}:
            return True, f"platform_infrastructure:{source.source_type}"

        # Prefer explicit source metadata when the model supports it, but stay
        # compatible with older Source rows that do not have any metadata field.
        source_metadata = getattr(source, "metadata_json", None)
        is_research = (
            source_metadata.get("is_research_relevant")
            if isinstance(source_metadata, dict)
            else None
        )
        if is_research is False:
            return True, "classified_as_technical_infrastructure"

        # PII and Auth-source exclusion (non-research technical connections)
        if source.source_type == "integration" and not is_research:
            return True, "technical_integration_layer"

        return False, None

    def _raw_is_system(
        self, raw: RawEvidence, source: Source
    ) -> tuple[bool, str | None]:
        if raw.source_item_type == "conversation_turn":
            return True, "conversation_turn"
        source_is_system, source_reason = self._source_is_system(source)
        if source_is_system:
            return True, source_reason
        if (raw.metadata_json or {}).get("internal_only"):
            return True, "internal_only"
        return False, None

    async def _node_layer(
        self, node_type: str, node, *, reads: _NeighborhoodReads | None = None
    ) -> str:
        if node_type in {
            "fact",
            "claim",
            "event",
            "entity",
            "theme",
            "fundamental_metric",
            "market_setup_signal",
            "historical_episode",
        }:
            return "knowledge"
        if node_type == "position":
            return "operating"
        if node_type in {"coverage_map", "unresolved_question", "raw_evidence"}:
            if node_type == "raw_evidence":
                source = (
                    await reads.node("source", node.source_id)
                    if reads
                    else await self.session.get(Source, node.source_id)
                )
                if source is not None and self._raw_is_system(node, source)[0]:
                    return "system"
                return "source"
            return "system"
        if node_type in {
            "conclusion",
            "review_item",
            "lesson",
            "shadow_experiment",
            "experiment_result",
        }:
            return "operating"
        if node_type == "source":
            return "system" if self._source_is_system(node)[0] else "source"
        if node_type == "source_item":
            raw = (
                await reads.node("raw_evidence", node.raw_evidence_id)
                if reads
                else await self.session.get(RawEvidence, node.raw_evidence_id)
            )
            if raw is None:
                return "source"
            source = (
                await reads.node("source", raw.source_id)
                if reads
                else await self.session.get(Source, raw.source_id)
            )
            if source is not None and self._raw_is_system(raw, source)[0]:
                return "system"
            return "source"
        return "knowledge"

    async def _node_properties(
        self,
        node_type: str,
        node_id: UUID | str,
        node,
        attachment: dict[str, object] | None = None,
    ) -> dict[str, object]:
        properties: dict[str, object] = {}
        if node_type in {"fact", "claim"}:
            event_time = node.event_time
            if node_type == "fact":
                event_time = supported_fact_event_time(
                    event_time,
                    public_time=node.public_time,
                    ingest_time=node.ingest_time,
                    date_evidence=node.statement,
                )
            properties = {
                "importance": getattr(node, "importance", None),
                "confidence": float(getattr(node, "confidence", 0.0) or 0.0),
                "contradiction_role": getattr(node, "contradiction_role", None),
                "directness": getattr(node, "directness", None),
                "is_verified": bool(node.is_verified),
                "promotion_eligible": bool(node.promotion_eligible),
                "source_tier": node.tier,
                "novelty": getattr(node, "novelty", None),
                "event_time": event_time.isoformat() if event_time else None,
                "public_time": (
                    node.public_time.isoformat()
                    if getattr(node, "public_time", None)
                    else None
                ),
                "ingest_time": (
                    node.ingest_time.isoformat()
                    if getattr(node, "ingest_time", None)
                    else None
                ),
                "recorded_at": node.created_at.isoformat(),
                "available_to_prophet_at": (
                    node.eligible_action_time.isoformat()
                    if node.eligible_action_time
                    else None
                ),
            }
            if node_type == "claim" and node.claim_type.startswith("relationship:"):
                creation = await self.session.scalar(
                    select(KnowledgeMutation)
                    .where(
                        KnowledgeMutation.node_type == "claim",
                        KnowledgeMutation.node_id == node.id,
                        KnowledgeMutation.change_type == "created",
                    )
                    .order_by(KnowledgeMutation.created_at)
                    .limit(1)
                )
                properties["relationship"] = node.claim_type.removeprefix(
                    "relationship:"
                ).replace("_", " ")
                properties["corroborated"] = bool(node.is_verified)
                roles = await self.session.scalars(
                    select(Edge).where(
                        Edge.source_type == "claim",
                        Edge.source_id == node.id,
                        Edge.relationship_type.in_(CLAIM_ENDPOINT_ROLES),
                    )
                )
                for role in roles:
                    provenance = role.properties_json or {}
                    properties[role.relationship_type] = {
                        "name": provenance.get("subject_name"),
                        "document_name_anchor": provenance.get("name_anchor_quote"),
                    }
                properties["creation_method"] = {
                    "source_relationship_backfill": "Retained-source recovery",
                    "structured_relationship_extraction": "Source extraction",
                }.get(creation.actor if creation else "", "Recorded assertion")
        elif node_type == "event":
            properties = {
                "event_type": node.event_type,
                "event_time": node.event_time.isoformat() if node.event_time else None,
                "public_time": (
                    node.public_time.isoformat() if node.public_time else None
                ),
            }
        elif node_type == "entity":
            securities = (
                await self.session.execute(select(Entity).where(Entity.id == node_id))
            ).scalar_one_or_none()
            properties = {
                "entity_type": node.entity_type,
                "sector": node.sector,
                "industry": node.industry,
                "country": node.country,
                "aliases": node.aliases or [],
            }
        elif node_type == "theme":
            properties = {
                "status": node.status,
                "description": node.description,
            }
        elif node_type == "historical_episode":
            properties = {
                "episode_type": node.episode_type,
                "start_time": node.start_time.isoformat(),
                "end_time": node.end_time.isoformat() if node.end_time else None,
                "affected_sectors": node.affected_sectors or [],
                "affected_themes": node.affected_themes or [],
                "dominant_channel": node.dominant_channel,
                "notes": node.notes,
            }
        elif node_type == "position":
            properties = {
                "list_type": node.list_type,
                "direction": node.direction,
                "quantity": float(node.quantity or 0.0),
                "avg_cost_basis": float(node.avg_cost_basis or 0.0),
                "current_price": float(node.current_price or 0.0),
                "market_value": float(node.market_value or 0.0),
                "unrealized_pnl": float(node.unrealized_pnl or 0.0),
                "realized_pnl": float(getattr(node, "realized_pnl", 0.0) or 0.0),
                "conviction": node.conviction,
            }
        elif node_type == "source_item":
            properties = {
                "processing_status": node.processing_status,
                "summary": node.summary,
            }
        elif node_type == "raw_evidence":
            properties = {
                "source_item_type": node.source_item_type,
                "is_processed": node.is_processed,
                "url": node.url,
                "author": node.author,
            }
        elif node_type == "source":
            profile = (
                await self.session.execute(
                    select(SourceProfile).where(
                        SourceProfile.source_id == node.id,
                        assessment_note_available(SourceProfile.notes),
                    )
                )
            ).scalar_one_or_none()
            trust = (
                await self.session.execute(
                    select(SourceTrustProfile).where(
                        SourceTrustProfile.source_id == node.id,
                        trust_assessment_available(SourceTrustProfile.source_id),
                    )
                )
            ).scalar_one_or_none()
            value = (
                await self.session.execute(
                    select(SourceValueProfile).where(
                        SourceValueProfile.source_id == node.id,
                        value_assessment_available(SourceValueProfile.source_id),
                    )
                )
            ).scalar_one_or_none()
            properties = {
                "source_type": node.source_type,
                "is_trusted": node.is_trusted,
                "url": node.url,
                "description": node.description,
                "specialization_domains": (
                    None if profile is None else (profile.specialization_domains or [])
                ),
                "known_weaknesses": (
                    None if profile is None else (profile.known_weaknesses or [])
                ),
                "trust_trajectory": (None if trust is None else trust.trust_trajectory)
                or (None if profile is None else profile.trust_trajectory),
                "factual_reliability": (
                    None if trust is None else trust.factual_reliability
                ),
                "noise_ratio": None if trust is None else trust.noise_ratio,
                "idea_generation_value": (
                    None if value is None else value.idea_generation_value
                ),
                "timing_value": None if value is None else value.timing_value,
                "portfolio_relevance_value": (
                    None if value is None else value.portfolio_relevance_value
                ),
                "specificity": None if value is None else value.specificity,
                "originality": None if value is None else value.originality,
            }
        elif node_type == "fundamental_metric":
            properties = {
                "metric_family": node.metric_family,
                "ticker": node.ticker,
                "value_text": node.value_text,
                "numeric_value": (
                    float(node.numeric_value)
                    if node.numeric_value is not None
                    else None
                ),
                "unit": node.unit,
                "currency": node.currency,
                "period_label": node.period_label,
                "fiscal_year": node.fiscal_year,
                "fiscal_quarter": node.fiscal_quarter,
                "as_of": node.as_of.isoformat() if node.as_of else None,
                "event_time": node.event_time.isoformat() if node.event_time else None,
                "public_time": (
                    node.public_time.isoformat() if node.public_time else None
                ),
                "eligible_action_time": (
                    node.eligible_action_time.isoformat()
                    if node.eligible_action_time
                    else None
                ),
                "stale_after": (
                    node.stale_after.isoformat() if node.stale_after else None
                ),
                "direction": node.direction,
                "confidence": float(node.confidence or 0.0),
                "investment_relevance": node.investment_relevance,
                "next_test": node.next_test,
                "source_kind": node.source_kind,
                "freshness_status": node.freshness_status,
            }
        elif node_type == "market_setup_signal":
            metadata = dict(node.metadata_json or {})
            properties = {
                "signal_family": node.signal_family,
                "ticker": node.ticker,
                "setup_context": node.setup_context,
                "actual_context": node.actual_context,
                "price_reaction": node.price_reaction,
                "value_text": node.value_text,
                "numeric_value": (
                    float(node.numeric_value)
                    if node.numeric_value is not None
                    else None
                ),
                "unit": node.unit,
                "period_label": node.period_label,
                "as_of": node.as_of.isoformat() if node.as_of else None,
                "event_time": node.event_time.isoformat() if node.event_time else None,
                "public_time": (
                    node.public_time.isoformat() if node.public_time else None
                ),
                "eligible_action_time": (
                    node.eligible_action_time.isoformat()
                    if node.eligible_action_time
                    else None
                ),
                "direction": node.direction,
                "confidence": float(node.confidence or 0.0),
                "investment_relevance": node.investment_relevance,
                "next_test": node.next_test,
                "source_kind": node.source_kind,
                "outcome_status": node.outcome_status,
                "outcome_score": node.outcome_score,
                "hypothesis_status": metadata.get("hypothesis_status"),
                "pattern_type": metadata.get("pattern_type"),
                "proposed_mechanism": metadata.get("proposed_mechanism"),
                "falsifier": metadata.get("falsifier"),
                "affected_tickers": metadata.get("affected_tickers"),
                "source_lineages": metadata.get("source_lineages"),
                "derivation_policy": metadata.get("derivation_policy"),
            }
        elif node_type == "coverage_map":
            properties = {
                "subject_type": node.subject_type,
                "overall_coverage_score": float(node.overall_coverage_score or 0.0),
                "total_evidence_count": node.total_evidence_count,
                "high_tier_evidence_count": node.high_tier_evidence_count,
                "contradiction_count": node.contradiction_count,
                "unresolved_contradiction_count": node.unresolved_contradiction_count,
                "last_computed_at": (
                    node.last_computed_at.isoformat() if node.last_computed_at else None
                ),
            }
        elif node_type == "unresolved_question":
            properties = {
                "urgency": node.urgency,
                "status": node.status,
                "created_at": node.created_at.isoformat() if node.created_at else None,
            }
        elif node_type == "conclusion":
            properties = {
                "subject_type": node.subject_type,
                "current_stance": node.current_stance,
                "confidence_band": node.confidence_band,
                "update_count": node.update_count,
                "last_updated_at": (
                    node.last_updated_at.isoformat() if node.last_updated_at else None
                ),
                "last_verified_at": (
                    node.last_verified_at.isoformat() if node.last_verified_at else None
                ),
                "what_would_falsify": node.what_would_falsify or [],
                "what_would_strengthen": node.what_would_strengthen or [],
            }
        elif node_type == "review_item":
            properties = {
                "item_type": node.item_type,
                "priority_score": round(float(node.priority_score or 0.0), 2),
                "status": node.status,
                "trigger_reason": node.trigger_reason,
                "contradiction_pressure": round(
                    float(node.contradiction_pressure or 0.0), 2
                ),
                "thesis_drift": round(float(node.thesis_drift or 0.0), 2),
                "coverage_weakness": round(float(node.coverage_weakness or 0.0), 2),
            }
        elif node_type == "lesson":
            properties = {
                "lesson_type": node.lesson_type,
                "maturity_status": node.maturity_status,
                "confidence_score": round(float(node.confidence_score or 0.0), 3),
                "supporting_observations": node.supporting_observations,
                "contradicting_observations": node.contradicting_observations,
                "neutral_observations": node.neutral_observations,
                "usage_count": node.usage_count,
                "applicable_sectors": node.applicable_sectors or [],
                "applicable_regimes": node.applicable_regimes or [],
                "last_validated_at": (
                    node.last_validated_at.isoformat()
                    if node.last_validated_at
                    else None
                ),
                "stale_after": (
                    node.stale_after.isoformat() if node.stale_after else None
                ),
            }
        elif node_type == "shadow_experiment":
            summary = (node.initial_portfolio_state_json or {}).get(
                "snapshot_summary"
            ) or {}
            context = (node.initial_portfolio_state_json or {}).get(
                "experiment_context"
            ) or {}
            properties = {
                "run_status": node.run_status,
                "policy_description": node.policy_description,
                "trigger_type": context.get("trigger_type"),
                "trigger_reason": context.get("trigger_reason"),
                "initiated_by": context.get("initiated_by"),
                "holding_count": summary.get("holding_count"),
                "remaining_buying_power": summary.get("remaining_buying_power"),
                "created_at": node.created_at.isoformat() if node.created_at else None,
                "completed_at": (
                    node.completed_at.isoformat() if node.completed_at else None
                ),
            }
        elif node_type == "experiment_result":
            metrics = result_metrics(node)
            properties = {
                "shadow_return": round(float(node.shadow_return or 0.0), 4),
                "actual_return": round(float(node.actual_return or 0.0), 4),
                "alpha": round(float(node.alpha or 0.0), 4),
                "max_drawdown": metrics.get("max_drawdown"),
                "sharpe_ratio": metrics.get("sharpe_ratio"),
                "performance_metrics": metrics,
            }

        if attachment:
            linked_holdings = attachment.get("linked_holdings") or []
            linked_companies = attachment.get("linked_companies") or []
            if attachment.get("category"):
                properties["portfolio_significance"] = attachment["category"]
            if attachment.get("reason"):
                properties["why_in_graph"] = attachment["reason"]
            if linked_holdings:
                properties["linked_holdings"] = linked_holdings
            if linked_companies:
                properties["linked_companies"] = linked_companies
            if attachment.get("portfolio_mechanism"):
                properties["portfolio_mechanism"] = attachment["portfolio_mechanism"]
            if attachment.get("portfolio_mechanism_status"):
                properties["portfolio_mechanism_status"] = attachment[
                    "portfolio_mechanism_status"
                ]
            if attachment.get("next_test"):
                properties["next_test"] = attachment["next_test"]
            if attachment.get("direct_portfolio_link"):
                properties["direct_portfolio_link"] = True
            if attachment.get("portfolio_connection_count") is not None:
                properties["portfolio_connection_count"] = attachment[
                    "portfolio_connection_count"
                ]
            if attachment.get("graph_connection_count") is not None:
                properties["graph_connection_count"] = attachment[
                    "graph_connection_count"
                ]
            if attachment.get("nearest_connections"):
                properties["nearest_connections"] = attachment["nearest_connections"]
            if attachment.get("portfolio_route_depth") is not None:
                properties["portfolio_route_depth"] = attachment[
                    "portfolio_route_depth"
                ]
            if attachment.get("portfolio_linkage_status"):
                properties["portfolio_linkage_status"] = attachment[
                    "portfolio_linkage_status"
                ]

        if node_type in {"entity", "theme"}:
            profile = (
                await self.session.execute(
                    select(Profile).where(
                        Profile.subject_type == node_type, Profile.subject_id == node_id
                    )
                )
            ).scalar_one_or_none()
            conclusion = await self.canonical.get_conclusion_state(
                subject_type=node_type,
                subject_id=node_id,
            )
            profile_summary = profile.executive_summary if profile else None
            if self._is_placeholder_profile_summary(profile_summary) and attachment:
                if attachment.get("category") == "broad context":
                    profile_summary = None
                else:
                    profile_summary = self._profile_gap_summary(
                        node_type=node_type, node=node, attachment=attachment
                    )
            properties["profile_summary"] = profile_summary
            if profile:
                properties["profile_business_model"] = profile.business_model
                if profile.updated_at:
                    properties["profile_updated_at"] = profile.updated_at.isoformat()
            properties["current_stance"] = (
                conclusion.current_stance if conclusion else None
            )
            properties["confidence_band"] = (
                conclusion.confidence_band if conclusion else None
            )
            properties["thesis_summary"] = (
                conclusion.current_thesis_summary if conclusion else None
            )
        return {
            key: value
            for key, value in properties.items()
            if value not in (None, [], "")
        }

    def _generate_relevance_reasoning(
        self,
        node_type: str,
        node,
        relevance: float,
        attachment: dict[str, object],
        *,
        connections: list[GraphConnectionResponse] | None = None,
        citations: list[GraphCitationResponse] | None = None,
    ) -> str | None:
        """Describe stored portfolio context without asserting an economic effect."""
        if node_type == "portfolio":
            return "This is the portfolio view of stored knowledge. Other subjects can be researched independently of this book."

        reason = str(attachment.get("reason") or "").strip()
        linked_holdings = attachment.get("linked_holdings") or []
        linked_companies = attachment.get("linked_companies") or []
        mechanism = str(attachment.get("portfolio_mechanism") or "").strip()
        next_test = str(attachment.get("next_test") or "").strip()
        if attachment.get("category") in {"direct holding", "tracked company"}:
            return reason or None

        connection_phrases = self._connection_phrases(
            connections or [], self._node_label(node_type, node)
        )
        source_names = list(
            dict.fromkeys(
                citation.source_name
                for citation in (citations or [])
                if citation.source_name and not citation.is_system
            )
        )

        if mechanism:
            if reason and (
                attachment.get("portfolio_linkage_status") == "unresolved"
                or attachment.get("portfolio_route_depth") == 2
            ):
                mechanism = f"{reason} {mechanism}"
            return (
                f"{mechanism} Next useful test: {next_test}" if next_test else mechanism
            )
        if reason:
            return reason
        if linked_holdings or linked_companies:
            connected = ", ".join((linked_holdings + linked_companies)[:4])
            return f"This node is in the graph because it connects directly to tracked portfolio names: {connected}."
        if connection_phrases:
            evidence = (
                f" External source support is attached from {', '.join(source_names[:3])}."
                if source_names
                else ""
            )
            relationship_count = len(connections or [])
            return (
                f"This node is stored because it has {relationship_count} graph relationship"
                f"{'' if relationship_count == 1 else 's'}, including {', '.join(connection_phrases[:3])}."
                f"{evidence} No direct holding-level mechanism is stored yet, so it should be treated as context rather than thesis evidence."
            )
        if source_names:
            return (
                f"This node is backed by source material from {', '.join(source_names[:3])}, but it has no stored "
                "relationship to a live holding, thesis, watch item, or risk factor yet."
            )
        readable = node_type.replace("_", " ")
        if relevance >= 0.6:
            return (
                f"This {readable} is material portfolio context (relevance {relevance:.0%}) — it informs a "
                "tracked thesis even though it is not itself a position."
            )
        return (
            f"This {readable} is currently isolated in the graph: no direct holding link, no stored relationship, "
            "and no external citation is attached in this detail view."
        )

    def _is_placeholder_profile_summary(self, summary: str | None) -> bool:
        if not summary:
            return False
        normalized = " ".join(summary.lower().split())
        placeholders = (
            "prophet has some stored context relevant to this subject",
            "not enough targeted research on this specific angle yet",
            "a focused research pass would help build a stronger evidence base",
            "no accepted thesis on record",
        )
        return any(marker in normalized for marker in placeholders)

    def _profile_gap_summary(
        self, *, node_type: str, node, attachment: dict[str, object]
    ) -> str:
        label = self._node_label(node_type, node)
        mechanism = str(attachment.get("portfolio_mechanism") or "").strip()
        next_test = str(attachment.get("next_test") or "").strip()
        if mechanism:
            summary = f"{label} has thin stored coverage. Stored context: {mechanism}"
            if next_test:
                summary += f" Next research step: {next_test}"
            return summary
        reason = str(attachment.get("reason") or "").strip()
        if reason:
            return f"{label} has thin stored coverage. {reason}"
        return (
            f"{label} has thin stored coverage. It should stay in the graph only if it can be tied to a live holding, "
            "accepted thesis, falsifiable watch item, or explicit risk-sizing rule."
        )

    def _calculate_relevance(
        self,
        node_type: str,
        node,
        attachment: dict[str, object],
    ) -> float:
        """Estimate how directly a node matters to the live portfolio."""
        if node_type == "portfolio":
            return 1.0

        category = attachment.get("category")
        base = {
            "direct holding": 0.97,
            "tracked company": 0.92,
            "direct portfolio context": 0.82,
            "connected portfolio context": 0.72,
            "portfolio-level context": 0.64,
            "broad context": 0.34,
        }.get(category, 0.5)

        if node_type in {"conclusion", "lesson"}:
            base += 0.05
        elif node_type in {"claim", "fact", "event"}:
            base += 0.03
        elif node_type in {"source_item", "raw_evidence"}:
            base -= 0.02

        tier = getattr(node, "tier", None)
        if tier == "critical":
            base += 0.05
        elif tier == "high":
            base += 0.03
        elif tier == "low":
            base -= 0.03
        return max(0.0, min(1.0, round(base, 2)))

    async def _portfolio_attachment_summary(
        self,
        *,
        node_type: str,
        node_id: UUID | str,
        node,
        connections: list[GraphConnectionResponse] | None = None,
    ) -> dict[str, object]:
        tracked_rows = (
            await self.session.execute(
                select(
                    Position.id,
                    Security.entity_id,
                    Security.ticker,
                    Entity.name,
                )
                .join(Security, Security.id == Position.security_id)
                .join(Entity, Entity.id == Security.entity_id)
                .where(Position.list_type == "holding", Position.quantity > 0)
                .order_by(Security.ticker, Position.id)
            )
        ).all()
        tracked_position_ids = {row[0] for row in tracked_rows}
        tracked_entity_ids = {row[1] for row in tracked_rows}
        tracked_position_labels = {
            row[0]: (row[2] or row[3] or "Holding") for row in tracked_rows
        }
        tracked_entity_labels = {
            row[1]: (row[2] or row[3] or "Company") for row in tracked_rows
        }

        if node_type == "portfolio":
            return {
                "category": "direct holding",
                "reason": "This is the portfolio root itself.",
                "linked_holdings": [],
                "linked_companies": [],
                "direct_portfolio_link": True,
                "portfolio_connection_count": 0,
                "graph_connection_count": 0,
                "nearest_connections": [],
            }

        if node_type == "position":
            list_type = getattr(node, "list_type", None)
            if (
                list_type == "holding"
                and float(getattr(node, "quantity", 0.0) or 0.0) > 0
            ):
                label = self._node_label(node_type, node)
                context_texts = await self._subject_mechanism_contexts(
                    node_type=node_type,
                    node_id=getattr(node, "id", node_id),
                    node=node,
                )
                mechanism = self._infer_portfolio_mechanism(
                    node_label=label,
                    node_type=node_type,
                    linked_holdings=[label],
                    linked_companies=[],
                    direct_portfolio_link=True,
                    context_texts=context_texts,
                )
                return {
                    "category": "direct holding",
                    "reason": "This node is one of your current live holdings.",
                    "linked_holdings": [label],
                    "linked_companies": [],
                    "direct_portfolio_link": True,
                    "portfolio_connection_count": 1,
                    "graph_connection_count": 1,
                    "nearest_connections": [],
                    **mechanism,
                }

        if node_type == "entity" and getattr(node, "id", None) in tracked_entity_ids:
            label = self._node_label(node_type, node)
            holdings = list(
                dict.fromkeys(
                    row[2] or row[3] for row in tracked_rows if row[1] == node.id
                )
            )
            context_texts = await self._subject_mechanism_contexts(
                node_type=node_type,
                node_id=getattr(node, "id", node_id),
                node=node,
            )
            mechanism = self._infer_portfolio_mechanism(
                node_label=label,
                node_type=node_type,
                linked_holdings=holdings,
                linked_companies=[],
                direct_portfolio_link=True,
                context_texts=context_texts,
            )
            return {
                "category": "tracked company",
                "reason": f"Your current holdings include {', '.join(holdings)}.",
                "linked_holdings": holdings,
                "linked_companies": [],
                "direct_portfolio_link": True,
                "portfolio_connection_count": 1,
                "graph_connection_count": 1,
                "nearest_connections": [],
                **mechanism,
            }

        direct_connections = (
            connections
            if connections is not None
            else await self._connections_for_node(node_type=node_type, node_id=node_id)
        )
        label = self._node_label(node_type, node)
        nearest_connections = self._connection_phrases(direct_connections, label)
        linked_holdings: list[str] = []
        linked_companies: list[str] = []
        direct_portfolio_link = False
        for connection in direct_connections:
            if connection.relationship_type in CLAIM_ENDPOINT_ROLES:
                continue
            if connection.node_type == "portfolio":
                direct_portfolio_link = True
            elif (
                connection.node_type == "position"
                and connection.node_id in tracked_position_ids
            ):
                linked_holdings.append(
                    tracked_position_labels.get(connection.node_id, connection.label)
                )
            elif (
                connection.node_type == "entity"
                and connection.node_id in tracked_entity_ids
            ):
                linked_companies.append(
                    tracked_entity_labels.get(connection.node_id, connection.label)
                )

        linked_holdings = list(dict.fromkeys(linked_holdings))
        linked_companies = list(dict.fromkeys(linked_companies))
        connection_count = (
            len(linked_holdings)
            + len(linked_companies)
            + (1 if direct_portfolio_link else 0)
        )

        if linked_holdings or linked_companies:
            connected = ", ".join((linked_holdings + linked_companies)[:4])
            mechanism = self._infer_portfolio_mechanism(
                node_label=label,
                node_type=node_type,
                linked_holdings=linked_holdings,
                linked_companies=linked_companies,
                direct_portfolio_link=direct_portfolio_link,
                context_texts=self._stored_mechanism_contexts(node_type, node),
            )
            return {
                "category": "direct portfolio context",
                "reason": f"Stored connections to tracked portfolio names: {connected}.",
                "linked_holdings": linked_holdings,
                "linked_companies": linked_companies,
                "direct_portfolio_link": direct_portfolio_link,
                "portfolio_connection_count": connection_count,
                "graph_connection_count": len(direct_connections),
                "nearest_connections": nearest_connections[:6],
                **mechanism,
            }
        one_hop = await self._one_hop_portfolio_connections(
            direct_connections=direct_connections,
            tracked_position_ids=tracked_position_ids,
            tracked_entity_ids=tracked_entity_ids,
            tracked_position_labels=tracked_position_labels,
            tracked_entity_labels=tracked_entity_labels,
        )
        one_hop_holdings = one_hop["linked_holdings"]
        one_hop_companies = one_hop["linked_companies"]
        if (
            one_hop_holdings
            or one_hop_companies
            or (one_hop["reaches_portfolio"] and not direct_portfolio_link)
        ):
            context_only = not one_hop_holdings and not one_hop_companies
            connected = ", ".join((one_hop_holdings + one_hop_companies)[:4])
            intermediary_labels = one_hop["intermediaries"]
            intermediaries = ", ".join(
                list(dict.fromkeys(intermediary_labels.values()))[:3]
            )
            route_description = (
                f" through {intermediaries}"
                if intermediaries
                else " through a stored relationship"
            )
            path_phrases = list(
                dict.fromkeys([*one_hop["path_phrases"], *nearest_connections])
            )
            intermediary_contexts: list[str] = []
            for intermediary_type, intermediary_id in intermediary_labels:
                intermediary_node = await self._load_node(
                    intermediary_type, intermediary_id
                )
                if intermediary_node is None:
                    continue
                intermediary_contexts.extend(
                    self._stored_mechanism_contexts(
                        intermediary_type, intermediary_node
                    )
                )
            mechanism = self._infer_portfolio_mechanism(
                node_label=label,
                node_type=node_type,
                linked_holdings=one_hop_holdings,
                linked_companies=one_hop_companies,
                direct_portfolio_link=False,
                context_texts=[
                    *intermediary_contexts,
                    *self._stored_mechanism_contexts(node_type, node),
                ],
            )
            return {
                "category": (
                    "portfolio-level context"
                    if context_only
                    else "connected portfolio context"
                ),
                "reason": (
                    f"Stored context attaches this node to the portfolio root{route_description}. "
                    "Holding linkage remains unresolved by this bounded check."
                    if context_only
                    else (
                        f"Stored relationships reach tracked names {connected}{route_description}. "
                        "This indirect path needs evidence of an economic effect."
                    )
                ),
                "linked_holdings": one_hop_holdings,
                "linked_companies": one_hop_companies,
                "direct_portfolio_link": direct_portfolio_link,
                "portfolio_connection_count": one_hop["portfolio_connection_count"]
                + int(direct_portfolio_link and not one_hop["reaches_portfolio"]),
                "graph_connection_count": len(direct_connections)
                + one_hop["traversed_connection_count"],
                "nearest_connections": path_phrases[:8],
                "portfolio_route_depth": 2,
                **({"portfolio_linkage_status": "unresolved"} if context_only else {}),
                **mechanism,
            }
        if direct_portfolio_link:
            mechanism = self._infer_portfolio_mechanism(
                node_label=label,
                node_type=node_type,
                linked_holdings=[],
                linked_companies=[],
                direct_portfolio_link=True,
                context_texts=self._stored_mechanism_contexts(node_type, node),
            )
            return {
                "category": "portfolio-level context",
                "reason": (
                    "This node is attached to the portfolio root. "
                    "Holding linkage remains unresolved by this bounded check."
                ),
                "linked_holdings": [],
                "linked_companies": [],
                "direct_portfolio_link": True,
                "portfolio_connection_count": 1,
                "graph_connection_count": len(direct_connections),
                "portfolio_linkage_status": "unresolved",
                "nearest_connections": nearest_connections[:6],
                **mechanism,
            }
        if direct_connections:
            reason = (
                "A two-hop check found no route to a live holding. "
                f"It started from {len(direct_connections)} direct graph relationship"
                f"{'' if len(direct_connections) == 1 else 's'}."
            )
        else:
            reason = "The graph has no direct relationships to check for a route to a live holding."
        return {
            "category": "broad context",
            "reason": reason,
            "linked_holdings": [],
            "linked_companies": [],
            "direct_portfolio_link": False,
            "portfolio_connection_count": 0,
            "graph_connection_count": len(direct_connections),
            "portfolio_linkage_status": "unresolved",
            "portfolio_route_depth": 2,
            "nearest_connections": nearest_connections[:6],
        }

    async def _one_hop_portfolio_connections(
        self,
        *,
        direct_connections: list[GraphConnectionResponse],
        tracked_position_ids: set[UUID],
        tracked_entity_ids: set[UUID],
        tracked_position_labels: dict[UUID, str],
        tracked_entity_labels: dict[UUID, str],
    ) -> dict[str, Any]:
        linked_holdings: list[str] = []
        linked_companies: list[str] = []
        holding_intermediaries: dict[tuple[str, UUID], str] = {}
        portfolio_intermediaries: dict[tuple[str, UUID], str] = {}
        holding_paths: list[str] = []
        portfolio_paths: list[str] = []
        reaches_portfolio = False
        intermediary_by_key = {
            (connection.node_type, connection.node_id): connection.label
            for connection in direct_connections
            if connection.node_type != "portfolio"
            and connection.relationship_type not in CLAIM_ENDPOINT_ROLES
        }
        if not intermediary_by_key:
            return self._empty_portfolio_route()
        intermediary_keys = list(intermediary_by_key)
        edges = (
            (
                await self.session.execute(
                    select(Edge).where(
                        Edge.relationship_type.not_in(CLAIM_ENDPOINT_ROLES),
                        or_(
                            tuple_(Edge.source_type, Edge.source_id).in_(
                                intermediary_keys
                            ),
                            tuple_(Edge.target_type, Edge.target_id).in_(
                                intermediary_keys
                            ),
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        for edge in edges:
            source_key = (edge.source_type, edge.source_id)
            target_key = (edge.target_type, edge.target_id)
            if source_key in intermediary_by_key:
                intermediary_key = source_key
                destination_type, destination_id = target_key
            elif target_key in intermediary_by_key:
                intermediary_key = target_key
                destination_type, destination_id = source_key
            else:
                continue

            destination_label = None
            if destination_type == "portfolio":
                reaches_portfolio = True
                destination_label = "Portfolio"
            elif (
                destination_type == "position"
                and destination_id in tracked_position_ids
            ):
                destination_label = tracked_position_labels.get(
                    destination_id, "Holding"
                )
                linked_holdings.append(destination_label)
            elif destination_type == "entity" and destination_id in tracked_entity_ids:
                destination_label = tracked_entity_labels.get(destination_id, "Company")
                linked_companies.append(destination_label)
            if destination_label:
                intermediary_label = intermediary_by_key[intermediary_key]
                intermediaries = (
                    portfolio_intermediaries
                    if destination_type == "portfolio"
                    else holding_intermediaries
                )
                intermediaries[intermediary_key] = intermediary_label
                relationship = edge.relationship_type.replace("_", " ")
                source, target = (
                    (intermediary_label, destination_label)
                    if source_key == intermediary_key
                    else (destination_label, intermediary_label)
                )
                paths = (
                    portfolio_paths
                    if destination_type == "portfolio"
                    else holding_paths
                )
                paths.append(f"{source} → {relationship} → {target}")

        linked_holdings = list(dict.fromkeys(linked_holdings))
        linked_companies = list(dict.fromkeys(linked_companies))
        return {
            "linked_holdings": linked_holdings,
            "linked_companies": linked_companies,
            "intermediaries": holding_intermediaries or portfolio_intermediaries,
            "path_phrases": list(dict.fromkeys(holding_paths or portfolio_paths)),
            "reaches_portfolio": reaches_portfolio,
            "portfolio_connection_count": (
                len(linked_holdings)
                + len(linked_companies)
                + (1 if reaches_portfolio else 0)
            ),
            "traversed_connection_count": len(edges),
        }

    @staticmethod
    def _empty_portfolio_route() -> dict[str, Any]:
        return {
            "linked_holdings": [],
            "linked_companies": [],
            "intermediaries": {},
            "path_phrases": [],
            "reaches_portfolio": False,
            "portfolio_connection_count": 0,
            "traversed_connection_count": 0,
        }

    async def _subject_mechanism_contexts(
        self,
        *,
        node_type: str,
        node_id: UUID | str,
        node,
    ) -> list[str]:
        subject_pairs: list[tuple[str, UUID]] = []
        try:
            subject_pairs.append((node_type, UUID(str(node_id))))
        except (TypeError, ValueError):
            return []

        if node_type == "position":
            entity_id = (
                await self.session.execute(
                    select(Security.entity_id).where(
                        Security.id == getattr(node, "security_id", None)
                    )
                )
            ).scalar_one_or_none()
            if entity_id is not None:
                subject_pairs.append(("entity", entity_id))

        context_texts: list[str] = []
        for subject_type, subject_id in subject_pairs:
            profile = (
                await self.session.execute(
                    select(Profile)
                    .where(
                        Profile.subject_type == subject_type,
                        Profile.subject_id == subject_id,
                    )
                    .order_by(desc(Profile.updated_at))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if profile is not None:
                context_texts.extend(
                    text
                    for text in (
                        profile.bull_case,
                        profile.bear_case,
                        profile.key_drivers,
                    )
                    if text and text.strip()
                )
            conclusion = (
                await self.session.execute(
                    select(ConclusionState)
                    .where(
                        ConclusionState.subject_type == subject_type,
                        ConclusionState.subject_id == subject_id,
                    )
                    .order_by(desc(ConclusionState.last_updated_at))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if conclusion is not None and conclusion.current_thesis_summary.strip():
                context_texts.append(conclusion.current_thesis_summary)
        return list(dict.fromkeys(context_texts))[:8]

    @staticmethod
    def _connection_phrases(
        connections: list[GraphConnectionResponse], node_label: str
    ) -> list[str]:
        phrases: list[str] = []
        for connection in connections:
            relation = connection.relationship_type.replace("_", " ")
            label = connection.label.strip()
            if label:
                source, target = (
                    (label, node_label)
                    if connection.direction == "incoming"
                    else (node_label, label)
                )
                phrases.append(f"{source} → {relation} → {target}")
        return list(dict.fromkeys(phrases))

    def _infer_portfolio_mechanism(
        self,
        *,
        node_label: str,
        node_type: str,
        linked_holdings: list[str],
        linked_companies: list[str],
        direct_portfolio_link: bool,
        context_texts: list[str] | None = None,
    ) -> dict[str, object]:
        explicit_links = [
            str(item)
            for item in [*linked_holdings, *linked_companies]
            if str(item).strip()
        ]
        context_texts = [
            str(text).strip() for text in (context_texts or []) if str(text).strip()
        ]

        if explicit_links or direct_portfolio_link:
            channel = self._portfolio_channel_from_text(
                node_label,
                explicit_links,
                context_texts=context_texts,
            )
            return {
                "portfolio_mechanism": channel["mechanism"],
                "portfolio_mechanism_status": channel["mechanism_status"],
                "next_test": channel["next_test"],
            }

        return {}

    def _stored_mechanism_contexts(self, node_type: str, node) -> list[str]:
        contexts: list[str] = []
        properties = getattr(node, "properties_json", None) or {}
        labeled_values = (
            ("Proposed mechanism", properties.get("proposed_mechanism")),
            ("Portfolio mechanism", properties.get("portfolio_mechanism")),
            ("Investment relevance", properties.get("investment_relevance")),
            ("Investment relevance", getattr(node, "investment_relevance", None)),
            ("Dominant channel", getattr(node, "dominant_channel", None)),
            ("Next test", properties.get("next_test")),
            ("Next test", getattr(node, "next_test", None)),
        )
        for label, value in labeled_values:
            if value and str(value).strip():
                contexts.append(f"{label}: {' '.join(str(value).split())}")
        body = self._node_body(node_type, node)
        if body:
            contexts.append(body)
        return list(dict.fromkeys(contexts))

    @staticmethod
    def _portfolio_channel_from_text(
        node_label: str,
        targets: list[str],
        *,
        context_texts: list[str] | None = None,
    ) -> dict[str, str]:
        target_text = (
            ", ".join([target for target in targets[:4] if target])
            or "the tracked portfolio"
        )
        normalized_contexts = [
            " ".join(str(text).split())
            for text in (context_texts or [])
            if str(text or "").strip()
        ]
        mechanism = GraphService._extract_labeled_context(
            normalized_contexts,
            labels=(
                "portfolio mechanism",
                "proposed mechanism",
                "investment relevance",
                "relevance",
                "dominant channel",
            ),
        )
        next_test = GraphService._extract_labeled_context(
            normalized_contexts,
            labels=("next test", "best next check"),
        )
        if mechanism:
            mechanism_text = (
                f"Unverified economic hypothesis for {target_text}: {mechanism}"
            )
            return {
                "mechanism_status": "unverified_hypothesis",
                "portfolio_mechanism": mechanism_text,
                "mechanism": mechanism_text,
                "next_test": next_test
                or "Check the premise, timing, source support and counterevidence before treating this hypothesis as an investment effect.",
            }

        return {
            "mechanism_status": "not_established",
            "mechanism": "",
            "next_test": next_test or "",
        }

    @staticmethod
    def _extract_labeled_context(
        contexts: list[str], *, labels: tuple[str, ...]
    ) -> str | None:
        all_labels = (
            "portfolio mechanism",
            "proposed mechanism",
            "investment relevance",
            "relevance",
            "dominant channel",
            "next test",
            "best next check",
            "actual/result",
            "price reaction",
            "freshness",
        )
        boundary = "|".join(re.escape(label) for label in all_labels)
        for context in contexts:
            for label in labels:
                match = re.search(
                    rf"(?:^|\s){re.escape(label)}:\s*(.+?)(?=\s(?:{boundary}):|$)",
                    context,
                    flags=re.IGNORECASE,
                )
                if match:
                    return match.group(1).strip()
        return None

    def _node_label(self, node_type: str, node) -> str:
        if node_type == "fact":
            return node.statement
        if node_type == "claim":
            return node.statement
        if node_type == "event":
            return node.title
        if node_type == "fundamental_metric":
            return readable_name(node.metric_name)
        if node_type == "market_setup_signal":
            return readable_name(node.signal_name)
        if node_type == "entity":
            return node.name
        if node_type == "theme":
            return node.name
        if node_type == "historical_episode":
            return node.name
        if node_type == "position":
            security = getattr(node, "security", None)
            entity_name = getattr(getattr(security, "entity", None), "name", None)
            ticker = getattr(security, "ticker", None)
            return ticker or entity_name or "Tracked position"
        if node_type == "source_item":
            return node.summary or "Processed source item"
        if node_type == "raw_evidence":
            return node.display_title or "Raw evidence"
        if node_type == "source":
            return node.name
        if node_type == "coverage_map":
            return "Coverage status"
        if node_type == "unresolved_question":
            return node.question_text
        if node_type == "conclusion":
            return node.current_thesis_summary or STANCE_LABELS.get(
                node.current_stance, readable_name(node.current_stance) or "View"
            )
        if node_type == "review_item":
            return node.trigger_reason or "Review queue item"
        if node_type == "lesson":
            return node.title
        if node_type == "shadow_experiment":
            return node.name
        if node_type == "experiment_result":
            alpha = getattr(node, "alpha", 0.0) or 0.0
            return f"Shadow result {float(alpha):+.2%}"
        if node_type == "portfolio":
            return "Portfolio"
        return str(getattr(node, "id", "unknown"))

    def _node_key(self, node_type: str, node_id: UUID | str) -> str:
        if node_type == "portfolio":
            node_id = SYNTHETIC_PORTFOLIO_ID
        return f"{node_type}:{node_id}"

    async def _node_is_autonomous(self, node_type: str, node: object) -> bool:
        """Resolves if a node was autonomously discovered/proposed."""
        if hasattr(node, "is_autonomous"):
            return bool(getattr(node, "is_autonomous"))

        # If it's an entity, check its profile
        if node_type == "entity":
            from investos.models.profile import Profile

            subject_id = getattr(node, "id", None)
            if subject_id:
                profile = (
                    await self.session.execute(
                        select(Profile).where(
                            Profile.subject_id == subject_id,
                            Profile.subject_type == "entity",
                        )
                    )
                ).scalar_one_or_none()
                if profile:
                    return bool(profile.is_autonomous)
        return False

    def _fundamental_metric_body(self, node) -> str | None:
        """Render a source-dated fundamental metric: value, period, relevance, freshness."""
        period_text = node.period_label or (
            node.as_of.isoformat() if node.as_of else None
        )
        value_bits = [
            (
                str(node.value_text).strip()
                if node.value_text and str(node.value_text).strip()
                else (
                    format(node.numeric_value, ",f")
                    if node.numeric_value is not None
                    else None
                )
            ),
            node.unit,
            node.currency,
        ]
        value_text = " ".join(bit for bit in value_bits if bit)
        body_parts = [
            f"Value: {value_text}" if value_text else None,
            f"Period/as-of: {period_text}" if period_text else None,
            (
                f"Relevance: {node.investment_relevance}"
                if node.investment_relevance
                else None
            ),
            (f"Freshness: {node.freshness_status}" if node.freshness_status else None),
            f"Next test: {node.next_test}" if node.next_test else None,
        ]
        return self._compact_body(
            " ".join(part for part in body_parts if part), max_chars=1200
        )

    def _market_setup_signal_body(self, node) -> str | None:
        """Render a setup signal as expectation, outcome, reaction, and next test."""
        body_parts = [
            node.setup_context,
            (f"Actual/result: {node.actual_context}" if node.actual_context else None),
            (f"Price reaction: {node.price_reaction}" if node.price_reaction else None),
            (
                f"Relevance: {node.investment_relevance}"
                if node.investment_relevance
                else None
            ),
            f"Next test: {node.next_test}" if node.next_test else None,
        ]
        return self._compact_body(
            " ".join(part for part in body_parts if part), max_chars=1200
        )

    def _node_body(self, node_type: str, node) -> str | None:
        if node_type in {"fact", "claim"}:
            return self._compact_body(node.statement)
        if node_type == "event":
            return self._compact_body(node.description or node.title)
        if node_type == "fundamental_metric":
            return self._fundamental_metric_body(node)
        if node_type == "market_setup_signal":
            return self._market_setup_signal_body(node)
        if node_type == "entity":
            return self._compact_body(node.description)
        if node_type == "theme":
            if str(node.description or "").strip() == _RECLASSIFIED_THEME_DESCRIPTION:
                return None
            return self._compact_body(node.description)
        if node_type == "historical_episode":
            parts = [
                node.description,
                (
                    f"Dominant channel: {node.dominant_channel}"
                    if node.dominant_channel
                    else None
                ),
                f"Lesson notes: {node.notes}" if node.notes else None,
            ]
            return self._compact_body(
                " ".join(part for part in parts if part), max_chars=1200
            )
        if node_type == "position":
            security = getattr(node, "security", None)
            ticker = getattr(security, "ticker", None) or "This position"
            entity_name = getattr(getattr(security, "entity", None), "name", None)
            quantity = float(node.quantity or 0.0)
            market_value = float(node.market_value or 0.0)
            pnl = float(node.unrealized_pnl or 0.0)
            target = (
                f"{ticker} · {entity_name}"
                if entity_name and entity_name != ticker
                else ticker
            )
            return self._compact_body(
                f"{target} is currently tracked as a {node.list_type.replace('_', ' ')} with "
                f"{quantity:.2f} shares, ${market_value:,.2f} market value, and "
                f"{pnl:+,.2f} unrealized P&L."
            )
        if node_type == "source_item":
            return self._compact_body(
                node.summary or node.extracted_text, max_chars=1100
            )
        if node_type == "raw_evidence":
            return self._compact_body(node.display_title)
        if node_type == "source":
            return self._compact_body(node.description)
        if node_type == "coverage_map":
            return self._compact_body(
                f"Coverage score is {float(node.overall_coverage_score or 0.0):.1f}. "
                f"High-tier evidence count: {node.high_tier_evidence_count}. "
                f"Contradictions logged: {node.contradiction_count}. "
                f"Unresolved contradictions: {node.unresolved_contradiction_count}."
            )
        if node_type == "unresolved_question":
            return self._compact_body(node.question_text)
        if node_type == "conclusion":
            return self._compact_body(node.current_thesis_summary)
        if node_type == "review_item":
            return self._compact_body(node.trigger_reason)
        if node_type == "lesson":
            return self._compact_body(node.summary)
        if node_type == "shadow_experiment":
            report = (node.final_portfolio_state_json or {}).get("report") or {}
            return self._compact_body(
                report.get("policy_assessment")
                or ((report.get("outcome_summary") or {}).get("reasoning"))
                or node.policy_description
            )
        if node_type == "experiment_result":
            return self._compact_body(node.reasoning)
        return None

    def _node_subtitle(self, node_type: str, node) -> str | None:
        if node_type == "fact":
            return f"{node.fact_type} · {node.importance}"
        if node_type == "claim":
            return f"{node.claim_type} · {node.importance}"
        if node_type == "event":
            return node.event_type
        if node_type == "fundamental_metric":
            ticker = f"{node.ticker} · " if node.ticker else ""
            value = f" · {node.value_text}" if node.value_text else ""
            return f"{ticker}{node.metric_family}{value}"
        if node_type == "market_setup_signal":
            ticker = f"{node.ticker} · " if node.ticker else ""
            return f"{ticker}{node.signal_family}"
        if node_type == "entity":
            return node.entity_type
        if node_type == "theme":
            return node.status
        if node_type == "historical_episode":
            end = node.end_time.year if node.end_time else "present"
            return f"{node.episode_type} · {node.start_time.year}-{end}"
        if node_type == "position":
            quantity = float(node.quantity or 0.0)
            return f"{node.list_type.replace('_', ' ')} · {quantity:.2f} shares"
        if node_type == "source_item":
            return node.processing_status
        if node_type == "raw_evidence":
            if (node.metadata_json or {}).get("knowledge_promotion_status") in {
                "quarantined",
                "reextraction_required",
            }:
                return "Excluded from active knowledge"
            return node.source_item_type
        if node_type == "source":
            return node.source_type
        if node_type == "coverage_map":
            return f"coverage {float(node.overall_coverage_score or 0.0):.1f}"
        if node_type == "unresolved_question":
            return f"urgency {node.urgency} · {node.status}"
        if node_type == "conclusion":
            return f"{node.current_stance} · {node.confidence_band}"
        if node_type == "review_item":
            priority = getattr(node, "priority_score", 0.0) or 0.0
            return f"{node.status} · priority {float(priority):.1f}"
        if node_type == "lesson":
            return node.lesson_type
        if node_type == "shadow_experiment":
            return node.run_status
        if node_type == "experiment_result":
            alpha = getattr(node, "alpha", 0.0) or 0.0
            return f"alpha {float(alpha):+.2%}"
        return None

    def _stored_web_edge(self, edge: Edge) -> GraphWebEdgeResponse:
        peer_basis = None
        if (edge.properties_json or {}).get("origin") == "portfolio_peer_context":
            peer_basis = edge.reasoning or "Shared holdings research or classification"
        return GraphWebEdgeResponse(
            id=edge.id,
            source_key=self._node_key(edge.source_type, edge.source_id),
            target_key=self._node_key(edge.target_type, edge.target_id),
            relationship_type=edge.relationship_type,
            confidence=float(edge.confidence or 0.0),
            portfolio_peer_basis=peer_basis,
        )

    async def _web_edges_touching_node(
        self,
        *,
        node_type: str,
        node_id: UUID,
        node,
        reads: _NeighborhoodReads,
        explicit: list[Edge] | None,
    ) -> list[GraphWebEdgeResponse]:
        output: OrderedDict[UUID, GraphWebEdgeResponse] = OrderedDict()
        if explicit is None:
            explicit = await self._edges_touching_node(
                node_type=node_type, node_id=node_id
            )
        for edge in explicit:
            output[edge.id] = self._stored_web_edge(edge)
        specs = await self._synthetic_connection_specs(
            node_type=node_type, node_id=node_id, node=node, reads=reads
        )
        # A web edge needs endpoint IDs, not the full detail of every possible
        # neighbor. The traversal loads admitted nodes and discards edges whose
        # endpoints were absent, retired or outside the bounded neighborhood.
        for other_type, other_id, relationship_type, confidence, direction in specs:
            source_type, source_id, target_type, target_id = (
                (node_type, node_id, other_type, other_id)
                if direction == "outgoing"
                else (other_type, other_id, node_type, node_id)
            )
            edge_id = self._synthetic_edge_id(
                source_type=source_type,
                source_id=source_id,
                target_type=target_type,
                target_id=target_id,
                relationship_type=relationship_type,
            )
            if edge_id not in output:
                output[edge_id] = GraphWebEdgeResponse(
                    id=edge_id,
                    source_key=self._node_key(source_type, source_id),
                    target_key=self._node_key(target_type, target_id),
                    relationship_type=relationship_type,
                    confidence=confidence,
                )
        return list(output.values())

    async def _synthetic_connection_specs(
        self,
        *,
        node_type: str,
        node_id: UUID,
        node,
        reads: _NeighborhoodReads | None = None,
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = []

        if node_type == "portfolio":
            positions = (
                (
                    await self.session.execute(
                        select(Position)
                        .where(Position.list_type == "holding", Position.quantity > 0)
                        .order_by(desc(Position.market_value))
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            for p in positions:
                specs.append(("position", p.id, "current_holding", 0.95, "outgoing"))

            profiles = (
                (
                    await self.session.execute(
                        select(Profile).order_by(desc(Profile.updated_at)).limit(40)
                    )
                )
                .scalars()
                .all()
            )
            for p in profiles:
                specs.append(
                    (p.subject_type, p.subject_id, "contains_profile", 0.9, "outgoing")
                )

            # Global lessons stay visible, but only after active holdings and profiles.
            lessons = (
                (
                    await self.session.execute(
                        select(Lesson).order_by(desc(Lesson.created_at)).limit(5)
                    )
                )
                .scalars()
                .all()
            )
            for l in lessons:
                specs.append(
                    ("lesson", l.id, "learned_global_lesson", 0.85, "outgoing")
                )
            metrics = (
                (
                    await self.session.execute(
                        select(FundamentalMetric)
                        .where(
                            FundamentalMetric.is_deprecated.is_(False),
                            FundamentalMetric.subject_type == "portfolio",
                        )
                        .order_by(
                            desc(FundamentalMetric.as_of),
                            desc(FundamentalMetric.public_time),
                            desc(FundamentalMetric.created_at),
                        )
                        .limit(10)
                    )
                )
                .scalars()
                .all()
            )
            for metric in metrics:
                specs.append(
                    (
                        "fundamental_metric",
                        metric.id,
                        "has_fundamental_metric",
                        0.84,
                        "outgoing",
                    )
                )
            setup_signals = (
                (
                    await self.session.execute(
                        select(MarketSetupSignal)
                        .where(
                            MarketSetupSignal.is_deprecated.is_(False),
                            MarketSetupSignal.subject_type == "portfolio",
                        )
                        .order_by(
                            desc(MarketSetupSignal.public_time),
                            desc(MarketSetupSignal.created_at),
                        )
                        .limit(8)
                    )
                )
                .scalars()
                .all()
            )
            for signal in setup_signals:
                specs.append(
                    (
                        "market_setup_signal",
                        signal.id,
                        "has_market_setup",
                        0.82,
                        "outgoing",
                    )
                )
        elif node_type in {"entity", "theme"}:
            specs.extend(
                await self._subject_operating_specs(
                    subject_type=node_type, subject_id=node_id, reads=reads
                )
            )
        elif node_type == "position":
            specs.extend(await self._position_specs(node))
        elif node_type in {
            "fact",
            "claim",
            "event",
            "source_item",
            "fundamental_metric",
            "market_setup_signal",
        }:
            specs.extend(
                await self._knowledge_context_specs(
                    node_type=node_type, node=node, reads=reads
                )
            )
        elif node_type == "conclusion":
            specs.extend(await self._conclusion_specs(node, reads=reads))
        elif node_type == "coverage_map":
            specs.extend(await self._coverage_specs(node, reads=reads))
        elif node_type == "unresolved_question":
            specs.extend(await self._question_specs(node))
        elif node_type == "review_item":
            specs.extend(await self._review_specs(node))
        elif node_type == "shadow_experiment":
            specs.extend(await self._shadow_specs(node))
        elif node_type == "experiment_result":
            specs.extend(await self._experiment_result_specs(node))
        elif node_type == "lesson":
            specs.extend(await self._lesson_specs(node))
        elif node_type == "raw_evidence":
            if getattr(node, "source_id", None):
                specs.append(("source", node.source_id, "from_source", 0.9, "incoming"))
            # Link back to items it contains
            items = (
                (
                    await self.session.execute(
                        select(SourceItem).where(SourceItem.raw_evidence_id == node_id)
                    )
                )
                .scalars()
                .all()
            )
            for item in items:
                specs.append(
                    ("source_item", item.id, "extracted_item", 0.85, "outgoing")
                )
        elif node_type == "source":
            # Global source link
            specs.append(
                (
                    "portfolio",
                    SYNTHETIC_PORTFOLIO_ID,
                    "source_for_portfolio",
                    0.7,
                    "incoming",
                )
            )

        return specs

    async def _synthetic_connections(
        self,
        *,
        node_type: str,
        node_id: UUID,
        node,
    ) -> list[GraphConnectionResponse]:
        specs = await self._synthetic_connection_specs(
            node_type=node_type, node_id=node_id, node=node
        )
        connections: list[GraphConnectionResponse] = []
        seen: set[tuple[str, UUID, str]] = set()
        for other_type, other_id, relationship_type, confidence, direction in specs:
            other_node = await self._load_node(other_type, other_id)
            if other_node is None:
                continue
            key = (direction, other_id, relationship_type)
            if key in seen:
                continue
            seen.add(key)
            connections.append(
                GraphConnectionResponse(
                    edge_id=self._synthetic_edge_id(
                        source_type=(
                            node_type if direction == "outgoing" else other_type
                        ),
                        source_id=node_id if direction == "outgoing" else other_id,
                        target_type=(
                            other_type if direction == "outgoing" else node_type
                        ),
                        target_id=other_id if direction == "outgoing" else node_id,
                        relationship_type=relationship_type,
                    ),
                    direction=direction,
                    relationship_type=relationship_type,
                    confidence=confidence,
                    node_id=other_id,
                    node_type=other_type,
                    label=self._node_label(other_type, other_node),
                    subtitle=self._node_subtitle(other_type, other_node),
                    tier=getattr(other_node, "tier", None),
                    created_at=getattr(other_node, "created_at", None),
                )
            )
        return connections

    async def _subject_operating_specs(
        self,
        *,
        subject_type: str,
        subject_id: UUID,
        reads: _NeighborhoodReads | None = None,
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = []
        # Rows batched for the whole traversal frontier, when available.
        prefetched = (
            reads.entity_rows.get(subject_id)
            if reads is not None and subject_type == "entity"
            else None
        )
        conclusion = await self._subject_conclusion(
            subject_type, subject_id, reads=reads
        )
        coverage = await self._subject_coverage(subject_type, subject_id, reads=reads)
        if conclusion is not None:
            specs.append(
                ("conclusion", conclusion.id, "has_accepted_state", 0.95, "outgoing")
            )
        if coverage is not None:
            specs.append(
                ("coverage_map", coverage.id, "monitored_by", 0.82, "outgoing")
            )
            questions = (
                prefetched["questions"]
                if prefetched is not None
                else (
                    await self.session.execute(
                        select(UnresolvedQuestion)
                        .where(
                            UnresolvedQuestion.coverage_map_id == coverage.id,
                            UnresolvedQuestion.status.in_(["open", "investigating"]),
                        )
                        .order_by(
                            desc(UnresolvedQuestion.urgency),
                            desc(UnresolvedQuestion.created_at),
                        )
                        .limit(6)
                    )
                )
                .scalars()
                .all()
            )
            for question in questions:
                specs.append(
                    (
                        "unresolved_question",
                        question.id,
                        "watching_for",
                        0.86,
                        "outgoing",
                    )
                )
        review_items = (
            prefetched["reviews"]
            if prefetched is not None
            else await self._subject_review_items(
                subject_type,
                subject_id,
                conclusion_id=conclusion.id if conclusion else None,
            )
        )
        for review in review_items[:6]:
            specs.append(("review_item", review.id, "needs_review", 0.88, "outgoing"))
        if subject_type == "entity":
            positions = (
                prefetched["positions"]
                if prefetched is not None
                else await self._entity_positions(subject_id)
            )
            for position in positions[:4]:
                relationship = (
                    "currently_held"
                    if position.list_type == "holding"
                    else f"tracked_as_{position.list_type}"
                )
                specs.append(("position", position.id, relationship, 0.9, "outgoing"))
            metrics = (
                prefetched["metrics"]
                if prefetched is not None
                else (
                    await self.session.execute(
                        select(FundamentalMetric)
                        .where(
                            FundamentalMetric.is_deprecated.is_(False),
                            or_(
                                FundamentalMetric.entity_id == subject_id,
                                (
                                    (FundamentalMetric.subject_type == "entity")
                                    & (FundamentalMetric.subject_id == subject_id)
                                ),
                            ),
                        )
                        .order_by(
                            desc(FundamentalMetric.as_of),
                            desc(FundamentalMetric.public_time),
                            desc(FundamentalMetric.created_at),
                        )
                        .limit(8)
                    )
                )
                .scalars()
                .all()
            )
            for metric in metrics:
                specs.append(
                    (
                        "fundamental_metric",
                        metric.id,
                        "has_fundamental_metric",
                        0.86,
                        "outgoing",
                    )
                )
            setup_signals = (
                prefetched["setups"]
                if prefetched is not None
                else (
                    await self.session.execute(
                        select(MarketSetupSignal)
                        .where(
                            MarketSetupSignal.is_deprecated.is_(False),
                            or_(
                                MarketSetupSignal.entity_id == subject_id,
                                (
                                    (MarketSetupSignal.subject_type == "entity")
                                    & (MarketSetupSignal.subject_id == subject_id)
                                ),
                            ),
                        )
                        .order_by(
                            desc(MarketSetupSignal.public_time),
                            desc(MarketSetupSignal.created_at),
                        )
                        .limit(6)
                    )
                )
                .scalars()
                .all()
            )
            for signal in setup_signals:
                specs.append(
                    (
                        "market_setup_signal",
                        signal.id,
                        "has_market_setup",
                        0.84,
                        "outgoing",
                    )
                )
            experiments = (
                prefetched["experiments"]
                if prefetched is not None
                else await self._entity_shadow_experiments(subject_id)
            )
            for experiment in experiments[:4]:
                specs.append(
                    (
                        "shadow_experiment",
                        experiment.id,
                        "tested_in_shadow",
                        0.8,
                        "outgoing",
                    )
                )
        return specs

    async def _position_specs(
        self, position: Position
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = []
        security = await self.session.get(Security, position.security_id)
        if security is not None:
            specs.append(
                (
                    "entity",
                    security.entity_id,
                    "represents_exposure_to",
                    0.95,
                    "outgoing",
                )
            )
        specs.append(
            (
                "portfolio",
                SYNTHETIC_PORTFOLIO_ID,
                "belongs_to_portfolio",
                0.8,
                "incoming",
            )
        )
        return specs

    async def _knowledge_context_specs(
        self, *, node_type: str, node, reads: _NeighborhoodReads | None = None
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = []
        if reads is not None and getattr(node, "source_item_id", None):
            source_item = await reads.node("source_item", node.source_item_id)
            source_items = [source_item] if source_item is not None else []
        elif (
            reads is not None
            and node_type == "event"
            and node.id in reads.event_source_items
        ):
            source_items = reads.event_source_items[node.id]
        else:
            source_items = await self._source_items_for_extracted_node(node_type, node)
        seen: set[tuple[str, UUID, str]] = set()

        for source_item in source_items[:2]:
            key = ("source_item", source_item.id, "shares_source_context")
            if node_type != "source_item" and key not in seen:
                seen.add(key)
                specs.append(
                    (
                        "source_item",
                        source_item.id,
                        "shares_source_context",
                        0.84,
                        "outgoing",
                    )
                )

            sibling_specs = await self._sibling_evidence_specs(
                source_item.id, getattr(node, "id", None), reads=reads
            )
            for sibling in sibling_specs:
                sibling_key = (sibling[0], sibling[1], sibling[2])
                if sibling_key in seen:
                    continue
                seen.add(sibling_key)
                specs.append(sibling)
        return specs

    async def _conclusion_specs(
        self, conclusion: ConclusionState, *, reads: _NeighborhoodReads | None = None
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = [
            (
                conclusion.subject_type,
                conclusion.subject_id,
                "describes",
                0.95,
                "outgoing",
            )
        ]
        coverage = await self._subject_coverage(
            conclusion.subject_type, conclusion.subject_id, reads=reads
        )
        if coverage is not None:
            specs.append(("coverage_map", coverage.id, "measured_by", 0.82, "outgoing"))
            questions = (
                (
                    await self.session.execute(
                        select(UnresolvedQuestion)
                        .where(
                            UnresolvedQuestion.coverage_map_id == coverage.id,
                            UnresolvedQuestion.status.in_(["open", "investigating"]),
                        )
                        .order_by(
                            desc(UnresolvedQuestion.urgency),
                            desc(UnresolvedQuestion.created_at),
                        )
                        .limit(6)
                    )
                )
                .scalars()
                .all()
            )
            for question in questions:
                specs.append(
                    (
                        "unresolved_question",
                        question.id,
                        "exposes_gap",
                        0.82,
                        "outgoing",
                    )
                )
        reviews = (
            (
                await self.session.execute(
                    select(ReviewQueueItem)
                    .where(
                        ReviewQueueItem.item_type == "conclusion",
                        ReviewQueueItem.item_id == conclusion.id,
                    )
                    .order_by(
                        desc(ReviewQueueItem.priority_score),
                        desc(ReviewQueueItem.created_at),
                    )
                    .limit(4)
                )
            )
            .scalars()
            .all()
        )
        for review in reviews:
            specs.append(("review_item", review.id, "needs_review", 0.9, "outgoing"))
        return specs

    async def _coverage_specs(
        self, coverage: CoverageMap, *, reads: _NeighborhoodReads | None = None
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = [
            (
                coverage.subject_type,
                coverage.subject_id,
                "about_subject",
                0.82,
                "outgoing",
            )
        ]
        conclusion = await self._subject_conclusion(
            coverage.subject_type, coverage.subject_id, reads=reads
        )
        if conclusion is not None:
            specs.append(("conclusion", conclusion.id, "scores", 0.8, "outgoing"))
        questions = (
            (
                await self.session.execute(
                    select(UnresolvedQuestion)
                    .where(
                        UnresolvedQuestion.coverage_map_id == coverage.id,
                        UnresolvedQuestion.status.in_(["open", "investigating"]),
                    )
                    .order_by(
                        desc(UnresolvedQuestion.urgency),
                        desc(UnresolvedQuestion.created_at),
                    )
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        for question in questions:
            specs.append(
                ("unresolved_question", question.id, "tracks_gap", 0.86, "outgoing")
            )
        return specs

    async def _question_specs(
        self, question: UnresolvedQuestion
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = [
            ("coverage_map", question.coverage_map_id, "tracked_in", 0.86, "outgoing")
        ]
        coverage = (
            await self.session.execute(
                select(CoverageMap).where(CoverageMap.id == question.coverage_map_id)
            )
        ).scalar_one_or_none()
        if coverage is not None:
            specs.append(
                (
                    coverage.subject_type,
                    coverage.subject_id,
                    "about_subject",
                    0.84,
                    "outgoing",
                )
            )
        return specs

    async def _review_specs(
        self, review: ReviewQueueItem
    ) -> list[tuple[str, UUID, str, float, str]]:
        target_type = self._review_graph_type(review.item_type)
        if target_type is None:
            return []
        return [(target_type, review.item_id, "reviews", 0.88, "outgoing")]

    async def _shadow_specs(
        self, experiment: ShadowExperiment
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = []
        result = (
            await self.session.execute(
                select(ExperimentResult).where(
                    ExperimentResult.experiment_id == experiment.id
                )
            )
        ).scalar_one_or_none()
        if result is not None:
            specs.append(
                ("experiment_result", result.id, "produced_result", 0.94, "outgoing")
            )
            lessons = (
                (
                    await self.session.execute(
                        select(Lesson)
                        .join(
                            LessonObservation,
                            LessonObservation.lesson_id == Lesson.id,
                        )
                        .where(LessonObservation.experiment_result_id == result.id)
                        .order_by(desc(Lesson.created_at))
                        .limit(4)
                    )
                )
                .scalars()
                .all()
            )
            for lesson in lessons:
                specs.append(("lesson", lesson.id, "taught", 0.9, "outgoing"))
        for entity_id in await self._shadow_entity_ids(experiment):
            specs.append(("entity", entity_id, "simulates", 0.76, "outgoing"))
        return specs

    async def _experiment_result_specs(
        self, result: ExperimentResult
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = [
            ("shadow_experiment", result.experiment_id, "result_of", 0.94, "outgoing")
        ]
        lessons = (
            (
                await self.session.execute(
                    select(Lesson)
                    .join(
                        LessonObservation,
                        LessonObservation.lesson_id == Lesson.id,
                    )
                    .where(LessonObservation.experiment_result_id == result.id)
                    .order_by(desc(Lesson.created_at))
                    .limit(4)
                )
            )
            .scalars()
            .all()
        )
        for lesson in lessons:
            specs.append(("lesson", lesson.id, "generated_lesson", 0.9, "outgoing"))
        return specs

    async def _lesson_specs(
        self, lesson: Lesson
    ) -> list[tuple[str, UUID, str, float, str]]:
        result_ids = list(
            (
                await self.session.execute(
                    select(LessonObservation.experiment_result_id).where(
                        LessonObservation.lesson_id == lesson.id
                    )
                )
            )
            .scalars()
            .all()
        )
        if not result_ids and lesson.originating_experiment_result_id:
            result_ids = [lesson.originating_experiment_result_id]
        return [
            ("experiment_result", result_id, "learned_from", 0.9, "outgoing")
            for result_id in result_ids[:12]
        ]

    async def _subject_coverage(
        self,
        subject_type: str,
        subject_id: UUID,
        *,
        reads: _NeighborhoodReads | None = None,
    ) -> CoverageMap | None:
        key = (subject_type, subject_id)
        if reads is not None and key in reads.coverage_maps:
            return reads.coverage_maps[key]
        return await self.canonical.get_coverage_map(
            subject_type=subject_type,
            subject_id=subject_id,
        )

    async def _subject_conclusion(
        self,
        subject_type: str,
        subject_id: UUID,
        *,
        reads: _NeighborhoodReads | None = None,
    ) -> ConclusionState | None:
        key = (subject_type, subject_id)
        if reads is not None and key in reads.conclusions:
            return reads.conclusions[key]
        return await self.canonical.get_conclusion_state(
            subject_type=subject_type,
            subject_id=subject_id,
        )

    async def _subject_review_items(
        self,
        subject_type: str,
        subject_id: UUID,
        *,
        conclusion_id: UUID | None,
    ) -> list[ReviewQueueItem]:
        clauses = [
            (ReviewQueueItem.item_type == subject_type)
            & (ReviewQueueItem.item_id == subject_id)
        ]
        if conclusion_id is not None:
            clauses.append(
                (ReviewQueueItem.item_type == "conclusion")
                & (ReviewQueueItem.item_id == conclusion_id)
            )
        return list(
            (
                await self.session.execute(
                    select(ReviewQueueItem)
                    .where(or_(*clauses))
                    .order_by(
                        desc(ReviewQueueItem.priority_score),
                        desc(ReviewQueueItem.created_at),
                    )
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )

    async def _recent_shadow_experiments(self) -> list[ShadowExperiment]:
        return list(
            await self.session.scalars(
                select(ShadowExperiment)
                .order_by(desc(ShadowExperiment.created_at))
                .limit(40)
            )
        )

    async def _entity_shadow_experiments(
        self, entity_id: UUID
    ) -> list[ShadowExperiment]:
        security_rows = (
            (
                await self.session.execute(
                    select(Security).where(Security.entity_id == entity_id)
                )
            )
            .scalars()
            .all()
        )
        security_ids = [str(item.id) for item in security_rows]
        if not security_ids:
            return []
        experiments = (
            (
                await self.session.execute(
                    select(ShadowExperiment)
                    .order_by(desc(ShadowExperiment.created_at))
                    .limit(40)
                )
            )
            .scalars()
            .all()
        )
        matched: list[ShadowExperiment] = []
        for experiment in experiments:
            positions = (experiment.initial_portfolio_state_json or {}).get(
                "positions"
            ) or []
            if any(
                (position.get("security_id") in security_ids) for position in positions
            ):
                matched.append(experiment)
        return matched[:6]

    async def _shadow_entity_ids(self, experiment: ShadowExperiment) -> list[UUID]:
        positions = (experiment.initial_portfolio_state_json or {}).get(
            "positions"
        ) or []
        security_ids: list[UUID] = []
        for position in positions:
            raw_security_id = position.get("security_id")
            if not raw_security_id:
                continue
            try:
                security_ids.append(UUID(str(raw_security_id)))
            except (ValueError, TypeError):
                continue
        if not security_ids:
            return []
        security_rows = (
            (
                await self.session.execute(
                    select(Security).where(Security.id.in_(security_ids))
                )
            )
            .scalars()
            .all()
        )
        entity_ids = OrderedDict((item.entity_id, None) for item in security_rows)
        return list(entity_ids.keys())[:8]

    async def _entity_positions(self, entity_id: UUID) -> list[Position]:
        return list(
            (
                await self.session.execute(
                    select(Position)
                    .join(Security, Position.security_id == Security.id)
                    .where(
                        Security.entity_id == entity_id,
                        Position.list_type.in_(["holding", "watchlist", "considering"]),
                    )
                    .order_by(desc(Position.market_value), desc(Position.added_at))
                    .limit(6)
                )
            )
            .scalars()
            .all()
        )

    async def _sibling_evidence_specs(
        self,
        source_item_id: UUID,
        current_node_id: UUID | None,
        *,
        reads: _NeighborhoodReads | None = None,
    ) -> list[tuple[str, UUID, str, float, str]]:
        if reads is not None and source_item_id in reads.siblings:
            specs = reads.siblings[source_item_id]
        else:
            specs = await self._sibling_evidence_candidates(source_item_id)
            if reads is not None:
                reads.siblings[source_item_id] = specs
        return [item for item in specs if item[1] != current_node_id][:8]

    async def _sibling_evidence_candidates_for(
        self, source_item_ids: list[UUID]
    ) -> dict[UUID, list[tuple[str, UUID, str, float, str]]]:
        """``_sibling_evidence_candidates`` for many source items in three queries."""
        specs: dict[UUID, list[tuple[str, UUID, str, float, str]]] = {
            source_item_id: [] for source_item_id in source_item_ids
        }
        for node_type, model in (("claim", Claim), ("fact", Fact)):
            rows = await _top_per_key(
                self.session,
                model,
                model.source_item_id,
                source_item_ids,
                [desc(model.created_at)],
                6,
            )
            for source_item_id, items in rows.items():
                specs[source_item_id].extend(
                    (node_type, row.id, "shares_source_context", 0.76, "outgoing")
                    for row in items
                )
        event_edges = await _top_per_key(
            self.session,
            Edge,
            Edge.target_id,
            source_item_ids,
            [desc(Edge.created_at)],
            4,
            Edge.source_type == "event",
            Edge.target_type == "source_item",
        )
        for source_item_id, edges in event_edges.items():
            specs[source_item_id].extend(
                ("event", edge.source_id, "shares_source_context", 0.76, "outgoing")
                for edge in edges
            )
        return specs

    async def _sibling_evidence_candidates(
        self, source_item_id: UUID
    ) -> list[tuple[str, UUID, str, float, str]]:
        specs: list[tuple[str, UUID, str, float, str]] = []
        for node_type, model in (("claim", Claim), ("fact", Fact)):
            rows = (
                (
                    await self.session.execute(
                        select(model)
                        .where(model.source_item_id == source_item_id)
                        .order_by(desc(model.created_at))
                        .limit(6)
                    )
                )
                .scalars()
                .all()
            )
            for row in rows:
                specs.append(
                    (node_type, row.id, "shares_source_context", 0.76, "outgoing")
                )

        event_edges = (
            (
                await self.session.execute(
                    select(Edge)
                    .where(
                        Edge.source_type == "event",
                        Edge.target_type == "source_item",
                        Edge.target_id == source_item_id,
                    )
                    .order_by(desc(Edge.created_at))
                    .limit(4)
                )
            )
            .scalars()
            .all()
        )
        for edge in event_edges:
            specs.append(
                ("event", edge.source_id, "shares_source_context", 0.76, "outgoing")
            )
        return specs

    def _review_graph_type(self, item_type: str) -> str | None:
        mapping = {
            "entity": "entity",
            "theme": "theme",
            "conclusion": "conclusion",
            "shadow_experiment": "shadow_experiment",
        }
        return mapping.get(item_type)

    def _synthetic_edge_id(
        self,
        *,
        source_type: str,
        source_id: UUID,
        target_type: str,
        target_id: UUID,
        relationship_type: str,
    ) -> UUID:
        return uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"{source_type}:{source_id}:{relationship_type}:{target_type}:{target_id}",
        )

    async def _source_items_for_evidence_ids(
        self, evidence_ids: list[UUID]
    ) -> list[SourceItem]:
        output: list[SourceItem] = []
        for evidence_id in evidence_ids:
            for node_type in ("fact", "claim", "event"):
                node = await self._load_node(node_type, evidence_id)
                if node is None:
                    continue
                output.extend(
                    await self._source_items_for_extracted_node(node_type, node)
                )
                break
            else:
                raw = await self._load_node("raw_evidence", evidence_id)
                if raw is not None:
                    source_item = (
                        (
                            await self.session.execute(
                                select(SourceItem)
                                .where(SourceItem.raw_evidence_id == raw.id)
                                .order_by(desc(SourceItem.created_at))
                            )
                        )
                        .scalars()
                        .first()
                    )
                    if source_item is not None:
                        output.append(source_item)
        return output

    async def _source_items_matching_text(self, text: str) -> list[SourceItem]:
        terms = [
            token.strip() for token in re.split(r"\W+", text) if len(token.strip()) >= 4
        ][:4]
        if not terms:
            return []
        clauses = [SourceItem.summary.ilike(f"%{term}%") for term in terms]
        return list(
            (
                await self.session.execute(
                    select(SourceItem)
                    .where(or_(*clauses))
                    .order_by(desc(SourceItem.created_at))
                    .limit(4)
                )
            )
            .scalars()
            .all()
        )

    def _compact_body(self, text: str | None, *, max_chars: int = 900) -> str | None:
        if not text:
            return None
        cleaned = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", text)
        cleaned = re.sub(r"https?://\S+", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if len(cleaned) <= max_chars:
            return cleaned
        return cleaned[: max_chars - 1].rstrip() + "…"
