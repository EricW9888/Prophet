"""Read-only summary of what the learning loop has scored so far.

Market setups and source claims are scored against later evidence by their own
jobs, and priced-in judgements against the closes that followed them. This module only counts and lists those recorded outcomes for the
Decisions page; it never scores, rescores, or changes anything.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.models.catalog import SourceClaimRecord
from investos.models.implication import PricedInAssessment
from investos.models.knowledge import Claim
from investos.models.market_setup import MarketSetupSignal
from investos.models.shadow import ShadowExperiment
from investos.models.source import Source
from investos.services.claim_record_identity import representative_claim_record

SETUP_HELD = "validated"
SETUP_FAILED = "invalidated"
CLAIM_CORRECT = "correct"
CLAIM_INCORRECT = "incorrect"


def _rate(hits: int, misses: int) -> float | None:
    """Share of decided outcomes that held; undecided outcomes are not counted."""
    decided = hits + misses
    return round(hits / decided, 4) if decided else None


def _setup_group(counts: dict[str, int]) -> dict[str, Any]:
    return {
        "counts": {str(k): int(v) for k, v in counts.items()},
        "scored": sum(int(v) for k, v in counts.items() if k != "unscored"),
        "awaiting": int(counts.get("unscored", 0)),
        "held_rate": _rate(
            int(counts.get(SETUP_HELD, 0)), int(counts.get(SETUP_FAILED, 0))
        ),
    }


class OutcomeSummaryService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def summary(self, *, recent_limit: int = 8) -> dict[str, Any]:
        now = datetime.now(UTC)

        # A setup is a call only when its outcome was unknown when it was
        # recorded. When its own source already reported what happened, the
        # check compares the source with itself: a past pattern, not a call.
        is_call = and_(
            MarketSetupSignal.actual_context.is_(None),
            MarketSetupSignal.price_reaction.is_(None),
        ).label("is_call")
        setup_counts: dict[str, int] = {}
        call_counts: dict[str, int] = {}
        reported_counts: dict[str, int] = {}
        for status, call, count in (
            await self.session.execute(
                select(MarketSetupSignal.outcome_status, is_call, func.count())
                .where(MarketSetupSignal.is_deprecated.is_(False))
                .group_by(MarketSetupSignal.outcome_status, is_call)
            )
        ).all():
            setup_counts[status] = setup_counts.get(status, 0) + int(count)
            group = call_counts if call else reported_counts
            group[status] = group.get(status, 0) + int(count)
        recent_setups = (
            (
                await self.session.execute(
                    select(MarketSetupSignal)
                    .where(MarketSetupSignal.is_deprecated.is_(False))
                    .where(MarketSetupSignal.outcome_status != "unscored")
                    .order_by(MarketSetupSignal.updated_at.desc())
                    .limit(recent_limit)
                )
            )
            .scalars()
            .all()
        )

        claim_counts: dict[str, int] = {}
        # A forecast can later prove right or wrong; a reported fact or a
        # judgement about the present tests reporting accuracy instead.
        forecast_counts: dict[str, int] = {}
        for assessment, kind, count in (
            await self.session.execute(
                select(SourceClaimRecord.assessment, Claim.claim_kind, func.count())
                .join(Claim, Claim.id == SourceClaimRecord.claim_id)
                .where(representative_claim_record())
                .group_by(SourceClaimRecord.assessment, Claim.claim_kind)
            )
        ).all():
            key = assessment or "pending"
            claim_counts[key] = claim_counts.get(key, 0) + int(count)
            if kind == "forecast":
                forecast_counts[key] = forecast_counts.get(key, 0) + int(count)
        overdue_claims = (
            await self.session.execute(
                select(func.count())
                .select_from(SourceClaimRecord)
                .join(Claim, Claim.id == SourceClaimRecord.claim_id)
                .where(representative_claim_record())
                .where(
                    or_(
                        SourceClaimRecord.assessment.is_(None),
                        SourceClaimRecord.assessment == "pending",
                    )
                )
                .where(SourceClaimRecord.next_assessment_at < now)
            )
        ).scalar_one()
        recent_claims = (
            await self.session.execute(
                select(SourceClaimRecord, Claim.statement, Source.name)
                .join(Claim, Claim.id == SourceClaimRecord.claim_id, isouter=True)
                .join(Source, Source.id == SourceClaimRecord.source_id, isouter=True)
                .where(SourceClaimRecord.assessment.is_not(None))
                .where(SourceClaimRecord.assessment != "pending")
                .where(representative_claim_record())
                .order_by(SourceClaimRecord.assessment_time.desc().nulls_last())
                .limit(recent_limit)
            )
        ).all()

        # Prophet's own priced-in judgements. "Cannot tell" is not a call.
        priced_counts = {
            str(status or "unscored"): int(count)
            for status, count in (
                await self.session.execute(
                    select(PricedInAssessment.outcome_status, func.count())
                    .where(PricedInAssessment.assessment != "cannot_tell")
                    .group_by(PricedInAssessment.outcome_status)
                )
            ).all()
        }
        not_calls = int(
            await self.session.scalar(
                select(func.count()).where(
                    PricedInAssessment.assessment == "cannot_tell"
                )
            )
            or 0
        )

        shadow_counts = dict(
            (
                await self.session.execute(
                    select(ShadowExperiment.run_status, func.count()).group_by(
                        ShadowExperiment.run_status
                    )
                )
            ).all()
        )

        held = int(setup_counts.get(SETUP_HELD, 0))
        failed = int(setup_counts.get(SETUP_FAILED, 0))
        correct = int(claim_counts.get(CLAIM_CORRECT, 0))
        incorrect = int(claim_counts.get(CLAIM_INCORRECT, 0))
        return {
            "generated_at": now,
            "market_setups": {
                "counts": {str(k): int(v) for k, v in setup_counts.items()},
                "scored": sum(
                    int(v) for k, v in setup_counts.items() if k != "unscored"
                ),
                "awaiting": int(setup_counts.get("unscored", 0)),
                "held_rate": _rate(held, failed),
                "calls": _setup_group(call_counts),
                "reported": _setup_group(reported_counts),
                "recent": [
                    {
                        "id": item.id,
                        "label": " · ".join(
                            part for part in (item.ticker, item.signal_name) if part
                        )
                        or "Setup",
                        "direction": item.direction,
                        "outcome": item.outcome_status,
                        "reported_with_setup": bool(
                            item.actual_context or item.price_reaction
                        ),
                        "notes": item.outcome_notes,
                        "as_of": item.as_of,
                    }
                    for item in recent_setups
                ],
            },
            "priced_in": {
                **_setup_group(priced_counts),
                "not_calls": not_calls,
            },
            "source_claims": {
                "counts": {str(k): int(v) for k, v in claim_counts.items()},
                "scored": sum(
                    int(v) for k, v in claim_counts.items() if k != "pending"
                ),
                "awaiting": int(claim_counts.get("pending", 0)),
                "overdue": int(overdue_claims),
                "correct_rate": _rate(correct, incorrect),
                "forecasts": {
                    "counts": {str(k): int(v) for k, v in forecast_counts.items()},
                    "correct_rate": _rate(
                        int(forecast_counts.get(CLAIM_CORRECT, 0)),
                        int(forecast_counts.get(CLAIM_INCORRECT, 0)),
                    ),
                },
                "recent": [
                    {
                        "id": record.id,
                        "label": statement or "Source claim",
                        "source": source_name,
                        "ticker": record.ticker,
                        "outcome": record.assessment,
                        "notes": record.notes,
                        "as_of": record.assessment_time,
                    }
                    for record, statement, source_name in recent_claims
                ],
            },
            "shadow_experiments": {str(k): int(v) for k, v in shadow_counts.items()},
        }
