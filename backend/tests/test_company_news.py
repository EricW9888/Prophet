"""Recent news about followed companies, searched on a schedule into intake."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from investos.core.research_providers import ProviderSearchResponse
from investos.models.evidence import ResearchDiscoveryObservation
from investos.services import company_news
from investos.services.company_news import CompanyNewsIntake, common_name
from investos.services.runtime_settings import (
    ResearchRuntimeSettings,
    RuntimeSettings,
    RuntimeSettingsStore,
    SearchConnection,
)
from tests.test_investor_workflows import workflow_session  # noqa: F401


def test_the_common_name_drops_legal_forms():
    assert common_name("Acme Holdings, Inc.") == "Acme"
    assert common_name("Widget Corp") == "Widget"
    assert common_name("Example N.V.") == "Example"
    assert common_name("Inc") == "Inc"


@pytest.fixture
def searxng(monkeypatch):
    def use(connections):
        runtime = RuntimeSettings(
            research=ResearchRuntimeSettings(connections=connections)
        )
        monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)

    return use


async def test_matching_results_become_feed_observations(
    monkeypatch, searxng, workflow_session  # noqa: F811
):
    tag = uuid4().hex[:6]
    searxng([SearchConnection(name="local", type="searxng", base_url="http://s.test")])
    monkeypatch.setattr(
        company_news,
        "followed_companies",
        lambda session: _async(
            [(SimpleNamespace(name="Synthco Holdings, Inc."), "SYNQ")]
        ),
    )
    queries = []

    async def search(**kwargs):
        queries.append(kwargs)
        return ProviderSearchResponse(
            provider="searxng",
            status="ok",
            query=kwargs["query"],
            results=[
                {
                    "title": f"Synthco raises guidance {tag}",
                    "url": f"https://news.test/{tag}/a",
                    "content": "Synthco said demand grew.",
                    "published_date": "2026-12-03T00:00:00+00:00",
                },
                {
                    "title": f"SYNQ shares jump {tag}",
                    "url": f"https://news.test/{tag}/b",
                    "content": "",
                    "published_date": "2026-12-03T00:00:00+00:00",
                },
                {
                    "title": f"An unrelated story {tag}",
                    "url": f"https://news.test/{tag}/c",
                    "content": "Nothing about it; synq in lowercase is a word.",
                    "published_date": "2026-12-03T00:00:00+00:00",
                },
            ],
        )

    monkeypatch.setattr(company_news, "search_research_provider", search)
    counts = await CompanyNewsIntake(workflow_session).refresh()
    assert counts["queries"] == 1 and counts["matched"] == 2 and counts["new"] == 2
    assert queries[0]["news_window_hours"] == 24
    assert queries[0]["provider"] == "searxng"
    assert '"Synthco"' in queries[0]["query"]
    urls = set(
        await workflow_session.scalars(
            select(ResearchDiscoveryObservation.url).where(
                ResearchDiscoveryObservation.url.like(f"https://news.test/{tag}/%")
            )
        )
    )
    assert urls == {f"https://news.test/{tag}/a", f"https://news.test/{tag}/b"}


async def test_a_paid_search_connection_is_never_used(
    monkeypatch, searxng, workflow_session  # noqa: F811
):
    searxng([SearchConnection(name="paid", type="tavily", api_key="synthetic")])

    async def search(**kwargs):
        raise AssertionError("no search without a SearXNG connection")

    monkeypatch.setattr(company_news, "search_research_provider", search)
    assert (await CompanyNewsIntake(workflow_session).refresh()) == {
        "status": "no_searxng_connection"
    }


def test_the_publisher_poller_skips_this_feed():
    import inspect

    from investos.services.news_intake import NewsIntakeService

    assert "COMPANY_NEWS_FEED_URL" in inspect.getsource(NewsIntakeService.poll_feeds)


async def _async(value):
    return value
