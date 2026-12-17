"""Run the local model servers that Prophet's connections name.

A connection to a model server on this computer may say how to start it: the
llama.cpp model file it serves, or, for any other server, the command that
starts it. For a model file Prophet builds the llama-server command itself:
the address and model name come from the connection, its key reaches the
server through llama.cpp's ``LLAMA_API_KEY``, its output goes to Prophet's log,
and only the options for that model (such as its context size) are the
user's. While that connection is on and local models are allowed, Prophet
keeps the server running: it starts it when Prophet starts or the connection
is switched on, and starts it again if it exits, at most three times an hour
(the launcher's rule for its own services). Switching the connection off,
removing it, changing its command or address, turning local models off, or
Prophet stopping stops the server.

That is how established local runners behave: Ollama, LM Studio and
llama-swap start a model when it is wanted and release it when it is not.
Between bursts of work the server's own idle setting frees the model, such as
llama.cpp's ``--sleep-idle-seconds``, as Ollama's ``keep_alive`` does.

A server Prophet did not start, such as one already listening at the
connection's address, is left alone. The server's own output goes to
``.prophet-local/runtime/model-server-<connection>.log``.
"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import signal
import socket
import subprocess  # nosec B404: starts the server command the owner saved
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from investos.config import PROJECT_ROOT
from investos.core.providers import connection_is_local

logger = logging.getLogger(__name__)

# Every setting that says how a connection's server starts.
SERVER_FIELDS = ("server_command", "server_model", "server_options", "server_program")
# An idle llama-server frees the model after this long, as Ollama's keep_alive
# does by default (5 minutes).
IDLE_RELEASE_SECONDS = 300
RESTART_LIMIT = 3
RESTART_WINDOW_SECONDS = 3600
LOG_DIR = PROJECT_ROOT / ".prophet-local" / "runtime"


@dataclass(frozen=True)
class _Launch:
    # A string is handed to the operating system whole; a tuple is the argv.
    command: str | tuple[str, ...]
    # The key the server requires; never logged.
    key: str = field(default="", repr=False)


@dataclass
class _Server:
    name: str
    command: _Launch
    address: tuple[str, int]
    process: subprocess.Popen
    stopping: bool = False
    restarts: list[float] = field(default_factory=list)


_servers: dict[str, _Server] = {}
# Connections whose server exited too often; cleared when their settings change.
_given_up: dict[str, tuple[str, tuple[str, int]]] = {}
# Connections whose address was already served by something else at start.
_external: set[str] = set()
_lock = threading.RLock()


def _address(base_url: str) -> tuple[str, int]:
    parts = urlsplit(base_url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.hostname or "127.0.0.1", port


def found_server_program() -> str:
    """llama-server on this computer's PATH, where package managers put it."""
    return shutil.which("llama-server") or ""


def local_server_problem(
    server_command: str = "",
    server_model: str = "",
    server_options: str = "",
    server_program: str = "",
) -> str | None:
    """Why these settings cannot start a server, in words for Settings."""
    if server_command and server_model:
        return "use either a model file or a start command, not both."
    if not server_model:
        if server_options or server_program:
            return "the server options need a model file."
        return None
    if not Path(server_model).is_file():
        return f"the model file {server_model} was not found."
    program = server_program or found_server_program()
    if not program:
        return "llama-server was not found on this computer; enter where it is."
    if not Path(program).is_file():
        return f"the llama-server program {program} was not found."
    if os.name != "nt":
        try:
            shlex.split(server_options)
        except ValueError as exc:
            return f"the server options could not be read ({exc})."
    return None


def _model_launch(connection) -> _Launch:
    host, port = _address(connection.base_url)
    argv = [
        connection.server_program.strip() or found_server_program(),
        "-m",
        connection.server_model.strip(),
        "--host",
        host,
        "--port",
        str(port),
        "--sleep-idle-seconds",
        str(IDLE_RELEASE_SECONDS),
    ]
    if connection.model.strip():
        argv += ["--alias", connection.model.strip()]
    options = connection.server_options.strip()
    key = (connection.api_key or "").strip()
    if os.name == "nt":
        # Windows programs parse their own command line, so the options are
        # passed as written, quotes included.
        command = subprocess.list2cmdline(argv) + (f" {options}" if options else "")
        return _Launch(command, key)
    return _Launch(tuple(argv + shlex.split(options)), key)


def wanted(llm) -> dict[str, tuple[_Launch, tuple[str, int]]]:
    """(launch, address) for each connection whose server Prophet should run."""
    if not llm.allow_local_models:
        return {}
    want = {}
    for connection in llm.connections:
        if not (
            connection.enabled
            and connection.provider == "openai_compatible"
            and connection_is_local(connection)
        ):
            continue
        if connection.server_model.strip():
            launch = _model_launch(connection)
        elif connection.server_command.strip():
            launch = _Launch(connection.server_command.strip())
        else:
            continue
        want[connection.name] = (launch, _address(connection.base_url))
    return want


def _listening(address: tuple[str, int]) -> bool:
    try:
        with socket.create_connection(address, timeout=1):
            return True
    except OSError:
        return False


def _launch(name: str, launch: _Launch) -> subprocess.Popen:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(LOG_DIR / f"model-server-{name}.log", "ab")  # noqa: SIM115
    command = launch.command
    try:
        kwargs = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log}
        if launch.key:
            kwargs["env"] = {**os.environ, "LLAMA_API_KEY": launch.key}
        if isinstance(command, tuple):
            if os.name == "nt":
                kwargs["creationflags"] = (
                    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                )
            else:
                kwargs["start_new_session"] = True
            return subprocess.Popen(list(command), **kwargs)  # nosec B603
        if os.name == "nt":
            # Windows parses the command line itself, quotes included.
            return subprocess.Popen(  # nosec B603: the owner's saved command
                command,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.CREATE_NO_WINDOW,
                **kwargs,
            )
        return subprocess.Popen(  # nosec B603: the owner's saved command
            shlex.split(command), start_new_session=True, **kwargs
        )
    finally:
        log.close()


def _ready(name: str) -> None:
    """The connection can be tried again now that its server answers."""
    from investos.core.provider_health import server_ready
    from investos.services.runtime_settings import RuntimeSettingsStore

    for connection in RuntimeSettingsStore.load().llm.connections:
        if connection.name == name and server_ready(connection):
            logger.info("%s is listening; its next request tests it", name)


def _announce_when_listening(server: _Server, process: subprocess.Popen) -> None:
    # llama.cpp opens its port once the model has loaded.
    while process.poll() is None and not server.stopping:
        if _listening(server.address):
            try:
                _ready(server.name)
            except Exception:
                logger.exception("Could not mark %s ready", server.name)
            return
        time.sleep(0.5)


def _started(server: _Server) -> None:
    threading.Thread(
        target=_announce_when_listening,
        args=(server, server.process),
        name=f"model-server-ready-{server.name}",
        daemon=True,
    ).start()


def _stop(server: _Server) -> None:
    server.stopping = True
    process = server.process
    if process.poll() is None:
        if os.name == "nt":
            subprocess.run(  # nosec B603 B607: Windows' own process tool
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
            )
        else:
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    logger.info("Stopped the local model server for %s", server.name)


def _watch(server: _Server) -> None:
    while True:
        code = server.process.wait()
        with _lock:
            if server.stopping or _servers.get(server.name) is not server:
                return
            now = time.monotonic()
            server.restarts = [
                moment
                for moment in server.restarts
                if now - moment < RESTART_WINDOW_SECONDS
            ]
            if len(server.restarts) >= RESTART_LIMIT:
                logger.error(
                    "The local model server for %s exited (code %s) %s times within "
                    "an hour; Prophet stopped starting it. See %s",
                    server.name,
                    code,
                    RESTART_LIMIT + 1,
                    LOG_DIR / f"model-server-{server.name}.log",
                )
                del _servers[server.name]
                _given_up[server.name] = (server.command, server.address)
                return
            server.restarts.append(now)
            logger.warning(
                "The local model server for %s exited (code %s); starting it again",
                server.name,
                code,
            )
            server.process = _launch(server.name, server.command)
            _started(server)


def sync_local_servers(llm) -> None:
    """Start the servers ``llm`` wants and stop the ones it no longer wants.

    Blocking: call it with ``asyncio.to_thread`` from async code.
    """
    want = wanted(llm)
    with _lock:
        for name, server in list(_servers.items()):
            if want.get(name) != (server.command, server.address):
                del _servers[name]
                _stop(server)
        for name in list(_given_up):
            if want.get(name) != _given_up[name]:
                del _given_up[name]
        _external.intersection_update(want)
        for name, (command, address) in want.items():
            if name in _servers or name in _given_up:
                continue
            if _listening(address):
                if name not in _external:
                    logger.info(
                        "Something already serves %s:%s for %s; Prophet leaves it "
                        "running and does not stop it",
                        *address,
                        name,
                    )
                _external.add(name)
                continue
            _external.discard(name)
            server = _Server(name, command, address, _launch(name, command))
            _servers[name] = server
            _started(server)
            logger.info("Started the local model server for %s", name)
            threading.Thread(
                target=_watch, args=(server,), name=f"model-server-{name}", daemon=True
            ).start()


def stop_local_servers() -> None:
    """Stop every server Prophet started: Prophet is stopping."""
    with _lock:
        for name, server in list(_servers.items()):
            del _servers[name]
            _stop(server)


def server_status(name: str) -> str | None:
    """What Prophet is doing with this connection's server, for Settings."""
    with _lock:
        server = _servers.get(name)
        if server is not None:
            return "running" if server.process.poll() is None else "restarting"
        if name in _given_up:
            return "gave_up"
        if name in _external:
            return "external"
    return None
