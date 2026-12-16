from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from sqlalchemy import String, and_, cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings
from investos.core.dates import parse_publication_datetime
from investos.core.jsonl_log import newest_first
from investos.core.llm import call_llm_json, compact_exception_message, produced_by
from investos.core.research_providers import (
    MAX_NEWS_WINDOW_HOURS,
    RESEARCH_PROVIDER_CAPABILITIES,
    ProviderSearchResponse,
    configured_research_providers,
    search_research_provider,
    usable_search_connections,
)
from investos.core.tls import shared_ssl_context
from investos.core.url_security import UnsafeUrlError, UrlFetchNetworkError
from investos.models.coverage import (
    CoverageMap,
    QuestionHistory,
    Resolution,
    UnresolvedQuestion,
)
from investos.models.entity import Entity, Security
from investos.models.evidence import (
    EvidenceProcessingState,
    RawEvidence,
    ResearchDiscoveryObservation,
    SourceItem,
)
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.models.portfolio import Position
from investos.models.theme import Theme
from investos.schemas.evidence import RawEvidenceCreate
from investos.services.agent_action_log import AgentActionLogService
from investos.services.artifact_hygiene import (
    is_artifact_research_query,
    is_artifact_subject_name,
    strip_research_wrappers,
)
from investos.services.evidence_processing import EvidenceProcessingService
from investos.services.ingestion import IngestionService, SourceContentUnavailable
from investos.services.question_lifecycle import (
    MAX_EXTRACTION_WAIT_DAYS,
    MAX_RESEARCH_ATTEMPTS,
    RESEARCH_QUESTION_STATUSES,
    RETRY_HOURS,
    QuestionLifecycleService,
)
from investos.services.runtime_settings import RuntimeSettingsStore
from investos.services.source_learning import SourceLearningService
from investos.services.source_passages import bind_source_passage, text_digest
from investos.services.work_outcomes import (
    evidence_work_outcome,
    group_research_operations,
)
from investos.workers.extraction import ExtractionWorker

QUESTION_RESOLUTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "answered": {"type": "boolean"},
        "outcome": {
            "type": "string",
            "enum": [
                "answered",
                "partial_answer",
                "irrelevant",
                "insufficient_evidence",
            ],
        },
        "summary": {"type": "string"},
        "remaining_uncertainty": {"type": ["string", "null"]},
        "supporting_quote": {"type": ["string", "null"]},
    },
    "required": [
        "answered",
        "outcome",
        "summary",
        "remaining_uncertainty",
        "supporting_quote",
    ],
}

SEARCH_BLOCKED_REASONS = frozenset(
    {
        "research_provider_not_configured",
        "research_provider_budget_exhausted",
        "provider_error",
        "research_failed",
        "research_provider_limit_exceeded",
        "rate_limited",
        "auth_error",
        "timeout",
        "unavailable",
    }
)

# Why a research request did not start when search itself was available, in
# the words a person reads in a job's sentence.
NOT_STARTED_WORDS = {
    "duplicate_recent_research": "it was already researched in the last 12 hours",
    "research_artifact_query_blocked": "it asked about Prophet's own notes",
    "empty_research_query": "its search was empty",
    "research_budget_exhausted": "today's research budget is used up",
}


def not_started_words(reason: str | None) -> str:
    code = str(reason or "")
    return NOT_STARTED_WORDS.get(code, code.replace("_", " ") or "it did not start")


@dataclass
class ResearchRunResult:
    started: bool
    reason: str
    evidence_id: UUID | None = None
    processed: bool = False
    loop_detail: dict[str, Any] | None = None
    query: str | None = None
    title: str | None = None

    @property
    def telemetry_status(self) -> str:
        """Translate the structured research outcome into operator severity."""
        if self.evidence_id is not None:
            return (
                "warning"
                if self.loop_detail
                and evidence_work_outcome(self.loop_detail)
                in {"deferred", "failed", "rejected"}
                else "ok"
            )
        if self.started:
            return "no_new_evidence"
        if self.reason == "research_provider_not_configured":
            return "waiting_for_config"
        if self.reason in {
            "duplicate_recent_research",
            "research_artifact_query_blocked",
        }:
            return "skipped"
        if self.reason in {"no_result", "no_usable_source_content", "empty_result"}:
            return "no_new_evidence"
        return "warning"


@dataclass
class ResearchSearchResult:
    searched: bool
    reason: str
    query: str
    results: list[dict[str, Any]] = field(default_factory=list)
    request_id: str | None = None
    provider: str | None = None
    provider_attempts: list[dict[str, Any]] = field(default_factory=list)
    variants_tried: list[str] = field(default_factory=list)
    observation_ids_by_url: dict[str, UUID] = field(default_factory=dict)


DISCOVERY_OBSERVATION_LIMIT = 20
DISCOVERY_SNIPPET_LIMIT = 4000


class ResearchService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.ingestion = IngestionService(session)
        self.source_learning = SourceLearningService(session)

    @staticmethod
    def _log_research_action(
        *,
        status: str,
        summary: str,
        query: str,
        title: str,
        metadata_json: dict | None = None,
    ) -> None:
        metadata = dict(metadata_json or {})
        metadata.update(
            {
                "query": query,
                "title": title,
            }
        )
        session_id = metadata.get("session_id")
        AgentActionLogService.append(
            source="research",
            action_type="external_research",
            status=status,
            summary=summary,
            subject_id=metadata.get("subject_id"),
            subject_type=metadata.get("subject_type"),
            subject_name=metadata.get("subject_name"),
            session_id=str(session_id) if session_id else None,
            metadata=metadata,
        )

    @staticmethod
    def _usage_log_path() -> Path:
        path = Path(settings.STORAGE_DIR) / "_system" / "research_requests.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    async def _record_discovery_results(
        self,
        *,
        provider: str,
        request_id: str | None,
        input_query: str,
        effective_query: str,
        title: str,
        results: list[dict[str, Any]],
        metadata: dict[str, Any],
    ) -> dict[str, UUID]:
        if self.session is None:
            return {}
        observation_ids: dict[str, UUID] = {}
        seen_urls: set[str] = set()
        for rank, result in enumerate(results[:DISCOVERY_OBSERVATION_LIMIT], start=1):
            url = str(result.get("url") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            content = " ".join(str(result.get("content") or "").split()).strip()
            observation = ResearchDiscoveryObservation(
                provider=provider,
                request_id=request_id,
                query=input_query,
                effective_query=effective_query,
                search_title=title,
                result_rank=rank,
                result_title=str(result.get("title") or url).strip(),
                url=url,
                snippet=content[:DISCOVERY_SNIPPET_LIMIT] or None,
                content_kind=str(result.get("content_kind") or "snippet"),
                outcome="observed",
                subject_type=(
                    str(metadata.get("subject_type"))
                    if metadata.get("subject_type")
                    else None
                ),
                subject_id=(
                    str(metadata.get("subject_id"))
                    if metadata.get("subject_id")
                    else None
                ),
                subject_name=(
                    str(metadata.get("subject_name"))
                    if metadata.get("subject_name")
                    else None
                ),
                metadata_json={
                    "score": result.get("score"),
                    "published_date": result.get("published_date"),
                    "engines": result.get("engines") or [],
                    "news_window_hours": metadata.get("news_window_hours"),
                    "operation_id": metadata.get("operation_id"),
                },
            )
            self.session.add(observation)
            await self.session.flush()
            observation_ids[url] = observation.id
        return observation_ids

    async def _update_discovery_outcome(
        self,
        observation_id: UUID | None,
        *,
        outcome: str,
        evidence_id: UUID | None = None,
        error: str | None = None,
    ) -> None:
        if self.session is None or observation_id is None:
            return
        await self.session.execute(
            update(ResearchDiscoveryObservation)
            .where(ResearchDiscoveryObservation.id == observation_id)
            .values(outcome=outcome, evidence_id=evidence_id, error=error)
        )

    @staticmethod
    def _legacy_usage_log_path() -> Path:
        return Path(settings.STORAGE_DIR) / "_system" / "tavily_requests.jsonl"

    @classmethod
    def _append_usage_log(cls, entry: dict[str, Any]) -> None:
        entry = {
            **entry,
            "phase": entry.get("phase")
            or ("ingest" if entry.get("evidence_id") else "discovery"),
        }
        try:
            path = cls._usage_log_path()
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, ensure_ascii=True, default=str) + "\n")
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning(
                "Research usage log write failed: %s%s",
                type(exc).__name__,
                f": {str(exc)}" if str(exc).strip() else "",
            )
            # Research should not fail just because local diagnostics logging failed.
            return

    @classmethod
    def _requests_newest_first(cls):
        """Every request, newest first: the current log, then the older Tavily
        log it replaced. Both are append-only, so file order is time order."""
        for path in (cls._usage_log_path(), cls._legacy_usage_log_path()):
            yield from newest_first(path)

    @classmethod
    def recent_request_log(cls, limit: int = 40) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for entry in cls._requests_newest_first():
            if len(entries) >= limit:
                break
            entries.append(entry)
        return entries

    @classmethod
    def _tavily_credits_used_this_month(cls, connection: str = "tavily") -> int:
        """Credits one Tavily connection used this month; each key has its own."""
        month_prefix = datetime.now(timezone.utc).strftime("%Y-%m")
        used = 0
        for entry in cls._requests_newest_first():
            timestamp = str(entry.get("timestamp") or "")
            if timestamp and timestamp[:7] < month_prefix:
                break
            if (
                entry.get("provider") == "tavily"
                and (entry.get("connection") or "tavily") == connection
                and timestamp.startswith(month_prefix)
            ):
                used += int(entry.get("estimated_credits") or 0)
        return used

    @classmethod
    async def current_usage_snapshot(cls) -> dict[str, Any]:
        research = RuntimeSettingsStore.load().research
        recent_requests = group_research_operations(cls.recent_request_log(limit=200))[
            :40
        ]
        configured = configured_research_providers(research)
        provider_label = " then ".join(
            c.label for c in usable_search_connections(research)
        )
        if not configured:
            return {
                "provider": "none",
                "ready": False,
                "status_message": "Configure a SearXNG endpoint or Tavily API key.",
                "key": None,
                "account": None,
                "recent_requests": recent_requests,
            }

        if not research.api_key:
            return {
                "provider": provider_label,
                "ready": True,
                "status_message": "SearXNG is configured; no metered fallback is enabled.",
                "key": None,
                "account": None,
                "recent_requests": recent_requests,
            }

        async with httpx.AsyncClient(
            verify=shared_ssl_context(), timeout=10.0, trust_env=False
        ) as client:
            try:
                response = await client.get(
                    "https://api.tavily.com/usage",
                    headers={"Authorization": f"Bearer {research.api_key}"},
                )
                if response.status_code == 429:
                    return {
                        "provider": provider_label,
                        "ready": True,
                        "status_message": "Tavily is configured, but the usage endpoint is temporarily rate-limited.",
                        "key": None,
                        "account": None,
                        "recent_requests": recent_requests,
                    }
                response.raise_for_status()
                data = response.json()
                return {
                    "provider": provider_label,
                    "ready": True,
                    "status_message": "Tavily usage loaded.",
                    "key": data.get("key"),
                    "account": data.get("account"),
                    "recent_requests": recent_requests,
                }
            except Exception as exc:
                free_provider_ready = "searxng" in configured
                return {
                    "provider": provider_label,
                    "ready": free_provider_ready,
                    "status_message": f"Unable to load Tavily usage: {exc}",
                    "key": None,
                    "account": None,
                    "recent_requests": recent_requests,
                }

    @staticmethod
    def _compact_spaces(value: str | None) -> str:
        return " ".join((value or "").split()).strip()

    @classmethod
    def _comparison_key(cls, value: str | None) -> str:
        compact = cls._compact_spaces(value).lower()
        compact = re.sub(r"[^a-z0-9]+", " ", compact)
        return " ".join(compact.split())

    @classmethod
    def _strip_research_wrappers(cls, value: str | None) -> str:
        return strip_research_wrappers(value)

    @classmethod
    def _is_artifact_subject_name(cls, value: str | None) -> bool:
        return is_artifact_subject_name(value)

    @classmethod
    def _is_artifact_research_query(cls, value: str | None) -> bool:
        return is_artifact_research_query(value)

    @classmethod
    def _clean_research_title(
        cls,
        *,
        title: str,
        query: str,
        metadata_json: dict | None = None,
    ) -> str:
        compact = cls._compact_spaces(title)
        subject_name = cls._compact_spaces((metadata_json or {}).get("subject_name"))
        if subject_name and cls._is_artifact_subject_name(compact):
            return f"Research on {subject_name}: {cls._title_fragment(query)}"
        for _ in range(4):
            cleaned = re.sub(
                r"(?i)^\s*research on\s+research on\s+", "Research on ", compact
            ).strip()
            cleaned = re.sub(
                r"(?i)^\s*research on\s*:\s*research on\s+", "Research on ", cleaned
            ).strip()
            if cleaned == compact:
                break
            compact = cleaned
        return compact or cls._title_fragment(query)

    @staticmethod
    def _title_fragment(value: str | None, *, max_chars: int = 110) -> str:
        compact = " ".join((value or "").split()).strip(" .:")
        if not compact:
            return "external research"
        if len(compact) > max_chars:
            return compact[: max_chars - 3].rstrip() + "..."
        return compact

    @staticmethod
    def _normalize_search_query(query: str) -> str:
        compact = " ".join((query or "").split()).strip()
        if not compact:
            return compact
        compact = strip_research_wrappers(compact)
        compact = re.sub(
            r"(?i)^(what do you think about|can you analyze|please analyze|can you research|please research)\s+",
            "",
            compact,
        ).strip()
        compact = re.sub(
            r"(?i)^(i plan on|i am|i'm|i think|i believe|what about|how about|thoughts on)\s+",
            "",
            compact,
        ).strip()
        compact = re.sub(r"(?i)\bwhat do you think\??$", "", compact).strip(" .?")
        compact = compact.replace("?", " ").replace(":", " ")
        compact = " ".join(compact.split())
        # Truncate to avoid HTTP 432 (Request Header Fields Too Large)
        if len(compact) > 240:
            compact = compact[:237] + "..."
        return compact or query

    @staticmethod
    def _search_subject(metadata: dict | None) -> str | None:
        """Return the named company or theme without display-only suffixes."""
        from investos.services.entity_hygiene import EntityHygieneService

        metadata = metadata or {}
        if str(metadata.get("subject_type") or "") == "portfolio":
            return None
        name = " ".join(str(metadata.get("subject_name") or "").split())
        if not name:
            # Callers that know only the ticker (market-setup follow-ups,
            # autonomous discovery) still name the subject (2026-12-06: 739 of
            # 1,608 queries in three days went out with no subject at all).
            name = " ".join(
                str(
                    metadata.get("ticker") or metadata.get("target_ticker") or ""
                ).split()
            )
        if not name or name.casefold() == "portfolio":
            return None
        name = name.split(" · ")[-1]
        words = name.replace(",", " ").split()
        while (
            len(words) > 1
            and words[-1].strip(".").casefold() in EntityHygieneService._LEGAL_SUFFIXES
        ):
            words.pop()
        return " ".join(words) or None

    @classmethod
    def _search_query_variants(
        cls, query: str, subject: str | None = None
    ) -> list[str]:
        normalized = cls._normalize_search_query(query)
        variants: list[str] = []
        if normalized:
            variants.append(normalized)

        tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9+./-]*", normalized)
        stopwords = {
            "a",
            "an",
            "and",
            "are",
            "as",
            "at",
            "be",
            "because",
            "by",
            "for",
            "from",
            "how",
            "i",
            "if",
            "in",
            "into",
            "is",
            "it",
            "its",
            "of",
            "on",
            "or",
            "over",
            "should",
            "that",
            "the",
            "their",
            "they",
            "this",
            "to",
            "what",
            "when",
            "where",
            "which",
            "who",
            "why",
            "with",
            "would",
            "you",
            "your",
            # Question filler that search engines read as the topic.
            "specific",
            "specifically",
            "exact",
            "exactly",
            "current",
            "currently",
            "will",
            "was",
            "were",
            "has",
            "have",
            "had",
            "been",
            "being",
            "do",
            "does",
            "did",
            "any",
            "there",
            "such",
            "etc",
            "including",
        }
        keyword_tokens: list[str] = []
        for token in tokens:
            lowered = token.lower()
            if lowered in stopwords:
                continue
            if len(lowered) <= 2 and not token.isupper():
                continue
            keyword_tokens.append(token)
        keyword_variant = " ".join(keyword_tokens[:12]).strip()
        if keyword_variant and keyword_variant not in variants:
            variants.append(keyword_variant)

        if len(keyword_tokens) >= 3:
            phrase_variant = " ".join(keyword_tokens[:6]).strip()
            quoted_variant = f'"{phrase_variant}"'
            if quoted_variant.lower() not in {item.lower() for item in variants}:
                variants.append(quoted_variant)

        if len(keyword_tokens) >= 2:
            concise_variant = " ".join(keyword_tokens[:4]).strip()
            if concise_variant and concise_variant.lower() not in {
                item.lower() for item in variants
            }:
                variants.append(concise_variant)

        deduped: list[str] = []
        seen: set[str] = set()
        subject_words = " ".join(re.findall(r"[^\W_]+", (subject or "").casefold()))
        for item in variants:
            if subject_words:
                variant_words = " ".join(re.findall(r"[^\W_]+", item.casefold()))
                if f" {subject_words} " not in f" {variant_words} ":
                    item = cls._normalize_search_query(f"{subject} {item}")
            key = item.casefold()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped[:4]

    async def run_targeted_question(
        self, question: UnresolvedQuestion
    ) -> ResearchRunResult:
        lifecycle = QuestionLifecycleService(self.session)
        if (
            int(getattr(question, "research_attempt_count", 0) or 0)
            >= MAX_RESEARCH_ATTEMPTS
        ):
            lifecycle.retry_research(question, "research_budget_exhausted")
            await self.session.commit()
            return ResearchRunResult(started=False, reason="research_budget_exhausted")
        metadata = await self._question_metadata(question)
        subject_name = metadata.get("subject_name")
        if self._is_artifact_research_query(
            question.question_text
        ) or self._is_artifact_subject_name(subject_name):
            title_fragment = self._title_fragment(question.question_text)
            title = f"Research skipped: {title_fragment}"
            normalized_query = self._normalize_search_query(question.question_text)
            lifecycle.transition(
                question, status="archived", outcome="internal_artifact"
            )
            await self.session.commit()
            self._log_research_action(
                status="research_artifact_query_blocked",
                summary=f"Research loop skipped an internal artifact question: {title_fragment}",
                query=normalized_query,
                title=title,
                metadata_json={
                    "trigger": "research_loop",
                    "question_id": str(question.id),
                    **metadata,
                },
            )
            return ResearchRunResult(
                started=False,
                reason="research_artifact_query_blocked",
                query=normalized_query,
                title=title,
            )
        title = (
            f"Research on {subject_name}: {question.question_text}"
            if subject_name
            else f"Research on: {question.question_text}"
        )
        result = await self._search_and_ingest(
            query=self._normalize_search_query(question.question_text),
            title=title,
            search_depth="advanced" if question.urgency > 3 else "basic",
            metadata_json={
                "content_type": "text/plain",
                "trigger": "research_loop",
                "question_id": str(question.id),
                "research_question": question.question_text,
                **metadata,
            },
            process_after_ingest=True,
        )
        await self.session.refresh(question, with_for_update=True)
        if question.next_action != "research":
            # A source assessment or owner decision advanced the question during search.
            await self.session.commit()
            return result
        if result.evidence_id is not None:
            question.research_attempt_count = (
                int(getattr(question, "research_attempt_count", 0) or 0) + 1
            )
            question.originating_evidence_id = result.evidence_id
            lifecycle.transition(
                question,
                status="awaiting_resolution",
                outcome=(
                    "source_fetched" if result.started else "existing_source_reused"
                ),
                next_action="assess_evidence",
                evidence_id=str(result.evidence_id),
            )
            await self.session.commit()
            await self._maybe_resolve_question(question, result.evidence_id)
        elif result.reason == "research_artifact_query_blocked":
            lifecycle.transition(
                question, status="archived", outcome="internal_artifact"
            )
            await self.session.commit()
        else:
            if result.reason in SEARCH_BLOCKED_REASONS:
                lifecycle.transition(
                    question,
                    status="awaiting_provider",
                    outcome=result.reason,
                    next_action="research",
                    delay_hours=RETRY_HOURS,
                )
            else:
                question.research_attempt_count = (
                    int(getattr(question, "research_attempt_count", 0) or 0) + 1
                )
                lifecycle.retry_research(question, result.reason)
            await self.session.commit()
        return result

    async def next_retained_question_source(
        self,
    ) -> tuple[UnresolvedQuestion, UUID] | None:
        assessed = (
            select(QuestionHistory.id)
            .where(
                QuestionHistory.question_id == UnresolvedQuestion.id,
                QuestionHistory.detail_json["evidence_id"].astext
                == cast(RawEvidence.id, String),
            )
            .correlate(UnresolvedQuestion, RawEvidence)
            .exists()
        )
        # Overlap informs ordering. Candidates with different phrasing stay eligible.
        terms = cast(
            func.plainto_tsquery("english", UnresolvedQuestion.question_text), String
        )
        query = func.to_tsquery(
            "simple", func.nullif(func.replace(terms, " & ", " | "), "")
        )
        relevance = func.ts_rank(
            func.to_tsvector(
                "english", func.concat_ws(" ", RawEvidence.title, SourceItem.summary)
            ),
            query,
        ).label("question_relevance")
        candidate = (
            await self.session.execute(
                select(
                    UnresolvedQuestion.id,
                    RawEvidence.id,
                    UnresolvedQuestion.urgency,
                    relevance,
                    RawEvidence.created_at,
                )
                .select_from(UnresolvedQuestion)
                .join(CoverageMap)
                .join(
                    KnowledgeMutation,
                    and_(
                        KnowledgeMutation.subject_type == CoverageMap.subject_type,
                        KnowledgeMutation.subject_id == CoverageMap.subject_id,
                    ),
                )
                .join(SourceItem, SourceItem.id == KnowledgeMutation.source_id)
                .join(RawEvidence, RawEvidence.id == SourceItem.raw_evidence_id)
                .join(
                    EvidenceProcessingState,
                    EvidenceProcessingState.raw_evidence_id == RawEvidence.id,
                )
                .where(
                    UnresolvedQuestion.status.in_(RESEARCH_QUESTION_STATUSES),
                    UnresolvedQuestion.next_action == "research",
                    QuestionLifecycleService.research_scope_clause(),
                    KnowledgeMutation.source_type == "source_item",
                    KnowledgeMutation.change_type == "created",
                    KnowledgeMutation.node_type.in_(
                        ("fact", "claim", "event", "fundamental_metric")
                    ),
                    RawEvidence.is_processed.is_(True),
                    RawEvidence.created_at >= UnresolvedQuestion.created_at,
                    RawEvidence.metadata_json["content_origin"].astext == "direct_page",
                    RawEvidence.id.is_distinct_from(
                        UnresolvedQuestion.lead_evidence_id
                    ),
                    RawEvidence.id.is_distinct_from(
                        UnresolvedQuestion.originating_evidence_id
                    ),
                    SourceItem.processing_status.in_(
                        ("processed", "processed_adjacent_context")
                    ),
                    EvidenceProcessingState.extraction_status == "completed",
                    ~assessed,
                )
                .distinct()
                .order_by(
                    UnresolvedQuestion.urgency.desc(),
                    relevance.desc().nullslast(),
                    RawEvidence.created_at.desc(),
                    UnresolvedQuestion.id,
                    RawEvidence.id,
                )
                .limit(1)
            )
        ).first()
        if candidate is None:
            return None
        question = await self.session.get(UnresolvedQuestion, candidate[0])
        return (question, candidate[1]) if question is not None else None

    async def _maybe_resolve_question(
        self,
        question: UnresolvedQuestion,
        evidence_id: UUID,
        *,
        retained: bool = False,
    ) -> bool:
        lifecycle = QuestionLifecycleService(self.session)
        source_item = (
            await self.session.execute(
                select(SourceItem).where(SourceItem.raw_evidence_id == evidence_id)
            )
        ).scalar_one_or_none()
        processing_status = str(
            getattr(source_item, "processing_status", "processed") or "pending"
        )
        if retained and processing_status not in {
            "processed",
            "processed_adjacent_context",
        }:
            lifecycle.record(
                question,
                "retained_source_assessed",
                evidence_id=str(evidence_id),
                outcome="retained_source_unavailable",
            )
            await self.session.commit()
            return False
        if processing_status in {"rejected_irrelevant", "irrelevant"}:
            lifecycle.retry_research(
                question, "irrelevant_evidence", evidence_id=str(evidence_id)
            )
            await self.session.commit()
            return False
        if source_item is None or processing_status in {
            "pending",
            "extraction_pending",
            "extraction_deferred",
            "extraction_retry_scheduled",
            "processed_with_fallback",
            "extraction_retry_exhausted",
            "retry_exhausted",
            "missing_raw_content",
        }:
            state = (
                await self.session.execute(
                    select(EvidenceProcessingState).where(
                        EvidenceProcessingState.raw_evidence_id == evidence_id
                    )
                )
            ).scalar_one_or_none()
            if state is None:
                raw = await self.session.get(RawEvidence, evidence_id)
                if raw is not None:
                    state = await EvidenceProcessingService(
                        self.session
                    ).ensure_for_evidence(raw, source_item=source_item)
            expired = bool(
                state
                and state.created_at
                and state.created_at
                < datetime.now(timezone.utc) - timedelta(days=MAX_EXTRACTION_WAIT_DAYS)
            )
            terminal = (
                state
                and state.extraction_status
                in {"retry_exhausted", "blocked_missing_content", "not_applicable"}
            ) or processing_status in {
                "extraction_retry_exhausted",
                "retry_exhausted",
                "missing_raw_content",
            }
            if terminal or expired:
                lifecycle.retry_research(
                    question, "extraction_unavailable", evidence_id=str(evidence_id)
                )
            elif state is None and source_item is None:
                # Missing durable extraction state must not strand legacy work.
                lifecycle.retry_research(
                    question, "missing_processed_evidence", evidence_id=str(evidence_id)
                )
            else:
                lifecycle.transition(
                    question,
                    status="awaiting_extraction",
                    outcome="extraction_pending",
                    next_action="assess_evidence",
                    delay_hours=RETRY_HOURS,
                    evidence_id=str(evidence_id),
                )
            await self.session.commit()
            return False

        original_text = source_item.extracted_text or ""
        evidence_text = original_text[:12000]
        if len(evidence_text) < 80:
            if retained:
                lifecycle.record(
                    question,
                    "retained_source_assessed",
                    evidence_id=str(evidence_id),
                    outcome="insufficient_processed_evidence",
                )
                await self.session.commit()
                return False
            lifecycle.retry_research(
                question,
                "insufficient_processed_evidence",
                evidence_id=str(evidence_id),
            )
            await self.session.commit()
            return False

        raw = await self.session.get(RawEvidence, evidence_id) if retained else None
        try:
            assessment = await call_llm_json(
                system_prompt=(
                    "Assess whether the supplied processed source directly answers the specific research question. "
                    "Related context, a plausible inference, or a lead for more research is not enough. Set answered=true "
                    "only when the source contains a concrete answer that can be summarized without adding unstated facts. "
                    "Keep the summary concise and state any material residual uncertainty. "
                    "Give the exact supporting quotation for an answer or a partial answer. "
                    "Distinguish what the source says happened from a plan, allegation or expectation. "
                    "In particular, the date of a report or event may differ from the filing, publication, update, and observation dates. "
                    "Return outcome=answered only with answered=true; distinguish a supported partial answer, "
                    "irrelevant evidence, and insufficient evidence."
                ),
                user_prompt=json.dumps(
                    {
                        "question": question.question_text,
                        "processed_source": evidence_text,
                        **(
                            {
                                "source_published_at": raw.public_time,
                                "source_observed_at": raw.created_at,
                                "feed_updated_at": (raw.metadata_json or {}).get(
                                    "feed_updated_date"
                                ),
                            }
                            if raw is not None
                            else {}
                        ),
                    },
                    default=str,
                ),
                schema=QUESTION_RESOLUTION_SCHEMA,
            )
            answered = produced_by()
        except Exception as exc:
            if retained:
                raise
            lifecycle.transition(
                question,
                status="awaiting_provider",
                outcome="resolution_provider_unavailable",
                next_action="assess_evidence",
                delay_hours=RETRY_HOURS,
                evidence_id=str(evidence_id),
            )
            await self.session.commit()
            self._log_research_action(
                status="resolution_assessment_deferred",
                summary=(
                    "Checking whether new evidence answers this question is waiting "
                    "for the AI provider; it will retry on its own."
                ),
                query=question.question_text,
                title=f"Question resolution: {self._title_fragment(question.question_text)}",
                metadata_json={
                    "question_id": str(question.id),
                    "evidence_id": str(evidence_id),
                    "detail": compact_exception_message(exc),
                },
            )
            return False

        await self.session.refresh(question, with_for_update=True)
        if question.next_action != ("research" if retained else "assess_evidence") or (
            not retained and question.originating_evidence_id != evidence_id
        ):
            await self.session.commit()
            return False
        if not retained:
            question.resolution_attempt_count = (
                int(getattr(question, "resolution_attempt_count", 0) or 0) + 1
            )
        outcome = assessment.get("outcome") or (
            "answered" if assessment.get("answered") else "insufficient_evidence"
        )
        if outcome == "answered" and not assessment.get("answered"):
            outcome = "insufficient_evidence"
        assessment_summary = str(assessment.get("summary") or "").strip()
        passage = None
        if outcome in {"answered", "partial_answer"}:
            passage = bind_source_passage(
                assessment,
                assessment_summary,
                original_text,
                source_item=source_item,
                window={"end": len(evidence_text)},
            )
            if passage["status"] != "bound":
                outcome = "unbound_source_answer"
                assessment_summary = ""
            else:
                assessment_summary = passage["exact"]
                passage["assertion_hash"] = text_digest(assessment_summary)
        if retained:
            lifecycle.record(
                question,
                "retained_source_assessed",
                evidence_id=str(evidence_id),
                outcome=outcome,
                produced_by=answered,
                source_passage=passage,
                **(
                    {
                        "assessment_summary": assessment_summary,
                        "remaining_uncertainty": assessment.get(
                            "remaining_uncertainty"
                        ),
                    }
                    if outcome in {"answered", "partial_answer"}
                    else {}
                ),
            )
            if not assessment.get("answered") or outcome != "answered":
                await self.session.commit()
                return False
        if not assessment.get("answered") or outcome != "answered":
            uncertainty = (
                None
                if outcome == "unbound_source_answer"
                else assessment.get("remaining_uncertainty")
            )
            lifecycle.retry_research(
                question,
                outcome,
                partial=outcome == "partial_answer",
                evidence_id=str(evidence_id),
                assessment_summary=assessment_summary,
                remaining_uncertainty=uncertainty,
                source_passage=passage,
                reason=passage.get("reason") if passage else None,
                produced_by=answered,
            )
            await self.session.commit()
            self._log_research_action(
                status="question_still_open",
                summary=(
                    f"Processed evidence did not fully answer: {question.question_text}"
                ),
                query=question.question_text,
                title=f"Question still open: {self._title_fragment(question.question_text)}",
                metadata_json={
                    "question_id": str(question.id),
                    "evidence_id": str(evidence_id),
                    "assessment_summary": assessment_summary,
                    "remaining_uncertainty": uncertainty,
                    "outcome": outcome,
                },
            )
            return False

        existing = (
            await self.session.execute(
                select(Resolution)
                .where(Resolution.unresolved_question_id == question.id)
                .order_by(Resolution.resolved_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is None or evidence_id not in (
            existing.resolving_evidence_ids or []
        ):
            summary = assessment_summary
            uncertainty = (
                str(assessment.get("remaining_uncertainty") or "").strip()
                if not retained
                else ""
            )
            if uncertainty:
                summary = f"{summary} Remaining uncertainty: {uncertainty}".strip()
            self.session.add(
                Resolution(
                    unresolved_question_id=question.id,
                    resolving_evidence_ids=[evidence_id],
                    summary=summary
                    or "Processed evidence directly answered the research question.",
                )
            )
        lifecycle.transition(
            question,
            status="answered",
            outcome="direct_answer",
            evidence_id=str(evidence_id),
            assessment_summary=assessment_summary,
            remaining_uncertainty=assessment.get("remaining_uncertainty"),
            source_passage=passage,
            produced_by=answered,
        )
        await self.session.commit()
        self._log_research_action(
            status="question_resolved",
            summary=f"Research evidence answered: {question.question_text}",
            query=question.question_text,
            title=f"Question resolved: {self._title_fragment(question.question_text)}",
            metadata_json={
                "question_id": str(question.id),
                "evidence_id": str(evidence_id),
            },
        )
        return True

    async def _question_metadata(self, question: UnresolvedQuestion) -> dict[str, str]:
        coverage = await self.session.get(CoverageMap, question.coverage_map_id)
        if coverage is None:
            return {}
        metadata = {
            "subject_type": coverage.subject_type,
            "subject_id": str(coverage.subject_id),
        }
        if question.lead_evidence_id is not None:
            metadata["lead_evidence_id"] = str(question.lead_evidence_id)
        subject_name = await self._subject_label(
            coverage.subject_type, coverage.subject_id
        )
        if subject_name:
            metadata["subject_name"] = subject_name
        return metadata

    async def _subject_label(self, subject_type: str, subject_id) -> str | None:
        if subject_type == "position":
            position = await self.session.get(Position, subject_id)
            if position is None:
                return None
            security = await self.session.get(Security, position.security_id)
            if security is None:
                return None
            entity = await self.session.get(Entity, security.entity_id)
            return (
                security.ticker
                if entity is None
                else f"{security.ticker} · {entity.name}"
            )
        if subject_type == "entity":
            entity = await self.session.get(Entity, subject_id)
            return None if entity is None else entity.name
        if subject_type == "theme":
            theme = await self.session.get(Theme, subject_id)
            return None if theme is None else theme.name
        return None

    async def run_ad_hoc_request(
        self,
        *,
        query: str,
        title: str,
        source_item_type: str = "web_research",
        metadata_json: dict | None = None,
        process_after_ingest: bool = True,
    ) -> ResearchRunResult:
        return await self._search_and_ingest(
            query=self._normalize_search_query(query),
            title=title,
            source_item_type=source_item_type,
            metadata_json={
                "content_type": "text/plain",
                **(metadata_json or {}),
            },
            process_after_ingest=process_after_ingest,
        )

    async def _discover(
        self,
        *,
        query: str,
        title: str,
        search_depth: str,
        include_raw_content: bool,
        metadata: dict[str, Any],
        timeout_seconds: float,
        provider_order: list[str] | None = None,
        query_variants: list[str] | None = None,
        initial_fallback_reason: str | None = None,
        news_window_hours: int | None = None,
    ) -> ResearchSearchResult:
        metadata = dict(metadata)
        metadata.setdefault("operation_id", uuid4().hex)
        if news_window_hours is not None:
            if not 1 <= news_window_hours <= MAX_NEWS_WINDOW_HOURS:
                raise ValueError(
                    f"News window must be between 1 and {MAX_NEWS_WINDOW_HOURS} hours."
                )
            metadata["news_window_hours"] = news_window_hours
        checked_at = datetime.now(timezone.utc)
        research = RuntimeSettingsStore.load().research
        configured = usable_search_connections(research)
        if provider_order is not None:
            # Connection names, or provider types for every connection of a type.
            configured = [
                connection
                for wanted in provider_order
                for connection in configured
                if wanted in (connection.name, connection.type)
            ]
        if not configured:
            self._append_usage_log(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "query": query,
                    "title": title,
                    "search_depth": search_depth,
                    "status": "not_configured",
                    "metadata": metadata,
                }
            )
            return ResearchSearchResult(
                searched=False,
                reason="research_provider_not_configured",
                query=query,
            )

        query_variants = query_variants or self._search_query_variants(
            query, self._search_subject(metadata)
        )
        variants_tried: list[str] = []
        provider_attempts: list[dict[str, Any]] = []
        last_response: ProviderSearchResponse | None = None
        async with httpx.AsyncClient(
            verify=shared_ssl_context(), timeout=timeout_seconds, trust_env=False
        ) as client:
            fallback_reason = initial_fallback_reason
            for connection in configured:
                provider = connection.type
                for candidate_query in query_variants:
                    if candidate_query not in variants_tried:
                        variants_tried.append(candidate_query)
                    if provider == "tavily":
                        estimated_credits = 2 if search_depth == "advanced" else 1
                        budget = connection.monthly_credit_budget
                        if (
                            budget is not None
                            and self._tavily_credits_used_this_month(connection.name)
                            + estimated_credits
                            > budget
                        ):
                            response = ProviderSearchResponse(
                                provider="tavily",
                                status="research_provider_budget_exhausted",
                                query=candidate_query,
                                estimated_credits=0,
                            )
                        else:
                            response = await search_research_provider(
                                provider=provider,
                                client=client,
                                query=candidate_query,
                                search_depth=search_depth,
                                include_raw_content=include_raw_content,
                                tavily_api_key=connection.api_key,
                                news_window_hours=news_window_hours,
                            )
                    else:
                        response = await search_research_provider(
                            provider=provider,
                            client=client,
                            query=candidate_query,
                            search_depth=search_depth,
                            include_raw_content=include_raw_content,
                            searxng_base_url=connection.base_url,
                            news_window_hours=news_window_hours,
                        )

                    observation_ids = {}
                    candidate_count = len(response.results)
                    if response.status == "ok" and response.results:
                        observation_ids = await self._record_discovery_results(
                            provider=provider,
                            request_id=response.request_id,
                            input_query=query,
                            effective_query=candidate_query,
                            title=title,
                            results=response.results,
                            metadata=metadata,
                        )
                        if news_window_hours is not None:
                            qualified = []
                            for item in response.results:
                                published = parse_publication_datetime(
                                    item.get("published_date")
                                )
                                if published is not None and (
                                    checked_at - timedelta(hours=news_window_hours)
                                    <= published
                                    <= checked_at
                                ):
                                    qualified.append(item)
                                else:
                                    await self._update_discovery_outcome(
                                        observation_ids.get(item.get("url")),
                                        outcome=(
                                            "publication_outside_window"
                                            if published
                                            else "publication_unverified"
                                        ),
                                    )
                            response.results = qualified
                            if not qualified:
                                response.status = "no_recent_results"
                    last_response = response
                    attempt = {
                        "provider": provider,
                        "connection": connection.name,
                        "query": candidate_query,
                        "status": response.status,
                        "result_count": len(response.results),
                        "candidate_count": candidate_count,
                        "request_id": response.request_id,
                        "estimated_credits": response.estimated_credits,
                        "fallback_reason": fallback_reason,
                    }
                    provider_attempts.append(attempt)
                    self._append_usage_log(
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "provider": provider,
                            "connection": connection.name,
                            "query": candidate_query,
                            "input_query": query,
                            "title": title,
                            "search_depth": search_depth,
                            "status": response.status,
                            "result_count": len(response.results),
                            "top_url": (
                                response.results[0].get("url")
                                if response.results
                                else None
                            ),
                            "request_id": response.request_id,
                            "estimated_credits": response.estimated_credits,
                            "fallback_reason": fallback_reason,
                            "error": response.error,
                            "metadata": metadata,
                        }
                    )
                    if response.status == "ok" and response.results:
                        return ResearchSearchResult(
                            searched=True,
                            reason="ok",
                            query=candidate_query,
                            results=response.results,
                            request_id=response.request_id,
                            provider=provider,
                            provider_attempts=provider_attempts,
                            variants_tried=variants_tried,
                            observation_ids_by_url=observation_ids,
                        )
                    if response.status != "no_result":
                        break
                fallback_reason = last_response.status if last_response else "no_result"

        return ResearchSearchResult(
            searched=True,
            reason=(last_response.status if last_response else "no_result"),
            query=(last_response.query if last_response else query),
            request_id=(last_response.request_id if last_response else None),
            provider=(last_response.provider if last_response else None),
            provider_attempts=provider_attempts,
            variants_tried=variants_tried,
        )

    async def search(
        self,
        *,
        query: str,
        title: str,
        search_depth: str = "basic",
        include_raw_content: bool = False,
        metadata_json: dict | None = None,
        timeout_seconds: float = 20.0,
        news_window_hours: int | None = None,
    ) -> ResearchSearchResult:
        """Run provider search without ingesting, using the same connector boundary.

        This is for operational lookups such as calendar/date resolution where
        the app needs snippets first and should decide whether to persist a
        result separately.
        """
        metadata = dict(metadata_json or {})
        query = self._normalize_search_query(query)
        title = self._clean_research_title(
            title=title, query=query, metadata_json=metadata
        )
        subject_name = metadata.get("subject_name")

        if not query:
            self._append_usage_log(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "query": query,
                    "title": title,
                    "search_depth": search_depth,
                    "status": "empty_search_query",
                    "metadata": metadata,
                }
            )
            return ResearchSearchResult(
                searched=False, reason="empty_search_query", query=query
            )

        if self._is_artifact_research_query(query) or self._is_artifact_subject_name(
            subject_name
        ):
            self._append_usage_log(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "query": query,
                    "title": title,
                    "search_depth": search_depth,
                    "status": "research_artifact_query_blocked",
                    "metadata": metadata,
                }
            )
            return ResearchSearchResult(
                searched=False,
                reason="research_artifact_query_blocked",
                query=query,
            )

        result = await self._discover(
            query=query,
            title=title,
            search_depth=search_depth,
            include_raw_content=include_raw_content,
            metadata=metadata,
            timeout_seconds=timeout_seconds,
            news_window_hours=news_window_hours,
        )
        if self.session is not None:
            await self.session.commit()
        return result

    async def _find_recent_duplicate_research(
        self,
        *,
        title: str,
        query: str,
        url: str | None = None,
    ) -> RawEvidence | None:
        title_key = self._comparison_key(title)
        query_key = self._comparison_key(query)
        url_key = (url or "").strip()
        cutoff = datetime.now(timezone.utc) - timedelta(hours=12)
        recent = (
            (
                await self.session.execute(
                    select(RawEvidence)
                    .where(RawEvidence.created_at >= cutoff)
                    .order_by(RawEvidence.created_at.desc())
                    .limit(250)
                )
            )
            .scalars()
            .all()
        )

        return self._recent_duplicate(
            recent, title_key=title_key, query_key=query_key, url_key=url_key
        )

    @classmethod
    def _recent_duplicate(
        cls, recent, *, title_key: str, query_key: str, url_key: str
    ) -> RawEvidence | None:
        """The recent capture this research would repeat, if any.

        With a URL, the question is whether this page was already captured for
        this research; another page found by the same search is not a
        duplicate. On 2026-12-08, a search's other results were all skipped as
        "duplicates" of its first capture, a placeholder page that was then
        judged irrelevant, so the question got nothing.

        Without a URL, the question is whether this research already ran. A
        capture judged irrelevant answered nothing, so it does not count.
        """
        for evidence in recent:
            metadata = evidence.metadata_json or {}
            # A capture is named by its page; the run that made it, by
            # search_title.
            same_title = bool(
                title_key
                and cls._comparison_key(metadata.get("search_title") or evidence.title)
                == title_key
            )
            same_query = bool(
                query_key
                and cls._comparison_key(
                    metadata.get("normalized_query")
                    or metadata.get("effective_query")
                    or metadata.get("query")
                )
                == query_key
            )
            if url_key:
                if evidence.url == url_key and (same_title or same_query):
                    return evidence
                continue
            relevance = metadata.get("relevance_assessment") or {}
            if isinstance(relevance, dict) and relevance.get("status") == "irrelevant":
                continue
            if same_title or same_query:
                return evidence
        return None

    async def _search_and_ingest(
        self,
        *,
        query: str,
        title: str,
        search_depth: str = "advanced",
        source_item_type: str = "web_research",
        metadata_json: dict | None = None,
        process_after_ingest: bool,
    ) -> ResearchRunResult:
        metadata_json = dict(metadata_json or {})
        metadata_json.setdefault("operation_id", uuid4().hex)
        query = self._normalize_search_query(query)
        title = self._clean_research_title(
            title=title, query=query, metadata_json=metadata_json
        )
        subject_name = (metadata_json or {}).get("subject_name")
        if not query:
            self._log_research_action(
                status="empty_research_query",
                summary=f"External research skipped for {title}. The normalized query was empty.",
                query=query,
                title=title,
                metadata_json=metadata_json,
            )
            return ResearchRunResult(
                started=False,
                reason="empty_research_query",
                query=query,
                title=title,
            )

        if self._is_artifact_research_query(query) or self._is_artifact_subject_name(
            subject_name
        ):
            self._log_research_action(
                status="research_artifact_query_blocked",
                summary=f"External research skipped for {title}. The query points at an internal research artifact.",
                query=query,
                title=title,
                metadata_json=metadata_json,
            )
            self._append_usage_log(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "query": query,
                    "title": title,
                    "status": "research_artifact_query_blocked",
                    "metadata": metadata_json or {},
                }
            )
            return ResearchRunResult(
                started=False,
                reason="research_artifact_query_blocked",
                query=query,
                title=title,
            )

        duplicate = await self._find_recent_duplicate_research(title=title, query=query)
        if duplicate is not None:
            self._log_research_action(
                status="duplicate_recent_research",
                summary=f"External research skipped for {title}. A recent matching evidence item already exists.",
                query=query,
                title=title,
                metadata_json={
                    **(metadata_json or {}),
                    "duplicate_evidence_id": str(duplicate.id),
                    "duplicate_url": duplicate.url,
                },
            )
            self._append_usage_log(
                {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "query": query,
                    "title": title,
                    "status": "duplicate_recent_research",
                    "duplicate_evidence_id": str(duplicate.id),
                    "duplicate_url": duplicate.url,
                    "metadata": metadata_json or {},
                }
            )
            return ResearchRunResult(
                started=False,
                reason="duplicate_recent_research",
                evidence_id=duplicate.id,
                query=query,
                title=title,
            )

        research = RuntimeSettingsStore.load().research
        providers = configured_research_providers(research)
        if not providers:
            self._log_research_action(
                status="not_configured",
                summary=f"External research blocked for {title}. No discovery provider is configured.",
                query=query,
                title=title,
                metadata_json=metadata_json,
            )
            return ResearchRunResult(
                started=False,
                reason="research_provider_not_configured",
                query=query,
                title=title,
            )

        last_reason = "no_result"
        fallback_reason: str | None = None
        provider_attempts: list[dict[str, Any]] = []
        last_noneligible_result: ResearchRunResult | None = None
        query_variants = self._search_query_variants(
            query, self._search_subject(metadata_json)
        )
        for provider in providers:
            variant_offset = 0
            while variant_offset < len(query_variants):
                discovery = await self._discover(
                    query=query,
                    title=title,
                    search_depth=search_depth,
                    include_raw_content=True,
                    metadata=metadata_json or {},
                    timeout_seconds=30.0,
                    provider_order=[provider],
                    query_variants=query_variants[variant_offset:],
                    initial_fallback_reason=fallback_reason,
                )
                provider_attempts.extend(discovery.provider_attempts)
                variant_offset += max(len(discovery.variants_tried), 1)
                last_reason = discovery.reason
                if discovery.reason != "ok" or not discovery.results:
                    break

                for rank, candidate in _deeper_pages_first(discovery.results[:5]):
                    source_url = str(candidate.get("url") or "").strip()
                    observation_id = discovery.observation_ids_by_url.get(source_url)
                    duplicate = await self._find_recent_duplicate_research(
                        title=title,
                        query=query,
                        url=source_url,
                    )
                    if duplicate is not None:
                        await self._update_discovery_outcome(
                            observation_id,
                            outcome="duplicate_evidence",
                            evidence_id=duplicate.id,
                        )
                        await self.session.commit()
                        self._log_research_action(
                            status="duplicate_recent_research",
                            summary=f"A source for {title} was already added; continuing with the sources not yet seen.",
                            query=discovery.query,
                            title=title,
                            metadata_json={
                                **(metadata_json or {}),
                                "discovery_provider": provider,
                                "duplicate_evidence_id": str(duplicate.id),
                                "duplicate_url": duplicate.url,
                            },
                        )
                        if last_noneligible_result is None:
                            last_noneligible_result = ResearchRunResult(
                                started=False,
                                reason="duplicate_recent_research",
                                evidence_id=duplicate.id,
                                query=discovery.query,
                                title=title,
                            )
                        continue

                    content_origin = "direct_page"
                    fetch_error: str | None = None
                    document_public_time = None
                    capture_metadata = {}
                    document_item_type = None
                    document_title = None
                    try:
                        document = await self.ingestion.fetch_url_document(source_url)
                        content = document.content
                        canonical_source_url = document.canonical_url
                        document_public_time = document.public_time
                        capture_metadata = document.capture_metadata
                        document_item_type = document.source_item_type
                        document_title = document.title
                    except SourceContentUnavailable as exc:
                        await self._update_discovery_outcome(
                            observation_id,
                            outcome=(
                                "fetch_failed"
                                if exc.retryable
                                else "fetch_content_unavailable"
                            ),
                            error=str(exc),
                        )
                        continue
                    except (UnsafeUrlError, UrlFetchNetworkError, ValueError) as exc:
                        fetch_error = f"{type(exc).__name__}: {exc}"
                        raw_content = str(candidate.get("raw_content") or "").strip()
                        if provider != "tavily" or not raw_content:
                            await self._update_discovery_outcome(
                                observation_id,
                                outcome="fetch_failed",
                                error=fetch_error,
                            )
                            continue
                        content_origin = "provider_raw_content"
                        content = raw_content
                        canonical_source_url = source_url

                    source_context = await self.source_learning.get_or_create_source_for_url(
                        url=source_url,
                        title=candidate.get("title") or title,
                        preferred_type=source_item_type,
                        description=f"Auto-discovered via {RESEARCH_PROVIDER_CAPABILITIES[provider].label}.",
                    )
                    # The page's own title, from the page or else the search
                    # result. It is what the capture is called everywhere; the
                    # research run's name stays in search_title.
                    page_title = (
                        str(document_title or candidate.get("title") or "").strip()
                        or None
                    )
                    evidence_metadata = {
                        "content_type": "text/plain",
                        **(metadata_json or {}),
                        **capture_metadata,
                        "normalized_query": query,
                        "effective_query": discovery.query,
                        "search_title": title,
                        "page_title": page_title,
                        "discovery_provider": provider,
                        "discovery_request_id": discovery.request_id,
                        "discovery_result_rank": rank,
                        "content_origin": content_origin,
                        "canonical_source_url": canonical_source_url,
                        "publication_time_source": (
                            "document_metadata" if document_public_time else None
                        ),
                        "direct_fetch_error": fetch_error,
                        "provider_attempts": provider_attempts,
                    }
                    evidence = await self.ingestion.ingest_text(
                        RawEvidenceCreate(
                            title=page_title or title,
                            source_id=source_context.source.id,
                            source_item_type=document_item_type
                            or source_context.inferred_type,
                            url=source_url,
                            public_time=document_public_time,
                            metadata_json=evidence_metadata,
                            content=content,
                        ),
                        process_now=False,
                        fetched_document=content_origin == "direct_page",
                    )
                    await self._update_discovery_outcome(
                        observation_id,
                        outcome="ingested_evidence",
                        evidence_id=evidence.id,
                        error=fetch_error,
                    )

                    loop_detail = None
                    processing_error: str | None = None
                    if process_after_ingest:
                        try:
                            loop_detail = await ExtractionWorker(
                                self.session
                            ).process_evidence(evidence.id)
                        except Exception as exc:
                            processing_error = str(exc)

                    relevance_status = str(
                        ((loop_detail or {}).get("relevance_assessment") or {}).get(
                            "status"
                        )
                        or ""
                    )
                    if processing_error:
                        status = "processed_with_errors"
                    elif bool((loop_detail or {}).get("deferred")):
                        processing_detail = (loop_detail or {}).get("processing") or {}
                        status = str(
                            processing_detail.get("extraction_status")
                            or "extraction_deferred"
                        )
                        await self._update_discovery_outcome(
                            observation_id,
                            outcome=status,
                            evidence_id=evidence.id,
                            error=None,
                        )
                    elif bool((loop_detail or {}).get("quarantined")):
                        status = (
                            "rejected_irrelevant"
                            if relevance_status == "irrelevant"
                            else "quarantined_uncertain"
                        )
                        await self._update_discovery_outcome(
                            observation_id,
                            outcome=status,
                            evidence_id=evidence.id,
                            error=None,
                        )
                    else:
                        status = "ok"
                    work_outcome = (
                        evidence_work_outcome(loop_detail) if loop_detail else "fetched"
                    )
                    actually_processed = bool(
                        ((loop_detail or {}).get("processing") or {}).get(
                            "extraction_status"
                        )
                        == "completed"
                    )
                    self._append_usage_log(
                        {
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                            "provider": provider,
                            "query": discovery.query,
                            "input_query": query,
                            "title": title,
                            "search_depth": search_depth,
                            "status": status,
                            "result_count": len(discovery.results),
                            "top_url": source_url,
                            "request_id": discovery.request_id,
                            "metadata": evidence_metadata,
                            "evidence_id": str(evidence.id),
                            "processed": actually_processed,
                            "outcome": work_outcome,
                            "processing_error": processing_error,
                        }
                    )
                    self._log_research_action(
                        status=status,
                        summary=(
                            f"External research captured from the original source for {title}"
                            if content_origin == "direct_page"
                            else f"External research added from Tavily's copy of the source for {title}"
                        ),
                        query=discovery.query,
                        title=title,
                        metadata_json={
                            **evidence_metadata,
                            "evidence_id": str(evidence.id),
                            "source_url": source_url,
                            "processed": actually_processed,
                            "outcome": work_outcome,
                            "processing_error": processing_error,
                            "processing": (loop_detail or {}).get("processing"),
                        },
                    )
                    await self.session.commit()
                    run_result = ResearchRunResult(
                        started=status == "ok",
                        reason=status,
                        evidence_id=evidence.id,
                        processed=(
                            process_after_ingest
                            and processing_error is None
                            and not bool((loop_detail or {}).get("deferred"))
                        ),
                        loop_detail=loop_detail,
                        query=discovery.query,
                        title=title,
                    )
                    if status in {
                        "rejected_irrelevant",
                        "quarantined_uncertain",
                    }:
                        last_noneligible_result = run_result
                        last_reason = status
                        continue
                    return run_result

                last_reason = "no_fetchable_source"
            fallback_reason = last_reason

        if last_noneligible_result is not None:
            return last_noneligible_result

        self._log_research_action(
            status=last_reason,
            summary=f"External research found no fetchable, attributable source for {title}.",
            query=query,
            title=title,
            metadata_json=metadata_json,
        )
        if self.session is not None:
            await self.session.commit()
        return ResearchRunResult(
            started=False,
            reason=last_reason,
            query=query,
            title=title,
        )

    @staticmethod
    async def verify_research_readiness() -> tuple[bool, str]:
        research = RuntimeSettingsStore.load().research
        providers = configured_research_providers(research)
        if not providers:
            return False, "Configure a SearXNG endpoint or Tavily API key."

        failures: list[str] = []
        async with httpx.AsyncClient(
            verify=shared_ssl_context(), timeout=5.0, trust_env=False
        ) as client:
            for provider in providers:
                try:
                    if provider == "searxng":
                        response = await client.get(
                            f"{research.searxng_base_url.rstrip('/')}/config"
                        )
                        response.raise_for_status()
                        return (
                            True,
                            "Research connector (SearXNG) is ready; Tavily remains fallback-only.",
                        )

                    response = await client.get(
                        "https://api.tavily.com/usage",
                        headers={"Authorization": f"Bearer {research.api_key}"},
                    )
                    if response.status_code == 200:
                        prefix = "SearXNG is unavailable; " if failures else ""
                        return True, prefix + "research fallback (Tavily) is ready."
                    if response.status_code == 429:
                        return (
                            True,
                            "Tavily fallback is configured; its usage check is temporarily rate-limited.",
                        )
                    failures.append(f"Tavily returned HTTP {response.status_code}")
                except Exception as exc:
                    failures.append(
                        f"{RESEARCH_PROVIDER_CAPABILITIES[provider].label}: {type(exc).__name__}"
                    )
        return False, "Research connection failed: " + "; ".join(failures)


def _site_root(url: str) -> bool:
    """A site's front page: no path beyond "/" and no query."""
    parts = urlsplit(str(url or "").strip())
    return bool(parts.netloc) and parts.path in {"", "/"} and not parts.query


def _deeper_pages_first(results) -> list[tuple[int, dict]]:
    """Search results with their ranks, a site's front page after the others.

    Research captures the first page it can fetch. A front page seldom holds
    the release, filing or figure a question asks about: over the 7 days to
    2026-12-08, 209 of 298 front pages captured by research were judged
    irrelevant, against 269 of 825 deeper pages, and every one of those
    searches had deeper results that were never tried. A front page is still
    tried when nothing else is fetched.
    """
    ranked = list(enumerate(results, start=1))
    return sorted(ranked, key=lambda item: _site_root(item[1].get("url")))
