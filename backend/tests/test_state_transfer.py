"""Moving Prophet's state between computers: the sealed archive and its guards."""

import io
import json

import pytest

from investos import state_transfer as st


def seal(payload: bytes, passphrase="correct horse battery") -> bytes:
    out = io.BytesIO()
    writer = st.SealedWriter(out, passphrase)
    writer.write(payload)
    writer.close()
    return out.getvalue()


def unseal(blob: bytes, passphrase="correct horse battery") -> bytes:
    return io.BufferedReader(st.SealedReader(io.BytesIO(blob), passphrase)).read()


@pytest.fixture(autouse=True)
def cheap_kdf(monkeypatch):
    # The real cost (2^17) is for archives; tests only need the format.
    monkeypatch.setattr(st, "SCRYPT_N", 2**10)
    monkeypatch.setattr(st, "CHUNK_BYTES", 1024)


@pytest.mark.parametrize("size", [0, 1, 1023, 1024, 1025, 5000])
def test_what_is_sealed_opens_unchanged_at_every_chunk_boundary(size):
    payload = bytes(range(256)) * (size // 256) + bytes(size % 256)
    assert unseal(seal(payload)) == payload


def test_a_wrong_passphrase_is_refused():
    with pytest.raises(st.TransferError, match="Wrong passphrase"):
        unseal(seal(b"state"), "another passphrase")


def test_an_archive_cut_off_in_copying_is_refused():
    blob = seal(b"x" * 5000)
    # Cut at a chunk boundary, too, where no chunk is half there.
    for cut in (len(blob) - 10, len(blob) - (1024 + 16 + 16)):
        with pytest.raises(st.TransferError, match="ends early|damaged"):
            unseal(blob[:cut])


def test_an_altered_archive_is_refused():
    blob = bytearray(seal(b"y" * 3000))
    blob[-40] ^= 1
    with pytest.raises(st.TransferError, match="damaged"):
        unseal(bytes(blob))


def test_data_after_the_end_is_refused():
    with pytest.raises(st.TransferError, match="after its end"):
        unseal(seal(b"z" * 100) + b"extra")


def test_the_archive_states_its_cipher_and_no_secret():
    blob = seal(b"POSTGRES_PASSWORD=hunter2-hunter2")
    header = json.loads(blob[len(st.MAGIC) :].split(b"\n", 1)[0])
    assert header["cipher"] == "AES-256-GCM" and header["kdf"] == "scrypt"
    assert b"hunter2" not in blob


def test_a_non_archive_is_refused():
    with pytest.raises(st.TransferError, match="not a Prophet state archive"):
        unseal(b"PK\x03\x04 a zip file")


def test_rebuilt_private_folders_are_not_packed(tmp_path):
    private = tmp_path / ".prophet-local"
    for name in ("research", "backups", "agent-context", "runtime", "worktrees"):
        (private / name).mkdir(parents=True)
    (private / "moved-away.json").write_text("{}")
    (private / "launcher-operation.lock").write_text("export")
    (private / "notes.md").write_text("kept")
    assert [path.name for path in st._private_entries(tmp_path)] == [
        "notes.md",
        "research",
    ]


def test_an_archive_from_newer_code_asks_for_an_update_first(tmp_path):
    versions = tmp_path / "backend" / "alembic" / "versions"
    versions.mkdir(parents=True)
    (versions / "a1_first.py").write_text('revision = "a1b2c3"\ndown_revision = None\n')
    st._verify_manifest(tmp_path, {"alembic_revision": "a1b2c3"})
    with pytest.raises(st.TransferError, match="git pull"):
        st._verify_manifest(tmp_path, {"alembic_revision": "ffff00"})


def test_the_real_migrations_are_recognized():
    from investos.config import PROJECT_ROOT

    versions = sorted((PROJECT_ROOT / "backend" / "alembic" / "versions").glob("*.py"))
    text = versions[-1].read_text(encoding="utf-8")
    import re

    revision = re.search(r"""^revision[^=]*=\s*["']([^"']+)""", text, re.M).group(1)
    assert st._known_revision(PROJECT_ROOT, revision)


def test_a_short_passphrase_is_refused(monkeypatch):
    monkeypatch.delenv(st.PASSPHRASE_ENV, raising=False)
    monkeypatch.setattr(st.getpass, "getpass", lambda prompt="": "short")
    with pytest.raises(st.TransferError, match="at least"):
        st._passphrase(confirm=True)


def _small_archive(path, passphrase="correct horse battery"):
    import tarfile

    members = {
        "manifest.json": json.dumps(
            {"alembic_revision": "a1b2c3", "database_bytes": 10, "table_rows": {}}
        ).encode(),
        "env": b"POSTGRES_USER=moved\nPOSTGRES_PASSWORD=from-the-archive\n",
        "database.dump": b"dump",
        "data/settings.json": b"{}",
    }
    with path.open("wb") as raw:
        writer = st.SealedWriter(raw, passphrase)
        with tarfile.open(fileobj=writer, mode="w|") as tar:
            for name, body in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
        writer.close()


@pytest.fixture
def this_computer(tmp_path, monkeypatch):
    root = tmp_path / "prophet"
    (root / "data").mkdir(parents=True)
    (root / ".env").write_text("POSTGRES_USER=old\nPOSTGRES_PASSWORD=old\n")
    (root / "data" / "mine.json").write_text("mine")
    monkeypatch.setattr(st, "_passphrase", lambda confirm: "correct horse battery")
    monkeypatch.setattr(st, "_verify_manifest", lambda root, manifest: None)
    archive = tmp_path / "state.prophet"
    _small_archive(archive)
    return root, archive


def _untouched(root):
    assert (root / ".env").read_text() == "POSTGRES_USER=old\nPOSTGRES_PASSWORD=old\n"
    assert (root / "data" / "mine.json").read_text() == "mine"
    assert not (root / ".prophet-local" / "backups").exists()
    staging = root / ".prophet-local" / "import-staging"
    assert not staging.exists() or not any(staging.iterdir())
    assert st._compose_settings == {}


def test_a_database_that_will_not_start_changes_nothing(this_computer, monkeypatch):
    root, archive = this_computer
    started_with = []

    def will_not_start(root):
        started_with.append(dict(st._compose_settings))
        raise st.TransferError("port 5432 is taken")

    monkeypatch.setattr(st, "_start_database", will_not_start)
    with pytest.raises(st.TransferError, match="port 5432"):
        st.import_state(root, archive)
    # It was started with the archive's settings, not this computer's .env.
    assert started_with == [
        {
            "POSTGRES_USER": "moved",
            "POSTGRES_DB": "investos",
            "POSTGRES_PASSWORD": "from-the-archive",
            "POSTGRES_PORT": "5432",
        }
    ]
    _untouched(root)


def test_too_little_disk_space_changes_nothing(this_computer, monkeypatch):
    from collections import namedtuple

    root, archive = this_computer
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(st.shutil, "disk_usage", lambda path: usage(100, 95, 5))
    with pytest.raises(st.TransferError, match="Not enough free disk space"):
        st.import_state(root, archive)
    _untouched(root)


def test_compose_runs_with_the_archive_settings_during_an_import(monkeypatch):
    seen = {}

    def run(args, **kwargs):
        seen.update(kwargs)
        return st.subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(st.shutil, "which", lambda name: "docker")
    monkeypatch.setattr(st.subprocess, "run", run)
    st._compose(".", "ps")
    assert seen["env"] is None  # an export uses the computer's own .env
    monkeypatch.setitem(st._compose_settings, "POSTGRES_PASSWORD", "from-the-archive")
    st._compose(".", "ps")
    assert seen["env"]["POSTGRES_PASSWORD"] == "from-the-archive"
    assert "PATH" in seen["env"] or "Path" in seen["env"]
    st._psql(".", "moved", "postgres", "select 1;")
    assert seen["env"]["POSTGRES_PASSWORD"] == "from-the-archive"
    assert seen["input"] == b"select 1;"


def test_import_validates_the_archive_end_before_starting_postgres(
    this_computer, monkeypatch
):
    root, archive = this_computer
    with archive.open("ab") as handle:
        handle.write(b"extra")
    monkeypatch.setattr(
        st, "_start_database", lambda root: pytest.fail("Database started")
    )
    with pytest.raises(st.TransferError, match="after its end"):
        st.import_state(root, archive)
    _untouched(root)


@pytest.mark.parametrize("failure", ["restore", "count", "cutover"])
def test_failed_import_leaves_the_destination_active(
    this_computer, monkeypatch, failure
):
    root, archive = this_computer
    marker = root / ".prophet-local" / st.MOVED_MARKER
    marker.parent.mkdir()
    marker.write_text("source previously moved")
    calls = []

    def sql(root, user, database, statement, **kwargs):
        if 'rename to :"target"' in statement:
            calls.append("cutover")
            assert (root / "data" / "settings.json").is_file()
            assert not marker.exists()
            if failure == "cutover":
                raise st.TransferError("cutover refused")
        if "drop database" in statement:
            assert kwargs["variables"]["db"].startswith("prophet_import_")
        return "1"

    def compose(root, *args, **kwargs):
        if args[3] == "pg_restore":
            calls.append("restore")
            assert args[-1].startswith("prophet_import_")
            assert (root / "data" / "mine.json").is_file()
            if failure == "restore":
                raise st.TransferError("restore refused")
        else:
            kwargs["stdout"].write(b"backup")

    monkeypatch.setattr(st, "_start_database", lambda root: None)
    monkeypatch.setattr(st, "_psql", sql)
    monkeypatch.setattr(st, "_compose", compose)
    monkeypatch.setattr(
        st,
        "_table_counts",
        lambda *_: {"public.unexpected": 1} if failure == "count" else {},
    )
    with pytest.raises(st.TransferError, match="refused|differs from the archive"):
        st.import_state(root, archive)
    assert calls == (["restore", "cutover"] if failure == "cutover" else ["restore"])
    assert marker.read_text() == "source previously moved"
    assert (root / ".env").read_text() == "POSTGRES_USER=old\nPOSTGRES_PASSWORD=old\n"
    assert (root / "data" / "mine.json").read_text() == "mine"
    assert not (root / "data" / "settings.json").exists()
    assert st._compose_settings == {}


def test_export_fences_the_source_before_publishing_the_archive(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / ".env").write_text("POSTGRES_PASSWORD=disposable")
    marker = root / st.PRIVATE_DIR / st.MOVED_MARKER
    monkeypatch.setattr(st, "_passphrase", lambda confirm: "correct horse battery")
    monkeypatch.setattr(st, "_start_database", lambda root: None)
    monkeypatch.setattr(st, "_alembic_revision", lambda *args: None)
    monkeypatch.setattr(st, "_psql", lambda *args: "1")
    monkeypatch.setattr(
        st, "_dump_with_counts", lambda *args: args[-1].write_bytes(b"x") and {}
    )
    replace = st.os.replace

    def publish(source, target):
        assert json.loads(marker.read_text())["archive"] == target.name
        replace(source, target)

    monkeypatch.setattr(st.os, "replace", publish)
    assert st.export_state(root, tmp_path, mark_moved=True).is_file()
    with pytest.raises(st.TransferError, match="already moved away"):
        st.export_state(root, tmp_path, mark_moved=True)


def test_a_computer_with_no_env_yet_can_run_an_import(tmp_path):
    """Prophet's settings require a database password from .env, which a
    computer receiving its first import does not have; the transfer must not
    load them."""
    import os
    import subprocess
    import sys

    from investos.config import PROJECT_ROOT

    script = "\n".join(
        [
            "import sys",
            "from investos import state_transfer",
            "try:",
            "    state_transfer.main(['import', 'absent.prophet'])",
            "except SystemExit:",
            "    pass",
            "loaded = 'investos.config' in sys.modules",
            "print('settings loaded' if loaded else 'settings not loaded')",
        ]
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT / "backend")},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "No archive at absent.prophet" in result.stderr + result.stdout
    assert "settings not loaded" in result.stdout, result.stdout + result.stderr
    assert st.PROJECT_ROOT == PROJECT_ROOT
