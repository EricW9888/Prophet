from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from investos.core.service_errors import describe_failure


@dataclass(frozen=True)
class ResearchProviderCapability:
    provider: str
    label: str
    requires_api_key: bool
    requires_base_url: bool
    is_metered: bool

    def public_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "label": self.label,
            "requires_api_key": self.requires_api_key,
            "requires_base_url": self.requires_base_url,
            "is_metered": self.is_metered,
        }


RESEARCH_PROVIDER_CAPABILITIES: dict[str, ResearchProviderCapability] = {
    "searxng": ResearchProviderCapability(
        provider="searxng",
        label="SearXNG",
        requires_api_key=False,
        requires_base_url=True,
        is_metered=False,
    ),
    "tavily": ResearchProviderCapability(
        provider="tavily",
        label="Tavily",
        requires_api_key=True,
        requires_base_url=False,
        is_metered=True,
    ),
}


@dataclass
class ProviderSearchResponse:
    provider: str
    status: str
    query: str
    results: list[dict[str, Any]] = field(default_factory=list)
    request_id: str | None = None
    error: str | None = None
    estimated_credits: int = 0


@dataclass(frozen=True)
class SearchConnectionRef:
    """One web search connection: a provider type with its own address or key.

    The owner keeps a list of these and orders it; Prophet tries them in that
    order. The same provider may appear more than once, for example two Tavily
    keys, told apart by name (#299).
    """

    name: str
    type: str
    base_url: str = ""
    api_key: str | None = None
    monthly_credit_budget: int | None = None
    enabled: bool = True

    @property
    def configured(self) -> bool:
        if self.type == "searxng":
            return bool(self.base_url.strip())
        if self.type == "tavily":
            return bool((self.api_key or "").strip())
        return False

    @property
    def label(self) -> str:
        capability = RESEARCH_PROVIDER_CAPABILITIES.get(self.name)
        return capability.label if capability else self.name


def search_connections(research: Any) -> list[SearchConnectionRef]:
    """Every search connection in priority order, configured or not.

    Settings saved before the list existed hold one SearXNG address and one
    Tavily key in ``provider_order``; they read as connections named after
    their type, so nothing changes until the owner edits the list.
    """
    listed = getattr(research, "connections", None)
    if listed is not None:
        return [
            SearchConnectionRef(
                name=str(item.name),
                type=str(item.type),
                base_url=str(getattr(item, "base_url", "") or ""),
                api_key=getattr(item, "api_key", None),
                monthly_credit_budget=getattr(item, "monthly_credit_budget", None),
                enabled=bool(getattr(item, "enabled", True)),
            )
            for item in listed
        ]
    legacy: list[SearchConnectionRef] = []
    for provider in getattr(research, "provider_order", []) or []:
        if provider == "searxng":
            legacy.append(
                SearchConnectionRef(
                    name="searxng",
                    type="searxng",
                    base_url=str(getattr(research, "searxng_base_url", "") or ""),
                )
            )
        elif provider == "tavily":
            legacy.append(
                SearchConnectionRef(
                    name="tavily",
                    type="tavily",
                    api_key=getattr(research, "api_key", None),
                    monthly_credit_budget=getattr(
                        research, "tavily_monthly_credit_budget", None
                    ),
                )
            )
    return legacy


def usable_search_connections(research: Any) -> list[SearchConnectionRef]:
    return [c for c in search_connections(research) if c.enabled and c.configured]


def configured_research_providers(research: Any) -> list[str]:
    """Names of the usable search connections, in the order they are tried."""
    return [connection.name for connection in usable_search_connections(research)]


def search_connection(research: Any, name: str) -> SearchConnectionRef | None:
    return next(
        (c for c in usable_search_connections(research) if c.name == name), None
    )


def normalize_search_results(
    provider: str, raw_results: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for raw in raw_results:
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("url") or "").strip()
        title = " ".join(str(raw.get("title") or "").split()).strip()
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if (
            parsed.scheme.casefold() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            continue
        hostname = parsed.hostname.rstrip(".").casefold()
        if hostname == "localhost" or hostname.endswith(".localhost"):
            continue
        try:
            literal_address = ipaddress.ip_address(hostname)
        except ValueError:
            literal_address = None
        if literal_address is not None and not literal_address.is_global:
            continue
        canonical_key = parsed._replace(fragment="").geturl()
        if canonical_key in seen_urls:
            continue
        seen_urls.add(canonical_key)

        raw_content = str(raw.get("raw_content") or "").strip()
        snippet = str(raw.get("content") or "").strip()
        normalized.append(
            {
                "title": title or parsed.hostname,
                "url": canonical_key,
                "content": raw_content or snippet,
                "raw_content": raw_content or None,
                "content_kind": "raw_content" if raw_content else "snippet",
                "score": raw.get("score"),
                "published_date": raw.get("published_date") or raw.get("publishedDate"),
                "discovery_provider": provider,
                "engines": raw.get("engines") or [],
            }
        )
    return normalized


# The longest news window both providers can filter by publication date:
# SearXNG's time_range is day, month or year; Tavily's adds week.
MAX_NEWS_WINDOW_HOURS = 365 * 24


def news_time_range(news_window_hours: int, *, provider: str) -> str:
    """The provider's smallest documented range that covers the window."""
    if news_window_hours <= 24:
        return "day"
    if provider == "tavily" and news_window_hours <= 7 * 24:
        return "week"
    return "month" if news_window_hours <= 31 * 24 else "year"


async def search_research_provider(
    *,
    provider: str,
    client: httpx.AsyncClient,
    query: str,
    search_depth: str,
    include_raw_content: bool,
    searxng_base_url: str = "",
    tavily_api_key: str | None = None,
    news_window_hours: int | None = None,
) -> ProviderSearchResponse:
    if news_window_hours is not None and not (
        1 <= news_window_hours <= MAX_NEWS_WINDOW_HOURS
    ):
        raise ValueError(
            f"News window must be between 1 and {MAX_NEWS_WINDOW_HOURS} hours."
        )
    if provider == "searxng":
        endpoint = f"{searxng_base_url.rstrip('/')}/search"
        try:
            response = await client.get(
                endpoint,
                params={
                    "q": query,
                    "format": "json",
                    **(
                        {
                            "categories": "news",
                            "time_range": news_time_range(
                                news_window_hours, provider="searxng"
                            ),
                        }
                        if news_window_hours is not None
                        else {}
                    ),
                },
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            return ProviderSearchResponse(
                provider=provider,
                status="research_failed",
                query=query,
                error=describe_failure(exc),
            )
        if not isinstance(payload, dict) or not isinstance(
            payload.get("results", []), list
        ):
            return ProviderSearchResponse(
                provider=provider,
                status="research_failed",
                query=query,
                error="Provider response did not contain a result list.",
            )
        results = normalize_search_results(provider, payload.get("results") or [])
        # SearXNG answers 200 even when its engines are suspended or asked for
        # a CAPTCHA. No results with blocked engines means the search did not
        # run, not that nothing exists, and the next provider should be tried.
        blocked = [
            str(item[0])
            for item in payload.get("unresponsive_engines") or []
            if isinstance(item, (list, tuple)) and item
        ]
        if not results and blocked:
            return ProviderSearchResponse(
                provider=provider,
                status="unavailable",
                query=query,
                error="Search engines did not answer: " + ", ".join(blocked),
            )
        return ProviderSearchResponse(
            provider=provider,
            status="ok" if results else "no_result",
            query=query,
            results=results,
        )

    if provider == "tavily":
        estimated_credits = 2 if search_depth == "advanced" else 1
        try:
            response = await client.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {tavily_api_key or ''}"},
                json={
                    "query": query,
                    "search_depth": search_depth,
                    "include_raw_content": include_raw_content,
                    **(
                        {
                            "topic": "news",
                            "time_range": news_time_range(
                                news_window_hours, provider="tavily"
                            ),
                            "include_published_date": True,
                            "filter_by_published_date": True,
                        }
                        if news_window_hours is not None
                        else {}
                    ),
                },
            )
            if response.status_code == 429:
                return ProviderSearchResponse(
                    provider=provider,
                    status="rate_limited",
                    query=query,
                )
            if response.status_code == 432:
                return ProviderSearchResponse(
                    provider=provider,
                    status="research_provider_limit_exceeded",
                    query=query,
                )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            return ProviderSearchResponse(
                provider=provider,
                status="research_failed",
                query=query,
                error=describe_failure(exc),
            )
        if not isinstance(payload, dict) or not isinstance(
            payload.get("results", []), list
        ):
            return ProviderSearchResponse(
                provider=provider,
                status="research_failed",
                query=query,
                error="Provider response did not contain a result list.",
            )
        results = normalize_search_results(provider, payload.get("results") or [])
        return ProviderSearchResponse(
            provider=provider,
            status="ok" if results else "no_result",
            query=query,
            results=results,
            request_id=payload.get("request_id"),
            estimated_credits=estimated_credits,
        )

    return ProviderSearchResponse(
        provider=provider,
        status="research_provider_not_configured",
        query=query,
        error="Unknown research provider.",
    )
