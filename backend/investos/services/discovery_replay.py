"""Replay discovery on past dates, then score what it would have proposed.

A replay rebuilds the discovery packet as it stood on a date
(``build_discovery_context(as_it_stood=True)``), asks the same model step
discovery uses for at most one idea, and keeps a receipt: the packet the model
read, its hash, the answer, who answered, and the prediction. Scoring uses the
rule ideas already use (``OpportunityDiscoveryService._evaluate_observation``):
the first shared settled close after the date against the first on or after
the due date, relative to the configured benchmark.

The replay only reads. Its transaction is read-only, so a stray write fails
instead of changing the database it reads.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from investos.core import llm
from investos.services.shadow import ShadowService


def packet_hash(packet: dict[str, Any]) -> str:
    canonical = json.dumps(packet, sort_keys=True, ensure_ascii=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def frozen_packet(
    session: AsyncSession,
    captured_at: datetime,
    *,
    security_ids: list | None = None,
) -> dict[str, Any]:
    """The packet as it stood at ``captured_at``, read in a read-only
    transaction."""
    await session.execute(text("SET TRANSACTION READ ONLY"))
    return await ShadowService(session).build_discovery_context(
        captured_at=captured_at,
        additional_security_ids=security_ids,
        as_it_stood=True,
    )


async def replay(
    session: AsyncSession,
    captured_at: datetime,
    *,
    benchmark_ticker: str,
    security_ids: list | None = None,
    focus_tickers: list[str] | None = None,
) -> dict[str, Any]:
    """One receipt: the frozen packet, the model's answer, and its prediction."""
    context = await frozen_packet(session, captured_at, security_ids=security_ids)
    service = ShadowService(session)
    model_packet = service._packet_for_model(context)
    llm.answered_by.set(None)
    profile, actionable, reason = await service.evaluate_discovery_context(
        context, focus_tickers=focus_tickers
    )
    who = llm.answered_by.get()
    receipt: dict[str, Any] = {
        "captured_at": captured_at.isoformat(),
        "packet_sha256": packet_hash(model_packet),
        "packet": model_packet,
        "withheld": (context.get("as_it_stood") or {}).get("withheld"),
        "answered_by": (
            {"connection": who[0], "kind": who[1], "model": who[2]} if who else None
        ),
        "answer": profile,
        "actionable": actionable,
        "declined_because": reason,
        "prediction": None,
        "outcome": None,
    }
    if not actionable:
        return receipt
    ticker = _subject_ticker(profile, context, focus_tickers)
    direction = str(profile.get("expected_relative_direction") or "").lower()
    horizon_days = ShadowService._profile_horizon_days(profile)
    if horizon_days is None:
        horizon_days = ShadowService._horizon_days(profile.get("horizon"))
    if ticker:
        receipt["prediction"] = {
            "ticker": ticker,
            "benchmark_ticker": benchmark_ticker.strip().upper(),
            "expected_relative_direction": direction or "unscored",
            "horizon_days": horizon_days,
            "due_at": (captured_at + timedelta(days=horizon_days)).isoformat(),
        }
    return receipt


def _subject_ticker(
    profile: dict[str, Any],
    context: dict[str, Any],
    focus_tickers: list[str] | None,
) -> str | None:
    """The first cited company that is a subject of the packet, as an
    opportunity scan picks its candidate."""
    subjects = {
        str(item.get("ticker") or "").strip().upper()
        for item in context.get("candidates") or []
    }
    if focus_tickers:
        subjects &= {ticker.strip().upper() for ticker in focus_tickers}
    for item in profile.get("evidence_snapshot") or []:
        ticker = str(item.get("ticker") or "").strip().upper()
        if ticker and ticker in subjects:
            return ticker
    return None


async def score(
    receipt: dict[str, Any], market_data: Any, *, as_of: datetime
) -> dict[str, Any] | None:
    """Score a receipt's prediction as of ``as_of`` with the rule ideas use.
    Returns the outcome, or None when the receipt holds no prediction."""
    from investos.services.opportunity import OpportunityDiscoveryService

    prediction = receipt.get("prediction")
    if not prediction:
        return None
    observation = SimpleNamespace(
        ticker=prediction["ticker"],
        benchmark_ticker=prediction["benchmark_ticker"],
        captured_at=datetime.fromisoformat(receipt["captured_at"]),
        due_at=datetime.fromisoformat(prediction["due_at"]),
        expected_relative_direction=prediction["expected_relative_direction"],
        attempt_count=0,
        last_attempt_at=None,
        last_error=None,
        evaluation_policy_json={},
        candidate_start_time=None,
        candidate_start_price=None,
        benchmark_start_time=None,
        benchmark_start_price=None,
        latest_mark_time=None,
        latest_candidate_return_pct=None,
        latest_benchmark_return_pct=None,
        status="pending",
        result_label=None,
        candidate_return_pct=None,
        benchmark_return_pct=None,
        excess_return_pct=None,
    )
    scorer = OpportunityDiscoveryService.__new__(OpportunityDiscoveryService)
    scorer.market_data = market_data
    status = await scorer._evaluate_observation(observation, as_of=as_of)
    return {
        "status": status,
        "scored_at": as_of.isoformat(),
        "result_label": observation.result_label,
        "candidate_return_pct": observation.candidate_return_pct,
        "benchmark_return_pct": observation.benchmark_return_pct,
        "excess_return_pct": observation.excess_return_pct,
        "reason": observation.last_error,
    }


def summarize(
    receipts: list[dict[str, Any]],
    *,
    training_cutoffs: dict[str, datetime] | None = None,
) -> list[dict[str, Any]]:
    """Results by horizon, and by whether the date falls before the answering
    model's stated training cutoff ("before", "after", or "unknown").

    The hit rate counts supported against challenged predictions. The return
    is the excess over the benchmark in the predicted direction: positive when
    the prediction was right."""
    cutoffs = training_cutoffs or {}
    groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for receipt in receipts:
        outcome = receipt.get("outcome") or {}
        prediction = receipt.get("prediction") or {}
        if outcome.get("status") != "evaluated":
            continue
        model = (receipt.get("answered_by") or {}).get("model")
        cutoff = cutoffs.get(model or "")
        captured_at = datetime.fromisoformat(receipt["captured_at"])
        period = (
            "unknown"
            if cutoff is None
            else ("before" if captured_at < cutoff else "after")
        )
        groups.setdefault((int(prediction["horizon_days"]), period), []).append(receipt)
    rows = []
    for (horizon_days, period), items in sorted(groups.items()):
        labels = [item["outcome"]["result_label"] for item in items]
        supported = labels.count("supported")
        challenged = labels.count("challenged")
        signed = [
            float(item["outcome"]["excess_return_pct"])
            * (
                -1.0
                if item["prediction"]["expected_relative_direction"] == "underperform"
                else 1.0
            )
            for item in items
            if item["outcome"].get("excess_return_pct") is not None
        ]
        rows.append(
            {
                "horizon_days": horizon_days,
                "training_period": period,
                "predictions": len(items),
                "supported": supported,
                "challenged": challenged,
                "hit_rate": (
                    round(supported / (supported + challenged), 4)
                    if supported + challenged
                    else None
                ),
                "mean_excess_in_predicted_direction_pct": (
                    round(statistics.fmean(signed), 4) if signed else None
                ),
                "stdev_pct": (
                    round(statistics.stdev(signed), 4) if len(signed) > 1 else None
                ),
            }
        )
    return rows
