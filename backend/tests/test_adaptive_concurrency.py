"""Each hosted connection finds how many requests it takes at once."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from investos.core.llm import AsyncRateLimiter
from investos.core.provider_health import (
    ProviderHealthStore,
    active_connection,
    guarded_provider_call,
)
from tests.test_provider_health import isolated_health  # noqa: F401
from tests.test_provider_health import synthetic_connection


def _too_many():
    request = httpx.Request("POST", "https://synthetic.test/v1/chat/completions")
    error = httpx.HTTPStatusError(
        "Too many requests at once",
        request=request,
        response=httpx.Response(429, request=request),
    )
    error.too_many_at_once = True
    return error


async def test_the_limit_rises_while_work_waits_and_halves_once_when_refused():
    limiter = AsyncRateLimiter(6000, 2, adaptive=True)
    await limiter._take_slot()
    await limiter._take_slot()
    waiting = asyncio.create_task(limiter._take_slot())
    await asyncio.sleep(0)
    assert limiter.is_full() and not waiting.done()

    limiter.answered()  # 2.5
    limiter.answered()  # 2.9
    assert limiter.slots == 2 and not waiting.done()
    limiter.answered()  # 3.24: one more at once, and the waiting work starts
    await asyncio.wait_for(waiting, 1)
    assert limiter.slots == 3

    # A refusal with others in flight asks for fewer at once: halve.
    assert limiter.ease_off(holding=True)
    assert limiter.slots == 1
    # The other two were sent under the old limit: no second halving.
    assert limiter.ease_off(holding=True)
    assert limiter.slots == 1
    for _ in range(3):
        limiter.release()


async def test_no_rise_without_waiting_work_and_a_lone_refusal_is_a_real_limit():
    limiter = AsyncRateLimiter(6000, 4, adaptive=True)
    await limiter._take_slot()
    limiter.answered()
    assert limiter.slots == 4  # room was unused: no reason to allow more
    assert not limiter.ease_off(holding=True)  # nothing else in flight
    limiter.release()


async def test_a_local_server_takes_fewer_when_its_window_is_full_and_regrows_to_its_slots():
    limiter = AsyncRateLimiter(6000, 2, adaptive=True, ceiling=2)
    await limiter._take_slot()
    await limiter._take_slot()
    assert limiter.ease_off(holding=True)  # two together outgrew the window
    assert limiter.slots == 1
    limiter.release()
    limiter.release()
    await limiter._take_slot()
    waiting = asyncio.create_task(limiter._take_slot())
    await asyncio.sleep(0)
    for _ in range(10):
        limiter.answered()
    await asyncio.wait_for(waiting, 1)
    assert limiter.slots == 2  # back to the slots it was started with, no more
    limiter.release()
    limiter.release()


def test_a_full_shared_window_is_recognized_from_llama_server_s_answer():
    from investos.core.provider_health import shared_window_full

    request = httpx.Request("POST", "http://127.0.0.1:8080/v1/chat/completions")
    full = {
        "error": {
            "code": 500,
            "message": "Context size has been exceeded.",
            "type": "server_error",
        }
    }
    other = {"error": {"code": 500, "message": "boom", "type": "server_error"}}
    assert shared_window_full(httpx.Response(500, json=full, request=request))
    assert not shared_window_full(httpx.Response(500, json=other, request=request))
    assert not shared_window_full(httpx.Response(400, json=full, request=request))


async def test_a_full_shared_window_waits_on_the_same_server_instead_of_retrying_at_once(
    isolated_health, monkeypatch  # noqa: F811
):
    from investos.core.llm import _limiter_for, retry_with_backoff

    local = synthetic_connection(name="local")
    local.base_url = "http://127.0.0.1:8080/v1"
    local.max_concurrency = 2
    monkeypatch.setattr("investos.core.llm._connection_limiters", {})
    request = httpx.Request("POST", "http://127.0.0.1:8080/v1/chat/completions")
    response = httpx.Response(
        500,
        json={"error": {"message": "Context size has been exceeded."}},
        request=request,
    )
    attempts = []

    @retry_with_backoff(max_retries=4, base_delay=0)
    async def send(**_):
        attempts.append(1)
        raise httpx.HTTPStatusError("full", request=request, response=response)

    token = active_connection.set(local)
    try:
        limiter = _limiter_for(local)
        await limiter._take_slot()  # another request is still running
        with pytest.raises(httpx.HTTPStatusError) as raised:
            await send(payload={"model": "m"})
        assert raised.value.too_many_at_once
        assert attempts == [1]  # not re-sent into the same full window
        assert limiter.slots == 1
        limiter.release()
    finally:
        active_connection.reset(token)


async def test_too_many_at_once_waits_on_the_same_model_without_a_cooldown(
    isolated_health, monkeypatch  # noqa: F811
):
    from investos.core.llm import _with_failover, answered_by

    runtime = isolated_health.llm
    runtime.connections = [
        synthetic_connection(name="preferred"),
        synthetic_connection(name="later"),
    ]
    monkeypatch.setattr("investos.core.llm._connection_limiters", {})
    monkeypatch.setattr("investos.core.llm._record_model_call", AsyncMock())
    monkeypatch.setattr("investos.core.llm.random.uniform", lambda *_: 0)
    refusals = [_too_many()]
    dispatched = []

    async def call(route, _timeout):
        dispatched.append(route.name)
        token = active_connection.set(route)
        try:
            return await guarded_provider_call(fake_request)()
        finally:
            active_connection.reset(token)

    async def fake_request():
        if refusals:
            raise refusals.pop()
        return {"ok": True}

    assert await _with_failover(call, role="bulk", public=False) == {"ok": True}
    assert dispatched == ["preferred", "preferred"]
    assert answered_by.get()[0] == "preferred"
    token = active_connection.set(runtime.connections[0])
    try:
        key, _provider = ProviderHealthStore.configuration()
    finally:
        active_connection.reset(token)
    record = ProviderHealthStore._read().records.get(key)
    assert record is None or record.state != "open"


@pytest.mark.parametrize("retry_after", [None, "120"])
async def test_a_refusal_the_limit_cannot_explain_still_cools_the_connection(
    isolated_health, retry_after  # noqa: F811
):
    request = httpx.Request("POST", "https://synthetic.test/v1/chat/completions")
    headers = {"retry-after": retry_after} if retry_after else {}
    error = httpx.HTTPStatusError(
        "limited",
        request=request,
        response=httpx.Response(429, headers=headers, request=request),
    )
    connection = isolated_health.llm.connections[0]
    token = active_connection.set(connection)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await guarded_provider_call(AsyncMock(side_effect=error))()
        key, _provider = ProviderHealthStore.configuration()
    finally:
        active_connection.reset(token)
    assert ProviderHealthStore._read().records[key].state == "open"


async def test_a_window_that_fills_mid_answer_waits_for_a_slot_instead_of_reading_empty(
    isolated_health, monkeypatch  # noqa: F811
):
    """llama-server cancels every request mid-answer when together they outgrow
    the window they share; the stream carries the error after reasoning began."""
    from investos.core.llm import _limiter_for, _nvidia_chat_json_text

    local = synthetic_connection(name="local")
    local.base_url = "http://127.0.0.1:8080/v1"
    local.max_concurrency = 2
    monkeypatch.setattr("investos.core.llm._connection_limiters", {})
    sent = []

    def answer(request):
        if request.url.path == "/props":
            return httpx.Response(404)  # a server that does not report its window
        sent.append(1)
        stream = (
            'data: {"choices":[{"delta":{"reasoning_content":"Weighing"}}]}\n\n'
            'data: {"choices":[{"delta":{"reasoning_content":" the holdings"}}]}\n\n'
            'data: {"error":{"code":500,"message":"Context size has been exceeded.",'
            '"type":"server_error"}}\n\n'
        )
        return httpx.Response(
            200, text=stream, headers={"content-type": "text/event-stream"}
        )

    token = active_connection.set(local)
    try:
        limiter = _limiter_for(local)
        await limiter._take_slot()  # another long request is still running
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            with pytest.raises(httpx.HTTPStatusError) as raised:
                await _nvidia_chat_json_text(
                    client=client,
                    base_url=local.base_url,
                    api_key="",
                    payload={"model": "m", "messages": []},
                )
        assert raised.value.too_many_at_once
        assert sent == [1]  # not re-sent into the same full window
        assert limiter.slots == 1
        limiter.release()
    finally:
        active_connection.reset(token)


async def test_a_shared_window_admits_what_fits_and_runs_unknown_costs_alone():
    limiter = AsyncRateLimiter(rate_per_minute=0, max_concurrency=1, adaptive=True)
    limiter.use_window(100, 4)
    assert limiter.slots == 4
    # Nothing reported yet: the first request holds the whole window.
    assert limiter.window_cost(300) is None
    first = await limiter.acquire(cost=None)
    waiting = asyncio.ensure_future(limiter.acquire(cost=10))
    await asyncio.sleep(0)
    assert not waiting.done()
    limiter.learn(300, {"prompt_tokens": 100, "completion_tokens": 40})
    limiter.release(first)
    assert await waiting == 10
    # 3 characters a token, room for a 40-token answer.
    assert limiter.window_cost(30) == 50
    second = await limiter.acquire(cost=limiter.window_cost(30))
    assert limiter._reserved == 60
    # 60 + 50 does not fit in 100: it waits, and so does a small one behind it.
    large = asyncio.ensure_future(limiter.acquire(cost=50))
    small = asyncio.ensure_future(limiter.acquire(cost=1))
    await asyncio.sleep(0)
    assert not large.done() and not small.done()
    assert limiter.is_full()
    limiter.release(second)
    await asyncio.sleep(0)
    assert large.done() and small.done()
    assert limiter._reserved == 10 + 50 + 1


async def test_the_window_and_slots_come_from_the_local_server(
    isolated_health, monkeypatch  # noqa: F811
):
    from investos.core.llm import _limiter_for, _nvidia_chat_json_text

    local = synthetic_connection(name="local")
    local.base_url = "http://127.0.0.1:8080/v1"
    local.max_concurrency = 1
    monkeypatch.setattr("investos.core.llm._connection_limiters", {})
    sent = []

    def answer(request):
        if request.url.path == "/props":
            return httpx.Response(
                200,
                json={
                    "total_slots": 4,
                    "default_generation_settings": {"n_ctx": 131072},
                },
            )
        sent.append(__import__("json").loads(request.content))
        stream = (
            'data: {"choices":[{"delta":{"content":"{}"}}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
            '"usage":{"prompt_tokens":10,"completion_tokens":200}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(
            200, text=stream, headers={"content-type": "text/event-stream"}
        )

    token = active_connection.set(local)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            await _nvidia_chat_json_text(
                client=client,
                base_url=local.base_url,
                api_key="",
                payload={
                    "model": "m",
                    "messages": [{"role": "user", "content": "x" * 40}],
                },
            )
        limiter = _limiter_for(local)
        assert (limiter.window, limiter.slots) == (131072, 4)
        assert sent[0]["stream_options"] == {"include_usage": True}
        # 4 characters a token: 10 prompt tokens and room for a 200-token answer.
        assert limiter.window_cost(40) == 10 + 200
        assert limiter._reserved == 0 and limiter._in_flight == 0
    finally:
        active_connection.reset(token)
