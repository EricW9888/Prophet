from pathlib import Path

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from investos.core.providers import LLM_PROVIDER_CAPABILITIES

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NVIDIA_PROVIDER = LLM_PROVIDER_CAPABILITIES["nvidia_nim"]
OLLAMA_PROVIDER = LLM_PROVIDER_CAPABILITIES["ollama"]


class Settings(BaseSettings):
    PROJECT_NAME: str = "Prophet"
    API_V1_STR: str = "/api"
    FRONTEND_ORIGINS: str = "http://localhost:3000,http://127.0.0.1:3000"
    PROPHET_REMOTE_ACCESS_USER: str | None = None
    API_ALLOW_NON_LOOPBACK: bool = False
    ENVIRONMENT: str = "development"

    POSTGRES_USER: str = "investos"
    POSTGRES_PASSWORD: str
    POSTGRES_SERVER: str = "127.0.0.1"
    POSTGRES_PORT: str = "5432"
    POSTGRES_DB: str = "investos"

    @property
    def SQLALCHEMY_DATABASE_URI(self) -> str:
        return f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"

    # Storage
    STORAGE_DIR: str = str(PROJECT_ROOT / "data" / "storage")
    MEDIA_TEMP_DIR: str | None = None
    MEDIA_TEMP_RETENTION_HOURS: int = 24
    MEDIA_STORE_RAW_MEDIA: bool = False
    MEDIA_MAX_DOWNLOAD_MB: int = 512
    YOUTUBE_LOCAL_TRANSCRIPTION_ENABLED: bool = False
    YOUTUBE_DOWNLOADER_BIN: str = "yt-dlp"
    YOUTUBE_TRANSCRIBER_BIN: str = "whisper"
    YOUTUBE_TRANSCRIPTION_MODEL: str = "base"
    YOUTUBE_TRANSCRIPTION_TIMEOUT_SECONDS: int = 1800
    YOUTUBE_MAX_DURATION_SECONDS: int = 14400
    YOUTUBE_FRAME_OCR_ENABLED: bool = False
    YOUTUBE_OCR_BIN: str = "tesseract"
    YOUTUBE_FRAME_INTERVAL_SECONDS: int = 30
    YOUTUBE_FRAME_MAX_COUNT: int = 120
    YOUTUBE_FRAME_EXTRACTION_TIMEOUT_SECONDS: int = 1800
    YOUTUBE_CHANNEL_ENUMERATION_TIMEOUT_SECONDS: int = 45
    YOUTUBE_ADAPTIVE_INVESTIGATION_ENABLED: bool = True
    YOUTUBE_INVESTIGATION_MAX_TRANSCRIPT_CHARS: int = 16000
    YOUTUBE_INVESTIGATION_TIMEOUT_SECONDS: int = 45
    YOUTUBE_CHANNEL_REVIEW_ENABLED: bool = True
    YOUTUBE_CHANNEL_REVIEW_INTERVAL_SECONDS: int = 21600
    YOUTUBE_CHANNEL_REVIEW_SOURCE_LIMIT: int = 10
    YOUTUBE_CHANNEL_REVIEW_VIDEO_LIMIT: int = 12
    YOUTUBE_CHANNEL_AUTO_INGEST_ENABLED: bool = True
    YOUTUBE_CHANNEL_AUTO_INGEST_LIMIT_PER_SOURCE: int = 2
    INGESTION_MAX_UPLOAD_MB: int = 25
    INGESTION_MAX_NOTE_CHARS: int = 2_000_000
    EVIDENCE_EXTRACTION_MAX_ATTEMPTS: int = 5
    EVIDENCE_EXTRACTION_WINDOW_CHARS: int = Field(default=12000, ge=512)
    EVIDENCE_EXTRACTION_OVERLAP_CHARS: int = Field(default=600, ge=0)
    EVIDENCE_EXTRACTION_RETRY_BASE_SECONDS: int = 300
    EVIDENCE_EXTRACTION_RETRY_MAX_SECONDS: int = 21600
    PORTFOLIO_IMPORT_MAX_MB: int = 5
    URL_FETCH_TIMEOUT_SECONDS: float = 20.0
    URL_FETCH_MAX_REDIRECTS: int = 5
    URL_FETCH_MAX_RESPONSE_MB: int = 2
    URL_FETCH_ALLOWED_PORTS: str = "80,443"
    BACKUP_ENABLED: bool = True
    BUSINESS_MAP_ENABLED: bool = True
    SEC_FINANCIALS_ENABLED: bool = True
    INDUSTRY_REFRESH_ENABLED: bool = True
    INSIDER_FILINGS_ENABLED: bool = True
    COMPANY_FILINGS_ENABLED: bool = True
    MARKET_INSIDER_BUYING_ENABLED: bool = True
    MARKET_INSIDER_BUYING_MIN_VALUE: float = 100_000
    ARK_TRADES_ENABLED: bool = True
    BUSINESS_MAP_BATCH_SIZE: int = 12
    SEC_FINANCIALS_BATCH_SIZE: int = 20
    BACKUP_DIR: str = str(PROJECT_ROOT / "backups")
    BACKUP_KEEP_COUNT: int = 7
    BACKUP_MAX_TOTAL_MB: int = 1024
    WEB_PUSH_ENABLED: bool = True
    WEB_PUSH_VAPID_SUBJECT: str | None = None
    WEB_PUSH_DISPATCH_INTERVAL_SECONDS: int = 60
    WEB_PUSH_TIMEOUT_SECONDS: float = 10.0
    WEB_PUSH_MAX_ATTEMPTS: int = 5

    LLM_PROVIDER: str = "nvidia_nim"
    LLM_TIMEOUT_SECONDS: int = 120
    # How long background model work may wait in Prophet's own queue before its
    # model budget (above) starts.
    LLM_BACKGROUND_QUEUE_SECONDS: int = 1800
    # Structured extraction returns large outputs: on 2026-11-29 successful
    # calls took a median 57 s and a 90th percentile of 104 s, so the general
    # 120 s limit cut off about one attempt in four, which then started over.
    EXTRACTION_LLM_TIMEOUT_SECONDS: int = 300
    # A full analysis answer: on 2026-12-01 the provider took 151-240 s to
    # return about 6,000 output tokens from about 89,000 input tokens. The
    # earlier 120 s cap cut off 66% of a week's answers, which then fell back
    # to a stored-records template.
    REASONING_LLM_TIMEOUT_SECONDS: int = 300
    LLM_STRUCTURED_MAX_TOKENS: int = 12000
    # Global throttle for hosted LLM providers (shared across backfill + all
    # background automation jobs) to stay under provider rate quotas.
    LLM_RATE_LIMIT_PER_MINUTE: int = 30
    LLM_MAX_CONCURRENCY: int = 2
    CHAT_RESEARCH_HOLDINGS_PER_QUERY: int = Field(default=3, ge=1, le=10)
    CHAT_RESEARCH_MAX_HOLDING_QUERIES: int = Field(default=0, ge=0)
    CHAT_RESEARCH_GAP_ROUNDS: int = Field(default=2, ge=0)
    CHAT_ATTACHMENT_MAX_FILES: int = Field(default=10, ge=1)
    CHAT_ATTACHMENT_MAX_FILE_MB: int = Field(default=25, ge=1)
    CHAT_ATTACHMENT_MAX_TURN_MB: int = Field(default=50, ge=1)
    CHAT_ATTACHMENT_MAX_TEXT_CHARS: int = Field(default=200_000, ge=1)
    CHAT_ATTACHMENT_MAX_IMAGE_PIXELS: int = Field(default=40_000_000, ge=1)
    CHAT_ATTACHMENT_MAX_SHEET_CELLS: int = Field(default=1_000_000, ge=1)
    CHAT_JOB_HEALTH_POLL_SECONDS: float = Field(default=5, ge=0.05, le=60)
    LLM_ALLOW_LOCAL_PROVIDER: bool = False
    LLM_RECOVERY_PROVIDERS: str = ""
    CORROBORATION_MIN_INDEPENDENT_SOURCES: int = 2
    CORROBORATION_NEAR_DUPLICATE_MAX_DISTANCE: int = 3
    CORROBORATION_LINEAGE_BACKFILL_BATCH_SIZE: int = 100
    INTEGRITY_INVESTMENT_EDGE_REPAIR_BATCH_SIZE: int = 1000
    REASONING_INDEPENDENT_REVIEW_ENABLED: bool = True
    SHADOW_LLM_TIMEOUT_SECONDS: int = 45
    SHADOW_PAPER_PROVIDER: str = "local_simulator"
    SHADOW_PAPER_SLIPPAGE_BPS: float = 5.0
    SHADOW_PAPER_FEE_PER_ORDER: float = 0.0
    SHADOW_PAPER_MAX_BUY_ORDER_PCT_EQUITY: float = 25.0
    SHADOW_PAPER_ALLOW_FRACTIONAL: bool = True
    SHADOW_PAPER_REQUIRE_REGULAR_SESSION: bool = True
    SHADOW_LESSON_MIN_RUNS: int = 3
    SHADOW_LESSON_MATERIAL_ALPHA: float = 0.01
    SHADOW_LESSON_VALIDATION_CONSISTENCY: float = 0.67
    SHADOW_LESSON_STALE_DAYS: int = 180
    SHADOW_LESSON_CONTEXT_LIMIT: int = 6
    SHADOW_LESSON_RECONCILE_BATCH_SIZE: int = 25
    SHADOW_REFRESH_INTERVAL_SECONDS: int = 300
    SHADOW_EVIDENCE_EVENT_BATCH_SIZE: int = 20
    SHADOW_HORIZON_SHORT_DAYS: int = 7
    SHADOW_HORIZON_ADAPTIVE_DAYS: int = 14
    SHADOW_HORIZON_MEDIUM_DAYS: int = 30
    SHADOW_HORIZON_LONG_DAYS: int = 90
    SHADOW_MIN_CHECKPOINT_INTERVAL_SECONDS: int = 21600
    AGENT_DYNAMIC_ANALYSIS_LENS_LIMIT: int = 4
    AGENT_HISTORICAL_ANALOGY_CONTEXT_LIMIT: int = 4
    OLLAMA_BASE_URL: str = OLLAMA_PROVIDER.default_base_url
    OLLAMA_MODEL: str | None = None
    NVIDIA_BASE_URL: str = NVIDIA_PROVIDER.default_base_url
    NVIDIA_MODEL: str = NVIDIA_PROVIDER.default_model
    NVIDIA_API_KEY: str | None = None
    TAVILY_API_KEY: str | None = None
    CODEX_BIN: str = "codex"
    CODEX_MODEL: str | None = None
    CODEX_SANDBOX: str = "read-only"
    CLAUDE_CODE_BIN: str = "claude"
    CODEX_TIMEOUT_SECONDS: int = 120
    AUTOMATION_ENABLED: bool = True
    AUTOMATION_POLL_SECONDS: int = 300
    NEWS_INTAKE_ENABLED: bool = True
    LISTING_DIRECTORY_REFRESH_SECONDS: int = Field(default=3600, ge=3600, le=604800)
    US_LISTING_DIRECTORY_URLS: list[str] = [
        "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
        "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt",
    ]
    NEWS_INTAKE_POLL_SECONDS: int = Field(default=300, ge=60, le=86400)
    NEWS_INTAKE_CAPTURE_SECONDS: int = Field(default=60, ge=10, le=86400)
    NEWS_INTAKE_FETCH_BATCH_SIZE: int = Field(default=3, ge=1, le=20)
    NEWS_INTAKE_LOOKBACK_HOURS: int = Field(default=72, ge=1, le=720)
    # Oldest-first extraction treats a routine EDGAR filing as this much newer
    # than it is, so substantive work captured within this window goes first.
    # Older routine filings then compete on age again: delayed, never excluded.
    EXTRACTION_ROUTINE_FILING_DELAY_HOURS: int = Field(default=72, ge=0, le=720)
    NEWS_FEED_URLS: list[str] = [
        "https://www.cnbc.com/id/100003114/device/rss/rss.html",
        "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
        "https://feeds.bbci.co.uk/news/business/rss.xml",
        "https://www.globenewswire.com/AtomFeed/subjectcode/86-Management%20Changes/feedTitle/GlobeNewswire%20-%20Management%20Changes",
        "https://www.prnewswire.com/rss/business-technology-latest-news/business-technology-latest-news-list.rss",
        "https://www.prnewswire.com/rss/policy-public-interest-latest-news/policy-public-interest-latest-news-list.rss",
        "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&count=100&owner=exclude&output=atom",
        "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&count=100&owner=exclude&output=atom",
        "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=6-K&count=100&owner=exclude&output=atom",
        "https://www.sec.gov/news/pressreleases.rss",
        "https://www.federalreserve.gov/feeds/press_all.xml",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCAzhpt9DmG6PnHXjmJTvRGQ",
        "https://www.bls.gov/feed/empsit.rss",
        "https://www.bls.gov/feed/cpi.rss",
    ]
    AUTOMATION_STARTUP_CATCHUP_DELAY_SECONDS: int = 30
    INVESTMENT_OBJECT_BACKFILL_ENABLED: bool = True
    INVESTMENT_OBJECT_BACKFILL_INTERVAL_SECONDS: int = 43200
    INVESTMENT_OBJECT_BACKFILL_SCAN_LIMIT: int = 300
    INVESTMENT_OBJECT_BACKFILL_BATCH_SIZE: int = 2
    INVESTMENT_OBJECT_BACKFILL_MIN_CONFIDENCE: float = 0.8
    MARKET_SETUP_ASSESSMENT_INTERVAL_SECONDS: int = 21600
    MARKET_SETUP_ASSESSMENT_BATCH_SIZE: int = 5
    MARKET_SETUP_ASSESSMENT_SCAN_LIMIT: int = 500
    MARKET_SETUP_ASSESSMENT_MIN_CONFIDENCE: float = 0.8
    MARKET_SETUP_ASSESSMENT_GRACE_HOURS: int = 6
    MARKET_SETUP_ASSESSMENT_RETRY_HOURS: int = 24
    MARKET_SETUP_ASSESSMENT_RESEARCH_LIMIT: int = 1
    PATTERN_DISCOVERY_ENABLED: bool = True
    PATTERN_DISCOVERY_INTERVAL_SECONDS: int = 21600
    PATTERN_DISCOVERY_LOOKBACK_DAYS: int = 45
    PATTERN_DISCOVERY_MAX_SIGNALS: int = 80
    PATTERN_DISCOVERY_MIN_CONFIDENCE: float = 0.78
    PATTERN_DISCOVERY_DEDUP_DAYS: int = 45
    PATTERN_DISCOVERY_DEDUP_TICKER_CONTAINMENT: float = 0.75
    PATTERN_DISCOVERY_DEDUP_EVIDENCE_CONTAINMENT: float = 0.5
    PATTERN_DISCOVERY_DEDUP_TOKEN_CONTAINMENT: float = 0.35
    PATTERN_DISCOVERY_LLM_TIMEOUT_SECONDS: int = 45
    OPPORTUNITY_DISCOVERY_ENABLED: bool = True
    OPPORTUNITY_DISCOVERY_INTERVAL_SECONDS: int = 21600
    OPPORTUNITY_DISCOVERY_MAX_SUBJECTS_PER_RUN: int = 4
    OPPORTUNITY_DISCOVERY_REVISIT_HOURS: int = 24
    OPPORTUNITY_DISCOVERY_CANDIDATE_TTL_DAYS: int = 14
    OPPORTUNITY_DISCOVERY_LLM_TIMEOUT_SECONDS: int = 45
    SOURCE_CLAIM_ASSESSMENT_INTERVAL_SECONDS: int = 21600
    SOURCE_CLAIM_ASSESSMENT_BATCH_SIZE: int = 20
    SOURCE_CLAIM_ASSESSMENT_SCAN_LIMIT: int = 500
    SOURCE_CLAIM_ASSESSMENT_MIN_CONFIDENCE: float = 0.8
    SOURCE_CLAIM_ASSESSMENT_RETRY_HOURS: int = 24
    SOURCE_CLAIM_ASSESSMENT_RETRY_SHARE: float = 0.25
    SOURCE_CLAIM_ASSESSMENT_RESEARCH_LIMIT: int = 1
    RUNTIME_SETTINGS_PATH: str = str(PROJECT_ROOT / "data" / "runtime_settings.json")
    PLAID_CLIENT_ID: str | None = None
    PLAID_SECRET: str | None = None
    PLAID_ENV: str = "sandbox"
    MARKET_DATA_ENABLED: bool = True
    MARKET_DATA_PROVIDER: str = "yahoo_finance"
    MARKET_DATA_REFRESH_SECONDS: int = 60
    # Destructive development tooling is opt-in and remains loopback-only even
    # when enabled. Shared deployments need a real authentication boundary.
    DEV_RESET_ENABLED: bool = False

    @field_validator(
        "STORAGE_DIR",
        "MEDIA_TEMP_DIR",
        "BACKUP_DIR",
        "RUNTIME_SETTINGS_PATH",
        mode="after",
    )
    @classmethod
    def resolve_repository_relative_paths(cls, value: str | None) -> str | None:
        if value is None:
            return None
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return str(path.resolve())

    @field_validator("EVIDENCE_EXTRACTION_OVERLAP_CHARS")
    @classmethod
    def validate_extraction_overlap(cls, value: int, info: ValidationInfo) -> int:
        if value >= info.data.get("EVIDENCE_EXTRACTION_WINDOW_CHARS", 12000):
            raise ValueError(
                "Extraction overlap must be smaller than the source window."
            )
        return value

    @property
    def DEVELOPMENT_RESET_AVAILABLE(self) -> bool:
        return (
            self.DEV_RESET_ENABLED
            and self.ENVIRONMENT.strip().casefold() == "development"
        )

    @property
    def URL_FETCH_ALLOWED_PORT_SET(self) -> frozenset[int]:
        ports: set[int] = set()
        for value in self.URL_FETCH_ALLOWED_PORTS.split(","):
            try:
                port = int(value.strip())
            except ValueError as exc:
                raise ValueError(
                    "URL_FETCH_ALLOWED_PORTS must contain integers."
                ) from exc
            if not 1 <= port <= 65535:
                raise ValueError("URL_FETCH_ALLOWED_PORTS contains an invalid port.")
            ports.add(port)
        if not ports:
            raise ValueError("URL_FETCH_ALLOWED_PORTS must not be empty.")
        return frozenset(ports)

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        case_sensitive=True,
    )


settings = Settings()
