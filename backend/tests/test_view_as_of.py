"""A replay at a past date sees the accepted view as it stood then, or less."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete

from investos.db import async_session_maker
from investos.models.conclusion import ConclusionRevision, ConclusionState
from investos.models.entity import Entity, Security
from investos.models.portfolio import Position, Transaction
from investos.models.reasoning import ReasoningRun
from investos.services.shadow import ShadowService

pytestmark = pytest.mark.asyncio(loop_scope="session")

START = datetime(2026, 3, 1, tzinfo=UTC)


async def _view(*, revised: list[datetime], updated: datetime):
    async with async_session_maker() as session:
        run = ReasoningRun(run_type="test", model_used="test")
        session.add(run)
        await session.flush()
        state = ConclusionState(
            subject_type="entity",
            subject_id=uuid4(),
            current_thesis_summary="Thesis written after the latest revision.",
            current_stance="bearish",
            confidence_band="high",
            what_would_falsify=["a later falsifier"],
            what_would_strengthen=["a later strengthener"],
            last_updated_at=updated,
            reasoning_run_id=run.id,
        )
        session.add(state)
        await session.flush()
        stances = ["neutral", "bullish", "bearish"]
        for index, at in enumerate(revised):
            session.add(
                ConclusionRevision(
                    conclusion_state_id=state.id,
                    previous_stance=stances[index],
                    new_stance=stances[index + 1],
                    previous_confidence=["low", "medium", "high"][index],
                    new_confidence=["low", "medium", "high"][index + 1],
                    revision_reasoning="test",
                    reasoning_run_id=run.id,
                    revised_at=at,
                )
            )
        await session.commit()
        return state.id, run.id


async def _cleanup(state_id, run_id):
    async with async_session_maker() as session:
        await session.execute(
            delete(ConclusionRevision).where(
                ConclusionRevision.conclusion_state_id == state_id
            )
        )
        await session.execute(
            delete(ConclusionState).where(ConclusionState.id == state_id)
        )
        await session.execute(delete(ReasoningRun).where(ReasoningRun.id == run_id))
        await session.commit()


async def _as_of(state_id, at):
    async with async_session_maker() as session:
        state = await session.get(ConclusionState, state_id)
        return await ShadowService(session)._view_as_of(state, at)


async def test_the_view_is_read_as_it_stood_and_never_from_later():
    first, second = START, START + timedelta(days=10)
    state_id, run_id = await _view(revised=[first, second], updated=second)
    try:
        # Unchanged since the date: the whole view.
        whole = await _as_of(state_id, second + timedelta(days=1))
        assert whole["complete"] and whole["stance"] == "bearish"
        assert whole["thesis_summary"].startswith("Thesis written after")

        # Between the revisions: the stance then, and nothing written later.
        between = await _as_of(state_id, first + timedelta(days=1))
        assert between == {
            "complete": False,
            "stance": "bullish",
            "confidence_band": "medium",
            "thesis_summary": None,
            "what_would_strengthen": [],
            "what_would_falsify": [],
        }

        # Before any revision, nothing shows the view existed yet.
        assert await _as_of(state_id, first - timedelta(days=1)) is None
    finally:
        await _cleanup(state_id, run_id)


async def test_a_view_rewritten_later_without_a_revision_is_withheld():
    # Its text changed after the date and no revision records the old view.
    state_id, run_id = await _view(revised=[], updated=START + timedelta(days=5))
    try:
        assert await _as_of(state_id, START) is None
        assert (await _as_of(state_id, START + timedelta(days=6)))["complete"]
    finally:
        await _cleanup(state_id, run_id)


async def test_a_past_discovery_packet_carries_no_view_written_later():
    from tests.test_opportunity_discovery import _cleanup_catalog, _seed_universe_member

    entity, security, member = await _seed_universe_member()
    async with async_session_maker() as session:
        run = ReasoningRun(run_type="test", model_used="test")
        session.add(run)
        await session.flush()
        state = ConclusionState(
            subject_type="entity",
            subject_id=entity.id,
            current_thesis_summary="Written after the replay date.",
            current_stance="bullish",
            confidence_band="high",
            last_updated_at=START + timedelta(days=30),
            reasoning_run_id=run.id,
        )
        session.add(state)
        await session.commit()
        state_id, run_id = state.id, run.id
    try:
        async with async_session_maker() as session:
            service = ShadowService(session)
            past = await service.build_discovery_context(
                captured_at=START,
                additional_security_ids=[security.id],
                as_it_stood=True,
            )
            # Live discovery with the same date still reads the current view.
            now = await service.build_discovery_context(
                captured_at=START, additional_security_ids=[security.id]
            )
        assert "as_it_stood" not in now and past["as_it_stood"]["withheld"]
        assert past["peer_exposures"] == past["prior_shadow_learning"] == []
        candidate = {
            label: next(
                item
                for item in context["candidates"]
                if item["security_id"] == str(security.id)
            )
            for label, context in (("past", past), ("now", now))
        }
        assert candidate["past"]["stance"] == "no_view"
        assert candidate["past"]["thesis_summary"] is None
        assert candidate["now"]["thesis_summary"] == "Written after the replay date."
    finally:
        await _cleanup(state_id, run_id)
        await _cleanup_catalog(
            entity_id=entity.id, security_id=security.id, member_id=member.id
        )


async def test_holdings_at_a_past_date_come_from_the_ledger():
    async with async_session_maker() as session:
        try:
            await _holdings_at_a_past_date(session)
        finally:
            await session.rollback()  # nothing was committed


async def _holdings_at_a_past_date(session):
    ids = {}
    for ticker, day in (("SYNTHEN", 2), ("SYNLATE", 20)):
        entity = Entity(name=f"Ledger issuer {ticker}", entity_type="company")
        session.add(entity)
        await session.flush()
        security = Security(
            entity_id=entity.id,
            ticker=ticker,
            asset_class="equity",
            instrument_type="stock",
        )
        session.add(security)
        await session.flush()
        position = Position(
            security_id=security.id, direction="long", quantity=3, list_type="holding"
        )
        session.add(position)
        await session.flush()
        ids[ticker] = str(security.id)
        session.add(
            Transaction(
                position_id=position.id,
                action="buy",
                quantity=3,
                price=10.0,
                executed_at=datetime(2026, 3, day, 15, tzinfo=UTC),
                status="settled",
            )
        )
    await session.flush()

    packet = await ShadowService(session).build_discovery_context(
        captured_at=datetime(2026, 3, 10, tzinfo=UTC), as_it_stood=True
    )
    listed = {item["security_id"]: item for item in packet["candidates"]}
    assert listed[ids["SYNTHEN"]]["list_type"] == "holding"
    # No price was captured by then: value and weight are unknown, not zero.
    assert listed[ids["SYNTHEN"]]["weight_pct"] is None
    assert packet["portfolio"]["total_market_value"] is None
    assert ids["SYNLATE"] not in listed


async def test_a_past_packet_holds_only_what_was_known_then_and_no_later_judgement():
    from investos.models.fundamental import FundamentalMetric
    from investos.models.market_setup import MarketSetupSignal
    from tests.test_opportunity_discovery import _cleanup_catalog, _seed_universe_member

    before, after = START - timedelta(days=2), START + timedelta(days=5)
    entity, security, member = await _seed_universe_member()

    def metric(name, *, stored, period, **times):
        return FundamentalMetric(
            subject_type="entity",
            subject_id=entity.id,
            entity_id=entity.id,
            ticker=security.ticker,
            metric_name=name,
            metric_family="growth",
            value_text=name,
            as_of=period,
            created_at=stored,
            **times,
        )

    known = [
        metric(
            "known before",
            stored=before,
            period=before,
            eligible_action_time=before,
            stale_after=START - timedelta(days=1),
            freshness_status="current",
        ),
        # Research rows often state no publication time: when Prophet stored
        # them is when it knew them.
        metric("stored before, no time stated", stored=before, period=before),
        *[
            metric(
                f"known before {n}", stored=before, period=before - timedelta(days=n)
            )
            for n in range(1, 4)
        ],
    ]
    later = [
        # Published before the date, but extracted afterwards: newer periods,
        # so they would take every slot if chosen first and filtered after.
        *[
            metric(
                f"extracted after {n}",
                stored=after,
                period=after - timedelta(days=n),
                public_time=before,
            )
            for n in range(5)
        ],
        metric(
            "stored before, published after",
            stored=before,
            period=after,
            public_time=after,
        ),
    ]
    setups = [
        MarketSetupSignal(
            subject_type="entity",
            subject_id=entity.id,
            entity_id=entity.id,
            ticker=security.ticker,
            signal_name=name,
            signal_family="volume",
            value_text=name,
            created_at=stored,
            outcome_status="confirmed",
            outcome_score=0.9,
            outcome_notes="The move came a week later.",
        )
        for name, stored in (("setup known before", before), ("setup after", after))
    ]
    async with async_session_maker() as session:
        session.add_all([*known, *later, *setups])
        await session.commit()
    try:
        async with async_session_maker() as session:
            past = await ShadowService(session).build_discovery_context(
                captured_at=START,
                additional_security_ids=[security.id],
                as_it_stood=True,
            )
        candidate = next(
            item
            for item in past["candidates"]
            if item["security_id"] == str(security.id)
        )
        names = [item["value_text"] for item in candidate["fundamental_metrics"]]
        # The four best of what was known, not what is left of today's four.
        assert len(names) == 4
        assert set(names) <= {item.metric_name for item in known}
        assert "stored before, no time stated" in names
        by_name = {
            item["value_text"]: item for item in candidate["fundamental_metrics"]
        }
        # Stale as of the date, whatever its status now.
        assert by_name["known before"]["freshness_status"] == "stale"
        [setup] = candidate["market_setup_signals"]
        assert setup["value_text"] == "setup known before"
        assert not {"outcome_status", "outcome_score", "outcome_notes"} & set(setup)
    finally:
        async with async_session_maker() as session:
            await session.execute(
                delete(FundamentalMetric).where(
                    FundamentalMetric.entity_id == entity.id
                )
            )
            await session.execute(
                delete(MarketSetupSignal).where(
                    MarketSetupSignal.entity_id == entity.id
                )
            )
            await session.commit()
        await _cleanup_catalog(
            entity_id=entity.id, security_id=security.id, member_id=member.id
        )
