from __future__ import annotations

import importlib.util
import ipaddress
import json
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "prophet.py"
SPEC = importlib.util.spec_from_file_location("prophet_launcher", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
prophet = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = prophet
SPEC.loader.exec_module(prophet)


def probe(state: prophet.ServiceState, *, name: str = "Backend"):
    port = 8000 if name == "Backend" else 3000
    return prophet.ServiceProbe(
        name=name,
        url=f"http://127.0.0.1:{port}",
        port=port,
        state=state,
    )


def test_probe_service_prefers_health_over_an_open_port():
    result = prophet.probe_service(
        "Backend",
        "http://127.0.0.1:8000/health",
        8000,
        ready_check=lambda _url: True,
        port_check=lambda _port: True,
    )

    assert result.state is prophet.ServiceState.READY


def test_probe_service_distinguishes_unknown_listener_from_down_service():
    occupied = prophet.probe_service(
        "Frontend",
        "http://127.0.0.1:3000",
        3000,
        ready_check=lambda _url: False,
        port_check=lambda _port: True,
    )
    down = prophet.probe_service(
        "Frontend",
        "http://127.0.0.1:3000",
        3000,
        ready_check=lambda _url: False,
        port_check=lambda _port: False,
    )

    assert occupied.state is prophet.ServiceState.PORT_OCCUPIED
    assert down.state is prophet.ServiceState.DOWN


class FakeConnection:
    def __init__(self, response: bytes):
        self.response = response
        self.sent = b""

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def sendall(self, data: bytes):
        self.sent += data

    def recv(self, _size: int) -> bytes:
        return self.response


def test_database_probe_requires_a_postgresql_protocol_response(monkeypatch):
    postgres = FakeConnection(b"R")
    monkeypatch.setattr(
        prophet.socket, "create_connection", lambda *_args, **_kwargs: postgres
    )

    assert prophet.postgres_ready(
        "localhost", 5432, user="investos", database="investos"
    )
    assert b"user\x00investos\x00database\x00investos\x00" in postgres.sent

    unrelated = FakeConnection(b"H")
    monkeypatch.setattr(
        prophet.socket, "create_connection", lambda *_args, **_kwargs: unrelated
    )
    assert not prophet.postgres_ready(
        "localhost", 5432, user="investos", database="investos"
    )


def test_ensure_env_file_creates_an_ignored_local_password(tmp_path: Path):
    (tmp_path / ".env.example").write_text(
        "POSTGRES_PASSWORD=replace-with-a-local-password\n",
        encoding="utf-8",
    )

    assert prophet.ensure_env_file(tmp_path) is True

    generated = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "replace-with-a-local-password" not in generated
    assert generated.startswith("POSTGRES_PASSWORD=")
    assert len(generated.strip().split("=", 1)[1]) >= 32
    assert prophet.ensure_env_file(tmp_path) is False


def test_digest_paths_changes_with_input_content(tmp_path: Path, monkeypatch):
    source = tmp_path / "source.txt"
    source.write_text("before", encoding="utf-8")
    monkeypatch.setattr(prophet, "ROOT", tmp_path)

    before = prophet.digest_paths((source,))
    source.write_text("after", encoding="utf-8")

    assert prophet.digest_paths((source,)) != before


def test_unknown_port_listener_blocks_startup_before_process_replacement():
    probes = (
        probe(prophet.ServiceState.PORT_OCCUPIED),
        probe(prophet.ServiceState.DOWN, name="Frontend"),
    )

    with pytest.raises(prophet.StartupError, match="will not stop an unknown process"):
        prophet.ensure_ports_available(probes)


def test_running_stack_is_idempotent_and_skips_bootstrap(monkeypatch):
    probes = (
        probe(prophet.ServiceState.READY),
        probe(prophet.ServiceState.READY, name="Frontend"),
    )
    opened: list[str] = []
    monkeypatch.setattr(prophet, "current_probes", lambda: probes)
    monkeypatch.setattr(
        prophet,
        "bootstrap",
        lambda **_kwargs: pytest.fail("bootstrap should not run for a ready stack"),
    )
    monkeypatch.setattr(prophet.webbrowser, "open", opened.append)

    prophet.start(development=False, open_browser=True)

    assert opened == [prophet.APP_URL]


@pytest.mark.parametrize("first_identity", [None, "b" * 32])
def test_ready_services_wait_for_their_own_launcher_identity(
    monkeypatch, first_identity
):
    instance = "a" * 32
    identities = iter((instance, first_identity, instance, instance))
    sleeps = []
    monkeypatch.setattr(
        prophet,
        "current_probes",
        lambda: (
            probe(prophet.ServiceState.READY),
            probe(prophet.ServiceState.READY, name="Frontend"),
        ),
    )
    monkeypatch.setattr(
        prophet, "runtime_identity", lambda _url: ("c" * 64, next(identities))
    )
    monkeypatch.setattr(prophet.time, "sleep", sleeps.append)

    prophet.wait_for_services([], expected_instance=instance)

    assert sleeps == [1]
    assert next(identities, None) is None


def test_owner_control_authenticates_shutdown_on_a_real_socket(tmp_path, monkeypatch):
    path = tmp_path / "launcher.json"
    instance = "a" * 32
    monkeypatch.setattr(prophet, "CONTROL_PATH", path)
    control = prophet.LauncherControl(instance)
    record = json.loads(path.read_text(encoding="utf-8"))
    monkeypatch.setattr(prophet, "runtime_identity", lambda _url: ("b" * 64, instance))
    stopped = False
    monkeypatch.setattr(prophet, "port_open", lambda _port: not stopped)

    def accept():
        nonlocal stopped
        stopped = control.stop_requested()
        if stopped:
            control.close()
        return stopped

    try:
        with ThreadPoolExecutor() as pool:
            wrong = pool.submit(accept)
            with socket.create_connection(("127.0.0.1", record["port"])) as client:
                client.sendall(("c" * 32 + " " + "d" * 64 + "\n").encode())
            assert not wrong.result(timeout=2)

            right = pool.submit(accept)
            prophet.request_owned_stop()
            assert right.result(timeout=2)
    finally:
        control.close()
    assert not path.exists()


def test_stale_record_cannot_contact_an_unowned_listener(tmp_path, monkeypatch):
    path = tmp_path / "launcher.json"
    path.write_text(
        json.dumps({"instance": "a" * 32, "secret": "b" * 64, "port": 12345}),
        encoding="utf-8",
    )
    monkeypatch.setattr(prophet, "CONTROL_PATH", path)
    monkeypatch.setattr(prophet, "port_open", lambda _port: True)
    monkeypatch.setattr(prophet, "runtime_identity", lambda _url: (None, None))
    monkeypatch.setattr(
        prophet.socket,
        "create_connection",
        lambda *args, **kwargs: pytest.fail("Unknown listener was contacted"),
    )

    with pytest.raises(prophet.StartupError, match="Cannot verify ownership"):
        prophet.request_owned_stop()


def test_status_compares_live_identity_with_checkout_without_inventing_versions(
    monkeypatch, capsys
):
    monkeypatch.setattr(
        prophet,
        "current_probes",
        lambda: (
            probe(prophet.ServiceState.READY),
            probe(prophet.ServiceState.READY, name="Frontend"),
        ),
    )
    monkeypatch.setattr(
        prophet,
        "runtime_identity",
        lambda url: (
            ("a" * 64, "b" * 32) if url == prophet.BACKEND_HEALTH_URL else (None, None)
        ),
    )
    monkeypatch.setattr(prophet, "backend_build_digest", lambda: "c" * 64)
    assert prophet.print_status() == 0
    output = capsys.readouterr().out
    assert "differs from checkout" in output
    assert "Running build unknown" in output


def test_launcher_has_no_implicit_local_model_prerequisite():
    assert {item.command for item in prophet.PREREQUISITES} == {
        "node",
        "npm",
    }


def test_backend_uses_the_loopback_socket_peer_not_forwarded_client_headers():
    command = prophet.backend_command()

    assert command[-1] == "--no-proxy-headers"
    assert command[command.index("--host") + 1] == "127.0.0.1"


def test_backend_keeps_idle_connections_longer_than_the_proxy():
    command = prophet.backend_command()

    # Longer than Node's 5-second idle keep-alive, so the proxy closes first.
    assert int(command[command.index("--timeout-keep-alive") + 1]) > 5


def test_frontend_environment_receives_only_its_remote_access_setting():
    result = prophet.frontend_process_environment(
        {
            "PROPHET_REMOTE_ACCESS_USER": "owner@example.com",
            "POSTGRES_PASSWORD": "database-secret",
            "NVIDIA_API_KEY": "provider-secret",
        },
        {"PATH": "/usr/bin"},
    )

    assert result == {
        "PATH": "/usr/bin",
        "PROPHET_REMOTE_ACCESS_USER": "owner@example.com",
    }


def test_process_environment_overrides_remote_access_file_setting():
    result = prophet.frontend_process_environment(
        {"PROPHET_REMOTE_ACCESS_USER": "file@example.com"},
        {
            "PATH": "/usr/bin",
            "PROPHET_REMOTE_ACCESS_USER": "process@example.com",
        },
    )

    assert result["PROPHET_REMOTE_ACCESS_USER"] == "process@example.com"


def test_database_defaults_match_the_local_ipv4_loopback_contract(monkeypatch):
    from investos.config import Settings

    monkeypatch.delenv("POSTGRES_SERVER", raising=False)
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    backend = Settings(_env_file=None, POSTGRES_PASSWORD="synthetic")
    example = prophet.env_values(SCRIPT_PATH.parents[1] / ".env.example")
    host, port = prophet.configured_database_endpoint({})
    assert host == backend.POSTGRES_SERVER == example["POSTGRES_SERVER"]
    address = ipaddress.ip_address(host)
    assert address.version == 4 and address.is_loopback
    assert port == int(backend.POSTGRES_PORT) == int(example["POSTGRES_PORT"])


def test_configured_database_endpoint_validates_port():
    assert prophet.configured_database_endpoint(
        {"POSTGRES_SERVER": "db.internal", "POSTGRES_PORT": "5544"}
    ) == ("db.internal", 5544)
    assert prophet.configured_database_endpoint({"POSTGRES_SERVER": "::1"}) == (
        "::1",
        5432,
    )
    assert prophet.configured_database_endpoint({"POSTGRES_SERVER": "localhost"}) == (
        "localhost",
        5432,
    )

    with pytest.raises(prophet.StartupError, match="must be an integer"):
        prophet.configured_database_endpoint({"POSTGRES_PORT": "not-a-port"})


def test_existing_database_does_not_require_or_start_docker(monkeypatch, capsys):
    values = {"POSTGRES_SERVER": "localhost", "POSTGRES_PORT": "5432"}
    monkeypatch.setattr(
        prophet,
        "probe_database",
        lambda _values: prophet.DatabaseProbe(
            host="localhost", port=5432, state=prophet.DatabaseState.READY
        ),
    )
    monkeypatch.setattr(
        prophet,
        "command_path",
        lambda command: pytest.fail(f"looked up {command} after database was ready"),
    )

    prophet.ensure_database_ready(values)

    assert capsys.readouterr().out == "Using PostgreSQL at localhost:5432.\n"


def test_unavailable_remote_database_is_not_replaced_with_local_compose(monkeypatch):
    values = {"POSTGRES_SERVER": "db.internal", "POSTGRES_PORT": "5432"}
    monkeypatch.setattr(
        prophet,
        "probe_database",
        lambda _values: prophet.DatabaseProbe(
            host="db.internal", port=5432, state=prophet.DatabaseState.DOWN
        ),
    )

    with pytest.raises(prophet.StartupError, match="db.internal:5432 is unavailable"):
        prophet.ensure_database_ready(values)


def test_non_postgres_database_port_is_reported_before_compose(monkeypatch):
    values = {"POSTGRES_SERVER": "localhost", "POSTGRES_PORT": "5432"}
    monkeypatch.setattr(
        prophet,
        "probe_database",
        lambda _values: prophet.DatabaseProbe(
            host="localhost",
            port=5432,
            state=prophet.DatabaseState.PORT_OCCUPIED,
        ),
    )

    with pytest.raises(prophet.StartupError, match="not PostgreSQL"):
        prophet.ensure_database_ready(values)


def test_docker_ready_does_not_restart_desktop(monkeypatch):
    def run(args, **kwargs):
        assert args == ["docker", "info"]
        assert kwargs["timeout"] > 0
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(prophet.subprocess, "run", run)
    prophet.ensure_docker_ready("docker")


@pytest.mark.parametrize("initial_timeout", [False, True])
def test_local_database_start_brings_up_docker_before_compose(
    monkeypatch, initial_timeout
):
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(
        prophet,
        "probe_database",
        lambda _: prophet.DatabaseProbe("127.0.0.1", 5432, prophet.DatabaseState.DOWN),
    )
    monkeypatch.setattr(prophet, "command_path", lambda command: command)
    calls = []

    def run(args, **kwargs):
        calls.append(args[1:])
        if args[1:] == ["info"] and len(calls) == 1:
            if initial_timeout:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return subprocess.CompletedProcess(args, 1)
        return subprocess.CompletedProcess(args, 0, stdout="desktop-linux\n")

    def database_ready(docker):
        calls.append(["wait for PostgreSQL"])

    monkeypatch.setattr(prophet.subprocess, "run", run)
    monkeypatch.setattr(prophet, "wait_for_database", database_ready)
    prophet.ensure_database_ready({})
    assert calls == [
        ["info"],
        ["context", "show"],
        ["desktop", "start", "--timeout", "120"],
        ["info"],
        ["compose", "up", "-d", "db"],
        ["wait for PostgreSQL"],
    ]


@pytest.mark.parametrize(
    ("platform", "context", "host"),
    [
        ("win32", "team-engine", None),
        ("win32", "default", "tcp://remote.example:2376"),
        ("linux", "default", None),
    ],
)
def test_docker_unavailable_does_not_switch_to_another_engine(
    monkeypatch, platform, context, host
):
    monkeypatch.setattr(prophet.sys, "platform", platform)
    if host is not None:
        monkeypatch.setenv("DOCKER_HOST", host)
    else:
        monkeypatch.delenv("DOCKER_HOST", raising=False)

    def run(args, **_):
        if args[1:] == ["info"]:
            return subprocess.CompletedProcess(args, 1)
        assert args[1:] == ["context", "show"]
        return subprocess.CompletedProcess(args, 0, stdout=context)

    monkeypatch.setattr(prophet.subprocess, "run", run)
    with pytest.raises(prophet.StartupError, match="selected engine is unavailable"):
        prophet.ensure_docker_ready("docker")


def test_desktop_command_success_still_requires_a_working_engine(monkeypatch):
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setattr(prophet.sys, "platform", "win32")

    def run(args, **_):
        return subprocess.CompletedProcess(
            args, 1 if args[1:] == ["info"] else 0, stdout="default\n"
        )

    monkeypatch.setattr(prophet.subprocess, "run", run)
    with pytest.raises(prophet.StartupError, match="still did not respond"):
        prophet.ensure_docker_ready("docker")


def test_doctor_requires_a_database_or_docker_before_first_start(
    tmp_path: Path, monkeypatch, capsys
):
    monkeypatch.setattr(prophet, "ROOT", tmp_path)
    monkeypatch.setattr(prophet, "missing_prerequisites", lambda: [])
    monkeypatch.setattr(prophet, "backend_python_path", lambda: tmp_path / "python")
    (tmp_path / "python").touch()
    monkeypatch.setattr(
        prophet,
        "probe_database",
        lambda _values=None: prophet.DatabaseProbe(
            host="localhost", port=5432, state=prophet.DatabaseState.DOWN
        ),
    )
    monkeypatch.setattr(prophet, "command_path", lambda _command: None)
    monkeypatch.setattr(prophet, "current_probes", lambda: ())

    assert prophet.print_doctor() == 1
    output = capsys.readouterr().out
    assert "Configuration: not created yet" in output
    assert "Install and start Docker" in output


def test_cli_defaults_to_stable_start():
    args = prophet.parse_args([])

    assert args.command == "start"
    assert args.dev is False
    assert args.no_open is False


@pytest.mark.parametrize("cached", [None, "old-lock", "current-lock"])
def test_bootstrap_verifies_existing_environment_against_lock(
    monkeypatch, tmp_path, cached
):
    interpreter = tmp_path / "python"
    interpreter.touch()
    commands = []
    cache = {"backend_dependencies": cached} if cached else {}
    monkeypatch.setattr(prophet, "require_supported_python", lambda: None)
    monkeypatch.setattr(prophet, "require_prerequisites", lambda: None)
    monkeypatch.setattr(prophet, "ensure_env_file", lambda: False)
    monkeypatch.setattr(prophet, "env_values", lambda: {})
    monkeypatch.setattr(prophet, "ensure_database_ready", lambda _: None)
    monkeypatch.setattr(prophet, "load_cache", lambda: cache)
    monkeypatch.setattr(prophet, "save_cache", lambda _: None)
    monkeypatch.setattr(prophet, "backend_python_path", lambda: interpreter)
    monkeypatch.setattr(prophet, "backend_dependency_digest", lambda: "current-lock")
    monkeypatch.setattr(prophet, "frontend_dependency_digest", lambda: "frontend-lock")
    monkeypatch.setattr(prophet, "command_path", lambda name: name)
    monkeypatch.setattr(prophet, "command_starts", lambda command: True)
    monkeypatch.setattr(
        prophet, "run_command", lambda command, **_: commands.append(command)
    )

    prophet.bootstrap(development=True)

    assert (["poetry", "install", "--with", "dev"] in commands) is (
        cached != "current-lock"
    )
    assert cache["backend_dependencies"] == "current-lock"


def test_poetry_runs_from_pipx_when_its_command_is_blocked(monkeypatch, tmp_path):
    python = tmp_path / "venvs" / "poetry" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setenv("PIPX_HOME", str(tmp_path))
    monkeypatch.setattr(prophet, "command_path", lambda name: "C:/bin/poetry.exe")
    # The shim cannot start (blocked by policy); the signed Python can.
    monkeypatch.setattr(
        prophet, "command_starts", lambda command: command[0] == str(python)
    )

    assert prophet.poetry_command() == [str(python), "-m", "poetry"]


def test_poetry_uses_its_command_when_it_starts(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPX_HOME", str(tmp_path))
    monkeypatch.setattr(prophet, "command_path", lambda name: "/usr/bin/poetry")
    monkeypatch.setattr(prophet, "command_starts", lambda command: True)

    assert prophet.poetry_command() == ["/usr/bin/poetry"]


def test_no_runnable_poetry_means_none(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPX_HOME", str(tmp_path))
    monkeypatch.setattr(prophet, "command_path", lambda name: None)

    assert prophet.poetry_command() is None


def test_a_blocked_program_does_not_start(tmp_path):
    # A file that is not a program fails to start, as a blocked one does.
    assert prophet.command_starts([str(tmp_path / "missing.exe")]) is False


class _Exited:
    returncode = 3221225477  # 0xC0000005, an access violation

    def poll(self):
        return self.returncode


class _Running:
    returncode = None

    def poll(self):
        return None


class _Log:
    def __init__(self):
        self.written = b""

    def write(self, data):
        self.written += data

    def close(self):
        pass


def test_a_crashed_service_is_restarted_within_the_hourly_limit(tmp_path):
    started = []

    def start_again():
        started.append(True)
        return prophet.ChildProcess("Backend", _Running(), tmp_path / "b.log", _Log())

    crashed = prophet.ChildProcess(
        "Backend", _Exited(), tmp_path / "b.log", _Log(), restart=start_again
    )
    children = [crashed]
    restarts: dict[str, list[float]] = {}
    assert prophet.restart_child(children, crashed, restarts, now=100.0)
    assert started == [True] and children[0] is not crashed
    assert children[0].restart is start_again
    assert b"restarting (1 of 3 this hour)" in crashed.log_handle.written

    # A crash loop is not hidden: past the limit the launcher stops as before.
    restarts["Backend"] = [101.0, 102.0, 103.0]
    again = prophet.ChildProcess(
        "Backend", _Exited(), tmp_path / "b.log", _Log(), restart=start_again
    )
    assert not prophet.restart_child([again], again, restarts, now=104.0)
    # An hour later the budget is available again.
    assert prophet.restart_child([again], again, restarts, now=104.0 + 3600)


def test_the_launcher_reclaims_its_window_after_a_restart(tmp_path, monkeypatch):
    claimed = []
    monkeypatch.setattr(prophet, "present_as_prophet", lambda: claimed.append(True))

    def start_again():
        return prophet.ChildProcess("Frontend", _Running(), tmp_path / "f.log", _Log())

    crashed = prophet.ChildProcess(
        "Frontend", _Exited(), tmp_path / "f.log", _Log(), restart=start_again
    )
    assert prophet.restart_child([crashed], crashed, {}, now=1.0)
    assert claimed == [True]


def test_presenting_as_prophet_never_raises():
    # Without a console (CI, a service, another OS) it does what it can.
    done = prophet.present_as_prophet()
    assert isinstance(done, list)
    if sys.platform != "win32":
        assert done == []


def test_a_service_without_a_restart_recipe_still_stops_the_launcher(tmp_path):
    crashed = prophet.ChildProcess("Backend", _Exited(), tmp_path / "b.log", _Log())
    assert not prophet.restart_child([crashed], crashed, {}, now=1.0)


def test_backend_runs_on_the_selector_event_loop():
    command = prophet.backend_command()
    assert command[command.index("--loop") + 1] == "asyncio:SelectorEventLoop"


def test_a_desktop_shortcut_starts_prophet_with_its_own_icon(tmp_path, monkeypatch):
    if prophet.os.name == "nt":
        calls = []
        monkeypatch.setattr(
            prophet, "run_command", lambda command, **kwargs: calls.append(kwargs)
        )
        path = prophet.create_shortcut(tmp_path, python="C:/Python/python.exe")
        environment = calls[0]["environment"]
        assert path == tmp_path / "Prophet.lnk"
        assert environment["PROPHET_ICON"].endswith("prophet.ico")
        assert environment["PROPHET_ARGUMENTS"].endswith(
            'prophet.py" start --pause-on-error'
        )
        assert environment["PROPHET_PYTHON"] == "C:/Python/python.exe"
    else:
        path = prophet.create_shortcut(tmp_path, python="/usr/bin/python3")
        text = path.read_text(encoding="utf-8")
        assert "scripts/prophet.py" in text and text.rstrip().endswith(
            ("start --pause-on-error", "Terminal=true")
        )
        assert path.stat().st_mode & 0o111
    assert prophet.ICON_ICO.exists() and prophet.ICON_PNG.exists()


def test_the_start_hint_offers_a_shortcut_only_while_there_is_none(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(prophet, "desktop_dir", lambda: tmp_path)
    assert "shortcut" in prophet.shortcut_hint()
    prophet.shortcut_path(tmp_path).write_text("x", encoding="utf-8")
    assert prophet.shortcut_hint() is None


def test_a_failed_start_from_a_shortcut_waits_for_the_reader(tmp_path, monkeypatch):
    def fail(**kwargs):
        raise prophet.StartupError("Docker is not running.")

    monkeypatch.setattr(prophet, "MOVED_MARKER", tmp_path / "moved-away.json")
    monkeypatch.setattr(prophet, "start", fail)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda text="": prompts.append(text))

    class Terminal:
        @staticmethod
        def isatty():
            return True

    monkeypatch.setattr(prophet.sys, "stdin", Terminal())
    assert prophet.main(["start", "--pause-on-error"]) == 1
    assert prompts == ["\nPress Enter to close this window."]
    # Without the option, or without a terminal, nothing waits.
    assert prophet.main(["start"]) == 1
    monkeypatch.setattr(prophet.sys, "stdin", None)
    assert prophet.main(["start", "--pause-on-error"]) == 1
    assert len(prompts) == 1


def test_a_computer_whose_state_moved_away_does_not_start(
    tmp_path, monkeypatch, capsys
):
    marker = tmp_path / "moved-away.json"
    marker.write_text(
        json.dumps(
            {
                "archive": "prophet-state-20261209T210000Z.prophet",
                "exported_at": "2026-12-09T21:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(prophet, "MOVED_MARKER", marker)
    started = []
    monkeypatch.setattr(prophet, "start", lambda **kwargs: started.append(kwargs))

    assert prophet.main(["start", "--no-open"]) == 1
    assert started == []
    error = capsys.readouterr().err
    assert "moved to another computer on 2026-12-09 21:00 UTC" in error
    assert "import" in error and "--ignore-move" in error

    assert prophet.main(["start", "--no-open", "--ignore-move"]) == 0
    assert len(started) == 1


def test_a_computer_without_the_mark_starts_as_before(tmp_path, monkeypatch):
    monkeypatch.setattr(prophet, "MOVED_MARKER", tmp_path / "absent.json")
    started = []
    monkeypatch.setattr(prophet, "start", lambda **kwargs: started.append(kwargs))
    assert prophet.main(["--no-open"]) == 0
    assert len(started) == 1
    assert started[0]["development"] is False and started[0]["open_browser"] is False
    assert callable(started[0]["startup_complete"])


def test_export_and_import_go_to_the_state_transfer(tmp_path, monkeypatch):
    monkeypatch.setattr(prophet, "MOVED_MARKER", tmp_path / "moved-away.json")
    calls = []
    monkeypatch.setattr(prophet, "move_state", lambda *args: calls.append(args) or 0)
    assert prophet.main(["export", "--to", "out"]) == 0
    assert prophet.main(["import", "archive.prophet"]) == 0
    assert calls == [
        ("export", None, prophet.Path("out"), False),
        ("import", prophet.Path("archive.prophet"), None, False),
    ]


def test_start_and_restart_wait_for_a_state_transfer(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(prophet, "MOVED_MARKER", tmp_path / "moved-away.json")
    monkeypatch.setattr(
        prophet, "start", lambda **kwargs: pytest.fail("Started during import")
    )
    monkeypatch.setattr(
        prophet, "request_owned_stop", lambda: pytest.fail("Stopped during import")
    )
    with prophet.launcher_operation():
        assert prophet.main(["start", "--ignore-move"]) == 1
        assert prophet.main(["restart"]) == 1
        assert prophet.main(["export"]) == 1
    assert "A launch or state transfer owns this checkout" in capsys.readouterr().err
    assert not (tmp_path / "launcher-operation.lock").exists()


def test_start_can_follow_an_abrupt_launcher_exit(tmp_path, monkeypatch):
    marker = tmp_path / "moved-away.json"
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, runpy, sys\n"
            "from pathlib import Path\n"
            "operation = runpy.run_path(sys.argv[1])['launcher_operation']\n"
            "operation.__wrapped__.__globals__['MOVED_MARKER'] = Path(sys.argv[2])\n"
            "with operation():\n"
            "    os._exit(73)\n",
            str(SCRIPT_PATH),
            str(marker),
        ],
        timeout=30,
    )
    assert child.returncode == 73
    monkeypatch.setattr(prophet, "MOVED_MARKER", marker)
    started = []
    monkeypatch.setattr(prophet, "start", lambda **kwargs: started.append(kwargs))

    assert prophet.main(["start", "--no-open"]) == 0
    assert len(started) == 1


@pytest.mark.parametrize(("child_status", "expected_status"), [(0, 0), (2, 1), (73, 1)])
def test_import_preserves_its_reservation_after_an_unknown_child_exit(
    tmp_path, monkeypatch, capsys, child_status, expected_status
):
    monkeypatch.setattr(prophet, "MOVED_MARKER", tmp_path / "moved-away.json")
    monkeypatch.setattr(prophet, "require_supported_python", lambda: None)
    monkeypatch.setattr(prophet, "require_prerequisites", lambda: None)
    monkeypatch.setattr(prophet, "request_owned_stop", lambda: None)
    monkeypatch.setattr(prophet, "load_cache", dict)
    monkeypatch.setattr(prophet, "save_cache", lambda _cache: None)
    monkeypatch.setattr(
        prophet, "ensure_backend_dependencies", lambda _cache: Path(sys.executable)
    )
    reservation = tmp_path / "launcher-operation.lock"

    def run_transfer(command, **kwargs):
        assert reservation.read_text(encoding="utf-8").startswith("import (process ")
        return subprocess.CompletedProcess(command, child_status)

    monkeypatch.setattr(prophet.subprocess, "run", run_transfer)
    assert prophet.main(["import", str(tmp_path / "test.prophet")]) == expected_status
    if child_status == 73:
        assert reservation.is_file()
        monkeypatch.setattr(
            prophet,
            "start",
            lambda **kwargs: pytest.fail("Started after interrupted import"),
        )
        assert prophet.main(["start", "--ignore-move"]) == 1
        assert "Inspect the checkout" in capsys.readouterr().err
    else:
        assert not reservation.exists()
