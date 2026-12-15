"""Evidence about a holding wakes every active run it concerns."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from investos.db import async_session_maker
from investos.models.shadow import ExperimentFamilyState, ShadowExperiment
from investos.services.operating_loop import OperatingLoopService
from investos.services.shadow import ShadowService

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_the_finder_includes_runs_on_the_whole_portfolio_but_not_manual_ones():
    entity_id, security_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    async with async_session_maker() as session:
        try:
            ids = {}
            for label, subjects, mode, refs in (
                ("whole", ["portfolio"], "autonomous", []),
                ("manual", ["portfolio"], "manual", []),
                (
                    "this",
                    [f"security:{security_id}"],
                    "autonomous",
                    [
                        {
                            "subject_type": "entity",
                            "subject_id": str(entity_id),
                            "security_id": str(security_id),
                        }
                    ],
                ),
                (
                    "other",
                    [f"security:{uuid4()}"],
                    "autonomous",
                    [{"subject_type": "entity", "subject_id": str(uuid4())}],
                ),
            ):
                family = ExperimentFamilyState(
                    family_name=f"wake test {label} {uuid4().hex[:8]}",
                    identity_json={"subjects": subjects},
                    description="test",
                    trigger_conditions_json={},
                )
                session.add(family)
                await session.flush()
                run = ShadowExperiment(
                    family_id=family.id,
                    name=f"wake test {label}",
                    policy_description="test",
                    start_point=now,
                    end_point=now + timedelta(days=30),
                    run_status="running",
                    initial_portfolio_state_json={
                        "experiment_context": {
                            "execution_mode": mode,
                            "subject_refs": refs,
                        }
                    },
                )
                session.add(run)
                await session.flush()
                ids[run.id] = label
            found = await ShadowService(session).find_subject_experiments(
                subject_type="entity", subject_id=entity_id, security_id=security_id
            )
            labels = {ids[run.id]: whole for run, whole in found if run.id in ids}
            assert labels == {"whole": True, "this": False}
        finally:
            await session.rollback()


def _loop(monkeypatch, runs):
    service = OperatingLoopService(session=None)
    security_id = uuid4()
    monkeypatch.setattr(
        service,
        "_active_position_context",
        AsyncMock(
            return_value=(
                SimpleNamespace(id=uuid4()),
                SimpleNamespace(id=security_id, ticker="TEST"),
            )
        ),
    )
    monkeypatch.setattr(
        ShadowService, "find_subject_experiments", AsyncMock(return_value=runs)
    )
    monkeypatch.setattr(
        ShadowService, "find_subject_experiment", AsyncMock(return_value=None)
    )
    queue = AsyncMock(
        side_effect=lambda **kw: {"experiment_id": str(kw["experiment"].id)}
    )
    monkeypatch.setattr(ShadowService, "queue_subject_evidence_event", queue)
    return service, queue


async def _changed(service):
    return await service._maybe_trigger_shadow(
        subject_id=uuid4(),
        subject_type="entity",
        subject_name="Test Company",
        trigger_reason="new evidence ingested",
        previous_state=SimpleNamespace(current_stance="neutral", confidence_band="low"),
        current_state=SimpleNamespace(current_stance="bullish", confidence_band="high"),
        coverage=SimpleNamespace(contradiction_count=0, overall_coverage_score=75),
        raw_evidence_id=None,
    )


async def test_a_holding_run_and_a_portfolio_run_are_both_woken(monkeypatch):
    holding, portfolio = SimpleNamespace(
        id=uuid4(), run_status="running"
    ), SimpleNamespace(id=uuid4(), run_status="running")
    service, queue = _loop(monkeypatch, [(holding, False), (portfolio, True)])
    result = await _changed(service)
    assert {call.kwargs["experiment"].id for call in queue.await_args_list} == {
        holding.id,
        portfolio.id,
    }
    assert result["reason"] == "active_shadow_woken_by_evidence"
    assert result["experiment_id"] == str(holding.id)


async def test_a_change_still_reaches_the_review_when_only_a_portfolio_run_is_woken(
    monkeypatch,
):
    portfolio = SimpleNamespace(id=uuid4(), run_status="running")
    service, queue = _loop(monkeypatch, [(portfolio, True)])
    result = await _changed(service)
    queue.assert_awaited_once()
    assert result["reason"] == "holding_change_for_review"
    assert result["evidence_events"] == [{"experiment_id": str(portfolio.id)}]
