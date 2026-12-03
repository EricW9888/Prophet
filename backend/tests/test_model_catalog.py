from unittest.mock import patch

import httpx
import pytest

from investos.services.model_catalog import fetch_catalog_model_ids


async def test_model_catalog_uses_provider_ids_and_keeps_auth_in_the_request():
    base = "https://generativelanguage.googleapis.com/v1beta/openai"
    original_client = httpx.AsyncClient

    def provider(request):
        assert str(request.url) == f"{base}/models"
        assert request.headers["authorization"] == "Bearer fixture-only"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "models/example-2", "display_name": "Example Two"},
                    {"id": "models/example-1"},
                    {"id": "models/example-1"},
                ]
            },
        )

    with patch(
        "investos.services.model_catalog.httpx.AsyncClient",
        side_effect=lambda **kw: original_client(
            transport=httpx.MockTransport(provider), **kw
        ),
    ):
        assert await fetch_catalog_model_ids(base + "/", "fixture-only") == [
            "example-1",
            "example-2",
        ]


async def test_saved_key_is_never_sent_to_an_unrecognized_catalog():
    with patch("investos.services.model_catalog.httpx.AsyncClient") as client:
        with pytest.raises(ValueError, match="supported model catalog"):
            await fetch_catalog_model_ids(
                "https://api.groq.com.example.test/openai/v1", "fixture-only"
            )
    client.assert_not_called()
