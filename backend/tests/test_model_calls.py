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
