from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.core.provider_health import (
    BudgetBelowObservedLatency,
    LLMProviderCooldownError,
    LocalAdmissionTimeout,
    connection_statuses,
    overall_status,
    probe_connection,
)
from investos.db import get_session
from investos.models.coverage import CoverageMap, QuestionHistory, UnresolvedQuestion
from investos.schemas.automation import AutomationJobStatus, AutomationStatusResponse
from investos.schemas.profile import UnresolvedQuestionResponse
from investos.services.question_lifecycle import (
    ACTIVE_QUESTION_STATUSES,
    QuestionLifecycleService,
)

router = APIRouter(prefix="/automation", tags=["automation"])

_MODEL_ADMISSION_OUTCOMES = {
    error.__name__
    for error in (
        BudgetBelowObservedLatency,
        LLMProviderCooldownError,
        LocalAdmissionTimeout,
    )
}


@router.get("/provider-health")
async def provider_health(session: AsyncSession = Depends(get_session)):
    """Each connection's health, the work at it now, and the last work it
    answered (from the model call record, within a week)."""
    from datetime import UTC, datetime, timedelta

    from investos.models.model_call import ModelCall

    connections = connection_statuses()
    latest = (
        select(
            ModelCall.connection,
            ModelCall.job,
            ModelCall.started_at,
            func.row_number()
            .over(
                partition_by=ModelCall.connection,
                order_by=ModelCall.started_at.desc(),
            )
            .label("rank"),
        )
        .where(
            ModelCall.outcome == "ok",
            func.coalesce(ModelCall.role, "") != "health_check",
            ModelCall.started_at >= datetime.now(UTC) - timedelta(days=7),
        )
        .subquery()
    )
    last_work = {
        name: {"job": job, "at": at}
        for name, job, at in (
            await session.execute(
                select(latest.c.connection, latest.c.job, latest.c.started_at).where(
                    latest.c.rank == 1
                )
            )
        ).all()
    }

    def total(kind, outcome):
        return func.sum(ModelCall.checks[kind][outcome].as_integer())

    checked = {
        name: {
            "relationship_checks": (
                {"kept": int(kept), "rejected": int(rejected or 0)}
                if kept is not None
                else None
            ),
            "quote_checks": (
                {"found": int(found), "missing": int(missing or 0)}
                if found is not None
                else None
            ),
        }
        for name, kept, rejected, found, missing in (
            await session.execute(
                select(
                    ModelCall.connection,
                    total("relationships", "kept"),
                    total("relationships", "rejected"),
                    total("quotes", "found"),
                    total("quotes", "missing"),
                )
                .where(
                    ModelCall.checks.is_not(None),
                    ModelCall.started_at >= datetime.now(UTC) - timedelta(days=7),
                )
                .group_by(ModelCall.connection)
            )
        ).all()
    }
    unchecked = {"relationship_checks": None, "quote_checks": None}
    for connection in connections:
        connection["last_work"] = last_work.get(connection["name"])
        # Over a week: relationships it proposed that passed Prophet's checks
        # (the quote is in the source, both names appear), and event, fact and
        # claim quotes found word for word in the source.
        connection.update(checked.get(connection["name"], unchecked))
    return {**overall_status(), "connections": connections}


@router.get("/model-calls")
async def model_calls(hours: int = 24, session: AsyncSession = Depends(get_session)):
    """What each model did: per connection and model, the calls in the last
    ``hours``, how many answered, why the rest did not, and typical time; with
    the latest attempts."""
    from datetime import UTC, datetime, timedelta

    from investos.models.model_call import ModelCall

    window_hours = max(1, min(hours, 24 * 30))
    since = datetime.now(UTC) - timedelta(hours=window_hours)
    health_check = func.coalesce(ModelCall.role == "health_check", False)
    rows = (
        await session.execute(
            select(
                ModelCall.connection,
                ModelCall.provider,
                ModelCall.model,
                health_check,
                ModelCall.outcome,
                func.count(),
                func.percentile_cont(0.5).within_group(ModelCall.duration_ms),
                func.max(ModelCall.started_at),
            )
            .where(ModelCall.started_at >= since)
            .group_by(
                ModelCall.connection,
                ModelCall.provider,
                ModelCall.model,
                health_check,
                ModelCall.outcome,
            )
        )
    ).all()
    models: dict = {}
    for (
        connection,
        provider,
        model,
        is_check,
        outcome,
        count,
        median_ms,
        last_at,
    ) in rows:
        entry = models.setdefault(
            (connection, provider, model),
            {
                "connection": connection,
                "provider": provider,
                "model": model,
                "calls": 0,
                "answered": 0,
                "health_checks": 0,
                "health_passed": 0,
                "deferred": 0,
                "defer_reasons": {},
                "failures": {},
                "median_answer_ms": None,
                "last_at": None,
                "last_work_answer_at": None,
            },
        )
        if is_check:
            entry["health_checks"] += count
            if outcome == "ok":
                entry["health_passed"] = count
        else:
            entry["calls"] += count
            if outcome == "ok":
                entry["answered"] = count
                entry["last_work_answer_at"] = last_at
                entry["median_answer_ms"] = (
                    None if median_ms is None else int(median_ms)
                )
            else:
                entry["failures"][outcome] = count
                if outcome in _MODEL_ADMISSION_OUTCOMES:
                    entry["deferred"] += count
                    entry["defer_reasons"][outcome] = count
        if last_at and (entry["last_at"] is None or last_at > entry["last_at"]):
            entry["last_at"] = last_at
    recent = (
        await session.scalars(
            select(ModelCall)
            .where(ModelCall.started_at >= since)
            .order_by(ModelCall.started_at.desc(), ModelCall.id)
            .limit(25)
        )
    ).all()
    return {
        "hours": window_hours,
        "models": sorted(
            models.values(), key=lambda item: (-item["answered"], -item["calls"])
        ),
        "recent": [
            {
                "started_at": call.started_at,
                "duration_ms": call.duration_ms,
                "caller": call.caller,
                "job": call.job,
                "role": call.role,
                "connection": call.connection,
                "provider": call.provider,
                "model": call.model,
                "outcome": call.outcome,
                "deferred": (
                    call.role != "health_check"
                    and call.outcome in _MODEL_ADMISSION_OUTCOMES
                ),
            }
            for call in recent
        ],
    }


@router.post("/provider-health/connections/{name}/probe")
async def probe_connection_health(name: str):
    status = await probe_connection(name, manual=True)
    if status is None:
        raise HTTPException(
            status_code=404, detail="No enabled connection by that name."
        )
    return status


@router.post("/provider-health/probe")
async def probe_provider_health(request: Request):
    coordinator = getattr(request.app.state, "automation", None)
    if coordinator is not None and coordinator.enabled:
        await coordinator.run_job("provider_health_probe")
        return overall_status()
    for connection in connection_statuses():
        await probe_connection(connection["name"], manual=True)
    return overall_status()


@router.get("/questions")
async def question_backlog(
    view: Literal["active", "answered", "history"] = "active",
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    lifecycle = QuestionLifecycleService(session)
    query = select(UnresolvedQuestion)
    if view == "active":
        query = query.join(CoverageMap).where(
            UnresolvedQuestion.status.in_(ACTIVE_QUESTION_STATUSES),
            lifecycle.research_scope_clause(),
        )
        query = query.order_by(
            UnresolvedQuestion.next_review_at.asc().nullsfirst(),
            UnresolvedQuestion.urgency.desc(),
            UnresolvedQuestion.id,
        )
    else:
        last_history = (
            select(func.max(QuestionHistory.created_at))
            .where(QuestionHistory.question_id == UnresolvedQuestion.id)
            .correlate(UnresolvedQuestion)
            .scalar_subquery()
        )
        status = (
            UnresolvedQuestion.status == "answered"
            if view == "answered"
            else UnresolvedQuestion.status.not_in(ACTIVE_QUESTION_STATUSES)
        )
        query = query.where(status).order_by(
            func.coalesce(last_history, UnresolvedQuestion.created_at).desc(),
            UnresolvedQuestion.id,
        )
    total = await session.scalar(
        select(func.count()).select_from(query.order_by(None).subquery())
    )
    rows = (await session.scalars(query.offset(offset).limit(20))).all()
    return {
        **await lifecycle.snapshot(),
        "view": view,
        "offset": offset,
        "total": total,
        "items": [
            UnresolvedQuestionResponse.model_validate(row).model_dump(mode="json")
            for row in rows
        ],
    }


@router.get("/questions/{question_id}/history")
async def question_history(
    question_id: UUID,
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    if await session.get(UnresolvedQuestion, question_id) is None:
        raise HTTPException(404, "Question not found")
    rows = (
        await session.scalars(
            select(QuestionHistory)
            .where(QuestionHistory.question_id == question_id)
            .order_by(QuestionHistory.created_at.desc(), QuestionHistory.id)
            .offset(offset)
            .limit(100)
        )
    ).all()
    total = await session.scalar(
        select(func.count())
        .select_from(QuestionHistory)
        .where(QuestionHistory.question_id == question_id)
    )
    return {
        "total": total,
        "offset": offset,
        "items": [
            dict(
                id=str(row.id),
                event_type=row.event_type,
                detail=row.detail_json,
                created_at=row.created_at.isoformat(),
            )
            for row in rows
        ],
    }


class QuestionDecision(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    action: Literal["renew", "retire"]
    reason: str = Field(min_length=1, max_length=500)


@router.post(
    "/questions/{question_id}/decision", response_model=UnresolvedQuestionResponse
)
async def question_decision(
    question_id: UUID,
    payload: QuestionDecision,
    session: AsyncSession = Depends(get_session),
):
    question = await session.get(UnresolvedQuestion, question_id, with_for_update=True)
    if question is None:
        raise HTTPException(404, "Question not found")
    if question.superseded_by_id is not None:
        raise HTTPException(
            409, "Use the canonical question before changing its work budget"
        )
    lifecycle = QuestionLifecycleService(session)
    if payload.action == "renew" and not await session.scalar(
        select(UnresolvedQuestion.id)
        .join(CoverageMap)
        .where(UnresolvedQuestion.id == question.id, lifecycle.research_scope_clause())
    ):
        raise HTTPException(
            409,
            "This question needs a retained source lead or a tracked subject before renewal",
        )
    lifecycle.record(
        question,
        "owner_decision",
        action=payload.action,
        reason=payload.reason,
        previous_research_attempts=question.research_attempt_count,
        previous_resolution_attempts=question.resolution_attempt_count,
    )
    if payload.action == "renew":
        question.research_attempt_count = question.resolution_attempt_count = 0
        lifecycle.transition(
            question,
            status="needs_research",
            outcome="owner_renewed",
            next_action="research",
        )
    else:
        lifecycle.transition(question, status="archived", outcome="owner_retired")
    await session.commit()
    return question


@router.get("/status", response_model=AutomationStatusResponse)
async def get_automation_status(request: Request):
    coordinator = getattr(request.app.state, "automation", None)
    jobs = []
    if coordinator:
        jobs = [
            AutomationJobStatus.model_validate(item) for item in coordinator.status()
        ]
    return AutomationStatusResponse(
        automation_enabled=bool(coordinator and coordinator.enabled),
        jobs=jobs,
        provider_health=overall_status(),
    )


@router.post("/run/{job_name}", response_model=AutomationStatusResponse)
async def run_automation_job(job_name: str, request: Request):
    coordinator = getattr(request.app.state, "automation", None)
    if not coordinator or not coordinator.enabled:
        raise HTTPException(
            status_code=503, detail="Automation coordinator is not running"
        )
    try:
        await coordinator.run_job(job_name)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return await get_automation_status(request)
