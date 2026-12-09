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
    (private / "notes.md").write_text("kept")
    assert [path.name for path in st._private_entries(tmp_path)] == [
        "backups",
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
