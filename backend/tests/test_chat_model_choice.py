"""The model chosen in Chat goes first; Automatic follows the Settings order."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from investos.core.llm import _routes, chosen_route
from investos.core.provider_health import ProviderHealthStore, active_connection
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection


def _names(routes):
    return [None if route is None else route.name for route in routes]


def test_automatic_is_the_settings_order(isolated_health):  # noqa: F811
    isolated_health.llm.connections += [
        synthetic_connection(name="a"),
        synthetic_connection(name="b"),
    ]
    assert _names(_routes("chat", False)) == ["connection-0", "a", "b"]


@pytest.mark.parametrize("role", ("chat", "bulk", "planning"))
async def test_automatic_routes_use_saved_order_after_settings_deserialization(
    role,
    isolated_health,
    monkeypatch,  # noqa: F811
):
    from investos.api.routes.agent import model_choices
    from investos.core.llm import _with_failover, answered_by

    runtime = isolated_health.llm
    runtime.connections = [
        synthetic_connection(name="first"),
        synthetic_connection(name="disabled"),
        runtime.connections[0],
        synthetic_connection(name="last"),
    ]
    runtime.connections[1].enabled = False
    snapshot = isolated_health.model_dump_json()
    monkeypatch.setattr(
        RuntimeSettingsStore,
        "load",
        lambda: RuntimeSettings.model_validate_json(snapshot),
    )
    monkeypatch.setattr("investos.core.llm._record_model_call", AsyncMock())
    assert _names(_routes(role, False)) == ["first", "connection-0", "last"]
    if role == "chat":
        assert (await model_choices())["automatic_now"] == ("synthetic/first-model")
    dispatched = []

    async def accept(route, _timeout):
        dispatched.append(route.name if route is not None else None)
        return {"ok": True}

    result = await _with_failover(accept, role=role, public=False)
    assert result == {"ok": True}
    assert dispatched == ["first"]
    assert answered_by.get()[0] == "first"


def test_a_chosen_connection_goes_first_even_if_set_for_other_work(
    isolated_health,  # noqa: F811
):
    isolated_health.llm.connections += [
        synthetic_connection(name="a"),
        synthetic_connection(name="bulk-only", roles=("bulk",)),
    ]
    token = chosen_route.set("bulk-only")
    try:
        assert _names(_routes("chat", False)) == ["bulk-only", "connection-0", "a"]
    finally:
        chosen_route.reset(token)


def test_a_choice_that_may_not_see_private_context_is_not_sent_it(
    isolated_health,  # noqa: F811
):
    isolated_health.llm.connections += [
        synthetic_connection(name="public-only", private_context=False)
    ]
    token = chosen_route.set("public-only")
    try:
        assert _names(_routes("chat", False)) == ["connection-0"]
        assert _names(_routes("chat", True)) == ["public-only", "connection-0"]
    finally:
        chosen_route.reset(token)


async def test_the_choices_list_marks_what_chat_can_use(isolated_health):  # noqa: F811
    from investos.api.routes.agent import model_choices

    isolated_health.llm.connections += [
        synthetic_connection(name="private"),
        synthetic_connection(name="public-only", private_context=False),
    ]
    result = await model_choices()
    keys = [item["key"] for item in result["choices"]]
    assert keys == ["connection-0", "private", "public-only"]
    public = next(item for item in result["choices"] if item["key"] == "public-only")
    assert public["available"] is False and public["private_context"] is False
    # Each choice carries its health as Settings shows it, so Chat can use
    # the same words.
    assert all(item["health"]["name"] == item["key"] for item in result["choices"])


async def test_automatic_ignores_manual_only_routes_and_checks_the_chat_model(
    isolated_health,
):
    from investos.api.routes.agent import model_choices

    runtime = isolated_health.llm
    chat = synthetic_connection(name="chat-only", roles=("chat",))
    runtime.connections = [
        chat,
        synthetic_connection(name="bulk-only", roles=("bulk",)),
    ]
    result = await model_choices()
    assert result["automatic_now"] == "synthetic/chat-only-model"

    token = active_connection.set(chat)
    try:
        key, provider = ProviderHealthStore.configuration("nvidia_nim", chat.model)
    finally:
        active_connection.reset(token)
    ProviderHealthStore.failed(key, provider, httpx.ReadTimeout("synthetic timeout"))
    result = await model_choices()
    assert result["automatic_now"] is None
    first, manual = result["choices"]
    assert first["key"] == "chat-only" and not first["available"]
    assert manual["available"] and manual["key"] == "bulk-only"


async def test_unusable_connection_reports_config_instead_of_historical_failure(
    isolated_health,
):
    from investos.api.routes.agent import model_choices

    connection = synthetic_connection(name="local-while-off")
    connection.provider = "ollama"
    connection.model = "synthetic:9b"
    runtime = isolated_health.llm
    runtime.allow_local_models = False
    runtime.connections = [connection]
    token = active_connection.set(connection)
    try:
        key, provider = ProviderHealthStore.configuration("ollama", connection.model)
        ProviderHealthStore.failed(key, provider, httpx.ReadTimeout("old failure"))
    finally:
        active_connection.reset(token)
    saved = next(
        choice
        for choice in (await model_choices())["choices"]
        if choice["key"] == connection.name
    )
    assert saved["state"] == "waiting_for_config"
    assert saved["configuration_issue"] == "local_models_disabled"
    assert saved["failure_code"] is None and saved["next_probe_at"] is None
    assert not saved["available"]


async def test_automatic_skips_a_recovering_connection_with_a_work_lease(
    isolated_health,
):
    from investos.api.routes.agent import model_choices

    connection = synthetic_connection(name="trial-busy")
    runtime = isolated_health.llm
    main = runtime.connections[0]
    runtime.connections = [connection, main]
    token = active_connection.set(connection)
    try:
        key, provider = ProviderHealthStore.configuration(
            "nvidia_nim", connection.model
        )
        ProviderHealthStore.failed(
            key, provider, httpx.ReadTimeout("synthetic timeout")
        )
    finally:
        active_connection.reset(token)
    registry = ProviderHealthStore._read()
    registry.records[key].state = "recovering"
    registry.records[key].lease_until = datetime.now(UTC) + timedelta(minutes=1)
    ProviderHealthStore._write(registry)

    result = await model_choices()
    assert result["automatic_now"] == main.model
    assert result["choices"][0]["key"] == connection.name
    assert result["choices"][0]["available"] is False


async def test_local_ollama_offers_its_cloud_models(isolated_health):
    """Ollama serves ``name:cloud`` models through a signed-in local Ollama,
    so a cloud tag is not a configuration problem; Ollama says when it cannot."""
    import httpx as _httpx

    from investos.core.llm import _resolve_ollama_model, connection_configuration_issue

    connection = synthetic_connection(name="cloud-via-local")
    connection.provider = "ollama"
    connection.model = "deepseek-v4.1-flash:cloud"
    assert connection_configuration_issue(connection, local_allowed=True) is None

    def tags(request):
        return _httpx.Response(200, json={"models": [{"name": "small:9b"}]})

    async with _httpx.AsyncClient(
        transport=_httpx.MockTransport(tags), base_url="http://ollama.test"
    ) as client:
        assert (
            await _resolve_ollama_model(client, "deepseek-v4.1-flash:cloud")
            == "deepseek-v4.1-flash:cloud"
        )
        assert await _resolve_ollama_model(client, "small:9b") == "small:9b"


async def test_background_work_starts_on_a_connection_with_room(
    isolated_health, monkeypatch  # noqa: F811
):
    from investos.core.llm import _interactive_call, _limiter_for, _with_failover

    runtime = isolated_health.llm
    runtime.connections = [
        synthetic_connection(name="first"),
        synthetic_connection(name="second"),
        synthetic_connection(name="third"),
    ]
    for connection in runtime.connections:
        connection.max_concurrency = 1
    monkeypatch.setattr("investos.core.llm._connection_limiters", {})
    monkeypatch.setattr("investos.core.llm._record_model_call", AsyncMock())
    dispatched = []

    async def accept(route, _timeout):
        dispatched.append(route.name)
        return {"ok": True}

    async def dispatch(*, interactive=False):
        token = _interactive_call.set(interactive)
        try:
            await _with_failover(accept, role="bulk", public=False)
        finally:
            _interactive_call.reset(token)
        return dispatched.pop()

    first, second, third = (_limiter_for(c) for c in runtime.connections)
    assert await dispatch() == "first"  # room everywhere: the owner's order

    await first._take_slot()
    assert await dispatch() == "second"  # the first is busy
    assert await dispatch(interactive=True) == "first"  # someone waits: his order

    token = active_connection.set(runtime.connections[1])
    key, provider = ProviderHealthStore.configuration()
    active_connection.reset(token)
    ProviderHealthStore.failed(key, provider, httpx.ReadTimeout("synthetic"))
    assert await dispatch() == "third"  # a cooling connection has no room

    await third._take_slot()
    assert await dispatch() == "first"  # all busy: wait in the owner's order
    first.release()
    third.release()
