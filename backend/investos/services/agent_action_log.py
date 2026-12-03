from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from investos.config import settings


class AgentActionLogService:
    @staticmethod
    def is_routine_action(item: dict) -> bool:
        return (
            item.get("source") == "automation"
            and item.get("status") == "ok"
            and item.get("action_type")
            in {"market_data_refresh", "risk_refresh", "database_backup"}
        )

    @staticmethod
    def _log_path() -> Path:
        path = Path(settings.STORAGE_DIR) / "_system" / "agent_actions.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @classmethod
    def _newest_first(cls, block_size: int = 1 << 20):
        """Entries from the end of the log backwards, reading only as far as
        the caller iterates (the log is append-only and was 85 MB on
        2026-12-03; every check read all of it)."""
        path = cls._log_path()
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
                        entry = cls._parse(raw)
                        if entry is not None:
                            yield entry
                entry = cls._parse(carry)
                if entry is not None:
                    yield entry
        except OSError:
            import logging

            logging.getLogger(__name__).exception("Masked failure caught")

    @staticmethod
    def _parse(raw: bytes) -> dict[str, Any] | None:
        raw = raw.strip()
        if not raw:
            return None
        try:
            entry = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return entry if isinstance(entry, dict) else None

    @staticmethod
    def _timestamp(entry: dict) -> datetime | None:
        raw = str(entry.get("timestamp") or "").strip()
        if not raw:
            return None
        try:
            timestamp = datetime.fromisoformat(raw)
        except ValueError:
            return None
        return timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=UTC)

    @classmethod
    def _entries_since(cls, within_seconds: int):
        """Every entry in the window, newest first: bounded by time, not by a
        count (2026-12-03: about 416 entries an hour made a 400-entry window
        cover less than an hour, and a once-a-day review ran hourly). Writers
        append in time order; a little slack covers concurrent appends."""
        cutoff = datetime.now(UTC) - timedelta(seconds=within_seconds)
        stop = cutoff - timedelta(minutes=10)
        for entry in cls._newest_first():
            timestamp = cls._timestamp(entry)
            if timestamp is None:
                continue
            if timestamp < stop:
                return
            if timestamp >= cutoff:
                yield entry

    @classmethod
    def append(
        cls,
        *,
        source: str,
        action_type: str,
        status: str,
        summary: str,
        subject_id: str | None = None,
        subject_type: str | None = None,
        subject_name: str | None = None,
        session_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        entry = {
            "id": str(uuid4()),
            "timestamp": datetime.now(UTC).isoformat(),
            "source": source,
            "action_type": action_type,
            "status": status,
            "summary": summary,
            "subject_id": subject_id,
            "subject_type": subject_type,
            "subject_name": subject_name,
            "session_id": session_id,
            "metadata": metadata or {},
        }
        try:
            with cls._log_path().open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=True, default=str) + "\n")
        except Exception as exc:
            import logging

            logging.getLogger(__name__).exception("Masked failure caught")
            return

    @classmethod
    def recent(
        cls,
        limit: int = 40,
        *,
        source: str | None = None,
        action_type: str | None = None,
        status: str | None = None,
        session_id: str | None = None,
        include_internal: bool = False,
        include_routine: bool = True,
    ) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for entry in cls._newest_first():
            if source and str(entry.get("source") or "") != source:
                continue
            if action_type and str(entry.get("action_type") or "") != action_type:
                continue
            if status and str(entry.get("status") or "") != status:
                continue
            if session_id and str(entry.get("session_id") or "") != session_id:
                continue
            if not include_routine and cls.is_routine_action(entry):
                continue
            metadata = entry.get("metadata")
            if (
                not include_internal
                and isinstance(metadata, dict)
                and metadata.get("internal_state") is True
            ):
                continue
            entries.append(entry)
            if len(entries) >= limit:
                break
        return entries

    @classmethod
    def has_recent_question_attempt(
        cls,
        question_id: str,
        *,
        statuses: tuple[str, ...] = ("empty_result", "no_result", "research_failed"),
        within_seconds: int = 4 * 60 * 60,
    ) -> bool:
        for entry in cls._entries_since(within_seconds):
            metadata = entry.get("metadata")
            if (
                isinstance(metadata, dict)
                and str(metadata.get("question_id") or "") == question_id
                and str(entry.get("status") or "") in statuses
            ):
                return True
        return False

    @classmethod
    def has_recent_subject_attempt(
        cls,
        subject_id: str,
        *,
        subject_type: str | None = None,
        action_type: str | None = None,
        statuses: tuple[str, ...] | None = None,
        within_seconds: int = 24 * 60 * 60,
    ) -> bool:
        for entry in cls._entries_since(within_seconds):
            if action_type and str(entry.get("action_type") or "") != action_type:
                continue
            if statuses is not None and str(entry.get("status") or "") not in statuses:
                continue
            entry_subject_id = str(entry.get("subject_id") or "").strip()
            entry_subject_type = str(entry.get("subject_type") or "").strip()
            if not entry_subject_id:
                metadata = entry.get("metadata")
                if isinstance(metadata, dict):
                    entry_subject_id = str(metadata.get("subject_id") or "").strip()
                    entry_subject_type = str(metadata.get("subject_type") or "").strip()
            if entry_subject_id != subject_id:
                continue
            if subject_type is not None and entry_subject_type != subject_type:
                continue
            return True
        return False

    @classmethod
    def has_recent_fingerprint(
        cls,
        fingerprint: str,
        *,
        action_type: str,
        within_seconds: int,
    ) -> bool:
        clean_fingerprint = str(fingerprint or "").strip()
        if not clean_fingerprint:
            return False
        for entry in cls._entries_since(within_seconds):
            if str(entry.get("action_type") or "") != action_type:
                continue
            metadata = entry.get("metadata")
            if (
                isinstance(metadata, dict)
                and str(metadata.get("decision_fingerprint") or "") == clean_fingerprint
            ):
                return True
        return False
