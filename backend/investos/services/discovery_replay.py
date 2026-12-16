"""Replay discovery on past dates, then score what it would have proposed.

A replay rebuilds the discovery packet as it stood on a date
(``build_discovery_context(as_it_stood=True)``), asks the same model step
discovery uses for at most one idea, and keeps a receipt: the packet the model
read, its hash, the records its short labels stand for, the answer (citing
those records), who answered, and the prediction. Scoring uses the
rule ideas already use (``OpportunityDiscoveryService._evaluate_observation``):
the first shared settled close after the date against the first on or after
the due date, relative to the configured benchmark.

With ``hide_names`` the packet's company, product, brand, fund and person
names are replaced by placeholders before the model reads it ("Company 3",
ticker "CO3"), drawn from Prophet's own records and their aliases. A model may
know how a named company fared after the date, or let what it knows of the
name colour the evidence; Glasserman & Lin (2023, arXiv 2309.17322) separate
the two and remove both by hiding names. Prices are kept as they are.

The replay only reads. Its transaction is read-only, so a stray write fails
instead of changing the database it reads.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from investos.core import llm
from investos.models.entity import Entity, Security
from investos.models.subject_alias import SubjectAlias
from investos.services.entity_hygiene import EntityHygieneService
from investos.services.shadow import ShadowService

# What a hidden name stands for, by the kind of record it names.
_HIDDEN_KINDS = {
    "company": "Company",
    "organization": "Organization",
    "product": "Product",
    "brand": "Product",
    "fund": "Fund",
    "person": "Person",
}
_WORD = re.compile(r"[A-Za-z0-9]+")
# What may stand between the words of one name: "Tesla, Inc.", "AT&T".
_JOIN = re.compile(r"[\s,.&'’-]{1,3}")


@dataclass
class NameKey:
    """Every name Prophet knows for the kinds it hides, by its words."""

    names: dict[tuple[str, ...], str] = field(default_factory=dict)
    tickers: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    shown: dict[str, str] = field(default_factory=dict)
    longest: int = 1

    def add_name(self, name: str | None, subject: str) -> None:
        words = tuple(word.casefold() for word in _WORD.findall(name or ""))
        variants = {words}
        trimmed = list(words)
        while trimmed and trimmed[-1] in EntityHygieneService._LEGAL_SUFFIXES:
            trimmed.pop()
        variants.add(tuple(trimmed))
        for variant in variants:
            if not variant or (len(variant) == 1 and len(variant[0]) < 3):
                continue
            self.names.setdefault(variant, subject)
            self.longest = max(self.longest, len(variant))

    def short_name(self, subject: str, ordinary: set[str]) -> tuple[str, ...] | None:
        """The name's leading word, unless the packet uses that word as an
        ordinary one: "Micron" for "Micron Technology, Inc.", but not "Space"
        for "Space Exploration Technologies" in a packet that speaks of a
        "space business"."""
        words = [word.casefold() for word in _WORD.findall(self.shown.get(subject, ""))]
        if len(words) < 2 or len(words[0]) < 4 or words[0] in ordinary:
            return None
        return (words[0],)


async def name_key(session: AsyncSession) -> NameKey:
    """Names, aliases and tickers of the records a replay hides."""
    key = NameKey()
    entities = (
        await session.execute(
            select(Entity.id, Entity.name, Entity.entity_type, Entity.aliases)
            .where(Entity.entity_type.in_(sorted(_HIDDEN_KINDS)))
            .order_by(Entity.id)
        )
    ).all()
    for entity_id, name, kind, aliases in entities:
        subject = str(entity_id)
        key.labels[subject] = _HIDDEN_KINDS[kind]
        key.shown[subject] = name
        for alias in [name, *(aliases or [])]:
            key.add_name(alias, subject)
    aliases = (
        await session.execute(
            select(SubjectAlias.subject_id, SubjectAlias.alias)
            .where(SubjectAlias.subject_type == "entity")
            .order_by(SubjectAlias.created_at, SubjectAlias.id)
        )
    ).all()
    for subject_id, alias in aliases:
        if str(subject_id) in key.labels:
            key.add_name(alias, str(subject_id))
    securities = (
        await session.execute(
            select(Security.ticker, Security.entity_id).order_by(Security.id)
        )
    ).all()
    for ticker, entity_id in securities:
        subject = str(entity_id)
        if ticker and subject in key.labels:
            key.tickers.setdefault(ticker.strip().upper(), subject)
    return key


class _Hider:
    """Replaces names in a packet's text, one placeholder per subject."""

    def __init__(self, key: NameKey, *, keep: set[str], ordinary: set[str]) -> None:
        self.key = key
        self.ordinary = ordinary
        self.kept = {key.tickers.get(ticker) for ticker in keep} - {None}
        self.kept_tickers = set(keep)
        self.placeholder: dict[str, tuple[str, str]] = {}
        self.counts: dict[str, int] = {}
        self.extra_tickers: dict[str, str] = {}
        self.real_ticker: dict[str, str] = {}
        self.about: set[str] = set()
        self.short: dict[tuple[str, ...], str] = {}

    def subject_placeholder(self, subject: str) -> tuple[str, str]:
        if subject not in self.placeholder:
            label = self.key.labels.get(subject, "Company")
            number = self.counts[label] = self.counts.get(label, 0) + 1
            self.placeholder[subject] = (
                f"{label} {number}",
                f"{label[:2].upper()}{number}",
            )
        return self.placeholder[subject]

    def candidate(self, ticker: str) -> None:
        """A company the packet is about: hidden even when its ticker is
        short, and numbered first."""
        ticker = ticker.strip().upper()
        if not ticker or ticker in self.kept_tickers:
            return
        subject = self.key.tickers.get(ticker) or f"ticker:{ticker}"
        self.extra_tickers[ticker] = subject
        self.about.add(subject)
        short = self.key.short_name(subject, self.ordinary)
        if short is not None:
            self.short.setdefault(short, subject)
        self.real_ticker[self.subject_placeholder(subject)[1]] = ticker

    def _ticker_subject(self, word: str) -> str | None:
        if word in self.kept_tickers:
            return None
        if word in self.extra_tickers:
            return self.extra_tickers[word]
        # A short ticker of a company the packet is not about is more often
        # a word ("AI", "ON") than the company.
        return self.key.tickers.get(word) if len(word) >= 3 else None

    def text(self, value: str) -> str:
        self.address = "://" in value
        self.uncased = value == value.lower()
        words = list(_WORD.finditer(value))
        pieces: list[str] = []
        position = index = 0
        while index < len(words):
            match = self._match(value, words, index)
            if match is None:
                index += 1
                continue
            length, replacement = match
            pieces.append(value[position : words[index].start()])
            pieces.append(replacement)
            last = words[index + length - 1]
            position = last.end()
            # "Inc." keeps its full stop with the rest of the name.
            if (
                length > 1
                and last.group().casefold() in EntityHygieneService._LEGAL_SUFFIXES
                and value[position : position + 1] == "."
            ):
                position += 1
            index += length
        pieces.append(value[position:])
        return "".join(pieces)

    def _match(self, value: str, words: list, index: int) -> tuple[int, str] | None:
        for length in range(min(self.key.longest, len(words) - index), 0, -1):
            span = words[index : index + length]
            if any(
                not _JOIN.fullmatch(value[left.end() : right.start()])
                for left, right in zip(span, span[1:])
            ):
                continue
            if length == 1:
                subject = self._ticker_subject(span[0].group())
                if subject is not None:
                    return 1, self.subject_placeholder(subject)[1]
            words_here = tuple(w.group().casefold() for w in span)
            subject = self.key.names.get(words_here)
            if subject is None:
                # Short forms are kept for the companies the packet is about.
                subject = self.short.get(words_here)
            if subject is None or subject in self.kept:
                continue
            if length == 1 and not (
                subject in self.about
                or self.address
                or (self.uncased and words_here[0] not in self.ordinary)
                or self._looks_like_a_name(value, span[0])
            ):
                continue
            return length, self.subject_placeholder(subject)[0]
        return None

    @staticmethod
    def _looks_like_a_name(value: str, word: re.Match) -> bool:
        """One word is a name when written as one, or inside an address
        ("assets-ir.tesla.com"): "Block" may be a company, "block" is not."""
        if word.group()[0].isupper():
            return True
        before = value[word.start() - 1 : word.start()]
        after = value[word.end() : word.end() + 1]
        return before in {".", "/", "@"} or after in {".", "/"}

    def walk(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {name: self.walk(item) for name, item in value.items()}
        if isinstance(value, list):
            return [self.walk(item) for item in value]
        return value


def _ordinary_words(value: Any) -> set[str]:
    """Words the packet writes in lower case in cased prose: not in web
    addresses, and not in text kept all in lower case, where case says
    nothing about whether a word is a name."""
    if isinstance(value, str):
        if "://" in value or value == value.lower():
            return set()
        return {word for word in _WORD.findall(value) if word.islower()}
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return set().union(*(_ordinary_words(item) for item in value))
    return set()


def hide_names(
    context: dict[str, Any], key: NameKey, *, keep: set[str]
) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    """The context with names replaced, the placeholder for each hidden name,
    and the real ticker behind each placeholder ticker. Tickers in ``keep``
    (the benchmark) stay as they are."""
    hider = _Hider(
        key,
        keep={ticker.strip().upper() for ticker in keep},
        ordinary=_ordinary_words(context),
    )
    for item in context.get("candidates") or []:
        hider.candidate(str(item.get("ticker") or ""))
    hidden = hider.walk(context)
    shown = {
        name: key.shown.get(subject, subject.removeprefix("ticker:"))
        for subject, (name, _ticker) in hider.placeholder.items()
    }
    return hidden, shown, hider.real_ticker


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
    names: NameKey | None = None,
) -> dict[str, Any]:
    """One receipt: the frozen packet, the model's answer, and its prediction.
    With ``names``, the model reads the packet with those names hidden."""
    context = await frozen_packet(session, captured_at, security_ids=security_ids)
    hidden: dict[str, str] | None = None
    real_ticker: dict[str, str] = {}
    if names is not None:
        context, hidden, real_ticker = hide_names(
            context, names, keep={benchmark_ticker}
        )
        placeholder_ticker = {real: fake for fake, real in real_ticker.items()}
        if focus_tickers:
            focus_tickers = [
                placeholder_ticker.get(ticker.strip().upper(), ticker)
                for ticker in focus_tickers
            ]
    service = ShadowService(session)
    model_packet = service._packet_for_model(context)
    llm.answered_by.set(None)
    profile, actionable, reason = await service.evaluate_discovery_context(
        context, focus_tickers=focus_tickers
    )
    receipt: dict[str, Any] = {
        "captured_at": captured_at.isoformat(),
        "packet_sha256": packet_hash(model_packet),
        "packet": model_packet,
        # The packet shows each citable record by a short label; the answer
        # cites the records themselves.
        "labels": service._discovery_labels(context).ref_for,
        "withheld": (context.get("as_it_stood") or {}).get("withheld"),
        "names_hidden": hidden,
        "answered_by": llm.produced_by(),
        "answer": profile,
        "actionable": actionable,
        "declined_because": reason,
        "prediction": None,
        "outcome": None,
    }
    if not actionable:
        return receipt
    ticker = _subject_ticker(profile, context, focus_tickers)
    if ticker is not None:
        ticker = real_ticker.get(ticker, ticker)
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
    groups: dict[tuple[int, str, str], list[dict[str, Any]]] = {}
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
        names = "hidden" if receipt.get("names_hidden") is not None else "shown"
        groups.setdefault((int(prediction["horizon_days"]), period, names), []).append(
            receipt
        )
    rows = []
    for (horizon_days, period, names), items in sorted(groups.items()):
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
                "names": names,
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
