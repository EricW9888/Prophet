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


def _writes_a_sentence(func: ast.AST, methods=None, seen=None) -> bool:
    """A sentence is written outside error handling: telemetry.summary is
    assigned, or the run is logged with a summary. Logging the run without
    one does not count: Settings would show its telemetry instead. A helper
    the job calls (``self._name(...)``) writes it for the job."""
    methods = methods or {}
    seen = seen if seen is not None else set()
    seen.add(id(func))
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
            and any(
                keyword.arg == "summary"
                and not (
                    isinstance(keyword.value, ast.Constant)
                    and keyword.value.value is None
                )
                for keyword in node.keywords
            )
        ):
            return True
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "self"
            and node.func.attr in methods
            and id(methods[node.func.attr]) not in seen
            and _writes_a_sentence(methods[node.func.attr], methods, seen)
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
        name
        for name, method in jobs.items()
        if not _writes_a_sentence(methods[method], methods)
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
        AsyncMock(
            return_value={
                "status": "ranked",
                "stories": 8,
                "candidates": 20,
                "with_decision_relevance": 3,
                "publication": {
                    "generated_at": "2026-12-13T22:00:00+00:00",
                    "stories": [{"evidence_id": "synthetic"}],
                },
            }
        ),
    )
    await coordinator._run_briefing_refresh()
    assert coordinator.telemetry["briefing_refresh"].summary == (
        "Ranked 8 stories from 20 candidates for What matters now. "
        "3 had a cited reason for appearing."
    )
    receipt = coordinator._log_job_action.call_args.kwargs
    assert receipt["metadata"]["briefing_publication"]["stories"] == [
        {"evidence_id": "synthetic"}
    ]
    assert "publication" not in coordinator.telemetry["briefing_refresh"].detail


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


def test_a_run_activity_hides_still_says_what_it_did(monkeypatch):
    coordinator = AutomationCoordinator()
    coordinator.telemetry["agent_reflection"] = JobTelemetry("agent_reflection", 900)
    monkeypatch.setattr(automation.AgentActionLogService, "append", Mock())
    coordinator._log_job_action(
        job_name="agent_reflection",
        status="idle",
        summary="Nothing new needed reflection.",
        visible=False,
    )
    assert (
        coordinator.telemetry["agent_reflection"].summary
        == "Nothing new needed reflection."
    )


async def test_a_running_job_shows_its_last_sentence_and_a_silent_run_is_logged(
    monkeypatch, caplog
):
    coordinator = AutomationCoordinator()
    telemetry = JobTelemetry("synthetic_job", 60, last_status="ok")
    telemetry.summary = "Checked 3 feeds."
    coordinator.telemetry["synthetic_job"] = telemetry
    monkeypatch.setattr(coordinator, "_record_run_result", Mock())
    monkeypatch.setattr(coordinator, "sync_runtime_jobs", Mock())
    seen_while_running = []

    async def silent_run():
        seen_while_running.append(
            next(item for item in coordinator.status() if item.name == "synthetic_job")
        )
        telemetry.last_status = "ok"
        telemetry.detail = "count=0"

    with caplog.at_level("WARNING", logger=automation.logger.name):
        await coordinator._dispatch_job("synthetic_job", silent_run, trigger="manual")

    assert seen_while_running[0].is_running
    assert seen_while_running[0].summary == "Checked 3 feeds."
    assert telemetry.summary is None
    assert "synthetic_job finished without a sentence" in caplog.text


def test_a_job_failure_is_never_recorded_without_a_sentence():
    """Inside error handling a job records its failure through
    _record_job_failure, which writes the sentence, logs the traceback and
    lists it on Activity. Setting the error status by hand skipped all three."""
    tree = ast.parse(inspect.getsource(automation))
    bare = []
    for handler in ast.walk(tree):
        if not isinstance(handler, ast.ExceptHandler):
            continue
        for node in ast.walk(handler):
            if (
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Attribute) and target.attr == "last_status"
                    for target in node.targets
                )
                and isinstance(node.value, ast.Constant)
                and node.value.value == "error"
            ):
                bare.append(node.lineno)
    assert bare == []


async def test_insider_buying_names_secs_newest_index_when_nothing_is_new(
    coordinator, monkeypatch
):
    coordinator.telemetry["market_insider_buying_refresh"] = JobTelemetry(
        "market_insider_buying_refresh", 86400
    )
    monkeypatch.setattr(
        automation.MarketInsiderBuyingService,
        "refresh",
        AsyncMock(
            return_value={
                "days": 0,
                "filings": 0,
                "buys": 0,
                "companies": 0,
                "unread": 0,
                "given_up": 0,
                "last_day": "2026-12-04",
            }
        ),
    )
    await coordinator._run_market_insider_buying_refresh()
    assert coordinator.telemetry["market_insider_buying_refresh"].summary == (
        "No new SEC daily filing index to read. "
        "SEC's newest daily index is still Dec 4."
    )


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


async def test_a_holding_change_wakes_the_paper_run_review(coordinator, monkeypatch):
    coordinator.telemetry["shadow_discovery"] = JobTelemetry("shadow_discovery", 21600)
    change = {
        "reason": "holding_change_for_review",
        "security_id": "00000000-0000-0000-0000-000000000001",
        "ticker": "TEST",
        "subject_name": "Test Company",
        "change": "Its accepted view changed.",
    }
    coordinator._holding_changes[change["security_id"]] = change
    discover = AsyncMock(return_value=0)
    monkeypatch.setattr(
        automation.ShadowService, "discover_and_queue_experiments", discover
    )
    await coordinator._run_shadow_discovery()
    assert discover.await_args.kwargs["holding_changes"] == [change]
    # Handed over once.
    assert coordinator._holding_changes == {}
    assert "holding_changed" in automation.AutomationCoordinator.SIGNAL_JOBS
    assert automation.AutomationCoordinator.SIGNAL_JOBS["holding_changed"] == (
        "shadow_discovery",
    )


async def test_a_planning_cycle_keeps_the_goals_it_planned(coordinator, monkeypatch):
    coordinator.telemetry["strategist_cycle"] = JobTelemetry("strategist_cycle", 3600)
    goal = {
        "action": "research",
        "goal_name": "Arbor Power orders",
        "portfolio_connection": "direct_holding",
        "lead_evidence_id": None,
        "source_verification_question": "What did Arbor Power say about orders?",
        "quantity_verification": {"verified": False, "issues": ["unbound"]},
        "rationale": "Not kept in the record.",
    }
    monkeypatch.setattr(
        automation.AgentService,
        "run_strategic_planning_cycle",
        AsyncMock(
            return_value={
                "status": "partial",
                "detail": "Planned 1 goals. No qualifying autonomous research was started.",
                "goals": [goal],
                "actions_taken": 0,
            }
        ),
    )
    await coordinator._run_strategist_cycle()
    kept = coordinator._log_job_action.call_args.kwargs["metadata"]["goals"]
    assert kept == [
        {
            "action": "research",
            "goal_name": "Arbor Power orders",
            "portfolio_connection": "direct_holding",
            "lead_evidence_id": None,
            "source_verification_question": "What did Arbor Power say about orders?",
            "figures_verified": False,
        }
    ]
