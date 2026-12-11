"""Move Prophet's state to another computer, and back.

``export`` writes one passphrase-encrypted archive holding everything Prophet
keeps outside Git: the database, ``data/`` (settings, connection keys, stored
documents), the private ``.env``, and the private records in
``.prophet-local``. ``import`` restores it on another checkout of the same
code, after backing up whatever that computer already had.

The archive is a tar stream sealed in chunks with AES-256-GCM, under a key
derived from the passphrase with scrypt. Each chunk's associated data names
its position and whether it is the last, so a reordered, altered or cut-off
archive is refused rather than half restored.

Run through the launcher: ``prophet.py export`` and ``prophet.py import``.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import io
import json
import os
import platform
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

FORMAT = 1
MAGIC = b"PROPHET-STATE\n"
CHUNK_BYTES = 4 * 1024 * 1024
# scrypt cost: 2^17 needs 128 MiB and about half a second, the strength
# OWASP lists for scrypt (N=2^17, r=8, p=1).
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**17, 8, 1
PASSPHRASE_ENV = "PROPHET_STATE_PASSPHRASE"
MIN_PASSPHRASE_CHARS = 12

# What moves. Everything else in the checkout comes from Git.
DATA_DIR = "data"
ENV_FILE = ".env"
PRIVATE_DIR = ".prophet-local"
# Private folders that are rebuilt on each computer rather than moved:
# agent context is synced from its own repository; runtime holds this
# computer's launcher logs, cache and control files.
PRIVATE_SKIP = {
    "agent-context",
    "runtime",
    "backups",
    "worktrees",
    "tools-cache",
    "__pycache__",
    "import-staging",
    "launcher-operation.lock",
}
MOVED_MARKER = "moved-away.json"


class TransferError(RuntimeError):
    """A move that cannot go ahead, in words the owner can act on."""


# --- Encryption ---------------------------------------------------------


def _key(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(
        passphrase.encode("utf-8")
    )


def _aad(header: bytes, index: int, final: bool) -> bytes:
    return header + struct.pack(">QB", index, 1 if final else 0)


class SealedWriter(io.RawIOBase):
    """A write-only stream that seals what it is given, chunk by chunk."""

    def __init__(self, target: BinaryIO, passphrase: str):
        self._target = target
        salt = secrets.token_bytes(16)
        self._header = (
            MAGIC
            + json.dumps(
                {
                    "format": FORMAT,
                    "kdf": "scrypt",
                    "n": SCRYPT_N,
                    "r": SCRYPT_R,
                    "p": SCRYPT_P,
                    "salt": base64.b64encode(salt).decode(),
                    "cipher": "AES-256-GCM",
                    "chunk": CHUNK_BYTES,
                },
                sort_keys=True,
            ).encode()
            + b"\n"
        )
        self._aead = AESGCM(_key(passphrase, salt))
        self._prefix = secrets.token_bytes(4)
        self._buffer = bytearray()
        self._index = 0
        self._sealed = False
        target.write(self._header)

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        self._buffer += data
        while len(self._buffer) > CHUNK_BYTES:
            self._seal(bytes(self._buffer[:CHUNK_BYTES]), final=False)
            del self._buffer[:CHUNK_BYTES]
        return len(data)

    def _seal(self, plain: bytes, *, final: bool) -> None:
        nonce = self._prefix + struct.pack(">Q", self._index)
        sealed = self._aead.encrypt(
            nonce, plain, _aad(self._header, self._index, final)
        )
        self._target.write(struct.pack(">I", len(sealed)) + nonce + sealed)
        self._index += 1

    def close(self) -> None:
        if not self._sealed:
            self._seal(bytes(self._buffer), final=True)
            self._buffer.clear()
            self._sealed = True
        super().close()


class SealedReader(io.RawIOBase):
    """A read-only stream that opens a SealedWriter's output."""

    def __init__(self, source: BinaryIO, passphrase: str):
        self._source = source
        magic = source.read(len(MAGIC))
        if magic != MAGIC:
            raise TransferError("This file is not a Prophet state archive.")
        line = source.readline()
        try:
            params = json.loads(line)
        except ValueError as exc:
            raise TransferError("The archive's header is damaged.") from exc
        if params.get("format") != FORMAT:
            raise TransferError(
                "This archive was written by a different Prophet version. "
                "Update this checkout and try again."
            )
        self._header = magic + line
        salt = base64.b64decode(params["salt"])
        self._aead = AESGCM(
            Scrypt(
                salt=salt,
                length=32,
                n=int(params["n"]),
                r=int(params["r"]),
                p=int(params["p"]),
            ).derive(passphrase.encode("utf-8"))
        )
        self._plain = b""
        self._index = 0
        self._ended = False

    def readable(self) -> bool:
        return True

    def _open_next(self) -> None:
        size_bytes = self._source.read(4)
        if len(size_bytes) < 4:
            raise TransferError(
                "The archive ends early: it was cut off while copying. "
                "Copy it again from the other computer."
            )
        (size,) = struct.unpack(">I", size_bytes)
        nonce = self._source.read(12)
        sealed = self._source.read(size)
        if len(nonce) < 12 or len(sealed) < size:
            raise TransferError(
                "The archive ends early: it was cut off while copying. "
                "Copy it again from the other computer."
            )
        for final in (False, True):
            try:
                self._plain = self._aead.decrypt(
                    nonce, sealed, _aad(self._header, self._index, final)
                )
            except InvalidTag:
                continue
            self._index += 1
            self._ended = final
            return
        if self._index == 0:
            raise TransferError("Wrong passphrase, or the archive is damaged.")
        raise TransferError("The archive is damaged: part of it does not verify.")

    def readinto(self, buffer) -> int:
        while not self._plain and not self._ended:
            self._open_next()
        if not self._plain:
            if self._source.read(1):
                raise TransferError("The archive has data after its end.")
            return 0
        count = min(len(buffer), len(self._plain))
        buffer[:count] = self._plain[:count]
        self._plain = self._plain[count:]
        return count


# --- The database, through the Compose service ---------------------------


def env_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def _database_names(values: dict[str, str]) -> tuple[str, str]:
    return values.get("POSTGRES_USER", "investos"), values.get(
        "POSTGRES_DB", "investos"
    )


# The database settings Compose runs with during an import: the archive's,
# given to Compose directly, so the database can be started and checked before
# any file on this computer is replaced, even on one with no .env yet.
_compose_settings: dict[str, str] = {}


def _compose(
    root: Path, *args: str, stdin=None, stdout=None, input_bytes=None, check=True
):
    docker = shutil.which("docker")
    if not docker:
        raise TransferError("Docker is needed to move the database. Install it first.")
    result = subprocess.run(
        [docker, "compose", *args],
        cwd=root,
        env={**os.environ, **_compose_settings} if _compose_settings else None,
        stdin=stdin,
        input=input_bytes,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise TransferError(f"docker compose {args[0]} failed: {detail[-600:]}")
    return result


def _start_database(root: Path) -> None:
    _compose(root, "up", "-d", "db")
    for _ in range(90):
        if (
            _compose(root, "exec", "-T", "db", "pg_isready", check=False).returncode
            == 0
        ):
            return
        time.sleep(1)
    raise TransferError(
        "PostgreSQL did not become ready. See `docker compose logs db`."
    )


def _psql_value(value: str) -> str:
    # psql meta-command quoting: doubled single quotes, and backslashes escaped.
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _psql(
    root: Path,
    user: str,
    database: str,
    sql: str,
    *,
    check=True,
    variables: dict[str, str] | None = None,
) -> str:
    """Run constant SQL inside the database container. Values reach it as psql
    variables (:'name', :"name"), set over stdin with the SQL, so a password
    never appears in a process list and no value is pasted into SQL text."""
    preamble = "".join(
        f"\\set {name} {_psql_value(value)}\n"
        for name, value in (variables or {}).items()
    )
    result = _compose(
        root,
        "exec",
        "-T",
        "db",
        "psql",
        "-X",
        "-v",
        "ON_ERROR_STOP=1",
        "-At",
        "-U",
        user,
        "-d",
        database,
        input_bytes=(preamble + sql).encode("utf-8"),
        check=False,
    )
    if result.returncode != 0:
        if check:
            raise TransferError(
                "PostgreSQL refused a step of the move: "
                + result.stderr.decode("utf-8", "replace").strip()[-600:]
            )
        return ""
    return result.stdout.decode("utf-8", "replace")


COUNT_ROWS = """
select format('%I.%I', schemaname, tablename),
       (xpath('/row/c/text()', query_to_xml(
           format('select count(*) as c from %I.%I', schemaname, tablename),
           false, true, '')))[1]::text::bigint
from pg_tables
where schemaname not in ('pg_catalog', 'information_schema')
order by 1;
"""
CONTAINER_DUMP = "/tmp/prophet-state.dump"  # nosec B108: inside the database container
DUMP_FAILED = "PROPHET_DUMP_FAILED"
# psql script: the transaction's snapshot, then pg_dump on it from the shell
# inside the container. Paths and markers here match the two constants above.
DUMP_IN_SNAPSHOT = """
begin isolation level repeatable read read only;
select pg_export_snapshot() as snapshot \\gset
\\setenv PROPHET_SNAPSHOT :snapshot
\\setenv PGUSER :user
\\setenv PGDATABASE :db
\\! pg_dump --snapshot="$PROPHET_SNAPSHOT" --format=custom --no-owner --no-privileges -f /tmp/prophet-state.dump || echo PROPHET_DUMP_FAILED
"""


def _parse_counts(out: str) -> dict[str, int]:
    counts = {}
    for line in out.splitlines():
        name, _, count = line.rpartition("|")
        if name and count.isdigit():
            counts[name] = int(count)
    return counts


def _table_counts(root: Path, user: str, database: str) -> dict[str, int]:
    return _parse_counts(_psql(root, user, database, COUNT_ROWS))


def _dump_with_counts(
    root: Path, user: str, database: str, target: Path
) -> dict[str, int]:
    """Dump the database and count its rows from one snapshot.

    One read-only repeatable-read transaction exports its snapshot; pg_dump
    runs inside the container on that snapshot, and the counts are taken in
    the same transaction. The counts then describe exactly what the dump
    holds, even while Prophet keeps writing (export --copy-only)."""
    out = _psql(
        root,
        user,
        database,
        "".join((DUMP_IN_SNAPSHOT, COUNT_ROWS, "commit;\n")),
        variables={"user": user, "db": database},
    )
    if DUMP_FAILED in out:
        raise TransferError("pg_dump failed inside the database container.")
    try:
        with target.open("wb") as handle:
            _compose(root, "exec", "-T", "db", "cat", CONTAINER_DUMP, stdout=handle)
    finally:
        _compose(root, "exec", "-T", "db", "rm", "-f", CONTAINER_DUMP, check=False)
    if target.stat().st_size == 0:
        raise TransferError("The database dump came out empty.")
    return _parse_counts(out)


def _alembic_revision(root: Path, user: str, database: str) -> str | None:
    out = _psql(
        root,
        user,
        database,
        "select version_num from alembic_version;",
        check=False,
    ).strip()
    return out or None


def _known_revision(root: Path, revision: str) -> bool:
    pattern = re.compile(
        rf"""^revision\s*(?::\s*str\s*)?=\s*["']{re.escape(revision)}["']""", re.M
    )
    return any(
        pattern.search(path.read_text(encoding="utf-8", errors="replace"))
        for path in (root / "backend" / "alembic" / "versions").glob("*.py")
    )


def _git_commit(root: Path) -> str | None:
    git = shutil.which("git")
    if not git:
        return None
    result = subprocess.run(
        [git, "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
    )
    return result.stdout.strip() or None


# --- Export ---------------------------------------------------------------


def _private_entries(root: Path) -> list[Path]:
    private = root / PRIVATE_DIR
    if not private.is_dir():
        return []
    return sorted(
        path
        for path in private.iterdir()
        if path.name not in PRIVATE_SKIP and path.name != MOVED_MARKER
    )


def _passphrase(*, confirm: bool) -> str:
    supplied = os.environ.get(PASSPHRASE_ENV)
    if supplied:
        return supplied
    first = getpass.getpass("Passphrase for the archive: ")
    if confirm:
        if len(first) < MIN_PASSPHRASE_CHARS:
            raise TransferError(
                f"Use a passphrase of at least {MIN_PASSPHRASE_CHARS} characters."
            )
        if getpass.getpass("Type it again: ") != first:
            raise TransferError("The two passphrases differ. Nothing was written.")
    return first


def export_state(root: Path, out_dir: Path, *, mark_moved: bool) -> Path:
    env_path = root / ENV_FILE
    if not env_path.exists():
        raise TransferError("This checkout has no .env, so there is no state to move.")
    marker = root / PRIVATE_DIR / MOVED_MARKER
    if mark_moved and marker.exists():
        raise TransferError(
            "This computer has already moved away. Export from the current computer."
        )
    user, database = _database_names(env_values(env_path))
    passphrase = _passphrase(confirm=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    archive = out_dir / f"prophet-state-{stamp}.prophet"
    if archive.exists():
        raise TransferError(
            "An archive has already been written with this timestamp. Retry the export."
        )
    partial = archive.with_suffix(".partial")
    scratch = tempfile.TemporaryDirectory(prefix="prophet-export-")
    dump = Path(scratch.name) / "database.dump"

    marked = False
    try:
        print("Reading the database...")
        _start_database(root)
        revision = _alembic_revision(root, user, database)
        database_bytes = int(
            _psql(
                root, user, database, "select pg_database_size(current_database());"
            ).strip()
        )
        counts = _dump_with_counts(root, user, database, dump)
        manifest = {
            "format": FORMAT,
            "created_at": datetime.now(UTC).isoformat(),
            "source_platform": platform.system(),
            "git_commit": _git_commit(root),
            "alembic_revision": revision,
            "table_rows": counts,
            "database_dump_bytes": dump.stat().st_size,
            "database_bytes": database_bytes,
            "moved": mark_moved,
        }
        print("Writing the encrypted archive...")
        with partial.open("wb") as raw:
            sealed = SealedWriter(raw, passphrase)
            with tarfile.open(
                fileobj=sealed, mode="w|", format=tarfile.PAX_FORMAT
            ) as tar:
                body = json.dumps(manifest, indent=2).encode()
                info = tarfile.TarInfo("manifest.json")
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
                tar.add(dump, arcname="database.dump")
                tar.add(env_path, arcname="env")
                if (root / DATA_DIR).is_dir():
                    tar.add(root / DATA_DIR, arcname=DATA_DIR)
                for entry in _private_entries(root):
                    tar.add(entry, arcname=f"private/{entry.name}")
            sealed.close()
        if mark_moved:
            marker.parent.mkdir(parents=True, exist_ok=True)
            with marker.open("x", encoding="utf-8") as handle:
                marked = True
                json.dump(
                    {"archive": archive.name, "exported_at": manifest["created_at"]},
                    handle,
                )
                handle.flush()
                os.fsync(handle.fileno())
        os.replace(partial, archive)
    finally:
        if marked and not archive.exists():
            marker.unlink(missing_ok=True)
        partial.unlink(missing_ok=True)
        scratch.cleanup()

    size_gb = archive.stat().st_size / 1e9
    print(f"Archive written: {archive} ({size_gb:.1f} GB)")
    print(
        f"It holds {len(counts)} tables, {sum(counts.values()):,} rows, "
        "data/, .env and private records, encrypted with your passphrase."
    )
    return archive


# --- Import ---------------------------------------------------------------


def _verify_manifest(root: Path, manifest: dict) -> None:
    revision = manifest.get("alembic_revision")
    if revision and not _known_revision(root, revision):
        raise TransferError(
            "This checkout's code is older than the archive's database. "
            "Update it first (git pull), then import again."
        )


def _back_up_database(root: Path, target: Path, admin: str, database: str) -> None:
    exists = _psql(
        root,
        admin,
        "postgres",
        "select 1 from pg_database where datname = :'db';",
        variables={"db": database},
    ).strip()
    if exists:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with target.open("wb") as handle:
            _compose(
                root,
                "exec",
                "-T",
                "db",
                "pg_dump",
                "--format=custom",
                "-U",
                admin,
                "-d",
                database,
                stdout=handle,
            )


@contextmanager
def _install_files(root: Path, staging: Path, backup: Path):
    private = root / PRIVATE_DIR
    pairs = [
        (staging / "env", root / ENV_FILE, backup / ENV_FILE),
        (staging / DATA_DIR, root / DATA_DIR, backup / DATA_DIR),
    ]
    private_staged = staging / "private"
    if private_staged.is_dir():
        pairs.extend(
            (entry, private / entry.name, backup / f"private-{entry.name}")
            for entry in private_staged.iterdir()
            if entry.name not in PRIVATE_SKIP and entry.name != MOVED_MARKER
        )
    archived_backups = private_staged / "backups"
    reverted = []
    try:
        for incoming, target, previous in pairs:
            if target.exists():
                backup.mkdir(parents=True, exist_ok=True, mode=0o700)
                target.rename(previous)
                reverted.append((previous, target))
            if incoming.exists():
                incoming.rename(target)
                reverted.append((target, incoming))
        if archived_backups.exists():
            backup.mkdir(parents=True, exist_ok=True, mode=0o700)
            target = backup / "imported-backups"
            archived_backups.rename(target)
            reverted.append((target, archived_backups))
        marker = private / MOVED_MARKER
        if marker.exists():
            backup.mkdir(parents=True, exist_ok=True, mode=0o700)
            previous_marker = backup / MOVED_MARKER
            marker.rename(previous_marker)
            reverted.append((previous_marker, marker))
        yield
    except BaseException:
        for source, target in reversed(reverted):
            source.rename(target)
        raise


def _need_space(root: Path, needed: int, what: str) -> None:
    free = shutil.disk_usage(root).free
    if needed and free < needed:
        raise TransferError(
            f"Not enough free disk space for {what}: {needed / 1e9:.1f} GB needed, "
            f"{free / 1e9:.1f} GB free. Nothing on this computer was changed."
        )


def _superuser(root: Path, candidates: list[str]) -> str:
    for user in dict.fromkeys(candidates):
        if (
            _psql(
                root,
                user,
                "postgres",
                "select 1 from pg_roles where rolname = current_user and rolsuper;",
                check=False,
            ).strip()
            == "1"
        ):
            return user
    raise TransferError(
        "Could not sign in to this computer's PostgreSQL as "
        + " or ".join(candidates)
        + "."
    )


def _restore_staged_database(
    root: Path,
    dump: Path,
    admin: str,
    user: str,
    database: str,
    expected: dict[str, int],
) -> dict[str, int]:
    _psql(
        root,
        admin,
        "postgres",
        """
        select format('create role %I nologin', :'user')
        where not exists (select from pg_roles where rolname = :'user')
        \\gexec
        create database :"db" owner :"user" template template0;
        """,
        variables={"user": user, "db": database},
    )
    with dump.open("rb") as handle:
        _compose(
            root,
            "exec",
            "-T",
            "db",
            "pg_restore",
            "--single-transaction",
            "--no-owner",
            "--role",
            user,
            "-U",
            admin,
            "-d",
            database,
            stdin=handle,
        )
    restored = _table_counts(root, admin, database)
    if restored != expected:
        different = {
            table
            for table in restored.keys() | expected.keys()
            if restored.get(table) != expected.get(table)
        }
        sample = ", ".join(
            f"{table} {expected.get(table)}->{restored.get(table)}"
            for table in sorted(different)[:5]
        )
        raise TransferError(
            f"The restored database differs from the archive in {len(different)} "
            f"tables ({sample}). The active copy was not replaced."
        )
    return restored


def _discard_database(root: Path, admin: str, database: str) -> None:
    try:
        _psql(
            root,
            admin,
            "postgres",
            'drop database if exists :"db";',
            variables={"db": database},
        )
    except (OSError, TransferError):
        print(
            f"The temporary database {database} could not be removed.", file=sys.stderr
        )


def import_state(root: Path, archive: Path) -> dict:
    if not archive.is_file():
        raise TransferError(f"No archive at {archive}.")
    if (root / PRIVATE_DIR / MOVED_MARKER).exists():
        print("This computer was marked as moved away; importing brings it back.")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    _need_space(root, archive.stat().st_size, "opening the archive")
    passphrase = _passphrase(confirm=False)
    suffix = secrets.token_hex(8)
    staging = root / PRIVATE_DIR / "import-staging" / f"{stamp}-{suffix}"
    staging.mkdir(parents=True, mode=0o700)
    try:
        print("Opening and checking the archive...")
        with archive.open("rb") as raw:
            reader = io.BufferedReader(SealedReader(raw, passphrase), CHUNK_BYTES)
            with tarfile.open(fileobj=reader, mode="r|") as tar:
                tar.extractall(staging, filter="data")
            while reader.read(CHUNK_BYTES):
                pass
        manifest = json.loads((staging / "manifest.json").read_text(encoding="utf-8"))
        _verify_manifest(root, manifest)

        _need_space(root, int(manifest.get("database_bytes") or 0), "the database")
        old_values = env_values(root / ENV_FILE)
        new_values = env_values(staging / "env")
        user, database = _database_names(new_values)
        password = new_values.get("POSTGRES_PASSWORD", "")
        if not password or not (staging / "database.dump").is_file():
            raise TransferError("The archive is missing database settings or its dump.")
        _compose_settings.update(
            POSTGRES_USER=user,
            POSTGRES_DB=database,
            POSTGRES_PASSWORD=password,
            POSTGRES_PORT=new_values.get("POSTGRES_PORT") or "5432",
        )
        print("Starting this computer's database...")
        _start_database(root)
        admin = _superuser(
            root, [u for u in (old_values.get("POSTGRES_USER"), user, "postgres") if u]
        )

        staged_database = f"prophet_import_{suffix}"
        previous_database = f"prophet_before_import_{suffix}"
        backup = root / PRIVATE_DIR / "backups" / f"before-import-{stamp}-{suffix}"
        env_path = staging / "env"
        try:
            env_path.chmod(0o600)
            print("Restoring and checking a separate database...")
            restored = _restore_staged_database(
                root,
                staging / "database.dump",
                admin,
                user,
                staged_database,
                manifest.get("table_rows") or {},
            )
            if old_values:
                old_database = _database_names(old_values)[1]
                _back_up_database(root, backup / "database.dump", admin, old_database)
                if database != old_database:
                    _back_up_database(
                        root, backup / "replaced-database.dump", admin, database
                    )
            with _install_files(root, staging, backup):
                _psql(
                    root,
                    admin,
                    "postgres",
                    """
                    begin;
                    select format('alter database %I rename to %I', :'target', :'previous')
                    where exists (select from pg_database where datname = :'target')
                    \\gexec
                    alter database :"staged" rename to :"target";
                    alter role :"user" login password :'password';
                    commit;
                    """,
                    variables={
                        "target": database,
                        "previous": previous_database,
                        "staged": staged_database,
                        "user": user,
                        "password": password,
                    },
                )
        except BaseException:
            _discard_database(root, admin, staged_database)
            raise
        else:
            _discard_database(root, admin, previous_database)
            if backup.exists():
                print(f"This computer's previous state is kept in {backup}.")
        print(
            f"Restored {len(restored)} tables and {sum(restored.values()):,} rows, "
            "matching the archive."
        )
        return manifest
    finally:
        _compose_settings.clear()
        shutil.rmtree(staging, ignore_errors=True)


# Prophet's checkout. Not taken from investos.config: its settings need a
# database password, and a computer receiving its first import has no .env yet.
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    export = sub.add_parser("export")
    export.add_argument("--to", type=Path, required=True)
    export.add_argument("--copy-only", action="store_true")
    export.add_argument("--root", type=Path, default=PROJECT_ROOT)
    restore = sub.add_parser("import")
    restore.add_argument("archive", type=Path)
    restore.add_argument("--root", type=Path, default=PROJECT_ROOT)
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            export_state(args.root, args.to, mark_moved=not args.copy_only)
        else:
            import_state(args.root, args.archive)
    except (OSError, ValueError, tarfile.TarError, TransferError) as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 2  # Tell the launcher this failure was handled.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
