"""Resume checkpointed chat work until a non-replayable state-change boundary."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from investos.config import settings
from investos.core.llm import (
    _cooldown_remaining,
    chosen_route,
    compact_exception_message,
    interactive_work,
)
from investos.core.provider_health import (
    ProviderHealthStore,
    _connection_provider,
    probe_route,
    retryable_provider_failure,
    watched_route,
)
from investos.db import async_session_maker
from investos.schemas.agent import AgentTurnRequest, AgentTurnResponse
from investos.services.agent import AgentService
from investos.services.chat_turn_state import ChatTurnState

logger = logging.getLogger(__name__)

PERMANENT_CODES = {
    "http_400",
    "http_401",
    "http_403",
    "http_404",
    "http_410",
    "http_422",
}


def retryable(exc):
    return retryable_provider_failure(exc)


def waiting_route(record):
    """The connection this question waits for: the first in the owner's order
    that can answer now, else the one that is checked again soonest."""
    return watched_route(images=record.request_context.get("wait_role") == "reader")


def _cooldown_for(connection, model):
    if connection is None:
        return 0
    return _cooldown_remaining(_connection_provider(connection), model)


# A retry that fails again before finishing any new stage must wait before
# the next one, twice as long each time, up to this many seconds. The first
# failure waits only for the provider, as before.
MAX_RETRY_BACKOFF_SECONDS = 900


def backoff_after_failure(record) -> float:
    """Seconds this question must wait, whatever the provider's health says.

    Zero after the first failure. While retries keep failing without
    completing a new stage, the wait doubles; completing a stage resets it.
    The earliest restart is saved with the question, so a backend restart
    keeps it.
    """
    stages = len((record.request_context.get("turn_state") or {}).get("stages") or {})
    previous = record.request_context.get("retry_streak") or {}
    streak = previous.get("count", 0) + 1 if previous.get("stages") == stages else 1
    record.request_context["retry_streak"] = {"stages": stages, "count": streak}
    seconds = (
        0.0
        if streak == 1
        else min(
            MAX_RETRY_BACKOFF_SECONDS,
            settings.CHAT_JOB_HEALTH_POLL_SECONDS * 2 ** (streak - 2),
        )
    )
    record.request_context["not_before"] = (
        datetime.now(UTC) + timedelta(seconds=seconds)
    ).isoformat()
    return seconds


def retry_time(health, cooldown=0):
    now = datetime.now(UTC)
    candidates = [
        now + timedelta(seconds=max(cooldown, settings.CHAT_JOB_HEALTH_POLL_SECONDS))
    ]
    for field in ("next_probe_at", "lease_until"):
        if health.get(field):
            candidates.append(
                datetime.fromisoformat(health[field].replace("Z", "+00:00"))
            )
    return max(candidates)


async def wait_for_capacity(tracker, record):
    while record.status == "deferred":
        # After repeated failures the backoff holds even if a connection
        # looks free: the failure may not be about that connection.
        not_before = record.request_context.get("not_before")
        remaining = (
            (datetime.fromisoformat(not_before) - datetime.now(UTC)).total_seconds()
            if not_before
            else 0
        )
        if remaining > 0:
            await asyncio.sleep(min(remaining, settings.CHAT_JOB_HEALTH_POLL_SECONDS))
            continue
        connection, model, health = waiting_route(record)
        if health.get("failure_code") in PERMANENT_CODES or health["state"] in {
            "waiting_for_config",
            "storage_unavailable",
        }:
            raise RuntimeError(
                "The AI provider needs configuration or repair before this question can continue."
            )
        cooldown = _cooldown_for(connection, model)
        if ProviderHealthStore.can_admit_work(health) and not cooldown:
            return
        next_probe = health.get("next_probe_at")
        if not cooldown and (
            not next_probe
            or datetime.fromisoformat(next_probe.replace("Z", "+00:00"))
            <= datetime.now(UTC)
        ):
            health = await probe_route(connection, model)
            if ProviderHealthStore.can_admit_work(health):
                return
        planned = retry_time(health, cooldown)
        record.retry_at = planned
        delay = min(
            settings.CHAT_JOB_HEALTH_POLL_SECONDS,
            max(0.05, (planned - datetime.now(UTC)).total_seconds()),
        )
        await asyncio.sleep(delay)


def start_agent_turn_job(tracker, record, payload=None):
    if record._task and not record._task.done():
        return record._task
    if record.status in {"completed", "error", "cancelled"}:
        return None
    saved = record.request_context.get("resume_payload")
    request = AgentTurnRequest.model_validate(saved) if saved else payload
    if request is None:
        raise ValueError("The original question is unavailable.")
    if saved and (
        request.session_id is None
        or record.session_id != request.session_id
        or not ChatTurnState.can_resume(record.request_context)
        or (not record.request_context.get("turn_state") and request.auto_execute)
    ):
        raise ValueError(
            "The saved request cannot be safely replayed; inspect its activity before retrying."
        )

    state = (
        ChatTurnState(record.request_context["turn_state"], tracker._save_to_disk)
        if "turn_state" in record.request_context
        else None
    )

    async def run():
        role = record.request_context.get("wait_role", "analyst")

        async def progress(phase, message, detail=None):
            nonlocal role
            # The question waits on the model of the step it is in: the
            # image reader while files are read, the analyst after.
            if phase == "reading_files":
                if (detail or {}).get("model"):
                    role = "reader"
            else:
                role = "analyst"
            tracker.add_event(record.id, phase=phase, message=message, detail=detail)

        try:
            while record.status not in {"cancelled", "completed", "error"}:
                if record.status == "deferred":
                    await wait_for_capacity(tracker, record)
                tracker.mark_running(
                    record.id,
                    task=asyncio.current_task(),
                    message=(
                        "Continuing this question."
                        if saved
                        else "Prophet started this turn."
                    ),
                )
                choice = chosen_route.set(request.model_choice)
                try:
                    async with interactive_work(), async_session_maker() as session:
                        result = await AgentService(session).handle_turn(
                            request,
                            progress_callback=progress,
                            **({"conversation_request_id": record.id} if saved else {}),
                            **({"turn_state": state} if state is not None else {}),
                        )
                    tracker.complete(record.id, result=result.model_dump(mode="json"))
                    return
                except Exception as exc:
                    if (
                        not saved
                        or not ChatTurnState.can_resume(record.request_context)
                        or not retryable(exc)
                    ):
                        raise
                    record.request_context["wait_role"] = role
                    connection, model, health = waiting_route(record)
                    if health.get("failure_code") in PERMANENT_CODES:
                        raise
                    retry_at = max(
                        retry_time(health, _cooldown_for(connection, model)),
                        datetime.now(UTC)
                        + timedelta(seconds=backoff_after_failure(record)),
                    )
                    logger.warning(
                        "Chat question %s waits until %s after: %s",
                        record.id,
                        retry_at.isoformat(timespec="seconds"),
                        compact_exception_message(exc),
                    )
                    tracker.defer(
                        record.id,
                        retry_at=retry_at,
                        message="Waiting for the AI provider. Completed work is saved; this question will resume automatically.",
                    )
                finally:
                    chosen_route.reset(choice)
        except asyncio.CancelledError:
            # User cancellation is already marked; shutdown leaves a resumable job.
            pass
        except Exception as exc:
            tracker.fail(record.id, error=compact_exception_message(exc))
        finally:
            if record._task is asyncio.current_task():
                record._task = None

    task = asyncio.create_task(run())
    record._task = task
    return task


def resume_agent_turns(tracker):
    for record in tracker.list_jobs(status="active", job_kind="agent_turn", limit=None):
        if record.request_context.get("resume_payload"):
            try:
                start_agent_turn_job(tracker, record)
            except ValueError as exc:
                tracker.fail(record.id, error=compact_exception_message(exc))


async def recover_completed_chat_exchanges(tracker) -> int:
    """Recover durable replies retained by the job tracker before resuming work."""
    recovered = 0
    jobs = tracker.list_jobs(status="completed", job_kind="agent_turn", limit=None)
    for job in reversed(jobs):
        if not (job.request_context.get("resume_payload") and job.result):
            continue
        try:
            response = AgentTurnResponse.model_validate(job.result)
            if response.session_id != job.session_id:
                continue
            async with async_session_maker() as session:
                recovered += await AgentService(session).ensure_saved_chat_exchange(
                    job.id, job.request_message, response, requested_at=job.created_at
                )
        except Exception as exc:
            logger.warning(
                "Could not recover a saved Chat reply (%s)", type(exc).__name__
            )
    return recovered
