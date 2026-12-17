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
from investos.core.local_models import release_local_models
from investos.core.local_servers import (
    SERVER_FIELDS,
    found_server_program,
    local_server_problem,
    server_status,
    sync_local_servers,
)
from investos.core.presentation_language import PresentationLanguage
from investos.core.provider_health import withdraw_calls
from investos.core.providers import (
    LLM_PROVIDER_CAPABILITIES,
    LLMConnectionProvider,
    is_loopback_url,
    llm_provider_capability,
    normalize_llm_provider,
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
    "zai": ("model", "api_key"),
}


class LLMConnection(BaseModel):
    """An extra OpenAI-compatible model connection (#299).

    Work fails over to it, in list order, when the main provider is cooling
    down or rate-limited, for the kinds of work listed in ``roles``.
    """

    name: str
    # What kind of service this is, chosen from a list when it is added: any
    # OpenAI-compatible API (NVIDIA NIM is one), the Codex command line, or a
    # local Ollama server.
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
    # For a llama.cpp server on this computer: the model file it serves. Prophet
    # builds the start command from it and the connection (core/local_servers).
    server_model: str = ""
    # llama-server options for this model, such as its context size.
    server_options: str = ""
    # The llama-server program; blank: found on this computer.
    server_program: str = ""
    # Any other server on this computer: the command that starts it. Prophet runs
    # it while the connection is on and stops it when it is off.
    server_command: str = ""


class LLMRuntimeSettings(BaseModel):
    # Every model connection, tried in this order: the first that can take a
    # piece of work does it. There is no separate main connection.
    connections: list[LLMConnection] = Field(default_factory=list)
    # Whether models may run on this computer (Ollama). The owner switches it
    # in Settings; the .env value is only the starting default.
    allow_local_models: bool = settings.LLM_ALLOW_LOCAL_PROVIDER


# Fields of the single main model that settings saved before 2026-12-07 hold.
LEGACY_MAIN_FIELDS = (
    "provider",
    "hosted_base_url",
    "hosted_model",
    "vision_model",
    "chat_model",
    "bulk_model",
    "api_key",
    "main_position",
)


def _free_connection_name(taken: set[str]) -> str:
    index = 0
    while f"connection-{index}" in taken:
        index += 1
    taken.add(f"connection-{index}")
    return f"connection-{index}"


def absorb_main_connection(llm: dict, main_key: str | None) -> bool:
    """Move the old main model into the connection list, where it was placed.

    Settings saved before 2026-12-07 held the main model in fields of its own
    and put it before the connection at ``main_position``. It becomes an
    ordinary connection at that place, with its key, its image model and the
    private context it always took. A model it used only for quick replies or
    for reading documents becomes a connection that takes only that work, just
    ahead of it. Returns whether the settings changed.
    """
    if not any(field in llm for field in LEGACY_MAIN_FIELDS):
        return False
    connections = list(llm.get("connections") or [])
    taken = {str(item.get("name") or "") for item in connections}
    provider = normalize_llm_provider(llm.get("provider") or settings.LLM_PROVIDER)
    capability = llm_provider_capability(provider)
    if capability is not None and provider in CONNECTION_FIELDS:
        needs = CONNECTION_FIELDS[provider]
        default_model = (
            settings.NVIDIA_MODEL
            if provider == "nvidia_nim"
            else settings.OLLAMA_MODEL if provider == "ollama" else ""
        )
        model = str(llm.get("hosted_model") or "").strip() or default_model
        base_url = (
            str(llm.get("hosted_base_url") or "").strip().rstrip("/")
            or capability.default_base_url
            or ""
        )
        key = (str(llm.get("api_key") or "").strip() or main_key or "").strip()

        def connection(roles, connection_model, vision_model=""):
            return {
                "name": _free_connection_name(taken),
                "provider": provider,
                "base_url": base_url if "base_url" in needs else "",
                "model": connection_model,
                "api_key": (key or None) if "api_key" in needs else None,
                "roles": roles,
                "enabled": True,
                "rate_per_minute": max(
                    1, min(6000, int(settings.LLM_RATE_LIMIT_PER_MINUTE))
                ),
                "max_concurrency": max(1, min(64, int(settings.LLM_MAX_CONCURRENCY))),
                "private_context": True,
                "vision_model": vision_model,
            }

        absorbed = []
        for role in ("chat", "bulk"):
            role_model = str(llm.get(f"{role}_model") or "").strip()
            if role_model and role_model != model:
                absorbed.append(connection([role], role_model))
        absorbed.append(
            connection(
                ["chat", "bulk", "planning"],
                model,
                str(llm.get("vision_model") or "").strip()
                or (capability.default_vision_model or ""),
            )
        )
        position = max(0, min(int(llm.get("main_position") or 0), len(connections)))
        connections[position:position] = absorbed
    for field in LEGACY_MAIN_FIELDS:
        llm.pop(field, None)
    llm["connections"] = connections
    return True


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
    # The old single main model's key; read once, when it becomes a connection.
    llm_api_key: str | None = settings.NVIDIA_API_KEY
    # Each model connection's key, by connection name.
    llm_connection_keys: dict[str, str] = Field(default_factory=dict)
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
        secrets = cls._load_secrets()
        if not path.exists():
            # A first start offers the model set in .env, if there is one.
            llm: dict = {"provider": settings.LLM_PROVIDER}
            absorb_main_connection(
                llm if secrets.llm_api_key else {}, secrets.llm_api_key
            )
            runtime = RuntimeSettings(
                llm=LLMRuntimeSettings.model_validate(
                    {"connections": llm.get("connections") or []}
                )
            )
            cls.save(runtime)
            return runtime
        raw = json.loads(path.read_text(encoding="utf-8"))
        absorbed = absorb_main_connection(
            raw.setdefault("llm", {}), secrets.llm_api_key
        )
        runtime = RuntimeSettings.model_validate(raw)
        # Keys live in the secrets file; one still in the settings file (saved
        # before 2026-12-07) is moved there by the save below.
        keys_in_settings = any(c.api_key for c in runtime.llm.connections)
        for connection in runtime.llm.connections:
            connection.api_key = connection.api_key or secrets.llm_connection_keys.get(
                connection.name
            )
        runtime.research.api_key = secrets.research_api_key
        runtime.gmail.password = secrets.gmail_password
        runtime.gmail.password_set = bool(secrets.gmail_password)
        runtime.plaid.client_id = secrets.plaid_client_id
        runtime.plaid.secret = secrets.plaid_secret
        runtime.plaid.access_token = secrets.plaid_access_token
        if absorbed or keys_in_settings or cls._needs_secret_migration(raw):
            cls.save(runtime)
        return runtime

    @classmethod
    def save(cls, runtime: RuntimeSettings) -> None:
        path = Path(settings.RUNTIME_SETTINGS_PATH)
        runtime_public = runtime.model_copy(deep=True)
        for connection in runtime_public.llm.connections:
            connection.api_key = None
        runtime_public.research.api_key = None
        runtime_public.gmail.password = None
        runtime_public.plaid.client_id = None
        runtime_public.plaid.secret = None
        runtime_public.plaid.access_token = None
        cls._write_private_json(path, runtime_public)
        cls._save_secrets(
            RuntimeSecrets(
                # The old main model's key now lives with its connection.
                llm_api_key=None,
                llm_connection_keys={
                    c.name: c.api_key for c in runtime.llm.connections if c.api_key
                },
                research_api_key=runtime.research.api_key,
                gmail_password=runtime.gmail.password,
                plaid_client_id=runtime.plaid.client_id,
                plaid_secret=runtime.plaid.secret,
                plaid_access_token=runtime.plaid.access_token,
            )
        )

    @classmethod
    async def reset(cls) -> IntegrationSettingsResponse:
        llm_before = cls.load().llm
        runtime = RuntimeSettings()
        cls.save(runtime)
        await cls._apply_connection_change(llm_before, runtime.llm)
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
                    "On. Paper runs place simulated orders here."
                    if runtime.paper_trading.enabled
                    else "Off. Paper runs record decisions but place no simulated orders."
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
                        server_command=connection.server_command,
                        server_model=connection.server_model,
                        server_options=connection.server_options,
                        server_program=connection.server_program,
                        found_server_program=found_server_program(),
                        server_status=server_status(connection.name),
                        api_key_set=bool(connection.api_key),
                        model_catalog_available=bool(
                            connection.api_key and catalog_base_url(connection.base_url)
                        ),
                    )
                    for connection in runtime.llm.connections
                ],
                available_providers=[
                    capability.public_dict()
                    # Local kinds are listed too; choosing one asks for the
                    # Allow local models switch.
                    for capability in selectable_llm_providers(allow_local=True)
                ],
                allow_local_models=runtime.llm.allow_local_models,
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
        from investos.core.llm import connection_configuration_issue

        enabled = [c for c in runtime.llm.connections if c.enabled]
        ready = [
            c
            for c in enabled
            if connection_configuration_issue(
                c, local_allowed=runtime.llm.allow_local_models
            )
            is None
        ]
        if not enabled:
            llm_ready = False
            llm_msg = "Add a model in Settings → Models."
        elif not ready:
            llm_ready = False
            llm_msg = "No model is set up yet. Each model's card says what it needs."
        else:
            llm_ready = True
            llm_msg = (
                f"{len(ready)} of {len(enabled)} models are set up. Prophet "
                "checks that each one answers when it uses it."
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
        llm_before = runtime.llm.model_copy(deep=True)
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
        await cls._apply_connection_change(llm_before, runtime.llm)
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

    @classmethod
    async def _apply_connection_change(cls, before, after) -> None:
        """Calls still running on a connection this change switched off stop
        now, and a local model it stopped using is unloaded now, not when the
        server's own idle timer expires. A local server Prophet runs for a
        connection starts or stops with it."""
        withdraw_calls(cls._connections_withdrawn(before, after))
        await release_local_models(before, after)
        await asyncio.to_thread(sync_local_servers, after)

    @staticmethod
    def _connections_withdrawn(before, after) -> set[str]:
        """Connections that could take work before and no longer can, as they
        were: switched off, removed, made unusable (local models turned off)
        or pointed at another server or model."""
        from investos.core.llm import connection_usable

        def serving(connection, llm) -> bool:
            return connection.enabled and connection_usable(
                connection, local_allowed=llm.allow_local_models
            )

        def target(connection) -> tuple:
            return (
                connection.provider,
                connection.base_url,
                connection.model,
                connection.vision_model,
                connection.server_command,
                connection.server_model,
                connection.server_options,
                connection.server_program,
            )

        now = {connection.name: connection for connection in after.connections}
        return {
            connection.name
            for connection in before.connections
            if serving(connection, before)
            and (
                connection.name not in now
                or not serving(now[connection.name], after)
                or target(now[connection.name]) != target(connection)
            )
        }

    @staticmethod
    def _update_llm(
        current: LLMRuntimeSettings,
        update: LLMIntegrationSettingsUpdate,
    ) -> LLMRuntimeSettings:
        data = current.model_dump()
        if update.allow_local_models is not None:
            data["allow_local_models"] = update.allow_local_models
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
                fixed = LLM_PROVIDER_CAPABILITIES.get(item.provider)
                if fixed and not fixed.accepts_base_url and fixed.default_base_url:
                    # A service with one documented address (Ollama Cloud, Z.ai).
                    base_url = fixed.default_base_url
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
                server = {
                    field: getattr(item, field).strip() for field in SERVER_FIELDS
                }
                saved = existing.get(name)
                if settings.API_ALLOW_NON_LOOPBACK and any(
                    value != (getattr(saved, field) if saved else "")
                    for field, value in server.items()
                ):
                    # The server runs with Prophet's permissions; another
                    # computer must not be able to set what it runs.
                    raise ValueError(
                        "A local server's settings can be changed only while "
                        "Prophet accepts requests from this computer alone."
                    )
                if any(server.values()) and not (
                    item.provider == "openai_compatible" and is_loopback_url(base_url)
                ):
                    raise ValueError(
                        f"Model connection {name!r} can start a server only at an "
                        "address on this computer."
                    )
                server_problem = local_server_problem(**server)
                if server_problem:
                    raise ValueError(f"Model connection {name!r}: {server_problem}")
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
                        **server,
                    }
                )
            data["connections"] = connections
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
