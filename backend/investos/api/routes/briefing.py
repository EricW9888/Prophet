from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from investos.db import get_session
from investos.services.briefing import Briefing, current_briefing

router = APIRouter(prefix="/briefing", tags=["briefing"])


@router.get("", response_model=Briefing)
async def get_briefing(session: AsyncSession = Depends(get_session)) -> Briefing:
    """What matters now: the latest ranking, or the recall order labelled as
    not yet ranked."""
    return await current_briefing(session)
