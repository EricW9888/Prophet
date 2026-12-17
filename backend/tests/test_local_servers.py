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


def model_connection(tmp_path, **fields):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    program = tmp_path / "llama-server.exe"
    program.write_bytes(b"")
    values = {
        "name": "local-1",
        "base_url": "http://127.0.0.1:8091/v1",
        "model": "synthetic-model",
        "api_key": "synthetic-key",
        "server_model": str(model),
        "server_program": str(program),
        "server_options": '-c 65536 --ple "C:\\Model Files\\extra.gguf"',
        **fields,
    }
    return LLMConnection(**values), model, program


def test_prophet_builds_the_llama_server_command_from_the_connection(tmp_path):
    connection, model, program = model_connection(tmp_path)
    launch, address = local_servers.wanted(
        LLMRuntimeSettings(allow_local_models=True, connections=[connection])
    )["local-1"]

    assert address == ("127.0.0.1", 8091)
    command = launch.command
    text = command if isinstance(command, str) else subprocess.list2cmdline(command)
    for part in (str(program), str(model), "--host 127.0.0.1", "--port 8091"):
        assert part in text
    assert "--alias synthetic-model" in text
    assert f"--sleep-idle-seconds {local_servers.IDLE_RELEASE_SECONDS}" in text
    assert text.index(str(model)) < text.index("-c 65536")  # options come last
    # The key reaches the server another way, never on its command line.
    assert "synthetic-key" not in text
    assert launch.key == "synthetic-key"
    assert "synthetic-key" not in repr(launch)


def test_a_changed_key_or_option_restarts_the_server(tmp_path):
    connection, _, _ = model_connection(tmp_path)

    def launch(**changes):
        changed = connection.model_copy(update=changes)
        return local_servers.wanted(
            LLMRuntimeSettings(allow_local_models=True, connections=[changed])
        )["local-1"]

    assert launch() == launch()
    assert launch() != launch(api_key="another-key")
    assert launch() != launch(server_options="-c 32768")


def test_the_key_reaches_the_server_in_its_environment(servers, tmp_path):
    out = tmp_path / "seen.txt"
    script = tmp_path / "show_key.py"
    script.write_text(
        "import os, sys\n"
        "open(sys.argv[1], 'w').write(os.environ.get('LLAMA_API_KEY', ''))\n",
        encoding="utf-8",
    )
    launch = local_servers._Launch(
        (sys.executable, str(script), str(out)), "synthetic-key"
    )
    local_servers._launch("local-1", launch).wait(timeout=30)
    assert out.read_text() == "synthetic-key"


def test_settings_that_cannot_start_a_server_are_refused_in_words(tmp_path):
    connection, model, program = model_connection(tmp_path)
    problem = local_servers.local_server_problem

    assert problem(server_model=str(model), server_program=str(program)) is None
    assert "not found" in problem(server_model=str(tmp_path / "missing.gguf"))
    assert "not both" in problem(server_model=str(model), server_command="server")
    assert "need a model file" in problem(server_options="-c 4096")
    assert "program" in problem(
        server_model=str(model), server_program=str(tmp_path / "missing.exe")
    )


def test_a_model_file_is_saved_and_a_missing_one_refused(tmp_path):
    from investos.schemas.integrations import (
        LLMConnectionUpdate,
        LLMIntegrationSettingsUpdate,
    )

    _, model, program = model_connection(tmp_path)

    def update(path):
        return LLMIntegrationSettingsUpdate(
            connections=[
                LLMConnectionUpdate(
                    name="c",
                    base_url="http://127.0.0.1:8080/v1",
                    model="m",
                    api_key="k",
                    server_model=path,
                    server_program=str(program),
                    server_options=" -c 65536 ",
                )
            ]
        )

    saved = RuntimeSettingsStore._update_llm(LLMRuntimeSettings(), update(str(model)))
    assert saved.connections[0].server_model == str(model)
    assert saved.connections[0].server_options == "-c 65536"
    with pytest.raises(ValueError, match="was not found"):
        RuntimeSettingsStore._update_llm(
            LLMRuntimeSettings(), update(str(tmp_path / "gone.gguf"))
        )
