"""A followed company's own filings reach intake even when the feed misses them."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from investos.config import settings
from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence, ResearchDiscoveryObservation
from investos.models.portfolio import Position
from investos.services import business_map
from investos.services.company_filings import (
    FOLLOWED_FILINGS_FEED_URL,
    CompanyFilingIntake,
    backfill_choices,
    filing_index_url,
    new_material_filings,
    recent_filings,
)
from investos.services.ingestion import FetchedUrlDocument, IngestionService
from tests.test_investor_workflows import workflow_session  # noqa: F401

NOW = datetime(2026, 11, 28, 18, tzinfo=UTC)


def submissions(rows):
    return {
        "name": "Synthetic Filer Inc",
        "filings": {
            "recent": {
                "form": [r[0] for r in rows],
                "filingDate": [r[1] for r in rows],
                "accessionNumber": [r[2] for r in rows],
                "acceptanceDateTime": [f"{r[1]}T21:05:00.000Z" for r in rows],
                "items": [r[3] for r in rows],
            }
        },
    }


ROWS = [
    ("8-K", "2026-11-27", "0000000077-26-000009", "7.01,9.01"),
    ("4", "2026-11-26", "0000000077-26-000008", ""),
    ("10-Q", "2026-10-23", "0000000077-26-000007", ""),
    ("8-K", "2026-10-22", "0000000077-26-000006", "2.02,9.01"),
    ("8-K", "2026-09-02", "0000000077-26-000005", "5.02"),
]


def test_checkpoint_rules_and_backfill_choices():
    rows = recent_filings(submissions(ROWS))
    found, checkpoint = new_material_filings(rows, None)
    assert [r["accession"][-2:] for r in found] == ["09", "07", "06", "05"]  # no Form 4
    assert checkpoint == {"date": "2026-11-27", "accessions": ["0000000077-26-000009"]}
    # A second filing the same day is still new; the first is not.
    again = [("8-K", "2026-11-27", "0000000077-26-000010", "8.01"), *ROWS]
    found, _ = new_material_filings(recent_filings(submissions(again)), checkpoint)
    assert [r["accession"] for r in found] == ["0000000077-26-000010"]
    picks = backfill_choices(rows, NOW)
    assert [(r["form"], r["accession"][-2:]) for r in picks] == [
        ("10-Q", "07"),
        ("8-K", "06"),  # the earnings release (item 2.02), not the latest 8-K
    ]


async def test_refresh_queues_new_filings_and_backfills_current_state(
    workflow_session, monkeypatch, tmp_path
):
    session = workflow_session
    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(business_map, "REQUEST_SPACING_SECONDS", 0)
    tag = uuid4().hex[:5].upper()
    company = Entity(name=f"Synthetic Filer {tag}", entity_type="company")
    session.add(company)
    await session.flush()
    security = Security(
        entity_id=company.id,
        ticker=f"SF{tag}",
        asset_class="equity",
        instrument_type="common_stock",
    )
    session.add(security)
    await session.flush()
    session.add(
        Position(
            security_id=security.id,
            direction="long",
            list_type="holding",
            quantity=1,
            market_value=10,
        )
    )
    await session.flush()
    pages = {
        business_map.TICKERS_URL: json.dumps(
            {"0": {"ticker": security.ticker, "cik_str": 77}}
        ),
        business_map.SUBMISSIONS_URL.format(cik=77): json.dumps(submissions(ROWS)),
    }

    async def fake_fetch(url):
        return pages[url]

    async def fake_document(self, url):
        return FetchedUrlDocument(
            url=url,
            canonical_url=url.replace("-index.htm", ".htm"),
            title=None,
            content=f"Filing text for {url}",
            source_item_type="filing",
        )

    monkeypatch.setattr(IngestionService, "fetch_url_document", fake_document)
    intake = CompanyFilingIntake(session, fetch=fake_fetch)
    counts = await intake.refresh(now=NOW)

    assert counts["companies"] >= 1 and counts["backfilled"] == 2
    queued = (
        await session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.url
                == filing_index_url(77, "0000000077-26-000009")
            )
        )
    ).all()
    assert [row.result_title for row in queued] == [
        "8-K - SYNTHETIC FILER INC (0000000077) (Filer)"
    ]
    assert queued[0].outcome == "observed"  # within intake's window
    backfilled = (
        await session.scalars(
            select(RawEvidence).where(
                RawEvidence.metadata_json["trigger"].astext
                == "company_filing_backfill",
                RawEvidence.url.like("%/0000000077-26-%"),
            )
        )
    ).all()
    assert sorted(row.metadata_json["form"] for row in backfilled) == ["10-Q", "8-K"]
    earnings = next(row for row in backfilled if row.metadata_json["form"] == "8-K")
    assert earnings.metadata_json["edgar_items"] == ["2.02", "9.01"]
    assert earnings.public_time == datetime(2026, 10, 22, 21, 5, tzinfo=UTC)

    # A first read queues only what intake can still capture: the older 10-Q
    # and 8-Ks are not queued (the backfill covered the key ones).
    queued_all = (
        await session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == FOLLOWED_FILINGS_FEED_URL,
                ResearchDiscoveryObservation.url.like("%/0000000077-26-%"),
            )
        )
    ).all()
    assert [row.url for row in queued_all] == [
        filing_index_url(77, "0000000077-26-000009")
    ]

    # A second read adds nothing and backfills nothing again.
    again = await intake.refresh(now=NOW + timedelta(minutes=30))
    assert again["new_filings"] == 0 and again["backfilled"] == 0
    feed_rows = (
        await session.scalars(
            select(ResearchDiscoveryObservation).where(
                ResearchDiscoveryObservation.query == FOLLOWED_FILINGS_FEED_URL
            )
        )
    ).all()
    assert len({row.url for row in feed_rows}) == len(feed_rows)
