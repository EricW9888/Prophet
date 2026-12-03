from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class MailboxIdentityReviewRequest(BaseModel):
    decision: Literal["link_existing", "create_distinct"]
    existing_evidence_id: UUID | None = None


class MailboxIdentityReviewSummary(BaseModel):
    evidence_id: UUID
    title: str | None
    public_time: datetime | None
    reason: str | None
    candidate_count: int
    attention_score: float | None
    can_reconcile: bool


class MailboxIdentityReviewPage(BaseModel):
    items: list[MailboxIdentityReviewSummary]
    total: int
    limit: int
    offset: int
    query: str


class MailboxIdentityReceipt(BaseModel):
    evidence_id: UUID
    title: str | None
    public_time: datetime | None
    external_id: str | None = None
    mailbox_identity: dict[str, Any] | None = None
    content_excerpt: str | None = None
    content_truncated: bool = False
    identity_pending: bool = False
    transactions: list[dict[str, Any]] = Field(default_factory=list)


class MailboxIdentityReviewDetail(MailboxIdentityReceipt):
    reason: str | None
    candidates: list[MailboxIdentityReceipt]
    unavailable_candidate_count: int
    can_reconcile: bool


class MarketDataIntegrationSettings(BaseModel):
    enabled: bool = True
    provider: str = "yahoo_finance"
    refresh_interval_seconds: int = 60
    ready: bool = True
    status_message: str | None = None


class GmailIntegrationSettings(BaseModel):
    enabled: bool = False
    imap_host: str = "imap.gmail.com"
    imap_port: int = 993
    username: str = ""
    folder: str = "INBOX"
    only_unseen: bool = True
    fetch_limit: int = 50
    allowed_senders: list[str] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    required_subject_keywords: list[str] = Field(default_factory=list)
    password_set: bool = False
    ready: bool = False
    status_message: str | None = None


class GmailIntegrationSettingsUpdate(BaseModel):
    enabled: bool | None = None
    imap_host: str | None = None
    imap_port: int | None = None
    username: str | None = None
    password: str | None = None
    folder: str | None = None
    only_unseen: bool | None = None
    fetch_limit: int | None = None
    allowed_senders: list[str] | None = None
    allowed_domains: list[str] | None = None
    required_subject_keywords: list[str] | None = None


class GmailIntegrationTestRequest(GmailIntegrationSettings):
    password: str | None = None


class GmailIntegrationTestResponse(BaseModel):
    ok: bool
    detail: str
    matched_messages: int = 0
    scanned_messages: int = 0
    sample_subjects: list[str] = Field(default_factory=list)


class MarketDataIntegrationSettingsUpdate(BaseModel):
    enabled: bool | None = None
    provider: str | None = None
    refresh_interval_seconds: int | None = None


class PaperTradingIntegrationSettings(BaseModel):
    enabled: bool = True
    provider: str = "local_simulator"
    slippage_bps: float = 5.0
    fee_per_order: float = 0.0
    max_buy_order_pct_equity: float = 25.0
    allow_fractional: bool = True
    require_regular_session: bool = True
    ready: bool = True
    status_message: str | None = None


class PaperTradingIntegrationSettingsUpdate(BaseModel):
    enabled: bool | None = None
    provider: str | None = None
    slippage_bps: float | None = None
    fee_per_order: float | None = None
    max_buy_order_pct_equity: float | None = None
    allow_fractional: bool | None = None
    require_regular_session: bool | None = None


class PlaidIntegrationSettings(BaseModel):
    enabled: bool = False
    environment: str = "sandbox"
    client_id_set: bool = False
    secret_set: bool = False
    access_token_set: bool = False
    item_id: str | None = None
    ready: bool = False
    status_message: str | None = None


class PlaidIntegrationSettingsUpdate(BaseModel):
    enabled: bool | None = None
    environment: str | None = None
    client_id: str | None = None
    secret: str | None = None
    access_token: str | None = None


class PlaidPublicTokenExchangeRequest(BaseModel):
    public_token: str


class LLMProviderCapabilityResponse(BaseModel):
    provider: str
    default_vision_model: str = ""
    supports_images: bool = False
    label: str
    is_local: bool
    requires_api_key: bool
    accepts_model: bool
    accepts_base_url: bool
    supports_streaming: bool
    default_model: str = ""
    default_base_url: str = ""


class LLMConnectionView(BaseModel):
    name: str
    provider: str = "openai_compatible"
    base_url: str = ""
    model: str = ""
    roles: list[str]
    enabled: bool = True
    rate_per_minute: int = 30
    max_concurrency: int = 2
    private_context: bool = False
    vision_model: str = ""
    api_key_set: bool = False
    model_catalog_available: bool = False


class LLMConnectionUpdate(BaseModel):
    name: str
    provider: Literal[
        "openai_compatible",
        "nvidia_nim",
        "gemini",
        "codex_cli",
        "claude_code",
        "ollama",
    ] = "openai_compatible"
    base_url: str = ""
    model: str = ""
    roles: list[Literal["chat", "bulk", "planning"]] = Field(
        default_factory=lambda: ["chat", "bulk", "planning"]
    )
    enabled: bool = True
    rate_per_minute: int = Field(default=30, ge=1, le=6000)
    max_concurrency: int = Field(default=2, ge=1, le=64)
    private_context: bool = False
    # The model this connection reads images with; blank: it does not read them.
    vision_model: str = ""
    # Blank keeps the saved key for a connection with the same name.
    api_key: str | None = None


class LLMIntegrationSettings(BaseModel):
    allow_local_models: bool = False
    provider: str = "nvidia_nim"
    hosted_base_url: str = "https://integrate.api.nvidia.com/v1"
    hosted_model: str = "nvidia/nemotron-3-ultra-550b-a55b"
    vision_model: str = ""
    chat_model: str = ""
    bulk_model: str = ""
    connections: list[LLMConnectionView] = Field(default_factory=list)
    # The main provider's place in the list: before the connection at this index.
    main_position: int = 0
    available_providers: list[LLMProviderCapabilityResponse] = Field(
        default_factory=list
    )
    api_key_set: bool = False
    model_catalog_available: bool = False
    ready: bool = False
    status_message: str | None = None


class LLMIntegrationSettingsUpdate(BaseModel):
    allow_local_models: bool | None = None
    provider: str | None = None
    hosted_base_url: str | None = None
    hosted_model: str | None = None
    vision_model: str | None = None
    chat_model: str | None = None
    bulk_model: str | None = None
    connections: list[LLMConnectionUpdate] | None = None
    main_position: int | None = Field(default=None, ge=0)
    api_key: str | None = None


class ResearchProviderCapabilityResponse(BaseModel):
    provider: str
    label: str
    requires_api_key: bool
    requires_base_url: bool
    is_metered: bool


class SearchConnectionView(BaseModel):
    name: str
    type: Literal["searxng", "tavily"]
    base_url: str = ""
    api_key_set: bool = False
    monthly_credit_budget: int | None = None
    enabled: bool = True


class SearchConnectionUpdate(BaseModel):
    name: str
    type: Literal["searxng", "tavily"]
    base_url: str = ""
    # Blank keeps the key saved under the same name.
    api_key: str | None = None
    monthly_credit_budget: int | None = Field(default=None, ge=1)
    enabled: bool = True


class ResearchIntegrationSettings(BaseModel):
    provider: str = "tavily"
    # In priority order; the same provider may appear more than once.
    connections: list[SearchConnectionView] = Field(default_factory=list)
    provider_order: list[str] = Field(default_factory=lambda: ["searxng", "tavily"])
    available_providers: list[ResearchProviderCapabilityResponse] = Field(
        default_factory=list
    )
    searxng_base_url: str = ""
    api_key_set: bool = False
    tavily_monthly_credit_budget: int | None = None
    ready: bool = False
    status_message: str | None = None


class ResearchUsageRequestEntry(BaseModel):
    timestamp: str
    provider: str | None = None
    query: str | None = None
    title: str | None = None
    search_depth: str | None = None
    status: str
    result_count: int | None = None
    top_url: str | None = None
    request_id: str | None = None
    estimated_credits: int | None = None
    fallback_reason: str | None = None
    error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    evidence_id: str | None = None
    processed: bool | None = None


class ResearchUsageSnapshot(BaseModel):
    provider: str
    ready: bool
    status_message: str
    key: str | dict[str, Any] | None = None
    account: dict[str, Any] | None = None
    recent_requests: list[ResearchUsageRequestEntry] = Field(default_factory=list)


class ResearchIntegrationSettingsUpdate(BaseModel):
    connections: list[SearchConnectionUpdate] | None = None
    provider: str | None = None
    provider_order: list[str] | None = None
    searxng_base_url: str | None = None
    api_key: str | None = None
    tavily_monthly_credit_budget: int | None = None


class OpportunityDiscoveryIntegrationSettings(BaseModel):
    universe_scope: Literal["manual", "us_listed"] = "manual"
    enabled: bool = True
    interval_seconds: int = Field(default=21600, ge=300, le=604800)
    max_subjects_per_run: int = Field(default=4, ge=1, le=100)
    revisit_hours: int = Field(default=24, ge=1, le=8760)
    candidate_ttl_days: int = Field(default=14, ge=1, le=365)


class OpportunityDiscoveryIntegrationSettingsUpdate(BaseModel):
    universe_scope: Literal["manual", "us_listed"] | None = None
    enabled: bool | None = None
    interval_seconds: int | None = Field(default=None, ge=300, le=604800)
    max_subjects_per_run: int | None = Field(default=None, ge=1, le=100)
    revisit_hours: int | None = Field(default=None, ge=1, le=8760)
    candidate_ttl_days: int | None = Field(default=None, ge=1, le=365)


class PortfolioIntegrationSettings(BaseModel):
    default_benchmark_ticker: str = "SPY"
    remaining_buying_power: float = 0.0


class PortfolioIntegrationSettingsUpdate(BaseModel):
    default_benchmark_ticker: str | None = None
    remaining_buying_power: float | None = None


from investos.core.presentation_language import PresentationLanguage


class IntegrationSettingsResponse(BaseModel):
    presentation_language: PresentationLanguage = "en"
    market_data: MarketDataIntegrationSettings
    paper_trading: PaperTradingIntegrationSettings
    gmail: GmailIntegrationSettings
    plaid: PlaidIntegrationSettings
    llm: LLMIntegrationSettings
    research: ResearchIntegrationSettings
    opportunity_discovery: OpportunityDiscoveryIntegrationSettings
    portfolio: PortfolioIntegrationSettings


class IntegrationSettingsUpdate(BaseModel):
    presentation_language: PresentationLanguage | None = None
    market_data: MarketDataIntegrationSettingsUpdate | None = None
    paper_trading: PaperTradingIntegrationSettingsUpdate | None = None
    gmail: GmailIntegrationSettingsUpdate | None = None
    plaid: PlaidIntegrationSettingsUpdate | None = None
    llm: LLMIntegrationSettingsUpdate | None = None
    research: ResearchIntegrationSettingsUpdate | None = None
    opportunity_discovery: OpportunityDiscoveryIntegrationSettingsUpdate | None = None
    portfolio: PortfolioIntegrationSettingsUpdate | None = None
