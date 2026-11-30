"""Bind model-selected quantities to immutable, dimensioned measurements.

The model selects evidence; it cannot define measurements or verify its own math.
This module performs no price discovery, account reconciliation or trade actions.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, DecimalException, InvalidOperation

from investos.core.prompting import compact_packet_context

QUANTITY_RE = re.compile(
    r"(?<![\w.])(?P<prefix_sign>[+-])?(?P<currency>USD\s*|EUR\s*|GBP\s*|KRW\s*|[$€£])?"
    r"(?P<number>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"(?:\s*(?P<scale>thousand|million|billion|trillion|[kmbt])\b)?"
    r"(?:\s*(?P<unit>percentage points|percent|shares|units|%))?",
    re.IGNORECASE,
)
SCALES = {
    "k": 3,
    "thousand": 3,
    "m": 6,
    "million": 6,
    "b": 9,
    "billion": 9,
    "t": 12,
    "trillion": 12,
}

QUANTITY_BINDING_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "quote": {
            "type": "string",
            "description": "Exact complete quantity phrase in this assertion, including its currency, magnitude and unit.",
        },
        "measurement_ref": {"type": "string"},
        "occurrence": {
            "type": "integer",
            "minimum": 0,
            "description": "Zero-based occurrence of this complete quantity phrase in the statement.",
        },
    },
    "required": [
        "quote",
        "measurement_ref",
        "occurrence",
    ],
}

QUANTITY_RULES = (
    " Account and calculated quantities require quantity_bindings to the supplied "
    "quantity_measurements. Select only the exact measurement_ref, the complete "
    "quantity quote in the assertion, and its zero-based occurrence. Prophet resolves "
    "the canonical value, unit, basis, subject, snapshot and times from that reference; "
    "do not invent references or use context paths as measurement references. "
    "Readable rounding is allowed at the quote's stated decimal precision using "
    "round-half-up, but never change magnitude, sign or unit. Keep each assertion "
    "independently checkable; do not combine bound measurements with unbound counts "
    "or dates. Put time scope in its metadata. A context path is not verified math. "
    "Do not substitute holdings value for total equity, cash for broker buying power, "
    "or a return from another period or denominator. Missing, partial or stale "
    "measurements are uncertainty, not zero. For retrieved issuer figures use "
    "source evidence and issuer scope, not an account measurement."
)


def finite_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
    except (ValueError, InvalidOperation):
        return None
    return parsed if parsed.is_finite() else None


def measurement(
    *,
    value: object,
    unit: str,
    basis: str,
    subject_ref: str,
    snapshot_ref: str,
    as_of: str | None,
    period_start: str | None = None,
    period_end: str | None = None,
    status: str = "complete",
    source_ref: str | None = None,
    notes: list[str] | None = None,
) -> dict:
    """Called only by deterministic producers; its identity includes all dimensions."""
    number = finite_decimal(value)
    item = {
        "value": str(number) if number is not None else None,
        "unit": unit,
        "basis": basis,
        "subject_ref": subject_ref,
        "snapshot_ref": snapshot_ref,
        "as_of": as_of,
        "period_start": period_start,
        "period_end": period_end,
        "status": status if number is not None else "missing",
        "source_ref": source_ref,
        "notes": notes or [],
    }
    if item["status"] == "complete" and not all(
        (unit, basis, subject_ref, snapshot_ref, as_of)
    ):
        item["status"] = "missing_dimensions"
    digest = hashlib.sha256(json.dumps(item, sort_keys=True).encode()).hexdigest()
    return {"measurement_ref": f"quantity:{digest}", **item}


def parse_quantity(quote: str) -> tuple[Decimal | None, str | None]:
    match = QUANTITY_RE.fullmatch(quote.strip())
    if not match:
        return None, None
    number = finite_decimal(match["number"].replace(",", ""))
    if number is None:
        return None, None
    if match["prefix_sign"]:
        if match["number"].startswith(("+", "-")):
            return None, None
        if match["prefix_sign"] == "-":
            number = -number
    scale = SCALES.get((match["scale"] or "").lower(), 0)
    try:
        number *= Decimal(10) ** scale
    except DecimalException:
        return None, None
    currency = (match["currency"] or "").strip().upper()
    unit = (match["unit"] or "").lower()
    if currency and unit:
        return None, None
    return (
        number,
        {
            "$": "USD",
            "€": "EUR",
            "£": "GBP",
            "%": "percent",
            "percentage points": "percentage_points",
        }.get(currency or unit, currency or unit)
        or None,
    )


def validate_quantities(assertion: dict, packet_context: dict) -> dict:
    """Verify every literal quantity in a structured account/calculation assertion."""
    statement = str(assertion.get("statement") or "")
    tokens = list(QUANTITY_RE.finditer(statement))
    bindings = assertion.get("quantity_bindings") or []
    catalog = {
        item.get("measurement_ref"): item
        for item in (packet_context.get("quantity_measurements") or [])
        if isinstance(item, dict)
    }
    errors: list[str] = []
    verified: list[dict] = []
    covered: set[int] = set()
    dimensions = (
        "unit",
        "basis",
        "subject_ref",
        "snapshot_ref",
        "as_of",
        "period_start",
        "period_end",
    )
    for binding in bindings:
        if not isinstance(binding, dict):
            errors.append("invalid_binding")
            continue
        ref = binding.get("measurement_ref")
        source = catalog.get(ref)
        if source is None:
            errors.append("unknown_measurement")
            continue
        quote = str(binding.get("quote") or "").strip()
        matches = [
            i for i, token in enumerate(tokens) if token.group().strip() == quote
        ]
        if not matches:
            errors.append("quote_not_a_complete_quantity_in_statement")
            continue
        number, explicit_unit = parse_quantity(quote)
        expected = finite_decimal(source.get("value"))
        problems = []
        if (
            number is None
            or expected is None
            or not _matches_measurement_display(quote, source)
            or ("value" in binding and finite_decimal(binding["value"]) != expected)
        ):
            problems.append("value_mismatch")
        if explicit_unit and explicit_unit != source.get("unit"):
            problems.append("quoted_unit_mismatch")
        if any(key in binding for key in (*dimensions, "value")):
            for key in dimensions:
                if key not in binding or binding[key] != source.get(key):
                    problems.append(f"{key}_mismatch")
        if source.get("status") != "complete":
            problems.append(f"measurement_{source.get('status', 'unverified')}")
        if problems:
            errors.extend(problems)
            continue
        occurrence = binding.get("occurrence")
        if (
            isinstance(occurrence, bool)
            or not isinstance(occurrence, int)
            or not 0 <= occurrence < len(matches)
        ):
            errors.append("invalid_quantity_occurrence")
            continue
        covered.add(matches[occurrence])
        verified.append(
            {
                **source,
                "quote": quote,
                "display_value": str(number),
                "display_rounding": "half_up" if number != expected else "exact",
            }
        )
    if tokens and len(covered) != len(tokens):
        errors.append("unbound_quantity")
    if not bindings:
        errors.append("missing_quantity_bindings")
    return {
        "status": "verified" if not errors else "unverified",
        "verified": not errors,
        "issues": sorted(set(errors)),
        "measurements": verified,
    }


def _matches_measurement_display(quote: str, source: dict) -> bool:
    number, unit = parse_quantity(quote)
    expected = finite_decimal(source.get("value"))
    if number is None or expected is None or (unit and unit != source.get("unit")):
        return False
    if number == expected:
        return True
    match = QUANTITY_RE.fullmatch(quote.strip())
    try:
        mantissa = Decimal(match["number"].replace(",", ""))
        exponent = mantissa.as_tuple().exponent + SCALES.get(
            (match["scale"] or "").lower(), 0
        )
        quantum = Decimal(1).scaleb(exponent)
        return number == expected.quantize(quantum, rounding=ROUND_HALF_UP)
    except (DecimalException, ValueError, OverflowError):
        return False


async def portfolio_measurements(
    session, holdings: list[dict], cash, performance=None
) -> list[dict]:
    """Adapt existing ledger/risk/attribution receipts, never cached prose, to quantities."""
    from investos.schemas.portfolio_risk import RiskWatchPolicy
    from investos.services.portfolio_risk import PortfolioRiskService, evaluate_packet

    observed = datetime.now(UTC).isoformat()
    ledger = sorted(holdings, key=lambda item: item["security_id"])
    ledger_ref = hashlib.sha256(
        json.dumps(
            {
                "holdings": ledger,
                "cash_id": str(cash.id) if cash else None,
                "cash_balance": str(cash.balance_after) if cash else None,
            },
            sort_keys=True,
            default=str,
        ).encode()
    ).hexdigest()
    output = [
        measurement(
            value=item["quantity"],
            unit=(
                "shares"
                if item.get("instrument_type") in {"common_stock", "adr", "etf"}
                else "instrument_units"
            ),
            basis="recorded_ledger_quantity",
            subject_ref=f"security:{item['security_id']}",
            snapshot_ref=ledger_ref,
            as_of=observed,
            source_ref=f"ledger:{ledger_ref}",
        )
        for item in ledger
    ]
    if cash is not None:
        output.append(
            measurement(
                value=cash.balance_after,
                unit="USD",
                basis="reconstructed_cash_not_broker_buying_power",
                subject_ref="portfolio",
                snapshot_ref=ledger_ref,
                as_of=observed,
                source_ref=f"cash_entry:{cash.id}",
                notes=["Ledger balance, not broker-confirmed purchasing capacity."],
            )
        )
    row = await PortfolioRiskService(session).latest()
    if row is not None:
        packet = (
            row.shock_parameters_json
            if isinstance(row.shock_parameters_json, dict)
            else {}
        )
        recorded = packet.get("positions", [])

        def identity(items):
            return sorted(
                (
                    str(item.get("security_id")),
                    (
                        str(number.normalize())
                        if (number := finite_decimal(item.get("quantity"))) is not None
                        else None
                    ),
                    str(item.get("direction")),
                )
                for item in items
            )

        same_book = identity(ledger) == identity(recorded)
        try:
            replay = evaluate_packet(
                {**packet, "cutoff": observed},
                max_age_hours=RiskWatchPolicy.model_fields["max_age_hours"].default,
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            replay = {
                "issues": [
                    "The recorded risk capture could not be replayed for quantity verification."
                ]
            }
        complete_mark = replay.get("valuation_complete") is True
        status = (
            "complete"
            if complete_mark and same_book
            else "book_changed" if not same_book else "partial_or_stale"
        )
        capture_ref = f"risk_capture:{row.id}:{ledger_ref}"
        kwargs = dict(
            snapshot_ref=capture_ref,
            as_of=packet.get("cutoff"),
            period_end=replay.get("latest_session_date"),
            status=status,
            source_ref=f"risk_capture:{row.id}",
            notes=replay.get("issues", []),
        )
        output.append(
            measurement(
                value=replay.get("covered_value"),
                unit="USD",
                basis="captured_close_holdings_value_excluding_cash",
                subject_ref="portfolio",
                **kwargs,
            )
        )
        for item in replay.get("positions", []):
            output.append(
                measurement(
                    value=item.get("weight_pct"),
                    unit="percent",
                    basis="position_close_mark_divided_by_captured_holdings_mark",
                    subject_ref=f"security:{item['security_id']}",
                    **kwargs,
                )
            )
    if performance is not None:
        p = (
            performance.model_dump(mode="json")
            if hasattr(performance, "model_dump")
            else performance
        )
        complete = (
            p.get("total_positions", 0) > 0
            and p.get("covered_positions") == p.get("total_positions")
            and not p.get("unavailable_tickers")
            and all(
                item.get("data_status", "complete") == "complete"
                for item in p.get("items", [])
            )
        )
        snapshot = hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()
        for key, unit, basis in [
            ("gain", "USD", "dated_cash_flow_adjusted_gain"),
            ("return_pct", "percent", "dated_modified_dietz_return"),
            ("benchmark_return_pct", "percent", "dated_benchmark_return"),
            (
                "active_return_pct",
                "percentage_points",
                "dated_portfolio_minus_benchmark_return",
            ),
            ("net_flow", "USD", "dated_net_external_flow"),
        ]:
            output.append(
                measurement(
                    value=p.get(key),
                    unit=unit,
                    basis=basis,
                    subject_ref=(
                        f"benchmark:{p.get('benchmark_ticker')}"
                        if key == "benchmark_return_pct"
                        else "portfolio"
                    ),
                    snapshot_ref=snapshot,
                    as_of=p.get("as_of"),
                    period_start=p.get("period_start"),
                    period_end=p.get("as_of"),
                    status="complete" if complete else "partial",
                    source_ref=f"attribution:{snapshot}",
                    notes=[str(p.get("method") or "Attribution method not recorded.")],
                )
            )
    return output


def ledger_holdings(rows) -> list[dict]:
    return [
        {
            "security_id": str(row[1].id),
            "quantity": str(row[0].quantity),
            "direction": row[0].direction,
            "instrument_type": row[1].instrument_type,
        }
        for row in rows
        if row[0].list_type == "holding" and row[0].quantity != 0
    ]


def financial_quotes(text: str) -> set[str]:
    return {
        token.group().strip()
        for token in QUANTITY_RE.finditer(text)
        if token["currency"] or token["unit"] in {"%", "percent", "percentage points"}
    }


def statement_measurements(packet_context: dict | None) -> list[dict]:
    """The subject's reported statements as measurements an answer may quote.

    Each figure is the filer's own SEC value (margins are computed from them),
    so quoting one at any rounding is supported; a different figure is not.
    """
    portfolio = (packet_context or {}).get("portfolio_context") or {}
    subject_ref = str((packet_context or {}).get("subject_id") or "")
    found = []
    for line in portfolio.get("subject_reported_financials") or []:
        unit = (
            "percent"
            if line.get("unit") == "percent of revenue"
            else str(line.get("unit") or "USD").split()[0]
        )
        for bucket in ("quarters", "years", "balances"):
            for cell in line.get(bucket) or []:
                found.append(
                    measurement(
                        value=cell.get("value"),
                        unit=unit,
                        basis="sec_reported_statement",
                        subject_ref=subject_ref or "subject",
                        snapshot_ref="sec_xbrl",
                        as_of=cell.get("period_end"),
                        period_end=cell.get("period_end"),
                        source_ref=str(line.get("line") or ""),
                    )
                )
    return found


# How writers name each reported line. A figure is bound to a line only when
# its clause names that line, or, when the clause names none, the nearest line
# named before it in the sentence. Matched on value alone, "AI revenue $16.7B"
# once passed as operating cash flow and "54% QoQ" as operating margin
# (2026-11-29).
LINE_TERMS = {
    label: re.compile(pattern, re.IGNORECASE)
    for label, pattern in {
        "Revenue": r"\brevenues?\b|\bsales\b|\btop[- ]line\b",
        "Gross profit": r"\bgross profit\b",
        "Operating income": (
            r"\boperating (?:income|profit|loss)\b|\bincome from operations\b|\bebit\b"
        ),
        "Net income": (
            r"\bnet (?:income|loss|profit|earnings)\b"
            r"|(?<!gross )(?<!operating )\bprofits?\b(?! margin)"
            r"|\bloss(?:es)?\b|\bearnings\b(?! per)"
        ),
        "Diluted EPS": r"\beps\b|\bearnings per share\b|\bper share\b",
        "Operating cash flow": (
            r"\boperating cash\b|\bcash (?:flow )?from operations\b"
            r"|\bcash provided by operating\b"
        ),
        "Capital expenditure": r"\bcapital expenditures?\b|\bcapex\b|\bcapital spending\b",
        "Research and development": r"\bresearch and development\b|\br&d\b",
        "Cash and equivalents": r"\bcash\b(?! flow)",
        "Long-term debt": r"\bdebt\b|\bborrowings\b",
        "Gross margin": r"\bgross margins?\b",
        "Operating margin": r"\boperating margins?\b",
        "Net margin": r"\bnet margins?\b|\bprofit margins?\b",
        "margin": r"\bmargins?\b",
    }.items()
}
MARGINS_BY_QUALIFIER = {
    "Gross margin": re.compile(r"\bgross\b"),
    "Operating margin": re.compile(r"\boperating\b"),
    "Net margin": re.compile(r"\bnet\b|\bprofit\b"),
}
# A figure right after a comparison sign is a stated condition ("if revenue
# grows >8%"), not a reported amount, so it needs no source.
_CONDITION_SIGN = re.compile(r"[<>≤≥]\s*[~≈]?\s*$")
_SENTENCE_BREAK = (
    r"[;\n|]|(?<!\bvs)(?<!\bapprox)(?<!\bInc)(?<!\bNo)(?<![A-Z])\.(?=\s|$)"
)
_CLAUSE_BREAK = re.compile(r"(?<!\d),|,(?!\d)|[:()\[\]]|" + _SENTENCE_BREAK)
_PHRASE_BREAK = re.compile(_SENTENCE_BREAK)
_FILLER = frozenset(
    "the and for with from that this was were are has have had its into than "
    "about approximately around nearly roughly some over under while which "
    "also per year years quarter quarters reported reports total vs versus "
    "yoy qoq ttm ltm value".split()
)
_SHORT_FILLER = frozenset(
    "of to in on at is an as by or if it be we up vs no so do us ai".split()
)


def _clauses(text: str, start: int, end: int) -> tuple[str, str]:
    """The figure's clause, and the sentence text that leads up to the figure."""
    before = max(
        (m.start() for m in _CLAUSE_BREAK.finditer(text, 0, start)), default=-1
    )
    after = next((m.start() for m in _CLAUSE_BREAK.finditer(text, end)), len(text))
    sentence = max(
        (m.start() for m in _PHRASE_BREAK.finditer(text, 0, start)), default=-1
    )
    return text[before + 1 : after].lower(), text[sentence + 1 : start].lower()


def _words(text: str) -> set[str]:
    """Meaning words as five-letter stems, so "contributed" meets "contribution".

    Two-letter words count (tickers such as "MU"), except common function words.
    """
    return {
        word[:5]
        for word in re.findall(r"[a-z][a-z&'-]+", text.lower())
        if word not in _FILLER and word not in _SHORT_FILLER
    }


def _meaning(clause: str, lead: str) -> set[str]:
    """Words saying what a figure measures: its clause and what just precedes it."""
    return _words(clause) | _words(lead[-60:])


def lines_named(clause: str, lead: str) -> set[str]:
    """The reported lines a figure refers to."""
    labels = {label for label, terms in LINE_TERMS.items() if terms.search(clause)}
    if not labels:
        nearest = -1
        for label, terms in LINE_TERMS.items():
            for match in terms.finditer(lead):
                if match.end() > nearest:
                    nearest, labels = match.end(), {label}
                elif match.end() == nearest:
                    labels.add(label)
    if "margin" in labels:
        labels.discard("margin")
        if not labels & set(MARGINS_BY_QUALIFIER):
            qualified = {
                label
                for label, qualifier in MARGINS_BY_QUALIFIER.items()
                if qualifier.search(clause)
            }
            labels |= qualified or set(MARGINS_BY_QUALIFIER)
    return labels


def _merge(figures) -> list[dict]:
    found: dict[tuple, dict] = {}
    for figure in figures:
        entry = found.setdefault(
            (figure["value"], figure["unit"]),
            {"value": figure["value"], "unit": figure["unit"], "words": set()},
        )
        entry["words"] |= set(figure["words"])
    return [{**entry, "words": sorted(entry["words"])} for entry in found.values()]


def _text_figures(text: str) -> list[dict]:
    figures = []
    for token in QUANTITY_RE.finditer(text):
        quote = token.group().strip()
        number, unit = parse_quantity(quote)
        if number is None or not financial_quotes(quote):
            continue
        clause, lead = _clauses(text, token.start(), token.end())
        figures.append(
            {"value": str(number), "unit": unit, "words": _meaning(clause, lead)}
        )
    return figures


_PERCENT_FIELD = re.compile(
    r"pct|percent|weight|margin|growth|return|change|rate|ratio|yield", re.I
)
_MONEY_FIELD = re.compile(
    r"price|value|amount|cost|target|usd|cap|revenue|income|cash|debt|close|open"
    r"|high|low|level|gain|flow|buying_power|equity|sales|profit|eps",
    re.I,
)


def _field_unit(field: str, record_unit: str) -> str | None:
    if _PERCENT_FIELD.search(field):
        return "percent"
    if record_unit.upper() in {"USD", "EUR", "GBP", "KRW"}:
        return record_unit.upper()
    if record_unit.lower() in {"percent", "%", "percent of revenue"}:
        return "percent"
    return "USD" if _MONEY_FIELD.search(field) else None


def packet_figures(shown: object) -> list[dict]:
    """Every amount and percentage in the packet shown to the model, with its meaning.

    `shown` is the compacted packet the prompt carries. A text figure keeps the
    words of its clause; a structured number keeps its field name and the short
    texts of its record, which say what it measures.
    """
    figures: list[dict] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            short = [v for v in node.values() if isinstance(v, str) and len(v) < 160]
            record = " ".join(short)
            if record:
                figures.extend(_text_figures(record))
            record_unit = str(node.get("unit") or node.get("currency") or "")
            for field, value in node.items():
                if isinstance(value, bool):
                    continue
                if isinstance(value, (int, float)):
                    unit = _field_unit(str(field), record_unit)
                    number = finite_decimal(value)
                    if unit and number is not None:
                        words = _words(f"{str(field).replace('_', ' ')} {record}")
                        figures.append(
                            {"value": str(number), "unit": unit, "words": words}
                        )
                elif not (isinstance(value, str) and len(value) < 160):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            figures.extend(_text_figures(node))

    walk(shown)
    return _merge(figures)


def shown_figures(packet_context: dict | None) -> list[dict]:
    """The figures in the packet exactly as the prompt shows it to the model."""
    return packet_figures(compact_packet_context(packet_context or {}))


def _figure_supported(
    quote: str,
    clauses: tuple[str, str],
    supported: set,
    measurements: list[dict],
    sources: list[dict],
) -> bool:
    if parse_quantity(quote) in supported:
        return True
    clause, lead = clauses
    named = None
    for item in measurements:
        if not _matches_measurement_display(quote, item):
            continue
        if item.get("basis") != "sec_reported_statement":
            return True
        if named is None:
            named = lines_named(clause, lead)
        # A growth line binds where its base line is named ("revenue +175% YoY").
        label = str(item.get("source_ref") or "").removesuffix(" growth")
        if label in named:
            return True
    words = _meaning(clause, lead)
    return any(
        _matches_measurement_display(quote, figure)
        and words.intersection(figure.get("words") or ())
        for figure in sources
    )


def audit_numeric_narrative(
    texts: list[str],
    assertions: list[dict],
    measurements: list[dict] | None = None,
    sources: list[dict] | None = None,
) -> dict:
    """Every amount in the answer must come from something Prophet holds, meaning the same.

    Support is a corroborated assertion, a deterministic measurement (a filed
    statement line only when the clause names that line), or a figure in the
    packet the model was shown whose meaning shares a word with the answer's
    clause.
    Independence is judged separately, by corroboration.
    """
    supported = set()
    measurements = list(measurements or [])
    sources = list(sources or [])
    for assertion in assertions:
        if (
            assertion.get("status") == "corroborated"
            and assertion.get("evidence_basis") == "retrieved_source"
        ):
            supported.update(
                parse_quantity(quote)
                for quote in financial_quotes(str(assertion.get("statement") or ""))
            )
        check = assertion.get("quantity_verification") or {}
        if check.get("verified"):
            measurements.extend(check.get("measurements", []))
    unbound = set()
    for text in texts:
        for token in QUANTITY_RE.finditer(text):
            quote = token.group().strip()
            if not financial_quotes(quote) or _CONDITION_SIGN.search(
                text[: token.start()]
            ):
                continue
            clauses = _clauses(text, token.start(), token.end())
            if not _figure_supported(quote, clauses, supported, measurements, sources):
                unbound.add(quote)
    return {
        "status": "verified" if not unbound else "unverified",
        "verified": not unbound,
        "unbound_financial_quantities": sorted(unbound),
    }


def qualify_numeric_message(message: str, result: dict) -> str:
    grounding = result.get("quantity_grounding") or {}
    if grounding.get("verified") is not False or not financial_quotes(message):
        return message
    # Name the figures, so the rest of the answer is not cast in doubt.
    unbound = [
        quote
        for quote in grounding.get("unbound_financial_quantities") or []
        if quote in message
    ]
    if unbound:
        shown = ", ".join(unbound[:6]) + (
            f" and {len(unbound) - 6} more" if len(unbound) > 6 else ""
        )
        return (
            f"**Check these figures:** {shown}. Prophet could not find them, "
            "meaning the same thing, in the filings, sources or account data this "
            "answer used; they may be the model's own arithmetic.\n\n" + message
        )
    return (
        "**Numerical claims need verification.** The generated amounts or percentages below are not fully supported by the supplied measurements; they were not accepted as verified guidance.\n\n"
        + message
    )
