"""Durable single-instance provider circuit breaker, separate from investment state."""

import asyncio
import hashlib
import itertools
import json
import logging
import math
import re
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import wraps
from inspect import signature
from pathlib import Path
from typing import Literal, NamedTuple
from uuid import uuid4

import httpx
from pydantic import AwareDatetime, BaseModel, Field

from investos.config import settings
from investos.core.providers import (
    StructuredGenerationError,
    endpoint_needs_key,
    llm_structured_request_options,
    normalize_llm_provider,
)
from investos.core.service_errors import service_explanation

logger = logging.getLogger(__name__)
_call_depth = ContextVar("provider_call_depth", default=0)
_probe_call = ContextVar("provider_probe_call", default=False)
# A check that sends Prophet's real work is timed as that work is.
_real_work_check = ContextVar("provider_real_work_check", default=False)
_admission_interrupted = ContextVar("provider_admission_interrupted", default=False)
RECOVERY_LEASE_GRACE_SECONDS = 30


@dataclass
class RecoveryOwner:
    key: str
    revision: int
    lease_until: datetime


_recovery_owner: ContextVar[RecoveryOwner | None] = ContextVar(
    "provider_recovery_owner", default=None
)


class LLMProviderCooldownError(RuntimeError):
    """Work cannot go to this connection yet; the message says why and what
    happens next (``ProviderHealthStore.waiting_reason``)."""


class LocalAdmissionTimeout(TimeoutError):
    """The request deadline expired before obtaining a local request slot."""


class BudgetBelowObservedLatency(TimeoutError):
    """Not sent: recent calls rarely finished within what this caller allows.

    A caller with a short limit (an interactive helper, say) falls back when the
    model is slower than that limit. Starting the request anyway spends a rate
    limit slot and provider work on an answer that will be discarded.
    """


# Recent calls kept per connection, and how many are needed before its
# chance of finishing in time is judged.
LATENCY_SAMPLES = 50
LATENCY_MIN_SAMPLES = 20
# A short-limit call this unlikely to finish in time is not sent.
UNLIKELY_TO_FINISH = 0.1


def finish_probability(attempts, budget) -> float | None:
    """The chance that a call finishes within ``budget`` seconds.

    ``attempts`` are recent (seconds, finished) pairs. A timeout says only that
    the call needed longer than it was given, so it is a censored observation,
    and the estimate is Kaplan-Meier's (Kaplan and Meier, 1958). Counting only
    calls that finished made a connection look fast when most of its calls
    timed out: on 2026-12-08 two connections had answered 7 of their last 50
    requests each, and were never judged, because judging waited for 20
    successes. None until LATENCY_MIN_SAMPLES attempts are known.
    """
    if len(attempts) < LATENCY_MIN_SAMPLES:
        return None
    survival = 1.0
    at_risk = len(attempts)
    # At equal times a finish counts before a timeout, as Kaplan-Meier does.
    for seconds, finished in sorted(attempts, key=lambda a: (a[0], not a[1])):
        if seconds > budget:
            break
        if finished:
            survival *= 1 - 1 / at_risk
        at_risk -= 1
    return 1 - survival


def typical_seconds(attempts) -> float | None:
    """The time by which half of recent calls finish (the Kaplan-Meier median),
    or None when fewer than half are known to finish at all."""
    survival = 1.0
    at_risk = len(attempts)
    for seconds, finished in sorted(attempts, key=lambda a: (a[0], not a[1])):
        if finished:
            survival *= 1 - 1 / at_risk
            if survival <= 0.5:
                return seconds
        at_risk -= 1
    return None


def recent_attempts(health) -> list[tuple[float, bool]]:
    """A health record's recent calls as (seconds, finished), from the record
    or its public form. Records written before timeouts were kept list only
    the calls that finished."""
    if isinstance(health, dict):
        attempts = health.get("recent_attempts") or []
        finished = health.get("recent_latency_seconds") or []
    else:
        attempts = health.recent_attempts
        finished = health.recent_latency_seconds
    if attempts:
        return [(float(seconds), bool(done)) for seconds, done in attempts]
    return [(float(seconds), True) for seconds in finished]


@contextmanager
def observe_local_admission():
    try:
        yield
    except asyncio.CancelledError:
        _admission_interrupted.set(True)
        raise


# The deadline of the model call in progress and its budget, so the queue can
# move it: background work's budget starts when it is admitted.
current_deadline: ContextVar[list | None] = ContextVar(
    "llm_current_deadline", default=None
)


def expired_request_deadline_error() -> type[TimeoutError] | None:
    """Identify our deadline while its cancellation is still unwinding."""
    state = current_deadline.get()
    if state is None or not state[0].expired():
        return None
    return LocalAdmissionTimeout if _admission_interrupted.get() else TimeoutError


def reschedule_request_deadline(state, seconds, *, phase_changed=False):
    state[0].reschedule(asyncio.get_running_loop().time() + seconds)
    owner = _recovery_owner.get()
    if owner is None:
        return
    deadline = datetime.now(UTC) + timedelta(seconds=seconds)
    # Streaming may call this for each token. The grace period lets the
    # existing lease absorb those updates without a storage write per token.
    if not phase_changed and deadline <= owner.lease_until:
        return
    lease_until = deadline + timedelta(seconds=RECOVERY_LEASE_GRACE_SECONDS)
    ProviderHealthStore.move_trial_lease(owner, lease_until)
    owner.lease_until = lease_until


@asynccontextmanager
async def request_deadline(seconds):
    interrupted = _admission_interrupted.set(False)
    deadline = asyncio.timeout(seconds)
    # [deadline, budget, admitted]: the budget restarts at the first admission
    # only, so a retry or repair inside the same call cannot extend it.
    state = current_deadline.set([deadline, float(seconds), False])
    try:
        async with deadline:
            yield
    except TimeoutError as exc:
        if expired_request_deadline_error() is LocalAdmissionTimeout:
            raise LocalAdmissionTimeout(
                "Waited too long for a free place in Prophet's queue for the "
                "model provider."
            ) from exc
        raise
    finally:
        current_deadline.reset(state)
        _admission_interrupted.reset(interrupted)


def provider_failure_cause(exc: Exception) -> Exception | None:
    """Preserve typed transport causes through user-facing scope errors."""
    visited = set()
    while exc is not None and id(exc) not in visited:
        visited.add(id(exc))
        if isinstance(
            exc,
            (LLMProviderCooldownError, httpx.HTTPError, httpx.InvalidURL, TimeoutError),
        ):
            return exc
        exc = exc.__cause__
    return None


def provider_error_code(response) -> str | None:
    """The provider's own error code from a refused request's body, if any."""
    try:
        body = response.json()
    except ValueError:  # A body that is not JSON carries no code.
        return None
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return str(code).strip() or None if code is not None else None


def exceeds_context_window(exc: BaseException) -> bool:
    """A refusal saying the request is longer than this connection's window.

    The connection is working; a connection with a longer window can take the
    request."""
    failure = provider_failure_cause(exc)
    return isinstance(failure, httpx.HTTPStatusError) and refuses_for_window(
        failure.response
    )


def refuses_for_window(response: httpx.Response) -> bool:
    """Whether a read response refuses a request as longer than the window.

    Recognized: llama.cpp's error type "exceed_context_size_error"
    (llama-server b12977), and codes a service documents for it (Z.ai 1261,
    "Prompt too long"). OpenAI, NVIDIA and Google publish no such code, so
    their refusals are not recognized here."""
    from investos.core.providers import LLM_PROVIDER_CAPABILITIES

    if response.status_code != 400:
        return False
    try:
        body = response.json()
    except (ValueError, httpx.ResponseNotRead):
        return False
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return False
    if error.get("type") == "exceed_context_size_error":
        return True
    code = provider_error_code(response)
    try:
        host = response.request.url.host
    except RuntimeError:  # A response built without its request names no host.
        return False
    return code is not None and any(
        code in capability.context_overflow_error_codes
        and capability.default_base_url
        and httpx.URL(capability.default_base_url).host == host
        for capability in LLM_PROVIDER_CAPABILITIES.values()
    )


def shared_window_full(response: httpx.Response) -> bool:
    """Whether a server ran out of the context window its requests share.

    llama-server b12977 with several slots on one window answers HTTP 500
    "Context size has been exceeded." when requests together outgrow it, and
    fails each of them, including one that fits alone (measured 2026-12-15).
    With fewer at once, the same requests fit."""
    if response.status_code != 500:
        return False
    try:
        body = response.json()
    except (ValueError, httpx.ResponseNotRead):
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return (
        isinstance(error, dict)
        and "context size has been exceeded" in str(error.get("message", "")).lower()
    )


def refusal_needs_person(response) -> bool:
    """A refusal whose provider says a person must act, whatever its HTTP status.

    The provider is the one whose address the request went to."""
    from investos.core.providers import LLM_PROVIDER_CAPABILITIES

    code = provider_error_code(response)
    if code is None:
        return False
    try:
        host = response.request.url.host
    except RuntimeError:  # A response built without its request names no host.
        return False
    return any(
        code in capability.needs_person_error_codes
        and capability.default_base_url
        and httpx.URL(capability.default_base_url).host == host
        for capability in LLM_PROVIDER_CAPABILITIES.values()
    )


def too_many_at_once(exc: BaseException) -> bool:
    """A provider's 429 read as "fewer at once" while other requests were in
    flight: a signal to lower the connection's limit, not an outage."""
    return any(
        getattr(item, "too_many_at_once", False)
        for item in (exc, provider_failure_cause(exc))
        if item is not None
    )


def retryable_provider_failure(exc: Exception) -> bool:
    failure = provider_failure_cause(exc)
    if isinstance(failure, httpx.HTTPStatusError):
        if refusal_needs_person(failure.response):
            return False
        return (
            failure.response.status_code == 429
            or 500 <= failure.response.status_code < 600
        )
    if isinstance(failure, (httpx.UnsupportedProtocol, httpx.LocalProtocolError)):
        return False
    return isinstance(
        failure, (LLMProviderCooldownError, httpx.RequestError, TimeoutError)
    )


def describe_failure(exc: BaseException) -> str:
    """An exception in words that are never empty. Some exceptions, such as a
    bare TimeoutError, have no message; their type, and the type of what caused
    them, is then the description."""
    text = str(exc).strip() or type(exc).__name__
    cause = exc.__cause__ or exc.__context__
    if cause is not None and str(exc).strip() == "":
        cause_text = str(cause).strip()
        text += f" (caused by {type(cause).__name__}{': ' + cause_text if cause_text else ''})"
    return text


def waiting_for_provider(exc: BaseException | None) -> bool:
    """The work could not make its model call yet, which is not a failure of
    the work: the provider is cooling down, or Prophet's own queue for it had
    no free place before the deadline. Either cause may be wrapped."""
    visited = set()
    while exc is not None and id(exc) not in visited:
        visited.add(id(exc))
        if isinstance(exc, (LLMProviderCooldownError, LocalAdmissionTimeout)):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def retry_after_seconds(headers, *, now=None) -> float | None:
    """Parse RFC 9110 delay-seconds or HTTP-date without shortening the wait."""
    raw = (headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    now = now or datetime.now(UTC)
    try:
        if raw.isascii() and raw.isdigit():
            seconds = float(raw)
            # Reject invalid/unrepresentable headers rather than persisting an
            # infinite or overflowing timestamp in the durable circuit.
            now + timedelta(seconds=seconds)
            return seconds
        deadline = parsedate_to_datetime(raw)
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=UTC)
        return max(0.0, (deadline - now).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


_PROTOBUF_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)s\s*$")


def _retry_info_seconds(body) -> float | None:
    """The wait in a ``google.rpc.RetryInfo`` error detail (Google AIP-193),
    which Gemini returns in the body instead of a Retry-After header."""
    if isinstance(body, list):
        for item in body:
            found = _retry_info_seconds(item)
            if found is not None:
                return found
        return None
    if not isinstance(body, dict):
        return None
    if str(body.get("@type", "")).endswith("google.rpc.RetryInfo"):
        match = _PROTOBUF_DURATION.match(str(body.get("retryDelay", "")))
        return float(match.group(1)) if match else None
    for value in body.values():
        if isinstance(value, (dict, list)):
            found = _retry_info_seconds(value)
            if found is not None:
                return found
    return None


def provider_retry_seconds(response, *, now=None) -> float | None:
    """How long the provider asked us to wait: its Retry-After header, else a
    RetryInfo delay in the error body. None when it named no wait."""
    from_header = retry_after_seconds(response.headers, now=now)
    if from_header is not None:
        return from_header
    try:
        body = response.json()
    except Exception:
        # Best effort: an error body that is not JSON names no wait, and the
        # caller then uses its own backoff.
        return None
    return _retry_info_seconds(body)


def provider_message(response) -> dict | None:
    """The provider's own explanation of a refused request, so a card can say
    why (2026-12-07: Groq's "Access denied. Please check your network settings."
    showed only as HTTP 403)."""
    text = service_explanation(response)
    return {"kind": "provider_message", "message": text} if text else None


class ProviderHealthRecord(BaseModel):
    provider: str
    state: Literal["unobserved", "healthy", "open", "probing", "recovering"] = (
        "unobserved"
    )
    revision: int = Field(default=0, ge=0)
    failure_count: int = Field(default=0, ge=0)
    failure_code: str | None = None
    failure_detail: dict | None = None
    next_probe_at: AwareDatetime | None = None
    lease_until: AwareDatetime | None = None
    probe_token: str | None = None
    last_success_at: AwareDatetime | None = None
    last_probe_success_at: AwareDatetime | None = None
    # "real_work": the check sent the document reader's own request;
    # "reachability": nothing was stored to send, so a one-line prompt.
    last_probe_kind: Literal["real_work", "reachability"] | None = None
    caller_timeout_count: int = Field(default=0, ge=0)
    last_caller_timeout_at: AwareDatetime | None = None
    last_caller_timeout_seconds: float | None = None
    admission_timeout_count: int = Field(default=0, ge=0)
    last_admission_timeout_at: AwareDatetime | None = None
    recent_latency_seconds: list[float] = Field(default_factory=list)
    # Every recent call, in order: (seconds, finished). A timeout is kept as
    # well as a success, so a slow connection cannot look fast.
    recent_attempts: list[tuple[float, bool]] = Field(default_factory=list)
    short_limit_skip_count: int = Field(default=0, ge=0)
    last_short_limit_skip_at: AwareDatetime | None = None

    def add_attempt(self, seconds: float, finished: bool) -> None:
        if math.isfinite(seconds) and seconds >= 0:
            self.recent_attempts = [
                *recent_attempts(self),
                (round(float(seconds), 2), finished),
            ][-LATENCY_SAMPLES:]

    def record_admission_timeout(self, now):
        self.admission_timeout_count += 1
        self.last_admission_timeout_at = now


class ProviderHealthRegistry(BaseModel):
    records: dict[str, ProviderHealthRecord] = Field(default_factory=dict)


class ProviderHealthStore:
    # Prophet owns one primary process. The lock serializes its threads; an
    # atomic private file and persisted probe lease survive process restarts.
    _lock = threading.RLock()

    @staticmethod
    def _path():
        return Path(settings.RUNTIME_SETTINGS_PATH).with_suffix(".provider-health.json")

    @staticmethod
    def configuration(provider=None, model=None):
        from investos.services.runtime_settings import RuntimeSettingsStore

        runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
        provider = normalize_llm_provider(provider or runtime.provider)
        identity = [provider]
        if provider == "nvidia_nim":
            identity += [
                (runtime.hosted_base_url or settings.NVIDIA_BASE_URL).rstrip("/"),
                model or runtime.hosted_model or settings.NVIDIA_MODEL,
                hashlib.sha256((runtime.api_key or "").encode()).hexdigest(),
                llm_structured_request_options(
                    provider, model or runtime.hosted_model or settings.NVIDIA_MODEL
                ),
            ]
        elif provider == "codex_cli":
            identity += [settings.CODEX_BIN, settings.CODEX_MODEL]
        elif provider == "ollama":
            connection = active_connection.get()
            identity += [
                (
                    connection.base_url
                    if connection is not None
                    and getattr(connection, "provider", None) == "ollama"
                    else (
                        runtime.hosted_base_url
                        if runtime.provider == "ollama"
                        else settings.OLLAMA_BASE_URL
                    )
                ),
                model
                or (
                    runtime.hosted_model
                    if runtime.provider == "ollama"
                    else settings.OLLAMA_MODEL
                ),
                llm_structured_request_options(
                    provider,
                    model
                    or (
                        runtime.hosted_model
                        if runtime.provider == "ollama"
                        else settings.OLLAMA_MODEL
                    ),
                ),
            ]
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        return key, provider

    @classmethod
    def _read(cls):
        path = cls._path()
        if not path.exists():
            return ProviderHealthRegistry()
        try:
            return ProviderHealthRegistry.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            raise LLMProviderCooldownError(
                "Provider health storage is unavailable; model work is deferred."
            ) from exc

    @classmethod
    def _write(cls, registry):
        from investos.services.runtime_settings import RuntimeSettingsStore

        try:
            RuntimeSettingsStore._write_private_json(cls._path(), registry)
        except OSError as exc:
            raise LLMProviderCooldownError(
                "Provider health storage is unavailable; model work is deferred."
            ) from exc

    @classmethod
    def read(cls, provider=None, model=None):
        key, provider = cls.configuration(provider, model)
        with cls._lock:
            record = cls._read().records.get(
                key, ProviderHealthRecord(provider=provider)
            )
            return record.model_copy(deep=True)

    @classmethod
    def public_status(cls, provider=None, model=None):
        from investos.services.runtime_settings import RuntimeSettingsStore

        try:
            record = cls.read(provider, model)
            result = record.model_dump(mode="json", exclude={"revision", "probe_token"})
            if cls.trial_due(record):
                result["state"] = "recovering"
                result["trial_due"] = True
            elif record.state == "open" and record.failure_code in cls.NEEDS_PERSON:
                # Not retried on a timer; a time stored before that rule is stale.
                result["next_probe_at"] = None
            runtime = hosted_runtime(RuntimeSettingsStore.load().llm)
            if (
                record.provider == "nvidia_nim"
                and not runtime.api_key
                and endpoint_needs_key(runtime.hosted_base_url)
            ):
                result["state"] = "waiting_for_config"
            return result
        except LLMProviderCooldownError:
            return {
                "state": "storage_unavailable",
                "failure_code": "health_storage_unavailable",
            }

    # Refusals only a person can fix: a rejected key, no credit left (402,
    # as Ollama's cloud models answer without credits), or access denied (a
    # blocked network). Over the 7 days to 2026-12-08 none cleared by itself:
    # one network refused 118 requests of 118, and a 401 ended only with a new
    # key. A new key starts a new record (the key is part of its identity);
    # Test checks the same one again.
    # "provider_refused": the provider's own error code says a person must
    # act, though its HTTP status may be 429 (Z.ai: no balance, plan).
    NEEDS_PERSON = frozenset({"http_401", "http_402", "http_403", "provider_refused"})

    @classmethod
    def end_unreachable_wait(cls, key) -> bool:
        with cls._lock:
            registry = cls._read()
            record = registry.records.get(key)
            if (
                record is None
                or record.state != "open"
                or record.failure_code != "network_error"
            ):
                return False
            record.next_probe_at = datetime.now(UTC)
            cls._write(registry)
            return True

    @classmethod
    def trial_due(cls, record, now=None):
        """An open connection's wait is over: the next real request is its trial.

        This is the circuit breaker's half-open state. Before #631 a separate
        check request had to pass first; on free tiers with a daily request
        quota the checks spent more of it than the work did (97 checks and 48
        requests on one connection over three days)."""
        now = now or datetime.now(UTC)
        return (
            record.state == "open"
            and record.failure_code not in cls.NEEDS_PERSON
            and (record.next_probe_at is None or record.next_probe_at <= now)
            and not (record.lease_until and record.lease_until > now)
        )

    @staticmethod
    def can_admit_work(health):
        if health["state"] in {"healthy", "unobserved"}:
            return True
        if health["state"] != "recovering":
            return False
        lease = health.get("lease_until")
        return not lease or datetime.fromisoformat(
            lease.replace("Z", "+00:00")
        ) <= datetime.now(UTC)

    @classmethod
    def require_available(cls, provider=None, model=None):
        record = cls.read(provider, model)
        key, _ = cls.configuration(provider, model)
        owner = _recovery_owner.get()
        trial_busy = (
            record.state == "recovering"
            and record.lease_until is not None
            and record.lease_until > datetime.now(UTC)
            and (owner is None or (owner.key, owner.revision) != (key, record.revision))
        )
        closed = record.state in {"open", "probing"} and not cls.trial_due(record)
        if closed or trial_busy:
            raise LLMProviderCooldownError(cls.waiting_reason(record))
        return record.revision

    @staticmethod
    def route_label(record) -> str:
        """The model a person knows the route by. Every OpenAI-compatible
        connection (Gemini, Z.ai, NIM) shares the "nvidia_nim" adapter, so the
        adapter's name told a Z.ai refusal apart from nothing (2026-12-14)."""
        connection = active_connection.get()
        if connection is not None and _connection_provider(connection) == (
            record.provider
        ):
            return str(getattr(connection, "model", "") or "").strip() or (
                record.provider
            )
        return record.provider

    @classmethod
    def waiting_reason(cls, record, now=None) -> str:
        """Why work cannot go to this connection now, and what happens next.
        A trial request already in flight and a wait that has not ended are
        different situations; each is described as it is."""
        now = now or datetime.now(UTC)
        cause = record.failure_code or record.state
        head = f"{cls.route_label(record)} is not taking work ({cause})"
        if record.failure_code in cls.NEEDS_PERSON:
            return (
                f"{head}; it is not retried on its own. After its key or access "
                "is fixed, Test in Settings tries it again."
            )
        if record.lease_until and record.lease_until > now:
            return f"{head}; a trial request to it is in progress."
        if record.next_probe_at and record.next_probe_at > now:
            return (
                f"{head}; the next request after "
                f"{record.next_probe_at.strftime('%H:%M:%S')} UTC is its trial."
            )
        return f"{head}; its next request is its trial."

    @classmethod
    def claim_work(cls, key, provider, model=None, *, budget):
        """Admit one real request as a recovering connection's trial."""
        with cls._lock:
            cls.require_available(provider, model)
            registry = cls._read()
            record = registry.records.setdefault(
                key, ProviderHealthRecord(provider=provider)
            )
            if record.state == "recovering" or cls.trial_due(record):
                record.state = "recovering"
                record.revision += 1
                record.lease_until = datetime.now(UTC) + timedelta(
                    seconds=budget + RECOVERY_LEASE_GRACE_SECONDS
                )
                cls._write(registry)
                return record.revision, record.lease_until
            return record.revision, None

    @classmethod
    def move_trial_lease(cls, owner, lease_until):
        with cls._lock:
            registry = cls._read()
            record = registry.records.get(owner.key)
            if (
                record is None
                or record.state != "recovering"
                or record.revision != owner.revision
            ):
                raise LLMProviderCooldownError(
                    "This model request no longer owns the recovery trial."
                )
            record.lease_until = lease_until
            cls._write(registry)

    @classmethod
    def release_trial(cls, key, revision):
        with cls._lock:
            registry = cls._read()
            record = registry.records.get(key)
            if record and record.state == "recovering" and record.revision == revision:
                record.lease_until = None
                cls._write(registry)

    @classmethod
    def succeeded(cls, key, provider, revision, *, latency_seconds=None):
        with cls._lock:
            registry = cls._read()
            record = registry.records.setdefault(
                key, ProviderHealthRecord(provider=provider)
            )
            if latency_seconds is not None and math.isfinite(latency_seconds):
                record.add_attempt(latency_seconds, True)
                record.recent_latency_seconds = [
                    *record.recent_latency_seconds,
                    round(float(latency_seconds), 2),
                ][-LATENCY_SAMPLES:]
            # An older in-flight success cannot clear a newer failure.
            if record.revision != revision or record.state in {"open", "probing"}:
                cls._write(registry)
                return
            record.state = "healthy"
            record.failure_count = 0
            record.failure_code = None
            record.failure_detail = None
            record.next_probe_at = record.lease_until = None
            record.last_success_at = datetime.now(UTC)
            cls._write(registry)

    @classmethod
    def failed(cls, key, provider, exc, *, probe_token=None, revision=None):
        with cls._lock:
            registry = cls._read()
            record = registry.records.setdefault(
                key, ProviderHealthRecord(provider=provider)
            )
            if probe_token is not None and record.probe_token != probe_token:
                return
            now = datetime.now(UTC)
            required_delay = 0.0
            refused = isinstance(exc, httpx.HTTPStatusError) and refusal_needs_person(
                exc.response
            )
            if isinstance(exc, httpx.HTTPStatusError):
                required_delay = provider_retry_seconds(exc.response, now=now) or 0
                # Rejected credentials will not fix themselves soon. A rate
                # limit does: without Retry-After, 429s cleared in 20-40 s on
                # 2026-12-01, so they take the backoff below (60 s, doubling).
                if exc.response.status_code in {401, 402, 403} or refused:
                    required_delay = max(required_delay, 300)
            required_until = now + timedelta(seconds=required_delay)
            if revision is not None and revision != record.revision:
                # Calls admitted before this outage share its backoff step.
                # A later server instruction can still extend the wait.
                if required_until <= max(now, record.next_probe_at or now):
                    return
                next_probe_at = required_until
            else:
                record.failure_count += 1
                delay = min(3600, 60 * 2 ** min(record.failure_count - 1, 6))
                next_probe_at = max(required_until, now + timedelta(seconds=delay))
            record.revision += 1
            record.state = "open"
            record.probe_token = None
            record.lease_until = None
            record.failure_code = (
                "provider_refused"
                if refused
                else (
                    f"http_{exc.response.status_code}"
                    if isinstance(exc, httpx.HTTPStatusError)
                    else (
                        "provider_timeout"
                        if isinstance(exc, (httpx.TimeoutException, TimeoutError))
                        else (
                            "network_error"
                            if isinstance(exc, httpx.RequestError)
                            else (
                                "provider_cooldown"
                                if isinstance(exc, LLMProviderCooldownError)
                                else (
                                    "invalid_response"
                                    if isinstance(exc, ValueError)
                                    else "provider_error"
                                )
                            )
                        )
                    )
                )
            )
            record.failure_detail = (
                exc.diagnostic
                if isinstance(exc, StructuredGenerationError)
                else (
                    provider_message(exc.response)
                    if isinstance(exc, httpx.HTTPStatusError)
                    else None
                )
            )
            record.next_probe_at = (
                None
                if record.failure_code in cls.NEEDS_PERSON
                else max(next_probe_at, record.next_probe_at or now)
            )
            cls._write(registry)

    @classmethod
    def caller_timed_out(cls, key, provider, seconds):
        """Retain a shorter request's failure without inferring a shared outage."""
        with cls._lock:
            registry = cls._read()
            record = registry.records.setdefault(
                key, ProviderHealthRecord(provider=provider)
            )
            record.caller_timeout_count += 1
            record.last_caller_timeout_at = datetime.now(UTC)
            record.last_caller_timeout_seconds = seconds
            cls._write(registry)

    @classmethod
    def timed_out_after(cls, key, provider, seconds):
        """Keep a call that ran out of time among the connection's attempts."""
        with cls._lock:
            registry = cls._read()
            record = registry.records.setdefault(
                key, ProviderHealthRecord(provider=provider)
            )
            record.add_attempt(seconds, False)
            cls._write(registry)

    @classmethod
    def short_limit_check(cls, key, provider, budget):
        """Raise instead of sending when the caller's limit cannot be met."""
        with cls._lock:
            registry = cls._read()
            record = registry.records.get(key)
            chance = (
                finish_probability(recent_attempts(record), budget) if record else None
            )
            if chance is None or chance >= UNLIKELY_TO_FINISH:
                return
            record.short_limit_skip_count += 1
            record.last_short_limit_skip_at = datetime.now(UTC)
            cls._write(registry)
        raise BudgetBelowObservedLatency(
            f"Not sent: recent {provider} calls finished within {budget:.0f}s "
            f"only {chance:.0%} of the time."
        )

    @classmethod
    def admission_timed_out(cls, key, provider):
        with cls._lock:
            registry = cls._read()
            record = registry.records.setdefault(
                key, ProviderHealthRecord(provider=provider)
            )
            record.record_admission_timeout(datetime.now(UTC))
            cls._write(registry)

    @classmethod
    def claim_probe(cls, provider=None, model=None, *, manual=False):
        """A probe may run when none is in flight and the record is due.
        A manual test (the owner pressed Test) does not wait for the next
        scheduled check: on 2026-12-03 the owner rotated a key, pressed Test,
        and nothing ran because the old key's check was 9 minutes away."""
        key, provider = cls.configuration(provider, model)
        with cls._lock:
            registry = cls._read()
            record = registry.records.setdefault(
                key, ProviderHealthRecord(provider=provider)
            )
            now = datetime.now(UTC)
            if record.lease_until and record.lease_until > now:
                return None
            if not manual and (
                (record.next_probe_at and record.next_probe_at > now)
                or (record.state == "open" and record.failure_code in cls.NEEDS_PERSON)
            ):
                return None
            if record.state in {"healthy", "recovering"}:
                return None
            record.state = "probing"
            record.revision += 1
            record.probe_token = uuid4().hex
            # A check sends the reader's request, under its own time limit.
            record.lease_until = now + timedelta(
                seconds=max(
                    1,
                    settings.LLM_TIMEOUT_SECONDS,
                    settings.EXTRACTION_LLM_TIMEOUT_SECONDS,
                )
                + RECOVERY_LEASE_GRACE_SECONDS
            )
            cls._write(registry)
            return key, provider, record.probe_token

    @classmethod
    def complete_probe(cls, key, token, *, kind="reachability"):
        with cls._lock:
            registry = cls._read()
            record = registry.records[key]
            if record.probe_token != token:
                return False
            record.state = "recovering"
            record.next_probe_at = record.lease_until = None
            record.probe_token = None
            record.last_probe_success_at = datetime.now(UTC)
            record.last_probe_kind = kind
            cls._write(registry)
            return True

    @classmethod
    def abandon_probe(cls, key, token, *, admission_timeout=False):
        with cls._lock:
            registry = cls._read()
            record = registry.records.get(key)
            if not record or record.state != "probing" or record.probe_token != token:
                return
            now = datetime.now(UTC)
            record.state = "open"
            record.probe_token = record.lease_until = None
            record.next_probe_at = now
            record.revision += 1
            if admission_timeout:
                record.record_admission_timeout(now)
            cls._write(registry)


# The extra connection a call is currently using, if any (#299). Health keys,
# admission checks and the request itself all read the endpoint from here.
active_connection: ContextVar = ContextVar("active_connection", default=None)

# The work a model call is for: a background job's name, or "chat" for a
# question asked in Chat. Set by whoever starts the work, read by every call
# made inside it.
work_for: ContextVar[str | None] = ContextVar("model_work_for", default=None)
# Who answered the model calls made for that work since it last logged an
# action: (connection, provider kind, model) -> calls. Logged actions record
# it, so each says which models did it.
models_answered: ContextVar[dict | None] = ContextVar("models_answered", default=None)


@contextmanager
def doing_work(name: str | None):
    """Mark the work model calls are for, and count who answers them. Work
    started inside other work (a job asking Chat) keeps the outer count."""
    work = work_for.set(name)
    tally = models_answered.set({}) if models_answered.get() is None else None
    try:
        yield
    finally:
        if tally is not None:
            models_answered.reset(tally)
        work_for.reset(work)


# Calls waiting on or running at each connection, by connection name.
_in_flight: dict[str, dict[str, dict]] = {}


class ConnectionWithdrawn(Exception):
    """The connection was switched off, removed or changed while a call was
    running on it. The call stops and the work moves to the next connection."""


class RunningCall:
    """One call in flight, which can be withdrawn while it runs."""

    def __init__(self, connection_name: str) -> None:
        self.connection_name = connection_name
        self.task = asyncio.current_task()
        self.withdrawn = False

    def withdraw(self) -> None:
        if self.task is not None and not self.task.done():
            self.withdrawn = True
            self.task.cancel()

    def stopped_by_withdrawal(self) -> bool:
        """After a cancellation: whether it was this withdrawal, which the
        task then stops treating as a cancellation of its own."""
        if not self.withdrawn or self.task is None:
            return False
        self.withdrawn = False
        self.task.uncancel()
        return True


@contextmanager
def model_work(connection_name, *, job, role):
    """Mark one model call as in flight at a connection while it runs."""
    if not connection_name:
        yield None
        return
    key = uuid4().hex
    running = RunningCall(connection_name)
    _in_flight.setdefault(connection_name, {})[key] = {
        "job": job,
        "role": role,
        "started_at": datetime.now(UTC),
        "call": running,
    }
    try:
        yield running
    finally:
        entries = _in_flight.get(connection_name, {})
        entries.pop(key, None)
        if not entries:
            _in_flight.pop(connection_name, None)


def work_in_progress(connection_name) -> list[dict]:
    """The calls at a connection now, oldest first."""
    entries = [
        {key: value for key, value in entry.items() if key != "call"}
        for entry in _in_flight.get(connection_name, {}).values()
    ]
    return sorted(entries, key=lambda entry: entry["started_at"])


# Each withdrawal's place in order, by connection, so work that chose its
# connections earlier can tell which of them have since been withdrawn.
_withdrawals = itertools.count(1)
_withdrawn_at: dict[str, int] = {}


def withdrawals_so_far() -> int:
    """A mark to compare later withdrawals with."""
    return max(_withdrawn_at.values(), default=0)


def withdrawn_since(connection_name, mark) -> bool:
    return _withdrawn_at.get(connection_name, 0) > mark


def withdraw_calls(connection_names) -> int:
    """Stop the calls running at these connections. Each fails over as if its
    provider had failed, so the work goes on elsewhere; the server, no longer
    asked, stops generating and can release what it holds. Work still on its
    way to them does not reach them (``withdrawn_since``)."""
    stopped = 0
    for name in connection_names:
        _withdrawn_at[name] = next(_withdrawals)
        for entry in list(_in_flight.get(name, {}).values()):
            entry["call"].withdraw()
            stopped += 1
    return stopped


class HostedEndpoint(NamedTuple):
    provider: str
    hosted_base_url: str
    hosted_model: str
    api_key: str | None
    vision_model: str


def first_connection(runtime):
    """The first enabled, set-up connection in the owner's order, if any."""
    from investos.core.llm import connection_usable

    return next(
        (
            connection
            for connection in runtime.connections
            if connection.enabled
            and connection_usable(connection, local_allowed=runtime.allow_local_models)
        ),
        None,
    )


def hosted_runtime(runtime):
    """The endpoint in use: the active connection's, else the first in order."""
    connection = active_connection.get() or first_connection(runtime)
    if connection is None:
        return HostedEndpoint(
            normalize_llm_provider(settings.LLM_PROVIDER or "nvidia_nim"),
            "",
            "",
            None,
            "",
        )
    return HostedEndpoint(
        _connection_provider(connection),
        connection.base_url,
        connection.model,
        connection.api_key,
        connection.vision_model,
    )


def server_ready(connection) -> bool:
    """A local server Prophet started is now listening: end its wait.

    Requests made while it was stopped or still loading its model could not
    connect, and opened the connection's circuit. The next real request now
    tests it, as after any wait (the half-open state). Only a wait caused by
    an unreachable server ends; any other failure keeps its own."""
    ended = False
    token = active_connection.set(connection)
    try:
        for model in {connection.model, connection.vision_model} - {"", None}:
            key, _ = ProviderHealthStore.configuration(
                _connection_provider(connection), model
            )
            ended = ProviderHealthStore.end_unreachable_wait(key) or ended
    finally:
        active_connection.reset(token)
    return ended


def route_status(connection, model=None):
    """One connection's health, read under its own identity."""
    token = active_connection.set(connection)
    try:
        return ProviderHealthStore.public_status(
            _connection_provider(connection), model or connection.model or None
        )
    finally:
        active_connection.reset(token)


async def probe_route(connection, model=None, *, manual=False):
    token = active_connection.set(connection)
    try:
        return await probe_llm_provider(
            provider=_connection_provider(connection),
            model=model or connection.model or None,
            manual=manual,
        )
    finally:
        active_connection.reset(token)


def watched_route(*, images=False):
    """The connection waiting work depends on, with its model and health.

    The first in the owner's order that can take the work now; otherwise the
    one that is due to be checked soonest. None when no connection can take
    the work at all.
    """
    from investos.core.llm import _routes

    candidates = []
    for connection in _routes(None, False, images):
        model = (connection.vision_model if images else connection.model) or None
        health = route_status(connection, model)
        if ProviderHealthStore.can_admit_work(health):
            return connection, model, health
        candidates.append(
            (health.get("next_probe_at") or "", connection, model, health)
        )
    if not candidates:
        return (
            None,
            None,
            {"state": "waiting_for_config", "failure_code": "no_model_connection"},
        )
    _, connection, model, health = min(candidates, key=lambda item: item[0])
    return connection, model, health


def overall_status():
    """Prophet's model health: the connection work would go to, or wait for."""
    connection, _, health = watched_route()
    if connection is None:
        return health
    return {**health, "connection": connection.name}


def guarded_provider_call(function):
    parameters = signature(function)

    @wraps(function)
    async def guarded(*args, **kwargs):
        if _probe_call.get() or _call_depth.get():
            return await function(*args, **kwargs)
        call_parameters = parameters.bind_partial(*args, **kwargs).arguments
        provider = call_parameters.get("provider_override")
        # The model decides which circuit applies.
        model = call_parameters.get("model")
        key, provider = ProviderHealthStore.configuration(provider, model)
        supplied = call_parameters.get("timeout_seconds")
        try:
            budget = float(supplied) if not isinstance(supplied, bool) else 0.0
        except (TypeError, ValueError):
            budget = 0.0
        shared_budget = settings.LLM_TIMEOUT_SECONDS or settings.CODEX_TIMEOUT_SECONDS
        if math.isfinite(budget) and 0 < budget < shared_budget:
            ProviderHealthStore.short_limit_check(key, provider, budget)
        deadline_budget = (
            budget if math.isfinite(budget) and budget > 0 else shared_budget
        )
        revision, lease_until = ProviderHealthStore.claim_work(
            key, provider, model, budget=deadline_budget
        )
        owner = _recovery_owner.set(
            RecoveryOwner(key, revision, lease_until)
            if lease_until is not None
            else None
        )
        depth = _call_depth.set(1)
        started = time.monotonic()
        try:
            async with request_deadline(deadline_budget):
                result = await function(*args, **kwargs)
        except LLMProviderCooldownError:
            # Denied queue admission is deferral, not another observed failure.
            raise
        except LocalAdmissionTimeout:
            ProviderHealthStore.admission_timed_out(key, provider)
            raise
        except Exception as exc:
            if exceeds_context_window(exc) or too_many_at_once(exc):
                # Too long for this connection's window, or a lower limit on
                # requests at once: not a fault in the connection.
                raise
            if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
                ProviderHealthStore.timed_out_after(
                    key, provider, time.monotonic() - started
                )
            if (
                isinstance(exc, (httpx.ReadTimeout, TimeoutError))
                and math.isfinite(budget)
                and 0 < budget < shared_budget
            ):
                ProviderHealthStore.caller_timed_out(key, provider, budget)
            else:
                ProviderHealthStore.failed(key, provider, exc, revision=revision)
            raise
        else:
            ProviderHealthStore.succeeded(
                key, provider, revision, latency_seconds=time.monotonic() - started
            )
            return result
        finally:
            try:
                ProviderHealthStore.release_trial(key, revision)
            finally:
                _recovery_owner.reset(owner)
                _call_depth.reset(depth)

    return guarded


def _connection_provider(connection) -> str:
    """The adapter a connection's calls go to; its health is checked there too
    (2026-12-02: every connection was checked as NVIDIA, so an Ollama
    connection, having no key, showed "waiting for configuration" forever)."""
    from investos.core.llm import connection_provider

    return connection_provider(connection)


def connection_statuses(*, runtime=None):
    """Health of each enabled extra connection, read under its own identity."""
    from investos.core.llm import _limiter_for, connection_configuration_issue
    from investos.services.runtime_settings import RuntimeSettingsStore

    if runtime is None:
        runtime = RuntimeSettingsStore.load().llm
    statuses = []
    for connection in runtime.connections:
        if not connection.enabled:
            continue
        token = active_connection.set(connection)
        try:
            status = ProviderHealthStore.public_status(
                _connection_provider(connection), connection.model or None
            )
        finally:
            active_connection.reset(token)
        config_issue = connection_configuration_issue(
            connection, local_allowed=runtime.allow_local_models
        )
        attempts = recent_attempts(status)
        statuses.append(
            {
                "name": connection.name,
                "kind": getattr(connection, "provider", "openai_compatible"),
                "model": connection.model,
                "state": (
                    "waiting_for_config" if config_issue else status.get("state")
                ),
                "available": not config_issue
                and ProviderHealthStore.can_admit_work(status),
                "configuration_issue": config_issue,
                "failure_code": None if config_issue else status.get("failure_code"),
                "failure_detail": (
                    None if config_issue else status.get("failure_detail")
                ),
                "next_probe_at": None if config_issue else status.get("next_probe_at"),
                "trial_due": not config_issue and bool(status.get("trial_due")),
                "last_success_at": status.get("last_success_at"),
                "last_probe_success_at": status.get("last_probe_success_at"),
                "last_probe_kind": status.get("last_probe_kind"),
                # Timeouts count: a connection that rarely answers has no
                # typical time, rather than its few quick answers' time.
                "median_latency_seconds": typical_seconds(attempts),
                "recent_attempt_count": len(attempts),
                "recent_answered_count": sum(1 for _, done in attempts if done),
                # Fewer than half answer however long they are given, so the
                # model client tries it after the connections that answer.
                "rarely_answers": len(attempts) >= LATENCY_MIN_SAMPLES
                and typical_seconds(attempts) is None,
                "working_on": work_in_progress(connection.name),
                # Requests it is allowed at once now: found from the
                # provider's answers for a hosted connection, as set for a
                # server on this computer.
                "requests_at_once": _limiter_for(connection).slots,
                "requests_at_once_found": _limiter_for(connection).adaptive,
            }
        )
    return statuses


async def probe_connection(name, *, manual=False):
    """Probe one extra connection; returns its status, or None if unknown."""
    from investos.core.llm import connection_usable
    from investos.services.runtime_settings import RuntimeSettingsStore

    connection = next(
        (c for c in RuntimeSettingsStore.load().llm.connections if c.name == name),
        None,
    )
    if connection is None or not connection.enabled:
        return None
    if connection_usable(connection):
        await probe_route(connection, manual=manual)
    return next((s for s in connection_statuses() if s["name"] == name), None)


async def _connection_check_request():
    """The document reader's request over a recent public document, or None."""
    from investos.db import async_session_maker
    from investos.workers.extraction import ExtractionWorker

    try:
        async with async_session_maker() as session:
            return await ExtractionWorker(session).connection_check_request()
    except Exception as exc:
        # Best effort: without a document the one-line check still says
        # whether the key and address work, and the card says that is all.
        logger.warning("Connection check falls back to a one-line prompt: %s", exc)
        return None


async def probe_llm_provider(*, provider=None, model=None, manual=False):
    from investos.core.llm import call_llm_json

    status = ProviderHealthStore.public_status(provider, model)
    if status["state"] in {"waiting_for_config", "storage_unavailable"}:
        return status
    claimed = ProviderHealthStore.claim_probe(provider, model, manual=manual)
    if claimed is None:
        return ProviderHealthStore.public_status(provider, model)
    key, provider, token = claimed
    request = await _connection_check_request()
    probe = _probe_call.set(True)
    try:
        if request is not None:
            # The check is the document reader's own request: its prompt,
            # schema and time limit over a stored public document. It reaches
            # only this connection (an explicit provider bypasses failover),
            # and is timed as that work is, by progress: a thinking model
            # that keeps producing tokens passes as its real work would.
            real_work = _real_work_check.set(True)
            try:
                async with request_deadline(request["timeout_seconds"]):
                    result = await call_llm_json(
                        **request,
                        provider_override=provider,
                        **({"model": model} if model else {}),
                    )
            finally:
                _real_work_check.reset(real_work)
            if not isinstance(result, dict) or not result:
                raise ValueError("The check returned no structured result")
        else:
            async with request_deadline(max(1, settings.LLM_TIMEOUT_SECONDS)):
                result = await call_llm_json(
                    system_prompt='This is a connectivity health probe. Return only {"ok":true}.',
                    user_prompt="Confirm structured generation is available.",
                    schema={
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"ok": {"const": True}},
                        "required": ["ok"],
                    },
                    timeout_seconds=settings.LLM_TIMEOUT_SECONDS,
                    provider_override=provider,
                    **({"model": model} if model else {}),
                )
            if result != {"ok": True}:
                raise ValueError("Probe did not satisfy the generation contract")
        ProviderHealthStore.complete_probe(
            key, token, kind="real_work" if request is not None else "reachability"
        )
    except asyncio.CancelledError:
        ProviderHealthStore.abandon_probe(key, token)
        raise
    except LocalAdmissionTimeout:
        ProviderHealthStore.abandon_probe(key, token, admission_timeout=True)
    except Exception as exc:
        ProviderHealthStore.failed(key, provider, exc, probe_token=token)
    finally:
        _probe_call.reset(probe)
    return ProviderHealthStore.public_status(provider, model)
