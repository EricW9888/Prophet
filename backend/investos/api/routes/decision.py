from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from investos.db import get_session
from investos.schemas.decision import (
    DecisionJournalCreate,
    DecisionJournalResponse,
    DecisionReviewCreate,
    DecisionReviewResponse,
    TradeWhyUpdate,
)
from investos.services.decision import DecisionService
from investos.services.outcome_summary import OutcomeSummaryService

router = APIRouter(prefix="/decisions", tags=["decisions"])


@router.get("", response_model=list[DecisionJournalResponse])
async def list_decisions(session: AsyncSession = Depends(get_session)):
    return await DecisionService(session).list_decisions()


@router.get("/outcomes")
async def outcome_summary(session: AsyncSession = Depends(get_session)):
    """What the learning loop has scored so far: counts, rates, latest results."""
    return await OutcomeSummaryService(session).summary()


@router.get("/trades")
async def trade_journal(session: AsyncSession = Depends(get_session)):
    """Each recorded buy and sale against the benchmark since, with its reason."""
    return await DecisionService(session).trade_journal()


@router.put("/trades/{transaction_id}/why")
async def set_trade_why(
    transaction_id: UUID,
    payload: TradeWhyUpdate,
    session: AsyncSession = Depends(get_session),
):
    result = await DecisionService(session).set_trade_why(transaction_id, payload.why)
    if result is None:
        raise HTTPException(status_code=404, detail="Trade not found.")
    return result


@router.post("", response_model=DecisionJournalResponse)
async def create_decision(
    payload: DecisionJournalCreate,
    session: AsyncSession = Depends(get_session),
):
    return await DecisionService(session).create_decision(payload)


@router.post("/reviews", response_model=DecisionReviewResponse)
async def create_review(
    payload: DecisionReviewCreate,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await DecisionService(session).create_review(payload)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
