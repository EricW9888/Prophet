"""Each company's reported financial statements, from SEC structured data.

A question about a company needs its own numbers: revenue, margins, cash
flow, cash and debt, quarter by quarter. Before this, Prophet had none of
them unless a research pass happened to quote a figure, and a fund's filing
about swaps on a stock could stand in for the company's results.

The figures are the filer's own XBRL facts as SEC publishes them in its
company facts API (free, the same host as the business map). Nothing is
inferred by a model. A quarter the filer reported only as part of a
cumulative period (six or nine months, or the full year for the fourth
quarter) is computed by subtraction and marked as derived. Amounts are in
the filer's reporting currency: US dollars when it tags them, otherwise the
currency most of its line items use (a foreign filer's 20-F), as on the
business map. Nothing is converted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.models.entity import Security
from investos.models.fundamental import FundamentalMetric
from investos.services.business_map import BusinessMapService, Fetch

COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SOURCE_KIND = "sec_xbrl"
RECHECK_AFTER = timedelta(days=7)
# Raise when parsing changes, so every company is read again on the next run.
PARSER_VERSION = 2
QUARTERS_KEPT = 8
YEARS_KEPT = 4
REPORT_FORMS = {"10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A", "20-F/A", "40-F/A"}


@dataclass(frozen=True)
class Line:
    key: str
    label: str
    family: str
    kind: str  # "duration" (a flow over a period) or "instant" (a balance)
    unit: str
    concepts: tuple[str, ...]
    additive: bool = True


LINES = (
    Line(
        "revenue",
        "Revenue",
        "revenue",
        "duration",
        "USD",
        (
            "us-gaap:Revenues",
            "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
            "us-gaap:RevenueFromContractWithCustomerIncludingAssessedTax",
            "us-gaap:SalesRevenueNet",
            "ifrs-full:Revenue",
        ),
    ),
    Line(
        "gross_profit",
        "Gross profit",
        "margins",
        "duration",
        "USD",
        ("us-gaap:GrossProfit", "ifrs-full:GrossProfit"),
    ),
    Line(
        "operating_income",
        "Operating income",
        "profitability",
        "duration",
        "USD",
        ("us-gaap:OperatingIncomeLoss", "ifrs-full:ProfitLossFromOperatingActivities"),
    ),
    Line(
        "net_income",
        "Net income",
        "profitability",
        "duration",
        "USD",
        (
            "us-gaap:NetIncomeLoss",
            "ifrs-full:ProfitLossAttributableToOwnersOfParent",
            "ifrs-full:ProfitLoss",
        ),
    ),
    Line(
        "eps_diluted",
        "Diluted EPS",
        "profitability",
        "duration",
        "USD/shares",
        ("us-gaap:EarningsPerShareDiluted", "ifrs-full:DilutedEarningsLossPerShare"),
        additive=False,
    ),
    Line(
        "operating_cash_flow",
        "Operating cash flow",
        "cash_flow",
        "duration",
        "USD",
        (
            "us-gaap:NetCashProvidedByUsedInOperatingActivities",
            "ifrs-full:CashFlowsFromUsedInOperatingActivities",
        ),
    ),
    Line(
        "capital_expenditure",
        "Capital expenditure",
        "capital_intensity",
        "duration",
        "USD",
        (
            "us-gaap:PaymentsToAcquirePropertyPlantAndEquipment",
            "ifrs-full:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
        ),
    ),
    Line(
        "research_and_development",
        "Research and development",
        "opex",
        "duration",
        "USD",
        (
            "us-gaap:ResearchAndDevelopmentExpense",
            "ifrs-full:ResearchAndDevelopmentExpense",
        ),
    ),
    Line(
        "cash",
        "Cash and equivalents",
        "liquidity",
        "instant",
        "USD",
        (
            "us-gaap:CashAndCashEquivalentsAtCarryingValue",
            "ifrs-full:CashAndCashEquivalents",
        ),
    ),
    Line(
        "long_term_debt",
        "Long-term debt",
        "balance_sheet",
        "instant",
        "USD",
        (
            "us-gaap:LongTermDebtNoncurrent",
            "us-gaap:LongTermDebt",
            "ifrs-full:NoncurrentPortionOfNoncurrentBorrowings",
        ),
    ),
)


@dataclass(frozen=True)
class Figure:
    line: Line
    concept: str
    start: date | None
    end: date
    value: float
    form: str
    filed: date
    accession: str
    derived: bool = False
    currency: str = "USD"

    @property
    def days(self) -> int:
        return (self.end - self.start).days if self.start else 0

    @property
    def period(self) -> str:
        if self.line.kind == "instant":
            return "instant"
        return "quarter" if 80 <= self.days <= 100 else "year"


def _facts(payload: dict, concept: str, unit: str) -> list[dict]:
    taxonomy, name = concept.split(":", 1)
    units = (((payload.get("facts") or {}).get(taxonomy) or {}).get(name) or {}).get(
        "units"
    ) or {}
    return [row for row in units.get(unit) or [] if row.get("form") in REPORT_FORMS]


def _latest_filed(rows: list[dict]) -> dict[tuple[str | None, str], dict]:
    """One value per period: the most recently filed, so restatements win."""
    chosen: dict[tuple[str | None, str], dict] = {}
    for row in rows:
        key = (row.get("start"), row["end"])
        if key not in chosen or row.get("filed", "") > chosen[key].get("filed", ""):
            chosen[key] = row
    return chosen


def _figure(line: Line, concept: str, row: dict, **extra) -> Figure:
    return Figure(
        line=line,
        concept=concept,
        start=date.fromisoformat(row["start"]) if row.get("start") else None,
        end=date.fromisoformat(row["end"]),
        value=float(row["val"]),
        form=str(row.get("form") or ""),
        filed=date.fromisoformat(row["filed"]),
        accession=str(row.get("accn") or ""),
        **extra,
    )


def reporting_currency(payload: dict) -> str | None:
    """US dollars when revenue is tagged in them, else the most used currency."""
    counts: dict[str, int] = {}
    for line in LINES:
        if line.unit != "USD":
            continue
        for concept in line.concepts:
            taxonomy, name = concept.split(":", 1)
            units = (
                ((payload.get("facts") or {}).get(taxonomy) or {}).get(name) or {}
            ).get("units") or {}
            for unit, rows in units.items():
                if len(unit) == 3 and unit.isalpha() and unit.isupper():
                    counts[unit] = counts.get(unit, 0) + len(rows)
    if not counts:
        return None
    revenue = LINES[0]
    if any(_facts(payload, concept, "USD") for concept in revenue.concepts):
        return "USD"
    return max(counts, key=counts.__getitem__)


def line_figures(payload: dict, line: Line, currency: str = "USD") -> list[Figure]:
    """Recent quarters and years (or balances) for one line item.

    Filers change concepts over time, so the concept with the most recent
    period is used for the whole line.
    """
    unit = line.unit.replace("USD", currency)
    best: tuple[str, str, dict] | None = None
    for concept in line.concepts:
        periods = _latest_filed(_facts(payload, concept, unit))
        if not periods:
            continue
        latest = max(row["end"] for row in periods.values())
        if best is None or latest > best[0]:
            best = (latest, concept, periods)
    if best is None:
        return []
    _, concept, periods = best
    if line.kind == "instant":
        rows = sorted(
            (row for (start, _), row in periods.items() if start is None),
            key=lambda row: row["end"],
            reverse=True,
        )[:QUARTERS_KEPT]
        return [_figure(line, concept, row, currency=currency) for row in rows]

    figures = [
        _figure(line, concept, row, currency=currency)
        for (start, _), row in periods.items()
        if start is not None
    ]
    quarters = {f.end: f for f in figures if f.period == "quarter"}
    years = {f.end: f for f in figures if 350 <= f.days <= 380}
    if line.additive:
        # A quarter reported only inside a cumulative period: the difference
        # between consecutive cumulative figures that share a start date.
        by_start: dict[date, list[Figure]] = {}
        for figure in figures:
            if figure.start is not None and 80 <= figure.days <= 380:
                by_start.setdefault(figure.start, []).append(figure)
        for run in by_start.values():
            run.sort(key=lambda figure: figure.end)
            for earlier, later in zip(run, run[1:]):
                gap = (later.end - earlier.end).days
                if 80 <= gap <= 100 and later.end not in quarters:
                    quarters[later.end] = Figure(
                        line=line,
                        concept=concept,
                        start=earlier.end + timedelta(days=1),
                        end=later.end,
                        value=later.value - earlier.value,
                        form=later.form,
                        filed=later.filed,
                        accession=later.accession,
                        derived=True,
                        currency=currency,
                    )
    kept_quarters = sorted(quarters.values(), key=lambda f: f.end, reverse=True)
    kept_years = sorted(years.values(), key=lambda f: f.end, reverse=True)
    return kept_quarters[:QUARTERS_KEPT] + kept_years[:YEARS_KEPT]


def reported_figures(payload: dict) -> list[Figure]:
    currency = reporting_currency(payload)
    if currency is None:
        return []
    return [
        figure for line in LINES for figure in line_figures(payload, line, currency)
    ]


def period_label(figure: Figure) -> str:
    if figure.period == "instant":
        return f"as of {figure.end.isoformat()}"
    months = "3 months" if figure.period == "quarter" else "12 months"
    return f"{months} to {figure.end.isoformat()}"


def _vintage_key(meta: dict) -> tuple:
    """One filed figure: its line, period, filing and whether it was derived."""
    return (
        meta.get("line"),
        meta.get("start"),
        meta.get("end"),
        meta.get("accession"),
        bool(meta.get("derived")),
    )


def _figure_key(figure: Figure) -> tuple:
    return (
        figure.line.key,
        figure.start.isoformat() if figure.start else None,
        figure.end.isoformat(),
        figure.accession,
        figure.derived,
    )


class SecFinancialsService:
    def __init__(self, session: AsyncSession, fetch: Fetch | None = None):
        self.session = session
        self.sec = BusinessMapService(session, fetch=fetch)

    async def refresh_entity(
        self, entity_id: UUID, ticker: str, ciks: dict[str, int]
    ) -> str:
        cik = ciks.get(ticker.upper())
        if cik is None:
            return "no_sec_filer"
        payload = json.loads(await self.sec._get(COMPANYFACTS_URL.format(cik=cik)))
        figures = reported_figures(payload)
        if not figures:
            return "no_reported_financials"
        security = await self.session.scalar(
            select(Security).where(Security.entity_id == entity_id).limit(1)
        )
        # Every filed version is kept. A figure a later filing restates, or one
        # no longer reported, is retired rather than deleted, so what Prophet
        # held on an earlier date stays reconstructable (accession and filing
        # date included). The packet's table reads only current rows.
        held = {
            _vintage_key(row.metadata_json or {}): row
            for row in (
                await self.session.scalars(
                    select(FundamentalMetric).where(
                        FundamentalMetric.entity_id == entity_id,
                        FundamentalMetric.source_kind == SOURCE_KIND,
                        FundamentalMetric.is_deprecated.is_(False),
                    )
                )
            ).all()
        }
        current = set()
        for figure in figures:
            key = _figure_key(figure)
            current.add(key)
            if key in held:
                continue
            filed = datetime.combine(figure.filed, datetime.min.time(), tzinfo=UTC)
            self.session.add(
                FundamentalMetric(
                    subject_type="entity",
                    subject_id=entity_id,
                    entity_id=entity_id,
                    security_id=security.id if security else None,
                    ticker=ticker.upper(),
                    metric_name=figure.line.label,
                    metric_family=figure.line.family,
                    numeric_value=figure.value,
                    unit=(
                        f"{figure.currency} per share"
                        if figure.line.unit == "USD/shares"
                        else figure.currency
                    ),
                    currency=figure.currency,
                    period_label=period_label(figure),
                    as_of=datetime.combine(figure.end, datetime.min.time(), tzinfo=UTC),
                    public_time=filed,
                    ingest_time=datetime.now(UTC),
                    confidence=0.95,
                    source_kind=SOURCE_KIND,
                    freshness_status="current",
                    metadata_json={
                        "line": figure.line.key,
                        "concept": figure.concept,
                        "period": figure.period,
                        "start": figure.start.isoformat() if figure.start else None,
                        "end": figure.end.isoformat(),
                        "form": figure.form,
                        "filed": figure.filed.isoformat(),
                        "accession": figure.accession,
                        "derived": figure.derived,
                        "cik": cik,
                    },
                )
            )
        for key, row in held.items():
            if key not in current:
                row.is_deprecated = True
                row.deprecated_reason = (
                    "Superseded by a later SEC filing for the same period, "
                    "or no longer reported."
                )
        await self.session.commit()
        return "recorded"

    async def refresh(self, *, limit: int = 12) -> dict[str, int]:
        """Read up to ``limit`` companies not read within the last week."""
        checks = self.sec._read_state("sec_financials_checks.json")
        now = datetime.now(UTC)
        due = [
            filer
            for filer in await self.sec.candidates()
            if not checks.get(str(filer.entity_id))
            or checks[str(filer.entity_id)].get("parser") != PARSER_VERSION
            or now - datetime.fromisoformat(checks[str(filer.entity_id)]["checked_at"])
            >= RECHECK_AFTER
        ]
        # Never-read companies first; holdings stay first within each group.
        due.sort(key=lambda filer: str(filer.entity_id) in checks)
        due = due[:limit]
        outcomes: dict[str, int] = {}
        if not due:
            return outcomes
        ciks = await self.sec.ticker_ciks()
        for filer in due:
            try:
                outcome = await self.refresh_entity(filer.entity_id, filer.ticker, ciks)
            except Exception:
                await self.session.rollback()
                outcome = "fetch_failed"
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            if outcome != "fetch_failed":
                checks[str(filer.entity_id)] = {
                    "checked_at": now.isoformat(),
                    "outcome": outcome,
                    "parser": PARSER_VERSION,
                }
        self.sec._write_state("sec_financials_checks.json", checks)
        return outcomes


async def reported_financials(
    session: AsyncSession, entity_id: Any
) -> list[dict[str, Any]]:
    """The packet's table: each line item with its recent quarters and years."""
    rows = (
        await session.scalars(
            select(FundamentalMetric).where(
                FundamentalMetric.entity_id == entity_id,
                FundamentalMetric.source_kind == SOURCE_KIND,
                FundamentalMetric.is_deprecated.is_(False),
            )
        )
    ).all()
    table: dict[str, dict[str, Any]] = {}
    for line in LINES:
        table[line.label] = {
            "line": line.label,
            "unit": "USD per share" if line.unit == "USD/shares" else "USD",
            "quarters": [],
            "years": [],
            "balances": [],
        }
    for row in rows:
        meta = row.metadata_json or {}
        entry = table.get(row.metric_name)
        if entry is None:
            continue
        cell = {
            "period_end": meta.get("end"),
            "value": (
                float(row.numeric_value) if row.numeric_value is not None else None
            ),
            "form": meta.get("form"),
            "filed": meta.get("filed"),
        }
        if meta.get("derived"):
            cell["derived"] = True
        currency = row.currency or "USD"
        entry["unit"] = (
            f"{currency} per share" if entry["unit"].endswith("per share") else currency
        )
        bucket = {"quarter": "quarters", "year": "years", "instant": "balances"}.get(
            meta.get("period"), "years"
        )
        entry[bucket].append(cell)
    table.update(margin_lines(table))
    table.update(growth_lines(table))
    output = []
    for entry in table.values():
        for key in ("quarters", "years", "balances"):
            entry[key].sort(key=lambda cell: cell["period_end"] or "", reverse=True)
            if not entry[key]:
                del entry[key]
        if len(entry) > 2:
            output.append(entry)
    return output


# Margins are computed here, exactly, from the same filed figures. Left to the
# model, a dollar amount was once reported as a margin (2026-11-28).
MARGINS = (
    ("Gross margin", "Gross profit"),
    ("Operating margin", "Operating income"),
    ("Net margin", "Net income"),
)


def margin_lines(table: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    revenue = table.get("Revenue") or {}
    lines: dict[str, dict[str, Any]] = {}
    for label, numerator in MARGINS:
        source = table.get(numerator) or {}
        entry: dict[str, Any] = {
            "line": label,
            "unit": "percent of revenue",
            "quarters": [],
            "years": [],
            "balances": [],
        }
        for bucket in ("quarters", "years"):
            sales = {
                cell["period_end"]: cell["value"]
                for cell in revenue.get(bucket) or []
                if cell.get("value")
            }
            for cell in source.get(bucket) or []:
                total = sales.get(cell["period_end"])
                if total and cell.get("value") is not None:
                    margin = {
                        "period_end": cell["period_end"],
                        "value": round(cell["value"] / total * 100, 1),
                    }
                    if cell.get("derived"):
                        margin["derived"] = True
                    entry[bucket].append(margin)
        lines[label] = entry
    return lines


# Year-over-year growth, computed here from the same filed figures. Left to
# the model, growth rates were its own arithmetic and could not be checked
# against anything Prophet holds (2026-11-29).
GROWTH = ("Revenue", "Operating income", "Net income", "Diluted EPS")
GROWTH_UNIT = "percent change from a year earlier"


def _year_earlier(period_end: str, cells: dict[str, float]) -> float | None:
    """The value for the period that ended about a year before this one."""
    end = date.fromisoformat(period_end)
    for other, value in cells.items():
        if abs((end - date.fromisoformat(other)).days - 365) <= 10:
            return value
    return None


def growth_lines(table: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each quarter against the same quarter a year earlier; each year against the last.

    Growth from zero or from a loss has no meaningful percentage, so it is left
    out rather than shown as a misleading number.
    """
    lines: dict[str, dict[str, Any]] = {}
    for base in GROWTH:
        source = table.get(base) or {}
        entry: dict[str, Any] = {
            "line": f"{base} growth",
            "unit": GROWTH_UNIT,
            "quarters": [],
            "years": [],
            "balances": [],
        }
        for bucket in ("quarters", "years"):
            cells = {
                cell["period_end"]: cell["value"]
                for cell in source.get(bucket) or []
                if cell.get("period_end") and cell.get("value") is not None
            }
            for cell in source.get(bucket) or []:
                if not cell.get("period_end") or cell.get("value") is None:
                    continue
                prior = _year_earlier(cell["period_end"], cells)
                if prior is None or prior <= 0:
                    continue
                growth = {
                    "period_end": cell["period_end"],
                    "value": round((cell["value"] / prior - 1) * 100, 1),
                }
                if cell.get("derived"):
                    growth["derived"] = True
                entry[bucket].append(growth)
        lines[entry["line"]] = entry
    return lines
