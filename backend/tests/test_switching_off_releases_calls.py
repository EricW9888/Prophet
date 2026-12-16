"""Switching a connection off stops the calls still running on it."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

import investos.core.llm as llm_module
from investos.core.llm import _with_failover
from investos.core.provider_health import (
    ConnectionWithdrawn,
    LLMProviderCooldownError,
    withdraw_calls,
    work_in_progress,
)
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection


@pytest.fixture
def two_connections(isolated_health, monkeypatch):  # noqa: F811
    isolated_health.llm.connections = [
        synthetic_connection(name="slow"),
        synthetic_connection(name="next"),
    ]
    snapshot = isolated_health.model_dump_json()
    monkeypatch.setattr(
        RuntimeSettingsStore,
        "load",
        lambda: RuntimeSettings.model_validate_json(snapshot),
    )
    monkeypatch.setattr("investos.core.llm._record_model_call", AsyncMock())


async def _running_at(name: str) -> None:
    for _ in range(200):
        if work_in_progress(name):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"no call started at {name}")


async def test_a_withdrawn_call_stops_and_its_work_moves_to_the_next_connection(
    two_connections,
):
    stopped = []

    async def answer(route, _timeout):
        if route.name == "slow":
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                stopped.append(route.name)
                raise
        return {"answered_by": route.name}

    work = asyncio.create_task(_with_failover(answer, role="bulk", public=False))
    await _running_at("slow")
    assert withdraw_calls({"slow"}) == 1
    result = await asyncio.wait_for(work, timeout=5)
    # The request itself was stopped, so the server is no longer asked.
    assert stopped == ["slow"]
    assert result == {"answered_by": "next"}
    assert not work.cancelled()
    assert not work_in_progress("slow")


async def test_cancelling_the_work_itself_still_cancels_it(two_connections):
    async def answer(route, _timeout):
        await asyncio.sleep(60)

    work = asyncio.create_task(_with_failover(answer, role="bulk", public=False))
    await _running_at("slow")
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await work
    assert not work_in_progress("slow")


def test_which_settings_changes_withdraw_a_connection(isolated_health):  # noqa: F811
    before = isolated_health.llm.model_copy(deep=True)
    before.connections = [
        synthetic_connection(name=name)
        for name in ("kept", "off", "removed", "repointed", "was-off")
    ]
    before.connections[4].enabled = False
    after = before.model_copy(deep=True)
    after.connections[1].enabled = False
    after.connections[3].model = "another-model"
    after.connections[4].enabled = True
    del after.connections[2]
    assert RuntimeSettingsStore._connections_withdrawn(before, after) == {
        "off",
        "removed",
        "repointed",
    }


async def test_resetting_settings_stops_calls_on_every_connection(
    two_connections, monkeypatch
):
    monkeypatch.setattr(RuntimeSettingsStore, "save", lambda runtime: None)
    released = AsyncMock(return_value=[])
    monkeypatch.setattr(
        "investos.services.runtime_settings.release_local_models", released
    )

    tried = []

    async def answer(route, _timeout):
        tried.append(route.name)
        if route.name == "slow":
            await asyncio.sleep(60)
        return {"answered_by": route.name}

    work = asyncio.create_task(_with_failover(answer, role="bulk", public=False))
    await _running_at("slow")
    await RuntimeSettingsStore.reset()
    # The reset withdrew the other connection too, so it is not tried.
    with pytest.raises(ConnectionWithdrawn):
        await asyncio.wait_for(work, timeout=5)
    assert tried == ["slow"]
    assert not work_in_progress("slow")
    released.assert_awaited_once()


async def test_work_still_on_its_way_skips_a_connection_switched_off(
    two_connections,
):
    """A call fixes its list of connections when it starts. One switched off
    while the call waits on an earlier connection is not tried afterwards."""
    tried = []

    async def answer(route, _timeout):
        tried.append(route.name)
        if route.name == "slow":
            withdraw_calls({"next"})
            raise httpx.ConnectError("refused")
        return {"answered_by": route.name}

    with pytest.raises(httpx.ConnectError):
        await _with_failover(answer, role="bulk", public=False)
    assert tried == ["slow"]


async def test_work_with_every_connection_switched_off_waits(two_connections):
    async def answer(route, _timeout):
        raise AssertionError(f"{route.name} was switched off")

    real_routes = llm_module._routes

    def routes_then_switch_off(*args, **kwargs):
        routes = real_routes(*args, **kwargs)
        withdraw_calls({route.name for route in routes})
        return routes

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(llm_module, "_routes", routes_then_switch_off)
        with pytest.raises(LLMProviderCooldownError, match="switched off"):
            await _with_failover(answer, role="bulk", public=False)


async def test_a_connection_switched_off_before_the_work_began_is_not_skipped_later(
    two_connections,
):
    """Settings decide which connections new work uses; an old withdrawal of a
    connection that is on again does not hide it."""
    withdraw_calls({"slow"})

    async def answer(route, _timeout):
        return {"answered_by": route.name}

    assert await _with_failover(answer, role="bulk", public=False) == {
        "answered_by": "slow"
    }
