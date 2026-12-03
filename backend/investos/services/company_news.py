"""Recent news about each followed company, found by free web search and handed
to the normal publisher intake.

Publisher feeds carry mostly press releases and a few general outlets; nothing
looked for news about a held company unless the owner asked in Chat (the
freshness preflight). Measured 2026-12-03: of 243 recent items about the
largest holding, one was current news. This job runs the same kind of search on
a schedule, through SearXNG only (the self-hosted, unmetered connection; a paid
search connection is never used here), and records matching results as
observations of a built-in feed. News capture then fetches, dates and checks
each page like any publisher article.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings
from investos.core.research_providers import (
    search_research_provider,
    usable_search_connections,
)
from investos.core.tls import shared_ssl_context
from investos.models.news import PublisherFeed
from investos.services.entity_hygiene import EntityHygieneService
from investos.services.followed_subjects import followed_companies

# Not fetched by the publisher poller: this job fills it.
COMPANY_NEWS_FEED_URL = "https://prophet.invalid/followed-company-news"
COMPANY_NEWS_FEED_NAME = "Followed companies' news (web search)"
NEWS_WINDOW_HOURS = 24
# International legal forms, beside the ones entity hygiene already knows.
_MORE_SUFFIXES = {"llc", "lp", "nv", "sa", "ag", "se", "holdings"}


def common_name(name: str) -> str:
    """ "Acme Holdings, Inc." -> "Acme": the name news actually uses."""
    words = re.findall(r"[A-Za-z0-9&'.-]+", name or "")
    suffixes = EntityHygieneService._LEGAL_SUFFIXES | _MORE_SUFFIXES

    def bare(word: str) -> str:
        # "N.V." and "Inc." compare as "nv" and "inc".
        return re.sub(r"[^a-z0-9]", "", word.casefold())

    while len(words) > 1 and bare(words[-1]) in suffixes:
        words.pop()
    return " ".join(words).strip(" .,")


def _mentions(text: str, ticker: str, name: str) -> bool:
    """A result is about the company when it names it or prints its ticker.
    A ticker counts only in capitals, so "ON" is not the word "on"."""
    if ticker and re.search(rf"(?<![\w$]){re.escape(ticker.upper())}(?!\w)", text):
        return True
    return bool(name) and bool(
        re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, flags=re.IGNORECASE)
    )


class CompanyNewsIntake:
    def __init__(self, session: AsyncSession, client: httpx.AsyncClient | None = None):
        self.session = session
        self.client = client

    async def feed(self) -> PublisherFeed:
        feed = await self.session.scalar(
            select(PublisherFeed).where(PublisherFeed.url == COMPANY_NEWS_FEED_URL)
        )
        if feed is None:
            feed = PublisherFeed(
                url=COMPANY_NEWS_FEED_URL, name=COMPANY_NEWS_FEED_NAME, enabled=True
            )
            self.session.add(feed)
            await self.session.flush()
        return feed

    async def refresh(self, *, now: datetime | None = None) -> dict[str, int | str]:
        from investos.services.news_intake import NewsIntakeService
        from investos.services.runtime_settings import RuntimeSettingsStore

        now = now or datetime.now(UTC)
        free = [
            connection
            for connection in usable_search_connections(
                RuntimeSettingsStore.load().research
            )
            if connection.type == "searxng"
        ]
        if not free:
            return {"status": "no_searxng_connection"}
        companies = [
            (common_name(entity.name), ticker)
            for entity, ticker in await followed_companies(self.session)
        ]
        counts: dict[str, int | str] = {
            "companies": len(companies),
            "queries": 0,
            "results": 0,
            "matched": 0,
            "new": 0,
            "failed": 0,
        }
        if not companies:
            return counts
        feed = await self.feed()
        size = settings.CHAT_RESEARCH_HOLDINGS_PER_QUERY
        client = self.client or httpx.AsyncClient(
            verify=shared_ssl_context(), timeout=20, trust_env=False
        )
        try:
            entries: dict[str, dict] = {}
            for offset in range(0, len(companies), size):
                batch = companies[offset : offset + size]
                query = (
                    " OR ".join(
                        f'"{name}"' if name else ticker for name, ticker in batch
                    )
                    + " stock news"
                )
                counts["queries"] += 1
                response = await search_research_provider(
                    provider="searxng",
                    client=client,
                    query=query,
                    search_depth="basic",
                    include_raw_content=False,
                    searxng_base_url=free[0].base_url,
                    news_window_hours=NEWS_WINDOW_HOURS,
                )
                if response.status != "ok":
                    counts["failed"] += 1
                    continue
                counts["results"] += len(response.results)
                for item in response.results:
                    url = str(item.get("url") or "").strip()
                    text = f"{item.get('title') or ''} {item.get('content') or ''}"
                    if not url or not any(
                        _mentions(text, ticker, name) for name, ticker in batch
                    ):
                        continue
                    counts["matched"] += 1
                    entries.setdefault(
                        url,
                        {
                            "title": str(item.get("title") or "").strip(),
                            "url": url,
                            "content": str(item.get("content") or "")[:1000],
                            "published_date": item.get("published_date"),
                            # The search engine's order, as a feed's position.
                            "feed_rank": len(entries) + 1,
                        },
                    )
            if entries:
                counts["new"] = await NewsIntakeService(self.session)._record(
                    feed, list(entries.values()), observed_at=now
                )
            feed.last_checked_at = now
            feed.last_status = "warning" if counts["failed"] else "ok"
            feed.new_count = int(counts["new"])
            feed.entry_count = len(entries)
            if not counts["failed"]:
                feed.last_success_at = now
            await self.session.commit()
        finally:
            if self.client is None:
                await client.aclose()
        return counts
