"""Background model work is not charged for its time in Prophet's own queue."""

import asyncio

import pytest

from investos.core.llm import AsyncRateLimiter, _interactive_call
from investos.core.provider_health import LocalAdmissionTimeout, request_deadline


async def _queued_call(limiter, *, budget, holder_seconds, work_seconds):
    async def holder():
        async with limiter.admission():
            await asyncio.sleep(holder_seconds)

    task = asyncio.create_task(holder())
    await asyncio.sleep(0)
    async with request_deadline(budget):
        async with limiter.admission():
            await asyncio.sleep(work_seconds)
    await task


async def test_a_background_call_gets_its_full_budget_after_waiting_in_line():
    """2026-12-06: queue time counted against the model budget, so background
    calls timed out without ever reaching the model."""
    limiter = AsyncRateLimiter(rate_per_minute=0, max_concurrency=1)
    await _queued_call(limiter, budget=0.2, holder_seconds=0.3, work_seconds=0.1)


async def test_the_model_budget_still_applies_once_admitted():
    limiter = AsyncRateLimiter(rate_per_minute=0, max_concurrency=1)
    with pytest.raises(TimeoutError):
        await _queued_call(limiter, budget=0.2, holder_seconds=0.05, work_seconds=0.4)


async def test_an_interactive_call_keeps_its_end_to_end_deadline():
    limiter = AsyncRateLimiter(rate_per_minute=0, max_concurrency=1)
    token = _interactive_call.set(True)
    try:
        with pytest.raises(LocalAdmissionTimeout):
            await _queued_call(
                limiter, budget=0.2, holder_seconds=0.4, work_seconds=0.01
            )
    finally:
        _interactive_call.reset(token)


async def test_a_second_admission_in_the_same_call_does_not_extend_the_budget():
    """A retry or repair inside one call must not restart its budget."""
    limiter = AsyncRateLimiter(rate_per_minute=0, max_concurrency=2)
    with pytest.raises(TimeoutError):
        async with request_deadline(0.2):
            async with limiter.admission():
                await asyncio.sleep(0.15)
            async with limiter.admission():
                await asyncio.sleep(0.15)
