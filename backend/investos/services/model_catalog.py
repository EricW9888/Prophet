"""Read model identifiers from the saved provider's official metadata endpoint."""

import httpx

from investos.core.tls import shared_ssl_context

CATALOG_BASE_URLS = {
    "https://integrate.api.nvidia.com/v1",
    "https://generativelanguage.googleapis.com/v1beta/openai",
    "https://api.groq.com/openai/v1",
}


def catalog_base_url(base_url: str) -> str | None:
    url = base_url.strip().rstrip("/")
    return url if url in CATALOG_BASE_URLS else None


async def fetch_catalog_model_ids(base_url: str, api_key: str) -> list[str]:
    url = catalog_base_url(base_url)
    if url is None:
        raise ValueError("This endpoint has no supported model catalog.")
    async with httpx.AsyncClient(
        verify=shared_ssl_context(), timeout=8, follow_redirects=False
    ) as client:
        response = await client.get(
            f"{url}/models", headers={"Authorization": f"Bearer {api_key}"}
        )
    response.raise_for_status()
    body = response.json()
    catalog = body.get("data") if isinstance(body, dict) else None
    if not isinstance(catalog, list):
        raise ValueError("The provider did not return a model list.")
    names = {
        entry["id"].removeprefix("models/") if "googleapis.com" in url else entry["id"]
        for entry in catalog
        if isinstance(entry, dict)
        and isinstance(entry.get("id"), str)
        and entry["id"].strip()
    }
    return sorted(names, key=str.casefold)
