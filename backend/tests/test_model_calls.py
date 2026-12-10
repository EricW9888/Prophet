"""Model requests retain their route, model, timing, and result."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from investos.core.llm import call_llm_json
from investos.models.model_call import ModelCall
from tests.test_investor_workflows import workflow_session  # noqa: F401
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection

pytestmark = pytest.mark.record_model_calls


@pytest.fixture(autouse=True)
def recorder_uses_the_test_database(monkeypatch, workflow_session):  # noqa: F811
    """The recorder opens its own session; in tests, on the test database's
    connection and this test's event loop."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    monkeypatch.setattr(
        "investos.db.async_session_maker",
        async_sessionmaker(
            workflow_session.bind,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        ),
    )


async def _rows(session, caller_suffix):
    rows = (
        await session.scalars(
            select(ModelCall).order_by(ModelCall.started_at, ModelCall.id)
        )
    ).all()
    return [row for row in rows if (row.caller or "").endswith(caller_suffix)]


async def synthetic_caller_ok():
    return await call_llm_json("system", "user", {"type": "object"}, role="chat")


async def synthetic_caller_in_a_task():
    # wait_for and gather run the call as the root of a new task.
    return await asyncio.wait_for(
        call_llm_json("system", "user", {"type": "object"}, role="chat"), 30
    )


async def synthetic_caller_with_failover():
    return await call_llm_json("system", "user", {"type": "object"}, role="chat")


async def test_a_call_is_recorded_with_its_caller_model_and_outcome(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    tag = uuid4().hex[:8]
    isolated_health.llm.connections[0].model = f"synthetic/main-{tag}"

    async def answer(**kwargs):
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", answer)
    assert await synthetic_caller_ok() == {"ok": True}
    [row] = [
        row
        for row in await _rows(workflow_session, "synthetic_caller_ok")
        if row.model == f"synthetic/main-{tag}"
    ]
    assert (
        row.caller == "tests.test_model_calls.synthetic_caller_ok"
        or row.caller.endswith("synthetic_caller_ok")
    )
    assert row.connection == "connection-0"
    assert row.provider == "nvidia_nim"
    assert row.outcome == "ok"
    assert row.input_chars == len("system") + len("user")
    assert row.output_chars == len('{"ok": true}')


@pytest.mark.parametrize("status", [401, 403, 404, 429])
async def test_unavailable_provider_and_the_connection_that_answered_both_appear(
    monkeypatch, isolated_health, workflow_session, status  # noqa: F811
):
    tag = uuid4().hex[:8]
    isolated_health.llm.connections[0].model = f"synthetic/main-{tag}"
    backup = synthetic_connection(name=f"backup-{tag}")
    isolated_health.llm.connections.append(backup)

    async def first_limited(**kwargs):
        if (
            kwargs.get("model") == f"synthetic/main-{tag}"
            or kwargs.get("model") is None
        ):
            request = httpx.Request("POST", "https://synthetic.test")
            raise httpx.HTTPStatusError(
                "limited",
                request=request,
                response=httpx.Response(status, request=request),
            )
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", first_limited)
    assert await synthetic_caller_with_failover() == {"ok": True}
    rows = [
        row
        for row in await _rows(workflow_session, "synthetic_caller_with_failover")
        if row.model in (f"synthetic/main-{tag}", backup.model)
    ]
    assert [(row.connection, row.outcome) for row in rows] == [
        ("connection-0", f"http_{status}"),
        (f"backup-{tag}", "ok"),
    ]


def test_a_failure_with_no_answer_is_still_named():
    from investos.core.llm import _outcome_code

    assert _outcome_code(TimeoutError()) == "TimeoutError"
    request = httpx.Request("POST", "https://synthetic.test")
    assert (
        _outcome_code(
            httpx.HTTPStatusError(
                "x", request=request, response=httpx.Response(503, request=request)
            )
        )
        == "http_503"
    )


@pytest.mark.parametrize("hours", [24])
async def test_the_summary_groups_answers_and_failures_per_model(
    hours, workflow_session  # noqa: F811
):
    from investos.api.routes.automation import model_calls

    tag = uuid4().hex[:8]
    answered_at = datetime.now(UTC) - timedelta(minutes=1)
    checked_at = answered_at + timedelta(seconds=30)
    for outcome in ("ok", "ok", "http_429", "LLMProviderCooldownError"):
        workflow_session.add(
            ModelCall(
                caller="synthetic",
                connection=f"gemini-{tag}",
                provider="gemini",
                model="synthetic-gemini",
                outcome=outcome,
                duration_ms=1000,
                started_at=answered_at,
            )
        )
    workflow_session.add(
        ModelCall(
            role="health_check",
            connection=f"gemini-{tag}",
            provider="gemini",
            model="synthetic-gemini",
            outcome="ok",
            duration_ms=100,
            started_at=checked_at,
        )
    )
    await workflow_session.commit()
    summary = await model_calls(hours=hours, session=workflow_session)
    [entry] = [m for m in summary["models"] if m["connection"] == f"gemini-{tag}"]
    assert entry["calls"] == 4 and entry["answered"] == 2
    assert entry["health_checks"] == 1
    assert entry["health_passed"] == 1
    assert entry["last_work_answer_at"] == answered_at
    assert entry["last_at"] == checked_at
    assert entry["failures"] == {"http_429": 1, "LLMProviderCooldownError": 1}
    assert entry["deferred"] == 1
    assert entry["defer_reasons"] == {"LLMProviderCooldownError": 1}
    rows = [row for row in summary["recent"] if row["connection"] == f"gemini-{tag}"]
    assert [row["outcome"] for row in rows if row["deferred"]] == [
        "LLMProviderCooldownError"
    ]
    assert entry["median_answer_ms"] == 1000


async def test_a_result_names_the_connection_and_model_that_answered(
    monkeypatch, isolated_health  # noqa: F811
):
    """After a failover, a reasoning run says which connection's model answered,
    not the main provider it was meant for."""
    from investos.core.llm import answered_by
    from investos.services.reasoning import ReasoningService

    backup = synthetic_connection(name="backup")
    backup.provider = "gemini"
    isolated_health.llm.connections.append(backup)

    async def main_limited(**kwargs):
        if kwargs.get("model") != backup.model:
            request = httpx.Request("POST", "https://synthetic.test")
            raise httpx.HTTPStatusError(
                "limited",
                request=request,
                response=httpx.Response(429, request=request),
            )
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", main_limited)
    monkeypatch.setattr(
        "investos.core.llm._record_model_call", AsyncMock(return_value=None)
    )
    assert await synthetic_caller_with_failover() == {"ok": True}
    assert answered_by.get() == ("backup", "gemini", backup.model)
    service = ReasoningService.__new__(ReasoningService)
    assert service._model_used_label({}) == "gemini"
    assert service._answering_model() == backup.model


async def test_an_image_call_names_the_image_model_that_answered(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    tag = uuid4().hex[:8]
    backup = synthetic_connection(name=f"vision-{tag}")
    backup.provider = "gemini"
    backup.vision_model = f"synthetic/image-{tag}"
    isolated_health.llm.connections.append(backup)

    async def only_vision(**kwargs):
        if kwargs.get("model") == backup.vision_model:
            return {"ok": True}
        request = httpx.Request("POST", "https://synthetic.test")
        raise httpx.HTTPStatusError(
            "limited", request=request, response=httpx.Response(429, request=request)
        )

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", only_vision)
    assert await call_llm_json(
        "system", "user", {"type": "object"}, images=["synthetic-image"]
    ) == {"ok": True}
    [row] = [
        row
        for row in await _rows(
            workflow_session, "test_an_image_call_names_the_image_model_that_answered"
        )
        if row.connection == backup.name
    ]
    assert (row.provider, row.model, row.outcome) == (
        "gemini",
        backup.vision_model,
        "ok",
    )


async def test_a_call_run_in_a_new_task_is_recorded_with_the_code_that_wrote_it(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    tag = uuid4().hex[:8]
    isolated_health.llm.connections[0].model = f"synthetic/task-{tag}"

    async def answer(**kwargs):
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", answer)
    assert await synthetic_caller_in_a_task() == {"ok": True}
    rows = (await workflow_session.scalars(select(ModelCall))).all()
    [row] = [row for row in rows if row.model == f"synthetic/task-{tag}"]
    assert row.caller.endswith("synthetic_caller_in_a_task")


async def test_a_job_names_its_model_calls_and_shows_while_they_run(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    """Settings shows what each connection is working on now, and the record
    keeps which job each call served."""
    from investos.core.provider_health import connection_statuses, work_for

    tag = uuid4().hex[:8]
    connection = isolated_health.llm.connections[0]
    connection.model = f"synthetic/main-{tag}"
    seen = {}

    async def answer(**kwargs):
        [status] = [
            item
            for item in connection_statuses(runtime=isolated_health.llm)
            if item["name"] == connection.name
        ]
        seen["working_on"] = status["working_on"]
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", answer)
    token = work_for.set("briefing_refresh")
    try:
        assert await synthetic_caller_ok() == {"ok": True}
    finally:
        work_for.reset(token)
    [running] = seen["working_on"]
    assert running["job"] == "briefing_refresh" and running["role"] == "chat"
    [after] = [
        item
        for item in connection_statuses(runtime=isolated_health.llm)
        if item["name"] == connection.name
    ]
    assert after["working_on"] == []
    [row] = [
        row
        for row in await _rows(workflow_session, "synthetic_caller_ok")
        if row.model == f"synthetic/main-{tag}"
    ]
    assert row.job == "briefing_refresh"


async def test_provider_health_names_each_connections_last_answered_work(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    from investos.api.routes.automation import provider_health

    name = isolated_health.llm.connections[0].name
    monkeypatch.setattr(
        "investos.api.routes.automation.connection_statuses",
        lambda: [{"name": name, "working_on": []}],
    )
    now = datetime.now(UTC)
    for job, outcome, role, minutes in (
        ("news_intake", "ok", "bulk", 30),
        ("briefing_refresh", "ok", "planning", 5),
        ("pattern_discovery", "http_429", "planning", 1),
        (None, "ok", "health_check", 0),
    ):
        workflow_session.add(
            ModelCall(
                caller="synthetic",
                job=job,
                role=role,
                connection=name,
                provider="nvidia_nim",
                model="synthetic",
                outcome=outcome,
                duration_ms=1000,
                started_at=now - timedelta(minutes=minutes),
            )
        )
    await workflow_session.commit()
    result = await provider_health(session=workflow_session)
    [entry] = result["connections"]
    # The newest answered work, not a failure or a health check.
    assert entry["last_work"]["job"] == "briefing_refresh"


async def test_the_job_dispatcher_names_the_work_its_calls_serve(monkeypatch):
    from unittest.mock import Mock

    from apscheduler.schedulers.base import STATE_RUNNING

    from investos.config import settings
    from investos.core.provider_health import work_for
    from investos.services.automation import AutomationCoordinator

    monkeypatch.setattr(settings, "AUTOMATION_ENABLED", True)
    coordinator = AutomationCoordinator()
    monkeypatch.setattr(coordinator.scheduler, "state", STATE_RUNNING)
    monkeypatch.setattr(coordinator, "_log_job_action", Mock())
    monkeypatch.setattr(coordinator, "_provider_defers", lambda name: False)
    seen = []

    async def worker():
        seen.append(work_for.get())

    await coordinator._dispatch_job("news_intake", worker, trigger="manual")
    assert seen == ["news_intake"] and work_for.get() is None


async def test_checks_on_an_answer_are_kept_with_the_call_that_gave_it(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    from investos.core.llm import answered_call, record_answer_checks

    tag = uuid4().hex[:8]
    isolated_health.llm.connections[0].model = f"synthetic/checked-{tag}"

    async def answer(**kwargs):
        return {"ok": True}

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", answer)
    await synthetic_caller_ok()
    call_id = answered_call.get()
    assert call_id is not None
    await record_answer_checks(call_id, {"relationships": {"kept": 6, "rejected": 3}})
    await record_answer_checks(call_id, {"claims": {"kept": 2, "rejected": 0}})
    row = await workflow_session.get(ModelCall, call_id, populate_existing=True)
    assert row.model == f"synthetic/checked-{tag}"
    assert row.checks == {
        "relationships": {"kept": 6, "rejected": 3},
        "claims": {"kept": 2, "rejected": 0},
    }


async def test_a_failed_attempt_is_not_the_answering_call(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    from investos.core.llm import answered_call

    async def refuse(**kwargs):
        raise RuntimeError("no answer")

    monkeypatch.setattr("investos.core.llm._call_nvidia_json", refuse)
    with pytest.raises(Exception):
        await synthetic_caller_ok()
    assert answered_call.get() is None


async def test_provider_health_shows_the_share_of_relationships_kept(
    monkeypatch, isolated_health, workflow_session  # noqa: F811
):
    from investos.api.routes.automation import provider_health

    name = isolated_health.llm.connections[0].name
    monkeypatch.setattr(
        "investos.api.routes.automation.connection_statuses",
        lambda: [{"name": name, "working_on": []}, {"name": "unchecked"}],
    )
    now = datetime.now(UTC)
    for checks, days in (
        ({"relationships": {"kept": 6, "rejected": 3}}, 1),
        (
            {
                "relationships": {"kept": 2, "rejected": 1},
                "quotes": {"found": 9, "missing": 1},
            },
            2,
        ),
        ({"relationships": {"kept": 50, "rejected": 50}}, 9),  # older than a week
        (None, 0),
    ):
        workflow_session.add(
            ModelCall(
                caller="synthetic",
                connection=name,
                provider="nvidia_nim",
                model="synthetic",
                outcome="ok",
                duration_ms=1000,
                started_at=now - timedelta(days=days),
                checks=checks,
            )
        )
    await workflow_session.commit()
    result = await provider_health(session=workflow_session)
    checked, unchecked = result["connections"]
    assert checked["relationship_checks"] == {"kept": 8, "rejected": 4}
    assert checked["quote_checks"] == {"found": 9, "missing": 1}
    assert unchecked["relationship_checks"] is None
    assert unchecked["quote_checks"] is None
