#!/usr/bin/env python3
"""Cross-platform local launcher for Prophet."""

from __future__ import annotations

import argparse
import errno
import hashlib
import hmac
import json
import os
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import webbrowser
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
FRONTEND_DIR = ROOT / "frontend"
PRIVATE_RUNTIME_DIR = ROOT / ".prophet-local" / "runtime"
CACHE_PATH = PRIVATE_RUNTIME_DIR / "launcher-cache.json"
BACKEND_LOG = PRIVATE_RUNTIME_DIR / "backend.log"
FRONTEND_LOG = PRIVATE_RUNTIME_DIR / "frontend.log"
APP_URL = "http://127.0.0.1:3000"
BACKEND_HEALTH_URL = "http://127.0.0.1:8000/health"
FRONTEND_BUILD_URL = f"{APP_URL}/build-info"
BACKEND_PORT = 8000
FRONTEND_PORT = 3000
CONTROL_PATH = PRIVATE_RUNTIME_DIR / "launcher-control.json"
MOVED_MARKER = ROOT / ".prophet-local" / "moved-away.json"
# The state-transfer command uses this status for a handled rejection.
TRANSFER_REJECTED = 2


class StartupError(RuntimeError):
    """An actionable local-startup failure."""


class ServiceState(str, Enum):
    READY = "ready"
    DOWN = "down"
    PORT_OCCUPIED = "port_occupied"


class DatabaseState(str, Enum):
    READY = "ready"
    DOWN = "down"
    PORT_OCCUPIED = "port_occupied"


@dataclass(frozen=True)
class Prerequisite:
    command: str
    install_hint: str


@dataclass(frozen=True)
class ServiceProbe:
    name: str
    url: str
    port: int
    state: ServiceState


@dataclass(frozen=True)
class DatabaseProbe:
    host: str
    port: int
    state: DatabaseState


@dataclass
class ChildProcess:
    name: str
    process: subprocess.Popen[bytes]
    log_path: Path
    log_handle: object
    # Starts a replacement with the same command and environment.
    restart: Callable[[], "ChildProcess"] | None = None


# A service that exits on its own is restarted, at most this many times an
# hour; beyond that the launcher stops, as before, so a crash loop is visible.
RESTART_LIMIT = 3
RESTART_WINDOW_SECONDS = 3600


PREREQUISITES = (
    Prerequisite("node", "Install Node.js 24 LTS."),
    Prerequisite("npm", "Install npm with Node.js 24 LTS."),
)
DOCKER_PREREQUISITE = Prerequisite(
    "docker", "Install and start Docker, or configure an existing PostgreSQL server."
)
POETRY_PREREQUISITE = Prerequisite(
    "poetry", "Install Poetry 2.3.2 with pipx to prepare the backend environment."
)


def command_path(command: str) -> str | None:
    return shutil.which(command)


def pipx_homes() -> list[Path]:
    """Where pipx keeps its environments: PIPX_HOME, else its defaults."""
    if os.environ.get("PIPX_HOME"):
        return [Path(os.environ["PIPX_HOME"])]
    homes = [Path.home() / ".local" / "share" / "pipx", Path.home() / ".local" / "pipx"]
    if os.environ.get("LOCALAPPDATA"):
        homes.insert(0, Path(os.environ["LOCALAPPDATA"]) / "pipx" / "pipx")
    return homes


def command_starts(command: Sequence[str]) -> bool:
    """Whether the program can be started at all (it may be blocked by policy)."""
    try:
        subprocess.run(
            [*command, "--version"], capture_output=True, check=False, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return True


def poetry_command() -> list[str] | None:
    """How to run Poetry here: the `poetry` command, or pipx's own Poetry.

    Windows Smart App Control can block the unsigned `poetry.exe` shim that
    pipx installs while allowing the signed Python inside pipx's environment
    (seen 2026-11-29). Running Poetry as a module through that Python is the
    same Poetry, so a dependency change can still be installed.
    """
    poetry = command_path("poetry")
    if poetry and command_starts([poetry]):
        return [poetry]
    for home in pipx_homes():
        for python in (
            home / "venvs" / "poetry" / "Scripts" / "python.exe",
            home / "venvs" / "poetry" / "bin" / "python",
        ):
            module = [str(python), "-m", "poetry"]
            if python.exists() and command_starts(module):
                return module
    return None


def http_ready(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return 200 <= response.status < 400
    except (OSError, urllib.error.URLError):
        return False


def tcp_open(host: str, port: int, timeout: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def postgres_ready(
    host: str,
    port: int,
    *,
    user: str,
    database: str,
    timeout: float = 0.6,
) -> bool:
    parameters = (
        b"user\x00"
        + user.encode("utf-8")
        + b"\x00database\x00"
        + database.encode("utf-8")
        + b"\x00\x00"
    )
    startup = struct.pack("!II", len(parameters) + 8, 196608) + parameters
    try:
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.sendall(startup)
            message_type = connection.recv(1)
    except OSError:
        return False
    return message_type in {b"R", b"E", b"S", b"K", b"Z"}


def port_open(port: int, timeout: float = 0.3) -> bool:
    return tcp_open("127.0.0.1", port, timeout)


def probe_service(
    name: str,
    url: str,
    port: int,
    *,
    ready_check: Callable[[str], bool] = http_ready,
    port_check: Callable[[int], bool] = port_open,
) -> ServiceProbe:
    if ready_check(url):
        state = ServiceState.READY
    elif port_check(port):
        state = ServiceState.PORT_OCCUPIED
    else:
        state = ServiceState.DOWN
    return ServiceProbe(name=name, url=url, port=port, state=state)


def current_probes() -> tuple[ServiceProbe, ServiceProbe]:
    return (
        probe_service("Backend", BACKEND_HEALTH_URL, BACKEND_PORT),
        probe_service("Frontend", APP_URL, FRONTEND_PORT),
    )


def require_supported_python() -> None:
    if not (3, 11) <= sys.version_info[:2] <= (3, 14):
        raise StartupError(
            "Prophet requires Python 3.11 through 3.14. "
            f"This launcher is using {sys.version_info.major}.{sys.version_info.minor}."
        )


def missing_prerequisites() -> list[Prerequisite]:
    return [item for item in PREREQUISITES if command_path(item.command) is None]


def require_prerequisites() -> None:
    missing = missing_prerequisites()
    if not missing:
        return
    details = "\n".join(f"  - {item.command}: {item.install_hint}" for item in missing)
    raise StartupError(f"Missing required tools:\n{details}")


def backend_python_path() -> Path:
    return (
        BACKEND_DIR
        / ".venv"
        / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )


BACKEND_KEEP_ALIVE_SECONDS = 75


def backend_command() -> list[str]:
    # Next.js owns the trusted proxy boundary. FastAPI is loopback-only and must
    # use the socket peer rather than reinterpret forwarded client headers.
    return [
        str(backend_python_path()),
        "-m",
        "uvicorn",
        "investos.main:app",
        # The selector loop on every platform. On Windows the default proactor
        # loop crashed the backend natively after cancelled reads (2026-11-27).
        "--loop",
        "asyncio:SelectorEventLoop",
        "--host",
        "127.0.0.1",
        "--port",
        str(BACKEND_PORT),
        # Keep idle connections open longer than the Next.js proxy keeps them, so the
        # proxy closes first. With uvicorn's 5-second default the two can close at once
        # and a reused socket fails with ECONNRESET, which the browser sees as a 500.
        "--timeout-keep-alive",
        str(BACKEND_KEEP_ALIVE_SECONDS),
        "--no-proxy-headers",
    ]


def run_command(
    command: Sequence[str],
    *,
    cwd: Path = ROOT,
    capture: bool = False,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        list(command),
        cwd=cwd,
        check=False,
        text=True,
        capture_output=capture,
        env=environment,
    )
    if result.returncode != 0:
        rendered = " ".join(command)
        detail = (result.stderr or result.stdout or "").strip() if capture else ""
        suffix = f"\n{detail}" if detail else ""
        raise StartupError(f"Command failed: {rendered}{suffix}")
    return result


def ensure_env_file(root: Path = ROOT) -> bool:
    env_path = root / ".env"
    password_line = "POSTGRES_PASSWORD=replace-with-a-local-password"
    if env_path.exists():
        template = env_path.read_text(encoding="utf-8")
        if password_line not in template:
            if not env_values(env_path).get("POSTGRES_PASSWORD"):
                raise StartupError(
                    "The private .env must define a non-empty POSTGRES_PASSWORD."
                )
            return False
    else:
        example_path = root / ".env.example"
        if not example_path.exists():
            raise StartupError(".env.example is missing; the checkout is incomplete.")
        template = example_path.read_text(encoding="utf-8")
        if password_line not in template:
            raise StartupError(
                ".env.example does not contain the expected local password marker."
            )

    generated_password = secrets.token_urlsafe(32)
    env_path.write_text(
        template.replace(password_line, f"POSTGRES_PASSWORD={generated_password}"),
        encoding="utf-8",
    )
    try:
        env_path.chmod(0o600)
    except OSError:
        pass
    return True


def env_values(env_path: Path = ROOT / ".env") -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def frontend_process_environment(
    values: dict[str, str] | None = None,
    base_environment: dict[str, str] | None = None,
) -> dict[str, str]:
    current = values if values is not None else env_values()
    environment = dict(os.environ if base_environment is None else base_environment)
    configured_identity = current.get("PROPHET_REMOTE_ACCESS_USER", "").strip()
    if configured_identity and not environment.get("PROPHET_REMOTE_ACCESS_USER"):
        environment["PROPHET_REMOTE_ACCESS_USER"] = configured_identity
    return environment


def configured_database_endpoint(
    values: dict[str, str] | None = None,
) -> tuple[str, int]:
    current = values if values is not None else env_values()
    host = current.get("POSTGRES_SERVER", "127.0.0.1")
    raw_port = current.get("POSTGRES_PORT", "5432")
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise StartupError("POSTGRES_PORT in .env must be an integer.") from exc
    if not 1 <= port <= 65535:
        raise StartupError("POSTGRES_PORT in .env must be between 1 and 65535.")
    return host, port


def configured_database_available(values: dict[str, str] | None = None) -> bool:
    current = values if values is not None else env_values()
    host, port = configured_database_endpoint(current)
    return postgres_ready(
        host,
        port,
        user=current.get("POSTGRES_USER", "investos"),
        database=current.get("POSTGRES_DB", "investos"),
    )


def probe_database(values: dict[str, str] | None = None) -> DatabaseProbe:
    current = values if values is not None else env_values()
    host, port = configured_database_endpoint(current)
    if configured_database_available(current):
        state = DatabaseState.READY
    elif tcp_open(host, port, timeout=0.6):
        state = DatabaseState.PORT_OCCUPIED
    else:
        state = DatabaseState.DOWN
    return DatabaseProbe(host=host, port=port, state=state)


def ensure_database_ready(values: dict[str, str] | None = None) -> None:
    current = values if values is not None else env_values()
    probe = probe_database(current)
    if probe.state is DatabaseState.READY:
        print(f"Using PostgreSQL at {probe.host}:{probe.port}.")
        return
    if probe.state is DatabaseState.PORT_OCCUPIED:
        raise StartupError(
            f"Port {probe.port} at {probe.host} is occupied by a service that is not "
            "PostgreSQL. Stop that service or change POSTGRES_PORT in the private .env."
        )
    if probe.host not in {"127.0.0.1", "localhost", "::1"}:
        raise StartupError(
            f"Configured PostgreSQL at {probe.host}:{probe.port} is unavailable."
        )
    docker = command_path("docker")
    if not docker:
        raise StartupError(DOCKER_PREREQUISITE.install_hint)
    ensure_docker_ready(docker)
    print("Preparing PostgreSQL with Docker Compose...")
    run_command([docker, "compose", "up", "-d", "db"])
    wait_for_database(docker)


def digest_paths(paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(item for item in path.rglob("*") if item.is_file())
        elif path.is_file():
            files.append(path)
    for path in sorted(files):
        digest.update(path.relative_to(ROOT).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def load_cache(path: Path = CACHE_PATH) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return {str(key): str(value) for key, value in data.items()}


def save_cache(cache: dict[str, str], path: Path = CACHE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(cache, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def backend_dependency_digest() -> str:
    return digest_paths((BACKEND_DIR / "pyproject.toml", BACKEND_DIR / "poetry.lock"))


def frontend_dependency_digest() -> str:
    return digest_paths(
        (FRONTEND_DIR / "package.json", FRONTEND_DIR / "package-lock.json")
    )


def frontend_build_digest() -> str:
    return digest_paths(
        (
            FRONTEND_DIR / "src",
            FRONTEND_DIR / "public",
            FRONTEND_DIR / "package.json",
            FRONTEND_DIR / "package-lock.json",
            FRONTEND_DIR / "next.config.ts",
            FRONTEND_DIR / "postcss.config.mjs",
            FRONTEND_DIR / "tsconfig.json",
        )
    )


def backend_build_digest() -> str:
    return digest_paths(
        (
            *(BACKEND_DIR / "investos").rglob("*.py"),
            *(BACKEND_DIR / "alembic").rglob("*.py"),
            BACKEND_DIR / "pyproject.toml",
            BACKEND_DIR / "poetry.lock",
        )
    )


def installed_frontend_build() -> str | None:
    try:
        return (FRONTEND_DIR / ".next" / "BUILD_ID").read_text(encoding="utf-8").strip()
    except OSError:
        return None


def docker_engine_ready(docker: str) -> bool:
    try:
        result = subprocess.run(
            [docker, "info"],
            cwd=ROOT,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def ensure_docker_ready(docker: str) -> None:
    if docker_engine_ready(docker):
        return

    unavailable = (
        "Docker's selected engine is unavailable. "
        "Start that engine or configure an existing PostgreSQL server, then retry."
    )
    try:
        context = subprocess.run(
            [docker, "context", "show"],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired as exc:
        raise StartupError(unavailable) from exc
    name = context.stdout.strip()
    # On Windows, Desktop can also serve the default local named pipe.
    desktop_context = name in {"desktop-linux", "desktop-windows"}
    windows_default = sys.platform == "win32" and name == "default"
    if (
        context.returncode != 0
        or os.environ.get("DOCKER_HOST")
        or not (desktop_context or windows_default)
    ):
        raise StartupError(unavailable)

    print("Starting Docker Desktop for PostgreSQL...", flush=True)
    try:
        result = subprocess.run(
            [docker, "desktop", "start", "--timeout", "120"],
            cwd=ROOT,
            check=False,
            timeout=125,
            capture_output=True,
            text=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise StartupError(
            "Docker Desktop did not finish starting within two minutes. "
            "Check Docker Desktop, then retry Prophet."
        ) from exc
    if docker_engine_ready(docker):
        return
    if result.returncode != 0:
        raise StartupError(
            "Prophet could not start Docker Desktop. Open Docker Desktop, "
            "check its startup status, then retry Prophet."
        )
    raise StartupError(
        "Docker Desktop reported that it started, but the selected engine "
        "still did not respond. Check the Docker context, then retry Prophet."
    )


def wait_for_database(docker: str, timeout_seconds: int = 45) -> None:
    values = env_values()
    user = values.get("POSTGRES_USER", "investos")
    database = values.get("POSTGRES_DB", "investos")
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        result = subprocess.run(
            [
                docker,
                "compose",
                "exec",
                "-T",
                "db",
                "pg_isready",
                "-U",
                user,
                "-d",
                database,
            ],
            cwd=ROOT,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            return
        time.sleep(1)
    raise StartupError(
        "PostgreSQL did not become ready. Run `docker compose logs db` for details."
    )


def ensure_backend_dependencies(cache: dict[str, str]) -> Path:
    backend_digest = backend_dependency_digest()
    backend_python = backend_python_path()
    backend_cache_matches = cache.get("backend_dependencies") == backend_digest
    if not backend_cache_matches or not backend_python.exists():
        poetry = poetry_command()
        if not poetry:
            raise StartupError(POETRY_PREREQUISITE.install_hint)
        print("Installing backend dependencies...")
        run_command(
            [*poetry, "config", "virtualenvs.in-project", "true", "--local"],
            cwd=BACKEND_DIR,
        )
        run_command([*poetry, "install", "--with", "dev"], cwd=BACKEND_DIR)
        cache["backend_dependencies"] = backend_digest
    return backend_python


def moved_away_notice(marker: Path | None = None) -> str | None:
    """Why this copy must not start: its state was moved to another computer.

    Two running copies would both read the mailbox, run watches and send
    alerts, and their records would part ways."""
    marker = marker or MOVED_MARKER
    if not marker.exists():
        return None
    try:
        detail = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        detail = {}
    when = str(detail.get("exported_at") or "")[:16].replace("T", " ")
    archive = detail.get("archive") or "an archive"
    return (
        f"This Prophet's state was moved to another computer"
        f"{' on ' + when + ' UTC' if when else ''} ({archive}).\n"
        f"To bring it back, export it there and run `{launcher_invocation()} import "
        "<archive>` here. To run this older copy anyway, add --ignore-move."
    )


@contextmanager
def launcher_operation():
    """Serialize startup and state transfer for the lifetime of an open handle."""
    reservation = MOVED_MARKER.with_name("launcher-operation.lock")
    path = reservation.parent / "runtime" / reservation.name
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the file in place. Removing it can let contenders lock different files.
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise StartupError(
                    "A launch or state transfer owns this checkout. Wait for it to finish."
                ) from exc
            raise StartupError(f"Could not lock this checkout: {exc}") from exc
        if reservation.exists():
            raise StartupError(
                "An earlier launch or state transfer left a reservation. "
                f"Inspect the checkout before clearing {reservation}."
            )
        yield


def move_state(
    command: str, archive: Path | None, to: Path | None, copy_only: bool
) -> int:
    """Export this computer's state, or import another's (see state_transfer)."""
    require_supported_python()
    require_prerequisites()
    if command == "export" and copy_only:
        if any(port_open(port) for port in (BACKEND_PORT, FRONTEND_PORT)):
            print("Prophet keeps running; the copy is taken from a live database.")
    else:
        if command == "export" and (notice := moved_away_notice()):
            raise StartupError(notice)
        print("Freezing this copy of Prophet...")
        request_owned_stop()
    cache = load_cache()
    backend_python = ensure_backend_dependencies(cache)
    save_cache(cache)
    if command == "export":
        target = to or desktop_dir()
        arguments = ["export", "--to", str(target)]
        if copy_only:
            arguments.append("--copy-only")
    else:
        if archive is None:
            raise StartupError("Name the archive to import: import <archive>.")
        arguments = ["import", str(archive.expanduser().resolve())]
    # A killed transfer may leave files and the database at different stages.
    reservation = MOVED_MARKER.with_name("launcher-operation.lock")
    with reservation.open("x", encoding="utf-8") as handle:
        handle.write(f"{command} (process {os.getpid()})\n")
        handle.flush()
        os.fsync(handle.fileno())
    result = subprocess.run(
        [str(backend_python), "-m", "investos.state_transfer", *arguments],
        cwd=BACKEND_DIR,
        check=False,
    )
    if result.returncode not in (0, TRANSFER_REJECTED):
        raise StartupError(
            "The state transfer exited before reporting a result. "
            f"Inspect the checkout before clearing {reservation}."
        )
    reservation.unlink()
    if result.returncode == TRANSFER_REJECTED:
        return 1
    if command == "export" and not copy_only:
        print(
            "\nThis computer is now marked as moved away, so Prophet will not start "
            "here. Copy the archive to the other computer and run, there:\n"
            f"  python3 scripts/prophet.py import <archive>"
        )
    elif command == "import":
        print(f"\nDone. Start Prophet with: {launcher_invocation()} start")
    return 0


def bootstrap(*, development: bool) -> None:
    require_supported_python()
    require_prerequisites()
    npm = command_path("npm")
    assert npm

    created_env = ensure_env_file()
    if created_env:
        print("Created private .env with a generated local database password.")

    ensure_database_ready(env_values())

    cache = load_cache()
    backend_python = ensure_backend_dependencies(cache)

    frontend_digest = frontend_dependency_digest()
    if (
        cache.get("frontend_dependencies") != frontend_digest
        or not (FRONTEND_DIR / "node_modules").is_dir()
    ):
        print("Installing frontend dependencies...")
        run_command([npm, "ci"], cwd=FRONTEND_DIR)
        cache["frontend_dependencies"] = frontend_digest

    print("Applying database migrations...")
    run_command(
        [str(backend_python), "-m", "alembic", "upgrade", "head"], cwd=BACKEND_DIR
    )

    if not development:
        build_digest = frontend_build_digest()
        if (
            cache.get("frontend_build") != build_digest
            or installed_frontend_build() != build_digest
        ):
            print("Building the frontend...")
            run_command(
                [npm, "run", "build"],
                cwd=FRONTEND_DIR,
                environment={
                    **frontend_process_environment(),
                    "PROPHET_BUILD_INPUT": build_digest,
                },
            )
            if (
                installed_frontend_build() != build_digest
                or frontend_build_digest() != build_digest
            ):
                raise StartupError(
                    "Frontend inputs changed or the production build identity could not be verified. Run start again."
                )
            cache["frontend_build"] = build_digest

    save_cache(cache)


def ensure_ports_available(probes: Sequence[ServiceProbe]) -> None:
    occupied = [probe for probe in probes if probe.state is ServiceState.PORT_OCCUPIED]
    if not occupied:
        return
    details = "\n".join(
        f"  - {probe.name}: port {probe.port} is in use but {probe.url} is not healthy."
        for probe in occupied
    )
    raise StartupError(
        "Prophet will not stop an unknown process. Free these ports, then retry:\n"
        f"{details}"
    )


def child_process(
    name: str,
    command: Sequence[str],
    *,
    cwd: Path,
    log_path: Path,
    environment: dict[str, str] | None = None,
) -> ChildProcess:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("ab", buffering=0)
    kwargs: dict[str, object] = {
        "cwd": cwd,
        "stdout": log_handle,
        "stderr": subprocess.STDOUT,
    }
    if environment is not None:
        kwargs["env"] = environment
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(list(command), **kwargs)
    return ChildProcess(
        name=name,
        process=process,
        log_path=log_path,
        log_handle=log_handle,
    )


def terminate_child(child: ChildProcess) -> None:
    if child.process.poll() is not None:
        child.log_handle.close()
        return
    if os.name == "nt":
        # Uvicorn and Node can handle CTRL_BREAK when a console is attached.
        # Detached Windows sessions may reject that signal; the fallback still
        # targets only the process tree this launcher started.
        try:
            child.process.send_signal(signal.CTRL_BREAK_EVENT)
            child.process.wait(timeout=8)
            child.log_handle.close()
            return
        except (OSError, subprocess.TimeoutExpired):
            pass
        subprocess.run(
            ["taskkill", "/PID", str(child.process.pid), "/T", "/F"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    else:
        try:
            os.killpg(child.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        child.process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            try:
                os.killpg(child.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        child.process.wait(timeout=3)
    child.log_handle.close()


def log_tail(path: Path, lines: int = 20) -> str:
    try:
        return "\n".join(
            path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
        )
    except OSError:
        return "Log is unavailable."


def wait_for_services(
    children: Sequence[ChildProcess],
    timeout_seconds: int = 75,
    *,
    expected_instance: str | None = None,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        failed = next(
            (child for child in children if child.process.poll() is not None), None
        )
        if failed:
            raise StartupError(
                f"{failed.name} exited during startup.\n\n{log_tail(failed.log_path)}"
            )
        ready = all(probe.state is ServiceState.READY for probe in current_probes())
        if ready and (
            expected_instance is None
            or all(
                runtime_identity(url)[1] == expected_instance
                for url in (BACKEND_HEALTH_URL, FRONTEND_BUILD_URL)
            )
        ):
            return
        time.sleep(1)
    states = ", ".join(
        f"{probe.name.lower()}={probe.state.value}" for probe in current_probes()
    )
    ownership = ", launcher identity unverified" if expected_instance else ""
    raise StartupError(
        f"Prophet did not become ready in time ({states}{ownership}). "
        f"Logs: {BACKEND_LOG} and {FRONTEND_LOG}"
    )


def runtime_identity(url: str) -> tuple[str | None, str | None]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=1) as response:
            payload = json.loads(response.read(2048))
        return hex_identity(payload.get("build"), 64), hex_identity(
            payload.get("instance"), 32
        )
    except (OSError, ValueError, AttributeError):
        return None, None


def hex_identity(value: object, length: int) -> str | None:
    if (
        isinstance(value, str)
        and len(value) == length
        and all(char in "0123456789abcdef" for char in value)
    ):
        return value
    return None


def control_proof(secret: str, message: str) -> str:
    return hmac.new(
        bytes.fromhex(secret), message.encode("ascii"), "sha256"
    ).hexdigest()


def read_control_line(connection: socket.socket) -> str:
    data = bytearray()
    deadline = time.monotonic() + 0.75
    while len(data) < 256:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        connection.settimeout(remaining)
        chunk = connection.recv(256 - len(data))
        if not chunk:
            break
        data.extend(chunk)
        if b"\n" in data:
            return data.split(b"\n", 1)[0].decode("ascii")
    return ""


class LauncherControl:
    """A private rendezvous for this launcher; callers never signal recorded PIDs."""

    def __init__(self, instance: str):
        self.instance = instance
        self.secret = secrets.token_hex(32)
        self.path = CONTROL_PATH
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.listener.bind(("127.0.0.1", 0))
            self.listener.listen(2)
            self.listener.settimeout(0.5)
            self.record = {
                "instance": instance,
                "secret": self.secret,
                "port": self.listener.getsockname()[1],
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                json.dump(self.record, handle)
            try:
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
        except BaseException:
            self.listener.close()
            raise

    def stop_requested(self) -> bool:
        try:
            connection, _ = self.listener.accept()
            with connection:
                message = read_control_line(connection).split()
                if (
                    len(message) != 2
                    or not hex_identity(message[0], 32)
                    or not hex_identity(message[1], 64)
                ):
                    return False
                nonce, proof = message
                if not hmac.compare_digest(
                    proof, control_proof(self.secret, f"stop:{self.instance}:{nonce}")
                ):
                    return False
                connection.sendall(
                    (
                        control_proof(self.secret, f"accepted:{self.instance}:{nonce}")
                        + "\n"
                    ).encode("ascii")
                )
                return True
        except (OSError, UnicodeError):
            return False

    def close(self) -> None:
        self.listener.close()
        try:
            if json.loads(self.path.read_text(encoding="utf-8")) == self.record:
                self.path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def request_owned_stop() -> None:
    if not any(port_open(port) for port in (BACKEND_PORT, FRONTEND_PORT)):
        print("Prophet is already stopped.")
        return
    try:
        record = json.loads(CONTROL_PATH.read_text(encoding="utf-8"))
        instance = hex_identity(record.get("instance"), 32)
        secret = hex_identity(record.get("secret"), 64)
        port = record.get("port")
        if (
            not instance
            or not secret
            or type(port) is not int
            or not 1 <= port <= 65535
        ):
            raise ValueError("Invalid rendezvous")
        if any(
            runtime_identity(url)[1] != instance
            for url in (BACKEND_HEALTH_URL, FRONTEND_BUILD_URL)
        ):
            raise ValueError("Running services do not belong to the recorded launcher")
        nonce = secrets.token_hex(16)
        proof = control_proof(secret, f"stop:{instance}:{nonce}")
        with socket.create_connection(("127.0.0.1", port), timeout=1.5) as connection:
            connection.sendall(f"{nonce} {proof}\n".encode("ascii"))
            result = read_control_line(connection)
        if not hmac.compare_digest(
            result, control_proof(secret, f"accepted:{instance}:{nonce}")
        ):
            raise ValueError("Launcher did not authenticate the shutdown")
    except (OSError, ValueError, AttributeError) as exc:
        raise StartupError(
            "Cannot verify ownership of the running stack. Stop it from its original launcher, then run start. No process was signaled by this command."
        ) from exc
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not CONTROL_PATH.exists() and not any(
            port_open(port) for port in (BACKEND_PORT, FRONTEND_PORT)
        ):
            print("Prophet stopped. PostgreSQL is unchanged.")
            return
        time.sleep(0.25)
    raise StartupError(
        "The owning launcher accepted shutdown, but the services have not fully exited. Inspect status before starting again."
    )


def restart_child(
    children: list[ChildProcess],
    failed: ChildProcess,
    restarts: dict[str, list[float]],
    now: float,
) -> bool:
    """Replace a service that exited on its own, within the hourly limit."""
    recent = [
        moment
        for moment in restarts.get(failed.name, [])
        if now - moment < RESTART_WINDOW_SECONDS
    ]
    if failed.restart is None or len(recent) >= RESTART_LIMIT:
        return False
    code = failed.process.returncode
    note = (
        f"\n[launcher] {failed.name} exited unexpectedly (code {code}); "
        f"restarting ({len(recent) + 1} of {RESTART_LIMIT} this hour).\n"
    )
    print(note.strip())
    try:
        failed.log_handle.write(note.encode())
    except (OSError, ValueError):
        pass
    failed.log_handle.close()
    replacement = failed.restart()
    replacement.restart = failed.restart
    children[children.index(failed)] = replacement
    restarts[failed.name] = recent + [now]
    present_as_prophet()
    return True


def supervise(
    children: list[ChildProcess], control: LauncherControl | None = None
) -> None:
    print("Prophet is running. Press Ctrl+C in this launcher to stop it.")
    restarts: dict[str, list[float]] = {}
    try:
        while True:
            failed = next(
                (child for child in children if child.process.poll() is not None), None
            )
            if failed and restart_child(children, failed, restarts, time.monotonic()):
                continue
            if failed:
                raise StartupError(
                    f"{failed.name} stopped unexpectedly.\n\n{log_tail(failed.log_path)}"
                )
            if control:
                if control.stop_requested():
                    print("\nStopping Prophet at the owner's request...")
                    return
            else:
                time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping Prophet...")


def start(
    *,
    development: bool,
    open_browser: bool,
    startup_complete: Callable[[], None] | None = None,
) -> None:
    present_as_prophet()
    # Worked out before any service starts: nothing slow may run between
    # "ready" and supervision, where stop requests are answered.
    hint = shortcut_hint()
    initial = current_probes()
    ensure_ports_available(initial)
    if all(probe.state is ServiceState.READY for probe in initial):
        print(
            f"Services are already responding at {APP_URL}. Start reuses them; use status to check their builds."
        )
        if open_browser:
            webbrowser.open(APP_URL)
        return

    bootstrap(development=development)
    probes = current_probes()
    ensure_ports_available(probes)

    node = command_path("node")
    assert node
    children: list[ChildProcess] = []
    instance = secrets.token_hex(16)
    control: LauncherControl | None = None
    try:
        if probes[0].state is ServiceState.DOWN:
            print("Starting backend...")
            backend_environment = {
                **os.environ,
                "PROPHET_BACKEND_BUILD": backend_build_digest(),
                "PROPHET_LAUNCH_INSTANCE": instance,
                # A native crash writes every thread's Python stack to the log.
                "PYTHONFAULTHANDLER": "1",
            }

            def start_backend() -> ChildProcess:
                return child_process(
                    "Backend",
                    backend_command(),
                    cwd=BACKEND_DIR,
                    log_path=BACKEND_LOG,
                    environment=backend_environment,
                )

            backend = start_backend()
            backend.restart = start_backend
            children.append(backend)
        if probes[1].state is ServiceState.DOWN:
            print("Starting frontend...")
            frontend_command = [
                node,
                str(FRONTEND_DIR / "node_modules" / "next" / "dist" / "bin" / "next"),
                "dev" if development else "start",
                "--hostname",
                "127.0.0.1",
                "--port",
                str(FRONTEND_PORT),
            ]
            frontend_environment = {
                **frontend_process_environment(),
                "PROPHET_LAUNCH_INSTANCE": instance,
            }

            def start_frontend() -> ChildProcess:
                return child_process(
                    "Frontend",
                    frontend_command,
                    cwd=FRONTEND_DIR,
                    log_path=FRONTEND_LOG,
                    environment=frontend_environment,
                )

            frontend = start_frontend()
            frontend.restart = start_frontend
            children.append(frontend)
        owned_stack = len(children) == 2
        wait_for_services(children, expected_instance=instance if owned_stack else None)
        if owned_stack:
            control = LauncherControl(instance)
        else:
            print(
                "Launcher ownership of both services could not be verified; stop and restart commands will be unavailable."
            )
        if startup_complete is not None:
            startup_complete()
        # The frontend renames the shared console when it starts; take it back.
        present_as_prophet()
        print(f"Prophet is ready at {APP_URL}")
        if hint:
            print(hint)
        if open_browser:
            webbrowser.open(APP_URL)
        supervise(children, control)
    finally:
        try:
            for child in reversed(children):
                terminate_child(child)
        finally:
            if control:
                control.close()


def print_status() -> int:
    probes = current_probes()
    for probe in probes:
        label = {
            ServiceState.READY: "ready",
            ServiceState.DOWN: "not running",
            ServiceState.PORT_OCCUPIED: "blocked by another listener",
        }[probe.state]
        print(f"{probe.name}: {label} ({probe.url})")
        if probe.state is ServiceState.READY:
            backend = probe.name == "Backend"
            running, _ = runtime_identity(
                BACKEND_HEALTH_URL if backend else FRONTEND_BUILD_URL
            )
            if running:
                checkout = (
                    backend_build_digest() if backend else frontend_build_digest()
                )
                verdict = (
                    "matches checkout"
                    if running == checkout
                    else "differs from checkout; restart to load changes"
                )
                print(f"  Build {running[:12]} ({verdict})")
            else:
                print("  Running build unknown; readiness does not verify version.")
    if all(probe.state is ServiceState.READY for probe in probes):
        print("Prophet is ready.")
        return 0
    print("Run the launcher without the `status` command to prepare and start Prophet.")
    return 1


def print_doctor() -> int:
    problems: list[str] = []
    if not (3, 11) <= sys.version_info[:2] <= (3, 14):
        problems.append(
            f"Python {sys.version_info.major}.{sys.version_info.minor} is unsupported; use 3.11-3.14."
        )
    problems.extend(
        f"{item.command} is missing. {item.install_hint}"
        for item in missing_prerequisites()
    )
    if not backend_python_path().exists() and poetry_command() is None:
        problems.append(
            "The backend environment is missing. " + POETRY_PREREQUISITE.install_hint
        )
    env_exists = (ROOT / ".env").exists()
    if not env_exists:
        print("Configuration: not created yet (the start command will create it).")
    else:
        print("Configuration: private .env present.")
    values = env_values() if env_exists else {}
    database_probe = probe_database(values)
    if database_probe.state is DatabaseState.READY:
        print(f"PostgreSQL: available at {database_probe.host}:{database_probe.port}.")
    elif database_probe.state is DatabaseState.PORT_OCCUPIED:
        problems.append(
            f"Port {database_probe.port} at {database_probe.host} is occupied by a "
            "service that is not PostgreSQL."
        )
    elif database_probe.host not in {"127.0.0.1", "localhost", "::1"}:
        problems.append(
            f"Configured PostgreSQL at {database_probe.host}:{database_probe.port} "
            "is unavailable."
        )
    elif command_path("docker") is None:
        problems.append(DOCKER_PREREQUISITE.install_hint)
    else:
        print(
            f"PostgreSQL: unavailable at {database_probe.host}:{database_probe.port}; "
            "the start command will try Docker Compose."
        )
    for probe in current_probes():
        print(f"{probe.name}: {probe.state.value}")
    if problems:
        print("\nNeeds attention:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("\nPrerequisites are available.")
    return 0


ICON_ICO = ROOT / "scripts" / "assets" / "prophet.ico"
ICON_PNG = FRONTEND_DIR / "public" / "icon-512.png"
# Windows shortcut window style 7: start minimized. The launcher stays running
# as the supervisor, so its window must exist, but it need not be in the way.
SHORTCUT_MINIMIZED = 7


APP_USER_MODEL_ID = "Prophet.Launcher"


def present_as_prophet() -> list[str]:
    """Make this launcher's window show as Prophet, however it was started.

    Started from a shortcut, from ``py``, or by an agent, the console belongs
    to Python, and the frontend renames it "next-server" when it starts. This
    sets the title, the window icon, and the taskbar identity (app ID, name,
    icon and relaunch command) that Windows reads from the window's property
    store. Best effort: anything unavailable is skipped, nothing raises.
    """
    if os.name != "nt":
        return []
    done: list[str] = []
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        if kernel32.SetConsoleTitleW("Prophet"):
            done.append("title")
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return done
        image_icon, load_from_file, wm_seticon = 1, 0x10, 0x80
        for size, which in ((16, 0), (32, 1)):
            icon = user32.LoadImageW(
                None, str(ICON_ICO), image_icon, size, size, load_from_file
            )
            if icon:
                user32.SendMessageW(hwnd, wm_seticon, which, icon)
                done.append(f"icon{size}")

        class Guid(ctypes.Structure):
            _fields_ = [("raw", ctypes.c_ubyte * 16)]

        def guid(text: str) -> Guid:
            return Guid.from_buffer_copy(uuid.UUID(text).bytes_le)

        class PropertyKey(ctypes.Structure):
            _fields_ = [("fmtid", Guid), ("pid", wintypes.DWORD)]

        class PropVariant(ctypes.Structure):
            _fields_ = [
                ("vt", ctypes.c_ushort),
                ("reserved", ctypes.c_ushort * 3),
                ("value", ctypes.c_void_p),
                ("extra", ctypes.c_void_p),
            ]

        store = ctypes.c_void_p()
        result = ctypes.windll.shell32.SHGetPropertyStoreForWindow(
            wintypes.HWND(hwnd),
            ctypes.byref(guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")),
            ctypes.byref(store),
        )
        if result != 0 or not store:
            return done
        table = ctypes.cast(
            ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0],
            ctypes.POINTER(ctypes.c_void_p),
        )
        set_value = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(PropertyKey),
            ctypes.POINTER(PropVariant),
        )(table[6])
        commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(table[7])
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])
        app_user_model = "9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"
        relaunch = f'"{sys.executable}" "{ROOT / "scripts" / "prophet.py"}" start'
        try:
            # The relaunch values first and the ID last, as Microsoft's sample does.
            for pid, value in (
                (2, relaunch),
                (3, f"{ICON_ICO},0"),
                (4, "Prophet"),
                (5, APP_USER_MODEL_ID),
            ):
                text = ctypes.create_unicode_buffer(value)
                variant = PropVariant(vt=31, value=ctypes.cast(text, ctypes.c_void_p))
                key = PropertyKey(guid(app_user_model), pid)
                if set_value(store, ctypes.byref(key), ctypes.byref(variant)) == 0:
                    done.append(f"property{pid}")
            commit(store)
        finally:
            release(store)
    except Exception:  # Presentation must never stop Prophet from starting.
        pass
    return done


def desktop_dir() -> Path:
    """The user's real Desktop folder (on Windows it may be redirected).

    Asked of Windows directly, with no subprocess: this runs during startup,
    and a slow child process there once delayed the launcher's stop handshake.
    """
    if os.name == "nt":
        found = windows_known_folder("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")
        if found:
            return Path(found)
    return Path.home() / "Desktop"


def windows_known_folder(folder_id: str) -> str | None:
    """SHGetKnownFolderPath for one KNOWNFOLDERID, or None if unavailable."""
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class Guid(ctypes.Structure):
            _fields_ = [
                ("data1", wintypes.DWORD),
                ("data2", wintypes.WORD),
                ("data3", wintypes.WORD),
                ("data4", ctypes.c_ubyte * 8),
            ]

        raw = uuid.UUID(folder_id).bytes_le
        guid = Guid.from_buffer_copy(raw)
        path = ctypes.c_wchar_p()
        result = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(guid), 0, None, ctypes.byref(path)
        )
        try:
            return path.value if result == 0 else None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(path)
    except (AttributeError, OSError, ValueError):
        return None


def shortcut_path(desktop: Path | None = None) -> Path:
    desktop = desktop or desktop_dir()
    if os.name == "nt":
        return desktop / "Prophet.lnk"
    if sys.platform == "darwin":
        return desktop / "Prophet.command"
    return desktop / "prophet.desktop"


def shortcut_text(python: str, root: Path = ROOT) -> str:
    """The file a macOS or Linux shortcut contains."""
    script = root / "scripts" / "prophet.py"
    if sys.platform == "darwin":
        return (
            f'#!/bin/sh\ncd "{root}" && exec "{python}" "{script}" start '
            "--pause-on-error\n"
        )
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Prophet\n"
        "Comment=Start Prophet\n"
        f'Exec="{python}" "{script}" start --pause-on-error\n'
        f"Path={root}\n"
        f"Icon={ICON_PNG}\n"
        "Terminal=true\n"
    )


def create_shortcut(desktop: Path | None = None, python: str | None = None) -> Path:
    """Put a Prophet shortcut on the desktop that starts it with its own icon."""
    path = shortcut_path(desktop)
    python = python or sys.executable
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        script = (
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:PROPHET_LINK);"
            "$s.TargetPath = $env:PROPHET_PYTHON;"
            "$s.Arguments = $env:PROPHET_ARGUMENTS;"
            "$s.WorkingDirectory = $env:PROPHET_ROOT;"
            "$s.IconLocation = $env:PROPHET_ICON + ',0';"
            f"$s.WindowStyle = {SHORTCUT_MINIMIZED};"
            "$s.Description = 'Start Prophet';"
            "$s.Save()"
        )
        # Paths travel as environment variables, so no quoting can break them.
        environment = {
            **os.environ,
            "PROPHET_LINK": str(path),
            "PROPHET_PYTHON": python,
            "PROPHET_ARGUMENTS": (
                f'"{ROOT / "scripts" / "prophet.py"}" start --pause-on-error'
            ),
            "PROPHET_ROOT": str(ROOT),
            "PROPHET_ICON": str(ICON_ICO),
        }
        run_command(
            ["powershell", "-NoProfile", "-Command", script], environment=environment
        )
    else:
        path.write_text(shortcut_text(python), encoding="utf-8")
        path.chmod(0o755)
    return path


def shortcut_hint() -> str | None:
    """One line offering the shortcut, only while there is none."""
    try:
        if shortcut_path().exists():
            return None
    except OSError:
        return None
    return f"Tip: put a Prophet shortcut on your desktop with: {launcher_invocation()} shortcut"


def launcher_invocation() -> str:
    if os.name == "nt":
        return (
            f"py -{sys.version_info.major}.{sys.version_info.minor} scripts\\prophet.py"
        )
    return "python3 scripts/prophet.py"


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare, start, and diagnose the local Prophet application."
    )
    parser.add_argument(
        "command",
        choices=(
            "start",
            "status",
            "doctor",
            "stop",
            "restart",
            "shortcut",
            "export",
            "import",
        ),
        nargs="?",
        default="start",
    )
    parser.add_argument(
        "archive",
        nargs="?",
        type=Path,
        help="For import: the archive written by export on the other computer.",
    )
    parser.add_argument(
        "--to",
        type=Path,
        help="For export: the folder to write the archive to (default: Desktop).",
    )
    parser.add_argument(
        "--copy-only",
        action="store_true",
        help=(
            "For export: keep Prophet running here and do not mark this computer "
            "as moved away; the archive is a backup copy."
        ),
    )
    parser.add_argument(
        "--ignore-move",
        action="store_true",
        help="Start even though this computer's state was moved to another one.",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="Use the Next.js development server instead of a production build.",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not open Prophet in the default browser after startup.",
    )
    parser.add_argument(
        "--pause-on-error",
        action="store_true",
        help=(
            "If Prophet cannot start, keep this window open until Enter is "
            "pressed. Desktop shortcuts use it, so the reason stays readable."
        ),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "status":
            return print_status()
        if args.command == "doctor":
            return print_doctor()
        if args.command == "shortcut":
            path = create_shortcut()
            print(f"Prophet shortcut created: {path}")
            return 0
        if args.command in {"export", "import"}:
            with launcher_operation():
                return move_state(args.command, args.archive, args.to, args.copy_only)
        if args.command == "stop":
            request_owned_stop()
            return 0
        with ExitStack() as operation:
            operation.enter_context(launcher_operation())
            notice = None if args.ignore_move else moved_away_notice()
            if notice:
                raise StartupError(notice)
            if args.command == "restart":
                request_owned_stop()
            start(
                development=args.dev,
                open_browser=not args.no_open,
                startup_complete=operation.close,
            )
        return 0
    except StartupError as exc:
        print(f"\nProphet could not {args.command}:\n{exc}", file=sys.stderr)
        if args.pause_on_error:
            pause_for_reader()
        return 1


def pause_for_reader() -> None:
    """Hold a window opened from a shortcut so its error can be read."""
    if not sys.stdin or not sys.stdin.isatty():
        return
    try:
        input("\nPress Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    raise SystemExit(main())
