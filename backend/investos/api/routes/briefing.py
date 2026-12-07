from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from investos.db import get_session
from investos.services.briefing import (
    Briefing,
    current_briefing,
    record_feedback,
    usefulness,
)

router = APIRouter(prefix="/briefing", tags=["briefing"])


@router.get("", response_model=Briefing)
async def get_briefing(
    request: Request, session: AsyncSession = Depends(get_session)
) -> Briefing:
    """Serve the available cards alongside the live state of their refresh."""
    briefing = await current_briefing(session)
    coordinator = getattr(request.app.state, "automation", None)
    if coordinator is not None:
        job = next(
            (item for item in coordinator.status() if item.name == "briefing_refresh"),
            None,
        )
        if job is not None and job.enabled:
            briefing.refresh_state = (
                "running"
                if job.is_running
                else {"deferred": "waiting_for_model", "error": "failed"}.get(
                    job.last_status
                )
            )
    return briefing


class BriefingFeedbackRequest(BaseModel):
    key: str
    action: str


@router.post("/feedback")
async def post_feedback(payload: BriefingFeedbackRequest) -> dict:
    """Record that the owner investigated a story or dismissed it as not
    relevant; a dismissed story is not offered again."""
    try:
        return usefulness(record_feedback(payload.key, payload.action))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/usefulness")
async def get_usefulness() -> dict:
    """Stories shown, investigated and dismissed so far."""
    return usefulness()
