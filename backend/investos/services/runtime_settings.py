from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from investos.config import settings
from investos.core.presentation_language import PresentationLanguage
from investos.core.providers import (
    LLM_PROVIDER_CAPABILITIES,
    LLMConnectionProvider,
    llm_provider_capability,
    selectable_llm_providers,
)
from investos.core.research_providers import (
    RESEARCH_PROVIDER_CAPABILITIES,
    configured_research_providers,
    search_connections,
    usable_search_connections,
)
from investos.schemas.integrations import (
    GmailIntegrationSettings,
    GmailIntegrationSettingsUpdate,
    IntegrationSettingsResponse,
    IntegrationSettingsUpdate,
    LLMConnectionView,
    LLMIntegrationSettings,
    LLMIntegrationSettingsUpdate,
    MarketDataIntegrationSettings,
    MarketDataIntegrationSettingsUpdate,
    OpportunityDiscoveryIntegrationSettings,
    OpportunityDiscoveryIntegrationSettingsUpdate,
    PaperTradingIntegrationSettings,
    PaperTradingIntegrationSettingsUpdate,
    PlaidIntegrationSettings,
    PlaidIntegrationSettingsUpdate,
    PortfolioIntegrationSettings,
    PortfolioIntegrationSettingsUpdate,
    ResearchIntegrationSettings,
    ResearchIntegrationSettingsUpdate,
    SearchConnectionView,
)
from investos.services.model_catalog import catalog_base_url


class MarketDataRuntimeSettings(BaseModel):
    enabled: bool = settings.MARKET_DATA_ENABLED
    provider: str = settings.MARKET_DATA_PROVIDER
    refresh_interval_seconds: int = settings.MARKET_DATA_REFRESH_SECONDS


class PaperTradingRuntimeSettings(BaseModel):
    enabled: bool = True
    provider: str = settings.SHADOW_PAPER_PROVIDER
    slippage_bps: float = settings.SHADOW_PAPER_SLIPPAGE_BPS
    fee_per_order: float = settings.SHADOW_PAPER_FEE_PER_ORDER
    max_buy_order_pct_equity: float = settings.SHADOW_PAPER_MAX_BUY_ORDER_PCT_EQUITY
    allow_fractional: bool = settings.SHADOW_PAPER_ALLOW_FRACTIONAL
    require_regular_session: bool = settings.SHADOW_PAPER_REQUIRE_REGULAR_SESSION


class GmailRuntimeSettings(GmailIntegrationSettings):
    password: str | None = None


# The fields each kind of model connection uses. The settings screen shows
# only these after the kind is chosen; saving checks them.
CONNECTION_FIELDS = {
    "openai_compatible": ("base_url", "model", "api_key"),
    "nvidia_nim": ("base_url", "model", "api_key"),
    # Google serves Gemini through an OpenAI-compatible endpoint
    # (aistudio.google.com/docs/openai, read 2026-12-02).
    "gemini": ("base_url", "model", "api_key"),
    "codex_cli": (),
    # The Claude Code command line, signed in on this computer.
    "claude_code": (),
    "ollama": ("base_url", "model"),
    "ollama_cloud": ("model", "api_key"),
}


class LLMConnection(BaseModel):
    """An extra OpenAI-compatible model connection (#299).

    Work fails over to it, in list order, when the main provider is cooling
    down or rate-limited, for the kinds of work listed in ``roles``.
    """

    name: str
    # What kind of service this is, chosen from a list when it is added (the
    # owner's 2026-11-30 decision): any OpenAI-compatible API (NVIDIA NIM is
    # one), the Codex command line, or a local Ollama server.
    provider: LLMConnectionProvider = "openai_compatible"
    base_url: str = ""
    model: str = ""
    api_key: str | None = None
    roles: list[Literal["chat", "bulk", "planning"]] = Field(
        default_factory=lambda: ["chat", "bulk", "planning"]
    )
    enabled: bool = True
    rate_per_minute: int = Field(default=30, ge=1, le=6000)
    max_concurrency: int = Field(default=2, ge=1, le=64)
    # Off: only public work (public documents, no research intent) may use it.
    private_context: bool = False
    # The model this connection reads images with; blank: it does not read them.
    vision_model: str = ""


class LLMRuntimeSettings(BaseModel):
    provider: str = settings.LLM_PROVIDER
    hosted_base_url: str = settings.NVIDIA_BASE_URL
    hosted_model: str = settings.NVIDIA_MODEL
    vision_model: str = ""
    # Models for kinds of work; blank means the main model (#299).
    chat_model: str = ""
    bulk_model: str = ""
    api_key: str | None = settings.NVIDIA_API_KEY
    connections: list[LLMConnection] = Field(default_factory=list)
    # Where the main provider sits in the connection list: tried before the
    # connection at this index (0 = first, the default; #299).
    main_position: int = Field(default=0, ge=0)
    # Whether models may run on this computer (Ollama). The owner switches it
    # in Settings; the .env value is only the starting default.
    allow_local_models: bool = settings.LLM_ALLOW_LOCAL_PROVIDER


class SearchConnection(BaseModel):
    """One web search connection; the list order is the order they are tried."""

    name: str
    type: Literal["searxng", "tavily"]
    base_url: str = ""
    api_key: str | None = None
    monthly_credit_budget: int | None = Field(default=None, ge=1)
    enabled: bool = True


class ResearchRuntimeSettings(BaseModel):
    provider_order: list[str] = Field(default_factory=lambda: ["searxng", "tavily"])
    searxng_base_url: str = ""
    api_key: str | None = settings.TAVILY_API_KEY
    tavily_monthly_credit_budget: int | None = None
    # Once saved, this list replaces the four fields above (#299). None means
    # it was never saved; an empty list means no search connection.
    connections: list[SearchConnection] | None = None


class OpportunityDiscoveryRuntimeSettings(BaseModel):
    universe_scope: Literal["manual", "us_listed"] = "manual"
    enabled: bool = settings.OPPORTUNITY_DISCOVERY_ENABLED
    interval_seconds: int = settings.OPPORTUNITY_DISCOVERY_INTERVAL_SECONDS
    max_subjects_per_run: int = settings.OPPORTUNITY_DISCOVERY_MAX_SUBJECTS_PER_RUN
    revisit_hours: int = settings.OPPORTUNITY_DISCOVERY_REVISIT_HOURS
    candidate_ttl_days: int = settings.OPPORTUNITY_DISCOVERY_CANDIDATE_TTL_DAYS


class PlaidRuntimeSettings(BaseModel):
    enabled: bool = False
    environment: str = settings.PLAID_ENV
    client_id: str | None = settings.PLAID_CLIENT_ID
    secret: str | None = settings.PLAID_SECRET
    access_token: str | None = None
    item_id: str | None = None


class RuntimeSettings(BaseModel):
    presentation_language: PresentationLanguage = "en"
    push_sender_contact: str | None = None
    market_data: MarketDataRuntimeSettings = Field(
        default_factory=MarketDataRuntimeSettings
    )
    paper_trading: PaperTradingRuntimeSettings = Field(
        default_factory=PaperTradingRuntimeSettings
    )
    gmail: GmailRuntimeSettings = Field(default_factory=GmailRuntimeSettings)
    plaid: PlaidRuntimeSettings = Field(default_factory=PlaidRuntimeSettings)
    llm: LLMRuntimeSettings = Field(default_factory=LLMRuntimeSettings)
    research: ResearchRuntimeSettings = Field(default_factory=ResearchRuntimeSettings)
    opportunity_discovery: OpportunityDiscoveryRuntimeSettings = Field(
        default_factory=OpportunityDiscoveryRuntimeSettings
    )
    portfolio: PortfolioIntegrationSettings = Field(
        default_factory=PortfolioIntegrationSettings
    )


class RuntimeSecrets(BaseModel):
    llm_api_key: str | None = settings.NVIDIA_API_KEY
    research_api_key: str | None = settings.TAVILY_API_KEY
    gmail_password: str | None = None
    plaid_client_id: str | None = settings.PLAID_CLIENT_ID
    plaid_secret: str | None = settings.PLAID_SECRET
    plaid_access_token: str | None = None


class RuntimeSettingsStore:
    @staticmethod
    def _write_private_json(path: Path, payload: BaseModel) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            descriptor, temp_name = tempfile.mkstemp(
                dir=path.parent,
                prefix=f".{path.name}.",
            )
            temp_path = Path(temp_name)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                try:
                    os.fchmod(handle.fileno(), 0o600)
                except (AttributeError, OSError):
                    # Windows relies on the inherited ACL for this private file.
                    pass
                json.dump(
                    payload.model_dump(mode="json"),
                    handle,
                    indent=2,
                    ensure_ascii=True,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
            temp_path = None
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    @classmethod
    def load(cls) -> RuntimeSettings:
        path = Path(settings.RUNTIME_SETTINGS_PATH)
        if not path.exists():
            runtime = RuntimeSettings()
            cls.save(runtime)
            return runtime
        raw = json.loads(path.read_text(encoding="utf-8"))
        runtime = RuntimeSettings.model_validate(raw)
        secrets = cls._load_secrets()
        runtime.llm.api_key = secrets.llm_api_key
        runtime.research.api_key = secrets.research_api_key
        runtime.gmail.password = secrets.gmail_password
        runtime.gmail.password_set = bool(secrets.gmail_password)
        runtime.plaid.client_id = secrets.plaid_client_id
        runtime.plaid.secret = secrets.plaid_secret
        runtime.plaid.access_token = secrets.plaid_access_token
        if cls._needs_secret_migration(raw):
            cls.save(runtime)
        return runtime

    @classmethod
    def save(cls, runtime: RuntimeSettings) -> None:
        path = Path(settings.RUNTIME_SETTINGS_PATH)
        runtime_public = runtime.model_copy(deep=True)
        runtime_public.llm.api_key = None
        runtime_public.research.api_key = None
        runtime_public.gmail.password = None
        runtime_public.plaid.client_id = None
        runtime_public.plaid.secret = None
        runtime_public.plaid.access_token = None
        cls._write_private_json(path, runtime_public)
        cls._save_secrets(
            RuntimeSecrets(
                llm_api_key=runtime.llm.api_key,
                research_api_key=runtime.research.api_key,
                gmail_password=runtime.gmail.password,
                plaid_client_id=runtime.plaid.client_id,
                plaid_secret=runtime.plaid.secret,
                plaid_access_token=runtime.plaid.access_token,
            )
        )

    @classmethod
    async def reset(cls) -> IntegrationSettingsResponse:
        runtime = RuntimeSettings()
        cls.save(runtime)
        return await cls.get_public_settings()

    @classmethod
    async def get_public_settings(
        cls, *, probe: bool = False
    ) -> IntegrationSettingsResponse:
        runtime = cls.load()
        gmail_scoped = bool(
            runtime.gmail.folder.strip().upper() != "INBOX"
            or runtime.gmail.allowed_senders
            or runtime.gmail.allowed_domains
            or runtime.gmail.required_subject_keywords
        )
        gmail_ready = bool(
            runtime.gmail.enabled
            and runtime.gmail.username
            and runtime.gmail.password
            and gmail_scoped
        )
        plaid_credentials = bool(runtime.plaid.client_id and runtime.plaid.secret)
        plaid_ready = bool(
            runtime.plaid.enabled and plaid_credentials and runtime.plaid.access_token
        )

        llm_ready, llm_msg, research_ready, research_msg = (
            cls._configured_provider_status(runtime)
        )
        if probe:
            from investos.core.llm import verify_llm_readiness
            from investos.services.research import ResearchService

            llm_task = asyncio.create_task(verify_llm_readiness())
            research_task = asyncio.create_task(
                ResearchService.verify_research_readiness()
            )
            try:
                llm_ready, llm_msg = await asyncio.wait_for(llm_task, timeout=7.0)
            except Exception as exc:
                llm_ready, llm_msg = False, f"LLM check timed out: {exc}"

            try:
                research_ready, research_msg = await asyncio.wait_for(
                    research_task, timeout=7.0
                )
            except Exception as exc:
                research_ready, research_msg = (
                    False,
                    f"Research check timed out: {exc}",
                )

        return IntegrationSettingsResponse(
            presentation_language=runtime.presentation_language,
            market_data=MarketDataIntegrationSettings(
                enabled=runtime.market_data.enabled,
                provider=runtime.market_data.provider,
                refresh_interval_seconds=runtime.market_data.refresh_interval_seconds,
                ready=True,
                status_message="Active",
            ),
            paper_trading=PaperTradingIntegrationSettings(
                enabled=runtime.paper_trading.enabled,
                provider=runtime.paper_trading.provider,
                slippage_bps=runtime.paper_trading.slippage_bps,
                fee_per_order=runtime.paper_trading.fee_per_order,
                max_buy_order_pct_equity=runtime.paper_trading.max_buy_order_pct_equity,
                allow_fractional=runtime.paper_trading.allow_fractional,
                require_regular_session=runtime.paper_trading.require_regular_session,
                ready=runtime.paper_trading.enabled
                and runtime.paper_trading.provider == "local_simulator",
                status_message=(
                    "Deterministic local paper broker is active; it cannot route real orders."
                    if runtime.paper_trading.enabled
                    else "Paper execution is disabled; Shadow remains analysis-only."
                ),
            ),
            gmail=GmailIntegrationSettings(
                enabled=runtime.gmail.enabled,
                imap_host=runtime.gmail.imap_host,
                imap_port=runtime.gmail.imap_port,
                username=runtime.gmail.username,
                folder=runtime.gmail.folder,
                only_unseen=runtime.gmail.only_unseen,
                fetch_limit=runtime.gmail.fetch_limit,
                allowed_senders=runtime.gmail.allowed_senders,
                allowed_domains=runtime.gmail.allowed_domains,
                required_subject_keywords=runtime.gmail.required_subject_keywords,
                password_set=bool(runtime.gmail.password),
                ready=gmail_ready,
                status_message=(
                    "Ready for scoped broker-confirmation sync."
                    if gmail_ready
                    else (
                        "Disabled."
                        if not runtime.gmail.enabled
                        else "Credentials or a safe mailbox scope are incomplete."
                    )
                ),
            ),
            plaid=PlaidIntegrationSettings(
                enabled=runtime.plaid.enabled,
                environment=runtime.plaid.environment,
                client_id_set=bool(runtime.plaid.client_id),
                secret_set=bool(runtime.plaid.secret),
                access_token_set=bool(runtime.plaid.access_token),
                item_id=runtime.plaid.item_id,
                ready=plaid_ready,
                status_message=(
                    "Connected; automatic holdings reconciliation is available."
                    if plaid_ready
                    else (
                        "Credentials saved; connect a brokerage account with Plaid Link."
                        if runtime.plaid.enabled and plaid_credentials
                        else (
                            "Broker sync is disabled."
                            if not runtime.plaid.enabled
                            else "Plaid client ID and secret are required."
                        )
                    )
                ),
            ),
            llm=LLMIntegrationSettings(
                provider=runtime.llm.provider,
                hosted_base_url=runtime.llm.hosted_base_url,
                hosted_model=runtime.llm.hosted_model,
                vision_model=runtime.llm.vision_model,
                chat_model=runtime.llm.chat_model,
                bulk_model=runtime.llm.bulk_model,
                connections=[
                    LLMConnectionView(
                        name=connection.name,
                        provider=connection.provider,
                        base_url=connection.base_url,
                        model=connection.model,
                        roles=list(connection.roles),
                        enabled=connection.enabled,
                        rate_per_minute=connection.rate_per_minute,
                        max_concurrency=connection.max_concurrency,
                        private_context=connection.private_context,
                        vision_model=connection.vision_model,
                        api_key_set=bool(connection.api_key),
                        model_catalog_available=bool(
                            connection.api_key and catalog_base_url(connection.base_url)
                        ),
                    )
                    for connection in runtime.llm.connections
                ],
                main_position=min(
                    runtime.llm.main_position, len(runtime.llm.connections)
                ),
                available_providers=[
                    capability.public_dict()
                    # Local kinds are listed too; choosing one asks for the
                    # Allow local models switch.
                    for capability in selectable_llm_providers(allow_local=True)
                ],
                allow_local_models=runtime.llm.allow_local_models,
                api_key_set=bool(runtime.llm.api_key),
                model_catalog_available=bool(
                    runtime.llm.api_key
                    and catalog_base_url(runtime.llm.hosted_base_url)
                ),
                ready=llm_ready,
                status_message=llm_msg,
            ),
            research=ResearchIntegrationSettings(
                provider=(
                    usable_search_connections(runtime.research)[0].type
                    if usable_search_connections(runtime.research)
                    else runtime.research.provider_order[0]
                ),
                connections=[
                    SearchConnectionView(
                        name=connection.name,
                        type=connection.type,
                        base_url=connection.base_url,
                        api_key_set=bool((connection.api_key or "").strip()),
                        monthly_credit_budget=connection.monthly_credit_budget,
                        enabled=connection.enabled,
                    )
                    for connection in search_connections(runtime.research)
                ],
                provider_order=runtime.research.provider_order,
                available_providers=[
                    capability.public_dict()
                    for capability in RESEARCH_PROVIDER_CAPABILITIES.values()
                ],
                searxng_base_url=runtime.research.searxng_base_url,
                api_key_set=bool(runtime.research.api_key),
                tavily_monthly_credit_budget=runtime.research.tavily_monthly_credit_budget,
                ready=research_ready,
                status_message=research_msg,
            ),
            opportunity_discovery=OpportunityDiscoveryIntegrationSettings(
                universe_scope=runtime.opportunity_discovery.universe_scope,
                enabled=runtime.opportunity_discovery.enabled,
                interval_seconds=runtime.opportunity_discovery.interval_seconds,
                max_subjects_per_run=runtime.opportunity_discovery.max_subjects_per_run,
                revisit_hours=runtime.opportunity_discovery.revisit_hours,
                candidate_ttl_days=runtime.opportunity_discovery.candidate_ttl_days,
            ),
            portfolio=PortfolioIntegrationSettings(
                default_benchmark_ticker=runtime.portfolio.default_benchmark_ticker,
                remaining_buying_power=runtime.portfolio.remaining_buying_power,
            ),
        )

    @staticmethod
    def _configured_provider_status(
        runtime: RuntimeSettings,
    ) -> tuple[bool, str, bool, str]:
        capability = llm_provider_capability(runtime.llm.provider)
        if capability is None:
            llm_ready = False
            llm_msg = f"Unknown LLM provider: {runtime.llm.provider}."
        elif capability.is_local and not runtime.llm.allow_local_models:
            llm_ready = False
            llm_msg = "Local models are off. Turn on Allow local models to use them."
        elif capability.requires_api_key and not runtime.llm.api_key:
            llm_ready = False
            llm_msg = "LLM API key is missing."
        else:
            llm_ready = True
            llm_msg = (
                "Configured. Live availability is checked when Prophet calls "
                "the provider."
            )

        configured = configured_research_providers(runtime.research)
        if not configured:
            research_ready = False
            research_msg = "Configure a SearXNG endpoint or Tavily API key."
        else:
            research_ready = True
            labels = [c.label for c in usable_search_connections(runtime.research)]
            research_msg = "Research discovery order: " + " then ".join(labels) + "."
        return llm_ready, llm_msg, research_ready, research_msg

    @classmethod
    async def update(
        cls, payload: IntegrationSettingsUpdate
    ) -> IntegrationSettingsResponse:
        runtime = cls.load()
        if payload.presentation_language is not None:
            runtime.presentation_language = payload.presentation_language
        if payload.market_data is not None:
            runtime.market_data = cls._update_market_data(
                runtime.market_data, payload.market_data
            )
        if payload.paper_trading is not None:
            runtime.paper_trading = cls._update_paper_trading(
                runtime.paper_trading, payload.paper_trading
            )
        if payload.gmail is not None:
            runtime.gmail = cls._update_gmail(runtime.gmail, payload.gmail)
        if payload.plaid is not None:
            runtime.plaid = cls._update_plaid(runtime.plaid, payload.plaid)
        if payload.llm is not None:
            runtime.llm = cls._update_llm(runtime.llm, payload.llm)
        if payload.research is not None:
            runtime.research = cls._update_research(runtime.research, payload.research)
        if payload.opportunity_discovery is not None:
            runtime.opportunity_discovery = cls._update_opportunity_discovery(
                runtime.opportunity_discovery,
                payload.opportunity_discovery,
            )
        if payload.portfolio is not None:
            runtime.portfolio = cls._update_portfolio(
                runtime.portfolio, payload.portfolio
            )
        cls._validate(runtime)
        cls.save(runtime)
        return await cls.get_public_settings()

    @staticmethod
    def _update_market_data(
        current: MarketDataRuntimeSettings,
        update: MarketDataIntegrationSettingsUpdate,
    ) -> MarketDataRuntimeSettings:
        data = current.model_dump()
        for field in ("enabled", "provider", "refresh_interval_seconds"):
            value = getattr(update, field)
            if value is not None:
                data[field] = value.strip() if isinstance(value, str) else value
        return MarketDataRuntimeSettings.model_validate(data)

    @staticmethod
    def _update_paper_trading(
        current: PaperTradingRuntimeSettings,
        update: PaperTradingIntegrationSettingsUpdate,
    ) -> PaperTradingRuntimeSettings:
        data = current.model_dump()
        for field in (
            "enabled",
            "provider",
            "slippage_bps",
            "fee_per_order",
            "max_buy_order_pct_equity",
            "allow_fractional",
            "require_regular_session",
        ):
            value = getattr(update, field)
            if value is not None:
                data[field] = value.strip() if isinstance(value, str) else value
        return PaperTradingRuntimeSettings.model_validate(data)

    @staticmethod
    def _update_gmail(
        current: GmailRuntimeSettings,
        update: GmailIntegrationSettingsUpdate,
    ) -> GmailRuntimeSettings:
        data = current.model_dump()
        for field in (
            "enabled",
            "imap_host",
            "imap_port",
            "username",
            "password",
            "folder",
            "only_unseen",
            "fetch_limit",
            "allowed_senders",
            "allowed_domains",
            "required_subject_keywords",
        ):
            value = getattr(update, field)
            if value is not None:
                data[field] = value.strip() if isinstance(value, str) else value

        if update.password is not None:
            data["password"] = update.password.strip()
            data["password_set"] = True

        return GmailRuntimeSettings.model_validate(data)

    @staticmethod
    def _update_llm(
        current: LLMRuntimeSettings,
        update: LLMIntegrationSettingsUpdate,
    ) -> LLMRuntimeSettings:
        data = current.model_dump()
        if update.provider is not None:
            data["provider"] = update.provider.strip().lower()
        if update.main_position is not None:
            data["main_position"] = max(0, update.main_position)
        if update.allow_local_models is not None:
            data["allow_local_models"] = update.allow_local_models
        if update.hosted_base_url is not None:
            data["hosted_base_url"] = update.hosted_base_url.strip()
        if update.hosted_model is not None:
            data["hosted_model"] = update.hosted_model.strip()
        if update.vision_model is not None:
            data["vision_model"] = update.vision_model.strip()
        if update.chat_model is not None:
            data["chat_model"] = update.chat_model.strip()
        if update.bulk_model is not None:
            data["bulk_model"] = update.bulk_model.strip()
        if update.connections is not None:
            existing = {c.name: c for c in current.connections}
            names = set()
            connections = []
            for item in update.connections:
                name = item.name.strip()
                if not name or name in names:
                    raise ValueError("Each model connection needs a unique name.")
                names.add(name)
                base_url = item.base_url.strip().rstrip("/")
                if item.provider == "ollama_cloud":
                    base_url = LLM_PROVIDER_CAPABILITIES[item.provider].default_base_url
                needs = CONNECTION_FIELDS[item.provider]
                if "base_url" in needs and not base_url.startswith(
                    ("https://", "http://")
                ):
                    raise ValueError(
                        f"Model connection {name!r} needs a base URL starting with "
                        "https:// (or http:// for a local server)."
                    )
                if "model" in needs and not item.model.strip():
                    raise ValueError(f"Model connection {name!r} needs a model name.")
                previous = existing.get(name)
                same_endpoint = (
                    previous is not None
                    and previous.provider == item.provider
                    and previous.base_url.rstrip("/") == base_url
                )
                key = (item.api_key or "").strip() or (
                    previous.api_key if same_endpoint else None
                )
                if previous and previous.api_key and "api_key" in needs and not key:
                    raise ValueError(
                        f"Enter an API key for the new endpoint of model connection {name!r}."
                    )
                connections.append(
                    {
                        "name": name,
                        "provider": item.provider,
                        "base_url": base_url,
                        "model": item.model.strip(),
                        "api_key": key,
                        "roles": item.roles,
                        "enabled": item.enabled,
                        "rate_per_minute": item.rate_per_minute,
                        "max_concurrency": item.max_concurrency,
                        "private_context": item.private_context,
                        "vision_model": item.vision_model.strip(),
                    }
                )
            data["connections"] = connections
        if update.api_key is not None:
            data["api_key"] = update.api_key.strip() or current.api_key
        return LLMRuntimeSettings.model_validate(data)

    @staticmethod
    def _update_plaid(
        current: PlaidRuntimeSettings,
        update: PlaidIntegrationSettingsUpdate,
    ) -> PlaidRuntimeSettings:
        data = current.model_dump()
        for field in ("enabled", "environment", "client_id", "secret", "access_token"):
            value = getattr(update, field)
            if value is None:
                continue
            if isinstance(value, str):
                value = value.strip()
                if field in {"client_id", "secret", "access_token"} and not value:
                    value = data.get(field)
            data[field] = value
        return PlaidRuntimeSettings.model_validate(data)

    @staticmethod
    def _update_research(
        current: ResearchRuntimeSettings,
        update: ResearchIntegrationSettingsUpdate,
    ) -> ResearchRuntimeSettings:
        data = current.model_dump()
        if update.provider_order is not None:
            data["provider_order"] = [
                str(provider).strip().lower() for provider in update.provider_order
            ]
        elif update.provider is not None:
            legacy_provider = update.provider.strip().lower()
            data["provider_order"] = [
                legacy_provider,
                *[
                    provider
                    for provider in data.get("provider_order", [])
                    if provider != legacy_provider
                ],
            ]
        if update.searxng_base_url is not None:
            data["searxng_base_url"] = update.searxng_base_url.strip().rstrip("/")
        if update.api_key is not None:
            data["api_key"] = update.api_key.strip() or current.api_key
        if "tavily_monthly_credit_budget" in update.model_fields_set:
            data["tavily_monthly_credit_budget"] = (
                update.tavily_monthly_credit_budget or None
            )
        if update.connections is not None:
            # A blank key keeps the one saved under the same name, including a
            # key from the settings saved before the list existed.
            previous = {c.name: c for c in search_connections(current)}
            names: set[str] = set()
            connections = []
            for item in update.connections:
                name = item.name.strip()
                if not name or name in names:
                    raise ValueError("Each search connection needs a unique name.")
                names.add(name)
                base_url = item.base_url.strip().rstrip("/")
                key = (item.api_key or "").strip() or (
                    previous[name].api_key if name in previous else None
                )
                # An incomplete row is kept and simply not used until it has
                # its address or key; a malformed address is an error.
                if (
                    item.type == "searxng"
                    and base_url
                    and not base_url.startswith(("https://", "http://"))
                ):
                    raise ValueError(
                        f"Search connection {name!r} needs a SearXNG address "
                        "starting with http:// or https://."
                    )
                connections.append(
                    {
                        "name": name,
                        "type": item.type,
                        "base_url": base_url if item.type == "searxng" else "",
                        "api_key": key if item.type == "tavily" else None,
                        "monthly_credit_budget": item.monthly_credit_budget or None,
                        "enabled": item.enabled,
                    }
                )
            data["connections"] = connections
            # The list now holds everything; the single fields it replaced no
            # longer apply, so an emptied list means no search connection.
            data["searxng_base_url"] = ""
            data["api_key"] = None
            data["tavily_monthly_credit_budget"] = None
        return ResearchRuntimeSettings.model_validate(data)

    @staticmethod
    def _update_portfolio(
        current: PortfolioIntegrationSettings,
        update: PortfolioIntegrationSettingsUpdate,
    ) -> PortfolioIntegrationSettings:
        data = current.model_dump()
        if update.default_benchmark_ticker is not None:
            data["default_benchmark_ticker"] = (
                update.default_benchmark_ticker.strip().upper()
            )
        if update.remaining_buying_power is not None:
            data["remaining_buying_power"] = float(update.remaining_buying_power)
        return PortfolioIntegrationSettings.model_validate(data)

    @staticmethod
    def _update_opportunity_discovery(
        current: OpportunityDiscoveryRuntimeSettings,
        update: OpportunityDiscoveryIntegrationSettingsUpdate,
    ) -> OpportunityDiscoveryRuntimeSettings:
        data = current.model_dump()
        for field in (
            "universe_scope",
            "enabled",
            "interval_seconds",
            "max_subjects_per_run",
            "revisit_hours",
            "candidate_ttl_days",
        ):
            value = getattr(update, field)
            if value is not None:
                data[field] = value
        return OpportunityDiscoveryRuntimeSettings.model_validate(data)

    @staticmethod
    def _validate(runtime: RuntimeSettings) -> None:
        market_data = runtime.market_data
        if market_data.refresh_interval_seconds <= 0:
            raise ValueError("Market data refresh interval must be positive.")
        paper = runtime.paper_trading
        if paper.provider != "local_simulator":
            raise ValueError("Paper trading provider must be 'local_simulator'.")
        if paper.slippage_bps < 0 or paper.slippage_bps > 1000:
            raise ValueError("Paper slippage must be between 0 and 1000 basis points.")
        if paper.fee_per_order < 0:
            raise ValueError("Paper order fee cannot be negative.")
        if paper.max_buy_order_pct_equity <= 0 or paper.max_buy_order_pct_equity > 100:
            raise ValueError(
                "Maximum paper buy order size must be between 0 and 100 percent of equity."
            )
        capability = llm_provider_capability(runtime.llm.provider)
        if capability is None:
            supported = ", ".join(
                item.provider for item in selectable_llm_providers(allow_local=True)
            )
            raise ValueError(f"Unknown LLM provider. Supported providers: {supported}.")
        if capability.connection_only:
            raise ValueError(f"Add {capability.label} as a model connection.")
        if capability.is_local and not runtime.llm.allow_local_models:
            raise ValueError(
                "Local models are off. Turn on Allow local models to use them."
            )
        if capability.accepts_base_url and not runtime.llm.hosted_base_url.strip():
            raise ValueError(f"A base URL is required for {capability.label}.")
        if capability.accepts_model and not runtime.llm.hosted_model.strip():
            raise ValueError(f"A model identifier is required for {capability.label}.")
        provider_order = runtime.research.provider_order
        if not provider_order or len(provider_order) != len(set(provider_order)):
            raise ValueError("Research provider order must contain unique providers.")
        unknown_research = [
            provider
            for provider in provider_order
            if provider not in RESEARCH_PROVIDER_CAPABILITIES
        ]
        if unknown_research:
            raise ValueError(
                "Unknown research provider(s): " + ", ".join(unknown_research) + "."
            )
        addresses = [runtime.research.searxng_base_url] + [
            c.base_url
            for c in runtime.research.connections or []
            if c.type == "searxng"
        ]
        for address in filter(None, addresses):
            parsed = urlsplit(address)
            if (
                parsed.scheme.casefold() not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
            ):
                raise ValueError(
                    "SearXNG base URL must be an HTTP(S) URL without embedded credentials."
                )
        if (
            runtime.research.tavily_monthly_credit_budget is not None
            and runtime.research.tavily_monthly_credit_budget <= 0
        ):
            raise ValueError("Tavily monthly credit budget must be positive.")
        opportunity = runtime.opportunity_discovery
        if not 300 <= opportunity.interval_seconds <= 604800:
            raise ValueError(
                "Opportunity discovery interval must be between 5 minutes and 7 days."
            )
        if not 1 <= opportunity.max_subjects_per_run <= 100:
            raise ValueError(
                "Opportunity discovery subjects per run must be between 1 and 100."
            )
        if not 1 <= opportunity.revisit_hours <= 8760:
            raise ValueError(
                "Opportunity discovery revisit interval must be between 1 hour and 1 year."
            )
        if not 1 <= opportunity.candidate_ttl_days <= 365:
            raise ValueError(
                "Opportunity candidate lifetime must be between 1 and 365 days."
            )
        if runtime.plaid.environment not in {"sandbox", "development", "production"}:
            raise ValueError(
                "Plaid environment must be sandbox, development, or production."
            )
        if not runtime.portfolio.default_benchmark_ticker.strip():
            raise ValueError("A default benchmark ticker is required.")
        if runtime.portfolio.remaining_buying_power < 0:
            raise ValueError("Remaining buying power cannot be negative.")

    @staticmethod
    def _secrets_path() -> Path:
        runtime_path = Path(settings.RUNTIME_SETTINGS_PATH)
        return runtime_path.with_suffix(f"{runtime_path.suffix}.secrets")

    @classmethod
    def _load_secrets(cls) -> RuntimeSecrets:
        path = cls._secrets_path()
        if not path.exists():
            secrets = RuntimeSecrets()
            cls._save_secrets(secrets)
            return secrets
        raw = json.loads(path.read_text(encoding="utf-8"))
        return RuntimeSecrets.model_validate(raw)

    @classmethod
    def _save_secrets(cls, secrets: RuntimeSecrets) -> None:
        path = cls._secrets_path()
        cls._write_private_json(path, secrets)

    @staticmethod
    def _needs_secret_migration(raw: dict) -> bool:
        llm = raw.get("llm") or {}
        research = raw.get("research") or {}
        plaid = raw.get("plaid") or {}
        return bool(
            llm.get("api_key")
            or research.get("api_key")
            or plaid.get("client_id")
            or plaid.get("secret")
            or plaid.get("access_token")
        )
