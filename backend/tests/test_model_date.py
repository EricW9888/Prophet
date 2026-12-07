"""Every model call is told today's date (a model knows only its training years)."""

from datetime import UTC, datetime

from investos.core import llm
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from tests.model_settings import nim_connection


def test_the_date_comes_first_and_keeps_the_instructions():
    prompt = llm.with_current_date("Summarize the filing.")
    today = datetime.now(UTC).date().isoformat()
    assert prompt.startswith(f"Today's date is {today} (UTC).")
    assert prompt.endswith("Summarize the filing.")


async def test_a_structured_call_sends_the_date_to_the_model(monkeypatch):
    runtime = RuntimeSettings()
    runtime.llm.connections = [nim_connection("test-key")]
    monkeypatch.setattr(RuntimeSettingsStore, "load", classmethod(lambda cls: runtime))
    sent = {}

    async def fake_chat(*, client, base_url, api_key, payload, timeout_seconds=None):
        sent.update(payload)
        return '{"answer": 1}'

    monkeypatch.setattr(llm, "_nvidia_chat_json_text", fake_chat)
    result = await llm._call_nvidia_json(
        system_prompt="Plan research for the question.",
        user_prompt="What were the latest results?",
        schema={
            "type": "object",
            "properties": {"answer": {"type": "integer"}},
            "required": ["answer"],
        },
        model=None,
        timeout_seconds=5,
    )
    assert result == {"answer": 1}
    system = next(m["content"] for m in sent["messages"] if m["role"] == "system")
    assert datetime.now(UTC).date().isoformat() in system
    assert "Plan research for the question." in system
