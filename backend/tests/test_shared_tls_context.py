"""HTTP clients share one verified TLS context instead of building one each."""

import ssl

import httpx

from investos.core import tls
from investos.services.market_data import MarketDataService


def test_the_shared_context_is_built_once_and_verifies(monkeypatch):
    first = tls.shared_ssl_context()
    assert tls.shared_ssl_context() is first
    assert first.verify_mode == ssl.CERT_REQUIRED
    assert first.check_hostname is True


async def test_creating_clients_parses_no_certificates(monkeypatch):
    context = tls.shared_ssl_context()

    def parse(*args, **kwargs):
        raise AssertionError("a client built its own TLS context")

    monkeypatch.setattr(ssl, "create_default_context", parse)
    async with httpx.AsyncClient(verify=context):
        pass
    async with MarketDataService._http_client() as client:
        assert isinstance(client, httpx.AsyncClient)
