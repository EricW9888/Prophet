import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from investos.config import settings
from investos.db import async_session_maker
from investos.services import discovery_replay
from investos.services.shadow import ShadowService

pytestmark = pytest.mark.asyncio(loop_scope="session")

DAY = datetime(2026, 11, 20, tzinfo=UTC)


async def test_a_replayed_date_reads_only_and_rebuilds_the_same_packet(
    monkeypatch,
):
    from tests.test_opportunity_discovery import _cleanup_catalog, _seed_universe_member

    entity, security, member = await _seed_universe_member()
    asked: list[dict] = []

    async def evaluate(self, context, *, focus_tickers=None):
        asked.append(context)
        return (
            {
                "expected_relative_direction": "outperform",
                "horizon_days": 20,
                "evidence_snapshot": [{"ticker": security.ticker}],
            },
            True,
            None,
        )

    monkeypatch.setattr(ShadowService, "evaluate_discovery_context", evaluate)
    receipts = []
    try:
        for _ in range(2):
            async with async_session_maker() as session:
                receipts.append(
                    await discovery_replay.replay(
                        session,
                        DAY,
                        benchmark_ticker="spy",
                        security_ids=[security.id],
                        focus_tickers=[security.ticker],
                    )
                )
                # Every read ran in a read-only transaction.
                assert (
                    await session.scalar(text("SHOW transaction_read_only"))
                ) == "on"
                await session.rollback()
    finally:
        await _cleanup_catalog(
            entity_id=entity.id, security_id=security.id, member_id=member.id
        )

    first, second = receipts
    assert first["packet_sha256"] == second["packet_sha256"]
    assert asked[0]["as_it_stood"]["withheld"]
    assert first["prediction"] == {
        "ticker": security.ticker,
        "benchmark_ticker": "SPY",
        "expected_relative_direction": "outperform",
        "horizon_days": 20,
        "due_at": (DAY + timedelta(days=20)).isoformat(),
    }


class Tape:
    """Daily adjusted closes: the candidate gains 10%, the benchmark 2%."""

    def __init__(self, start: datetime):
        days = [start + timedelta(days=offset) for offset in range(0, 12)]
        self.series = {
            "CAND": [(day, 100.0 if i < 4 else 110.0) for i, day in enumerate(days)],
            "SPY": [(day, 50.0 if i < 4 else 51.0) for i, day in enumerate(days)],
        }

    async def fetch_chart_series(self, ticker, **kwargs):
        return {"adjusted_series": self.series[ticker]}


async def test_a_replayed_prediction_is_scored_by_the_rule_ideas_use():
    receipt = {
        "captured_at": DAY.isoformat(),
        "prediction": {
            "ticker": "CAND",
            "benchmark_ticker": "SPY",
            "expected_relative_direction": "outperform",
            "horizon_days": 5,
            "due_at": (DAY + timedelta(days=5)).isoformat(),
        },
    }
    tape = Tape(DAY - timedelta(days=1))

    early = await discovery_replay.score(receipt, tape, as_of=DAY + timedelta(days=3))
    assert early["status"] == "pending"

    outcome = await discovery_replay.score(
        receipt, tape, as_of=DAY + timedelta(days=11)
    )
    assert outcome["status"] == "evaluated"
    assert outcome["result_label"] == "supported"
    # From the first close after the date to the first on or after the due date.
    assert outcome["candidate_return_pct"] == pytest.approx(10.0)
    assert outcome["excess_return_pct"] == pytest.approx(8.0)
    assert await discovery_replay.score({"prediction": None}, tape, as_of=DAY) is None


def test_results_are_split_by_horizon_and_by_the_model_training_cutoff():
    def receipt(day, horizon, direction, excess, model="m"):
        return {
            "captured_at": day.isoformat(),
            "answered_by": {"model": model},
            "prediction": {
                "horizon_days": horizon,
                "expected_relative_direction": direction,
            },
            "outcome": {
                "status": "evaluated",
                "result_label": (
                    "supported"
                    if (excess > 0) == (direction == "outperform")
                    else "challenged"
                ),
                "excess_return_pct": excess,
            },
        }

    later = DAY + timedelta(days=30)
    rows = discovery_replay.summarize(
        [
            receipt(DAY, 20, "outperform", 4.0),
            receipt(DAY, 20, "underperform", 2.0),
            receipt(later, 20, "outperform", 1.0),
            receipt(later, 60, "underperform", -3.0, model="other"),
            {"captured_at": DAY.isoformat(), "outcome": {"status": "pending"}},
        ],
        training_cutoffs={"m": DAY + timedelta(days=10)},
    )
    assert rows == [
        {
            "horizon_days": 20,
            "training_period": "after",
            "predictions": 1,
            "supported": 1,
            "challenged": 0,
            "hit_rate": 1.0,
            "mean_excess_in_predicted_direction_pct": 1.0,
            "stdev_pct": None,
        },
        {
            "horizon_days": 20,
            "training_period": "before",
            "predictions": 2,
            "supported": 1,
            "challenged": 1,
            "hit_rate": 0.5,
            "mean_excess_in_predicted_direction_pct": 1.0,
            "stdev_pct": pytest.approx(4.2426, abs=1e-4),
        },
        {
            "horizon_days": 60,
            "training_period": "unknown",
            "predictions": 1,
            "supported": 1,
            "challenged": 0,
            "hit_rate": 1.0,
            "mean_excess_in_predicted_direction_pct": 3.0,
            "stdev_pct": None,
        },
    ]


def test_the_replay_command_refuses_the_running_instance_database():
    path = Path(__file__).resolve().parents[2] / "scripts" / "replay_discovery.py"
    spec = importlib.util.spec_from_file_location("replay_discovery", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(SystemExit, match="running instance"):
        module.point_at_copy(settings.POSTGRES_DB)
