import asyncio
from uuid import UUID

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from investos.db import async_session_maker, get_session
from investos.schemas.integrations import (
    IntegrationSettingsResponse,
    IntegrationSettingsUpdate,
    MailboxIdentityReviewDetail,
    MailboxIdentityReviewPage,
    MailboxIdentityReviewRequest,
    PlaidPublicTokenExchangeRequest,
    ResearchUsageSnapshot,
)
from investos.services.brokerage import BrokerageService, PlaidServiceError
from investos.services.model_catalog import catalog_base_url, fetch_catalog_model_ids
from investos.services.research import ResearchService
from investos.services.runtime_settings import RuntimeSettingsStore

router = APIRouter(prefix="/integrations", tags=["integrations"])


@router.get("/settings", response_model=IntegrationSettingsResponse)
async def get_integration_settings(probe: bool = False):
    return await RuntimeSettingsStore.get_public_settings(probe=probe)


@router.get("/settings/model-catalog", response_model=list[str])
async def list_connection_models(
    connection: str | None = Query(default=None, max_length=120)
):
    llm = RuntimeSettingsStore.load().llm
    if connection is None:
        base_url, key = llm.hosted_base_url, llm.api_key
    else:
        saved = next(
            (item for item in llm.connections if item.name == connection), None
        )
        if saved is None:
            raise HTTPException(
                404, "Save the connection before opening its model catalog."
            )
        base_url, key = saved.base_url, saved.api_key
    if not key or not catalog_base_url(base_url):
        raise HTTPException(
            400, "A saved credential and supported provider endpoint are required."
        )
    try:
        return await fetch_catalog_model_ids(base_url, key)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            502, f"The provider catalog returned HTTP {exc.response.status_code}."
        ) from exc
    except (httpx.RequestError, ValueError) as exc:
        raise HTTPException(502, "The provider catalog could not be read.") from exc


@router.put("/settings", response_model=IntegrationSettingsResponse)
async def update_integration_settings(
    payload: IntegrationSettingsUpdate,
    request: Request,
):
    try:
        updated = await RuntimeSettingsStore.update(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    coordinator = getattr(request.app.state, "automation", None)
    if coordinator:
        coordinator.sync_runtime_jobs()
        if (
            payload.opportunity_discovery is not None
            and payload.opportunity_discovery.universe_scope is not None
        ):
            coordinator.signal_ready_work("universe_scope_changed")
    return updated


@router.get("/research/usage", response_model=ResearchUsageSnapshot)
async def get_research_usage():
    return await ResearchService.current_usage_snapshot()


@router.post("/plaid/link-token")
async def create_plaid_link_token():
    try:
        token = await asyncio.to_thread(BrokerageService.create_link_token)
        return {"link_token": token}
    except PlaidServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/plaid/exchange")
async def exchange_plaid_public_token(payload: PlaidPublicTokenExchangeRequest):
    try:
        return await asyncio.to_thread(
            BrokerageService.exchange_public_token,
            payload.public_token,
        )
    except PlaidServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/plaid/reconcile")
async def reconcile_plaid_holdings(session: AsyncSession = Depends(get_session)):
    try:
        snapshot = await asyncio.to_thread(BrokerageService.fetch_holdings_snapshot)
        result = await PortfolioService(session).reconcile_positions(
            snapshot["holdings"],
            broker_cash=snapshot.get("cash"),
            create_review_items=True,
        )
        return {**result, "snapshot": snapshot}
    except PlaidServiceError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


from investos.schemas.integrations import (
    GmailIntegrationTestRequest,
    GmailIntegrationTestResponse,
)
from investos.services.mailbox import GmailMailboxService
from investos.services.portfolio import PortfolioService


@router.post("/gmail/test", response_model=GmailIntegrationTestResponse)
async def test_gmail_connection(
    payload: GmailIntegrationTestRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        service = GmailMailboxService(session)
        return await service.test_connection(payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/gmail/sync")
async def sync_gmail(session: AsyncSession = Depends(get_session)):
    try:
        service = GmailMailboxService(session)
        result = await service.sync_recent_messages()
        return result
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/gmail/identity-reviews")
async def list_mailbox_identity_reviews(session: AsyncSession = Depends(get_session)):
    return await GmailMailboxService(session).identities.reviews()


@router.get("/gmail/identity-reviews/identical")
async def identical_mailbox_identity_reviews(
    session: AsyncSession = Depends(get_session),
):
    pairs = await GmailMailboxService(session).identities.identical_reviews()
    return {"count": len(pairs)}


@router.post("/gmail/identity-reviews/identical")
async def confirm_identical_mailbox_identity_reviews(
    session: AsyncSession = Depends(get_session),
):
    return await GmailMailboxService(session).identities.confirm_identical()


@router.get("/gmail/identity-reviews/page", response_model=MailboxIdentityReviewPage)
async def mailbox_identity_review_page(
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    query: str = Query("", max_length=200),
    session: AsyncSession = Depends(get_session),
):
    return await GmailMailboxService(session).identities.review_page(
        limit=limit, offset=offset, query=query
    )


@router.get(
    "/gmail/identity-reviews/{evidence_id}", response_model=MailboxIdentityReviewDetail
)
async def mailbox_identity_review(
    evidence_id: UUID, session: AsyncSession = Depends(get_session)
):
    review = await GmailMailboxService(session).identities.review(evidence_id)
    if review is None:
        raise HTTPException(
            status_code=404, detail="Receipt no longer has a pending identity review."
        )
    return review


@router.post("/gmail/identity-reviews/{evidence_id}")
async def reconcile_mailbox_identity(
    evidence_id: UUID,
    payload: MailboxIdentityReviewRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await GmailMailboxService(session).identities.reconcile(
            evidence_id,
            decision=payload.decision,
            existing_evidence_id=payload.existing_evidence_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


async def run_gmail_backfill_background():
    """
    Standalone background task that manages its own session.
    """
    async with async_session_maker() as session:
        try:
            service = GmailMailboxService(session)
            result = await service.backfill_scoped_label()

            import logging

            logger = logging.getLogger(__name__)
            logger.info(
                "Gmail backfill: %s processed, %s created.",
                result.get("processed_messages", 0),
                result.get("transactions_created", 0),
            )

            # The mailbox service rebuilds once, under its import lock, only
            # when transactions changed. A second unlocked rebuild can race sync.
            logger.info("Gmail backfill status: %s", result.get("status"))
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "Gmail backfill background task failed"
            )


@router.post("/gmail/backfill")
async def backfill_gmail(
    background_tasks: BackgroundTasks,
):
    try:
        background_tasks.add_task(run_gmail_backfill_background)
        return {
            "ok": True,
            "status": "started",
            "detail": "Deep backfill scan initiated. Your portfolio will rebuild automatically as transactions are discovered in the background.",
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/gmail/backfill/logs")
async def stream_backfill_logs():
    """
    SSE endpoint to stream the backfill status log file to the frontend.
    """
    import asyncio

    from fastapi.responses import StreamingResponse

    from investos.services.mailbox import REPO_ROOT

    log_path = REPO_ROOT / "data" / "backfill_status.log"

    async def log_generator():
        if not log_path.exists():
            yield "data: [SYSTEM] Log file not found. Backfill may not have started yet.\n\n"
            return

        with open(log_path, "r") as f:
            # Start from the end of the file or recent history
            f.seek(0, 2)
            while True:
                line = f.readline()
                if not line:
                    await asyncio.sleep(0.5)
                    continue
                yield f"data: {line.strip()}\n\n"

    return StreamingResponse(log_generator(), media_type="text/event-stream")
