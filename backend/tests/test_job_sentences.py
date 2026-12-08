"""Every background job says what its run did in a sentence.

Settings shows a job's sentence; without one it falls back to the job's
internal key=value telemetry, which is not written for people.
"""

import ast
import inspect
from unittest.mock import AsyncMock, Mock

import pytest

from investos.services import automation
from investos.services.automation import AutomationCoordinator, JobTelemetry


def _registered_jobs():
    tree = ast.parse(inspect.getsource(automation))
    jobs = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_register_job"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[1], ast.Attribute)
        ):
            jobs[node.args[0].value] = node.args[1].attr
    return jobs


def _writes_a_sentence(func: ast.AST) -> bool:
    """A sentence is written outside error handling: telemetry.summary is
    assigned, or the run is logged with a summary."""
    in_handlers = {
        id(inner)
        for node in ast.walk(func)
        if isinstance(node, ast.ExceptHandler)
        for inner in ast.walk(node)
    }
    for node in ast.walk(func):
        if id(node) in in_handlers:
            continue
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Attribute) and target.attr == "summary"
            for target in node.targets
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_log_job_action"
        ):
            return True
    return False


def test_every_registered_job_writes_a_sentence_for_a_normal_run():
    tree = ast.parse(inspect.getsource(automation))
    methods = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    jobs = _registered_jobs()
    assert len(jobs) >= 30
    silent = sorted(
        name for name, method in jobs.items() if not _writes_a_sentence(methods[method])
    )
    assert silent == []


@pytest.fixture
def coordinator(monkeypatch):
    coordinator = AutomationCoordinator()
    monkeypatch.setattr(coordinator, "_log_job_action", Mock())
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(automation, "async_session_maker", lambda: session)
    return coordinator


async def test_briefing_ranking_reports_in_words(coordinator, monkeypatch):
    coordinator.telemetry["briefing_refresh"] = JobTelemetry("briefing_refresh", 900)
    monkeypatch.setattr(
        "investos.services.briefing.refresh_briefing",
        AsyncMock(return_value={"status": "ranked", "stories": 8, "candidates": 20}),
    )
    await coordinator._run_briefing_refresh()
    assert coordinator.telemetry["briefing_refresh"].summary == (
        "Ranked 8 stories from 20 candidates for What matters now."
    )


async def test_peer_links_alone_are_reported_not_called_idle(coordinator, monkeypatch):
    coordinator.telemetry["relation_review"] = JobTelemetry("relation_review", 3600)
    monkeypatch.setattr(
        automation.RelationReviewService,
        "review_next_subject",
        AsyncMock(
            return_value={
                "status": "ok",
                "detail": "peer_links_added=3",
                "links_added": 3,
                "peer_links_added": 3,
            }
        ),
    )
    await coordinator._run_relation_review()
    telemetry = coordinator.telemetry["relation_review"]
    assert telemetry.summary == "Linked 3 companies to industry peers."
    logged = coordinator._log_job_action.call_args.kwargs["summary"]
    assert "=" not in logged


async def test_a_pattern_search_that_proposes_nothing_says_why(
    coordinator, monkeypatch
):
    coordinator.telemetry["pattern_discovery"] = JobTelemetry(
        "pattern_discovery", 21600
    )
    monkeypatch.setattr(
        automation.PatternDiscoveryService,
        "discover",
        AsyncMock(
            return_value={
                "status": "ok",
                "detail": "duplicate_pattern_hypothesis",
                "created": 0,
            }
        ),
    )
    await coordinator._run_pattern_discovery()
    assert coordinator.telemetry["pattern_discovery"].summary == (
        "The pattern found is one Prophet is already testing."
    )
