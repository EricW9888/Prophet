"""The integration suite must never inherit the running application's state."""

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest


def pytest_sessionstart(session):
    database = os.environ.get("POSTGRES_DB", "")
    if not re.fullmatch(r"prophet_(?:ci|test)(?:_[a-z0-9]+)*", database):
        raise pytest.UsageError(
            "Backend tests require an explicit disposable POSTGRES_DB named "
            "prophet_test_<name> or prophet_ci[_<name>]. See backend/README.md. "
            "The suite can commit and delete synthetic fixtures."
        )
    directory = TemporaryDirectory(prefix="prophet-test-")
    session.config.add_cleanup(directory.cleanup)
    root = Path(directory.name)
    os.environ["RUNTIME_SETTINGS_PATH"] = str(root / "runtime.json")
    os.environ["STORAGE_DIR"] = str(root / "storage")


@pytest.fixture(autouse=True)
def model_calls_are_not_recorded_unless_a_test_asks(request, monkeypatch):
    """The model-call record writes through the app's shared connection pool,
    which cannot cross the event loops tests run on. Tests of the record
    (``record_model_calls`` marker) keep it and give it the test's database."""
    if request.node.get_closest_marker("record_model_calls"):
        return

    async def not_recorded(*args, **kwargs):
        return None

    monkeypatch.setattr("investos.core.llm._record_model_call", not_recorded)


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver", "test"}


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """Tests never send real requests to outside services: a model provider,
    a search engine or a publisher. A test that needs a response supplies one
    (MockTransport, a fake, or a patched call). Found 2026-12-08, when a new
    Chat step reached a real model URL from tests that stubbed the old step."""
    import httpx

    def refuse(request):
        host = request.url.host or ""
        if host not in LOCAL_HOSTS and not host.endswith(".test"):
            raise RuntimeError(f"Tests may not reach {host}; supply a fake response.")

    real_async = httpx.AsyncHTTPTransport.handle_async_request
    real_sync = httpx.HTTPTransport.handle_request

    async def guarded_async(self, request):
        refuse(request)
        return await real_async(self, request)

    def guarded_sync(self, request):
        refuse(request)
        return real_sync(self, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", guarded_async)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", guarded_sync)


@pytest.fixture(autouse=True)
def connection_check_without_database(monkeypatch):
    """A connection check looks up a stored document through the app's shared
    database pool. Each test has its own event loop, so a pooled connection
    opened in one test fails in the next ("Event loop is closed"). Checks in
    tests send the one-line prompt unless a test supplies a request; the
    lookup itself is tested against the database in test_connection_check.py."""
    from investos.core import provider_health

    async def no_document():
        return None

    monkeypatch.setattr(provider_health, "_connection_check_request", no_document)


@pytest.fixture(autouse=True)
def local_models_stay_loaded(monkeypatch):
    """Releasing a local model talks to Ollama on this machine, which tests
    may reach. No test unloads a real model: the release finds no server
    unless a test supplies a fake one (test_local_models.py)."""
    import httpx

    from investos.core import local_models

    def refuse(request):
        raise httpx.ConnectError("No Ollama in tests", request=request)

    monkeypatch.setattr(
        local_models,
        "_client",
        lambda server: httpx.AsyncClient(
            base_url=server, transport=httpx.MockTransport(refuse)
        ),
    )
