"""Each logged step of Prophet's work names the models that did it."""

import json
from unittest.mock import AsyncMock

from investos.core.llm import _with_failover, answered_by, answered_call
from investos.core.provider_health import doing_work
from investos.services.agent_action_log import AgentActionLogService
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection


async def test_a_logged_step_names_the_models_that_answered_for_it(
    isolated_health, monkeypatch, tmp_path  # noqa: F811
):
    isolated_health.llm.connections = [synthetic_connection(name="first")]
    snapshot = isolated_health.model_dump_json()
    monkeypatch.setattr(
        RuntimeSettingsStore,
        "load",
        lambda: RuntimeSettings.model_validate_json(snapshot),
    )
    monkeypatch.setattr("investos.core.llm._record_model_call", AsyncMock())
    log = tmp_path / "actions.jsonl"
    monkeypatch.setattr(AgentActionLogService, "_log_path", staticmethod(lambda: log))

    async def accept(route, _timeout):
        return {"ok": True}

    def step(summary):
        AgentActionLogService.append(
            source="automation", action_type="synthetic", status="ok", summary=summary
        )

    calls = []
    with doing_work("synthetic job"):
        for _ in range(2):
            await _with_failover(accept, role="bulk", public=False)
            calls.append(str(answered_call.get()))
        step("did two model calls")
        # Nothing asked since: the next step names no model.
        step("saved a file")
        with doing_work("chat"):
            # Work started inside the job counts toward the job's step.
            await _with_failover(accept, role="bulk", public=False)
        step("asked one more")
    step("outside any work")

    first, saved, asked, outside = [
        json.loads(line)["metadata"] for line in log.read_text().splitlines()
    ]
    connection, provider, model = answered_by.get()
    assert first["answered_by"] == [
        {
            "connection": connection,
            "provider": provider,
            "model": model,
            "calls": 2,
            "model_call_ids": calls,
        }
    ]
    assert connection == "first"
    assert "answered_by" not in saved
    assert asked["answered_by"][0]["calls"] == 1
    assert "answered_by" not in outside
