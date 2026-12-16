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
            "names": "shown",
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
            "names": "shown",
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
            "names": "shown",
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


def _synthetic_names() -> discovery_replay.NameKey:
    key = discovery_replay.NameKey()
    for subject, label, names in (
        ("synthex", "Company", ["Synthex Instruments, Inc."]),
        ("advanced-a", "Company", ["Advanced Optics Group"]),
        ("advanced-b", "Company", ["Advanced Polymers Inc"]),
        ("orbital", "Company", ["Orbital Fabrication Corp"]),
        ("aion", "Company", ["Aion Labs"]),
        ("harbor", "Company", ["Harbor"]),
        ("zentrix", "Company", ["Zentrix"]),
        ("quanta", "Product", ["Quanta Drive"]),
        ("reyes", "Person", ["Dana Reyes"]),
        ("index", "Fund", ["Broad Index Trust"]),
    ):
        key.labels[subject] = label
        key.shown[subject] = names[0]
        for name in names:
            key.add_name(name, subject)
    key.tickers.update(
        {
            "SY": "synthex",
            "AOG": "advanced-a",
            "ORBF": "orbital",
            "AI": "aion",
            "BIDX": "index",
        }
    )
    return key


def test_names_are_hidden_wherever_they_appear_and_the_benchmark_is_kept():
    context = {
        "candidates": [
            {
                "ticker": "AOG",
                "entity_name": "Advanced Optics Group",
                "what_would_strengthen": [
                    "Advanced packaging demand",
                    "Wafer starts for advanced nodes",
                ],
            },
            {
                "ticker": "SY",
                "entity_name": "Synthex Instruments, Inc.",
                "market_tape": {"signal_ref": "market:SY:2026-11-30"},
                "what_would_strengthen": [
                    "Synthex's Quanta Drive wins share from Orbital Fabrication Corp",
                    "Dana Reyes repeats guidance; AI demand holds; ORBF cuts prices",
                    "Harbor raises its outlook, unlike the harbor district",
                    # Text kept in lower case says nothing about names.
                    "the synthex instruments plan and a synthex deal",
                ],
                "url": "https://news.example.com/why-synthex-and-harbor-rose",
            },
        ],
        "available_evidence_refs": ["market:SY:2026-11-30", "market:BIDX:2026-11-30"],
        "benchmark": "BIDX tracks the Broad Index Trust",
        # Kept in lower case: a name of any company counts, an ordinary word
        # does not.
        "terms": ["harbor", "zentrix", "advanced", "aion"],
    }
    hidden, shown, real_ticker = discovery_replay.hide_names(
        context, _synthetic_names(), keep={"bidx"}
    )
    other, candidate = hidden["candidates"]
    # The companies the packet is about are numbered first, even with a
    # two-letter ticker.
    assert other["entity_name"] == "Company 1"
    # The packet uses "advanced" as an ordinary word, so it is no short form.
    assert other["what_would_strengthen"] == [
        "Advanced packaging demand",
        "Wafer starts for advanced nodes",
    ]
    assert candidate["ticker"] == "CO2"
    assert candidate["entity_name"] == "Company 2"
    assert candidate["market_tape"]["signal_ref"] == "market:CO2:2026-11-30"
    assert candidate["what_would_strengthen"] == [
        # "Synthex" alone is the short form of the company's name.
        "Company 2's Product 1 wins share from Company 3",
        # A short ticker of a company the packet is not about is a word.
        "Person 1 repeats guidance; AI demand holds; CO3 cuts prices",
        "Company 4 raises its outlook, unlike the harbor district",
        # Lower case, for a company the packet is about.
        "the Company 2 plan and a Company 2 deal",
    ]
    # In a web address case says nothing.
    assert candidate["url"] == (
        "https://news.example.com/why-Company 2-and-Company 4-rose"
    )
    assert hidden["available_evidence_refs"] == [
        "market:CO2:2026-11-30",
        "market:BIDX:2026-11-30",
    ]
    assert hidden["benchmark"] == "BIDX tracks the Broad Index Trust"
    assert hidden["terms"] == ["harbor", "Company 5", "advanced", "aion"]
    assert real_ticker == {"CO1": "AOG", "CO2": "SY"}
    assert shown["Company 2"] == "Synthex Instruments, Inc."
    # The same packet hides the same way every time.
    again = discovery_replay.hide_names(context, _synthetic_names(), keep={"bidx"})
    assert again[0] == hidden


async def test_a_replay_with_names_hidden_reads_placeholders_and_predicts_the_real_company(
    monkeypatch,
):
    from tests.test_opportunity_discovery import _cleanup_catalog, _seed_universe_member

    entity, security, member = await _seed_universe_member()
    asked: list[dict] = []

    async def evaluate(self, context, *, focus_tickers=None):
        asked.append({"context": context, "focus": focus_tickers})
        [candidate] = [
            item for item in context["candidates"] if item["list_type"] != "holding"
        ]
        return (
            {
                "expected_relative_direction": "underperform",
                "horizon_days": 10,
                "evidence_snapshot": [{"ticker": candidate["ticker"]}],
            },
            True,
            None,
        )

    monkeypatch.setattr(ShadowService, "evaluate_discovery_context", evaluate)
    try:
        async with async_session_maker() as session:
            names = await discovery_replay.name_key(session)
            assert names.tickers[security.ticker] == str(entity.id)
            receipt = await discovery_replay.replay(
                session,
                DAY,
                benchmark_ticker="spy",
                security_ids=[security.id],
                focus_tickers=[security.ticker],
                names=names,
            )
            await session.rollback()
    finally:
        await _cleanup_catalog(
            entity_id=entity.id, security_id=security.id, member_id=member.id
        )

    packet_text = str(receipt["packet"])
    assert security.ticker not in packet_text
    assert entity.name not in packet_text
    assert asked[0]["focus"] and security.ticker not in asked[0]["focus"]
    assert receipt["names_hidden"]["Company 1"] == entity.name
    assert receipt["prediction"]["ticker"] == security.ticker


async def test_a_receipt_says_which_record_each_label_stands_for(monkeypatch):
    refs = [
        "fundamental:3340439d-c28d-4fbd-8865-ba21a1e9a3b8",
        "setup:47477650-c168-4a79-9e86-5e667c73c6a2",
    ]

    async def frozen(session, captured_at, *, security_ids=None):
        return {"candidates": [], "available_evidence_refs": refs}

    async def evaluate(self, context, *, focus_tickers=None):
        return {"evidence_refs": [refs[1]]}, False, "no idea"

    monkeypatch.setattr(discovery_replay, "frozen_packet", frozen)
    monkeypatch.setattr(ShadowService, "evaluate_discovery_context", evaluate)
    receipt = await discovery_replay.replay(None, DAY, benchmark_ticker="SPY")

    shown = receipt["packet"]["available_evidence_refs"]
    assert shown == ["fundamental:1", "setup:1"]
    assert [receipt["labels"][label] for label in shown] == refs
    assert set(receipt["answer"]["evidence_refs"]) <= set(receipt["labels"].values())
