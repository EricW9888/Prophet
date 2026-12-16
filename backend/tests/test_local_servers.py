"""Prophet runs a local model server while its connection is on, and stops it."""

import socket
import subprocess
import sys
import time

import pytest

from investos.core import local_servers
from investos.services.runtime_settings import (
    LLMConnection,
    LLMRuntimeSettings,
    RuntimeSettingsStore,
)

# A stand-in for a model server: listens on the port it is given until stopped.
LISTENER = (
    "import socket, sys, time\n"
    "s = socket.socket(); s.bind(('127.0.0.1', int(sys.argv[1]))); s.listen()\n"
    "time.sleep(600)\n"
)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def listening(port: int) -> bool:
    return local_servers._listening(("127.0.0.1", port))


def wait_for(condition, seconds: float = 20.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return False


def llm(port: int, *, command: str, enabled: bool = True, local: bool = True):
    return LLMRuntimeSettings(
        allow_local_models=local,
        connections=[
            LLMConnection(
                name="local-1",
                base_url=f"http://127.0.0.1:{port}/v1",
                model="synthetic",
                enabled=enabled,
                server_command=command,
            ),
            LLMConnection(
                name="hosted", base_url="https://api.example.com/v1", model="m"
            ),
        ],
    )


@pytest.fixture
def servers(tmp_path, monkeypatch):
    monkeypatch.setattr(local_servers, "LOG_DIR", tmp_path)
    yield
    local_servers.stop_local_servers()
    local_servers._given_up.clear()
    local_servers._external.clear()


def listener_command(tmp_path, port: int) -> str:
    script = tmp_path / "listener.py"
    script.write_text(LISTENER, encoding="utf-8")
    return subprocess.list2cmdline([sys.executable, str(script), str(port)])


def test_a_server_runs_while_its_connection_is_on_and_stops_when_it_is_off(
    servers, tmp_path
):
    port = free_port()
    command = listener_command(tmp_path, port)

    local_servers.sync_local_servers(llm(port, command=command))
    assert wait_for(lambda: listening(port))
    assert local_servers.server_status("local-1") == "running"
    process = local_servers._servers["local-1"].process

    local_servers.sync_local_servers(llm(port, command=command, enabled=False))
    assert process.poll() is not None
    assert not listening(port)
    assert local_servers.server_status("local-1") is None

    # Local models turned off stops it as well.
    local_servers.sync_local_servers(llm(port, command=command))
    assert wait_for(lambda: listening(port))
    local_servers.sync_local_servers(llm(port, command=command, local=False))
    assert not listening(port)


def test_a_server_that_keeps_exiting_is_restarted_three_times_then_left(
    servers, tmp_path
):
    port = free_port()
    exits = subprocess.list2cmdline([sys.executable, "-c", "pass"])

    local_servers.sync_local_servers(llm(port, command=exits))

    assert wait_for(lambda: local_servers.server_status("local-1") == "gave_up")
    # A saved change to the command lets Prophet try again.
    command = listener_command(tmp_path, port)
    local_servers.sync_local_servers(llm(port, command=command))
    assert wait_for(lambda: listening(port))


def test_a_server_prophet_did_not_start_is_left_alone(servers, tmp_path):
    port = free_port()
    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        local_servers.sync_local_servers(
            llm(port, command=listener_command(tmp_path, port))
        )
        assert local_servers.server_status("local-1") == "external"
        assert "local-1" not in local_servers._servers
        local_servers.sync_local_servers(llm(port, command="", enabled=False))
        assert listening(port)


def test_only_a_local_connection_may_carry_a_start_command():
    from investos.schemas.integrations import (
        LLMConnectionUpdate,
        LLMIntegrationSettingsUpdate,
    )

    def update(base_url):
        return LLMIntegrationSettingsUpdate(
            connections=[
                LLMConnectionUpdate(
                    name="c",
                    base_url=base_url,
                    model="m",
                    api_key="k",
                    server_command="server --port 8080",
                )
            ]
        )

    with pytest.raises(ValueError, match="only at an address on this computer"):
        RuntimeSettingsStore._update_llm(
            LLMRuntimeSettings(), update("https://api.example.com/v1")
        )
    saved = RuntimeSettingsStore._update_llm(
        LLMRuntimeSettings(), update("http://127.0.0.1:8080/v1")
    )
    assert saved.connections[0].server_command == "server --port 8080"


def test_changing_the_start_command_withdraws_the_running_calls():
    before = llm(8080, command="server --one")
    after = llm(8080, command="server --two")
    assert RuntimeSettingsStore._connections_withdrawn(before, after) == {"local-1"}


def test_a_start_command_cannot_be_changed_while_the_api_is_open_to_the_network(
    monkeypatch,
):
    from investos.schemas.integrations import (
        LLMConnectionUpdate,
        LLMIntegrationSettingsUpdate,
    )
    from investos.services import runtime_settings

    monkeypatch.setattr(runtime_settings.settings, "API_ALLOW_NON_LOOPBACK", True)
    update = LLMIntegrationSettingsUpdate(
        connections=[
            LLMConnectionUpdate(
                name="c",
                base_url="http://127.0.0.1:8080/v1",
                model="m",
                server_command="server --port 8080",
            )
        ]
    )
    with pytest.raises(ValueError, match="from this computer alone"):
        RuntimeSettingsStore._update_llm(LLMRuntimeSettings(), update)
    # A save that leaves the command as it was still goes through.
    current = LLMRuntimeSettings(
        connections=[
            LLMConnection(
                name="c",
                base_url="http://127.0.0.1:8080/v1",
                model="m",
                server_command="server --port 8080",
            )
        ]
    )
    assert RuntimeSettingsStore._update_llm(current, update).connections


SLOW_LISTENER = (
    "import socket, sys, time\n"
    "time.sleep(1.5)\n"
    "s = socket.socket(); s.bind(('127.0.0.1', int(sys.argv[1]))); s.listen()\n"
    "time.sleep(600)\n"
)


def test_a_started_server_is_announced_once_it_listens(servers, tmp_path, monkeypatch):
    port = free_port()
    script = tmp_path / "slow.py"
    script.write_text(SLOW_LISTENER, encoding="utf-8")
    announced = []
    monkeypatch.setattr(
        local_servers, "_ready", lambda name: announced.append((name, listening(port)))
    )

    local_servers.sync_local_servers(
        llm(
            port,
            command=subprocess.list2cmdline([sys.executable, str(script), str(port)]),
        )
    )

    assert announced == []
    assert wait_for(lambda: announced)
    assert announced == [("local-1", True)]


def test_a_listening_server_ends_only_an_unreachable_wait(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    import httpx

    from investos.core.llm import active_connection
    from investos.core.provider_health import (
        ProviderHealthStore,
        _connection_provider,
        server_ready,
    )

    monkeypatch.setattr(
        ProviderHealthStore, "_path", staticmethod(lambda: tmp_path / "health.json")
    )
    connection = llm(8080, command="server").connections[0]
    token = active_connection.set(connection)
    try:
        key, provider = ProviderHealthStore.configuration(
            _connection_provider(connection), connection.model
        )
    finally:
        active_connection.reset(token)

    def fail_with(exc):
        ProviderHealthStore.failed(key, provider, exc)
        registry = ProviderHealthStore._read()
        registry.records[key].next_probe_at = datetime.now(UTC) + timedelta(hours=1)
        ProviderHealthStore._write(registry)

    fail_with(httpx.ConnectError("refused"))
    assert not ProviderHealthStore.trial_due(ProviderHealthStore._read().records[key])
    assert server_ready(connection) is True
    assert ProviderHealthStore.trial_due(ProviderHealthStore._read().records[key])

    request = httpx.Request("POST", "http://127.0.0.1:8080/v1/chat/completions")
    fail_with(
        httpx.HTTPStatusError(
            "bad key", request=request, response=httpx.Response(401, request=request)
        )
    )
    assert server_ready(connection) is False
    assert not ProviderHealthStore.trial_due(ProviderHealthStore._read().records[key])
