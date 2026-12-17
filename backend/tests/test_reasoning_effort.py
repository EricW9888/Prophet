"""Document reading asks a local reasoning model for low effort; hosted ones are not told."""

from unittest.mock import AsyncMock

import pytest

from investos.core import llm
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from investos.workers.extraction import ExtractionWorker
from tests.model_settings import nim_connection

SCHEMA = {"type": "object", "properties": {"answer": {"type": "integer"}}}


async def sent_body(monkeypatch, connection, effort):
    runtime = RuntimeSettings()
    runtime.llm.connections = [connection]
    monkeypatch.setattr(RuntimeSettingsStore, "load", classmethod(lambda cls: runtime))
    sent = {}

    async def fake_chat(*, client, base_url, api_key, payload, timeout_seconds=None):
        sent.update(payload)
        return '{"answer": 1}'

    monkeypatch.setattr(llm, "_nvidia_chat_json_text", fake_chat)

    async def call():
        return await llm._call_nvidia_json(
            system_prompt="Read the document.",
            user_prompt="Text.",
            schema=SCHEMA,
            model=None,
            timeout_seconds=5,
        )

    if effort:
        with llm.reasoning_effort(effort):
            await call()
    else:
        await call()
    return sent


LOCAL = dict(base_url="http://127.0.0.1:8080/v1")


@pytest.mark.parametrize(
    "connection, effort, expected",
    [
        (LOCAL, "low", "low"),
        (LOCAL, None, None),  # nobody asked: the model's own default
        ({}, "low", None),  # a hosted service: not measured, not sent
    ],
)
async def test_effort_is_sent_only_to_a_local_server_when_asked(
    monkeypatch, connection, effort, expected
):
    body = await sent_body(monkeypatch, nim_connection(**connection), effort)

    assert body.get("reasoning_effort") == expected
    assert (body.get("chat_template_kwargs") or {}).get("reasoning_effort") == expected
    if expected:
        # Template options the request already carried are kept.
        assert body["chat_template_kwargs"].get("force_nonempty_content") is True


async def test_document_reading_asks_for_low_effort(monkeypatch):
    seen = []

    async def fake_call(**request):
        seen.append(llm._reasoning_effort.get())
        return {"primary_subject": "Example Co", "summary": "Text."}

    monkeypatch.setattr("investos.workers.extraction.call_llm_json", fake_call)
    worker = ExtractionWorker(session=AsyncMock())
    try:
        await worker._extract_structured_data("Title", "Example Co reported results.")
    except Exception:
        pass  # only the model request matters here

    assert seen == ["low"]
    assert llm._reasoning_effort.get() is None  # the setting ends with the call
