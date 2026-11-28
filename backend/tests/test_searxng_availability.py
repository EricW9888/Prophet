"""SearXNG reports blocked engines as unavailable search, not as no results."""

import json

import httpx
import pytest

from investos.core.research_providers import search_research_provider


def searxng(payload):
    def handler(request):
        return httpx.Response(200, content=json.dumps(payload).encode())

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "payload, status",
    [
        # Every engine suspended or behind a CAPTCHA: the search never ran.
        (
            {
                "results": [],
                "unresponsive_engines": [
                    ["brave", "Suspended: too many requests"],
                    ["duckduckgo", "CAPTCHA"],
                ],
            },
            "unavailable",
        ),
        # Engines answered and found nothing: a real empty result.
        ({"results": [], "unresponsive_engines": []}, "no_result"),
        # One engine blocked but another answered: the results stand.
        (
            {
                "results": [
                    {"url": "https://example.com/a", "title": "A", "content": "x"}
                ],
                "unresponsive_engines": [["brave", "Suspended: too many requests"]],
            },
            "ok",
        ),
    ],
)
async def test_blocked_engines_are_not_an_empty_search(payload, status):
    async with searxng(payload) as client:
        response = await search_research_provider(
            provider="searxng",
            client=client,
            query="synthetic quarterly results",
            search_depth="basic",
            include_raw_content=False,
            searxng_base_url="http://search.invalid",
        )
    assert response.status == status
    if status == "unavailable":
        assert "brave" in response.error and "duckduckgo" in response.error
