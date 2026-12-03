from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import (
    AliasChoices,
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from investos.core.valuation import quote_mark


class SecuritySymbolChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_ticker: str = Field(min_length=1, max_length=32)
    new_ticker: str = Field(min_length=1, max_length=32)
    effective_date: date
    reference_url: AnyHttpUrl
    reason: str = Field(min_length=10, max_length=1000)
    confirmed_same_instrument: Literal[True]

    @field_validator("reference_url")
    @classmethod
    def reference_has_no_credentials(cls, value):
        if value.username or value.password:
            raise ValueError("Use a reference without embedded credentials")
        return value


class TransactionBase(BaseModel):
    action: str
    quantity: float
    price: Optional[float] = None
    executed_at: datetime
    notes: Optional[str] = None
    lot_type: Optional[str] = None
    provenance_json: Optional[dict] = None


class TransactionCreate(TransactionBase):
    pass


class TransactionCreateByTicker(TransactionCreate):
    ticker: str
    list_type: str = "holding"
    direction: str = "long"


class TransactionCorrectionRequest(BaseModel):
    action: Optional[str] = None
    quantity: Optional[float] = None
    price: Optional[float] = None
    executed_at: Optional[datetime] = None
    notes: Optional[str] = None
    lot_type: Optional[str] = None
    reason: Optional[str] = None


class ResearchObjectCreate(BaseModel):
    ticker: str
    entity_name: Optional[str] = None
    list_type: str = "watchlist"
    direction: str = "long"
    conviction: Optional[int] = None
    summary: Optional[str] = None
    bull_case: Optional[str] = None
    bear_case: Optional[str] = None
    open_questions: list[str] = Field(default_factory=list)


class ResearchObjectResponse(BaseModel):
    position_id: UUID
    profile_id: UUID
    coverage_map_id: UUID
    ticker: str
    entity_name: str
    list_type: str
    open_question_count: int


class TransactionResponse(TransactionBase):
    id: UUID
    position_id: Optional[UUID] = None
    status: str = "settled"
    superseded_by_id: Optional[UUID] = None
    ticker: Optional[str] = None
    entity_name: Optional[str] = None
    source_type: Optional[str] = None
    source_label: Optional[str] = None
    source_evidence_id: Optional[UUID] = None
    source_confidence: Optional[float] = None
    source_identity: Optional[str] = None
    provenance: dict = Field(default_factory=dict)

    model_config = ConfigDict(from_attributes=True)


class TransactionCorrectionResponse(BaseModel):
    original: TransactionResponse
    replacement: Optional[TransactionResponse] = None
    reason: Optional[str] = None
    corrected_at: Optional[datetime] = None


class LotBase(BaseModel):
    quantity: float
    cost_basis: float
    acquired_at: datetime
    lot_type: Optional[str] = None
    realized_pnl: Optional[float] = 0.0
    closed_at: Optional[datetime] = None


class LotResponse(LotBase):
    id: UUID
    position_id: UUID

    model_config = ConfigDict(from_attributes=True)


class PositionBase(BaseModel):
    direction: str
    list_type: str
    quantity: float = 0.0
    avg_cost_basis: float = 0.0
    current_price: Optional[float] = None
    market_value: Optional[float] = None
    unrealized_pnl: Optional[float] = None
    # None: no recorded trades, so the result is unknown (not zero).
    realized_pnl: Optional[float] = None
    weight_pct: Optional[float] = None
    is_nonlinear: bool = False
    notional_exposure: Optional[float] = None
    delta_exposure: Optional[float] = None
    conviction: Optional[int] = None
    added_at: datetime
    last_reviewed_at: Optional[datetime] = None
    review_urgency: Optional[int] = None


class PositionCreate(BaseModel):
    security_id: UUID
    direction: str = "long"
    list_type: str = "holding"
    conviction: Optional[int] = None


class PositionResponse(PositionBase):
    id: UUID
    security_id: UUID
    ticker: Optional[str] = None
    entity_name: Optional[str] = None
    instrument_type: Optional[str] = None
    quote_receipt_json: Optional[dict] = Field(default=None, exclude=True)
    recorded_quantity: Optional[Decimal] = Field(
        default=None,
        validation_alias=AliasChoices("recorded_quantity", "quantity"),
        exclude=True,
    )
    recorded_cost_basis: Optional[Decimal] = Field(
        default=None,
        validation_alias=AliasChoices("recorded_cost_basis", "avg_cost_basis"),
        exclude=True,
    )
    valuation: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_quote_basis(self):
        self.valuation = quote_mark(
            receipt=self.quote_receipt_json,
            security_id=self.security_id,
            ticker=self.ticker,
            instrument_type=self.instrument_type,
            quantity=self.recorded_quantity,
            direction=self.direction,
            cost=self.recorded_cost_basis,
        )
        self.current_price = self.valuation["price"]
        self.market_value = self.valuation["market_value"]
        self.unrealized_pnl = self.valuation["unrealized_pnl"]
        self.weight_pct = None
        return self

    lots: list[LotResponse] = Field(default_factory=list)
    transactions: list[TransactionResponse] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class PortfolioImportRow(BaseModel):
    ticker: str
    action: str
    quantity: float
    price: Optional[float] = None
    executed_at: datetime
    notes: Optional[str] = None
    list_type: str = "holding"
    direction: str = "long"


class PortfolioSimpleImportRequest(BaseModel):
    mode: str = "transactions"
    content: str
    default_executed_at: Optional[datetime] = None


class PortfolioImportResponse(BaseModel):
    imported_count: int
    skipped_count: int
    errors: list[str] = Field(default_factory=list)
    inferred_remaining_buying_power: Optional[float] = None
    inference_note: Optional[str] = None


class PortfolioBuildPoint(BaseModel):
    as_of: datetime
    net_capital_deployed: float
    gross_trade_notional: float
    active_holding_count: int
    transaction_count: int


class PortfolioOverviewResponse(BaseModel):
    holdings: list[PositionResponse] = Field(default_factory=list)
    watchlist: list[PositionResponse] = Field(default_factory=list)
    considering: list[PositionResponse] = Field(default_factory=list)
    recent_transactions: list[TransactionResponse] = Field(default_factory=list)
    top_winners: list[PositionResponse] = Field(default_factory=list)
    top_losers: list[PositionResponse] = Field(default_factory=list)
    total_value: Optional[float] = Field(
        default=None,
        description="Estimated marked holdings plus recorded cash; not independently reconciled broker equity.",
    )
    valuation_coverage: dict = Field(default_factory=dict)
    buying_power: Optional[float] = Field(
        default=None,
        description="Legacy field name for reconstructed ledger cash. Missing ledger cash is unavailable. Does not establish broker buying power, settlement or margin availability.",
    )
    build_series: list[PortfolioBuildPoint] = Field(default_factory=list)


class ReconcileHolding(BaseModel):
    ticker: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.^=\-]{0,31}$")
    quantity: Decimal = Field(max_digits=24, allow_inf_nan=False)


class ReconcileRequest(BaseModel):
    holdings: list[ReconcileHolding] | None = None
    cash: Decimal | None = Field(default=None, max_digits=24, allow_inf_nan=False)
    create_review_items: bool = True
    listed_only: bool = False

    @model_validator(mode="after")
    def require_scope(self):
        if self.holdings is None and self.cash is None:
            raise ValueError("Supply a holdings snapshot or a cash balance")
        if self.listed_only and self.holdings == []:
            raise ValueError("A listed-only comparison requires at least one holding")
        return self


class ReconcileTextRequest(BaseModel):
    """Paste/CSV holdings snapshot (e.g. a Robinhood statement export)."""

    text: str = Field(min_length=1, max_length=262_144)
    create_review_items: bool = False
    listed_only: bool = False


class ReconcileDiff(BaseModel):
    ticker: str
    kind: str  # missing_in_book|extra_in_book|quantity_mismatch
    book_quantity: float
    broker_quantity: float
    delta: float


class CashDiscrepancy(BaseModel):
    book_cash: float
    broker_cash: float
    delta: float


class ReconcileResponse(BaseModel):
    in_sync: bool
    holdings_scope: Literal["none", "listed", "complete"]
    cash_status: Literal["not_supplied", "compared", "book_unavailable"]
    discrepancies: list[ReconcileDiff] = Field(default_factory=list)
    cash_discrepancy: Optional[CashDiscrepancy] = None
    review_items_created: int = 0


class MailboxTransactionReconcileRequest(BaseModel):
    apply: bool = False
    confirmation: Optional[str] = None


class MailboxTransactionDuplicatePair(BaseModel):
    legacy_transaction_id: UUID
    canonical_transaction_id: UUID
    ticker: str
    action: str
    executed_at: datetime


class MailboxTransactionReconcileResponse(BaseModel):
    dry_run: bool
    scanned_transaction_count: int
    candidate_count: int
    ambiguous_group_count: int
    expected_buying_power_adjustment: float
    applied_count: int = 0
    candidates: list[MailboxTransactionDuplicatePair] = Field(default_factory=list)
