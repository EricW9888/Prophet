"""Read an append-only JSON-lines log from its end.

Prophet's logs are append-only and grow without bound (the research request
log passed 40 MB). Readers usually want the newest entries, so they read
backwards in blocks and stop as soon as they have what they need, instead of
reading and parsing the whole file.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _parse(raw: bytes) -> dict[str, Any] | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        entry = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return entry if isinstance(entry, dict) else None


def newest_first(path: Path, block_size: int = 1 << 20) -> Iterator[dict[str, Any]]:
    """Entries from the end of the log backwards, reading only as far as the
    caller iterates. Broken lines are skipped."""
    if not path.exists():
        return
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            position = handle.tell()
            carry = b""
            while position > 0:
                step = min(block_size, position)
                position -= step
                handle.seek(position)
                lines = (handle.read(step) + carry).split(b"\n")
                # The first piece may be a partial line; keep it for the next block.
                carry = lines.pop(0) if position > 0 else b""
                for raw in reversed(lines):
                    entry = _parse(raw)
                    if entry is not None:
                        yield entry
            entry = _parse(carry)
            if entry is not None:
                yield entry
    except OSError as exc:
        logger.warning("Could not read %s: %s", path.name, exc)
