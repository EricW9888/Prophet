from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable
from uuid import UUID

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import desc, select, tuple_

from investos.config import settings
from investos.core.llm import compact_exception_message, model_route_available
from investos.core.provider_health import (
    LLMProviderCooldownError,
    ProviderHealthStore,
    describe_failure,
    probe_llm_provider,
    retryable_provider_failure,
    waiting_for_provider,
)
from investos.core.research_providers import configured_research_providers
from investos.core.work_signals import listen_for_work_signals
from investos.db import async_session_maker
from investos.models.coverage import CoverageMap, UnresolvedQuestion
from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence
from investos.models.portfolio import Position
from investos.models.review import ReviewQueueItem
from investos.models.theme import Theme
from investos.services.agent import AgentService
from investos.services.agent_action_log import AgentActionLogService
from investos.services.ark_holdings import ArkHoldingsService
from investos.services.artifact_hygiene import (
    is_artifact_question_text,
    is_artifact_subject_name,
)
from investos.services.brokerage import BrokerageService
from investos.services.business_map import BusinessMapService
from investos.services.canonical_state import CanonicalStateService
from investos.services.company_filings import CompanyFilingIntake
from investos.services.company_news import CompanyNewsIntake
from investos.services.database_backup import DatabaseBackupService
from investos.services.entity_hygiene import EntityHygieneService
from investos.services.evidence_processing import EvidenceProcessingService
from investos.services.fundamentals import FundamentalMetricService
from investos.services.insider_filings import InsiderFilingService
from investos.services.integrity import IntegrityService
from investos.services.investment_object_backfill import InvestmentObjectBackfillService
from investos.services.listing_directory import ListingDirectoryService
from investos.services.market_data import MarketDataService
from investos.services.market_insider_buying import MarketInsiderBuyingService
from investos.services.market_setup import MarketSetupSignalService
from investos.services.media_workspace import MediaIngestionPolicy
from investos.services.news_intake import NewsIntakeService
from investos.services.opportunity import OpportunityDiscoveryService
from investos.services.pattern_discovery import PatternDiscoveryService
from investos.services.push_notification import PushNotificationService
from investos.services.question_lifecycle import (
    ACTIVE_QUESTION_STATUSES,
    RESEARCH_QUESTION_STATUSES,
    RESOLUTION_QUESTION_STATUSES,
    QuestionLifecycleService,
)
from investos.services.relation_review import RelationReviewService
from investos.services.research import ResearchService
from investos.services.review import ReviewService
from investos.services.risk import RiskService
from investos.services.runtime_settings import RuntimeSettingsStore
from investos.services.sec_financials import SecFinancialsService
from investos.services.sec_industry import SecIndustryService
from investos.services.shadow import ShadowService
from investos.services.source import SourceService
from investos.services.theme_hygiene import ThemeHygieneService
from investos.services.work_outcomes import evidence_work_outcome
from investos.services.youtube import YouTubeService
from investos.workers.extraction import ExtractionWorker

logger = logging.getLogger(__name__)


@dataclass
class JobTelemetry:
    name: str
    interval_seconds: int
    enabled: bool = True
    last_run_at: datetime | None = None
    last_status: str = "idle"
    detail: str | None = None
    last_trigger: str | None = None
    is_running: bool = False
    provider_deferred: bool = False


# What an evidence-processing outcome means, for the Activity page.
EVIDENCE_OUTCOME_WORDS = {
    "deferred": "Evidence is waiting for the AI provider.",
    "knowledge_promoted": "New evidence was added to what Prophet knows.",
    "source_text_advanced": "More of a source's text was read.",
}


class AutomationCoordinator:
    # Spacing between overdue jobs that catch up after a restart, so they do
    # not all start in the same instant.
    OVERDUE_STAGGER_SECONDS = 5
    SIGNAL_JOBS = {
        "universe_scope_changed": ("listing_directory",),
        "universe_directory_changed": ("opportunity_discovery",),
        "news_feed_changed": ("news_intake",),
        "evidence_arrived": ("evidence_processing",),
        "evidence_backlog": ("evidence_processing",),
        "subject_refresh_ready": ("evidence_subject_refresh",),
        "evidence_ready": (
            "question_resolution",
            "agent_reflection",
            "strategist_cycle",
        ),
        "question_actionable": ("research_loop",),
        "shadow_evidence_queued": ("shadow_refresh",),
        "provider_recovered": (
            "evidence_processing",
            "shadow_refresh",
        ),
        "queue_catchup": (
            "news_capture",
            "evidence_processing",
            "evidence_subject_refresh",
            "question_resolution",
            "research_loop",
            "shadow_refresh",
            "strategist_cycle",
        ),
    }
    LLM_DEPENDENT_JOBS = frozenset(
        {
            "evidence_subject_refresh",
            "research_loop",
            "question_resolution",
            "relation_review",
            "briefing_refresh",
            "agent_reflection",
            "shadow_discovery",
            "opportunity_discovery",
            "strategist_cycle",
            "pattern_discovery",
            "youtube_channel_review",
            "source_claim_assessment",
            "market_setup_assessment",
            "investment_object_backfill",
        }
    )

    def __init__(self) -> None:
        self.scheduler = AsyncIOScheduler(
            timezone="UTC",
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": 60,
            },
        )
        self.telemetry: dict[str, JobTelemetry] = {}
        # What each registered job runs; "Run now" uses the same functions.
        self._job_functions: dict[str, Callable[[], object]] = {}
        self._shutting_down = False
        self._signal_listener: asyncio.Task | None = None
        self._pending_signals: dict[str, str] = {}
        self._discovery_resume_run_id = None
        self._active_jobs: set[str] = set()
        self._last_model_attempt_at: dict[str, datetime] = {}
        self._recent_publisher_turn = False
        # Interval schedules restart from "now" on every process start, so a job
        # whose interval exceeds typical uptime would never run. The last
        # completed run is kept on disk and each schedule resumes from it.
        self._completed_runs: dict[str, datetime] = {}
        # What each job found on its last completed run, shown after a restart.
        self._completed_results: dict[str, dict[str, str | None]] = {}
        self._overdue_jobs_scheduled = 0

    @staticmethod
    def _schedule_state_path() -> Path:
        return Path(settings.STORAGE_DIR) / "_system" / "automation_schedule.json"

    def _load_completed_runs(self) -> dict[str, datetime]:
        path = self._schedule_state_path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning(
                "Automation schedule state unreadable; jobs start as overdue."
            )
            return {}
        completed: dict[str, datetime] = {}
        for name, value in (raw.get("completed_runs") or {}).items():
            try:
                stamp = datetime.fromisoformat(str(value))
            except ValueError:
                continue
            completed[str(name)] = stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
        self._completed_results = {
            str(name): {"status": result.get("status"), "detail": result.get("detail")}
            for name, result in (raw.get("last_results") or {}).items()
            if isinstance(result, dict) and str(name) in completed
        }
        return completed

    def _record_completed_run(
        self,
        name: str,
        finished_at: datetime,
        status: str | None = None,
        detail: str | None = None,
    ) -> None:
        self._completed_runs[name] = finished_at
        if status is not None:
            self._completed_results[name] = {"status": status, "detail": detail}
        path = self._schedule_state_path()
        payload = {
            "completed_runs": {
                job: stamp.isoformat()
                for job, stamp in sorted(self._completed_runs.items())
            },
            "last_results": dict(sorted(self._completed_results.items())),
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                dir=path.parent, prefix=".automation-schedule-"
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle)
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        except OSError:
            logger.warning("Automation schedule state could not be saved for %s.", name)

    def _first_run_time(self, name: str, interval_seconds: int) -> datetime:
        """Resume an interval from its last completed run instead of from now."""
        now = datetime.now(UTC)
        last = self._completed_runs.get(name)
        if last is not None:
            due = last + timedelta(seconds=interval_seconds)
            if due > now:
                return due
        # Never completed, or overdue: catch up shortly after startup, staggered
        # so overdue jobs do not all begin in the same instant.
        self._overdue_jobs_scheduled += 1
        return now + timedelta(
            seconds=max(0, int(settings.AUTOMATION_STARTUP_CATCHUP_DELAY_SECONDS or 0))
            + self.OVERDUE_STAGGER_SECONDS * self._overdue_jobs_scheduled
        )

    def _add_interval_job(
        self, name: str, func: Callable[[], object], interval_seconds: int
    ) -> None:
        self.scheduler.add_job(
            self._scheduled_job(name, func),
            "interval",
            seconds=interval_seconds,
            id=name,
            replace_existing=True,
            next_run_time=self._first_run_time(name, interval_seconds),
        )

    @property
    def enabled(self):
        return bool(settings.AUTOMATION_ENABLED and self.scheduler.running)

    def _provider_defers(self, name):
        if name not in self.LLM_DEPENDENT_JOBS:
            return False
        if model_route_available(observed=True):
            return False
        health = ProviderHealthStore.public_status()
        telemetry = self.telemetry.get(name)
        if telemetry:
            detail = f"provider={health.get('provider', 'unknown')} state={health['state']} next_probe={health.get('next_probe_at')}"
            changed = telemetry.last_status != "deferred" or telemetry.detail != detail
            telemetry.last_status = "deferred"
            telemetry.provider_deferred = True
            telemetry.detail = detail
            if changed:
                self._log_job_action(
                    job_name=name,
                    status="deferred",
                    summary="Waiting for a model connection that can take this work.",
                    metadata={"provider_health": health},
                )
        return True

    def _record_job_failure(self, *, job_name, error, summary, detail=None):
        status = "deferred" if waiting_for_provider(error) else "error"
        telemetry = self.telemetry[job_name]
        telemetry.last_status = status
        telemetry.provider_deferred = status == "deferred"
        telemetry.detail = detail if detail is not None else describe_failure(error)
        if status == "error":
            # The traceback is the only record of where it failed (2026-12-02:
            # two jobs failed for hours with an empty reason and no log line).
            logger.warning(
                "%s failed: %s",
                job_name,
                describe_failure(error),
                exc_info=(type(error), error, error.__traceback__),
            )
        self._log_job_action(
            job_name=job_name,
            status=status,
            summary=(
                "Waiting for the AI provider. This work resumes on its own when it responds."
                if status == "deferred"
                else summary
            ),
            metadata=(
                {"detail": describe_failure(error)} if status == "deferred" else None
            ),
        )

    async def _run_provider_health_probe(self):
        telemetry = self.telemetry["provider_health_probe"]
        previous_state = ProviderHealthStore.public_status()["state"]
        health = await probe_llm_provider()
        # Extra connections reopen through their own probes (#299).
        from investos.core.provider_health import connection_statuses, probe_connection

        for connection in connection_statuses():
            if connection["state"] in {"open", "unobserved"}:
                await probe_connection(connection["name"])
        recovered = health["state"] in {"healthy", "recovering"} and (
            previous_state in {"open", "probing", "unobserved"}
            or telemetry.last_status == "deferred"
            or (health["state"] == "healthy" and telemetry.last_status == "warning")
        )
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = (
            "ok"
            if health["state"] == "healthy"
            else "warning" if health["state"] == "recovering" else "deferred"
        )
        telemetry.detail = f"provider_health={health['state']} next_probe={health.get('next_probe_at')}"
        ready_deferred_work = any(
            item.enabled
            and item.last_status == "deferred"
            and item.provider_deferred
            and (
                model_route_available(role="bulk", public=True, observed=True)
                if name == "evidence_processing"
                else model_route_available(observed=True)
            )
            for name, item in self.telemetry.items()
            if name in self.LLM_DEPENDENT_JOBS
            or name in self.SIGNAL_JOBS["provider_recovered"]
        )
        if recovered or ready_deferred_work:
            self.signal_ready_work("provider_recovered")

    def start(self) -> None:
        if not settings.AUTOMATION_ENABLED:
            return
        self._completed_runs = self._load_completed_runs()
        self._overdue_jobs_scheduled = 0
        self._register_job(
            "provider_health_probe", self._run_provider_health_probe, 30, True
        )
        self._shutting_down = False
        self._register_job(
            "database_backup", self._run_database_backup, 86400, settings.BACKUP_ENABLED
        )
        self._register_job("integrity_audit", self._run_integrity_audit, 3600, True)
        self._register_job(
            "industry_refresh",
            self._run_industry_refresh,
            86400,
            settings.INDUSTRY_REFRESH_ENABLED,
        )
        # Review is rebuilt from stored state without a model, so it stays
        # current while the AI provider is cooling down.
        self._register_job(
            "review_queue_refresh", self._run_review_queue_refresh, 900, True
        )
        self._register_job(
            "market_insider_buying_refresh",
            self._run_market_insider_buying_refresh,
            86400,
            settings.MARKET_INSIDER_BUYING_ENABLED,
        )
        self._register_job(
            "ark_trades_refresh",
            self._run_ark_trades_refresh,
            21600,
            settings.ARK_TRADES_ENABLED,
        )
        self._register_job(
            "insider_filings_refresh",
            self._run_insider_filings_refresh,
            21600,
            settings.INSIDER_FILINGS_ENABLED,
        )
        self._register_job(
            "company_filings_refresh",
            self._run_company_filings_refresh,
            1800,
            settings.COMPANY_FILINGS_ENABLED,
        )
        self._register_job(
            "company_news_refresh",
            self._run_company_news_refresh,
            3600,
            settings.COMPANY_NEWS_ENABLED,
        )
        self._register_job(
            "business_map_refresh",
            self._run_business_map_refresh,
            86400,
            settings.BUSINESS_MAP_ENABLED,
        )
        self._register_job(
            "sec_financials_refresh",
            self._run_sec_financials_refresh,
            21600,
            settings.SEC_FINANCIALS_ENABLED,
        )
        self._register_job(
            "news_intake",
            self._run_news_intake,
            settings.NEWS_INTAKE_POLL_SECONDS,
            settings.NEWS_INTAKE_ENABLED,
        )
        self._register_job(
            "news_capture",
            self._run_news_capture,
            settings.NEWS_INTAKE_CAPTURE_SECONDS,
            settings.NEWS_INTAKE_ENABLED,
        )
        self._register_job(
            "listing_directory",
            self._run_listing_directory,
            settings.LISTING_DIRECTORY_REFRESH_SECONDS,
            False,
        )
        self._register_job(
            "research_loop",
            self._run_research_loop,
            settings.AUTOMATION_POLL_SECONDS,
            True,
        )
        self._register_job(
            "question_resolution", self._run_question_resolution, 3600, True
        )
        self._register_job("relation_review", self._run_relation_review, 1800, True)
        # What matters now, ranked relative to the portfolio; skips the model
        # when the candidates have not changed.
        self._register_job("briefing_refresh", self._run_briefing_refresh, 900, True)
        self._register_job("agent_reflection", self._run_agent_reflection, 900, True)
        self._register_job(
            "shadow_refresh",
            self._run_shadow_refresh,
            max(60, settings.SHADOW_REFRESH_INTERVAL_SECONDS),
            True,
        )
        self._register_job(
            "evidence_processing", self._run_evidence_processing, 120, True
        )
        self._register_job(
            "evidence_subject_refresh",
            self._run_evidence_subject_refresh,
            settings.AUTOMATION_POLL_SECONDS,
            True,
        )
        self._register_job("strategist_cycle", self._run_strategist_cycle, 3600, True)
        self._register_job(
            "pattern_discovery",
            self._run_pattern_discovery,
            settings.PATTERN_DISCOVERY_INTERVAL_SECONDS,
            settings.PATTERN_DISCOVERY_ENABLED,
        )
        self._register_job("shadow_discovery", self._run_shadow_discovery, 21600, True)
        self._register_job(
            "opportunity_discovery",
            self._run_opportunity_discovery,
            settings.OPPORTUNITY_DISCOVERY_INTERVAL_SECONDS,
            settings.OPPORTUNITY_DISCOVERY_ENABLED,
        )
        self._register_job(
            "watcher_loop",
            self._run_watcher_loop,
            settings.AUTOMATION_POLL_SECONDS or 300,
            True,
        )
        self._register_job(
            "owner_notifications",
            self._run_owner_notifications,
            max(30, settings.WEB_PUSH_DISPATCH_INTERVAL_SECONDS),
            settings.WEB_PUSH_ENABLED,
        )
        self._register_job("entity_hygiene", self._run_entity_hygiene, 21600, True)
        self._register_job("theme_hygiene", self._run_theme_hygiene, 21600, True)
        self._register_job("media_cleanup", self._run_media_cleanup, 21600, True)
        self._register_job(
            "youtube_channel_review",
            self._run_youtube_channel_review,
            settings.YOUTUBE_CHANNEL_REVIEW_INTERVAL_SECONDS,
            settings.YOUTUBE_CHANNEL_REVIEW_ENABLED,
        )
        self._register_job(
            "source_claim_assessment",
            self._run_source_claim_assessment,
            settings.SOURCE_CLAIM_ASSESSMENT_INTERVAL_SECONDS,
            True,
        )
        self._register_job(
            "market_setup_assessment",
            self._run_market_setup_assessment,
            settings.MARKET_SETUP_ASSESSMENT_INTERVAL_SECONDS,
            True,
        )
        self._register_job(
            "fundamental_freshness", self._run_fundamental_freshness, 21600, True
        )
        self._register_job(
            "investment_object_backfill",
            self._run_investment_object_backfill,
            settings.INVESTMENT_OBJECT_BACKFILL_INTERVAL_SECONDS,
            settings.INVESTMENT_OBJECT_BACKFILL_ENABLED,
        )

        self._register_job(
            "market_data_refresh",
            self._run_market_data_refresh,
            settings.MARKET_DATA_REFRESH_SECONDS,
            False,
        )
        self._register_job(
            "risk_refresh",
            self._run_risk_refresh,
            max(settings.MARKET_DATA_REFRESH_SECONDS, 300),
            False,
        )
        self._register_job("gmail_sync", self._run_gmail_sync, 86400, False)
        self._register_job(
            "brokerage_reconcile", self._run_brokerage_reconcile, 21600, False
        )
        self.scheduler.start()
        self.sync_runtime_jobs()
        self._signal_listener = asyncio.create_task(
            listen_for_work_signals(self.signal_ready_work)
        )
        self._schedule_startup_run("integrity_audit", self._run_integrity_audit)
        self._schedule_startup_run("news_intake", self._run_news_intake)
        self._schedule_startup_run("listing_directory", self._run_listing_directory)
        self._schedule_startup_run("market_data_refresh", self._run_market_data_refresh)
        self._schedule_startup_run("risk_refresh", self._run_risk_refresh)
        self._schedule_startup_run("gmail_sync", self._run_gmail_sync)
        self._schedule_startup_run("owner_notifications", self._run_owner_notifications)
        catchup_jobs = [
            ("source_claim_assessment", self._run_source_claim_assessment),
            ("market_setup_assessment", self._run_market_setup_assessment),
            ("fundamental_freshness", self._run_fundamental_freshness),
            ("investment_object_backfill", self._run_investment_object_backfill),
            ("pattern_discovery", self._run_pattern_discovery),
        ]
        self._schedule_startup_sequence(
            catchup_jobs,
            delay_seconds=settings.AUTOMATION_STARTUP_CATCHUP_DELAY_SECONDS,
        )

    async def shutdown(self) -> None:
        self._shutting_down = True
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        if self._signal_listener is not None:
            self._signal_listener.cancel()
            await asyncio.gather(self._signal_listener, return_exceptions=True)
            self._signal_listener = None
        self._pending_signals.clear()

    def status(self) -> list[JobTelemetry]:
        self.sync_runtime_jobs()
        return [
            replace(item, is_running=item.name in self._active_jobs)
            for item in self.telemetry.values()
        ]

    def reset_state(self) -> None:
        for telemetry in self.telemetry.values():
            telemetry.last_run_at = None
            telemetry.detail = None
            telemetry.last_trigger = None
            telemetry.last_status = "idle" if telemetry.enabled else "disabled"
            telemetry.provider_deferred = False
        self.sync_runtime_jobs()

    @staticmethod
    def _result_telemetry_status(result: dict) -> str:
        status = str(result.get("status") or "ok").strip().lower()
        if status == "failed":
            return "error"
        if status == "partial":
            return "warning"
        if status in {
            "error",
            "warning",
            "waiting_for_config",
            "cancelled",
            "deferred",
            "busy",
            "running",
            "skipped",
        }:
            return status
        return "ok"

    async def run_job(self, name: str) -> None:
        """Run a registered job now. Every registered job can be run this way;
        there is no second list to keep in step with the registrations."""
        self.sync_runtime_jobs()
        func = self._job_functions.get(name)
        if func is None:
            raise ValueError(f"Unknown job: {name}")
        await self._dispatch_job(name, func, trigger="manual")

    def signal_ready_work(self, signal: str) -> None:
        """Wake existing workers; the signal itself cannot make work eligible."""
        if not self.enabled or self._shutting_down:
            return
        names = self.SIGNAL_JOBS.get(signal, ())
        if signal == "provider_recovered":
            # The dependency declaration owns recovery coverage too. A second
            # hand-maintained model-worker list can strand long-interval work.
            names = tuple(dict.fromkeys((*names, *sorted(self.LLM_DEPENDENT_JOBS))))
        for name in names:
            telemetry = self.telemetry.get(name)
            if telemetry is not None and telemetry.enabled:
                if (
                    signal == "provider_recovered"
                    and name in self.LLM_DEPENDENT_JOBS
                    and telemetry.last_status != "deferred"
                ):
                    continue
                pending = self._pending_signals.get(name)
                if (
                    pending is None
                    or pending == "queue_catchup"
                    or (pending == "provider_recovered" and signal != pending)
                ):
                    self._pending_signals[name] = signal
                self._expedite_pending_job(name)

    def _expedite_pending_job(self, name: str) -> None:
        if (
            self._shutting_down
            or name in self._active_jobs
            or name not in self._pending_signals
        ):
            return
        if (
            self._pending_signals[name] == "provider_recovered"
            and name in self.LLM_DEPENDENT_JOBS
            and self.telemetry[name].last_status != "deferred"
        ):
            # Recovery can arrive during an active request. Once that request
            # finishes, do not replay it merely because the wake hint survived.
            self._pending_signals.pop(name)
            return
        job = self.scheduler.get_job(name)
        if job is None or job.next_run_time is None:
            return
        run_at = datetime.now(UTC) + timedelta(seconds=2)
        last_attempt = self._last_model_attempt_at.get(name)
        if last_attempt is not None:
            run_at = max(
                run_at,
                last_attempt + timedelta(seconds=self.telemetry[name].interval_seconds),
            )
        if run_at < job.next_run_time:
            self.scheduler.modify_job(name, next_run_time=run_at)

    async def _dispatch_job(
        self, name: str, func: Callable[[], object], *, trigger: str
    ) -> None:
        telemetry = self.telemetry.get(name)
        if self._shutting_down:
            if telemetry is not None:
                telemetry.last_status = "cancelled"
                telemetry.detail = "shutdown_cancelled"
            return
        if name in self._active_jobs:
            return
        signal = self._pending_signals.pop(name, None)
        if telemetry is not None:
            telemetry.last_trigger = (
                f"signal:{signal}" if signal and trigger != "manual" else trigger
            )
        self._active_jobs.add(name)
        try:
            if self._provider_defers(name):
                return
            if telemetry is not None:
                telemetry.provider_deferred = False
            result = func()
            if hasattr(result, "__await__"):
                await result
            if telemetry is not None and telemetry.last_status in {"ok", "warning"}:
                self._record_completed_run(
                    name, datetime.now(UTC), telemetry.last_status, telemetry.detail
                )
        finally:
            self._active_jobs.discard(name)
            self._expedite_pending_job(name)

    def _register_job(
        self,
        name: str,
        func: Callable[[], object],
        interval_seconds: int,
        enabled: bool,
    ) -> None:
        self._job_functions[name] = func
        self.telemetry[name] = JobTelemetry(
            name=name,
            interval_seconds=interval_seconds,
            enabled=enabled,
            # Status shows the last recorded completion, not "not run yet",
            # when the job last finished before this process started.
            last_run_at=self._completed_runs.get(name),
            last_status="disabled" if not enabled else "idle",
        )
        # After a restart, show what the job found last time rather than a
        # blank "idle" beside its last run time.
        previous = self._completed_results.get(name)
        if enabled and previous and previous.get("status"):
            self.telemetry[name].last_status = str(previous["status"])
            self.telemetry[name].detail = previous.get("detail")
        if enabled:
            self._add_interval_job(name, func, interval_seconds)

    def _schedule_startup_run(
        self,
        name: str,
        func: Callable[[], object],
        *,
        delay_seconds: int = 0,
    ) -> None:
        telemetry = self.telemetry.get(name)
        if telemetry is None or not telemetry.enabled:
            return
        self.scheduler.add_job(
            self._scheduled_job(name, func, trigger="startup"),
            "date",
            run_date=datetime.now(UTC)
            + timedelta(seconds=max(0, int(delay_seconds or 0))),
            id=f"{name}_startup",
            replace_existing=True,
        )

    def _schedule_startup_sequence(
        self,
        jobs: list[tuple[str, Callable[[], object]]],
        *,
        delay_seconds: int = 0,
    ) -> None:
        enabled_jobs = [
            (name, func)
            for name, func in jobs
            if self.telemetry.get(name) is not None and self.telemetry[name].enabled
        ]
        if not enabled_jobs:
            return

        async def runner() -> None:
            for name, func in enabled_jobs:
                await self._scheduled_job(name, func, trigger="startup")()

        self.scheduler.add_job(
            runner,
            "date",
            run_date=datetime.now(UTC)
            + timedelta(seconds=max(0, int(delay_seconds or 0))),
            id="maintenance_catchup_startup",
            replace_existing=True,
        )

    def _scheduled_job(
        self, name: str, func: Callable[[], object], *, trigger: str = "interval"
    ) -> Callable[[], object]:
        async def runner() -> None:
            try:
                await self._dispatch_job(name, func, trigger=trigger)
            except asyncio.CancelledError:
                if self._shutting_down:
                    telemetry = self.telemetry.get(name)
                    if telemetry is not None:
                        telemetry.last_status = "cancelled"
                        telemetry.detail = "shutdown_cancelled"
                    return
                raise

        return runner

    def sync_runtime_jobs(self) -> None:
        if not settings.AUTOMATION_ENABLED:
            return
        runtime = RuntimeSettingsStore.load()

        self._sync_job(
            "market_data_refresh",
            self._run_market_data_refresh,
            runtime.market_data.refresh_interval_seconds,
            runtime.market_data.enabled,
        )
        self._sync_job(
            "risk_refresh",
            self._run_risk_refresh,
            max(runtime.market_data.refresh_interval_seconds, 300),
            runtime.market_data.enabled,
        )
        self._sync_job(
            "gmail_sync",
            self._run_gmail_sync,
            86400,  # once a day
            runtime.gmail.enabled,
        )
        self._sync_job(
            "brokerage_reconcile",
            self._run_brokerage_reconcile,
            21600,
            bool(runtime.plaid.enabled and runtime.plaid.access_token),
        )
        self._sync_job(
            "opportunity_discovery",
            self._run_opportunity_discovery,
            runtime.opportunity_discovery.interval_seconds,
            runtime.opportunity_discovery.enabled,
        )
        self._sync_job(
            "listing_directory",
            self._run_listing_directory,
            settings.LISTING_DIRECTORY_REFRESH_SECONDS,
            runtime.opportunity_discovery.universe_scope == "us_listed",
        )

    def _sync_job(
        self,
        name: str,
        func: Callable[[], object],
        interval_seconds: int,
        enabled: bool,
    ) -> None:
        telemetry = self.telemetry[name]
        was_enabled = telemetry.enabled
        telemetry.interval_seconds = interval_seconds
        telemetry.enabled = enabled

        existing = self.scheduler.get_job(name)
        current_interval = None
        if existing is not None:
            trigger_interval = getattr(existing.trigger, "interval", None)
            if trigger_interval is not None:
                current_interval = int(trigger_interval.total_seconds())

        if enabled:
            if existing is None or current_interval != interval_seconds:
                if existing is not None:
                    self.scheduler.remove_job(name)
                self._add_interval_job(name, func, interval_seconds)
                if telemetry.last_status == "disabled":
                    telemetry.last_status = "idle"
                    telemetry.detail = None
            if not was_enabled and self.scheduler.running:
                self._schedule_startup_run(name, func)
            return

        if existing is not None:
            self.scheduler.remove_job(name)
        telemetry.last_status = "disabled"
        telemetry.detail = "runtime_disabled"

    def _log_job_action(
        self,
        *,
        job_name: str,
        status: str,
        summary: str,
        subject_id: str | None = None,
        subject_type: str | None = None,
        subject_name: str | None = None,
        metadata: dict | None = None,
        visible: bool = True,
    ) -> None:
        action_metadata = dict(metadata or {})
        telemetry = self.telemetry.get(job_name)
        if telemetry is not None and telemetry.last_trigger:
            action_metadata.setdefault("automation_trigger", telemetry.last_trigger)
        if not visible:
            action_metadata["internal_state"] = True
        AgentActionLogService.append(
            source="automation",
            action_type=job_name,
            status=status,
            summary=summary,
            subject_id=subject_id,
            subject_type=subject_type,
            subject_name=subject_name,
            metadata=action_metadata,
        )

    @staticmethod
    def _is_artifact_question(question: UnresolvedQuestion) -> bool:
        return is_artifact_question_text(question.question_text)

    async def _run_listing_directory(self) -> None:
        telemetry = self.telemetry["listing_directory"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await ListingDirectoryService(session).refresh()
                if result["status"] != "disabled":
                    result["frontier_preparation"] = await ListingDirectoryService(
                        session
                    ).materialize(
                        limit=RuntimeSettingsStore.load().opportunity_discovery.max_subjects_per_run
                    )
                telemetry.last_status = result["status"]
                telemetry.detail = " ".join(
                    f"{k}={v}"
                    for k, v in result.items()
                    if k != "status" and not isinstance(v, dict)
                )
                self._log_job_action(
                    job_name="listing_directory",
                    status=telemetry.last_status,
                    summary="Exchange directory metadata refreshed; this is not a completed company investigation.",
                    metadata=result,
                )
                opportunity = self.telemetry.get("opportunity_discovery")
                if opportunity and opportunity.last_status in {
                    "idle",
                    "waiting_for_config",
                    "deferred",
                }:
                    self.signal_ready_work("universe_directory_changed")
            except Exception as exc:
                await session.rollback()
                self._record_job_failure(
                    job_name="listing_directory",
                    error=exc,
                    summary=str(exc)[:400],
                    detail=str(exc)[:400],
                )

    async def _run_news_intake(self) -> None:
        telemetry = self.telemetry["news_intake"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await NewsIntakeService(session).poll_feeds()
                telemetry.last_status = result["status"]
                telemetry.detail = " ".join(
                    f"{key}={value}" for key, value in result.items() if key != "status"
                )
                if result["feeds_checked"]:
                    self._log_job_action(
                        job_name="news_intake",
                        status=telemetry.last_status,
                        summary="Publisher feeds checked for new headlines.",
                        metadata=result,
                    )
            except Exception as exc:
                await session.rollback()
                self._record_job_failure(
                    job_name="news_intake",
                    error=exc,
                    summary=f"{type(exc).__name__}: {str(exc)[:300]}",
                    detail=f"{type(exc).__name__}: {str(exc)[:300]}",
                )

    async def _run_news_capture(self) -> None:
        telemetry = self.telemetry["news_capture"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await NewsIntakeService(session).capture_pending()
                telemetry.last_status = "idle"
                telemetry.detail = "no_eligible_source_pages"
                if result["articles_selected"]:
                    telemetry.last_status = (
                        "warning" if result["articles_failed"] else "ok"
                    )
                    telemetry.detail = " ".join(
                        f"{key}={value}" for key, value in result.items()
                    )
                    self._log_job_action(
                        job_name="news_capture",
                        status=telemetry.last_status,
                        summary="Queued publisher pages checked for source evidence.",
                        metadata=result,
                    )
            except Exception as exc:
                await session.rollback()
                self._record_job_failure(
                    job_name="news_capture",
                    error=exc,
                    summary=f"{type(exc).__name__}: {str(exc)[:300]}",
                    detail=f"{type(exc).__name__}: {str(exc)[:300]}",
                )

    async def _run_research_loop(self) -> None:
        telemetry = self.telemetry["research_loop"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                question, review_item, subject_context = (
                    await self._select_research_question(session)
                )
                if question is None:
                    telemetry.last_status = "ok"
                    telemetry.detail = "no_due_eligible_questions"
                    return
                if not configured_research_providers(
                    RuntimeSettingsStore.load().research
                ):
                    telemetry.last_status = "waiting_for_config"
                    telemetry.detail = "research_provider_not_configured"
                    QuestionLifecycleService(session).transition(
                        question,
                        status="awaiting_provider",
                        outcome="research_provider_not_configured",
                        next_action="research",
                        delay_hours=24,
                    )
                    await session.commit()
                    return
                self._last_model_attempt_at["research_loop"] = datetime.now(UTC)
                result = await ResearchService(session).run_targeted_question(question)
                telemetry.last_status = result.telemetry_status
                telemetry.detail = (
                    f"question={question.id} evidence={result.evidence_id}"
                    + (
                        ""
                        if result.loop_detail is None
                        else f" subject={result.loop_detail.get('subject_name')} stance={result.loop_detail.get('stance')} shadow={result.loop_detail.get('shadow', {}).get('triggered')}"
                    )
                    if result.evidence_id
                    else f"question={question.id} {result.reason}"
                )
                self._log_job_action(
                    job_name="research_loop",
                    status="ok" if result.started else result.reason,
                    summary=(
                        f"Research loop worked on {subject_context.get('subject_name')}: {question.question_text}"
                        if result.started
                        else f"Research loop could not complete {subject_context.get('subject_name')}: {question.question_text}: {result.reason}"
                    ),
                    subject_id=subject_context.get("subject_id"),
                    subject_type=subject_context.get("subject_type"),
                    subject_name=subject_context.get("subject_name"),
                    metadata={
                        "question_id": str(question.id),
                        "evidence_id": (
                            None
                            if result.evidence_id is None
                            else str(result.evidence_id)
                        ),
                        "review_item_id": (
                            None if review_item is None else str(review_item.id)
                        ),
                        "review_item_type": (
                            None if review_item is None else review_item.item_type
                        ),
                        "priority_score": (
                            None
                            if review_item is None
                            else float(review_item.priority_score or 0.0)
                        ),
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="research_loop",
                    error=exc,
                    summary=f"Research loop failed: {describe_failure(exc)}",
                )

    async def _run_question_resolution(self) -> None:
        telemetry = self.telemetry["question_resolution"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                outcomes = []
                research = ResearchService(session)
                for _ in range(3):
                    question = await self._select_resolution_question(session)
                    retained = question is None
                    if question is None:
                        candidate = await research.next_retained_question_source()
                        if candidate is None:
                            break
                        question, evidence_id = candidate
                    else:
                        evidence_id = question.originating_evidence_id
                    resolved = await research._maybe_resolve_question(
                        question, evidence_id, retained=retained
                    )
                    outcome = (
                        "retained_source_assessed"
                        if retained and not resolved
                        else question.last_material_outcome
                    )
                    outcomes.append(outcome)
                    self._log_job_action(
                        job_name="question_resolution",
                        status=outcome,
                        summary=f"Question assessment: {question.question_text}",
                        metadata={
                            "question_id": str(question.id),
                            "evidence_id": str(evidence_id),
                            "resolved": resolved,
                            "next_action": question.next_action,
                        },
                    )
                telemetry.last_status = "ok"
                telemetry.detail = (
                    ", ".join(outcomes) if outcomes else "no_due_eligible_questions"
                )
            except Exception as exc:
                if retryable_provider_failure(exc) and not isinstance(
                    exc, LLMProviderCooldownError
                ):
                    exc = LLMProviderCooldownError(
                        f"Question assessment can be retried ({type(exc).__name__})."
                    )
                self._record_job_failure(
                    job_name="question_resolution",
                    error=exc,
                    summary=f"Question resolution failed: {describe_failure(exc)}",
                )

    async def _due_question(self, session, *, resolution=False):
        lifecycle = QuestionLifecycleService(session)
        await lifecycle.retire_ineligible()
        await session.commit()
        states = (
            RESOLUTION_QUESTION_STATUSES if resolution else RESEARCH_QUESTION_STATUSES
        )
        candidates = (
            (
                await session.execute(
                    select(UnresolvedQuestion)
                    .join(CoverageMap)
                    .where(
                        UnresolvedQuestion.status.in_(states),
                        lifecycle.research_scope_clause(),
                        lifecycle.due_clause(),
                        UnresolvedQuestion.next_action
                        == ("assess_evidence" if resolution else "research"),
                        *(
                            [UnresolvedQuestion.originating_evidence_id.is_not(None)]
                            if resolution
                            else []
                        ),
                    )
                    .order_by(
                        desc(UnresolvedQuestion.urgency),
                        UnresolvedQuestion.next_review_at.asc().nullsfirst(),
                        UnresolvedQuestion.created_at.asc(),
                    )
                    .limit(50)
                )
            )
            .scalars()
            .all()
        )
        for question in candidates:
            if self._is_artifact_question(
                question
            ) or await self._is_artifact_question_subject(session, question):
                lifecycle.transition(
                    question, status="archived", outcome="internal_artifact"
                )
                await session.commit()
                continue
            return question
        return None

    async def _select_resolution_question(self, session) -> UnresolvedQuestion | None:
        return await self._due_question(session, resolution=True)

    async def _select_research_question(self, session):
        question = await self._due_question(session)
        if question is not None:
            return (
                question,
                None,
                await self._question_subject_context(session, question),
            )
        await ReviewService(session).refresh_queue()
        cutoff = datetime.now(UTC)
        cursor = None
        while True:
            statement = select(ReviewQueueItem).where(
                ReviewQueueItem.review_domain == "investment",
                ReviewQueueItem.status.in_(["pending", "in_review"]),
                ReviewQueueItem.created_at <= cutoff,
            )
            ordering = (
                ReviewQueueItem.priority_score,
                ReviewQueueItem.created_at,
                ReviewQueueItem.id,
            )
            if cursor is not None:
                statement = statement.where(tuple_(*ordering) < cursor)
            review_items = list(
                await session.scalars(
                    statement.order_by(*(column.desc() for column in ordering)).limit(
                        30
                    )
                )
            )
            if not review_items:
                break
            for item in review_items:
                question = await self._question_for_review_item(session, item)
                if question is not None and await self._is_question_in_research_scope(
                    session, question
                ):
                    await session.commit()
                    return (
                        question,
                        item,
                        await self._question_subject_context(session, question),
                    )
            last = review_items[-1]
            cursor = (last.priority_score, last.created_at, last.id)
        await session.commit()
        return (
            None,
            None,
            {"subject_id": None, "subject_type": None, "subject_name": "portfolio"},
        )

    async def _question_for_review_item(
        self, session, item: ReviewQueueItem
    ) -> UnresolvedQuestion | None:
        coverage = await self._coverage_for_review_item(session, item)
        if coverage is None:
            coverage = await self._ensure_coverage_for_review_item(session, item)
        if coverage is None:
            return None

        existing_questions = (
            (
                await session.execute(
                    select(UnresolvedQuestion)
                    .where(
                        UnresolvedQuestion.coverage_map_id == coverage.id,
                        UnresolvedQuestion.superseded_by_id.is_(None),
                    )
                    .order_by(
                        desc(UnresolvedQuestion.urgency),
                        UnresolvedQuestion.created_at.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        for question in existing_questions:
            if self._is_artifact_question(question):
                if question.status not in ACTIVE_QUESTION_STATUSES:
                    continue
                QuestionLifecycleService(session).transition(
                    question, status="archived", outcome="internal_artifact"
                )
                await session.flush()
                await session.commit()
                continue
            if await self._is_artifact_question_subject(session, question):
                if question.status not in ACTIVE_QUESTION_STATUSES:
                    continue
                QuestionLifecycleService(session).transition(
                    question, status="archived", outcome="internal_artifact"
                )
                await session.flush()
                await session.commit()
                continue
            if (
                question.status in RESEARCH_QUESTION_STATUSES
                and question.next_action == "research"
                and (
                    question.next_review_at is None
                    or question.next_review_at <= datetime.now(UTC)
                )
            ):
                return question
        if existing_questions:
            return None

        if item.item_type != "position" or float(item.priority_score or 0.0) < 40.0:
            return None

        question = await QuestionLifecycleService(session).ensure_question(
            coverage,
            {
                "question_text": await self._default_position_research_question(
                    session, item.item_id
                ),
                "urgency": 5 if float(item.priority_score or 0.0) >= 60.0 else 4,
                "mechanism": "portfolio thesis materiality",
                "time_horizon": "current review cycle",
                "decision_relevance": "position review",
            },
            existing_questions,
        )
        return (
            question
            if question and question.status in RESEARCH_QUESTION_STATUSES
            else None
        )

    async def _coverage_for_review_item(
        self, session, item: ReviewQueueItem
    ) -> CoverageMap | None:
        coverage = (
            await session.execute(
                select(CoverageMap)
                .where(
                    CoverageMap.subject_type == item.item_type,
                    CoverageMap.subject_id == item.item_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if coverage is not None or item.item_type != "position":
            return coverage
        position = await session.get(Position, item.item_id)
        if position is None:
            return None
        security = await session.get(Security, position.security_id)
        if security is None:
            return None
        return (
            await session.execute(
                select(CoverageMap)
                .where(
                    CoverageMap.subject_type == "entity",
                    CoverageMap.subject_id == security.entity_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()

    async def _ensure_coverage_for_review_item(
        self, session, item: ReviewQueueItem
    ) -> CoverageMap | None:
        if item.item_type != "position":
            return None
        position = await session.get(Position, item.item_id)
        if position is None:
            return None
        return await CanonicalStateService(session).ensure_coverage_map(
            subject_type="position",
            subject_id=position.id,
            create=lambda: CoverageMap(
                subject_type="position",
                subject_id=position.id,
                evidence_class_coverage_json={},
                overall_coverage_score=0.0,
            ),
        )

    async def _default_position_research_question(self, session, position_id) -> str:
        position = await session.get(Position, position_id)
        if position is None:
            return "What evidence would materially strengthen or falsify the current view on this portfolio holding?"
        security = await session.get(Security, position.security_id)
        entity = (
            None if security is None else await session.get(Entity, security.entity_id)
        )
        ticker = "this holding" if security is None else security.ticker
        name = ticker if entity is None else f"{ticker} ({entity.name})"
        weight = float(position.weight_pct or 0.0)
        context = " ".join(
            [
                ticker,
                getattr(entity, "name", "") or "",
                getattr(entity, "sector", "") or "",
                getattr(entity, "industry", "") or "",
                getattr(entity, "description", "") or "",
            ]
        ).strip()
        metadata_clause = (
            f" Available profile context: {context[:360]}." if context else ""
        )
        focus = (
            "Focus on the concrete mechanism that could change fundamentals, valuation, competitive position, catalysts, "
            "contradictions, sizing risk, or relevant historical analogies."
        )
        size = f" as a {weight:.0f}% portfolio holding" if weight else ""
        return f"What evidence would materially strengthen or falsify the current view on {name}{size}? {focus}{metadata_clause}"

    async def _question_subject_context(
        self, session, question: UnresolvedQuestion
    ) -> dict[str, str | None]:
        coverage = await session.get(CoverageMap, question.coverage_map_id)
        if coverage is None:
            return {
                "subject_id": None,
                "subject_type": None,
                "subject_name": "portfolio",
            }
        return {
            "subject_id": str(coverage.subject_id),
            "subject_type": coverage.subject_type,
            "subject_name": await self._subject_name_for_context(
                session, coverage.subject_type, coverage.subject_id
            ),
        }

    async def _is_artifact_question_subject(
        self, session, question: UnresolvedQuestion
    ) -> bool:
        coverage = await session.get(CoverageMap, question.coverage_map_id)
        if coverage is None:
            return False
        name = await self._subject_name_for_context(
            session, coverage.subject_type, coverage.subject_id
        )
        return is_artifact_subject_name(name)

    async def _is_question_in_research_scope(self, session, question):
        return bool(
            await session.scalar(
                select(UnresolvedQuestion.id)
                .join(CoverageMap)
                .where(
                    UnresolvedQuestion.id == question.id,
                    QuestionLifecycleService.research_scope_clause(),
                )
            )
        )

    async def _subject_name_for_context(
        self, session, subject_type: str, subject_id
    ) -> str:
        if subject_type == "position":
            position = await session.get(Position, subject_id)
            if position is not None:
                security = await session.get(Security, position.security_id)
                if security is not None:
                    entity = await session.get(Entity, security.entity_id)
                    return (
                        security.ticker
                        if entity is None
                        else f"{security.ticker} · {entity.name}"
                    )
        if subject_type == "security":
            security = await session.get(Security, subject_id)
            if security is not None:
                return security.ticker
        if subject_type == "entity":
            entity = await session.get(Entity, subject_id)
            if entity is not None:
                return entity.name
        if subject_type == "theme":
            theme = await session.get(Theme, subject_id)
            if theme is not None:
                return theme.name
        return str(subject_id)

    async def _run_database_backup(self) -> None:
        telemetry = self.telemetry["database_backup"]
        telemetry.last_run_at = datetime.now(UTC)
        try:
            result = await DatabaseBackupService.create_backup_async()
            created_name = (
                Path(result.created_path).name if result.created_path else None
            )
            removed = (
                ", ".join(result.removed_files) if result.removed_files else "none"
            )
            total_mb = result.total_bytes / (1024 * 1024)
            telemetry.last_status = "ok"
            telemetry.detail = (
                f"created={created_name} size_mb={result.created_bytes / (1024 * 1024):.1f} "
                f"removed={removed} total_mb={total_mb:.1f}"
            )
            self._log_job_action(
                job_name="database_backup",
                status="ok",
                summary=f"Database backup completed: {created_name}",
                metadata={
                    "created_path": result.created_path,
                    "created_bytes": result.created_bytes,
                    "removed_files": result.removed_files,
                    "remaining_files": result.remaining_files,
                    "total_bytes": result.total_bytes,
                },
            )
        except Exception as exc:
            self._record_job_failure(
                job_name="database_backup",
                error=exc,
                summary=f"Database backup failed: {describe_failure(exc)}",
            )

    async def _run_review_queue_refresh(self) -> None:
        """Rebuild the Review queue from stored state (no model calls)."""
        telemetry = self.telemetry["review_queue_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                items = await ReviewService(session).refresh_queue()
                telemetry.last_status = "ok"
                telemetry.detail = f"{len(items)} items need review."
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_industry_refresh(self) -> None:
        """Record each listed company's industry and sector from the SEC."""
        telemetry = self.telemetry["industry_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                counts = await SecIndustryService(session).refresh()
                telemetry.last_status = "ok"
                telemetry.detail = (
                    f"Checked {counts['checked']} companies; industry recorded for "
                    f"{counts['filled']}; {counts['no_sec_match']} without an SEC match."
                )
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_integrity_audit(self) -> None:
        telemetry = self.telemetry["integrity_audit"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                service = IntegrityService(session)
                lineage = await service.backfill_lineage_signatures(
                    limit=settings.CORROBORATION_LINEAGE_BACKFILL_BATCH_SIZE,
                )
                graph_repair = await service.restore_investment_object_edges(
                    limit=settings.INTEGRITY_INVESTMENT_EDGE_REPAIR_BATCH_SIZE,
                )
                # Self-heal every pass so neither the graph nor portfolio/canonical
                # state accumulates rot. repair_state is idempotent; it covers
                # classes the graph audit's `ok` flag doesn't track (e.g. stale
                # zero-share holdings, corrupt fallback theses).
                repair = await service.repair_state()
                audit = await service.audit_state()
                telemetry.last_status = "ok" if audit.ok else "warning"
                telemetry.detail = (
                    f"repaired={repair['total_repaired']} "
                    f"investment_edges_restored={graph_repair['edges_created']} "
                    f"lineage_enriched={lineage['enriched']} "
                    f"coverage_duplicates={len(audit.duplicate_coverage_subjects)} "
                    f"conclusion_duplicates={len(audit.duplicate_conclusion_subjects)} "
                    f"edge_duplicates={len(audit.duplicate_edges)} "
                    f"orphan_edges={audit.counts.orphan_edges} "
                    f"source_duplicates={len(audit.duplicate_sources)} "
                    f"unknown_node_types={','.join(audit.unknown_edge_node_types) or 'none'} "
                    f"missing_storage_objects={audit.counts.missing_storage_objects} "
                    f"relationship_availability_gaps={audit.counts.relationship_availability_gaps} "
                    f"profiles={audit.counts.profiles} edges={audit.counts.edges}"
                )
                unresolved_summary = "; ".join(
                    part
                    for part in (
                        (
                            f"{len(audit.duplicate_sources)} duplicate source group(s)"
                            if audit.duplicate_sources
                            else None
                        ),
                        (
                            f"{len(audit.duplicate_coverage_subjects)} duplicate coverage subject(s)"
                            if audit.duplicate_coverage_subjects
                            else None
                        ),
                        (
                            f"{len(audit.duplicate_conclusion_subjects)} duplicate conclusion subject(s)"
                            if audit.duplicate_conclusion_subjects
                            else None
                        ),
                        (
                            f"{len(audit.duplicate_edges)} duplicate edge group(s)"
                            if audit.duplicate_edges
                            else None
                        ),
                        (
                            f"{audit.counts.orphan_edges} orphan edge(s)"
                            if audit.counts.orphan_edges
                            else None
                        ),
                        (
                            "unknown graph node types: "
                            + ", ".join(audit.unknown_edge_node_types)
                            if audit.unknown_edge_node_types
                            else None
                        ),
                        (
                            f"{audit.counts.missing_storage_objects} missing storage object(s)"
                            if audit.counts.missing_storage_objects
                            else None
                        ),
                        (
                            f"{audit.counts.relationship_availability_gaps} relationship availability gap(s)"
                            if audit.counts.relationship_availability_gaps
                            else None
                        ),
                    )
                    if part
                )
                self._log_job_action(
                    job_name="integrity_audit",
                    status="ok" if audit.ok else "warning",
                    summary=(
                        f"Integrity audit needs review after repairing {repair['total_repaired']} issue(s) "
                        f"and restoring {graph_repair['edges_created']} investment edge(s): "
                        f"{unresolved_summary}."
                        if not audit.ok
                        else (
                            f"Integrity self-repair healed {repair['total_repaired']} issue(s); "
                            f"restored {graph_repair['edges_created']} investment edge(s); "
                            f"provenance enriched {lineage['enriched']} item(s); state is now clean."
                            if repair["total_repaired"] or graph_repair["edges_created"]
                            else "Integrity audit passed with no duplicate canonical rows or orphan edges; "
                            f"provenance enriched {lineage['enriched']} item(s)."
                        )
                    ),
                    metadata={
                        **audit.model_dump(mode="json"),
                        "repair": repair,
                        "investment_edge_repair": graph_repair,
                        "lineage_backfill": lineage,
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="integrity_audit",
                    error=exc,
                    summary=f"Integrity audit failed: {describe_failure(exc)}",
                )

    async def _run_entity_hygiene(self) -> None:
        telemetry = self.telemetry["entity_hygiene"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                summary = await EntityHygieneService(session).run()
                telemetry.last_status = "ok"
                telemetry.detail = (
                    f"scanned={summary['scanned']} merged={summary.get('duplicate_merge_count', 0)} "
                    f"deleted={summary['deleted_count']} "
                    f"reclassified={summary.get('reclassified_count', 0)} flagged={summary['flagged_count']}"
                )
                self._log_job_action(
                    job_name="entity_hygiene",
                    status="ok",
                    summary=(
                        f"Entity hygiene merged {summary.get('duplicate_merge_count', 0)} duplicate entity node(s), "
                        f"removed {summary['deleted_count']} orphaned junk node(s), "
                        f"reclassified {summary.get('reclassified_count', 0)} topic node(s), "
                        f"and flagged {summary['flagged_count']} for review."
                    ),
                    metadata={
                        "scanned": summary["scanned"],
                        "duplicate_merge_count": summary.get(
                            "duplicate_merge_count", 0
                        ),
                        "deleted_count": summary["deleted_count"],
                        "reclassified_count": summary.get("reclassified_count", 0),
                        "flagged_count": summary["flagged_count"],
                        "duplicate_merges": summary.get("duplicate_merges", [])[:50],
                        "deleted": summary["deleted"][:50],
                        "reclassified": summary.get("reclassified", [])[:50],
                        "flagged": summary["flagged"][:50],
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="entity_hygiene",
                    error=exc,
                    summary=f"Entity hygiene failed: {describe_failure(exc)}",
                )

    async def _run_theme_hygiene(self) -> None:
        telemetry = self.telemetry["theme_hygiene"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                summary = await ThemeHygieneService(session).run()
                telemetry.last_status = "ok"
                telemetry.detail = (
                    f"scanned={summary['scanned']} deleted={summary['deleted_count']} "
                    f"renamed={summary['renamed_count']} flagged={summary['flagged_count']}"
                )
                self._log_job_action(
                    job_name="theme_hygiene",
                    status="ok",
                    summary=(
                        f"Theme hygiene removed {summary['deleted_count']} placeholder wrapper theme(s) "
                        f"renamed {summary['renamed_count']} substantive wrapper theme(s), and flagged "
                        f"{summary['flagged_count']} artifact-like theme(s) for review."
                    ),
                    metadata={
                        "scanned": summary["scanned"],
                        "deleted_count": summary["deleted_count"],
                        "renamed_count": summary["renamed_count"],
                        "flagged_count": summary["flagged_count"],
                        "deleted": summary["deleted"][:50],
                        "renamed": summary["renamed"][:50],
                        "flagged": summary["flagged"][:50],
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="theme_hygiene",
                    error=exc,
                    summary=f"Theme hygiene failed: {describe_failure(exc)}",
                )

    async def _run_ark_trades_refresh(self) -> None:
        """Record ARK Invest's daily trades from its published holdings."""
        telemetry = self.telemetry["ark_trades_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                counts = await ArkHoldingsService(session).refresh()
                telemetry.last_status = "warning" if counts["stale"] else "ok"
                telemetry.detail = (
                    f"Read {counts['funds']} ARK funds; {counts['trades']} trades "
                    f"recorded; {counts['ideas']} new "
                    f"{'position' if counts['ideas'] == 1 else 'positions'} sent to Ideas."
                    + (
                        " Not updating: " + ", ".join(counts["stale"]) + "."
                        if counts["stale"]
                        else ""
                    )
                    + (
                        " Not counted as trades (share counts changed like a split): "
                        + ", ".join(counts["splits"])
                        + "."
                        if counts["splits"]
                        else ""
                    )
                )
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_insider_filings_refresh(self) -> None:
        """Record insider trades (SEC Form 4) for held and watched companies."""
        telemetry = self.telemetry["insider_filings_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                counts = await InsiderFilingService(session).refresh()
                telemetry.last_status = "ok"
                telemetry.detail = (
                    f"Checked {counts['companies']} companies; "
                    f"{counts['filings']} new filings with "
                    f"{counts['transactions']} trades recorded."
                )
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_market_insider_buying_refresh(self) -> None:
        """Find open-market insider buying across the market and send it to Ideas."""
        telemetry = self.telemetry["market_insider_buying_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                counts = await MarketInsiderBuyingService(
                    session, min_value=settings.MARKET_INSIDER_BUYING_MIN_VALUE
                ).refresh()
                telemetry.last_status = "ok"
                telemetry.detail = (
                    f"Read {counts['filings']} insider filings from "
                    f"{counts['days']} days; {counts['buys']} open-market buys; "
                    f"{counts['companies']} companies sent to Ideas."
                    + (
                        f" {counts['unread']} filings could not be fetched and will be retried."
                        if counts["unread"]
                        else ""
                    )
                    + (
                        f" {counts['given_up']} filings were given up after repeated failures."
                        if counts["given_up"]
                        else ""
                    )
                )
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_business_map_refresh(self) -> None:
        """Map companies' revenue drivers from their latest annual reports."""
        telemetry = self.telemetry["business_map_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                outcomes = await BusinessMapService(session).refresh(
                    limit=settings.BUSINESS_MAP_BATCH_SIZE
                )
                telemetry.last_status = "ok"
                telemetry.detail = (
                    " ".join(
                        f"{key}={value}" for key, value in sorted(outcomes.items())
                    )
                    or "nothing_due"
                )
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_sec_financials_refresh(self) -> None:
        """Read companies' reported financial statements from SEC data."""
        telemetry = self.telemetry["sec_financials_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                outcomes = await SecFinancialsService(session).refresh(
                    limit=settings.SEC_FINANCIALS_BATCH_SIZE
                )
                telemetry.last_status = "ok"
                telemetry.detail = (
                    " ".join(
                        f"{key}={value}" for key, value in sorted(outcomes.items())
                    )
                    or "nothing_due"
                )
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_company_filings_refresh(self) -> None:
        """Read followed companies' own SEC filing lists into intake."""
        telemetry = self.telemetry["company_filings_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                counts = await CompanyFilingIntake(session).refresh()
                telemetry.last_status = "warning" if counts.get("failed") else "ok"
                telemetry.detail = " ".join(
                    f"{key}={value}" for key, value in counts.items()
                )
            except Exception as exc:
                await session.rollback()
                telemetry.last_status = "error"
                telemetry.detail = compact_exception_message(exc)

    async def _run_company_news_refresh(self) -> None:
        """Search recent news about followed companies into intake."""
        telemetry = self.telemetry["company_news_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                counts = await CompanyNewsIntake(session).refresh()
                telemetry.last_status = "warning" if counts.get("failed") else "ok"
                telemetry.detail = " ".join(
                    f"{key}={value}" for key, value in counts.items()
                )
            except Exception as exc:
                await session.rollback()
                self._record_job_failure(
                    job_name="company_news_refresh",
                    error=exc,
                    summary=f"Company news search failed: {describe_failure(exc)}",
                )

    async def _run_media_cleanup(self) -> None:
        telemetry = self.telemetry["media_cleanup"]
        telemetry.last_run_at = datetime.now(UTC)
        try:
            policy = MediaIngestionPolicy.from_settings()
            summary = policy.cleanup_stale_workspaces()
            telemetry.last_status = "ok"
            telemetry.detail = (
                f"scanned={summary['scanned']} deleted={summary['deleted']}"
            )
            self._log_job_action(
                job_name="media_cleanup",
                status="ok",
                summary=(
                    f"Media cleanup scanned {summary['scanned']} temporary media workspace(s) "
                    f"and removed {summary['deleted']} stale item(s)."
                ),
                metadata={
                    "scanned": summary["scanned"],
                    "deleted": summary["deleted"],
                    "temp_retention_hours": policy.temp_retention_hours,
                    "persist_raw_media": policy.persist_raw_media,
                    "max_download_mb": policy.max_download_mb,
                },
            )
        except Exception as exc:
            self._record_job_failure(
                job_name="media_cleanup",
                error=exc,
                summary=f"Media cleanup failed: {describe_failure(exc)}",
            )

    async def _run_youtube_channel_review(self) -> None:
        telemetry = self.telemetry["youtube_channel_review"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await YouTubeService(session).review_tracked_channels()
                telemetry.last_status = self._result_telemetry_status(result)
                telemetry.detail = (
                    f"sources={result.get('sources_reviewed', 0)} "
                    f"observed={result.get('uploads_observed', 0)} "
                    f"ingested={result.get('uploads_ingested', 0)} "
                    f"known={result.get('uploads_already_known', 0)} "
                    f"failed={result.get('uploads_failed', 0)}"
                )
                if result.get("reason"):
                    telemetry.detail += f" reason={result['reason']}"
                self._log_job_action(
                    job_name="youtube_channel_review",
                    status=telemetry.last_status,
                    summary=(
                        "YouTube channel review checked "
                        f"{result.get('sources_reviewed', 0)} tracked source(s), "
                        f"observed {result.get('uploads_observed', 0)} new upload(s), "
                        f"and ingested {result.get('uploads_ingested', 0)} attributable transcript(s)."
                    ),
                    metadata=result,
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="youtube_channel_review",
                    error=exc,
                    summary=f"YouTube channel review failed: {describe_failure(exc)}",
                )

    async def _run_source_claim_assessment(self) -> None:
        telemetry = self.telemetry["source_claim_assessment"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await SourceService(session).assess_due_source_claims(
                    limit=settings.SOURCE_CLAIM_ASSESSMENT_BATCH_SIZE,
                    scan_limit=settings.SOURCE_CLAIM_ASSESSMENT_SCAN_LIMIT,
                    apply=True,
                    min_confidence=settings.SOURCE_CLAIM_ASSESSMENT_MIN_CONFIDENCE,
                    retry_hours=settings.SOURCE_CLAIM_ASSESSMENT_RETRY_HOURS,
                    retry_share=settings.SOURCE_CLAIM_ASSESSMENT_RETRY_SHARE,
                    research_missing_evidence=True,
                    research_limit=settings.SOURCE_CLAIM_ASSESSMENT_RESEARCH_LIMIT,
                )
                telemetry.provider_deferred = result.get("provider_deferred", False)
                failed = result.get("failed", 0)
                telemetry.last_status = (
                    "deferred"
                    if telemetry.provider_deferred
                    else "warning" if failed else "ok"
                )
                telemetry.detail = (
                    f"scanned={result['scanned']} due={result['due']} "
                    f"portfolio_due={result.get('portfolio_relevant_eligible', 0)} "
                    f"portfolio_selected={result.get('selected_portfolio_relevant', 0)} "
                    f"deferred={result.get('deferred', 0)} "
                    f"proposed={result['proposed']} applied={result['applied']} "
                    f"failed={failed} research_started={result.get('research_started', 0)}"
                    + (
                        " · waiting for model capacity"
                        if telemetry.provider_deferred
                        else ""
                    )
                )
                self._log_job_action(
                    job_name="source_claim_assessment",
                    status=telemetry.last_status,
                    summary=(
                        f"Source claim assessment reviewed {result['proposed']} due claim(s) "
                        f"and applied {result['applied']} outcome(s); "
                        f"{failed} failed; "
                        f"deferred {result.get('deferred', 0)} pending retry; "
                        f"started {result.get('research_started', 0)} follow-up research pass(es)."
                        + (
                            " Remaining reviews are waiting for model capacity."
                            if telemetry.provider_deferred
                            else ""
                        )
                    ),
                    metadata={
                        "scanned": result["scanned"],
                        "due": result["due"],
                        "eligible": result.get("eligible", 0),
                        "portfolio_relevant_eligible": result.get(
                            "portfolio_relevant_eligible", 0
                        ),
                        "selected_portfolio_relevant": result.get(
                            "selected_portfolio_relevant", 0
                        ),
                        "deferred": result.get("deferred", 0),
                        "proposed": result["proposed"],
                        "applied": result["applied"],
                        "failed": failed,
                        "research_attempted": result.get("research_attempted", 0),
                        "research_started": result.get("research_started", 0),
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="source_claim_assessment",
                    error=exc,
                    summary=f"Source claim assessment failed: {describe_failure(exc)}",
                )

    async def _run_market_setup_assessment(self) -> None:
        telemetry = self.telemetry["market_setup_assessment"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await MarketSetupSignalService(session).assess_due_signals(
                    limit=settings.MARKET_SETUP_ASSESSMENT_BATCH_SIZE,
                    scan_limit=settings.MARKET_SETUP_ASSESSMENT_SCAN_LIMIT,
                    apply=True,
                    min_confidence=settings.MARKET_SETUP_ASSESSMENT_MIN_CONFIDENCE,
                    grace_hours=settings.MARKET_SETUP_ASSESSMENT_GRACE_HOURS,
                    retry_hours=settings.MARKET_SETUP_ASSESSMENT_RETRY_HOURS,
                    research_missing_evidence=(
                        settings.MARKET_SETUP_ASSESSMENT_RESEARCH_LIMIT > 0
                    ),
                    research_limit=settings.MARKET_SETUP_ASSESSMENT_RESEARCH_LIMIT,
                )
                telemetry.provider_deferred = result.get("provider_deferred", False)
                failed = result.get("failed", 0)
                telemetry.last_status = (
                    "deferred"
                    if telemetry.provider_deferred
                    else "warning" if failed else "ok"
                )
                telemetry.detail = (
                    f"scanned={result['scanned']} due={result['due']} "
                    f"deferred={result.get('deferred', 0)} "
                    f"proposed={result['proposed']} applied={result['applied']} "
                    f"failed={failed} research_started={result.get('research_started', 0)}"
                    + (
                        " · waiting for model capacity"
                        if telemetry.provider_deferred
                        else ""
                    )
                )
                self._log_job_action(
                    job_name="market_setup_assessment",
                    status=telemetry.last_status,
                    summary=(
                        f"Market setup assessment reviewed {result['proposed']} due signal(s) "
                        f"and applied {result['applied']} evidence-backed outcome(s); "
                        f"{failed} failed; "
                        f"started {result.get('research_started', 0)} follow-up research pass(es)."
                        + (
                            " Remaining reviews are waiting for model capacity."
                            if telemetry.provider_deferred
                            else ""
                        )
                    ),
                    metadata={
                        "scanned": result["scanned"],
                        "due": result["due"],
                        "deferred": result.get("deferred", 0),
                        "proposed": result["proposed"],
                        "applied": result["applied"],
                        "failed": failed,
                        "research_attempted": result.get("research_attempted", 0),
                        "research_started": result.get("research_started", 0),
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="market_setup_assessment",
                    error=exc,
                    summary=f"Market setup assessment failed: {describe_failure(exc)}",
                )

    async def _run_fundamental_freshness(self) -> None:
        telemetry = self.telemetry["fundamental_freshness"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await FundamentalMetricService(session).refresh_freshness()
                telemetry.last_status = "ok"
                telemetry.detail = (
                    f"marked_stale={result['marked_stale']} "
                    f"restored_current={result['restored_current']}"
                )
                self._log_job_action(
                    job_name="fundamental_freshness",
                    status="ok",
                    summary=(
                        f"Fundamental freshness marked {result['marked_stale']} metric(s) stale "
                        f"and restored {result['restored_current']} metric(s) to current."
                    ),
                    metadata=result,
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="fundamental_freshness",
                    error=exc,
                    summary=f"Fundamental freshness refresh failed: {describe_failure(exc)}",
                )

    async def _run_investment_object_backfill(self) -> None:
        telemetry = self.telemetry["investment_object_backfill"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        async with async_session_maker() as session:
            try:
                result = await InvestmentObjectBackfillService(session).run(
                    apply=True,
                    scan_limit=settings.INVESTMENT_OBJECT_BACKFILL_SCAN_LIMIT,
                    max_model_calls=settings.INVESTMENT_OBJECT_BACKFILL_BATCH_SIZE,
                    min_confidence=settings.INVESTMENT_OBJECT_BACKFILL_MIN_CONFIDENCE,
                    portfolio_only=True,
                )
                telemetry.last_status = "warning" if result["errors"] else "ok"
                telemetry.detail = (
                    f"model_calls={result['model_calls']} metrics_created={result['metrics_created']} "
                    f"setup_created={result['setup_created']} errors={result['errors']}"
                )
                self._log_job_action(
                    job_name="investment_object_backfill",
                    status=telemetry.last_status,
                    summary=(
                        f"Historical investment-object reindexing created "
                        f"{result['metrics_created']} metric(s) and "
                        f"{result['setup_created']} setup signal(s) from "
                        f"{result['model_calls']} bounded extraction call(s)."
                    ),
                    metadata={
                        key: value for key, value in result.items() if key != "examples"
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="investment_object_backfill",
                    error=exc,
                    summary=f"Historical investment-object reindexing failed: {describe_failure(exc)}",
                )

    async def _run_agent_reflection(self) -> None:
        telemetry = self.telemetry["agent_reflection"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                result = await AgentService(session).run_reflection_cycle()
                if result.get("subject_id"):
                    self._last_model_attempt_at["agent_reflection"] = datetime.now(UTC)
                telemetry.last_status = str(result["status"])
                telemetry.detail = f"{result['detail']}"
                if result.get("subject_id") or result.get("actions"):
                    self._log_job_action(
                        job_name="agent_reflection",
                        status=str(result.get("status") or "ok"),
                        summary=str(
                            result.get("detail") or "Reflection cycle completed."
                        ),
                        subject_id=str(result.get("subject_id") or "") or None,
                        subject_type=str(result.get("subject_type") or "") or None,
                        subject_name=str(result.get("subject_name") or "") or None,
                        metadata={
                            "actions": result.get("actions"),
                            "review_item_id": result.get("review_item_id"),
                            "review_priority": result.get("review_priority"),
                            "reasoning_run_id": result.get("reasoning_run_id"),
                        },
                        visible=bool(result.get("actions")),
                    )
            except Exception as exc:
                self._record_job_failure(
                    job_name="agent_reflection",
                    error=exc,
                    summary=f"Reflection cycle failed: {describe_failure(exc)}",
                )

    async def _run_briefing_refresh(self) -> None:
        from investos.services.briefing import refresh_briefing

        telemetry = self.telemetry["briefing_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                result = await refresh_briefing(session)
                telemetry.last_status = "ok"
                telemetry.detail = ", ".join(f"{k}={v}" for k, v in result.items())
            except Exception as exc:
                self._record_job_failure(
                    job_name="briefing_refresh",
                    error=exc,
                    summary=f"Briefing ranking failed: {describe_failure(exc)}",
                )

    async def _run_relation_review(self) -> None:
        telemetry = self.telemetry["relation_review"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                result = await RelationReviewService(session).review_next_subject()
                telemetry.last_status = str(result.get("status") or "ok")
                telemetry.detail = str(
                    result.get("detail") or "relation_review_complete"
                )
                if result.get("subject_id") or result.get("links_added"):
                    self._log_job_action(
                        job_name="relation_review",
                        status=str(result.get("status") or "ok"),
                        summary=(
                            f"Relation review revisited {result.get('subject_name')} and added {result.get('links_added', 0)} links."
                            if result.get("subject_name")
                            else str(
                                result.get("detail") or "Relation review completed."
                            )
                        ),
                        subject_id=str(result.get("subject_id") or "") or None,
                        subject_type=str(result.get("subject_type") or "") or None,
                        subject_name=str(result.get("subject_name") or "") or None,
                        metadata=result,
                        visible=bool(result.get("links_added")),
                    )
            except Exception as exc:
                self._record_job_failure(
                    job_name="relation_review",
                    error=exc,
                    summary=f"Relation review failed: {describe_failure(exc)}",
                )

    async def _run_market_data_refresh(self) -> None:
        telemetry = self.telemetry["market_data_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                runtime = RuntimeSettingsStore.load()
                if not runtime.market_data.enabled:
                    telemetry.last_status = "disabled"
                    telemetry.detail = "Market data is disabled in settings."
                    return

                result = await MarketDataService(session).refresh_live_prices()
                telemetry.last_status = "ok" if result["detail"] == "ok" else "partial"
                telemetry.detail = (
                    f"updated={result['updated']} detail={result['detail']}"
                )
                self._log_job_action(
                    job_name="market_data_refresh",
                    status=telemetry.last_status,
                    summary=f"Market data refresh updated {result['updated']} prices.",
                    metadata=result,
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="market_data_refresh",
                    error=exc,
                    summary=f"Market data refresh failed: {describe_failure(exc)}",
                )

    async def _run_evidence_processing(self) -> None:
        telemetry = self.telemetry["evidence_processing"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                health = ProviderHealthStore.public_status()
                private_available = model_route_available(role="bulk")
                public_only = not private_available and model_route_available(
                    role="bulk", public=True
                )
                model_available = private_available or public_only
                queue = EvidenceProcessingService(session)
                evidence = await queue.next_due_evidence(
                    model_available=model_available,
                    prefer_recent_publisher=self._recent_publisher_turn,
                    **({"public_only": True} if public_only else {}),
                )
                if not evidence:
                    telemetry.provider_deferred = not model_available
                    telemetry.last_status = (
                        "no_new_evidence" if model_available else "deferred"
                    )
                    telemetry.detail = (
                        "no_pending_evidence"
                        if model_available
                        else f"model_extraction_deferred:{health['state']}; deterministic receipts remain eligible"
                    )
                    return
                loop_detail = await ExtractionWorker(
                    session, background_subject_refresh=True
                ).process_evidence(evidence.id)
                processing = (loop_detail or {}).get("processing") or {}
                processing_status = processing.get("overall_status") or "unknown"
                partial = bool(loop_detail and loop_detail.get("partial"))
                outcome = (
                    "source_text_advanced"
                    if partial
                    else evidence_work_outcome(loop_detail)
                )
                status = {
                    "failed": "error",
                    "rejected": "rejected",
                    "deferred": "deferred",
                    "skipped": "skipped",
                    "no_new_knowledge": "no_new_knowledge",
                    "source_text_advanced": "partial",
                }.get(outcome, "ok")
                repeated_defer = (
                    status == "deferred"
                    and telemetry.last_status == "deferred"
                    and telemetry.detail
                    and f"evidence={evidence.id}" in telemetry.detail
                )
                telemetry.last_status = status
                telemetry.detail = f"evidence={evidence.id} outcome={outcome} processing={processing_status}"
                telemetry.provider_deferred = bool(
                    loop_detail and loop_detail.get("outcome") == "provider_deferred"
                )
                if processing.get("subject_refresh_status") == "pending":
                    self.signal_ready_work("subject_refresh_ready")
                # Coalesced arrival signals only wake one dispatch. Keep working
                # while durable attempts advance and another attempt is eligible.
                state = processing.get("extraction_status")
                if partial or state in {
                    "completed",
                    "not_applicable",
                    "retry_scheduled",
                    "retry_exhausted",
                    "blocked_missing_content",
                }:
                    if model_available:
                        self._recent_publisher_turn = not self._recent_publisher_turn
                    private_available = model_route_available(role="bulk")
                    public_only = not private_available and model_route_available(
                        role="bulk", public=True
                    )
                    model_available = private_available or public_only
                    telemetry.provider_deferred = not model_available
                    if await queue.next_due_evidence(
                        model_available=model_available,
                        **({"public_only": True} if public_only else {}),
                    ):
                        self.signal_ready_work("evidence_backlog")
                if repeated_defer:
                    return
                self._log_job_action(
                    job_name="evidence_processing",
                    status=telemetry.last_status,
                    summary=EVIDENCE_OUTCOME_WORDS.get(
                        outcome, f"Evidence work: {outcome.replace('_', ' ')}."
                    ),
                    metadata={
                        "evidence_id": str(evidence.id),
                        "loop_detail": loop_detail,
                        "outcome": outcome,
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="evidence_processing",
                    error=exc,
                    summary=f"Evidence processing failed: {describe_failure(exc)}",
                )

    async def _run_evidence_subject_refresh(self) -> None:
        name = "evidence_subject_refresh"
        telemetry = self.telemetry[name]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                queue = EvidenceProcessingService(session)
                claim = await queue.claim_subject_refresh()
                if claim is None:
                    telemetry.last_status = "idle"
                    telemetry.detail = "no_due_subject_refresh"
                    return
                result = None
                error = None
                deferred = False
                try:
                    evidence = await session.get(RawEvidence, claim.evidence_id)
                    if evidence is not None:
                        context = claim.context
                        result = await ExtractionWorker(
                            session
                        ).refresh_extracted_subject(
                            evidence,
                            subject_id=UUID(context["subject_id"]),
                            subject_type=context["subject_type"],
                            subject_name=context["subject_name"],
                            persisted_object_count=claim.persisted_object_count,
                            defer_on_provider_failure=True,
                            assess_source=False,
                        )
                except Exception as exc:
                    await session.rollback()
                    error = compact_exception_message(exc)
                    deferred = retryable_provider_failure(exc)
                outcome = await queue.finish_subject_refresh(
                    claim, error=error, provider_deferred=deferred
                )
                telemetry.last_status = {
                    "completed": "ok",
                    "deferred": "deferred",
                    "retry_scheduled": "warning",
                    "retry_exhausted": "error",
                    "lease_lost": "skipped",
                }[outcome]
                telemetry.detail = f"evidence={claim.evidence_id} outcome={outcome}"
                telemetry.provider_deferred = deferred
                self._log_job_action(
                    job_name=name,
                    status=telemetry.last_status,
                    summary="Publisher subject analysis "
                    + outcome.replace("_", " ")
                    + ".",
                    metadata={
                        "evidence_id": str(claim.evidence_id),
                        "outcome": outcome,
                        "reasoning_run_id": (result or {}).get("reasoning_run_id"),
                        "error": error,
                    },
                )
                if not deferred and await queue.has_due_subject_refresh():
                    self.signal_ready_work("subject_refresh_ready")
            except Exception as exc:
                await session.rollback()
                self._record_job_failure(
                    job_name=name,
                    error=exc,
                    summary=f"Publisher subject analysis failed: {describe_failure(exc)}",
                )

    async def _run_risk_refresh(self) -> None:
        telemetry = self.telemetry["risk_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                runtime = RuntimeSettingsStore.load()
                from investos.services.portfolio_risk import PortfolioRiskService

                portfolio_risk = await PortfolioRiskService(session).refresh()
                if not runtime.portfolio.default_benchmark_ticker:
                    telemetry.last_status = "waiting_for_config"
                    telemetry.detail = (
                        "No default benchmark ticker set in portfolio settings."
                    )
                    return

                risk_service = RiskService(session)
                result = await risk_service.refresh_summary()
                attribution = await risk_service.get_performance_attribution(
                    window_days=21
                )
                benchmark = (
                    result.active_benchmark.ticker if result.active_benchmark else "n/a"
                )
                portfolio_status = (
                    portfolio_risk.assessment.result["status"]
                    if portfolio_risk.assessment
                    else "unavailable"
                )
                telemetry.last_status = (
                    "ok" if portfolio_status == "ready" else "partial"
                )
                telemetry.detail = (
                    f"portfolio_risk={portfolio_status} "
                    f"benchmark={benchmark} attribution_return_pct={attribution.return_pct} "
                    f"attribution_coverage_pct={attribution.coverage_pct}"
                )
                self._log_job_action(
                    job_name="risk_refresh",
                    status=telemetry.last_status,
                    summary=f"Risk summary refreshed against {benchmark}.",
                    metadata={
                        "portfolio_risk_assessment_id": (
                            str(portfolio_risk.assessment.id)
                            if portfolio_risk.assessment
                            else None
                        ),
                        "portfolio_risk_status": (
                            portfolio_risk.assessment.result["status"]
                            if portfolio_risk.assessment
                            else "unavailable"
                        ),
                        "benchmark": benchmark,
                        "active_return_pct": attribution.active_return_pct,
                        "attribution_return_pct": attribution.return_pct,
                        "attribution_coverage_pct": attribution.coverage_pct,
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="risk_refresh",
                    error=exc,
                    summary=f"Risk refresh failed: {describe_failure(exc)}",
                )

    async def _run_shadow_refresh(self) -> None:
        telemetry = self.telemetry["shadow_refresh"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                service = ShadowService(session)
                account_events = (
                    await service.apply_portfolio_events_to_shadow_accounts()
                )
                transitioned = await service.refresh_pending_paper_orders()
                marked = await service.refresh_paper_account_marks()
                learning = await service.reconcile_shadow_learning()
                evidence_events = await service.attach_queued_evidence_events()
                experiments = await service.list_experiments()
                queued = service.next_actionable_experiment(
                    experiments, now=datetime.now(UTC)
                )
                if not queued:
                    active_count = sum(
                        ShadowService.normalize_run_status(item.run_status)
                        in {"queued", "running"}
                        for item in experiments
                    )
                    telemetry.last_status = "ok"
                    telemetry.detail = (
                        f"{'no_due_experiments' if active_count else 'no_active_experiments'} "
                        f"active_experiments={active_count} "
                        f"pending_orders_transitioned={transitioned} "
                        f"paper_positions_marked={marked} "
                        f"account_events_applied={account_events['applied']} "
                        f"account_events_recorded={account_events['recorded']} "
                        f"account_event_reconciliation_required={account_events['reconciliation_required']} "
                        f"account_timelines_rebuilt={account_events['timelines_rebuilt']} "
                        f"account_timeline_rebuild_failures={account_events['timeline_rebuild_failures']} "
                        f"shadow_lessons_reconciled={learning['reconciled']} "
                        f"evidence_events_attached={evidence_events['attached']} "
                        f"evidence_events_skipped={evidence_events['skipped']}"
                    )
                    return
                if service.experiment_run_is_active(queued.id):
                    telemetry.last_status = "warning"
                    telemetry.detail = f"already_advancing={queued.id}"
                    return
                before_progress = (
                    (queued.final_portfolio_state_json or {})
                    .get("run_details", {})
                    .get("progress", {})
                )
                before_step = int(before_progress.get("step_count") or 0)
                experiment = await service.run_experiment(queued.id)
                after_progress = (
                    (experiment.final_portfolio_state_json or {})
                    .get("run_details", {})
                    .get("progress", {})
                )
                after_step = int(after_progress.get("step_count") or 0)
                if (
                    ShadowService.normalize_run_status(experiment.run_status)
                    == "running"
                    and after_step == before_step
                ):
                    telemetry.last_status = "ok"
                    telemetry.detail = (
                        f"waiting_for_checkpoint={experiment.id} "
                        f"next_checkpoint_at={after_progress.get('next_checkpoint_at')} "
                        f"step={after_step}/{after_progress.get('target_steps')}"
                    )
                    return
                telemetry.last_status = "ok"
                telemetry.detail = (
                    f"advanced={queued.id} status={experiment.run_status} "
                    f"pending_orders_transitioned={transitioned} paper_positions_marked={marked} "
                    f"account_events_applied={account_events['applied']} "
                    f"account_events_recorded={account_events['recorded']} "
                    f"account_event_reconciliation_required={account_events['reconciliation_required']} "
                    f"account_timelines_rebuilt={account_events['timelines_rebuilt']} "
                    f"account_timeline_rebuild_failures={account_events['timeline_rebuild_failures']} "
                    f"shadow_lessons_reconciled={learning['reconciled']} "
                    f"evidence_events_attached={evidence_events['attached']} "
                    f"evidence_events_skipped={evidence_events['skipped']}"
                )
                self._log_job_action(
                    job_name="shadow_refresh",
                    status="ok",
                    summary=f"Shadow run {experiment.name} advanced to {experiment.run_status}.",
                    metadata={
                        "experiment_id": str(experiment.id),
                        "run_status": experiment.run_status,
                        "account_events": account_events,
                        "shadow_learning": learning,
                        "evidence_events": {
                            **evidence_events,
                            "experiment_ids": [
                                str(item) for item in evidence_events["experiment_ids"]
                            ],
                        },
                    },
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="shadow_refresh",
                    error=exc,
                    summary=f"Shadow refresh failed: {describe_failure(exc)}",
                )

    async def _run_gmail_sync(self) -> None:
        telemetry = self.telemetry["gmail_sync"]
        telemetry.last_run_at = datetime.now(UTC)
        telemetry.last_status = "running"
        telemetry.detail = "Checking scoped mailbox receipts."
        try:
            runtime = RuntimeSettingsStore.load()
            if not runtime.gmail.enabled:
                telemetry.last_status = "disabled"
                telemetry.detail = "Gmail sync is disabled."
                return

            async with async_session_maker() as session:
                from investos.services.mailbox import GmailMailboxService

                service = GmailMailboxService(session)
                result = await service.sync_recent_messages()
                processed_messages = int(
                    result.get("processed_messages") or result.get("processed") or 0
                )
                transactions_created = int(result.get("transactions_created") or 0)
                if result.get("status") == "ok" or str(
                    result.get("detail") or ""
                ).startswith("ok"):
                    telemetry.last_status = "ok"
                    telemetry.detail = f"Processed {processed_messages} messages, {transactions_created} transactions extracted."
                    self._log_job_action(
                        job_name="gmail_sync",
                        status="ok",
                        summary=(
                            f"Gmail sync processed {processed_messages} messages and extracted "
                            f"{transactions_created} transactions."
                        ),
                        metadata=result,
                    )
                elif result.get("status") in {"partial", "busy"}:
                    telemetry.last_status = "warning"
                    telemetry.detail = str(
                        result.get("detail") or "Mailbox import incomplete."
                    )
                    self._log_job_action(
                        job_name="gmail_sync",
                        status="warning",
                        summary=f"Gmail sync incomplete: {telemetry.detail}",
                        metadata=result,
                    )
                else:
                    telemetry.last_status = "error"
                    telemetry.detail = str(result.get("detail", "Unknown error"))
                    self._log_job_action(
                        job_name="gmail_sync",
                        status="error",
                        summary=f"Gmail sync failed: {result.get('detail', 'Unknown error')}",
                    )
                await session.commit()
        except Exception as e:
            self._record_job_failure(
                job_name="gmail_sync",
                error=e,
                summary=f"Gmail sync failed: {e}",
                detail=f"Gmail sync failed: {e}",
            )

    async def _run_brokerage_reconcile(self) -> None:
        telemetry = self.telemetry["brokerage_reconcile"]
        telemetry.last_run_at = datetime.now(UTC)
        runtime = RuntimeSettingsStore.load()
        if not runtime.plaid.enabled or not runtime.plaid.access_token:
            telemetry.last_status = "disabled"
            telemetry.detail = "Plaid brokerage connection is not enabled and linked."
            return
        try:
            snapshot = await asyncio.to_thread(BrokerageService.fetch_holdings_snapshot)
            async with async_session_maker() as session:
                from investos.services.portfolio import PortfolioService

                result = await PortfolioService(session).reconcile_positions(
                    snapshot["holdings"],
                    broker_cash=snapshot.get("cash"),
                    create_review_items=True,
                )
            telemetry.last_status = "ok"
            telemetry.detail = (
                f"holdings={len(snapshot['holdings'])} differences={len(result['differences'])} "
                f"reviews={result['review_items_created']}"
            )
            self._log_job_action(
                job_name="brokerage_reconcile",
                status="ok",
                summary=(
                    f"Brokerage reconciliation checked {len(snapshot['holdings'])} holding(s) "
                    f"and found {len(result['differences'])} position difference(s)."
                ),
                metadata={
                    "holding_count": len(snapshot["holdings"]),
                    "difference_count": len(result["differences"]),
                    "review_items_created": result["review_items_created"],
                    "ignored_count": len(snapshot.get("ignored") or []),
                },
            )
        except Exception as exc:
            self._record_job_failure(
                job_name="brokerage_reconcile",
                error=exc,
                summary=f"Brokerage reconciliation failed: {describe_failure(exc)}",
            )

    async def _run_strategist_cycle(self) -> None:
        telemetry = self.telemetry["strategist_cycle"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                result = await AgentService(session).run_strategic_planning_cycle()
                telemetry.last_status = self._result_telemetry_status(result)
                telemetry.provider_deferred = telemetry.last_status == "deferred"
                telemetry.detail = str(result["detail"])
                if result.get("detail") not in {
                    "no_material_planning_signal",
                    "unchanged_operating_state",
                }:
                    self._log_job_action(
                        job_name="strategist_cycle",
                        status=str(result.get("status") or "ok"),
                        summary=str(
                            result.get("detail") or "Strategist cycle completed."
                        ),
                        metadata={
                            "decision_fingerprint": result.get("decision_fingerprint"),
                            "actions_taken": result.get("actions_taken", 0),
                        },
                        visible=bool(result.get("actions_taken")),
                    )
            except Exception as exc:
                self._record_job_failure(
                    job_name="strategist_cycle",
                    error=exc,
                    summary=f"Strategist cycle failed: {describe_failure(exc)}",
                )

    async def _run_pattern_discovery(self) -> None:
        telemetry = self.telemetry["pattern_discovery"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                result = await PatternDiscoveryService(session).discover(apply=True)
                telemetry.last_status = self._result_telemetry_status(result)
                telemetry.detail = str(
                    result.get("detail") or "pattern_discovery_complete"
                )
                if result.get("created"):
                    self._log_job_action(
                        job_name="pattern_discovery",
                        status=str(result.get("status") or "ok"),
                        summary=(
                            "Pattern discovery created a provisional hypothesis across "
                            f"{', '.join(result.get('affected_tickers') or [])}."
                        ),
                        metadata=result,
                    )
            except Exception as exc:
                self._record_job_failure(
                    job_name="pattern_discovery",
                    error=exc,
                    summary=f"Pattern discovery failed: {describe_failure(exc)}",
                )

    async def _run_shadow_discovery(self) -> None:
        telemetry = self.telemetry["shadow_discovery"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                service = ShadowService(session)
                count = await service.discover_and_queue_experiments()
                telemetry.last_status = "ok"
                telemetry.detail = f"discovered_count={count}"
                if count:
                    self._log_job_action(
                        job_name="shadow_discovery",
                        status="ok",
                        summary=f"Shadow discovery queued {count} new experiments.",
                        metadata={"discovered_count": count},
                    )
            except Exception as exc:
                self._record_job_failure(
                    job_name="shadow_discovery",
                    error=exc,
                    summary=f"Shadow discovery failed: {describe_failure(exc)}",
                )

    async def _run_opportunity_discovery(self, *, resume_run_id=None) -> None:
        resume_run_id = resume_run_id or self._discovery_resume_run_id
        telemetry = self.telemetry["opportunity_discovery"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                result = await OpportunityDiscoveryService(session).run_discovery(
                    resume_run_id=resume_run_id
                )
                if result.get("status") in {"busy", "deferred"} and result.get("id"):
                    self._discovery_resume_run_id = result["id"]
                elif result.get("status") not in {"running", "busy", "deferred"}:
                    self._discovery_resume_run_id = None
                telemetry.last_status = self._result_telemetry_status(result)
                telemetry.detail = str(
                    result.get("detail") or "opportunity_discovery_complete"
                )
                if result.get("status") == "busy" and result.get("retry_at"):
                    run_id = result["id"]

                    async def resume_pending_run():
                        if (
                            not self.enabled
                            or not RuntimeSettingsStore.load().opportunity_discovery.enabled
                        ):
                            return
                        await self._dispatch_job(
                            "opportunity_discovery",
                            lambda: self._run_opportunity_discovery(
                                resume_run_id=run_id
                            ),
                            trigger="lease_resume",
                        )

                    self.scheduler.add_job(
                        resume_pending_run,
                        "date",
                        run_date=max(
                            datetime.now(UTC) + timedelta(seconds=1), result["retry_at"]
                        ),
                        id="opportunity_discovery_lease_resume",
                        replace_existing=True,
                    )
                self._log_job_action(
                    job_name="opportunity_discovery",
                    status=str(result.get("status") or "ok"),
                    summary=(
                        "Discovery lease is occupied; the same unfinished run will resume after lease expiry."
                        if result.get("status") == "busy"
                        else (
                            "Requested discovery run is no longer pending; no new scan started."
                            if result.get("status") == "skipped"
                            else "Opportunity discovery inspected "
                            f"{result.get('inspected_count', 0)} of "
                            f"{result.get('universe_size', 0)} configured subjects."
                        )
                    ),
                    metadata=result,
                )
            except Exception as exc:
                self._record_job_failure(
                    job_name="opportunity_discovery",
                    error=exc,
                    summary=f"Opportunity discovery failed: {describe_failure(exc)}",
                )

    async def _run_watcher_loop(self) -> None:
        telemetry = self.telemetry["watcher_loop"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                from investos.services.watcher import WatcherService

                service = WatcherService(session)
                dedupe = await service.deduplicate_active_watchers()
                count = await service.evaluate_watchers()
                telemetry.last_status = "ok"
                telemetry.detail = f"deduplicated={dedupe['deduplicated_count']} triggered_count={count}"
                if count > 0 or dedupe["deduplicated_count"] > 0:
                    self._log_job_action(
                        job_name="watcher_loop",
                        status="ok",
                        summary=(
                            f"Watcher loop deduplicated {dedupe['deduplicated_count']} active watch(es) "
                            f"and triggered {count} active catalyst(s)."
                        ),
                        metadata={
                            "deduplicated_count": dedupe["deduplicated_count"],
                            "duplicate_group_count": dedupe["duplicate_group_count"],
                            "triggered_count": count,
                            "duplicate_groups": dedupe["duplicate_groups"][:50],
                        },
                    )
            except Exception as exc:
                self._record_job_failure(
                    job_name="watcher_loop",
                    error=exc,
                    summary=f"Watcher loop failed: {describe_failure(exc)}",
                )

    async def _run_owner_notifications(self) -> None:
        telemetry = self.telemetry["owner_notifications"]
        telemetry.last_run_at = datetime.now(UTC)
        async with async_session_maker() as session:
            try:
                result = await PushNotificationService(session).dispatch_pending()
                telemetry.last_status = "ok"
                telemetry.detail = " ".join(
                    f"{key}={value}" for key, value in result.items()
                )
                if result["selected"]:
                    stopped = result["failed"] + result["configuration_failed"]
                    self._log_job_action(
                        job_name="owner_notifications",
                        status="ok" if not stopped else "warning",
                        summary=(
                            f"Owner notifications sent {result['sent']} alert(s), "
                            f"scheduled {result['retrying']} retry/retries, retired "
                            f"{result['retired']} subscription(s), and stopped "
                            f"{result['failed']} exhausted and "
                            f"{result['configuration_failed']} misconfigured "
                            "delivery/deliveries."
                        ),
                        metadata=result,
                    )
            except Exception as exc:
                self._record_job_failure(
                    job_name="owner_notifications",
                    error=exc,
                    summary=f"Owner notification delivery failed: {describe_failure(exc)}",
                )
