from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.models.conclusion import ConclusionState
from investos.models.decision import DecisionJournal, DecisionReview
from investos.models.entity import Entity, Security
from investos.models.lesson import Lesson
from investos.models.portfolio import Position, Transaction
from investos.models.reasoning import EvidencePacket
from investos.schemas.decision import (
    DecisionJournalCreate,
    DecisionJournalResponse,
    DecisionReviewCreate,
    DecisionReviewResponse,
)
from investos.schemas.lesson import LessonResponse
from investos.services.market_data import MarketDataService, close_to_close_return
from investos.services.retrieval import RetrievalService
from investos.services.runtime_settings import RuntimeSettingsStore

TRADE_ACTIONS = ("buy", "sell")
# Daily closes settle once a day, so one fetch per ticker per day serves every
# view of the journal. Keyed by (ticker, day, earliest start).
_CHART_CACHE: dict[tuple[str, date, date], dict[str, object]] = {}
_CHART_FETCHES = 6


class DecisionService:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def trade_journal(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Each recorded buy and sale, and how it has done against the index since.

        A buy is ahead when the stock has beaten the owner's benchmark since the
        trade; a sale is ahead when the stock has lagged it since. Both are
        measured close to close on adjusted prices over the same days.
        """
        now = now or datetime.now(UTC)
        rows = (
            await self.session.execute(
                select(Transaction, Security.ticker)
                .join(Position, Position.id == Transaction.position_id)
                .join(Security, Security.id == Position.security_id)
                .where(
                    Transaction.action.in_(TRADE_ACTIONS),
                    Transaction.status == "settled",
                    Transaction.superseded_by_id.is_(None),
                )
                .order_by(desc(Transaction.executed_at))
            )
        ).all()
        notes = await self._trade_notes([trade.id for trade, _ in rows])
        runtime = RuntimeSettingsStore.load()
        benchmark = runtime.portfolio.default_benchmark_ticker.strip().upper()
        prices_on = runtime.market_data.enabled and (
            runtime.market_data.provider == "yahoo_finance"
        )
        charts: dict[str, dict[str, object] | None] = {}
        if prices_on and rows and benchmark:
            earliest = min(trade.executed_at for trade, _ in rows)
            tickers = sorted({str(ticker).upper() for _, ticker in rows if ticker})
            charts = await self._daily_charts(
                [benchmark, *tickers], start=earliest, now=now
            )
        index_chart = charts.get(benchmark)
        trades = []
        for trade, ticker in rows:
            item: dict[str, Any] = {
                "transaction_id": trade.id,
                "executed_at": trade.executed_at,
                "action": trade.action,
                "ticker": ticker,
                "quantity": float(trade.quantity),
                "price": None if trade.price is None else float(trade.price),
                "why": notes.get(trade.id),
                "stock_return": None,
                "index_return": None,
                "edge": None,
                "measured_from": None,
                "measured_to": None,
                "unavailable": None,
            }
            stock_chart = charts.get(str(ticker or "").upper())
            if not prices_on or not benchmark:
                item["unavailable"] = "market_data_off"
            elif stock_chart is None or index_chart is None:
                item["unavailable"] = "no_price_history"
            else:
                stock = close_to_close_return(
                    stock_chart, start=trade.executed_at, as_of=now
                )
                index = close_to_close_return(
                    index_chart, start=trade.executed_at, as_of=now
                )
                if stock is None or index is None:
                    item["unavailable"] = "no_close_since_trade"
                else:
                    gap = float(stock["return"]) - float(index["return"])
                    item.update(
                        stock_return=stock["return"],
                        index_return=index["return"],
                        edge=round(gap if trade.action == "buy" else -gap, 6),
                        measured_from=stock["from"],
                        measured_to=stock["to"],
                    )
            trades.append(item)
        compared = [item for item in trades if item["edge"] is not None]
        return {
            "benchmark": benchmark or None,
            "generated_at": now,
            "trades": trades,
            "compared": len(compared),
            "ahead": sum(1 for item in compared if item["edge"] > 0),
        }

    async def set_trade_why(
        self, transaction_id: UUID, why: str | None
    ) -> dict[str, Any] | None:
        """Record, replace or clear the owner's reason for one trade."""
        trade = (
            await self.session.execute(
                select(Transaction).where(
                    Transaction.id == transaction_id,
                    Transaction.action.in_(TRADE_ACTIONS),
                )
            )
        ).scalar_one_or_none()
        if trade is None:
            return None
        text = (why or "").strip()
        existing = list(
            (
                await self.session.execute(
                    select(DecisionJournal).where(
                        DecisionJournal.transaction_ids.any(transaction_id)
                    )
                )
            )
            .scalars()
            .all()
        )
        for entry in existing[1:]:
            await self.session.delete(entry)
        entry = existing[0] if existing else None
        if not text:
            if entry is not None:
                await self.session.delete(entry)
        elif entry is None:
            self.session.add(
                DecisionJournal(
                    position_id=trade.position_id,
                    decision_type=trade.action,
                    rationale=text,
                    transaction_ids=[trade.id],
                )
            )
        else:
            entry.rationale = text
        await self.session.commit()
        return {"transaction_id": trade.id, "why": text or None}

    async def _trade_notes(self, transaction_ids: list[UUID]) -> dict[UUID, str]:
        if not transaction_ids:
            return {}
        wanted = set(transaction_ids)
        notes: dict[UUID, str] = {}
        for entry in (
            (
                await self.session.execute(
                    select(DecisionJournal)
                    .where(DecisionJournal.transaction_ids.is_not(None))
                    .order_by(DecisionJournal.created_at)
                )
            )
            .scalars()
            .all()
        ):
            for transaction_id in entry.transaction_ids or []:
                if transaction_id in wanted:
                    notes[transaction_id] = entry.rationale
        return notes

    async def _daily_charts(
        self, tickers: list[str], *, start: datetime, now: datetime
    ) -> dict[str, dict[str, object] | None]:
        period_start = start - timedelta(days=10)
        period_end = datetime(now.year, now.month, now.day, tzinfo=UTC)
        market = MarketDataService(self.session)
        gate = asyncio.Semaphore(_CHART_FETCHES)

        async def one(ticker: str) -> dict[str, object] | None:
            key = (ticker, now.date(), period_start.date())
            if key in _CHART_CACHE:
                return _CHART_CACHE[key]
            async with gate:
                try:
                    chart = await market.fetch_chart_series(
                        ticker, period_start=period_start, period_end=period_end
                    )
                except (httpx.HTTPError, ValueError):
                    return None
            for stale in [k for k in _CHART_CACHE if k[0] == ticker]:
                del _CHART_CACHE[stale]
            _CHART_CACHE[key] = chart
            return chart

        fetched = await asyncio.gather(*(one(ticker) for ticker in tickers))
        return dict(zip(tickers, fetched))

    async def list_decisions(self) -> list[DecisionJournalResponse]:
        decisions = list(
            (
                await self.session.execute(
                    select(DecisionJournal)
                    .order_by(desc(DecisionJournal.created_at))
                    .limit(100)
                )
            )
            .scalars()
            .all()
        )
        return [await self._serialize_decision(item) for item in decisions]

    async def create_decision(
        self, payload: DecisionJournalCreate
    ) -> DecisionJournalResponse:
        conclusion_state_id = None
        evidence_packet_id = None
        if payload.position_id:
            position = (
                await self.session.execute(
                    select(Position).where(Position.id == payload.position_id)
                )
            ).scalar_one_or_none()
            if position:
                conclusion = (
                    await self.session.execute(
                        select(ConclusionState).where(
                            ConclusionState.subject_type == "position",
                            ConclusionState.subject_id == position.id,
                        )
                    )
                ).scalar_one_or_none()
                conclusion_state_id = conclusion.id if conclusion else None
                packet = await RetrievalService(self.session).retrieve_evidence(
                    query=f"Decision journal context for {payload.decision_type}",
                    subject_id=position.id,
                    subject_type="position",
                    max_depth=4,
                )
                evidence_packet_id = packet.id

        journal = DecisionJournal(
            position_id=payload.position_id,
            decision_type=payload.decision_type,
            rationale=payload.rationale,
            expected_catalyst_timeframe=payload.expected_catalyst_timeframe,
            expected_return=payload.expected_return,
            conclusion_state_id=conclusion_state_id,
            evidence_packet_id=evidence_packet_id,
        )
        self.session.add(journal)
        await self.session.commit()
        await self.session.refresh(journal)
        return await self._serialize_decision(journal)

    async def create_review(
        self, payload: DecisionReviewCreate
    ) -> DecisionReviewResponse:
        decision = (
            await self.session.execute(
                select(DecisionJournal).where(
                    DecisionJournal.id == payload.decision_journal_id
                )
            )
        ).scalar_one_or_none()
        if decision is None:
            raise ValueError("Decision journal not found.")
        review = DecisionReview(
            decision_journal_id=payload.decision_journal_id,
            outcome_assessment=payload.outcome_assessment,
            actual_return=payload.actual_return,
            mistake_preventable=payload.mistake_preventable,
            what_went_right=payload.what_went_right,
            what_went_wrong=payload.what_went_wrong,
            what_to_improve=payload.what_to_improve,
        )
        self.session.add(review)
        await self.session.flush()
        lessons = await self._extract_lessons_from_review(review)
        await self.session.commit()
        await self.session.refresh(review)
        return DecisionReviewResponse(
            id=review.id,
            decision_journal_id=review.decision_journal_id,
            outcome_assessment=review.outcome_assessment,
            actual_return=review.actual_return,
            mistake_preventable=review.mistake_preventable,
            what_went_right=review.what_went_right,
            what_went_wrong=review.what_went_wrong,
            what_to_improve=review.what_to_improve,
            extracted_lessons=lessons,
            reviewed_at=review.reviewed_at,
        )

    async def _serialize_decision(
        self, decision: DecisionJournal
    ) -> DecisionJournalResponse:
        reviews = list(
            (
                await self.session.execute(
                    select(DecisionReview)
                    .where(DecisionReview.decision_journal_id == decision.id)
                    .order_by(desc(DecisionReview.reviewed_at))
                )
            )
            .scalars()
            .all()
        )
        lesson_map = await self._lessons_for_reviews([review.id for review in reviews])
        return DecisionJournalResponse(
            id=decision.id,
            position_id=decision.position_id,
            position_label=await self._position_label(decision.position_id),
            decision_type=decision.decision_type,
            rationale=decision.rationale,
            expected_catalyst_timeframe=decision.expected_catalyst_timeframe,
            expected_return=decision.expected_return,
            created_at=decision.created_at,
            reviews=[
                DecisionReviewResponse(
                    id=review.id,
                    decision_journal_id=review.decision_journal_id,
                    outcome_assessment=review.outcome_assessment,
                    actual_return=review.actual_return,
                    mistake_preventable=review.mistake_preventable,
                    what_went_right=review.what_went_right,
                    what_went_wrong=review.what_went_wrong,
                    what_to_improve=review.what_to_improve,
                    extracted_lessons=lesson_map.get(review.id, []),
                    reviewed_at=review.reviewed_at,
                )
                for review in reviews
            ],
        )

    async def _position_label(self, position_id: UUID | None) -> str | None:
        if not position_id:
            return None
        position = (
            await self.session.execute(
                select(Position).where(Position.id == position_id)
            )
        ).scalar_one_or_none()
        if not position:
            return None
        security = (
            await self.session.execute(
                select(Security).where(Security.id == position.security_id)
            )
        ).scalar_one_or_none()
        if not security:
            return str(position.id)
        entity = (
            await self.session.execute(
                select(Entity).where(Entity.id == security.entity_id)
            )
        ).scalar_one_or_none()
        return security.ticker if not entity else f"{security.ticker} · {entity.name}"

    async def _extract_lessons_from_review(
        self, review: DecisionReview
    ) -> list[LessonResponse]:
        candidates: list[tuple[str, str, str]] = []
        if review.what_to_improve:
            candidates.append(
                (
                    "Improve next time",
                    review.what_to_improve.strip(),
                    "analytical_error",
                )
            )
        if review.what_went_wrong:
            candidates.append(
                (
                    "What went wrong",
                    review.what_went_wrong.strip(),
                    "bias",
                )
            )
        if review.what_went_right:
            candidates.append(
                (
                    "What worked",
                    review.what_went_right.strip(),
                    "market_mechanic",
                )
            )

        lessons: list[LessonResponse] = []
        created_ids: list[UUID] = []
        for title_prefix, summary, lesson_type in candidates[:3]:
            title = f"{title_prefix}: {summary[:72].rstrip()}"
            lesson = Lesson(
                title=title,
                summary=summary,
                lesson_type=lesson_type,
                originating_decision_review_id=review.id,
            )
            self.session.add(lesson)
            await self.session.flush()
            created_ids.append(lesson.id)
            lessons.append(
                LessonResponse(
                    id=lesson.id,
                    title=lesson.title,
                    summary=lesson.summary,
                    lesson_type=lesson.lesson_type,
                    applicable_sectors=lesson.applicable_sectors or [],
                    applicable_regimes=lesson.applicable_regimes or [],
                    originating_decision_review_id=lesson.originating_decision_review_id,
                    originating_experiment_result_id=lesson.originating_experiment_result_id,
                    usage_count=lesson.usage_count,
                    created_at=lesson.created_at,
                )
            )
        review.extracted_lesson_ids = created_ids or None
        return lessons

    async def _lessons_for_reviews(
        self, review_ids: list[UUID]
    ) -> dict[UUID, list[LessonResponse]]:
        if not review_ids:
            return {}
        lessons = (
            (
                await self.session.execute(
                    select(Lesson).where(
                        Lesson.originating_decision_review_id.in_(review_ids)
                    )
                )
            )
            .scalars()
            .all()
        )
        output: dict[UUID, list[LessonResponse]] = {}
        for lesson in lessons:
            if lesson.originating_decision_review_id is None:
                continue
            output.setdefault(lesson.originating_decision_review_id, []).append(
                LessonResponse(
                    id=lesson.id,
                    title=lesson.title,
                    summary=lesson.summary,
                    lesson_type=lesson.lesson_type,
                    applicable_sectors=lesson.applicable_sectors or [],
                    applicable_regimes=lesson.applicable_regimes or [],
                    originating_decision_review_id=lesson.originating_decision_review_id,
                    originating_experiment_result_id=lesson.originating_experiment_result_id,
                    usage_count=lesson.usage_count,
                    created_at=lesson.created_at,
                )
            )
        return output
