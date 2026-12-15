from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, case, desc, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.models.catalog import SourceClaimRecord
from investos.models.conclusion import ConclusionState
from investos.models.coverage import (
    CoverageMap,
    MissingEvidenceClass,
    UnresolvedQuestion,
)
from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.knowledge import Claim, Event, Fact
from investos.models.portfolio import Position
from investos.models.profile import Profile
from investos.models.review import ReviewQueueItem
from investos.models.shadow import ExperimentResult, ShadowExperiment
from investos.models.source import Source
from investos.models.theme import Theme
from investos.schemas.review import (
    ReviewDomain,
    ReviewQueueItemResponse,
    ReviewQueuePageResponse,
)
from investos.services.artifact_hygiene import (
    is_artifact_question_text,
    is_artifact_subject_name,
)
from investos.services.canonical_state import CanonicalStateService
from investos.services.claim_record_identity import representative_claim_record
from investos.services.ownership_signals import OwnershipSignalService
from investos.services.question_lifecycle import (
    ACTIVE_QUESTION_STATUSES,
    QuestionLifecycleService,
)
from investos.services.receipt_attention import ReceiptAttentionService
from investos.services.source_claim_policy import (
    days_between,
    source_claim_due_at,
    source_claim_due_at_sql,
    source_claim_priority,
)

SOURCE_CLAIM_REVIEW_LIMIT = 75
PORTFOLIO_MONITOR_REVIEW_LIMIT = 5
RECEIPT_REVIEW_TYPES = {
    "raw_evidence",
    "mailbox_identity",
    "mailbox_receipt",
    "corporate_action",
    "account_transfer",
}


RESEARCH_QUESTION_TRIGGER = "Open research question:"
ActedOnBy = Literal["owner", "prophet"]


class ReviewService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def list_queue(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        domain: ReviewDomain | None = None,
        exclude_item_type: str | None = None,
        acted_on_by: ActedOnBy | None = None,
    ) -> list[ReviewQueueItemResponse]:
        items = (
            await self.session.scalars(
                self._queue_statement(domain, exclude_item_type, acted_on_by)
                .limit(limit)
                .offset(offset)
            )
        ).all()
        return await self._serialize_items(items)

    async def portfolio_monitor_queue(
        self, *, position_ids: set[UUID], entity_ids: set[UUID]
    ) -> tuple[int, list[ReviewQueueItemResponse]]:
        relevant = or_(
            (ReviewQueueItem.item_type == "position")
            & ReviewQueueItem.item_id.in_(position_ids),
            (ReviewQueueItem.item_type == "entity")
            & ReviewQueueItem.item_id.in_(entity_ids),
            ReviewQueueItem.item_type == "shadow_experiment",
        )
        # Count all matches in the same statement that selects the ranked preview.
        rows = (
            await self.session.execute(
                self._queue_statement()
                .where(relevant)
                .add_columns(func.count().over())
                .limit(PORTFOLIO_MONITOR_REVIEW_LIMIT)
            )
        ).all()
        return (rows[0][1] if rows else 0), await self._serialize_items(
            [item for item, _ in rows]
        )

    async def queue_page(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        domain: ReviewDomain | None = None,
        exclude_item_type: str | None = None,
        acted_on_by: ActedOnBy | None = None,
    ) -> ReviewQueuePageResponse:
        type_counts = await self.queue_type_counts(
            domain, exclude_item_type, acted_on_by
        )
        return ReviewQueuePageResponse(
            items=await self.list_queue(
                limit=limit,
                offset=offset,
                domain=domain,
                exclude_item_type=exclude_item_type,
                acted_on_by=acted_on_by,
            ),
            total=sum(type_counts.values()),
            counts=await self.queue_counts(acted_on_by),
            type_counts=type_counts,
            prophets_work=sum(
                (
                    await self.queue_type_counts(domain, exclude_item_type, "prophet")
                ).values()
            ),
        )

    async def queue_type_counts(
        self,
        domain: ReviewDomain | None = None,
        exclude_item_type: str | None = None,
        acted_on_by: ActedOnBy | None = None,
    ) -> dict[str, int]:
        return dict(
            (
                await self.session.execute(
                    select(ReviewQueueItem.item_type, func.count())
                    .where(
                        *self._queue_conditions(domain, exclude_item_type, acted_on_by)
                    )
                    .group_by(ReviewQueueItem.item_type)
                )
            ).all()
        )

    @staticmethod
    def _queue_conditions(
        domain: ReviewDomain | None = None,
        exclude_item_type: str | None = None,
        acted_on_by: ActedOnBy | None = None,
    ) -> list:
        conditions = [ReviewQueueItem.status.in_(["pending", "in_review"])]
        if domain is not None:
            conditions.append(ReviewQueueItem.review_domain == domain)
        if exclude_item_type is not None:
            conditions.append(ReviewQueueItem.item_type != exclude_item_type)
        if acted_on_by == "prophet":
            conditions.append(ReviewService.prophets_work())
        elif acted_on_by == "owner":
            conditions.append(not_(ReviewService.prophets_work()))
        return conditions

    @staticmethod
    def prophets_work():
        """Review items Prophet acts on itself, not decisions for the owner
        (2026-12-03: Review holds only decisions he alone can make):

        - a checkpoint of a paper run Prophet started;
        - a source claim, which Prophet's scheduled assessment settles;
        - an open research question, owned by Prophet's research (its next
          step is research, and the research loop works through these items);
        - a holding whose view Prophet is still researching.

        They stay listed and rank after the owner's decisions.
        """
        initiated_by = ShadowExperiment.initial_portfolio_state_json[
            ("experiment_context", "initiated_by")
        ].astext
        prophets_own_run = (
            select(ShadowExperiment.id)
            .where(
                ReviewQueueItem.item_type == "shadow_experiment",
                ShadowExperiment.id == ReviewQueueItem.item_id,
                func.coalesce(initiated_by, "user") != "user",
            )
            .exists()
        )
        return or_(
            prophets_own_run,
            ReviewQueueItem.item_type == "source_claim_record",
            # Only what the review refresh itself queued from Prophet's
            # research; a retained item is a person's decision whatever its
            # wording.
            and_(
                ReviewQueueItem.queue_owner == "review_refresh",
                ReviewQueueItem.review_domain == "investment",
                or_(
                    ReviewQueueItem.trigger_reason.startswith(
                        RESEARCH_QUESTION_TRIGGER
                    ),
                    ReviewQueueItem.item_type == "position",
                ),
            ),
        )

    def _queue_statement(
        self,
        domain: ReviewDomain | None = None,
        exclude_item_type: str | None = None,
        acted_on_by: ActedOnBy | None = None,
    ):
        return (
            select(ReviewQueueItem)
            .where(*self._queue_conditions(domain, exclude_item_type, acted_on_by))
            .order_by(
                self.prophets_work(),
                desc(ReviewQueueItem.priority_score),
                desc(ReviewQueueItem.created_at),
                ReviewQueueItem.id,
            )
        )

    async def queue_counts(
        self, acted_on_by: ActedOnBy | None = None
    ) -> dict[ReviewDomain, int]:
        rows = await self.session.execute(
            select(ReviewQueueItem.review_domain, func.count())
            .where(*self._queue_conditions(acted_on_by=acted_on_by))
            .group_by(ReviewQueueItem.review_domain)
        )
        return {"investment": 0, "portfolio_data": 0, **dict(rows.all())}

    async def queue_count(
        self,
        domain: ReviewDomain | None = None,
        acted_on_by: ActedOnBy | None = None,
    ) -> int:
        return (
            await self.session.scalar(
                select(func.count())
                .select_from(ReviewQueueItem)
                .where(*self._queue_conditions(domain, acted_on_by=acted_on_by))
            )
            or 0
        )

    async def queued_item(self, item_id: UUID) -> ReviewQueueItemResponse | None:
        item = await self.session.get(ReviewQueueItem, item_id)
        if not item or item.status not in {"pending", "in_review"}:
            return None
        return (await self._serialize_items([item]))[0]

    async def refresh_queue(self) -> list[ReviewQueueItemResponse]:
        await self.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtext("prophet:review-refresh")))
        )
        await ReceiptAttentionService(self.session).refresh()
        generated: list[ReviewQueueItem] = []
        await self._queue_unresolved_questions(generated)
        await self._queue_holdings_needing_review(generated)
        await self._queue_source_claim_assessments(generated)
        await OwnershipSignalService(self.session).queue_review_items()
        await self._queue_shadow_followups(generated)
        await self._refresh_computed_items(generated)

        # Keep human work in progress; deduplicate only this refresher's output.
        await self._deduplicate_queue()

        await self.session.commit()
        return await self.list_queue()

    async def _refresh_computed_items(self, generated: list[ReviewQueueItem]) -> None:
        pending = list(
            await self.session.scalars(
                select(ReviewQueueItem)
                .where(
                    ReviewQueueItem.status == "pending",
                    ReviewQueueItem.queue_owner == "review_refresh",
                )
                .order_by(desc(ReviewQueueItem.created_at), ReviewQueueItem.id)
                .with_for_update()
            )
        )

        def identity(item: ReviewQueueItem) -> tuple:
            return (
                item.review_domain or "investment",
                item.item_type,
                item.item_id,
                item.trigger_reason,
                item.evidence_id,
                item.reasoning_run_id,
            )

        existing = {}
        for item in pending:
            existing.setdefault(identity(item), item)
        kept = set()
        for candidate in sorted(generated, key=lambda item: -item.priority_score):
            previous = existing.pop(identity(candidate), None)
            if previous is None:
                self.session.add(candidate)
                continue
            kept.add(previous.id)
            for field in (
                "priority_score",
                "size_factor",
                "evidence_change_factor",
                "contradiction_pressure",
                "thesis_drift",
                "catalyst_proximity",
                "coverage_weakness",
            ):
                setattr(previous, field, getattr(candidate, field))
        for item in pending:
            if item.id not in kept:
                await self.session.delete(item)

    async def _deduplicate_queue(self) -> None:
        """Converge computed reviews without deleting another producer's concern."""
        items = list(
            (
                await self.session.execute(
                    select(ReviewQueueItem)
                    .where(
                        ReviewQueueItem.status.in_(["pending", "in_review"]),
                        ReviewQueueItem.queue_owner == "review_refresh",
                    )
                    .order_by(
                        case((ReviewQueueItem.status == "in_review", 0), else_=1),
                        desc(ReviewQueueItem.priority_score),
                        desc(ReviewQueueItem.created_at),
                    )
                )
            )
            .scalars()
            .all()
        )
        seen: set[tuple[str, UUID]] = set()
        for item in items:
            key = (item.item_type, item.item_id)
            if key in seen:
                await self.session.delete(item)
            else:
                seen.add(key)

    async def _queue_unresolved_questions(
        self, generated: list[ReviewQueueItem]
    ) -> None:
        # Only queue questions for portfolio-relevant subjects
        tracked_entity_ids = await self._tracked_entity_ids()
        tracked_label_keys = await self._tracked_subject_label_keys()
        rows = (
            await self.session.execute(
                select(UnresolvedQuestion, CoverageMap)
                .join(CoverageMap, UnresolvedQuestion.coverage_map_id == CoverageMap.id)
                .where(
                    UnresolvedQuestion.status.in_(ACTIVE_QUESTION_STATUSES),
                    QuestionLifecycleService.research_scope_clause(),
                )
                .order_by(
                    desc(UnresolvedQuestion.urgency),
                    desc(UnresolvedQuestion.created_at),
                )
                .limit(25)
            )
        ).all()
        for question, coverage in rows:
            if self._is_artifact_question(question.question_text):
                continue
            if await self._is_artifact_coverage(coverage):
                continue
            # Skip entities that aren't portfolio positions or tracked entities
            if (
                coverage.subject_type == "entity"
                and coverage.subject_id not in tracked_entity_ids
            ):
                continue
            if coverage.subject_type == "theme":
                theme = await self.session.get(Theme, coverage.subject_id)
                if (
                    theme is not None
                    and self._label_key(theme.name) in tracked_label_keys
                ):
                    continue
            urgency = float(question.urgency or 0)
            coverage_weakness = max(
                0.0, 10.0 - float(coverage.overall_coverage_score or 0.0)
            )
            priority = urgency * 10.0 + coverage_weakness
            generated.append(
                ReviewQueueItem(
                    queue_owner="review_refresh",
                    item_type=coverage.subject_type,
                    item_id=coverage.subject_id,
                    priority_score=priority,
                    size_factor=0.0,
                    evidence_change_factor=0.0,
                    contradiction_pressure=float(coverage.contradiction_count or 0),
                    thesis_drift=0.0,
                    catalyst_proximity=0.0,
                    coverage_weakness=coverage_weakness,
                    trigger_reason=f"{RESEARCH_QUESTION_TRIGGER} {question.question_text}",
                )
            )

    @staticmethod
    def _is_artifact_question(text: str | None) -> bool:
        return is_artifact_question_text(text)

    async def _is_artifact_coverage(self, coverage: CoverageMap) -> bool:
        label = ""
        if coverage.subject_type == "theme":
            theme = await self.session.get(Theme, coverage.subject_id)
            label = "" if theme is None else theme.name
        elif coverage.subject_type == "entity":
            entity = await self.session.get(Entity, coverage.subject_id)
            label = "" if entity is None else entity.name
        return is_artifact_subject_name(label)

    async def _tracked_entity_ids(self) -> set[UUID]:
        """Return entity IDs that are linked to portfolio positions."""
        rows = (
            (
                await self.session.execute(
                    select(Security.entity_id)
                    .join(Position, Position.security_id == Security.id)
                    .where(
                        Position.list_type.in_(["holding", "watchlist", "considering"])
                    )
                )
            )
            .scalars()
            .all()
        )
        return set(rows)

    @staticmethod
    def _label_key(label: str | None) -> str:
        return " ".join((label or "").casefold().replace("·", " ").split())

    async def _tracked_subject_label_keys(self) -> set[str]:
        rows = (
            await self.session.execute(
                select(Security.ticker, Entity.name)
                .join(Position, Position.security_id == Security.id)
                .join(Entity, Security.entity_id == Entity.id)
                .where(Position.list_type.in_(["holding", "watchlist", "considering"]))
            )
        ).all()
        keys: set[str] = set()
        for ticker, name in rows:
            if ticker:
                keys.add(self._label_key(str(ticker)))
            if name:
                keys.add(self._label_key(str(name)))
            if ticker and name:
                keys.add(self._label_key(f"{ticker} {name}"))
                keys.add(self._label_key(f"{ticker} · {name}"))
        return keys

    async def _queue_holdings_needing_review(
        self, generated: list[ReviewQueueItem]
    ) -> None:
        canonical = CanonicalStateService(self.session)
        positions = (
            (
                await self.session.execute(
                    select(Position)
                    .where(Position.list_type == "holding")
                    .order_by(desc(Position.market_value))
                    .limit(25)
                )
            )
            .scalars()
            .all()
        )
        for position in positions:
            conclusion = await canonical.get_conclusion_state(
                subject_type="position",
                subject_id=position.id,
            )
            if (
                conclusion
                and conclusion.current_stance not in {"no_view", "uncertain"}
                and conclusion.confidence_band not in {"very_low", "low"}
            ):
                continue
            coverage = await canonical.get_coverage_map(
                subject_type="position",
                subject_id=position.id,
            )
            size_factor = min(100.0, float(position.market_value or 0.0) / 1000.0)
            contradiction_pressure = (
                0.0 if coverage is None else float(coverage.contradiction_count or 0)
            )
            coverage_weakness = (
                10.0
                if coverage is None
                else max(0.0, 10.0 - float(coverage.overall_coverage_score or 0.0))
            )
            priority = (
                25.0 + size_factor + (coverage_weakness * 2.0) + contradiction_pressure
            )
            trigger = "Holding lacks a strong accepted state."
            if conclusion is not None:
                trigger = f"Holding stance is {conclusion.current_stance} at {conclusion.confidence_band} confidence."
            generated.append(
                ReviewQueueItem(
                    queue_owner="review_refresh",
                    item_type="position",
                    item_id=position.id,
                    priority_score=priority,
                    size_factor=size_factor,
                    evidence_change_factor=0.0,
                    contradiction_pressure=contradiction_pressure,
                    thesis_drift=0.0,
                    catalyst_proximity=0.0,
                    coverage_weakness=coverage_weakness,
                    trigger_reason=trigger,
                )
            )

    async def _queue_shadow_followups(self, generated: list[ReviewQueueItem]) -> None:
        cutoff = datetime.now(UTC) - timedelta(days=7)
        opportunity_rows = (
            (
                await self.session.execute(
                    select(ShadowExperiment)
                    .where(ShadowExperiment.created_at >= cutoff)
                    .order_by(desc(ShadowExperiment.created_at))
                    .limit(20)
                )
            )
            .scalars()
            .all()
        )
        for experiment in opportunity_rows:
            context = (experiment.initial_portfolio_state_json or {}).get(
                "experiment_context"
            ) or {}
            profile = context.get("discovery_profile") or {}
            if (
                context.get("trigger_type") != "autonomous_discovery"
                or not profile.get("captured_at")
                or not profile.get("evidence_refs")
                or experiment.run_status in {"failed", "skipped"}
            ):
                continue
            priority = max(0.0, min(1.0, float(profile.get("priority_score") or 0.0)))
            generated.append(
                ReviewQueueItem(
                    queue_owner="review_refresh",
                    item_type="shadow_experiment",
                    item_id=experiment.id,
                    priority_score=40.0 + (priority * 50.0),
                    size_factor=0.0,
                    evidence_change_factor=priority * 10.0,
                    contradiction_pressure=0.0,
                    thesis_drift=0.0,
                    catalyst_proximity=priority * 10.0,
                    coverage_weakness=0.0,
                    trigger_reason=(
                        "Evidence-linked shadow opportunity: "
                        + str(
                            profile.get("why_now")
                            or profile.get("investable_thesis")
                            or experiment.name
                        )
                    ),
                )
            )

        rows = (
            await self.session.execute(
                select(ShadowExperiment, ExperimentResult)
                .join(
                    ExperimentResult,
                    ExperimentResult.experiment_id == ShadowExperiment.id,
                )
                .where(
                    ShadowExperiment.completed_at.is_not(None),
                    ShadowExperiment.completed_at >= cutoff,
                )
                .order_by(desc(ShadowExperiment.completed_at))
                .limit(15)
            )
        ).all()
        for experiment, result in rows:
            alpha = abs(float(result.alpha or 0.0))
            if alpha < 0.03:
                continue
            generated.append(
                ReviewQueueItem(
                    queue_owner="review_refresh",
                    item_type="shadow_experiment",
                    item_id=experiment.id,
                    priority_score=30.0 + (alpha * 100.0),
                    size_factor=0.0,
                    evidence_change_factor=0.0,
                    contradiction_pressure=0.0,
                    thesis_drift=alpha * 10.0,
                    catalyst_proximity=0.0,
                    coverage_weakness=0.0,
                    trigger_reason=(
                        f"Shadow experiment produced material divergence versus actual portfolio. "
                        f"alpha={alpha:.2%}"
                    ),
                    reasoning_run_id=result.reasoning_run_id,
                )
            )

    async def _queue_source_claim_assessments(
        self, generated: list[ReviewQueueItem]
    ) -> None:
        now = datetime.now(UTC)
        rows = (
            await self.session.execute(
                select(SourceClaimRecord, Claim, Source)
                .join(Claim, SourceClaimRecord.claim_id == Claim.id)
                .join(Source, SourceClaimRecord.source_id == Source.id)
                .where(
                    SourceClaimRecord.assessment == "pending",
                    representative_claim_record(),
                    Claim.is_deprecated.is_(False),
                    (SourceClaimRecord.next_assessment_at.is_(None))
                    | (SourceClaimRecord.next_assessment_at <= now),
                    source_claim_due_at_sql() <= now,
                )
                .order_by(SourceClaimRecord.claim_time, SourceClaimRecord.id)
                .limit(SOURCE_CLAIM_REVIEW_LIMIT)
            )
        ).all()
        for record, claim, source in rows:
            due_at = self._source_claim_due_at(record, claim)
            if due_at is None or due_at > now:
                continue
            overdue_days = self._days_between(due_at, now)
            priority = self._source_claim_priority(record, claim, due_at, now)
            generated.append(
                ReviewQueueItem(
                    queue_owner="review_refresh",
                    item_type="source_claim_record",
                    item_id=record.id,
                    priority_score=priority,
                    size_factor=0.0,
                    evidence_change_factor=min(20.0, overdue_days),
                    contradiction_pressure=0.0,
                    thesis_drift=0.0,
                    catalyst_proximity=0.0,
                    coverage_weakness=0.0,
                    trigger_reason=(
                        "Pending source claim due for outcome assessment: "
                        f"{self._shorten(claim.statement, 160)}"
                    ),
                )
            )

    async def _serialize_items(
        self, items: Sequence[ReviewQueueItem]
    ) -> list[ReviewQueueItemResponse]:
        claim_context = await self._source_claim_review_contexts(
            {item.item_id for item in items if item.item_type == "source_claim_record"}
        )
        prophets = (
            set(
                await self.session.scalars(
                    select(ReviewQueueItem.id).where(
                        ReviewQueueItem.id.in_([item.id for item in items]),
                        self.prophets_work(),
                    )
                )
            )
            if items
            else set()
        )
        return [
            (
                await self._serialize(item, claim_context.get(item.item_id, {}))
            ).model_copy(
                update={"acted_on_by": "prophet" if item.id in prophets else "owner"}
            )
            for item in items
        ]

    async def _serialize(
        self, item: ReviewQueueItem, claim_context: dict | None = None
    ) -> ReviewQueueItemResponse:
        source_claim = None
        if item.item_type == "source_claim_record":
            if claim_context is None:
                claim_context = (
                    await self._source_claim_review_contexts({item.item_id})
                ).get(item.item_id, {})
            label = str(item.item_id)
            if claim_context:
                label = claim_context["source_name"] or "Source claim"
                statement = self._shorten(claim_context["claim_statement"], 90)
                if statement:
                    label = f"{label}: {statement}"
                    source_claim = {
                        "statement": claim_context["claim_statement"],
                        "source_name": claim_context["source_name"],
                        "claim_time": claim_context["claim_time"],
                    }
            ctx = {"label": label, **claim_context}
            navigation = {"evidence_id": claim_context.get("evidence_id")}
        else:
            label_id = (
                (item.evidence_id or item.item_id)
                if item.item_type in RECEIPT_REVIEW_TYPES
                else item.item_id
            )
            label = await self._label(item.item_type, label_id)
            ctx = await self._review_context(item, label)
            navigation = await self._navigation_context(item)
        return ReviewQueueItemResponse(
            id=item.id,
            item_type=item.item_type,
            item_id=item.item_id,
            item_label=label,
            source_claim=source_claim,
            review_domain=item.review_domain,
            **navigation,
            priority_score=float(item.priority_score),
            status=item.status,
            trigger_reason=item.trigger_reason,
            why_now_summary=self._why_now_summary(item, ctx),
            next_action=self._next_action(item, ctx),
            signal_tags=self._signal_tags(item, ctx),
            size_factor=float(item.size_factor),
            evidence_change_factor=float(item.evidence_change_factor),
            contradiction_pressure=float(item.contradiction_pressure),
            thesis_drift=float(item.thesis_drift),
            catalyst_proximity=float(item.catalyst_proximity),
            coverage_weakness=float(item.coverage_weakness),
            reasoning_run_id=item.reasoning_run_id,
            created_at=item.created_at,
        )

    async def _navigation_context(self, item: ReviewQueueItem) -> dict:
        """Resolve record identity without treating a queue ID as a subject ID."""
        if item.item_type == "shadow_experiment":
            experiment = await self.session.get(ShadowExperiment, item.item_id)
            return {"experiment_id": experiment.id} if experiment else {}
        if item.item_type in RECEIPT_REVIEW_TYPES:
            raw = await self.session.get(RawEvidence, item.evidence_id or item.item_id)
            return {"evidence_id": raw.id} if raw else {}
        model = {"position": Position, "entity": Entity, "theme": Theme}.get(
            item.item_type
        )
        if model is None or await self.session.get(model, item.item_id) is None:
            return {}
        subjects = [(item.item_type, item.item_id)]
        if item.item_type == "position":
            position = await self.session.get(Position, item.item_id)
            security = await self.session.get(Security, position.security_id)
            if security and security.entity_id:
                subjects.append(("entity", security.entity_id))
        for subject_type, subject_id in subjects:
            profile = (
                await self.session.execute(
                    select(Profile)
                    .where(
                        Profile.subject_type == subject_type,
                        Profile.subject_id == subject_id,
                    )
                    .order_by(desc(Profile.updated_at), Profile.id)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if profile:
                return {
                    "subject_id": item.item_id,
                    "subject_type": item.item_type,
                    "profile_id": profile.id,
                }
        return {"subject_id": item.item_id, "subject_type": item.item_type}

    @staticmethod
    def _age_phrase(dt: datetime | None) -> str:
        """Render a timestamp as a dated, human-relative phrase."""
        if dt is None:
            return "no date on record"
        d = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        days = (datetime.now(UTC) - d).days
        stamp = f"{d:%b} {d.day}, {d:%Y}"
        if days <= 0:
            return f"today ({stamp})"
        if days == 1:
            return f"1 day ago ({stamp})"
        return f"{days} days ago ({stamp})"

    @staticmethod
    def _as_utc(dt: datetime | None) -> datetime | None:
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)

    @staticmethod
    def _days_between(start: datetime | None, end: datetime | None) -> float:
        return days_between(start, end)

    @staticmethod
    def _source_claim_due_at(
        record: SourceClaimRecord, claim: Claim | None = None
    ) -> datetime | None:
        return source_claim_due_at(record, claim)

    @staticmethod
    def _source_claim_priority(
        record: SourceClaimRecord,
        claim: Claim | None,
        due_at: datetime | None,
        now: datetime | None = None,
    ) -> float:
        return source_claim_priority(record, claim, due_at, now)

    async def _review_context(self, item: ReviewQueueItem, label: str) -> dict:
        """Gather the concrete facts an explanation should cite for this item."""
        ctx: dict = {"label": label}
        if item.item_type == "raw_evidence":
            return await self._raw_evidence_review_context(item.item_id, ctx)
        if item.item_type == "shadow_experiment":
            experiment = await self.session.get(ShadowExperiment, item.item_id)
            if experiment is not None:
                context = (experiment.initial_portfolio_state_json or {}).get(
                    "experiment_context"
                ) or {}
                ctx["shadow_status"] = experiment.run_status
                ctx["opportunity_profile"] = context.get("discovery_profile") or {}
            return ctx
        if item.item_type != "position":
            return ctx

        pos = (
            await self.session.execute(
                select(Position).where(Position.id == item.item_id)
            )
        ).scalar_one_or_none()
        if pos is None:
            return ctx
        ctx["weight_pct"] = float(pos.weight_pct or 0.0)
        ctx["market_value"] = float(pos.market_value or 0.0)
        ctx["quantity"] = float(pos.quantity or 0.0)

        sec = (
            await self.session.execute(
                select(Security).where(Security.id == pos.security_id)
            )
        ).scalar_one_or_none()
        entity_id = getattr(sec, "entity_id", None)
        subjects = [("position", item.item_id)]
        if entity_id is not None:
            subjects.append(("entity", entity_id))

        for stype, sid in subjects:
            conc = (
                await self.session.execute(
                    select(ConclusionState)
                    .where(
                        ConclusionState.subject_type == stype,
                        ConclusionState.subject_id == sid,
                    )
                    .order_by(desc(ConclusionState.last_updated_at))
                    .limit(1)
                )
            ).scalar_one_or_none()
            if conc is not None:
                ctx["stance"] = conc.current_stance
                ctx["confidence"] = conc.confidence_band
                ctx["thesis_summary"] = conc.current_thesis_summary
                ctx["conclusion_updated"] = conc.last_updated_at
                ctx["conclusion_verified"] = conc.last_verified_at
                ctx["falsifiers"] = list(conc.what_would_falsify or [])
                ctx["top_support"] = await self._first_resolved(
                    conc.key_supporting_evidence_ids
                )
                ctx["top_contra"] = await self._first_resolved(
                    conc.key_contradicting_evidence_ids
                )
                break

        for stype, sid in subjects:
            cov = (
                await self.session.execute(
                    select(CoverageMap)
                    .where(
                        CoverageMap.subject_type == stype, CoverageMap.subject_id == sid
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if cov is not None:
                ctx["high_tier"] = int(cov.high_tier_evidence_count or 0)
                ctx["total_ev"] = int(cov.total_evidence_count or 0)
                ctx["unresolved_contra"] = int(cov.unresolved_contradiction_count or 0)
                ctx["coverage_score"] = float(cov.overall_coverage_score or 0.0)
                ctx["coverage_computed"] = cov.last_computed_at
                missing = (
                    (
                        await self.session.execute(
                            select(MissingEvidenceClass.class_name).where(
                                MissingEvidenceClass.coverage_map_id == cov.id,
                                MissingEvidenceClass.resolved_at.is_(None),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                ctx["missing_classes"] = [m.replace("_", " ") for m in missing]
                question = (
                    await self.session.execute(
                        select(UnresolvedQuestion)
                        .where(
                            UnresolvedQuestion.coverage_map_id == cov.id,
                            UnresolvedQuestion.status.in_(ACTIVE_QUESTION_STATUSES),
                        )
                        .order_by(UnresolvedQuestion.created_at)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if question is not None:
                    ctx["open_question"] = {
                        "text": question.question_text,
                        "since": question.created_at,
                    }
                break
        return ctx

    async def _raw_evidence_review_context(self, item_id: UUID, ctx: dict) -> dict:
        raw = await self.session.get(RawEvidence, item_id)
        if raw is None:
            return ctx
        source = await self.session.get(Source, raw.source_id)
        signal_service = OwnershipSignalService(self.session)
        signal = signal_service.analyze_signal(
            raw,
            source,
            portfolio_weights=await signal_service.portfolio_weights_by_ticker(),
        )
        if signal is not None:
            ctx["ownership_signal"] = signal.to_context()
        return ctx

    async def _source_claim_review_contexts(
        self, item_ids: set[UUID]
    ) -> dict[UUID, dict]:
        if not item_ids:
            return {}
        rows = await self.session.execute(
            select(
                SourceClaimRecord,
                Claim,
                Source.name,
                Source.source_type,
                SourceItem.raw_evidence_id,
            )
            .select_from(SourceClaimRecord)
            .outerjoin(Claim, Claim.id == SourceClaimRecord.claim_id)
            .outerjoin(Source, Source.id == SourceClaimRecord.source_id)
            .outerjoin(SourceItem, SourceItem.id == Claim.source_item_id)
            .where(SourceClaimRecord.id.in_(item_ids))
        )
        return {
            record.id: {
                "evidence_id": evidence_id,
                "source_name": source_name,
                "source_type": source_type,
                "claim_statement": getattr(claim, "statement", None),
                "claim_time": record.claim_time,
                "claim_due_at": self._source_claim_due_at(record, claim),
                "claim_assessment": record.assessment,
                "claim_horizon": getattr(claim, "target_horizon", None),
                "claim_importance": getattr(claim, "importance", None),
                "claim_ticker": record.ticker,
                "is_original_claim": bool(getattr(claim, "is_original", False)),
            }
            for record, claim, source_name, source_type, evidence_id in rows
        }

    @staticmethod
    def _best_date(obj) -> datetime | None:
        """Pick the most decision-relevant timestamp: when it happened, else when known."""
        for attr in ("event_time", "public_time", "ingest_time", "created_at"):
            value = getattr(obj, attr, None)
            if value is not None:
                return value
        return None

    async def _first_resolved(self, evidence_ids) -> dict | None:
        """Resolve the first usable evidence id to its actual statement + date + tier."""
        for evidence_id in evidence_ids or []:
            for model in (Fact, Claim):
                row = (
                    await self.session.execute(
                        select(model).where(
                            model.id == evidence_id,
                            model.is_deprecated.is_(False),
                        )
                    )
                ).scalar_one_or_none()
                if row is not None:
                    return {
                        "statement": row.statement,
                        "date": self._best_date(row),
                        "tier": (row.tier or "").replace("_", " "),
                    }
            event = (
                await self.session.execute(
                    select(Event).where(
                        Event.id == evidence_id,
                        Event.is_deprecated.is_(False),
                    )
                )
            ).scalar_one_or_none()
            if event is not None:
                return {
                    "statement": event.title,
                    "date": self._best_date(event),
                    "tier": "",
                }
            raw = (
                await self.session.execute(
                    select(RawEvidence).where(RawEvidence.id == evidence_id)
                )
            ).scalar_one_or_none()
            if raw is not None:
                return {
                    "statement": raw.title or "an untitled source",
                    "date": self._best_date(raw),
                    "tier": "",
                }
        return None

    @staticmethod
    def _shorten(text: str | None, max_chars: int) -> str:
        collapsed = " ".join((text or "").split())
        if len(collapsed) <= max_chars:
            return collapsed
        return collapsed[: max_chars - 1].rsplit(" ", 1)[0] + "…"

    @staticmethod
    def _join_phrases(items: list[str]) -> str:
        items = [i for i in items if i]
        if not items:
            return ""
        if len(items) == 1:
            return items[0]
        return ", ".join(items[:-1]) + " and " + items[-1]

    @staticmethod
    def _size_clause(ctx: dict) -> str:
        weight = ctx.get("weight_pct")
        value = ctx.get("market_value")
        if weight:
            if value:
                return f"a {weight:.0f}% position (${value:,.0f})"
            return f"a {weight:.0f}% position"
        if value:
            return f"a ${value:,.0f} holding"
        return "a tracked holding"

    @staticmethod
    def _support_phrase(ctx: dict) -> str:
        """What concrete evidence the thesis rests on, with the strongest fact dated."""
        ht = ctx.get("high_tier")
        tot = ctx.get("total_ev")
        lead = ""
        if ht is not None:
            lead = f"rests on {ht} hard fact{'s' if ht != 1 else ''}"
            if tot:
                lead += f" out of {tot} piece{'s' if tot != 1 else ''} of evidence"
        support = ctx.get("top_support")
        if support and support.get("statement"):
            stmt = ReviewService._shorten(support["statement"], 140)
            detail = f'the strongest being "{stmt}" ({ReviewService._age_phrase(support.get("date"))})'
            return (
                f"{lead}, {detail}"
                if lead
                else f'leans mainly on "{stmt}" ({ReviewService._age_phrase(support.get("date"))})'
            )
        return lead or "has almost no hard evidence behind it"

    @staticmethod
    def _contra_phrase(ctx: dict) -> str:
        contra = ctx.get("top_contra")
        if contra and contra.get("statement"):
            stmt = ReviewService._shorten(contra["statement"], 140)
            return f'is contradicted by "{stmt}" ({ReviewService._age_phrase(contra.get("date"))})'
        n = ctx.get("unresolved_contra", 0)
        if n:
            return f"carries {n} unresolved contradiction{'s' if n != 1 else ''}"
        return ""

    @staticmethod
    def _thesis_sentence(ctx: dict) -> str:
        """The actual accepted view, quoted, with stance/confidence and verification date."""
        summary = ctx.get("thesis_summary")
        stance = ctx.get("stance")
        if not summary or not stance:
            return (
                "There is no accepted thesis on record yet, so there is no stated reason it is held; "
                f"it {ReviewService._support_phrase(ctx)}."
            )
        conf = (ctx.get("confidence") or "").replace("_", " ")
        verified = ctx.get("conclusion_verified")
        if verified is not None:
            when = f"was last verified {ReviewService._age_phrase(verified)}"
        else:
            when = (
                f"was written {ReviewService._age_phrase(ctx.get('conclusion_updated'))} "
                "and has never been independently verified"
            )
        sentence = (
            f'The accepted {stance} thesis — "{ReviewService._shorten(summary, 170)}" — '
            f"is {conf}-confidence and {when}; it {ReviewService._support_phrase(ctx)}"
        )
        contra = ReviewService._contra_phrase(ctx)
        if contra:
            sentence += f", and it {contra}"
        return sentence + "."

    @staticmethod
    def _gap_sentence(ctx: dict) -> str:
        """Concrete coverage holes and the oldest open question, dated."""
        bits: list[str] = []
        missing = ctx.get("missing_classes") or []
        if missing:
            bits.append(
                f"nothing yet covers {ReviewService._join_phrases(missing[:3])}"
            )
        question = ctx.get("open_question")
        if question and question.get("text"):
            bits.append(
                f'an open question — "{ReviewService._shorten(question["text"], 120)}" — '
                f"has gone unanswered since {ReviewService._age_phrase(question.get('since'))}"
            )
        if not bits:
            return ""
        joined = "; ".join(bits)
        return joined[0].upper() + joined[1:] + "."

    def _why_now_summary(self, item: ReviewQueueItem, ctx: dict | None = None) -> str:
        ctx = ctx or {}
        label = ctx.get("label") or "This item"
        if item.item_type == "mailbox_identity":
            return (
                f'The identity of the receipt "{label}" is unresolved. '
                "It is held for comparison with preserved receipts before it can affect the portfolio. "
                f"{item.trigger_reason}"
            )
        if item.review_domain == "portfolio_data":
            return (
                f"Portfolio records for {label} need comparison with original broker evidence. "
                f"{item.trigger_reason}"
            )
        if item.item_type == "source_claim_record":
            source = ctx.get("source_name") or "This source"
            statement = self._shorten(ctx.get("claim_statement"), 160) or label
            ticker = ctx.get("claim_ticker")
            ticker_clause = f" on {ticker}" if ticker else ""
            due_at = ctx.get("claim_due_at")
            return (
                f'{source} made the claim "{statement}"{ticker_clause} '
                f"{self._age_phrase(ctx.get('claim_time'))}. It became due to check "
                f"{self._age_phrase(due_at)}. Until it is marked, this source's track record "
                "and how much Prophet trusts it cannot reflect how the claim turned out."
            )
        if item.item_type == "raw_evidence" and ctx.get("ownership_signal"):
            signal = ctx["ownership_signal"]
            subject = signal.get("ticker") or signal.get("issuer") or label
            actor = signal.get("actor_name") or "the disclosed actor"
            lag = signal.get("disclosure_lag_days")
            lag_clause = (
                "with unknown disclosure lag"
                if lag is None
                else f"disclosed about {float(lag):.0f} day{'s' if round(float(lag)) != 1 else ''} after the event"
            )
            value = signal.get("transaction_value")
            value_clause = f" around ${float(value):,.0f}" if value else ""
            portfolio = ""
            if signal.get("is_portfolio_linked"):
                weight = signal.get("portfolio_weight_pct")
                portfolio = f" It matters because {subject} is portfolio-linked"
                if weight:
                    portfolio += f" at roughly {float(weight):.0f}% weight"
                portfolio += ", but the disclosure is still only a trigger until its source, timing, mechanism, and later outcome are checked."
            return (
                f"{label} is a {signal.get('source_kind')} on {subject}: {actor} "
                f"{signal.get('direction') or 'changed exposure'}{value_clause}, {lag_clause}."
                f"{portfolio}"
            )
        if item.item_type == "position":
            sentence = (
                f"{label} is {self._size_clause(ctx)}. {self._thesis_sentence(ctx)}"
            )
            gap = self._gap_sentence(ctx)
            if gap:
                sentence += f" {gap}"
            return sentence
        if item.item_type == "shadow_experiment":
            profile = ctx.get("opportunity_profile") or {}
            if profile:
                stage = str(profile.get("signal_stage") or "unclassified").replace(
                    "_", " "
                )
                priced = str(
                    profile.get("priced_in_assessment") or "uncertain"
                ).replace("_", " ")
                return (
                    f'The evidence-linked shadow candidate "{label}" is at the {stage} stage '
                    f"with a {priced} priced-in assessment. {profile.get('why_now') or profile.get('investable_thesis')}"
                )
            alpha = abs(float(item.thesis_drift or 0.0)) / 10.0
            return (
                f'The shadow run "{label}" diverged {alpha:.1%} from the real book '
                f"(flagged {self._age_phrase(item.created_at)}); the gap is worth a lesson."
            )
        if item.trigger_reason.startswith(RESEARCH_QUESTION_TRIGGER):
            q = item.trigger_reason.split(":", 1)[1].strip()
            return (
                f'Open since {self._age_phrase(item.created_at)} and still unanswered: "{q}" — '
                "the system treats this as decision-relevant and is missing the answer."
            )
        if float(item.thesis_drift or 0.0) > 0:
            return (
                f"The stored thesis for {label} is drifting from the latest evidence "
                f"(flagged {self._age_phrase(item.created_at)}) and should be re-checked."
            )
        return (
            f"{label} is flagged because its current knowledge is not strong or stable enough "
            f"yet (queued {self._age_phrase(item.created_at)})."
        )

    def _next_action(self, item: ReviewQueueItem, ctx: dict | None = None) -> str:
        ctx = ctx or {}
        if item.item_type == "mailbox_identity":
            return (
                "In Review, compare the original messages and ledger history before confirming "
                "whether the incoming receipt is a copy or a separate record."
            )
        if item.review_domain == "portfolio_data":
            if item.item_type in {"position", "reconciliation"}:
                return (
                    "Open Positions and compare ledger quantities and cash with a dated broker snapshot. "
                    "Resolve the discrepancy through portfolio reconciliation before relying on affected balances."
                )
            return (
                "Compare the preserved receipt with the broker document, execution and settlement history. "
                "Verify identity, amounts, dates and terms before changing portfolio records."
            )
        if item.item_type == "source_claim_record":
            return (
                "Check what actually happened, then mark the claim correct, partly correct, "
                "incorrect or can't tell. Your answer updates this source's track record."
            )
        if item.item_type == "raw_evidence" and ctx.get("ownership_signal"):
            return ctx["ownership_signal"].get(
                "next_test",
                "Verify the disclosure, map it to a concrete portfolio mechanism, then score the later outcome before using it in source trust.",
            )
        if item.item_type == "position":
            missing = ctx.get("missing_classes") or []
            question = ctx.get("open_question") or {}
            contra = ctx.get("top_contra") or {}
            if contra.get("statement"):
                return (
                    f'Reconcile "{self._shorten(contra["statement"], 100)}" against the thesis, then '
                    "decide whether to narrow, change, or hold the view."
                )
            if float(item.coverage_weakness or 0.0) >= 8.0:
                if question.get("text"):
                    return (
                        f'Answer "{self._shorten(question["text"], 100)}", then promote the strongest '
                        "resulting fact into the accepted state."
                    )
                if missing:
                    return (
                        f"Pull {self._join_phrases(missing[:3])}, then promote the strongest "
                        "evidence into the accepted state."
                    )
                return "Run deeper research on this holding and promote the strongest evidence into the accepted state."
            if question.get("text"):
                return f'Research and answer "{self._shorten(question["text"], 100)}" to firm up the thesis.'
            if missing:
                return f"Pull {self._join_phrases(missing[:2])} to firm up the thesis."
            return "Open the profile, inspect the strongest missing evidence, and firm up the thesis."
        if item.item_type == "shadow_experiment":
            if ctx.get("opportunity_profile") or {}:
                return (
                    "Inspect the cited point-in-time evidence, priced-in assessment, confirmation gap, "
                    "and falsifiers; then supervise the paper trade without changing the real book."
                )
            return "Compare what the shadow expected against what the real portfolio did, then extract a lesson."
        if item.trigger_reason.startswith(RESEARCH_QUESTION_TRIGGER):
            return "Run targeted research to answer the question, or lower its importance if it is no longer decision-relevant."
        return "Inspect the connected evidence and decide whether to research more, verify contradictions, or revise the view."

    def _signal_tags(self, item: ReviewQueueItem, ctx: dict | None = None) -> list[str]:
        ctx = ctx or {}
        tags: list[str] = []
        if item.item_type == "source_claim_record":
            tags.append("source track record")
            if ctx.get("claim_horizon"):
                tags.append(str(ctx["claim_horizon"]).replace("_", " "))
            if ctx.get("claim_ticker"):
                tags.append(str(ctx["claim_ticker"]))
            if ctx.get("is_original_claim"):
                tags.append("original claim")
            return tags[:4]
        if item.item_type == "raw_evidence" and ctx.get("ownership_signal"):
            signal = ctx["ownership_signal"]
            tags.append(str(signal.get("source_kind") or "disclosure"))
            if signal.get("ticker"):
                tags.append(str(signal["ticker"]))
            if signal.get("direction"):
                tags.append(str(signal["direction"]))
            lag = signal.get("disclosure_lag_days")
            if lag is not None:
                days = round(float(lag))
                tags.append(
                    "reported the same day"
                    if days <= 0
                    else f"reported {days} day{'' if days == 1 else 's'} later"
                )
            return tags[:4]
        if item.item_type == "position":
            weight = ctx.get("weight_pct")
            tags.append(f"{weight:.0f}% holding" if weight else "holding")
        if item.item_type == "shadow_experiment":
            profile = ctx.get("opportunity_profile") or {}
            if profile:
                tags.append("simulated opportunity")
                if profile.get("signal_stage"):
                    tags.append(str(profile["signal_stage"]).replace("_", " "))
            else:
                tags.append("simulation differs from portfolio")
        if item.trigger_reason.startswith(RESEARCH_QUESTION_TRIGGER):
            tags.append("research gap")
        if not ctx.get("stance") and item.item_type == "position":
            tags.append("no accepted view")
        if float(item.coverage_weakness or 0.0) >= 8.0:
            tags.append("thin coverage")
        elif float(item.coverage_weakness or 0.0) >= 4.0:
            tags.append("research getting thin")
        if float(item.contradiction_pressure or 0.0) > 0:
            n = ctx.get("unresolved_contra", 0)
            tags.append(f"{n} contradictions" if n else "contradictions")
        if float(item.thesis_drift or 0.0) > 0:
            tags.append("thesis drift")
        if float(item.catalyst_proximity or 0.0) > 0:
            tags.append("catalyst nearby")
        return tags[:4]

    async def _label(self, item_type: str, item_id: UUID) -> str:
        if item_type in RECEIPT_REVIEW_TYPES:
            raw = await self.session.get(RawEvidence, item_id)
            if raw is not None:
                return raw.title or "Raw evidence"
        if item_type == "position":
            position = (
                await self.session.execute(
                    select(Position).where(Position.id == item_id)
                )
            ).scalar_one_or_none()
            if position is not None:
                security = (
                    await self.session.execute(
                        select(Security).where(Security.id == position.security_id)
                    )
                ).scalar_one_or_none()
                if security is not None:
                    entity = (
                        await self.session.execute(
                            select(Entity).where(Entity.id == security.entity_id)
                        )
                    ).scalar_one_or_none()
                    return (
                        security.ticker
                        if entity is None
                        else f"{security.ticker} · {entity.name}"
                    )
        if item_type in {"entity", "theme"}:
            if item_type == "entity":
                entity = (
                    await self.session.execute(
                        select(Entity).where(Entity.id == item_id)
                    )
                ).scalar_one_or_none()
                if entity is not None:
                    return entity.name
            if item_type == "theme":
                theme = (
                    await self.session.execute(select(Theme).where(Theme.id == item_id))
                ).scalar_one_or_none()
                if theme is not None:
                    return theme.name
        if item_type == "shadow_experiment":
            experiment = (
                await self.session.execute(
                    select(ShadowExperiment).where(ShadowExperiment.id == item_id)
                )
            ).scalar_one_or_none()
            if experiment is not None:
                return experiment.name
        return str(item_id)
