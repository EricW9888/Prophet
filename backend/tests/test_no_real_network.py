"""The suite refuses real requests to outside hosts (conftest.no_real_network)."""

import httpx
import pytest


async def test_a_real_outside_request_is_refused():
    async with httpx.AsyncClient() as client:
        with pytest.raises(RuntimeError, match="Tests may not reach example.com"):
            await client.get("https://example.com/")


def test_a_supplied_response_still_works():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="ok"))
    with httpx.Client(transport=transport) as client:
        assert client.get("https://example.com/").text == "ok"
