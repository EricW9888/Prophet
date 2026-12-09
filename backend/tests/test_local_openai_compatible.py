"""A model server on this computer is a local model whatever program runs it."""

from types import SimpleNamespace

import pytest

from investos.core.llm import _auth_headers, connection_configuration_issue
from investos.core.providers import connection_is_local, is_loopback_url


def _connection(base_url, api_key=None, provider="openai_compatible"):
    return SimpleNamespace(
        provider=provider, base_url=base_url, model="qwen4-35b-a3b", api_key=api_key
    )


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://127.0.0.1:8080/v1", True),
        ("http://localhost:1234/v1", True),
        ("http://[::1]:8000/v1", True),
        ("http://127.5.6.7/v1", True),
        ("https://api.groq.com/openai/v1", False),
        ("http://192.168.1.20:8080/v1", False),
        ("http://localhost.example.com/v1", False),
        ("", False),
    ],
)
def test_only_addresses_on_this_computer_are_local(url, local):
    assert is_loopback_url(url) is local
    assert connection_is_local(_connection(url)) is local


def test_a_local_openai_compatible_server_needs_no_key():
    assert (
        connection_configuration_issue(
            _connection("http://127.0.0.1:8080/v1"), local_allowed=True
        )
        is None
    )


def test_a_hosted_service_still_needs_its_key():
    assert (
        connection_configuration_issue(
            _connection("https://api.groq.com/openai/v1"), local_allowed=True
        )
        == "credential_missing"
    )


def test_allow_local_models_governs_every_local_server_not_only_ollama():
    for connection in (
        _connection("http://127.0.0.1:8080/v1", api_key="key"),
        _connection("http://127.0.0.1:11434", provider="ollama"),
    ):
        assert (
            connection_configuration_issue(connection, local_allowed=False)
            == "local_models_disabled"
        )
    hosted = _connection("https://api.groq.com/openai/v1", api_key="key")
    assert connection_configuration_issue(hosted, local_allowed=False) is None


def test_no_key_sends_no_authorization_header():
    assert _auth_headers(None) == {}
    assert _auth_headers("") == {}
    assert _auth_headers("k") == {"Authorization": "Bearer k"}
