import asyncio
import json
import logging
import math
import random
import re
import shutil
import sys
import tempfile
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

import fastjsonschema
import httpx

from investos.config import settings
from investos.core.processes import run_process
from investos.core.provider_health import (
    ConnectionWithdrawn,
    LLMProviderCooldownError,
    ProviderHealthStore,
    _probe_call,
    _real_work_check,
    active_connection,
    current_deadline,
    exceeds_context_window,
    expired_request_deadline_error,
    finish_probability,
    guarded_provider_call,
    hosted_runtime,
    model_work,
    models_answered,
    observe_local_admission,
    provider_failure_cause,
    provider_retry_seconds,
    recent_attempts,
    refuses_for_window,
    reschedule_request_deadline,
    retry_after_seconds,
    retryable_provider_failure,
    route_status,
    shared_window_full,
    too_many_at_once,
    typical_seconds,
    withdrawals_so_far,
    withdrawn_since,
    work_for,
)
from investos.core.providers import (
    LLM_PROVIDER_CAPABILITIES,
    StructuredGenerationError,
    connection_is_local,
    endpoint_needs_key,
    llm_provider_capability,
    llm_structured_request_options,
    normalize_llm_provider,
)
from investos.core.tls import shared_ssl_context

REPO_ROOT = Path(__file__).resolve().parents[3]

T = TypeVar("T")


# The owner's own question goes first. While a Chat turn runs, background
# callers wait for a slot instead of competing for it: on 2026-11-29 a Chat
# question waited 20 minutes because background extraction kept the shared
# rate limit busy and its 429s paused every caller.
_interactive_call = ContextVar("llm_interactive_call", default=False)
_interactive_turns = 0
INTERACTIVE_POLL_SECONDS = 0.5


@asynccontextmanager
async def interactive_work():
    """Mark the owner's Chat turn: its model calls take slots ahead of background work."""
    global _interactive_turns
    token = _interactive_call.set(True)
    _interactive_turns += 1
    try:
        yield
    finally:
        _interactive_turns -= 1
        _interactive_call.reset(token)


# Reasoning effort a caller asks of a model server on this computer. Measured
# only for document reading on the local Qwen4 (2026-12-17): "low" found as
# many grounded items as the default "high" with fewer tokens. Hosted services
# are not sent it: their effort settings were not measured.
_reasoning_effort: ContextVar[str | None] = ContextVar(
    "llm_reasoning_effort", default=None
)


@contextmanager
def reasoning_effort(level: str):
    token = _reasoning_effort.set(level)
    try:
        yield
    finally:
        _reasoning_effort.reset(token)


def _apply_reasoning_effort(payload: dict[str, Any], base_url: str | None) -> None:
    level = _reasoning_effort.get()
    if not level or endpoint_needs_key(base_url):
        return
    payload["reasoning_effort"] = level
    # llama.cpp passes chat_template_kwargs to the model's chat template; other
    # template options already in the request are kept.
    payload["chat_template_kwargs"] = {
        **(payload.get("chat_template_kwargs") or {}),
        "reasoning_effort": level,
    }


def interactive_turn_active() -> bool:
    return _interactive_turns > 0


def _judged_by_progress(budget: float | None) -> bool:
    """Whether a request's time limit counts from its last token, not its start.

    Work nobody waits for is judged by progress: a thinking model that keeps
    producing tokens is working, however long its answer takes, and a request
    fails when nothing arrives for its limit. A person's request (a Chat turn),
    a health check, and a caller that asked for a quicker answer than the
    general limit keep a limit on the whole request. A check that sends real
    work is timed as that work."""
    shared = settings.LLM_TIMEOUT_SECONDS or settings.CODEX_TIMEOUT_SECONDS
    return (
        not _interactive_call.get()
        and (not _probe_call.get() or _real_work_check.get())
        and budget is not None
        and budget >= shared
    )


def note_model_progress() -> None:
    """A token arrived: background work gets its full limit again from now."""
    state = current_deadline.get()
    if state is None or not _judged_by_progress(state[1]):
        return
    reschedule_request_deadline(state, state[1])


async def _yield_to_interactive() -> None:
    if _interactive_call.get():
        return
    while interactive_turn_active():
        await asyncio.sleep(INTERACTIVE_POLL_SECONDS)


# How many recent answers the window budget learns from.
WINDOW_LEARNING_ANSWERS = 100
# How long a server's reported window is trusted before it is read again.
WINDOW_READ_SECONDS = 600


class AsyncRateLimiter:
    """Process-wide token bucket shared by every hosted-LLM caller.

    Two independent bounds:
    - pacing: at most `rate_per_minute` acquisitions, evenly spaced
    - concurrency: requests in flight at once. A fixed `max_concurrency`, or,
      when `adaptive`, a limit that starts there and follows the provider:
      it rises while answers keep coming and work is waiting, and halves when
      the provider asks for fewer at once (additive increase, multiplicative
      decrease, as TCP congestion control does).

    This is the single throttle that keeps the manual Gmail backfill and the
    dozen background automation jobs from collectively blowing past the
    provider's per-minute quota (the cause of the 429 storms).

    A server whose slots share one context window (llama-server) is also
    bounded by tokens: what runs together must fit that window, or the server
    cancels every request in it. Each request reserves its prompt and room for
    the largest answer the server has given, both learned from the token
    counts it reports; until it has reported them, a request runs alone. A
    request alone is always admitted, and requests are admitted in order.
    """

    def __init__(
        self,
        rate_per_minute: int,
        max_concurrency: int,
        *,
        adaptive: bool = False,
        ceiling: int | None = None,
    ) -> None:
        self._interval = (
            60.0 / rate_per_minute if rate_per_minute and rate_per_minute > 0 else 0.0
        )
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0
        self.adaptive = adaptive
        self.ceiling = ceiling
        self._limit = float(max(1, max_concurrency))
        self._slots = int(self._limit)
        self._in_flight = 0
        # Each waiter with the window tokens it will reserve.
        self._waiters: deque[tuple[asyncio.Future, int]] = deque()
        # Some request had to wait for a slot since the limit last rose.
        self._work_waited = False
        self.window: int | None = None
        self._reserved = 0
        self._chars_per_token: deque[float] = deque(maxlen=WINDOW_LEARNING_ANSWERS)
        self._answer_tokens: deque[int] = deque(maxlen=WINDOW_LEARNING_ANSWERS)
        self.window_read_at: float | None = None

    @property
    def slots(self) -> int:
        """Requests allowed at once right now."""
        return self._slots

    def use_window(self, tokens: int, slots: int) -> None:
        """The window and slot count a local server reports for itself."""
        self.window = tokens
        self.ceiling = slots
        self._limit = float(slots)
        self._slots = slots
        self._admit_waiting()

    def window_cost(self, prompt_chars: int) -> int | None:
        """Window tokens a request reserves: its prompt and room for the
        largest answer seen here. 0 without a shared window; None while the
        server has not yet reported what requests cost."""
        if self.window is None:
            return 0
        if not self._chars_per_token or not self._answer_tokens:
            return None
        prompt = math.ceil(max(0, prompt_chars) / min(self._chars_per_token))
        return prompt + max(self._answer_tokens)

    def learn(self, prompt_chars: int, usage: Any) -> None:
        """Token counts the server reported for an answer."""
        if self.window is None or not isinstance(usage, dict):
            return
        prompt_tokens = usage.get("prompt_tokens")
        answer_tokens = usage.get("completion_tokens")
        if isinstance(prompt_tokens, int) and prompt_tokens > 0 and prompt_chars > 0:
            self._chars_per_token.append(prompt_chars / prompt_tokens)
        if isinstance(answer_tokens, int) and answer_tokens >= 0:
            self._answer_tokens.append(answer_tokens)

    def _held(self, cost: int | None) -> int:
        if self.window is None:
            return 0
        return self.window if cost is None else cost

    def _fits(self, held: int) -> bool:
        if self.window is None or self._in_flight == 0:
            return True
        return self._reserved + held <= self.window

    async def _take_slot(self, held: int = 0) -> None:
        if self._in_flight < self._slots and not self._waiters and self._fits(held):
            self._in_flight += 1
            self._reserved += held
            return
        self._work_waited = True
        granted = asyncio.get_running_loop().create_future()
        entry = (granted, held)
        self._waiters.append(entry)
        try:
            await granted
        except asyncio.CancelledError:
            if granted.done() and not granted.cancelled():
                self._give_slot(held)  # granted, then cancelled before running
            else:
                self._waiters.remove(entry)
                self._admit_waiting()
            raise

    def _give_slot(self, held: int = 0) -> None:
        self._in_flight -= 1
        self._reserved -= held
        self._admit_waiting()

    def _admit_waiting(self) -> None:
        while self._waiters and self._in_flight < self._slots:
            granted, held = self._waiters[0]
            if granted.done():
                self._waiters.popleft()
                continue
            if not self._fits(held):
                return  # in order: the next waits for room, and those behind it
            self._waiters.popleft()
            self._in_flight += 1
            self._reserved += held
            granted.set_result(None)

    def answered(self) -> None:
        """A request on this connection was answered. If work was waiting for
        a slot, allow about one more at once per round of answers."""
        if not self.adaptive or not self._work_waited:
            return  # Nothing had to wait: more room would not be used.
        if self.ceiling is not None and self._slots >= self.ceiling:
            return
        self._work_waited = bool(self._waiters)
        self._limit += 1 / self._limit
        if int(self._limit) > self._slots:
            self._slots = int(self._limit)
            self._admit_waiting()

    def ease_off(self, *, holding: bool) -> bool:
        """The provider refused a request as too many. True when other requests
        were in flight, so the refusal asks for fewer at once rather than
        reporting an outage: the limit halves, once per round, and the request
        can wait for a slot on this connection again. ``holding`` says whether
        the refused request still holds its slot."""
        if not self.adaptive:
            return False
        others = self._in_flight - (1 if holding else 0)
        if others < 1:
            return False
        if others + 1 <= self._slots:
            # Sent within the current limit, not under an older, higher one
            # that has already come down: ease off.
            self._limit = max(1.0, self._limit / 2)
            self._slots = int(self._limit)
        return True

    async def acquire(
        self, *, check: Callable[[], Any] | None = None, cost: int | None = 0
    ) -> int:
        """Wait for admission; returns the window tokens held, for release()."""
        held = self._held(cost)
        if check:
            check()
        # Work nobody waits for is not charged for its time in Prophet's own
        # queue: it may wait up to the background queue limit, and its model
        # budget starts once it is admitted (2026-12-06: about 900 background
        # calls in 3 days died on time limits, some never reaching the model).
        # Interactive calls and health probes keep their end-to-end deadline:
        # someone waits, or the question is whether the provider answers now.
        state = (
            None
            if _interactive_call.get() or _probe_call.get()
            else current_deadline.get()
        )
        if state is not None and state[2]:
            state = None
        if state is not None:
            reschedule_request_deadline(
                state, settings.LLM_BACKGROUND_QUEUE_SECONDS, phase_changed=True
            )
        with observe_local_admission():
            while True:
                await _yield_to_interactive()
                await self._take_slot(held)
                # A turn may have started while this caller waited in line.
                if _interactive_call.get() or not interactive_turn_active():
                    break
                self._give_slot(held)
            try:
                if check:
                    check()
                async with self._lock:
                    if check:
                        check()
                    loop = asyncio.get_running_loop()
                    now = loop.time()
                    wait = self._next_allowed - now
                    if wait > 0:
                        await asyncio.sleep(wait)
                        now = loop.time()
                    if check:
                        check()
                    self._next_allowed = max(now, self._next_allowed) + self._interval
                if state is not None:
                    state[2] = True
                    reschedule_request_deadline(state, state[1], phase_changed=True)
            except BaseException:
                self._give_slot(held)
                raise
        return held

    def release(self, held: int = 0) -> None:
        self._give_slot(held)

    def is_full(self) -> bool:
        """Whether a new request would have to wait for a slot."""
        return (
            bool(self._waiters)
            or self._in_flight >= self._slots
            or (self.window is not None and self._reserved >= self.window)
        )

    async def __aenter__(self) -> "AsyncRateLimiter":
        await self.acquire()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.release()

    @asynccontextmanager
    async def admission(self, *, check=None, cost: int | None = 0):
        held = await self.acquire(check=check, cost=cost)
        try:
            yield
        finally:
            self.release(held)


def _nvidia_admission_check(model):
    return (
        None
        if _probe_call.get()
        else lambda: ProviderHealthStore.require_available("nvidia_nim", model)
    )


class CodexCLIFailedError(RuntimeError):
    """Compact Codex CLI failure that avoids dumping prompts or raw stderr."""

    def __init__(self, *, exit_code: int, stderr_text: str):
        self.exit_code = exit_code
        self.stderr_summary = _summarize_process_stderr(stderr_text)
        super().__init__(
            f"Codex CLI failed with exit code {exit_code}: {self.stderr_summary}"
        )


_rate_limiter: "AsyncRateLimiter | None" = None
_provider_cooldowns: dict[str, float] = {}


def _provider_label_for_call(func_name: str, kwargs: dict[str, Any]) -> str:
    if (
        "nvidia" in func_name.lower()
        or "nvidia" in str(kwargs.get("base_url", "")).lower()
    ):
        return "nvidia_nim"
    return func_name


def _cooldown_key(provider: str, model: str | None = None) -> str:
    # Match the durable circuit identity; another model or endpoint may remain
    # available. The process-wide request/concurrency budget is still shared.
    return (
        ProviderHealthStore.configuration(provider, model)[0]
        if provider == "nvidia_nim"
        else provider
    )


def _cooldown_remaining(provider: str, model: str | None = None) -> float:
    key = _cooldown_key(provider, model)
    until = _provider_cooldowns.get(key, 0.0)
    remaining = until - time.monotonic()
    if remaining <= 0:
        _provider_cooldowns.pop(key, None)
        return 0.0
    return remaining


def _raise_if_provider_cooling_down(provider: str, model: str | None = None) -> None:
    remaining = _cooldown_remaining(provider, model)
    if remaining > 0:
        raise LLMProviderCooldownError(
            f"{provider} is cooling down for {remaining:.0f}s after provider rate limiting."
        )


# A 429 without Retry-After. Measured on 2026-12-01: the provider accepted the
# same request again 20-40 s later. A fixed 300 s left Chat waiting 5 minutes
# per rate limit; repeated limits back off through the shared health record.
RATE_LIMIT_COOLDOWN_SECONDS = 30.0


def _open_provider_cooldown(
    provider: str, seconds: float, model: str | None = None
) -> None:
    duration = max(30.0, seconds)
    key = _cooldown_key(provider, model)
    _provider_cooldowns[key] = max(
        _provider_cooldowns.get(key, 0.0),
        time.monotonic() + duration,
    )


def _too_many_at_once_error(response: httpx.Response) -> httpx.HTTPStatusError:
    error = httpx.HTTPStatusError(
        "Too many requests at once", request=response.request, response=response
    )
    error.too_many_at_once = True
    return error


def _get_rate_limiter() -> AsyncRateLimiter:
    """Lazily build the singleton so it binds to the running event loop."""
    global _rate_limiter
    if _rate_limiter is None:
        _rate_limiter = AsyncRateLimiter(
            rate_per_minute=settings.LLM_RATE_LIMIT_PER_MINUTE,
            max_concurrency=settings.LLM_MAX_CONCURRENCY,
        )
    return _rate_limiter


_connection_limiters: dict[tuple, AsyncRateLimiter] = {}


def room_for(role: str) -> int:
    """How many requests for this work the connections that can take it now
    allow at once: their limits added, each as the limiter has found it so
    far. Work kept at this level always has a request waiting when a slot
    frees, which is what lets an adaptive limit rise. At least one."""
    from investos.core.provider_health import ProviderHealthStore, route_status

    for public in (False, True):
        room = sum(
            _limiter_for(connection).slots
            for connection in _routes(role, public)
            if ProviderHealthStore.can_admit_work(route_status(connection))
        )
        if room:
            return room
    return 1


def _limiter_for_call() -> AsyncRateLimiter:
    """The main provider's limiter, or the active extra connection's own."""
    connection = active_connection.get()
    if connection is None:
        return _get_rate_limiter()
    return _limiter_for(connection)


def _limiter_for(connection) -> AsyncRateLimiter:
    key = (
        connection.name,
        connection.base_url,
        connection.rate_per_minute,
        connection.max_concurrency,
    )
    if key not in _connection_limiters:
        _connection_limiters[key] = AsyncRateLimiter(
            rate_per_minute=connection.rate_per_minute,
            max_concurrency=connection.max_concurrency,
            # A hosted provider's limit is found from its answers. A server on
            # this computer has the slots it was started with, a ceiling; it
            # takes fewer when long requests together outgrow its window.
            adaptive=True,
            ceiling=(
                connection.max_concurrency if connection_is_local(connection) else None
            ),
        )
    return _connection_limiters[key]


def _summarize_process_stderr(stderr_text: str, *, max_chars: int = 500) -> str:
    lines = [
        line.strip() for line in str(stderr_text or "").splitlines() if line.strip()
    ]
    if not lines:
        return "no stderr"
    priority_lines = [
        line
        for line in lines
        if (
            line.startswith("ERROR:")
            or "usage limit" in line.lower()
            or "invalid_json_schema" in line.lower()
            or "rate limit" in line.lower()
        )
    ]
    if not priority_lines:
        return f"stderr_lines={len(lines)} stderr_chars={len(stderr_text)}"
    summary = " | ".join(priority_lines[:3])
    return summary[:max_chars]


def compact_exception_message(exc: BaseException) -> str:
    message = str(exc).strip()
    if message:
        return f"{type(exc).__name__}: {message}"
    return type(exc).__name__


def _retry_after_seconds(exc: Exception) -> float | None:
    """The wait a provider asked for: Retry-After, or RetryInfo in the body."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    return provider_retry_seconds(exc.response)


def _retry_after_seconds_from_headers(headers: httpx.Headers) -> float | None:
    return retry_after_seconds(headers)


def retry_with_backoff(
    max_retries: int = 3, base_delay: float = 1.0, max_delay: float = 10.0
):
    """
    Decorator to retry async functions with jittered exponential back-off.
    Retries on 429 (Rate Limit) and 5xx (Server Errors). Honors Retry-After.
    """

    def decorator(func: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            last_exc = Exception("Unknown failure in retry wrapper")
            provider_label = _provider_label_for_call(func.__name__, kwargs)
            payload = kwargs.get("payload")
            request_model = kwargs.get("model") or (
                payload.get("model") if isinstance(payload, dict) else None
            )
            _raise_if_provider_cooling_down(provider_label, request_model)
            timeout_hint = kwargs.get("timeout_seconds")
            try:
                timeout_value = (
                    float(timeout_hint) if timeout_hint is not None else None
                )
            except (TypeError, ValueError):
                timeout_value = None
            if _probe_call.get() or (timeout_value is not None and timeout_value <= 5):
                effective_max_retries = 0
            elif timeout_value is not None and timeout_value <= 10:
                effective_max_retries = min(max_retries, 1)
            else:
                effective_max_retries = max_retries
            for attempt in range(effective_max_retries + 1):
                try:
                    return await func(*args, **kwargs)
                except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                    if too_many_at_once(exc):
                        raise  # its connection already sends fewer at once
                    last_exc = exc
                    status_code = None
                    if isinstance(exc, httpx.HTTPStatusError):
                        status_code = exc.response.status_code

                    if (
                        status_code == 500
                        and shared_window_full(exc.response)
                        and _limiter_for_call().ease_off(holding=False)
                    ):
                        # Requests together outgrew a shared window: fewer at
                        # once, and the caller waits for a slot here again.
                        exc.too_many_at_once = True
                        raise
                    if status_code == 429:
                        retry_after = _retry_after_seconds(exc)
                        if retry_after is None and _limiter_for_call().ease_off(
                            holding=False
                        ):
                            # Too many at once, not an outage: the caller
                            # waits for a slot on this connection again.
                            exc.too_many_at_once = True
                            raise
                        cooldown_seconds = (
                            retry_after
                            if retry_after is not None
                            else RATE_LIMIT_COOLDOWN_SECONDS
                        )
                        _open_provider_cooldown(
                            provider_label, cooldown_seconds, request_model
                        )
                        import logging

                        logging.getLogger(__name__).warning(
                            f"{provider_label} returned 429; opening LLM cooldown for {cooldown_seconds:.0f}s."
                        )
                        raise

                    # Only retry on 5xx or general request errors (timeouts, connection issues)
                    should_retry = retryable_provider_failure(exc)

                    if not should_retry or attempt == effective_max_retries:
                        if (
                            should_retry
                            and effective_max_retries > 0
                            and provider_label == "nvidia_nim"
                            and status_code is None
                        ):
                            _open_provider_cooldown(provider_label, 60.0, request_model)
                            import logging

                            logging.getLogger(__name__).warning(
                                "%s request failures exhausted retries; opening a short provider cooldown.",
                                provider_label,
                            )
                        if isinstance(exc, httpx.HTTPStatusError):
                            import logging

                            logging.getLogger(__name__).error(
                                f"Permanent LLM failure (status={status_code}) after {attempt} retries: {exc.response.text}"
                            )
                        raise

                    retry_after = _retry_after_seconds(exc)
                    if retry_after is not None:
                        if retry_after > max_delay:
                            # Let the shared circuit/job own a long wait instead
                            # of shortening it or occupying a request worker.
                            _open_provider_cooldown(
                                provider_label, retry_after, request_model
                            )
                            raise
                        delay = retry_after
                    else:
                        delay = (
                            min(
                                base_delay * (3**attempt) + random.uniform(0, 1.0), 60.0
                            )
                            if status_code == 429
                            else min(
                                base_delay * (2**attempt) + random.uniform(0, 0.5),
                                max_delay,
                            )
                        )
                    import logging

                    msg = (
                        f"LLM request failed (status={status_code or 'conn_err'}). "
                        f"Retrying in {delay:.2f}s... (Attempt {attempt + 1}/{effective_max_retries})"
                    )
                    logging.getLogger(__name__).warning(msg)

                    await asyncio.sleep(delay)
            raise last_exc

        return wrapper

    return decorator


def _extract_json_object(raw_text: str, *, provider_name: str) -> dict[str, Any]:
    text = _normalize_llm_text(raw_text)
    if not text:
        raise ValueError(f"Empty response from {provider_name}")

    for candidate in _json_candidates(text):
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    raise ValueError(f"No valid JSON object found in response from {provider_name}")


def _validate_json_response(
    payload: dict[str, Any],
    *,
    schema: dict[str, Any],
    provider_name: str,
) -> dict[str, Any]:
    payload = _enforce_json_collection_bounds(payload, schema)
    try:
        fastjsonschema.validate(schema, payload)
    except fastjsonschema.JsonSchemaException as exc:
        raise ValueError(
            f"{provider_name} JSON did not match the requested schema: {exc.message}"
        ) from exc
    return payload


def _enforce_json_collection_bounds(value: Any, schema: dict[str, Any]) -> Any:
    """Project output onto deterministic collection and property schema bounds."""

    schema_type = schema.get("type")
    if schema_type == "object" and isinstance(value, dict):
        properties = schema.get("properties") or {}
        items = value.items()
        if schema.get("additionalProperties") is False:
            items = ((key, item) for key, item in items if key in properties)
        normalized = {
            key: _enforce_json_collection_bounds(item, properties.get(key, {}))
            for key, item in items
        }
        for key in schema.get("required") or []:
            property_type = (properties.get(key) or {}).get("type")
            if (
                key not in normalized
                and isinstance(property_type, list)
                and "null" in property_type
            ):
                normalized[key] = None
        return normalized
    if schema_type == "array" and isinstance(value, list):
        max_items = schema.get("maxItems")
        bounded = value[:max_items] if isinstance(max_items, int) else value
        item_schema = schema.get("items") or {}
        return [_enforce_json_collection_bounds(item, item_schema) for item in bounded]
    return value


def _hosted_format_provider() -> str:
    """Whose JSON request format the hosted adapter uses for this call.

    NVIDIA NIM is asked for a JSON object, as NVIDIA documents. A Gemini or
    other OpenAI-compatible connection is asked for a JSON schema, the form
    OpenAI and Google document (aistudio.google.com/docs/openai, read
    2026-12-02); Google's page does not document the object form."""
    connection = active_connection.get()
    return getattr(connection, "provider", "nvidia_nim")


def _structured_response_format(
    provider: str, schema: dict[str, Any]
) -> dict[str, Any] | None:
    capability = llm_provider_capability(provider)
    mode = capability.structured_output_mode if capability else "json_schema"
    if mode == "json_object":
        return {"type": "json_object"}
    if mode == "prompt_json":
        return None
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "investos_response",
            "schema": schema,
            "strict": False,
        },
    }


def _hosted_schema_request(schema: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    response_format = _structured_response_format(_hosted_format_provider(), schema)
    instruction = ""
    if response_format is None or response_format["type"] == "json_object":
        instruction = (
            "\n\nReturn a JSON object matching this schema exactly:\n"
            f"{json.dumps(schema, ensure_ascii=False)}"
        )
    fields = {"response_format": response_format} if response_format else {}
    return instruction, fields


def _normalize_llm_text(raw_text: Any) -> str:
    if raw_text is None:
        return ""
    if isinstance(raw_text, str):
        return raw_text.strip()
    if isinstance(raw_text, list):
        parts = [_normalize_llm_text(item) for item in raw_text]
        return "\n".join(part for part in parts if part).strip()
    if isinstance(raw_text, dict):
        for key in ("text", "content", "output_text", "value"):
            if key in raw_text:
                return _normalize_llm_text(raw_text.get(key))
        try:
            return json.dumps(raw_text, ensure_ascii=False)
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning(
                "LLM response text normalization fell back: %s",
                compact_exception_message(exc),
            )
            return str(raw_text).strip()
    return str(raw_text).strip()


def _json_candidates(text: str) -> list[str]:
    candidates: list[str] = []
    stripped = text.strip()
    if stripped:
        candidates.append(stripped)

    fenced_blocks = re.findall(
        r"```(?:json)?\s*(.*?)```", text, flags=re.IGNORECASE | re.DOTALL
    )
    candidates.extend(block.strip() for block in fenced_blocks if block.strip())

    candidates.extend(_balanced_json_objects(text))

    # Preserve order while removing duplicates.
    unique: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = candidate.strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique.append(normalized)
    return unique


def _balanced_json_objects(text: str) -> list[str]:
    results: list[str] = []
    start_index: int | None = None
    depth = 0
    in_string = False
    escape = False

    for index, char in enumerate(text):
        if start_index is None:
            if char == "{":
                start_index = index
                depth = 1
                in_string = False
                escape = False
            continue

        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                results.append(text[start_index : index + 1].strip())
                start_index = None

    return results


@guarded_provider_call
async def _call_llm_json_once(
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    model: str | None = None,
    timeout_seconds: int | None = None,
    provider_override: str | None = None,
    on_chunk: Callable[[str], Awaitable[None]] | None = None,
    images: list[str] | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    provider = normalize_llm_provider(provider_override or _runtime_llm_provider())
    capability = _assert_llm_provider_allowed(provider)
    timeout = (
        timeout_seconds
        or settings.LLM_TIMEOUT_SECONDS
        or settings.CODEX_TIMEOUT_SECONDS
    )
    try:
        if images and provider != "nvidia_nim":
            raise ValueError("Image reading is not supported by this provider adapter.")
        if on_chunk and capability.supports_streaming and not images:
            return await call_llm_json_streaming(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                on_chunk=on_chunk,
                model=model,
                timeout_seconds=timeout,
                provider_override=provider,
            )

        if provider == "codex_cli":
            return await _call_codex_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                model=model,
                timeout_seconds=timeout,
            )
        if provider == "claude_code":
            return await _call_claude_code_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                model=model,
                timeout_seconds=timeout,
            )
        if provider == "ollama":
            return await _call_ollama_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                model=model,
                timeout_seconds=timeout,
            )
        if provider == "nvidia_nim":
            return await _call_nvidia_json(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                schema=schema,
                model=model,
                timeout_seconds=timeout,
                **({"images": images} if images else {}),
            )
    except Exception as exc:
        if images:
            # Text-only recovery cannot stand in for inspecting the supplied image.
            raise
        import logging

        if isinstance(exc, LLMProviderCooldownError):
            logging.getLogger(__name__).warning(str(exc))
        elif isinstance(exc, CodexCLIFailedError):
            if any(
                marker in exc.stderr_summary.lower()
                for marker in (
                    "requires a newer version",
                    "usage limit",
                    "purchase more credits",
                    "upgrade to pro",
                )
            ):
                _open_provider_cooldown("codex_cli", 600.0)
            logging.getLogger(__name__).warning(str(exc))
        elif isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
            logging.getLogger(__name__).warning(
                "Hosted LLM returned 429 Too Many Requests; cooldown is active."
            )
        elif isinstance(exc, httpx.RequestError):
            logging.getLogger(__name__).warning(
                "Hosted LLM request failed: %s%s",
                type(exc).__name__,
                f": {str(exc)}" if str(exc).strip() else "",
            )
        else:
            logging.getLogger(__name__).warning(
                "LLM JSON call failed: %s",
                compact_exception_message(exc),
            )
        raise
    raise RuntimeError(f"Unsupported LLM_PROVIDER={settings.LLM_PROVIDER}")


def _failover_connections(
    role: str | None, public: bool = False, images: bool = False, *, runtime=None
):
    """Enabled extra connections that take this kind of work, in list order.

    A connection the owner has not allowed private context receives only
    public work: public documents, without portfolio, mail, chat or research
    intent.
    """
    from investos.services.runtime_settings import RuntimeSettingsStore

    if runtime is None:
        runtime = RuntimeSettingsStore.load().llm
    kind = role if role in ("chat", "bulk") else "planning"
    return [
        connection
        for connection in runtime.connections
        if connection.enabled
        and connection_usable(connection, local_allowed=runtime.allow_local_models)
        and kind in connection.roles
        and (public or connection.private_context)
        # Image work goes only to connections whose image model is named.
        and (not images or bool(connection.vision_model.strip()))
    ]


def local_models_allowed() -> bool:
    """The owner's Allow local models switch (Settings), read per call so a
    change applies without a restart."""
    from investos.services.runtime_settings import RuntimeSettingsStore

    return bool(RuntimeSettingsStore.load().llm.allow_local_models)


def connection_provider(connection) -> str:
    """The adapter a connection's calls go to. Every OpenAI-compatible API,
    NVIDIA NIM included, uses the hosted HTTP adapter with the connection's own
    URL, model and key."""
    return {
        "codex_cli": "codex_cli",
        "claude_code": "claude_code",
        "ollama": "ollama",
    }.get(getattr(connection, "provider", "openai_compatible"), "nvidia_nim")


def connection_configuration_issue(
    connection, *, local_allowed: bool | None = None
) -> str | None:
    provider = getattr(connection, "provider", "openai_compatible")
    if provider in ("codex_cli", "claude_code"):
        return None
    if connection_is_local(connection):
        if local_allowed is None:
            local_allowed = local_models_allowed()
        if not local_allowed:
            return "local_models_disabled"
    if provider == "ollama":
        # A cloud tag (``name:cloud``) runs on Ollama's servers through this
        # computer's signed-in Ollama; Ollama itself says when it cannot.
        return None if connection.model else "model_missing"
    if not connection.base_url:
        return "url_missing"
    if not connection.model:
        return "model_missing"
    if connection.api_key or not endpoint_needs_key(connection.base_url):
        return None
    return "credential_missing"


# Requests carry no temperature: each model samples as its makers set it.
# Qwen's model cards say "DO NOT use greedy decoding" for thinking models
# ("performance degradation and endless repetitions"); Google says Gemini
# 3.6 and later ignore temperature and to remove it; Z.ai's default is 1.0.


# Limits a service named when it refused a larger output request, per
# (address, model). The next request to that model asks for that limit.
_named_output_limits: dict[tuple[str, str], int] = {}
_NAMED_LIMIT_PATTERNS = (
    re.compile(r"must not exceed (\d+)"),  # NVIDIA
    re.compile(r"\[\s*1\s*,\s*(\d+)\s*\]"),  # Z.ai, code 1210
)
_gemini_output_limits: dict[str, int] = {}


def _learn_output_limit(base_url, model, sent, refusal_text) -> bool:
    """Keep a lower output limit the service named in its refusal; True when
    one was learned, so the request can be sent again at once within it."""
    if not sent:
        return False
    for pattern in _NAMED_LIMIT_PATTERNS:
        match = pattern.search(refusal_text or "")
        if match and 0 < int(match.group(1)) < int(sent):
            _named_output_limits[(base_url or "", model or "")] = int(match.group(1))
            return True
    return False


def _payload_to_resend(
    base_url, payload: dict[str, Any], response: httpx.Response
) -> dict[str, Any] | None:
    """The same request fitted to what a refusal says the service can take, or
    None when it cannot be fitted on this connection.

    - A named output limit: sent again within it.
    - A window refusal while an output allowance was sent: a service may count
      the allowance with the prompt against its window. Z.ai does (2026-12-09:
      a 68,101-token prompt was refused with 98,304 allowed and answered with
      1,024). The allowance is halved and the request sent again; refusals
      come before any work, in about a second. Only when even the smallest
      allowance is refused is the prompt itself too long, and the request goes
      to a connection with a longer window.

    Every resend asks for less than the one before, so this ends."""
    if response.status_code != 400:
        return None
    sent = payload.get("max_tokens")
    if _learn_output_limit(base_url, payload.get("model"), sent, response.text):
        return _within_named_limit(base_url, payload)
    if isinstance(sent, int) and sent > 1 and refuses_for_window(response):
        logging.getLogger(__name__).info(
            "%s refused prompt plus %d output tokens as longer than its window; "
            "sending again with %d",
            payload.get("model"),
            sent,
            sent // 2,
        )
        return {**payload, "max_tokens": sent // 2}
    return None


def _within_named_limit(base_url, payload: dict[str, Any]) -> dict[str, Any]:
    """The payload with its output cap lowered to a limit the service named."""
    named = _named_output_limits.get((base_url or "", payload.get("model") or ""))
    sent = payload.get("max_tokens")
    if named and isinstance(sent, int) and sent > named:
        return {**payload, "max_tokens": named}
    return payload


async def _gemini_output_limit(model: str, api_key: str | None) -> int | None:
    """A Gemini model's output limit, as Google's model API reports it
    (`outputTokenLimit`); its OpenAI-compatible model list has none."""
    model = (model or "").removeprefix("models/")
    if model in _gemini_output_limits:
        return _gemini_output_limits[model]
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=8) as client:
            response = await client.get(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}",
                headers={"x-goog-api-key": api_key or ""},
            )
        response.raise_for_status()
        limit = int(response.json()["outputTokenLimit"])
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        # Best effort: without the figure the configured cap still applies.
        return None
    _gemini_output_limits[model] = limit
    return limit


async def _output_cap(
    base_url: str | None, model: str | None = None, api_key: str | None = None
) -> dict[str, int]:
    """Ask for as much output as the model can give, so a thinking model is
    not cut off mid-thought; the request's time limit still bounds it.

    A server on this computer gets no cap: llama.cpp's and Ollama's documented
    default is to generate until the answer ends ("-1 = infinity"). A hosted
    service can stop far earlier without one (NVIDIA's documented default is
    1,024 tokens), so it gets its real limit: one it named when it refused a
    larger request, the model's own as Google reports it for Gemini, or the
    service's documented maximum. Only a service with none of these keeps the
    configured cap."""
    if not endpoint_needs_key(base_url):
        return {}
    named = _named_output_limits.get((base_url or "", model or ""))
    if named:
        return {"max_tokens": named}
    provider = _hosted_format_provider()
    if provider == "gemini" or "generativelanguage.googleapis.com" in (base_url or ""):
        limit = await _gemini_output_limit(model or "", api_key)
        if limit:
            return {"max_tokens": limit}
    capability = LLM_PROVIDER_CAPABILITIES.get(provider)
    documented = getattr(capability, "max_output_tokens", None)
    return {"max_tokens": documented or settings.LLM_STRUCTURED_MAX_TOKENS}


def _auth_headers(api_key: str | None) -> dict[str, str]:
    """No key, no Authorization header: a local server may run without one."""
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def connection_usable(connection, *, local_allowed: bool | None = None) -> bool:
    return (
        connection_configuration_issue(connection, local_allowed=local_allowed) is None
    )


# Which entry answered the last model call in this task: a connection's name,
# or None for the main provider. Callers that record provenance read it.
served_by: ContextVar[str | None] = ContextVar("llm_served_by", default=None)
# Who answered the last model call in this task: (connection name or None for
# the main provider, provider kind, model). Results record it as their model.
answered_by: ContextVar[tuple[str | None, str, str | None] | None] = ContextVar(
    "llm_answered_by", default=None
)
# The model call record of the attempt that answered, so the checks Prophet
# runs on the answer afterwards can be added to it (record_answer_checks).
answered_call: ContextVar[uuid.UUID | None] = ContextVar(
    "llm_answered_call", default=None
)
_resolved_model: ContextVar[str | None] = ContextVar("llm_resolved_model", default=None)


# What a result records instead when a person, not a model, set it.
SET_BY_PERSON = {"person": True}


def produced_by() -> dict | None:
    """Who produced the answer this task last received, in the one shape every
    stored result uses to name its model: the model, its connection (None for
    the main provider) and provider kind, and the model-call record. Read it
    right after the call whose answer is being stored. None when no model
    answered: a caller that clears ``answered_call`` before work that can fall
    back without a model is not credited to the model before it."""
    identity, call = answered_by.get(), answered_call.get()
    if identity is None or call is None:
        return None
    connection, provider, model = identity
    return {
        "model": model,
        "connection": connection,
        "provider": provider,
        "model_call_id": str(call),
    }


MODEL_HISTORY_WRITE_TIMEOUT_SECONDS = 1.0


# The model the owner chose for this conversation in Chat: a connection's
# name. None is Automatic, the Settings order (2026-12-03).
chosen_route: ContextVar[str | None] = ContextVar("llm_chosen_route", default=None)


def _routes(
    role: str | None, public: bool, images: bool = False, *, runtime=None
) -> list:
    """The connections for this work, in the owner's order.

    Connections that do not take this kind of work, or may not receive
    private context, are skipped. A model chosen in Chat goes first, whatever
    work it was set to take; the usual order follows it, so an unavailable
    choice still gets an answer.
    """
    from investos.services.runtime_settings import RuntimeSettingsStore

    if runtime is None:
        runtime = RuntimeSettingsStore.load().llm
    order = _failover_connections(role, public, images, runtime=runtime)
    choice = chosen_route.get()
    if not choice:
        return order
    chosen = next(
        (
            c
            for c in runtime.connections
            if c.name == choice
            and c.enabled
            and connection_usable(c, local_allowed=runtime.allow_local_models)
            and (public or c.private_context)
            and (not images or bool(c.vision_model.strip()))
        ),
        None,
    )
    if chosen is None:
        return order
    return [chosen, *(route for route in order if route.name != chosen.name)]


def image_reader():
    """The first connection in the owner's order that reads images, if any."""
    for connection in _routes(None, False, True):
        capability = llm_provider_capability(connection_provider(connection))
        if capability and capability.supports_images:
            return connection
    return None


def model_route_available(
    *, role: str | None = None, public: bool = False, observed: bool = False
) -> bool:
    """Check the same role and privacy eligibility used for actual requests."""
    for connection in _routes(role, public):
        health = route_status(connection)
        if (
            not observed or health["state"] != "unobserved"
        ) and ProviderHealthStore.can_admit_work(health):
            return True
    return False


def _worth_failing_over(exc: Exception) -> bool:
    """Retry another route for provider unavailability, not rejected input."""
    if isinstance(exc, ConnectionWithdrawn):
        return True
    if exceeds_context_window(exc):
        return True  # A connection with a longer window can take it.
    cause = provider_failure_cause(exc)
    if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code in {
        401,
        403,
        404,
        410,
    }:
        return True  # This connection, model, or endpoint is unavailable.
    return retryable_provider_failure(exc)


def _observed_route_seconds(route, role, model, images) -> int | None:
    """How long this route typically takes to answer, timeouts included; None
    when unknown or when fewer than half its recent calls answered, so no
    time is held back for a fallback that probably will not answer."""
    health = route_status(route, (route.vision_model if images else route.model))
    if not ProviderHealthStore.can_admit_work(health):
        return None
    typical = typical_seconds(recent_attempts(health))
    return math.ceil(typical) if typical and math.isfinite(typical) else None


def _has_room(route, images: bool) -> bool:
    """A connection that can take a request now: admitted by its health and
    with a free slot under its own "Requests at once"."""
    if route is None:
        return False
    health = route_status(route, route.vision_model if images else route.model)
    return (
        ProviderHealthStore.can_admit_work(health) and not _limiter_for(route).is_full()
    )


def _likely_first(
    routes, budget: float, images: bool, *, waiting_on: bool = True
) -> list:
    """Routes likely to answer within ``budget`` first, in the owner's order;
    then those more likely to time out than to answer, also in his order.

    Prophet reads its own record here instead of waiting for someone to
    reorder the list: on 2026-12-08 two connections fourth and fifth in line
    answered 7 of their last 50 requests each and took the rest of every job
    that reached them, while a later one answered most of its requests. A
    moved route is still tried when time remains, which is also how it shows
    that it has recovered. The model chosen in Chat keeps its place.
    """
    if len(routes) < 2:
        return routes
    choice = chosen_route.get()
    likely, unlikely = [], []
    for route in routes:
        if route is None or (choice and route.name == choice):
            likely.append(route)
            continue
        health = route_status(route, route.vision_model if images else route.model)
        chance = finish_probability(recent_attempts(health), budget)
        (unlikely if chance is not None and chance < 0.5 else likely).append(route)
    if not waiting_on and not choice:
        # Work nobody is waiting on does not queue behind a busy connection
        # while a later one has room: it takes the first in the owner's order
        # that can start now, and waits in his order only when all are busy.
        room = [_has_room(route, images) for route in likely]
        likely = [route for route, free in zip(likely, room) if free] + [
            route for route, free in zip(likely, room) if not free
        ]
    return likely + unlikely


async def _with_failover(
    call,
    *,
    role: str | None,
    public: bool,
    allowed: bool = True,
    images: bool = False,
    input_chars: int | None = None,
    model: str | None = None,
    provider_override: str | None = None,
    timeout_seconds: int | None = None,
    can_retry: Callable[[], bool] | None = None,
    reserve_for_fallback: bool = True,
    route_eligible: Callable[[Any], bool] | None = None,
):
    """Try each connection that takes this kind of work (``call(connection)``)
    in the owner's order, moving on when one is cooling down or rate-limited. Each has its own health circuit and rate
    limiter. One record covers each route, including any retries within it.
    An explicit provider bypasses the configured fallback order."""
    from investos.db import release_idle_sessions

    # A model can take minutes: the caller's read-only transactions should
    # not hold database connections meanwhile.
    await release_idle_sessions()
    last: Exception | None = None
    budget = (
        timeout_seconds
        or settings.LLM_TIMEOUT_SECONDS
        or settings.CODEX_TIMEOUT_SECONDS
    )
    deadline = time.monotonic() + budget
    withdrawals_seen = withdrawals_so_far()
    routes = _routes(role, public, images) if allowed else [None]
    if not routes:
        raise LLMProviderCooldownError(
            "No model is set up for this work. Add one in Settings → Models."
        )
    if route_eligible is not None:
        routes = [route for route in routes if route_eligible(route)]
        if not routes:
            raise RuntimeError("No enabled model can choose tools for this request.")
    # Work judged by progress has no total to share out: each connection gets
    # the full limit since its last token, and is ranked by whether it
    # answers at all rather than by how soon.
    by_progress = _judged_by_progress(budget)
    if allowed:
        routes = _likely_first(
            routes,
            math.inf if by_progress else budget,
            images,
            waiting_on=_interactive_call.get() or _probe_call.get(),
        )
    observed = (
        [_observed_route_seconds(route, role, model, images) for route in routes]
        if reserve_for_fallback and len(routes) > 1
        else [None] * len(routes)
    )
    caller = _requested_by.get() or _calling_function()
    recorded_role = "health_check" if _probe_call.get() else role
    served_by.set(None)
    answered_by.set(None)
    answered_call.set(None)
    for index, route in enumerate(routes):
        if route is not None and withdrawn_since(route.name, withdrawals_seen):
            # Switched off, removed or repointed after this work chose its
            # connections: it no longer takes work.
            continue
        attempt_timeout = timeout_seconds
        remaining = int(deadline - time.monotonic())
        if last is not None and not by_progress:
            attempt_timeout = remaining
            if attempt_timeout < 1:
                raise last
        typical = None if by_progress else observed[index]
        if typical is not None:
            for fallback in observed[index + 1 :]:
                if fallback is None:
                    continue
                # Leave room for the previous attempt's receipt before the next dispatch.
                available = remaining - fallback - MODEL_HISTORY_WRITE_TIMEOUT_SECONDS
                if available >= typical:
                    attempt_timeout = int(available)
                    break
        # An explicit provider (a health check, or a named recovery provider)
        # runs as route None under the connection already active, if any.
        token = active_connection.set(route) if route is not None else None
        resolved_token = _resolved_model.set(None)
        started_at = datetime.now(UTC)
        started = time.monotonic()
        call_id = uuid.uuid4()
        result = None
        outcome = "cancelled"
        identity = None
        try:
            try:
                identity = _route_identity(
                    route, role, model, provider_override, images
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Model identity not recorded: %s", type(exc).__name__
                )
            with model_work(
                identity[0] if identity else None,
                job=work_for.get(),
                role=recorded_role,
            ) as running:
                while True:
                    try:
                        result = await call(route, attempt_timeout)
                        break
                    except asyncio.CancelledError:
                        # Switched off while running: move on, as from a
                        # provider that failed. Any other cancellation stands.
                        if running is not None and running.stopped_by_withdrawal():
                            raise ConnectionWithdrawn(
                                f"{running.connection_name} was switched off "
                                "while this call ran"
                            ) from None
                        raise
                    except Exception as exc:
                        # The provider asked for fewer at once and this
                        # connection's limit came down: wait for a slot here
                        # rather than move the work to a later model.
                        if not too_many_at_once(exc) or time.monotonic() >= deadline:
                            raise
                        await asyncio.sleep(random.uniform(0.5, 2.0))
            outcome = "ok"
            if route is not None:
                _limiter_for(route).answered()
            return result
        except asyncio.CancelledError:
            deadline_error = expired_request_deadline_error()
            if deadline_error is not None:
                outcome = deadline_error.__name__
            raise
        except Exception as exc:
            outcome = _outcome_code(exc)
            if (
                not allowed
                or (can_retry is not None and not can_retry())
                or not _worth_failing_over(exc)
            ):
                raise
            last = exc
        finally:
            try:
                if outcome != "cancelled" and identity is not None:
                    identity = (*identity[:2], _resolved_model.get() or identity[2])
                    if outcome == "ok":
                        served_by.set(identity[0])
                        answered_by.set(identity)
                        answered_call.set(call_id)
                        tally = models_answered.get()
                        if tally is not None:
                            tally.setdefault(tuple(identity), []).append(str(call_id))
                    await _record_model_call(
                        call_id,
                        identity,
                        recorded_role,
                        caller,
                        work_for.get(),
                        started_at,
                        int((time.monotonic() - started) * 1000),
                        outcome,
                        input_chars,
                        result,
                    )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Model identity not recorded: %s", type(exc).__name__
                )
            finally:
                _resolved_model.reset(resolved_token)
                if token is not None:
                    active_connection.reset(token)
    if last is None:
        raise LLMProviderCooldownError(
            "Every model for this work was switched off before it could answer."
        )
    raise last


# The Prophet function that wrote the model call, set by ``_names_its_caller``.
_requested_by: ContextVar[str | None] = ContextVar(
    "model_call_requested_by", default=None
)


def _names_its_caller(function):
    """Name the caller where the call is written, not where it runs.

    ``asyncio.wait_for`` and ``asyncio.gather`` run a call in a new task, and
    that task's stack ends at the event loop, not at the code that asked. The
    call expression itself is evaluated in the asking frame, so the name is
    taken there. A call made inside another model call keeps the outer name.
    """

    @wraps(function)
    def start(*args, **kwargs):
        caller = _calling_function()

        async def run():
            token = _requested_by.set(_requested_by.get() or caller)
            try:
                return await function(*args, **kwargs)
            finally:
                _requested_by.reset(token)

        return run()

    return start


def _calling_function() -> str | None:
    """The Prophet function that asked for this model call, e.g.
    "services.briefing.refresh_briefing"."""
    frame = sys._getframe(1)
    while frame is not None:
        module = frame.f_globals.get("__name__", "")
        if not module.startswith(_MODEL_LAYER):
            return f"{module.removeprefix('investos.')}.{frame.f_code.co_name}"
        frame = frame.f_back
    return None


# The model layer's own wrappers, skipped when naming who asked.
_MODEL_LAYER = (
    "investos.core.llm",
    "investos.core.provider_health",
    "asyncio",
    "contextlib",
    "functools",
)


def _outcome_code(exc: BaseException) -> str:
    """Why a model did not answer, short enough to group by."""
    from investos.core.provider_health import provider_failure_cause

    if isinstance(exc, ConnectionWithdrawn):
        return "withdrawn"
    cause = provider_failure_cause(exc) or exc
    if isinstance(cause, httpx.HTTPStatusError):
        return f"http_{cause.response.status_code}"
    return type(cause).__name__


def _route_identity(
    route, role, model, provider_override, images
) -> tuple[str | None, str, str | None]:
    from investos.services.runtime_settings import RuntimeSettingsStore

    connection = active_connection.get()
    adapter = (
        connection_provider(route)
        if route is not None
        else normalize_llm_provider(provider_override or _runtime_llm_provider())
    )
    kind = connection.provider if connection is not None else adapter
    configured = (
        (route.vision_model if images else route.model) if route is not None else model
    )
    requested = configured or None
    if not requested and adapter == "nvidia_nim":
        runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
        requested = runtime.hosted_model or settings.NVIDIA_MODEL
    if not requested and adapter == "codex_cli":
        requested = settings.CODEX_MODEL or None
    if not requested and adapter == "ollama":
        requested = _ollama_requested_model()
    return (
        connection.name if connection is not None else None,
        kind,
        requested,
    )


async def _record_model_call(
    call_id,
    identity,
    role,
    caller,
    job,
    started_at,
    duration_ms,
    outcome,
    input_chars,
    result,
):
    """Write one ledger row. Best effort: recording never breaks a model call."""
    try:
        from investos.db import async_session_maker
        from investos.models.model_call import ModelCall

        connection, provider, model = identity
        output_chars = (
            len(json.dumps(result, ensure_ascii=False, default=str))
            if result is not None
            else None
        )
        async with (
            asyncio.timeout(MODEL_HISTORY_WRITE_TIMEOUT_SECONDS),
            async_session_maker() as session,
        ):
            session.add(
                ModelCall(
                    id=call_id,
                    started_at=started_at,
                    duration_ms=duration_ms,
                    caller=caller,
                    job=job,
                    role=role,
                    connection=connection,
                    provider=provider,
                    model=model,
                    outcome=outcome,
                    input_chars=input_chars,
                    output_chars=output_chars,
                )
            )
            await session.commit()
    except Exception as exc:  # Best effort: the call's own result stands.
        logging.getLogger(__name__).warning(
            "Model call not recorded: %s", type(exc).__name__
        )


async def record_answer_checks(call_id: uuid.UUID | None, checks: dict) -> None:
    """Add what Prophet's own checks found in an answer to the record of the
    model call that gave it, e.g. {"relationships": {"proposed": 9,
    "kept": 6, "rejected": 3}}. Settings shows the share kept per connection.
    Best effort, like the record itself."""
    if call_id is None or not checks:
        return
    try:
        from investos.db import async_session_maker
        from investos.models.model_call import ModelCall

        async with (
            asyncio.timeout(MODEL_HISTORY_WRITE_TIMEOUT_SECONDS),
            async_session_maker() as session,
        ):
            call = await session.get(ModelCall, call_id)
            if call is None:
                return
            call.checks = {**(call.checks or {}), **checks}
            await session.commit()
    except Exception as exc:  # Best effort: the work's own result stands.
        logging.getLogger(__name__).warning(
            "Answer checks not recorded: %s", type(exc).__name__
        )


def with_current_date(system_prompt: str) -> str:
    """Tell the model today's date before anything else.

    A model knows only its training years. Without the date, "latest results"
    became "2024 2025" in research queries on 2026-12-01, and "recent" or
    "this year" meant whatever the model last saw.
    """
    today = datetime.now(UTC).date().isoformat()
    return (
        f"Today's date is {today} (UTC). Read 'latest', 'recent', 'current' and "
        "'this year' against it, and use its year when you name periods or write "
        "search queries.\n\n"
        f"{system_prompt}"
    )


@_names_its_caller
async def call_llm_json(
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    model: str | None = None,
    timeout_seconds: int | None = None,
    provider_override: str | None = None,
    on_chunk: Callable[[str], Awaitable[None]] | None = None,
    images: list[str] | None = None,
    role: str | None = None,
    public: bool = False,
) -> dict[str, Any]:
    """A structured model call, failing over to extra connections (#299).

    ``public`` says the prompt holds only public material; without it, only
    connections allowed private context are tried.

    Eligible connections are tried in the configured order. A provider-side
    failure can move work to the next route within the caller's time budget.
    """
    emitted = False

    async def forward_chunk(chunk: str) -> None:
        nonlocal emitted
        if on_chunk is not None:
            emitted = True
            await on_chunk(chunk)

    request = dict(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        schema=schema,
        on_chunk=forward_chunk if on_chunk is not None else None,
        images=images,
    )

    async def call(connection, attempt_timeout):
        if connection is None:  # an explicit provider, outside the order
            return await _call_llm_json_once(
                **request,
                model=model,
                provider_override=provider_override,
                role=role,
                timeout_seconds=attempt_timeout,
            )
        return await _call_llm_json_once(
            **request,
            model=(connection.vision_model if images else connection.model) or None,
            provider_override=connection_provider(connection),
            role=role,
            timeout_seconds=attempt_timeout,
        )

    # An explicit provider choice is not overridden. Image work fails over only
    # to connections that name an image model.
    return await _with_failover(
        call,
        role=role,
        public=public,
        allowed=not provider_override,
        images=bool(images),
        input_chars=len(system_prompt) + len(user_prompt),
        model=model,
        provider_override=provider_override,
        timeout_seconds=timeout_seconds,
        can_retry=lambda: not emitted,
        reserve_for_fallback=on_chunk is None,
    )


@guarded_provider_call
async def call_llm_json_streaming(
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    on_chunk: Callable[[str], Awaitable[None]],
    model: str | None = None,
    timeout_seconds: int | None = None,
    provider_override: str | None = None,
    role: str | None = None,
) -> dict[str, Any]:
    from investos.db import release_idle_sessions

    await release_idle_sessions()
    provider = normalize_llm_provider(provider_override or _runtime_llm_provider())
    capability = _assert_llm_provider_allowed(provider)
    timeout = (
        timeout_seconds
        or settings.LLM_TIMEOUT_SECONDS
        or settings.CODEX_TIMEOUT_SECONDS
    )
    if not capability.supports_streaming:
        raise RuntimeError(f"Streaming not supported for provider: {provider}")

    if provider == "nvidia_nim":
        return await _call_nvidia_json_streaming(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            on_chunk=on_chunk,
            model=model,
            timeout_seconds=timeout,
        )
    if provider == "ollama":
        return await _call_ollama_json_streaming(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=schema,
            on_chunk=on_chunk,
            model=model,
            timeout_seconds=timeout,
        )

    raise RuntimeError(f"Streaming not supported for provider: {provider}")


def _runtime_llm_provider() -> str:
    try:
        from investos.services.runtime_settings import RuntimeSettingsStore

        provider = hosted_runtime(RuntimeSettingsStore.load().llm).provider
        if provider:
            return provider.strip().lower()
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning(
            "Runtime LLM provider settings fallback used: %s",
            compact_exception_message(exc),
        )
        pass
    return normalize_llm_provider(settings.LLM_PROVIDER or "nvidia_nim")


def _assert_llm_provider_allowed(provider: str):
    capability = llm_provider_capability(provider)
    if capability is None:
        raise RuntimeError(f"Unsupported LLM provider: {provider}")
    if capability.is_local and not local_models_allowed():
        raise RuntimeError(
            "Local models are off. Turn on Allow local models to use them."
        )
    return capability


def _ollama_base_url() -> str:
    try:
        from investos.services.runtime_settings import RuntimeSettingsStore

        endpoint = hosted_runtime(RuntimeSettingsStore.load().llm)
        base_url = endpoint.hosted_base_url if endpoint.provider == "ollama" else None
    except Exception:
        base_url = None
    if not base_url:
        base_url = settings.OLLAMA_BASE_URL
    return str(base_url).rstrip("/").removesuffix("/v1")


def _ollama_requested_model(model: str | None = None) -> str | None:
    try:
        from investos.services.runtime_settings import RuntimeSettingsStore

        endpoint = hosted_runtime(RuntimeSettingsStore.load().llm)
        runtime_model = endpoint.hosted_model if endpoint.provider == "ollama" else None
    except Exception:
        runtime_model = None
    return model or runtime_model or settings.OLLAMA_MODEL


async def verify_llm_readiness() -> tuple[bool, str]:
    return await verify_llm_provider_readiness(_runtime_llm_provider())


async def verify_llm_provider_readiness(provider: str) -> tuple[bool, str]:
    provider = normalize_llm_provider(provider)
    capability = llm_provider_capability(provider)
    if capability is None:
        return False, f"Unknown provider: {provider}"
    if capability.is_local and not local_models_allowed():
        return False, "Local models are off. Turn on Allow local models to use them."
    try:
        ProviderHealthStore.require_available(provider)
        if provider == "codex_cli":
            remaining = _cooldown_remaining("codex_cli")
            if remaining > 0:
                return (
                    False,
                    f"Codex CLI recovery is cooling down for {remaining:.0f}s after a non-retryable failure.",
                )
            executable = shutil.which(settings.CODEX_BIN) or settings.CODEX_BIN
            if (
                not Path(executable).exists()
                and shutil.which(settings.CODEX_BIN) is None
            ):
                return False, f"Codex CLI executable not found: {settings.CODEX_BIN}"
            process = await run_process(executable, "--help", timeout=5)
            if process.returncode == 0:
                return True, "Codex CLI is ready."
            return False, (
                f"Codex CLI returned {process.returncode}: "
                f"{_summarize_process_stderr(process.stderr.decode(errors='ignore'))}"
            )

        if provider == "claude_code":
            executable = shutil.which(settings.CLAUDE_CODE_BIN)
            if executable is None:
                return False, "The Claude Code command line is not installed here."
            process = await run_process(executable, "--version", timeout=10)
            if process.returncode == 0:
                return True, "Claude Code is ready."
            return False, (
                f"Claude Code returned {process.returncode}: "
                f"{_summarize_process_stderr(process.stderr.decode(errors='ignore'))}"
            )

        if provider == "ollama":
            async with httpx.AsyncClient(
                verify=shared_ssl_context(), base_url=_ollama_base_url(), timeout=5
            ) as client:
                installed = await _resolve_ollama_model(
                    client, _ollama_requested_model()
                )
                return (
                    True,
                    f"Ollama model {installed} is installed. Generation is verified separately by the shared probe.",
                )

        if provider == "nvidia_nim":
            remaining = _cooldown_remaining("nvidia_nim")
            if remaining > 0:
                return False, f"NVIDIA NIM is cooling down for {remaining:.0f}s."
            from investos.services.runtime_settings import RuntimeSettingsStore

            runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
            if not runtime.api_key and endpoint_needs_key(runtime.hosted_base_url):
                return False, "NVIDIA API key is missing."
            base_url = (runtime.hosted_base_url or settings.NVIDIA_BASE_URL).rstrip("/")
            async with httpx.AsyncClient(
                verify=shared_ssl_context(), timeout=5
            ) as client:
                response = await client.get(
                    f"{base_url}/models",
                    headers=_auth_headers(runtime.api_key),
                )
                if response.status_code == 200:
                    return (
                        True,
                        "NVIDIA NIM API is reachable. Generation is verified separately by the shared probe.",
                    )
                return (
                    False,
                    f"NVIDIA NIM error {response.status_code}: {response.text[:100]}",
                )

        return False, f"Provider adapter is not implemented: {provider}"
    except Exception as exc:
        return False, f"Connection failed: {str(exc)}"


async def _call_codex_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    model: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    prompt = (
        "You are the LLM layer for Prophet. "
        "Return only valid JSON that matches the provided schema.\n\n"
        f"System instructions:\n{with_current_date(system_prompt)}\n\n"
        f"User task:\n{user_prompt}\n"
    )
    cmd = [
        settings.CODEX_BIN,
        "exec",
        "--skip-git-repo-check",
        "--ephemeral",
        "--sandbox",
        settings.CODEX_SANDBOX,
    ]
    if model or settings.CODEX_MODEL:
        cmd.extend(["--model", model or settings.CODEX_MODEL])

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", delete=False
    ) as schema_file:
        json.dump(schema, schema_file)
        schema_path = schema_file.name
    with tempfile.NamedTemporaryFile(
        mode="w+", suffix=".json", delete=False
    ) as output_file:
        output_path = output_file.name

    cmd.extend(
        ["--output-schema", schema_path, "--output-last-message", output_path, "-"]
    )

    process = await run_process(
        *cmd,
        input=prompt.encode("utf-8"),
        timeout=timeout_seconds,
        cwd=str(REPO_ROOT),
    )
    stdout_bytes, stderr_bytes = process.stdout, process.stderr
    stdout_text = stdout_bytes.decode("utf-8", errors="ignore")
    stderr_text = stderr_bytes.decode("utf-8", errors="ignore")

    try:
        output_text = Path(output_path).read_text()
    except FileNotFoundError:
        output_text = stdout_text

    Path(schema_path).unlink(missing_ok=True)
    Path(output_path).unlink(missing_ok=True)

    if process.returncode != 0:
        raise CodexCLIFailedError(exit_code=process.returncode, stderr_text=stderr_text)

    try:
        return _extract_json_object(output_text, provider_name="Codex CLI")
    except Exception as exc:
        raise RuntimeError(
            "Codex CLI returned non-JSON output. "
            f"stdout_chars={len(stdout_text)} stderr={_summarize_process_stderr(stderr_text)}"
        ) from exc


class ClaudeCodeFailedError(RuntimeError):
    """The Claude Code command line exited with an error or reported one."""


def _claude_code_result(stdout_text: str) -> dict[str, Any]:
    """The schema-checked answer from `claude -p --output-format json
    --json-schema`, which arrives in `structured_output`. Its absence is a
    failure, for example a declined request (code.claude.com/docs/en/headless,
    read 2026-12-02; verified with a real call the same day)."""
    envelope = json.loads(stdout_text)
    if not isinstance(envelope, dict):
        raise ClaudeCodeFailedError("Claude Code returned no result object.")
    if envelope.get("is_error"):
        raise ClaudeCodeFailedError(
            f"Claude Code reported an error ({envelope.get('subtype') or 'unknown'})."
        )
    structured = envelope.get("structured_output")
    if not isinstance(structured, dict):
        raise ClaudeCodeFailedError(
            f"Claude Code returned no structured answer ({envelope.get('subtype') or 'unknown'})."
        )
    return structured


async def _call_claude_code_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    model: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    """One answer from the Claude Code command line signed in on this
    computer. No tools, no MCP servers, no project or user settings: it
    answers from what it is given and touches nothing here. The session is not
    saved. `--bare` is not used because it skips the signed-in login."""
    cmd = [
        settings.CLAUDE_CODE_BIN,
        "-p",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(schema),
        "--system-prompt",
        with_current_date(system_prompt),
        "--tools",
        "",
        "--disallowedTools",
        "mcp__*",
        "--strict-mcp-config",
        "--setting-sources",
        "local",
        "--no-session-persistence",
    ]
    if model:
        cmd.extend(["--model", model])
    # A fresh directory prevents settings or hooks from a previous call
    # or the Prophet checkout from being loaded.
    with tempfile.TemporaryDirectory(prefix="prophet-claude-code-") as workdir:
        process = await run_process(
            *cmd,
            input=user_prompt.encode("utf-8"),
            timeout=timeout_seconds,
            cwd=workdir,
        )
    stdout_text = process.stdout.decode("utf-8", errors="ignore")
    stderr_text = process.stderr.decode("utf-8", errors="ignore")
    if process.returncode != 0:
        raise ClaudeCodeFailedError(
            f"Claude Code exited with {process.returncode}: "
            f"{_summarize_process_stderr(stderr_text)}"
        )
    try:
        return _claude_code_result(stdout_text)
    except ClaudeCodeFailedError:
        raise
    except Exception as exc:
        raise RuntimeError(
            "Claude Code returned output that is not the expected JSON. "
            f"stdout_chars={len(stdout_text)} stderr={_summarize_process_stderr(stderr_text)}"
        ) from exc


async def _call_ollama_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    model: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    async with httpx.AsyncClient(
        verify=shared_ssl_context(),
        base_url=_ollama_base_url(),
        timeout=timeout_seconds,
    ) as client:
        request_model = await _resolve_ollama_model(
            client, _ollama_requested_model(model)
        )
        _resolved_model.set(request_model)
        # Streamed, so each token shows the model is working (see
        # note_model_progress); one JSON object per line.
        async with client.stream(
            "POST",
            "/api/generate",
            json={
                "model": request_model,
                "system": (
                    "You are the LLM layer for Prophet. "
                    "Return only valid JSON that matches the provided schema.\n\n"
                    f"{with_current_date(system_prompt)}"
                ),
                "prompt": user_prompt,
                "format": schema,
                "stream": True,
                **llm_structured_request_options("ollama", request_model),
                # No num_predict: Ollama's documented default is "-1,
                # infinite generation", so a thinking model finishes its
                # answer; the request's time limit still bounds it. No
                # temperature: the model's own sampling settings apply.
            },
        ) as response:
            if response.status_code >= 400:
                await response.aread()
            response.raise_for_status()
            pieces: list[str] = []
            tail: deque[str] = deque(maxlen=REPETITION_WINDOW)
            payload: dict[str, Any] = {}
            async for line in response.aiter_lines():
                try:
                    chunk = json.loads(line) if line.strip() else None
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                note_model_progress()
                piece = chunk.get("response")
                if isinstance(piece, str):
                    pieces.append(piece)
                for key in ("thinking", "response"):
                    if isinstance(chunk.get(key), str) and chunk[key]:
                        tail.append(chunk[key])
                        break
                if chunk.get("done"):
                    payload = chunk
    raw_text = _normalize_llm_text("".join(pieces))
    raw_text = _require_generated_content(
        raw_text,
        finish_reason="length" if payload.get("done_reason") == "length" else "stop",
        usage={"completion_tokens": payload.get("eval_count")},
        max_tokens=None,
        stream_tail=tail,
    )
    try:
        return _validate_json_response(
            _extract_json_object(raw_text, provider_name="Ollama"),
            schema=schema,
            provider_name="Ollama",
        )
    except Exception as exc:
        raise StructuredGenerationError("schema_mismatch") from exc


# NOTE: retries live at the network layer (_nvidia_chat_json_text). This
# function must NOT also be retry-decorated, or a single logical request
# fans out to outer*inner attempts and amplifies the 429 storm.
async def _call_nvidia_json(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    model: str | None,
    timeout_seconds: int,
    images: list[str] | None = None,
) -> dict[str, Any]:
    from investos.services.runtime_settings import RuntimeSettingsStore

    runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
    if not runtime.api_key and endpoint_needs_key(runtime.hosted_base_url):
        raise RuntimeError("NVIDIA NIM API key is not configured.")

    request_model = model or runtime.hosted_model or settings.NVIDIA_MODEL
    _resolved_model.set(request_model)
    base_url = (runtime.hosted_base_url or settings.NVIDIA_BASE_URL).rstrip("/")
    schema_instruction, schema_fields = _hosted_schema_request(schema)
    payload = {
        "model": request_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are the LLM layer for Prophet. "
                    "Return only valid JSON that matches the provided schema.\n\n"
                    f"{with_current_date(system_prompt)}{schema_instruction}"
                ),
            },
            {
                "role": "user",
                "content": (
                    (
                        [{"type": "text", "text": user_prompt}]
                        + [
                            {"type": "image_url", "image_url": {"url": url}}
                            for url in images
                        ]
                    )
                    if images
                    else user_prompt
                ),
            },
        ],
        **(await _output_cap(base_url, request_model, runtime.api_key)),
        "stream": False,
        **schema_fields,
        **llm_structured_request_options(_hosted_format_provider(), request_model),
    }
    _apply_reasoning_effort(payload, base_url)

    async with httpx.AsyncClient(
        verify=shared_ssl_context(), timeout=timeout_seconds
    ) as client:
        raw_text = await _nvidia_chat_json_text(
            client=client,
            base_url=base_url,
            api_key=runtime.api_key,
            payload=payload,
            timeout_seconds=timeout_seconds,
        )
        try:
            return _validate_json_response(
                _extract_json_object(raw_text, provider_name="NVIDIA NIM"),
                schema=schema,
                provider_name="NVIDIA NIM",
            )
        except Exception as exc:
            if _probe_call.get():
                raise StructuredGenerationError("schema_mismatch") from exc
            import logging

            logging.getLogger(__name__).warning(
                "NVIDIA NIM returned malformed JSON; attempting repair: %s",
                compact_exception_message(exc),
            )

            repair_payload = {
                "model": request_model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You repair malformed model output into strict JSON. "
                            "Return only a valid JSON object that matches the provided schema."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            "The previous response did not parse as JSON.\n\n"
                            f"Schema:\n{json.dumps(schema, ensure_ascii=False)}\n\n"
                            f"Malformed output:\n{raw_text}"
                        ),
                    },
                ],
                **(await _output_cap(base_url, request_model, runtime.api_key)),
                "stream": False,
                **schema_fields,
                **llm_structured_request_options(
                    _hosted_format_provider(), request_model
                ),
            }
            repaired_text = await _nvidia_chat_json_text(
                client=client,
                base_url=base_url,
                api_key=runtime.api_key,
                payload=repair_payload,
                timeout_seconds=timeout_seconds,
            )
            try:
                return _validate_json_response(
                    _extract_json_object(
                        repaired_text, provider_name="NVIDIA NIM repair"
                    ),
                    schema=schema,
                    provider_name="NVIDIA NIM repair",
                )
            except Exception as repair_exc:
                raise StructuredGenerationError("schema_mismatch") from repair_exc


@_names_its_caller
async def call_llm_tools(
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    model: str | None = None,
    timeout_seconds: int | None = None,
    role: str | None = None,
    public: bool = False,
) -> dict[str, Any]:
    """A tool-choosing model call, failing over like ``call_llm_json``."""

    def supports_tools(connection):
        return connection_provider(connection) == "nvidia_nim"

    async def call(connection, attempt_timeout):
        return await _call_llm_tools_once(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tools=tools,
            model=connection.model,
            timeout_seconds=attempt_timeout,
            role=role,
            provider_override="nvidia_nim",
        )

    return await _with_failover(
        call,
        role=role,
        public=public,
        input_chars=len(system_prompt) + len(user_prompt),
        model=model,
        timeout_seconds=timeout_seconds,
        route_eligible=supports_tools,
    )


@guarded_provider_call
async def _call_llm_tools_once(
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    model: str | None = None,
    timeout_seconds: int | None = None,
    role: str | None = None,
    provider_override: str | None = None,
) -> dict[str, Any]:
    provider = provider_override or _runtime_llm_provider()
    timeout = (
        timeout_seconds
        or settings.LLM_TIMEOUT_SECONDS
        or settings.CODEX_TIMEOUT_SECONDS
    )
    if provider == "nvidia_nim":
        return await _call_nvidia_tools(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tools=tools,
            model=model,
            timeout_seconds=timeout,
        )
    # Fallback to JSON mode if tools aren't supported by the provider
    # but the agent will have to handle this fallback gracefully.
    raise RuntimeError(
        f"Tool calling is not yet implemented for LLM_PROVIDER={provider}"
    )


@retry_with_backoff(max_retries=4, base_delay=1.0)
async def _call_nvidia_tools(
    *,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    model: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    from investos.services.runtime_settings import RuntimeSettingsStore

    runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
    if not runtime.api_key and endpoint_needs_key(runtime.hosted_base_url):
        raise RuntimeError("NVIDIA NIM API key is not configured for tool calling.")

    request_model = model or runtime.hosted_model or settings.NVIDIA_MODEL
    _resolved_model.set(request_model)
    base_url = (runtime.hosted_base_url or settings.NVIDIA_BASE_URL).rstrip("/")
    payload = {
        "model": request_model,
        "messages": [
            {"role": "system", "content": with_current_date(system_prompt)},
            {"role": "user", "content": user_prompt},
        ],
        "tools": tools,
        "tool_choice": "auto",
        **(await _output_cap(base_url, request_model, runtime.api_key)),
        "stream": False,
    }

    async with httpx.AsyncClient(
        verify=shared_ssl_context(), timeout=timeout_seconds
    ) as client:
        payload = _within_named_limit(base_url, payload)
        while True:
            async with _limiter_for_call().admission(
                check=_nvidia_admission_check(request_model)
            ):
                response = await client.post(
                    f"{base_url}/chat/completions",
                    headers={
                        **_auth_headers(runtime.api_key),
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            resend = _payload_to_resend(base_url, payload, response)
            if resend is None:
                break
            payload = resend
        response.raise_for_status()
        body = response.json()
        choices = body.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise RuntimeError("NVIDIA NIM returned no choices for tool call.")

        return choices[0].get("message") or {}


@retry_with_backoff(max_retries=4, base_delay=1.0)
async def _nvidia_chat_json_text(
    *,
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout_seconds: int | None = None,
) -> str:
    # Streamed, so each token (reasoning included) shows the model is working;
    # see note_model_progress. A server that answers in one piece instead is
    # read the same way as before.
    # A refusal the request can be fitted to (see _payload_to_resend) is sent
    # again at once, so it neither fails the work nor pauses the connection.
    payload = _within_named_limit(base_url, payload)
    limiter = _limiter_for_call()
    await _read_local_window(client, base_url, api_key, limiter)
    prompt_chars = _prompt_chars(payload)
    while True:
        request = {**payload, "stream": True}
        if limiter.window is not None:
            # Token counts teach the window budget what requests cost.
            request["stream_options"] = {"include_usage": True}
        async with limiter.admission(
            check=_nvidia_admission_check(payload.get("model")),
            cost=limiter.window_cost(prompt_chars),
        ):
            async with client.stream(
                "POST",
                f"{base_url}/chat/completions",
                headers={
                    **_auth_headers(api_key),
                    "Content-Type": "application/json",
                },
                json=request,
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    resend = _payload_to_resend(base_url, payload, response)
                    if resend is not None:
                        payload = resend
                        continue
                    response.raise_for_status()
                if "text/event-stream" in response.headers.get("content-type", ""):
                    content, finish_reason, usage, facts = await _read_chat_stream(
                        response
                    )
                    limiter.learn(prompt_chars, usage)
                    return _require_generated_content(
                        _normalize_llm_text(content),
                        finish_reason=finish_reason,
                        usage=usage,
                        max_tokens=payload.get("max_tokens"),
                        **facts,
                    )
                await response.aread()
        break
    body = response.json()
    if not isinstance(body, dict):
        raise StructuredGenerationError("invalid_envelope")
    choices = body.get("choices") or []
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise StructuredGenerationError("invalid_envelope")
    message = choices[0].get("message") or {}
    if not isinstance(message, dict):
        raise StructuredGenerationError("invalid_envelope")
    return _require_generated_content(
        _normalize_llm_text(message.get("content")),
        finish_reason=choices[0].get("finish_reason"),
        usage=body.get("usage"),
        max_tokens=payload.get("max_tokens"),
    )


def _prompt_chars(payload: dict[str, Any]) -> int:
    return sum(
        len(message.get("content") or "")
        for message in payload.get("messages") or []
        if isinstance(message, dict) and isinstance(message.get("content"), str)
    )


async def _read_local_window(
    client: httpx.AsyncClient, base_url: str, api_key: str, limiter: AsyncRateLimiter
) -> None:
    """Read the window and slots a server on this computer reports for itself
    (llama-server's /props), so how much runs at once follows the server as it
    was started rather than a number kept in step by hand. Read again every
    WINDOW_READ_SECONDS, which also notices a restart with other settings."""
    connection = active_connection.get()
    if connection is None or not connection_is_local(connection):
        return
    now = time.monotonic()
    if (
        limiter.window_read_at is not None
        and now - limiter.window_read_at < WINDOW_READ_SECONDS
    ):
        return
    limiter.window_read_at = now
    root = re.sub(r"/v1/?$", "", base_url.rstrip("/"))
    try:
        response = await client.get(
            f"{root}/props", headers=_auth_headers(api_key), timeout=5.0
        )
        props = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return  # not a server that reports its window: admitted by count
    if not isinstance(props, dict):
        return
    generation = props.get("default_generation_settings") or {}
    tokens = generation.get("n_ctx") if isinstance(generation, dict) else None
    slots = props.get("total_slots")
    if isinstance(tokens, int) and tokens > 0 and isinstance(slots, int) and slots > 0:
        if (tokens, slots) != (limiter.window, limiter.ceiling):
            limiter.use_window(tokens, slots)


def _raise_streamed_failure(response, error: dict) -> None:
    """A server that fails a request after its answer began says so inside the
    stream. llama-server does this when requests together outgrow the window
    they share: it cancels each of them mid-answer (measured 2026-12-15). Read
    as the same failure at the start of a request, so a full window means
    fewer at once, and the request waits for a slot here instead of being
    read as an empty answer."""
    code = error.get("code")
    failed = httpx.Response(
        code if isinstance(code, int) and 400 <= code < 600 else 500,
        json={"error": error},
        request=response.request,
    )
    if shared_window_full(failed) and _limiter_for_call().ease_off(holding=True):
        raise _too_many_at_once_error(failed)
    raise httpx.HTTPStatusError(
        "The server failed the request while answering",
        request=response.request,
        response=failed,
    )


async def _read_chat_stream(response) -> tuple[str, str | None, dict | None, dict]:
    """The answer, finish reason, usage and stream facts from an OpenAI-style
    event stream.

    Every chunk that carries a delta, reasoning or answer, counts as progress.
    The last pieces are kept only to measure repetition if the answer fails."""
    content: list[str] = []
    finish_reason = None
    usage = None
    tail: deque[str] = deque(maxlen=REPETITION_WINDOW)
    chunks = 0
    async for line in response.aiter_lines():
        if not line.startswith(("data:", "error:")):
            continue
        data = line.split(":", 1)[1].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except ValueError:
            continue
        if not isinstance(chunk, dict):
            continue
        if isinstance(chunk.get("error"), dict):
            _raise_streamed_failure(response, chunk["error"])
        if isinstance(chunk.get("usage"), dict):
            usage = chunk["usage"]
        choices = chunk.get("choices") or []
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0] if isinstance(choices[0], dict) else {}
        finish_reason = choice.get("finish_reason") or finish_reason
        delta = choice.get("delta")
        if isinstance(delta, dict) and delta:
            note_model_progress()
            chunks += 1
            piece = delta.get("content")
            if isinstance(piece, str):
                content.append(piece)
            for key in ("reasoning_content", "reasoning", "content"):
                if isinstance(delta.get(key), str) and delta[key]:
                    tail.append(delta[key])
                    break
    return (
        "".join(content),
        finish_reason,
        usage,
        {"stream_tail": tail, "streamed_chunks": chunks},
    )


REPETITION_WINDOW = 2000
REPETITION_RUN = 8


def repeated_share(pieces) -> float | None:
    """The share of runs of REPETITION_RUN consecutive streamed pieces (about
    a token each) that already occurred earlier in ``pieces``."""
    pieces = list(pieces)
    runs = [
        tuple(pieces[i : i + REPETITION_RUN])
        for i in range(len(pieces) - REPETITION_RUN + 1)
    ]
    if not runs:
        return None
    return 1 - len(set(runs)) / len(runs)


def _require_generated_content(
    content,
    *,
    finish_reason=None,
    usage=None,
    max_tokens=None,
    stream_tail=None,
    streamed_chunks=None,
):
    if content and finish_reason != "length":
        return content
    usage = usage if isinstance(usage, dict) else {}
    detail = usage.get("completion_tokens_details") or {}
    raise StructuredGenerationError(
        "truncated_output" if finish_reason == "length" else "empty_content",
        finish_reason=finish_reason,
        content_chars=len(content),
        completion_tokens=usage.get("completion_tokens"),
        reasoning_tokens=(
            detail.get("reasoning_tokens") if isinstance(detail, dict) else None
        ),
        max_tokens=max_tokens,
        streamed_chunks=streamed_chunks,
        repeated_share=repeated_share(stream_tail) if stream_tail else None,
    )


async def _call_nvidia_json_streaming(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    on_chunk: Callable[[str], Awaitable[None]],
    model: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    from investos.services.runtime_settings import RuntimeSettingsStore

    runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
    request_model = model or runtime.hosted_model or settings.NVIDIA_MODEL
    _resolved_model.set(request_model)
    base_url = (runtime.hosted_base_url or settings.NVIDIA_BASE_URL).rstrip("/")
    schema_instruction, schema_fields = _hosted_schema_request(schema)

    payload = {
        "model": request_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    f"Return only valid JSON matching schema.\n\n"
                    f"{with_current_date(system_prompt)}{schema_instruction}"
                ),
            },
            {"role": "user", "content": user_prompt},
        ],
        **(await _output_cap(base_url, request_model, runtime.api_key)),
        "stream": True,
        **schema_fields,
        **llm_structured_request_options(_hosted_format_provider(), request_model),
    }

    full_text = ""
    last_reasoning = ""
    finish_reason = None
    usage = None
    _raise_if_provider_cooling_down("nvidia_nim", request_model)
    async with httpx.AsyncClient(
        verify=shared_ssl_context(), timeout=timeout_seconds
    ) as client:
        await _limiter_for_call().acquire(check=_nvidia_admission_check(request_model))
        try:
            payload = _within_named_limit(base_url, payload)
            async with client.stream(
                "POST",
                f"{base_url}/chat/completions",
                headers=_auth_headers(runtime.api_key),
                json=payload,
            ) as response:
                if response.status_code == 429:
                    await response.aread()
                    retry_after = provider_retry_seconds(response)
                    if retry_after is None and _limiter_for_call().ease_off(
                        holding=True
                    ):
                        raise _too_many_at_once_error(response)
                    _open_provider_cooldown(
                        "nvidia_nim",
                        retry_after or RATE_LIMIT_COOLDOWN_SECONDS,
                        request_model,
                    )
                if response.status_code == 500:
                    await response.aread()
                    if shared_window_full(response) and _limiter_for_call().ease_off(
                        holding=True
                    ):
                        raise _too_many_at_once_error(response)
                if response.status_code == 400:
                    await response.aread()
                    _learn_output_limit(
                        base_url,
                        request_model,
                        payload.get("max_tokens"),
                        response.text,
                    )
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    if line == "data: [DONE]":
                        break
                    try:
                        chunk = json.loads(line[6:])
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        if not chunk.get("choices"):
                            continue
                        note_model_progress()
                        finish_reason = (
                            chunk["choices"][0].get("finish_reason") or finish_reason
                        )
                        delta = chunk["choices"][0]["delta"].get("content", "")
                        full_text += delta
                        # Robust regex for 'reasoning' field extraction from a growing JSON stream
                        # Handles escaped quotes and ignores other fields
                        reasoning_match = re.search(
                            r'"reasoning":\s*"((?:[^"\\]|\\.)*)', full_text
                        )
                        if reasoning_match:
                            current_reasoning = (
                                reasoning_match.group(1)
                                .replace('\\"', '"')
                                .replace("\\n", "\n")
                            )
                            if current_reasoning != last_reasoning:
                                await on_chunk(current_reasoning)
                                last_reasoning = current_reasoning
                    except Exception:
                        # Best effort: a malformed chunk only skips one progress preview; the full answer is validated after the stream.
                        continue
        finally:
            _limiter_for_call().release()
    return _validate_json_response(
        _extract_json_object(
            _require_generated_content(
                full_text,
                finish_reason=finish_reason,
                usage=usage,
                max_tokens=payload.get("max_tokens"),
            ),
            provider_name="NVIDIA NIM Streaming",
        ),
        schema=schema,
        provider_name="NVIDIA NIM Streaming",
    )


async def _call_ollama_json_streaming(
    *,
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, Any],
    on_chunk: Callable[[str], Awaitable[None]],
    model: str | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    async with httpx.AsyncClient(
        verify=shared_ssl_context(),
        base_url=_ollama_base_url(),
        timeout=timeout_seconds,
    ) as client:
        request_model = await _resolve_ollama_model(
            client, _ollama_requested_model(model)
        )
        _resolved_model.set(request_model)
        full_text = ""
        last_reasoning = ""
        generation_info = {}
        async with client.stream(
            "POST",
            "/api/generate",
            json={
                "model": request_model,
                "system": f"Return valid JSON.\n\n{system_prompt}",
                "prompt": user_prompt,
                "format": schema,
                "stream": True,
                # No num_predict: Ollama's documented default is "-1,
                # infinite generation", so a thinking model finishes its
                # answer; the request's time limit still bounds it. No
                # temperature: the model's own sampling settings apply.
                **llm_structured_request_options("ollama", request_model),
            },
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                    note_model_progress()
                    if chunk.get("done"):
                        generation_info = chunk
                    delta = chunk.get("response", "")
                    full_text += delta
                    reasoning_match = re.search(r'"reasoning":\s*"([^"]*)', full_text)
                    if reasoning_match:
                        current_reasoning = reasoning_match.group(1)
                        if current_reasoning != last_reasoning:
                            await on_chunk(current_reasoning)
                            last_reasoning = current_reasoning
                except Exception:
                    # Best effort: a malformed chunk only skips one progress preview; the full answer is validated after the stream.
                    continue
    return _validate_json_response(
        _extract_json_object(
            _require_generated_content(
                full_text,
                finish_reason=(
                    "length"
                    if generation_info.get("done_reason") == "length"
                    else "stop"
                ),
                usage={"completion_tokens": generation_info.get("eval_count")},
                max_tokens=None,
            ),
            provider_name="Ollama Streaming",
        ),
        schema=schema,
        provider_name="Ollama Streaming",
    )


def _ollama_cloud_tag(model: str) -> bool:
    _, _, tag = model.strip().lower().rpartition(":")
    return tag == "cloud" or tag.endswith("-cloud")


async def _resolve_ollama_model(
    client: httpx.AsyncClient,
    requested_model: str | None,
) -> str:
    response = await client.get("/api/tags")
    response.raise_for_status()
    payload = response.json()
    models = payload.get("models") or []
    if not isinstance(models, list) or not models:
        raise RuntimeError("Ollama is running but no models are available.")
    local_candidates = [
        str(item.get("name"))
        for item in models
        if isinstance(item, dict)
        and item.get("name")
        and not _ollama_cloud_tag(str(item["name"]))
        and not (item.get("remote_model") or item.get("remote_host"))
    ]
    if requested_model and _ollama_cloud_tag(requested_model):
        # Cloud models are served through local Ollama and need not be listed.
        return requested_model.strip()
    if requested_model:
        requested = (
            requested_model
            if ":" in requested_model.rsplit("/", 1)[-1]
            else f"{requested_model}:latest"
        )
        if requested in local_candidates:
            return requested
        raise RuntimeError(
            "The requested local model is not installed. Select its exact installed name."
        )
    if len(local_candidates) == 1:
        return local_candidates[0]
    raise RuntimeError("Select an installed local Ollama model explicitly.")
