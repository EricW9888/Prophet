from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from investos.core.dates import parse_explicit_calendar_datetime

YEAR_RE = re.compile(r"\b(20\d{2})\b")
FORECAST_RE = re.compile(
    r"\b(will|would|could|expect(?:s|ed)?|forecast(?:s|ed)?|project(?:s|ed)?|target(?:s|ed)?|guidance)\b",
    re.IGNORECASE,
)

BREAKING_WINDOW_DAYS = 3
CURRENT_WINDOW_DAYS = 7


@dataclass(frozen=True)
class KnowledgeTemporalContext:
    status: str
    novelty: str
    referenced_years: tuple[int, ...]
    explanation: str


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def knowledge_available_at(
    recorded_at: datetime, *, public_time: datetime | None, ingest_time: datetime | None
) -> datetime:
    """Later extraction cannot make an assertion actionable before it existed."""
    return max(
        value
        for value in (as_utc(recorded_at), as_utc(public_time), as_utc(ingest_time))
        if value is not None
    )


def referenced_years(text: str | None) -> tuple[int, ...]:
    return tuple(sorted({int(value) for value in YEAR_RE.findall(text or "")}))


def is_legacy_synthetic_event_time(
    event_time: datetime | None,
    *,
    public_time: datetime | None,
    ingest_time: datetime | None,
) -> bool:
    """Recognize the former fact/claim fallback that copied source time into event time."""

    event_time = as_utc(event_time)
    if event_time is None:
        return False
    for source_time in (public_time, ingest_time):
        source_time = as_utc(source_time)
        if (
            source_time is not None
            and abs((event_time - source_time).total_seconds()) < 1
        ):
            return True
    return False


def supported_fact_event_time(
    event_time: datetime | None,
    *,
    public_time: datetime | None,
    ingest_time: datetime | None,
    date_evidence: str | None,
) -> datetime | None:
    """Require an explicit calendar day before treating a reported fact as scheduled."""
    event_time = as_utc(event_time)
    if event_time is None:
        return None
    source_times = [as_utc(value) for value in (public_time, ingest_time) if value]
    if not source_times or event_time <= max(source_times):
        return event_time
    day = event_time.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    dated = parse_explicit_calendar_datetime(
        date_evidence,
        reference_time=day,
        earliest=day,
        latest=day + timedelta(days=1) - timedelta(microseconds=1),
    )
    return event_time if dated is not None else None


def infer_expired_forecast_time(
    text: str | None,
    *,
    reference_time: datetime,
) -> datetime | None:
    """Return the end of an explicitly past forecast year, without dating history by guess."""

    if not FORECAST_RE.search(text or ""):
        return None
    years = [year for year in referenced_years(text) if year < reference_time.year]
    if not years:
        return None
    return datetime(max(years), 12, 31, 23, 59, 59, tzinfo=reference_time.tzinfo or UTC)


_QUARTER_WORDS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
_QUARTER_RE = re.compile(
    r"\b(?:Q([1-4])\s*(?:of\s+)?(20\d{2})"
    r"|([1-4])Q\s?(20\d{2})"
    r"|(first|second|third|fourth)\s+quarter\s+(?:of\s+)?(20\d{2}))\b",
    re.IGNORECASE,
)
_HALF_RE = re.compile(
    r"\b(?:H([12])\s*(20\d{2})|(first|second)\s+half\s+(?:of\s+)?(20\d{2}))\b",
    re.IGNORECASE,
)
_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ),
        start=1,
    )
    for name in names
}
_MONTH_RE = re.compile(
    r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.?\s+(20\d{2})\b",
    re.IGNORECASE,
)
# A fiscal period's dates depend on the company's fiscal calendar, which the
# text alone does not give, so it is left unknown rather than guessed.
_FISCAL_RE = re.compile(r"\b(fiscal|FY\s?\d{2,4}|FY)\b", re.IGNORECASE)


def infer_forecast_period_end(
    text: str | None,
    *,
    reference_time: datetime,
) -> datetime | None:
    """The end of the calendar period a forecast names, future or past.

    "Milestone expected in Q3 2027" ends 2027-09-30; "second half of 2026"
    ends 2026-12-31; "will double by 2028" ends 2028-12-31. Fiscal periods and
    statements that are not forecasts return None. With several periods, the
    latest end is the target.
    """

    text = text or ""
    if not FORECAST_RE.search(text) or _FISCAL_RE.search(text):
        return None
    tz = reference_time.tzinfo or UTC
    ends: list[datetime] = []
    covered_years: set[int] = set()
    for match in _QUARTER_RE.finditer(text):
        q1, y1, q2, y2, word, y3 = match.groups()
        quarter = int(q1 or q2) if (q1 or q2) else _QUARTER_WORDS[word.lower()]
        year = int(y1 or y2 or y3)
        covered_years.add(year)
        month = quarter * 3
        last_day = {3: 31, 6: 30, 9: 30, 12: 31}[month]
        ends.append(datetime(year, month, last_day, 23, 59, 59, tzinfo=tz))
    for match in _HALF_RE.finditer(text):
        h1, y1, word, y2 = match.groups()
        half = int(h1) if h1 else (1 if word.lower() == "first" else 2)
        year = int(y1 or y2)
        covered_years.add(year)
        ends.append(
            datetime(year, 6, 30, 23, 59, 59, tzinfo=tz)
            if half == 1
            else datetime(year, 12, 31, 23, 59, 59, tzinfo=tz)
        )
    for match in _MONTH_RE.finditer(text):
        month, year = _MONTHS[match.group(1).lower()], int(match.group(2))
        covered_years.add(year)
        following = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=tz)
        ends.append(following - timedelta(seconds=1))
    for year in referenced_years(text):
        if year not in covered_years:
            ends.append(datetime(year, 12, 31, 23, 59, 59, tzinfo=tz))
    return max(ends) if ends else None


def assess_knowledge_time(
    text: str | None,
    *,
    event_time: datetime | None,
    public_time: datetime | None,
    ingest_time: datetime | None,
    valid_until: datetime | None = None,
    item_type: str = "fact",
    now: datetime | None = None,
) -> KnowledgeTemporalContext:
    """Classify temporal use without treating ingestion as when a claim happened."""

    now = as_utc(now) or datetime.now(UTC)
    event_time = as_utc(event_time)
    public_time = as_utc(public_time)
    ingest_time = as_utc(ingest_time)
    valid_until = as_utc(valid_until)
    reference_time = public_time or ingest_time or now
    years = referenced_years(text)

    expired_target = valid_until is not None and valid_until < now
    if not expired_target and item_type == "claim":
        expired_target = (
            infer_expired_forecast_time(
                text,
                reference_time=reference_time,
            )
            is not None
        )
    if expired_target:
        return KnowledgeTemporalContext(
            status="outcome_due",
            novelty="historical",
            referenced_years=years,
            explanation="The forecast target is in the past; later outcome evidence should now be checked.",
        )

    if event_time is not None and event_time > now:
        return KnowledgeTemporalContext(
            status="scheduled",
            novelty="breaking",
            referenced_years=years,
            explanation="This is a future-dated event or target, not an observed outcome.",
        )

    if event_time is not None:
        age_days = max(0.0, (now - event_time).total_seconds() / 86400)
        source_lag_days = max(
            0.0,
            (reference_time - event_time).total_seconds() / 86400,
        )
        if age_days > CURRENT_WINDOW_DAYS:
            return KnowledgeTemporalContext(
                status="historical",
                novelty="historical",
                referenced_years=years,
                explanation="The underlying event is older than the current-attention window and remains available as historical context.",
            )
        return KnowledgeTemporalContext(
            status="current",
            novelty=(
                "breaking"
                if age_days <= BREAKING_WINDOW_DAYS
                and source_lag_days <= BREAKING_WINDOW_DAYS
                else "confirming"
            ),
            referenced_years=years,
            explanation="The source provides an explicit event date close to its publication or ingestion time.",
        )

    past_years = [year for year in years if year < reference_time.year]
    if past_years:
        return KnowledgeTemporalContext(
            status="historical",
            novelty="historical",
            referenced_years=years,
            explanation=(
                "The statement refers to "
                + ", ".join(str(year) for year in past_years)
                + "; no exact event date was established."
            ),
        )

    if public_time is None:
        return KnowledgeTemporalContext(
            status="undated",
            novelty="confirming",
            referenced_years=years,
            explanation="The source publication time is unknown, so ingestion time is not treated as event time.",
        )

    publication_age_days = max(0.0, (now - public_time).total_seconds() / 86400)
    if publication_age_days > CURRENT_WINDOW_DAYS:
        return KnowledgeTemporalContext(
            status="historical",
            novelty="historical",
            referenced_years=years,
            explanation="The source itself predates the current-attention window; it remains available as historical context.",
        )

    return KnowledgeTemporalContext(
        status="current",
        novelty=(
            "breaking" if publication_age_days <= BREAKING_WINDOW_DAYS else "confirming"
        ),
        referenced_years=years,
        explanation="The item is source-dated and no older underlying period was identified.",
    )
