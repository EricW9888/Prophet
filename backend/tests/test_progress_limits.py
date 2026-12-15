"""Background model work is judged by progress, not by a fixed total time."""

import asyncio
import json

import httpx
import pytest

from investos.config import settings
from investos.core import llm
from investos.core.llm import AsyncRateLimiter
from investos.core.provider_health import (
    _probe_call,
    _real_work_check,
    request_deadline,
)


@pytest.fixture
def one_second_limit(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TIMEOUT_SECONDS", 1)


async def _tokens_for(seconds, every=0.3):
    for _ in range(int(seconds / every)):
        await asyncio.sleep(every)
        llm.note_model_progress()


async def test_background_work_that_keeps_producing_tokens_is_not_cut_off(
    one_second_limit,
):
    async with request_deadline(1):
        await _tokens_for(2.1)


async def test_background_work_that_stops_producing_tokens_fails(one_second_limit):
    with pytest.raises(TimeoutError):
        async with request_deadline(1):
            await _tokens_for(0.6)
            await asyncio.sleep(1.5)


async def test_a_person_s_request_keeps_its_total_limit(one_second_limit):
    with pytest.raises(TimeoutError):
        async with llm.interactive_work():
            async with request_deadline(1):
                await _tokens_for(2.1)


async def test_a_health_check_keeps_its_total_limit(one_second_limit):
    token = _probe_call.set(True)
    try:
        with pytest.raises(TimeoutError):
            async with request_deadline(1):
                await _tokens_for(2.1)
    finally:
        _probe_call.reset(token)


async def test_a_check_sending_real_work_is_timed_like_that_work(one_second_limit):
    probe, real_work = _probe_call.set(True), _real_work_check.set(True)
    try:
        async with request_deadline(1):
            await _tokens_for(2.1)
    finally:
        _real_work_check.reset(real_work)
        _probe_call.reset(probe)


async def test_a_caller_asking_for_a_quick_answer_keeps_its_total_limit(
    one_second_limit,
):
    with pytest.raises(TimeoutError):
        async with request_deadline(0.5):
            await _tokens_for(2.1, every=0.2)


def _event_stream(*chunks):
    lines = [f"data: {json.dumps(chunk)}\n\n" for chunk in chunks]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


async def test_a_hosted_structured_request_is_streamed_and_reasoning_counts(
    monkeypatch,
):
    sent = []
    progress = []
    monkeypatch.setattr(llm, "note_model_progress", lambda: progress.append(1))
    monkeypatch.setattr(llm, "_limiter_for_call", lambda: AsyncRateLimiter(0, 1))

    def transport(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_event_stream(
                {"choices": [{"delta": {"reasoning_content": "Thinking it over"}}]},
                {"choices": [{"delta": {"content": '{"answer": "two '}}]},
                {
                    "choices": [
                        {"delta": {"content": 'words"}'}, "finish_reason": "stop"}
                    ]
                },
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        text = await llm._nvidia_chat_json_text(
            client=client,
            base_url="https://example.test",
            api_key="",
            payload={"model": "m", "stream": False},
        )
    assert sent[0]["stream"] is True
    assert json.loads(text) == {"answer": "two words"}
    assert len(progress) == 3


async def test_a_streamed_answer_cut_off_at_its_limit_is_reported_as_truncated(
    monkeypatch,
):
    monkeypatch.setattr(llm, "_limiter_for_call", lambda: AsyncRateLimiter(0, 1))

    def transport(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_event_stream(
                {"choices": [{"delta": {"content": '{"answer": '}}]},
                {"choices": [{"delta": {}, "finish_reason": "length"}]},
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(llm.StructuredGenerationError) as captured:
            await llm._nvidia_chat_json_text(
                client=client,
                base_url="https://example.test",
                api_key="",
                payload={"model": "m", "max_tokens": 10},
            )
    assert captured.value.diagnostic["kind"] == "truncated_output"


async def _cut_off_with(monkeypatch, reasoning_pieces):
    monkeypatch.setattr(llm, "_limiter_for_call", lambda: AsyncRateLimiter(0, 1))
    chunks = [
        {"choices": [{"delta": {"reasoning_content": piece}}]}
        for piece in reasoning_pieces
    ] + [{"choices": [{"delta": {}, "finish_reason": "length"}]}]

    def transport(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_event_stream(*chunks),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(llm.StructuredGenerationError) as captured:
            await llm._nvidia_chat_json_text(
                client=client,
                base_url="https://example.test",
                api_key="",
                payload={"model": "m"},
            )
    return captured.value.diagnostic


async def test_an_answer_cut_off_in_a_loop_reports_its_repetition(monkeypatch):
    loop = ["Wait", ",", " let", " me", " check", " the", " date", " again", "."] * 300
    diagnostic = await _cut_off_with(monkeypatch, loop)
    assert diagnostic["kind"] == "truncated_output"
    assert diagnostic["repeated_share"] > 0.9
    assert diagnostic["streamed_chunks"] == len(loop)


async def test_an_answer_cut_off_while_thinking_reports_little_repetition(
    monkeypatch,
):
    thinking = [f" step{i}" for i in range(2700)]
    diagnostic = await _cut_off_with(monkeypatch, thinking)
    assert diagnostic["repeated_share"] == 0
    # A number only: no generated text is kept in the diagnostic.
    assert "step" not in str(diagnostic)
