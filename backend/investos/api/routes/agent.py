from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from investos.core.llm import chosen_route, interactive_work
from investos.db import get_session
from investos.models.evidence import RawEvidence
from investos.schemas.agent import (
    AgentActionLogEntryResponse,
    AgentActionLogResponse,
    AgentConversationHistoryResponse,
    AgentConversationListResponse,
    AgentConversationSummaryResponse,
    AgentConversationUpdateRequest,
    AgentResolveResponse,
    AgentReviewReference,
    AgentTurnJobListResponse,
    AgentTurnJobResponse,
    AgentTurnRequest,
    AgentTurnResponse,
    ChatAttachmentResponse,
)
from investos.services.agent import AgentService
from investos.services.agent_action_log import AgentActionLogService
from investos.services.agent_turn_jobs import start_agent_turn_job
from investos.services.chat_attachments import ChatAttachmentService
from investos.services.chat_turn_state import ChatTurnState
from investos.services.live_jobs import LiveJobTracker

router = APIRouter(prefix="/agent", tags=["agent"])


@router.get("/attachments/capabilities")
async def attachment_capabilities():
    return ChatAttachmentService.capabilities()


@router.post("/attachments", response_model=ChatAttachmentResponse)
async def upload_chat_attachment(
    file: UploadFile = File(...), session: AsyncSession = Depends(get_session)
):
    service = ChatAttachmentService(session)
    try:
        return service.response(await service.upload(file))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/attachments/{attachment_id}/content")
async def chat_attachment_content(
    attachment_id: UUID, session: AsyncSession = Depends(get_session)
):
    service = ChatAttachmentService(session)
    try:
        row = await service.get(attachment_id)
        path = await service.storage.get_object_path(row.storage_path)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(404, "Attachment not found.") from exc
    return FileResponse(
        path,
        media_type=row.content_type,
        filename=row.name,
        content_disposition_type=(
            "inline"
            if row.content_type.startswith("image/")
            or row.content_type == "application/pdf"
            else "attachment"
        ),
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )


def _job_response(tracker: LiveJobTracker, job_id: UUID) -> AgentTurnJobResponse:
    record = tracker.get(job_id)
    if record is None or record.job_kind != "agent_turn":
        raise HTTPException(status_code=404, detail="job_not_found")
    result = AgentTurnResponse.model_validate(record.result) if record.result else None
    return AgentTurnJobResponse(
        job_id=record.id,
        status=record.status,
        request_message=record.request_message,
        request_subject_id=record.request_context.get("subject_id"),
        request_subject_type=record.request_context.get("subject_type"),
        request_evidence_id=(record.request_context.get("resume_payload") or {}).get(
            "evidence_id"
        ),
        request_review_reference=(
            (record.request_context.get("turn_state") or {})
            .get("stages", {})
            .get("referenced_review", {})
            .get("value")
        ),
        request_attachments=record.request_context.get("attachments", []),
        session_id=record.session_id,
        created_at=record.created_at,
        updated_at=record.updated_at,
        retry_at=record.retry_at,
        resumable=bool(record.request_context.get("resume_payload"))
        and ChatTurnState.can_resume(record.request_context),
        events=[
            {
                "phase": event.phase,
                "message": event.message,
                "created_at": event.created_at,
                "detail": event.detail,
            }
            for event in record.events
            if event.phase != "thinking"
        ],
        result=result,
        error=record.error,
    )


@router.post("/turn", response_model=AgentTurnResponse)
async def run_agent_turn(
    payload: AgentTurnRequest,
    session: AsyncSession = Depends(get_session),
):
    choice = chosen_route.set(payload.model_choice)
    try:
        async with interactive_work():
            return await AgentService(session).handle_turn(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        chosen_route.reset(choice)


@router.get("/model-choices")
async def model_choices():
    """What Chat can answer with: Automatic (the Settings order), then each
    enabled model in that order, with whether it can take a Chat turn now and
    why not."""
    from investos.core.llm import _routes
    from investos.core.provider_health import connection_statuses
    from investos.core.providers import llm_provider_capability
    from investos.services.runtime_settings import RuntimeSettingsStore

    runtime = RuntimeSettingsStore.load().llm
    health = {status["name"]: status for status in connection_statuses(runtime=runtime)}

    def entry(connection):
        status = health.get(connection.name) or {}
        capability = llm_provider_capability(connection.provider)
        kind_label = capability.label if capability else connection.provider
        private = bool(connection.private_context)
        return {
            "key": connection.name,
            # The model usually tells two connections apart; where two share
            # one, their place in Settings does.
            "label": connection.model or kind_label,
            "position": runtime.connections.index(connection) + 1,
            "kind": connection.provider,
            "model": connection.model,
            "state": status.get("state") or "unobserved",
            "failure_code": status.get("failure_code"),
            "configuration_issue": status.get("configuration_issue"),
            "next_probe_at": status.get("next_probe_at"),
            # The connection's health as Settings shows it, so Chat describes
            # it in the same words.
            "health": status,
            "private_context": private,
            "available": bool(private and status.get("available")),
        }

    entries = {c.name: entry(c) for c in runtime.connections if c.enabled}
    ordered = [entries[route.name] for route in _routes("chat", False, runtime=runtime)]
    automatic = next((item for item in ordered if item["available"]), None)
    ordered += [item for item in entries.values() if item not in ordered]
    return {
        "automatic_now": automatic["label"] if automatic else None,
        "choices": ordered,
    }


@router.get("/references", response_model=AgentReviewReference)
async def read_attached_record(
    review_item_id: UUID | None = None,
    pattern_run_id: UUID | None = None,
    session: AsyncSession = Depends(get_session),
):
    """The record a Chat link attaches, as the question will carry it."""
    try:
        payload = AgentTurnRequest(
            message="",
            review_item_id=review_item_id,
            pattern_run_id=pattern_run_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not (review_item_id or pattern_run_id):
        raise HTTPException(status_code=422, detail="Name the record to attach.")
    try:
        return await AgentService(session).read_review_reference(payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/turn-jobs", response_model=AgentTurnJobResponse)
async def create_agent_turn_job(
    payload: AgentTurnRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    tracker: LiveJobTracker = request.app.state.live_jobs
    attachments = ChatAttachmentService(session)
    agent = AgentService(session)
    turn_state = ChatTurnState(ChatTurnState.initial(), lambda: None)
    if payload.review_item_id or payload.pattern_run_id:
        try:
            review = await turn_state.run(
                "referenced_review", lambda: agent.read_review_reference(payload)
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        payload = payload.model_copy(update={"evidence_id": review.evidence_id})
    if payload.evidence_id and not await session.get(RawEvidence, payload.evidence_id):
        raise HTTPException(
            status_code=404, detail="The linked evidence record is no longer available."
        )
    try:
        files = (
            await attachments.resolve(payload.attachment_ids)
            if payload.attachment_ids
            else []
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload = payload.model_copy(update={"session_id": payload.session_id or uuid4()})
    record = tracker.create_job(
        request_message=payload.message,
        session_id=payload.session_id,
        request_context={
            "subject_id": str(payload.subject_id) if payload.subject_id else None,
            "subject_type": payload.subject_type,
            "attachments": [
                attachments.response(row).model_dump(mode="json") for row in files
            ],
            "resume_payload": payload.model_dump(mode="json"),
            "turn_state": turn_state.data,
        },
    )
    start_agent_turn_job(tracker, record, payload)
    return _job_response(tracker, record.id)


@router.get("/turn-jobs", response_model=AgentTurnJobListResponse)
async def list_agent_turn_jobs(
    request: Request,
    status: str | None = None,
    limit: int = 30,
):
    tracker: LiveJobTracker = request.app.state.live_jobs
    jobs = [
        _job_response(tracker, record.id)
        for record in tracker.list_jobs(
            status=status, job_kind="agent_turn", limit=limit
        )
    ]
    return AgentTurnJobListResponse(jobs=jobs)


@router.get("/turn-jobs/{job_id}", response_model=AgentTurnJobResponse)
async def get_agent_turn_job(job_id: UUID, request: Request):
    tracker: LiveJobTracker = request.app.state.live_jobs
    return _job_response(tracker, job_id)


@router.post("/turn-jobs/{job_id}/cancel")
async def cancel_agent_turn_job(job_id: UUID, request: Request):
    tracker: LiveJobTracker = request.app.state.live_jobs
    success = tracker.cancel_job(job_id)
    if not success:
        raise HTTPException(status_code=404, detail="job_not_found_or_not_cancellable")
    return {"ok": True, "detail": "Job cancellation signal sent."}


@router.post("/resolve", response_model=AgentResolveResponse)
async def resolve_agent_context(
    payload: AgentTurnRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await AgentService(session).resolve_context(
            message=payload.message,
            subject_id=payload.subject_id,
            subject_type=payload.subject_type,
            session_id=payload.session_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/history", response_model=AgentConversationHistoryResponse)
async def get_agent_history(
    session_id: UUID | None = None,
    subject_id: UUID | None = None,
    subject_type: str = "entity",
    include_artifacts: bool = False,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await AgentService(session).conversation_history(
            session_id=session_id,
            subject_id=subject_id,
            subject_type=subject_type,
            include_artifacts=include_artifacts,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/conversations", response_model=AgentConversationListResponse)
async def list_agent_conversations(session: AsyncSession = Depends(get_session)):
    try:
        return await AgentService(session).list_conversations()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch(
    "/conversations/{session_id}", response_model=AgentConversationSummaryResponse
)
async def update_agent_conversation(
    session_id: UUID,
    payload: AgentConversationUpdateRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await AgentService(session).update_conversation(
            session_id, title=payload.title, archived=payload.archived
        )
    except ValueError as exc:
        if str(exc) == "conversation_not_found":
            raise HTTPException(status_code=404, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/actions", response_model=AgentActionLogResponse)
async def list_agent_actions(limit: int = 40):
    items = AgentActionLogService.recent(limit=max(1, min(limit, 200)))
    return AgentActionLogResponse(
        actions=[AgentActionLogEntryResponse.model_validate(item) for item in items]
    )
