import logging
import time
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings
from investos.core.llm import compact_exception_message
from investos.core.uploads import read_upload_limited
from investos.db import get_session
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.models.portfolio import BrokerEquityStatement, CashLedgerEntry
from investos.schemas.broker_equity import (
    BrokerEquityHistory,
    BrokerStatementInput,
    BrokerStatementSave,
)
from investos.schemas.portfolio import (
    MailboxTransactionReconcileRequest,
    MailboxTransactionReconcileResponse,
    PortfolioImportResponse,
    PortfolioOverviewResponse,
    PortfolioSimpleImportRequest,
    PositionResponse,
    ReconcileRequest,
    ReconcileResponse,
    ReconcileTextRequest,
    ResearchObjectCreate,
    ResearchObjectResponse,
    SecuritySymbolChangeRequest,
    TransactionCorrectionRequest,
    TransactionCorrectionResponse,
    TransactionCreate,
    TransactionCreateByTicker,
    TransactionResponse,
)
from investos.services.broker_equity import BrokerEquityService, StaleStatementPreview
from investos.services.market_data import MarketDataService
from investos.services.portfolio import PortfolioService
from investos.services.security_catalog import SecurityCatalogService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/portfolio", tags=["portfolio"])


@router.post("/securities/{security_id}/symbol")
async def correct_security_symbol(
    security_id: UUID,
    payload: SecuritySymbolChangeRequest,
    session: AsyncSession = Depends(get_session),
):
    try:
        return await SecurityCatalogService(session).change_symbol(security_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/securities/{security_id}/symbol-history")
async def security_symbol_history(
    security_id: UUID, session: AsyncSession = Depends(get_session)
):
    rows = (
        await session.scalars(
            select(KnowledgeMutation)
            .where(
                KnowledgeMutation.node_type == "security",
                KnowledgeMutation.node_id == security_id,
                KnowledgeMutation.change_type == "symbol_change",
            )
            .order_by(KnowledgeMutation.created_at)
        )
    ).all()
    return [
        {
            "id": row.id,
            "recorded_at": row.created_at,
            "reason": row.reason,
            "actor": row.actor,
            **row.metadata_json,
        }
        for row in rows
    ]


MAILBOX_RECONCILIATION_CONFIRMATION = "RECONCILE MAILBOX TRANSACTIONS"


@router.get("/positions", response_model=list[PositionResponse])
async def list_positions(
    list_type: str = "holding", session: AsyncSession = Depends(get_session)
):
    svc = PortfolioService(session)
    return await svc.list_positions(list_type=list_type)


_last_overview_refresh: dict[str, float] = {"at": 0.0}
_OVERVIEW_REFRESH_THROTTLE_SECONDS = 30.0


@router.get("/overview", response_model=PortfolioOverviewResponse)
async def get_portfolio_overview(
    refresh: bool = True,
    session: AsyncSession = Depends(get_session),
):
    """Return the portfolio overview.

    By default this refreshes live market prices on load (throttled so repeated
    loads don't hammer the data provider) so the page reflects current quotes
    rather than the last background snapshot. Pass ``refresh=false`` to skip.
    """
    if refresh:
        now = time.monotonic()
        if now - _last_overview_refresh["at"] >= _OVERVIEW_REFRESH_THROTTLE_SECONDS:
            _last_overview_refresh["at"] = now
            try:
                await MarketDataService(session).refresh_live_prices()
            except Exception as exc:
                # A failed refresh must not block the page, and the page must
                # not show prices that were never saved: every other screen
                # reads the stored ones (2026-12-01: two account values).
                await session.rollback()
                logger.warning(
                    "Overview price refresh failed; showing stored prices: %s",
                    compact_exception_message(exc),
                )
    svc = PortfolioService(session)
    return await svc.overview()


@router.post("/reconcile", response_model=ReconcileResponse)
async def reconcile_positions(
    payload: ReconcileRequest,
    session: AsyncSession = Depends(get_session),
):
    """Compare the reconstructed book to an authoritative broker snapshot.

    Discrepancies are returned and (by default) queued for human review,
    rather than silently overwriting the evidence-built book.
    """
    svc = PortfolioService(session)
    snapshot = (
        [{"ticker": h.ticker, "quantity": h.quantity} for h in payload.holdings]
        if payload.holdings is not None
        else None
    )
    return await svc.reconcile_positions(
        snapshot,
        broker_cash=payload.cash,
        create_review_items=payload.create_review_items,
        listed_only=payload.listed_only,
    )


@router.get("/broker-equity", response_model=BrokerEquityHistory)
async def broker_equity_history(session: AsyncSession = Depends(get_session)):
    return await BrokerEquityService(session).history()


@router.post("/broker-equity/preview")
async def preview_broker_equity(
    payload: BrokerStatementInput, session: AsyncSession = Depends(get_session)
):
    try:
        return await BrokerEquityService(session).preview(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/broker-equity")
async def save_broker_equity(
    payload: BrokerStatementSave, session: AsyncSession = Depends(get_session)
):
    try:
        receipt = await BrokerEquityService(session).save(
            payload.statement, payload.preview_token
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except StaleStatementPreview as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"id": receipt}


@router.get("/broker-equity/{receipt_id}")
async def broker_equity_receipt(
    receipt_id: UUID, session: AsyncSession = Depends(get_session)
):
    receipt = await session.get(BrokerEquityStatement, receipt_id)
    if receipt is None:
        raise HTTPException(
            status_code=404, detail="Broker statement receipt not found"
        )
    alternatives = (
        await session.execute(
            select(BrokerEquityStatement.id, BrokerEquityStatement.recorded_at)
            .where(
                BrokerEquityStatement.as_of == receipt.as_of,
                BrokerEquityStatement.id != receipt.id,
            )
            .order_by(
                BrokerEquityStatement.recorded_at.desc(),
                BrokerEquityStatement.id.desc(),
            )
            .limit(20)
        )
    ).all()
    return {
        "id": receipt.id,
        "recorded_at": receipt.recorded_at,
        "statement_hash": receipt.statement_hash,
        "statement": receipt.statement,
        "reconciliation_at_import": receipt.reconciliation,
        "other_receipts_at_this_time": [
            {"id": row.id, "recorded_at": row.recorded_at} for row in alternatives
        ],
    }


@router.get("/cash-entries/{entry_id}")
async def portfolio_cash_receipt(
    entry_id: UUID, session: AsyncSession = Depends(get_session)
):
    entry = await session.get(CashLedgerEntry, entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Cash ledger receipt not found")
    return {
        "id": entry.id,
        "entry_type": entry.entry_type,
        "amount": str(entry.amount),
        "executed_at": entry.executed_at,
        "transaction_id": entry.transaction_id,
    }


@router.post("/reconcile/text", response_model=ReconcileResponse)
async def reconcile_positions_from_text(
    payload: ReconcileTextRequest,
    session: AsyncSession = Depends(get_session),
):
    """Reconcile against a pasted/CSV holdings snapshot (e.g. a Robinhood
    statement export). The snapshot is parsed deterministically — no LLM."""
    svc = PortfolioService(session)
    try:
        parsed = svc.parse_holdings_snapshot(payload.text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not parsed["holdings"] and parsed["cash"] is None:
        raise HTTPException(
            status_code=422,
            detail="Could not parse any holdings. Use lines like 'EXMPL 10' or a CSV with Symbol/Quantity columns.",
        )
    return await svc.reconcile_positions(
        parsed["holdings"] or None,
        broker_cash=parsed["cash"],
        create_review_items=payload.create_review_items,
        listed_only=payload.listed_only,
    )


@router.post(
    "/transactions/reconcile-mailbox",
    response_model=MailboxTransactionReconcileResponse,
)
async def reconcile_mailbox_transactions(
    payload: MailboxTransactionReconcileRequest,
    session: AsyncSession = Depends(get_session),
):
    """Preview or apply conservative repair of legacy mailbox duplicates."""
    if payload.apply and payload.confirmation != MAILBOX_RECONCILIATION_CONFIRMATION:
        raise HTTPException(
            status_code=400,
            detail=(
                "Applying mailbox reconciliation requires explicit confirmation: "
                f"{MAILBOX_RECONCILIATION_CONFIRMATION}"
            ),
        )
    return await PortfolioService(session).reconcile_mailbox_transaction_duplicates(
        dry_run=not payload.apply
    )


@router.get("/positions/{position_id}", response_model=PositionResponse)
async def get_position(position_id: UUID, session: AsyncSession = Depends(get_session)):
    svc = PortfolioService(session)
    pos = await svc.get_position(position_id)
    if not pos:
        raise HTTPException(status_code=404, detail="Position not found")
    return pos


@router.post(
    "/positions/{position_id}/transactions", response_model=TransactionResponse
)
async def add_transaction(
    position_id: UUID,
    txn_data: TransactionCreate,
    session: AsyncSession = Depends(get_session),
):
    svc = PortfolioService(session)
    try:
        txn = await svc.add_transaction(position_id, txn_data)
        return txn
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/transactions/by-ticker", response_model=TransactionResponse)
async def add_transaction_by_ticker(
    txn_data: TransactionCreateByTicker,
    session: AsyncSession = Depends(get_session),
):
    svc = PortfolioService(session)
    try:
        txn = await svc.add_transaction_by_ticker(
            ticker=txn_data.ticker,
            txn_data=TransactionCreate(
                action=txn_data.action,
                quantity=txn_data.quantity,
                price=txn_data.price,
                executed_at=txn_data.executed_at,
                notes=txn_data.notes,
                lot_type=txn_data.lot_type,
                provenance_json=txn_data.provenance_json,
            ),
            list_type=txn_data.list_type,
            direction=txn_data.direction,
        )
        return txn
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post(
    "/transactions/{transaction_id}/correct", response_model=TransactionResponse
)
async def correct_transaction(
    transaction_id: UUID,
    payload: TransactionCorrectionRequest,
    session: AsyncSession = Depends(get_session),
):
    """Supersede a parsed/manual transaction with a corrected ledger row.

    The original row is retained as corrected evidence and excluded from replay;
    the replacement row becomes the active transaction.
    """
    svc = PortfolioService(session)
    try:
        return await svc.correct_transaction(transaction_id, payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get(
    "/transactions/corrections", response_model=list[TransactionCorrectionResponse]
)
async def list_transaction_corrections(
    limit: int = 50,
    session: AsyncSession = Depends(get_session),
):
    """Read-only ledger of manual transaction supersessions."""
    return await PortfolioService(session).transaction_corrections(limit=limit)


@router.get("/transactions/{transaction_id}", response_model=TransactionResponse)
async def portfolio_transaction_receipt(
    transaction_id: UUID, session: AsyncSession = Depends(get_session)
):
    transaction = await PortfolioService(session).get_transaction(transaction_id)
    if transaction is None:
        raise HTTPException(status_code=404, detail="Transaction receipt not found")
    return transaction


@router.post("/research-objects", response_model=ResearchObjectResponse)
async def create_research_object(
    payload: ResearchObjectCreate,
    session: AsyncSession = Depends(get_session),
):
    svc = PortfolioService(session)
    try:
        return await svc.create_research_object(payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/import/csv", response_model=PortfolioImportResponse)
async def import_transactions_csv(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
):
    try:
        content = (
            await read_upload_limited(
                file,
                max_bytes=settings.PORTFOLIO_IMPORT_MAX_MB * 1024 * 1024,
            )
        ).decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="CSV must be UTF-8 encoded text.")
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    svc = PortfolioService(session)
    try:
        return await svc.import_transactions_csv(content)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/import/text", response_model=PortfolioImportResponse)
async def import_transactions_text(
    payload: str = Body(..., embed=False),
    session: AsyncSession = Depends(get_session),
):
    max_characters = settings.PORTFOLIO_IMPORT_MAX_MB * 1024 * 1024
    if len(payload) > max_characters:
        raise HTTPException(
            status_code=413,
            detail="The portfolio import exceeds the configured size limit.",
        )
    svc = PortfolioService(session)
    try:
        return await svc.import_transactions_csv(payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/import/simple", response_model=PortfolioImportResponse)
async def import_simple_portfolio_text(
    payload: PortfolioSimpleImportRequest,
    session: AsyncSession = Depends(get_session),
):
    svc = PortfolioService(session)
    try:
        return await svc.import_simple_text(payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
