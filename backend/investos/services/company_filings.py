"""Each followed company's own SEC filings, read from its filing list.

The market-wide EDGAR feeds list only the latest hundred filings at any
moment, so a company's report can scroll past between polls: on 2026-11-28
only 3 of 18 holdings had any 8-K captured in 120 days. This reads each held,
watched or researched company's own filing list (SEC's submissions API, the
host the business map already uses) and hands new material filings to the
same intake queue as the feeds, in EDGAR's own title format, so capture, item
codes, prioritisation and extraction treat them exactly like feed entries.

Intake captures only filings published within its lookback window. The first
time a company is read, its latest periodic report and latest earnings
release (8-K item 2.02) are captured directly, so its current state is known
without waiting for the next quarter.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings
from investos.core.llm import compact_exception_message
from investos.models.entity import Entity
from investos.models.evidence import RawEvidence, ResearchDiscoveryObservation
from investos.models.news import PublisherFeed
from investos.schemas.evidence import RawEvidenceCreate
from investos.services.business_map import (
    ARCHIVE_URL,
    SUBMISSIONS_URL,
    BusinessMapService,
    Fetch,
)

logger = logging.getLogger(__name__)

FOLLOWED_FILINGS_FEED_URL = "https://data.sec.gov/submissions/"
FOLLOWED_FILINGS_FEED_NAME = "Followed companies' SEC filings"
STATE_FILE = "company_filing_checks.json"
# Reports that change what is known about a company. Form 4s have their own
# reader (insider_filings); routine fund and offering forms are left out.
MATERIAL_FORMS = {
    "8-K",
    "8-K/A",
    "6-K",
    "6-K/A",
    "10-Q",
    "10-Q/A",
    "10-K",
    "10-K/A",
    "20-F",
    "20-F/A",
    "40-F",
    "40-F/A",
}
PERIODIC_FORMS = {"10-Q", "10-K", "20-F", "40-F"}
BACKFILL_WITHIN = timedelta(days=200)


def filing_index_url(cik: int, accession: str) -> str:
    folder = ARCHIVE_URL.format(cik=cik, accession=accession.replace("-", ""))
    return f"{folder}/{accession}-index.htm"


def filing_title(form: str, name: str, cik: int) -> str:
    """EDGAR's own feed title, so form-based rules read it the same way."""
    return f"{form} - {name.upper()} ({cik:010d}) (Filer)"


def recent_filings(submissions: dict) -> list[dict[str, Any]]:
    recent = (submissions.get("filings") or {}).get("recent") or {}
    rows = []
    for index, form in enumerate(recent.get("form") or []):
        rows.append(
            {
                "form": form,
                "filed": recent["filingDate"][index],
                "accession": recent["accessionNumber"][index],
                "accepted": (recent.get("acceptanceDateTime") or [None] * (index + 1))[
                    index
                ],
                "items": (recent.get("items") or [""] * (index + 1))[index] or "",
            }
        )
    return rows


def new_material_filings(
    rows: list[dict[str, Any]], checkpoint: dict | None
) -> tuple[list[dict[str, Any]], dict]:
    """Material filings after the checkpoint, and the checkpoint to keep."""
    since = (checkpoint or {}).get("date", "")
    read_on_since = set((checkpoint or {}).get("accessions") or [])
    newest, read_on_newest = since, set(read_on_since)
    found = []
    for row in rows:
        if row["form"] not in MATERIAL_FORMS or row["filed"] < since:
            continue
        if row["filed"] == since and row["accession"] in read_on_since:
            continue
        found.append(row)
        if row["filed"] > newest:
            newest, read_on_newest = row["filed"], set()
        if row["filed"] == newest:
            read_on_newest.add(row["accession"])
    return found, {"date": newest, "accessions": sorted(read_on_newest)}


def backfill_choices(rows: list[dict[str, Any]], now: datetime) -> list[dict]:
    """The latest periodic report and the latest earnings release, if recent."""
    cutoff = (now - BACKFILL_WITHIN).date().isoformat()
    periodic = next(
        (r for r in rows if r["form"] in PERIODIC_FORMS and r["filed"] >= cutoff),
        None,
    )
    earnings = next(
        (
            r
            for r in rows
            if r["form"] in {"8-K", "6-K"}
            and r["filed"] >= cutoff
            and ("2.02" in r["items"].split(",") or r["form"] == "6-K")
        ),
        None,
    )
    return [row for row in (periodic, earnings) if row is not None]


def _published(row: dict) -> str | None:
    accepted = row.get("accepted")
    if accepted:
        return accepted.replace(".000Z", "+00:00").replace("Z", "+00:00")
    return f"{row['filed']}T00:00:00+00:00"


class CompanyFilingIntake:
    def __init__(self, session: AsyncSession, fetch: Fetch | None = None):
        self.session = session
        self.sec = BusinessMapService(session, fetch=fetch)

    async def feed(self) -> PublisherFeed:
        feed = await self.session.scalar(
            select(PublisherFeed).where(PublisherFeed.url == FOLLOWED_FILINGS_FEED_URL)
        )
        if feed is None:
            feed = PublisherFeed(
                url=FOLLOWED_FILINGS_FEED_URL,
                name=FOLLOWED_FILINGS_FEED_NAME,
                enabled=True,
            )
            self.session.add(feed)
            await self.session.flush()
        return feed

    async def refresh(self, *, now: datetime | None = None) -> dict[str, int]:
        from investos.services.news_intake import NewsIntakeService

        now = now or datetime.now(UTC)
        state = self.sec._read_state(STATE_FILE)
        feed = await self.feed()
        intake = NewsIntakeService(self.session)
        ciks = await self.sec.ticker_ciks()
        counts = {"companies": 0, "new_filings": 0, "backfilled": 0, "failed": 0}
        for entity, ticker in await self.sec.candidates():
            cik = ciks.get(ticker.upper())
            if cik is None:
                continue
            counts["companies"] += 1
            try:
                submissions = json.loads(
                    await self.sec._get(SUBMISSIONS_URL.format(cik=cik))
                )
            except Exception:
                counts["failed"] += 1
                continue
            rows = recent_filings(submissions)
            name = str(submissions.get("name") or entity.name)
            checkpoint = state.get(str(entity.id))
            found, next_checkpoint = new_material_filings(rows, checkpoint)
            if checkpoint is None:
                # A company's whole history is not news. On a first read only
                # filings intake can still capture are queued; the backfill
                # below covers the latest report and earnings release.
                window_start = (
                    (now - timedelta(hours=settings.NEWS_INTAKE_LOOKBACK_HOURS))
                    .date()
                    .isoformat()
                )
                found = [row for row in found if row["filed"] >= window_start]
            if found:
                entries = [
                    {
                        "title": filing_title(row["form"], name, cik),
                        "url": filing_index_url(cik, row["accession"]),
                        "content": (
                            f"Filed {row['filed']}"
                            + (f". Items: {row['items']}" if row["items"] else "")
                        ),
                        "published_date": _published(row),
                        "updated_date": None,
                        "feed_rank": rank,
                    }
                    for rank, row in enumerate(found)
                ]
                counts["new_filings"] += await intake._record(
                    feed, entries, observed_at=now
                )
            if checkpoint is None:
                for row in backfill_choices(rows, now):
                    if await self._backfill(entity, name, cik, row):
                        counts["backfilled"] += 1
            state[str(entity.id)] = next_checkpoint
            await self.session.commit()
        # Entries published before intake's window can never be captured and
        # carry nothing; the first deployment recorded a whole history.
        await self.session.execute(
            delete(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == FOLLOWED_FILINGS_FEED_URL,
                ResearchDiscoveryObservation.outcome == "publication_outside_window",
            )
        )
        feed.last_checked_at = feed.last_success_at = datetime.now(UTC)
        feed.last_status = "ok"
        feed.new_count = counts["new_filings"]
        await self.session.commit()
        self.sec._write_state(STATE_FILE, state)
        return counts

    async def _backfill(self, entity: Entity, name: str, cik: int, row: dict) -> bool:
        """Capture one older filing directly, unless it is already held."""
        from investos.services.ingestion import IngestionService
        from investos.services.source_learning import SourceLearningService

        url = filing_index_url(cik, row["accession"])
        if await self.session.scalar(
            select(RawEvidence.id).where(RawEvidence.url == url).limit(1)
        ):
            return False
        ingestion = IngestionService(self.session)
        try:
            document = await ingestion.fetch_url_document(url)
        except Exception as exc:
            logger.warning(
                "Filing not captured, fetch failed for %s: %s",
                url,
                compact_exception_message(exc),
            )
            return False
        title = filing_title(row["form"], name, cik)
        source = await SourceLearningService(self.session).get_or_create_source_for_url(
            url=url,
            title=title,
            preferred_type="news",
            description="Auto-discovered through a publisher feed; not an operator trust decision.",
        )
        await ingestion.ingest_text(
            RawEvidenceCreate(
                title=title,
                source_id=source.source.id,
                source_item_type=document.source_item_type or "filing",
                url=url,
                public_time=datetime.fromisoformat(_published(row)),
                content=document.content,
                metadata_json={
                    **document.capture_metadata,
                    "trigger": "company_filing_backfill",
                    "entity_id": str(entity.id),
                    "form": row["form"],
                    "accession": row["accession"],
                    "edgar_items": [
                        item.strip() for item in row["items"].split(",") if item.strip()
                    ],
                    "content_origin": "direct_page",
                    "canonical_source_url": document.canonical_url,
                    "publication_time_source": "sec_acceptance_time",
                },
            ),
            process_now=False,
            fetched_document=True,
        )
        return True
