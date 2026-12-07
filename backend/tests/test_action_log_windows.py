"""Recency checks on the action log are bounded by time, not by a count."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from investos.services.agent_action_log import AgentActionLogService


@pytest.fixture
def log(monkeypatch, tmp_path):
    path = tmp_path / "agent_actions.jsonl"
    monkeypatch.setattr(AgentActionLogService, "_log_path", staticmethod(lambda: path))

    def write(entries):
        with path.open("a", encoding="utf-8") as handle:
            for entry in entries:
                handle.write(json.dumps(entry) + "\n")

    return write


def _entry(minutes_ago, action_type, subject_id=None, **extra):
    return {
        "timestamp": (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat(),
        "action_type": action_type,
        "status": "ok",
        "subject_id": subject_id,
        "subject_type": "entity" if subject_id else None,
        "metadata": extra,
    }


def test_a_review_two_hours_ago_is_seen_behind_a_thousand_newer_entries(log):
    """The live failure: about 416 entries an hour, a 400-entry window, and a
    once-a-day review that ran every 70 to 90 minutes."""
    log([_entry(120, "agent_reflection", "synthetic-subject")])
    log([_entry(119 - index * 0.1, "news_capture") for index in range(1000)])
    assert AgentActionLogService.has_recent_subject_attempt(
        "synthetic-subject",
        subject_type="entity",
        action_type="agent_reflection",
        within_seconds=24 * 60 * 60,
    )


def test_an_attempt_outside_the_window_is_not_counted(log):
    log([_entry(25 * 60, "agent_reflection", "synthetic-subject")])
    log([_entry(10, "news_capture")])
    assert not AgentActionLogService.has_recent_subject_attempt(
        "synthetic-subject",
        action_type="agent_reflection",
        within_seconds=24 * 60 * 60,
    )


def test_fingerprints_and_question_attempts_use_the_same_window(log):
    log([_entry(180, "strategist_cycle", decision_fingerprint="synthetic-print")])
    log(
        [
            {
                **_entry(170, "external_research", question_id="synthetic-q"),
                "status": "no_result",
            }
        ]
    )
    log([_entry(169 - index * 0.1, "news_capture") for index in range(1000)])
    assert AgentActionLogService.has_recent_fingerprint(
        "synthetic-print", action_type="strategist_cycle", within_seconds=4 * 60 * 60
    )
    assert AgentActionLogService.has_recent_question_attempt("synthetic-q")


def test_recent_reads_newest_first_across_blocks_and_skips_broken_lines(
    log, monkeypatch
):
    log([_entry(30 - index, "news_capture", note=index) for index in range(30)])
    path = AgentActionLogService._log_path()
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{not json\n\n")
    log([_entry(0, "risk_refresh", note="last")])
    original = AgentActionLogService._newest_first.__func__
    monkeypatch.setattr(
        AgentActionLogService,
        "_newest_first",
        classmethod(lambda cls: original(cls, block_size=64)),
    )
    entries = AgentActionLogService.recent(limit=5)
    assert [entry["metadata"]["note"] for entry in entries] == ["last", 29, 28, 27, 26]
    assert len(AgentActionLogService.recent(limit=100)) == 31


def test_research_log_reads_only_its_newest_entries(tmp_path, monkeypatch):
    import json

    from investos.config import settings
    from investos.services.research import ResearchService

    monkeypatch.setattr(settings, "STORAGE_DIR", str(tmp_path))
    legacy = ResearchService._legacy_usage_log_path()
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(
        json.dumps(
            {
                "timestamp": "2026-10-01T00:00:00",
                "provider": "tavily",
                "estimated_credits": 5,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    current = ResearchService._usage_log_path()
    month = datetime.now(UTC).strftime("%Y-%m")
    with current.open("w", encoding="utf-8") as handle:
        for day in range(1, 4):
            handle.write(
                json.dumps(
                    {
                        "timestamp": f"{month}-0{day}T00:00:00",
                        "provider": "tavily",
                        "estimated_credits": 2,
                        "note": day,
                    }
                )
                + "\n"
            )
    newest = ResearchService.recent_request_log(limit=2)
    assert [entry["note"] for entry in newest] == [3, 2]
    assert len(ResearchService.recent_request_log(limit=10)) == 4
    assert ResearchService._tavily_credits_used_this_month() == 6
