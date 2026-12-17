import math
import re
from copy import deepcopy
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from investos.services.entity_hygiene import CanonicalCompanyIndex

from investos.config import settings
from investos.core.dates import parse_explicit_calendar_datetime
from investos.core.llm import (
    answered_call,
    call_llm_json,
    compact_exception_message,
    model_route_available,
    produced_by,
    reasoning_effort,
    record_answer_checks,
)
from investos.core.prompting import compact_text
from investos.core.storage import LocalStorage
from investos.models.catalog import SourceClaimRecord
from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.graph import Edge
from investos.models.knowledge import (
    CLAIM_KINDS,
    UNSCORED_CLAIM_KINDS,
    Claim,
    Event,
    Fact,
    is_disclosure_claim_type,
)
from investos.models.profile import Profile
from investos.models.source import Source
from investos.models.theme import Theme
from investos.services.artifact_hygiene import (
    is_topic_subject_name,
    is_unusable_subject,
    normalize_subject_name,
)
from investos.services.claim_record_identity import source_already_claimed
from investos.services.evidence_processing import (
    PUBLIC_SOURCE_TYPES,
    EvidenceProcessingService,
    has_extraction_target,
)
from investos.services.evidence_relevance import (
    EvidenceRelevanceAssessment,
    EvidenceRelevanceService,
)
from investos.services.fundamentals import FundamentalMetricService
from investos.services.graph_edge_state import GraphEdgeStateService
from investos.services.knowledge_audit import KnowledgeAuditService
from investos.services.knowledge_time import (
    assess_knowledge_time,
    infer_expired_forecast_time,
    infer_forecast_period_end,
    knowledge_available_at,
    supported_fact_event_time,
)
from investos.services.market_setup import MarketSetupSignalService
from investos.services.operating_loop import OperatingLoopService
from investos.services.security_catalog import SecurityCatalogService
from investos.services.source_learning import SourceLearningService
from investos.services.source_passages import bind_source_passage
from investos.services.source_text import (
    SourceTextChanged,
    complete_source_window,
    narrow_after_overrun,
    next_source_window,
    prepare_source_text,
    retain_new_outputs,
    source_text_coverage,
)
from investos.services.watcher import WatcherService
from investos.services.watcher_evidence import WatcherEvidenceService
from investos.workers.coverage import CoverageWorker

FUTURE_SIGNAL_RE = re.compile(
    r"\b(will|would|could|should|expect|forecast|project|may|likely)\b", re.I
)
EVENT_SIGNAL_RE = re.compile(
    r"\b(acquired|announced|reported|launched|filed|cut|raised|approved|guidance)\b",
    re.I,
)
CAPITALIZED_PHRASE_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&.-]+(?:\s+[A-Z][A-Za-z0-9&.-]+){0,3})\b"
)

_UNCLASSIFIED_SUBJECT = "Unclassified Research"
SOURCE_RELATIONSHIP_EXTRACTOR_VERSION = 2

SOURCE_RELATIONSHIP_INSTRUCTIONS = (
    "Extract only source-attributed relationships supported by the supplied document. "
    "Each assertion needs a named source, named targets, an accurate open-ended snake_case "
    "predicate and a verbatim supporting_quote. Each endpoint must be explicitly named "
    "somewhere in the supplied document. Use the full, unambiguous names given there. "
    "The relationship quotation may use pronouns or "
    "shortened names; resolve them from document context and omit ambiguous resolutions. "
    "Group counterparties explicitly listed under the same predicate in targets; do not "
    "infer a Cartesian product or omit counterparties merely to repeat the same quotation. "
    "Prioritize relationships explaining the material development and business dependencies, "
    "including unexpected ties, before incidental biography. Endpoint kinds "
    "are open-ended: people, companies, products, technologies and themes are distinct. "
    "Preserve direction, negation, allegations, conditions, former roles and dates. "
    "Co-occurrence, background knowledge and the user's theory do not establish a "
    "relationship. Omit it if the text does not support the predicate. A resignation "
    "does not establish a current employment role or the hidden cause of an event. "
    "For event_time_raw copy the source's exact date phrase for the underlying "
    "relationship event or assertion; use null when it is not stated. Do not infer "
    "a date from background knowledge or the current date. A historical role is "
    "not a forecast deadline. "
    "Confidence is model confidence, not independent verification. "
)


EXTRACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "relevance_assessment": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["relevant", "adjacent", "irrelevant", "uncertain"],
                },
                "target_supported": {"type": "boolean"},
                "reason": {"type": "string"},
                "supported_subjects": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": [
                "status",
                "target_supported",
                "reason",
                "supported_subjects",
            ],
        },
        "primary_subject": {"type": "string"},
        "subject_type": {"type": "string", "enum": ["entity", "theme"]},
        "entity_type": {
            "type": ["string", "null"],
            "enum": [
                "company",
                "person",
                "organization",
                "index",
                "commodity",
                "currency",
                None,
            ],
        },
        "summary": {"type": "string"},
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "subject_name": {"type": "string"},
                    "subject_type": {
                        "type": "string",
                        "enum": ["entity", "theme"],
                    },
                    "relationship_to_primary_subject": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "event_type": {"type": "string"},
                    "importance": {"type": "string"},
                    "tier": {"type": "string"},
                    "event_time_raw": {"type": ["string", "null"]},
                    "target_horizon": {
                        "type": "string",
                        "enum": ["tactical", "strategic", "visionary"],
                    },
                    "horizon_reasoning": {"type": "string"},
                },
                "required": [
                    "subject_name",
                    "subject_type",
                    "relationship_to_primary_subject",
                    "title",
                    "description",
                    "event_type",
                    "importance",
                    "tier",
                    "event_time_raw",
                    "target_horizon",
                    "horizon_reasoning",
                ],
            },
        },
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "subject_name": {"type": "string"},
                    "subject_type": {
                        "type": "string",
                        "enum": ["entity", "theme"],
                    },
                    "relationship_to_primary_subject": {"type": "string"},
                    "statement": {"type": "string"},
                    "fact_type": {"type": "string"},
                    "confidence": {"type": "number"},
                    "tier": {"type": "string"},
                    "importance": {"type": "string"},
                    "contradiction_role": {"type": "string"},
                    "event_time_raw": {"type": ["string", "null"]},
                    "target_horizon": {
                        "type": "string",
                        "enum": ["tactical", "strategic", "visionary"],
                    },
                    "horizon_reasoning": {"type": "string"},
                    "valid_until_raw": {"type": ["string", "null"]},
                },
                "required": [
                    "subject_name",
                    "subject_type",
                    "relationship_to_primary_subject",
                    "statement",
                    "fact_type",
                    "confidence",
                    "tier",
                    "importance",
                    "contradiction_role",
                    "event_time_raw",
                    "target_horizon",
                    "horizon_reasoning",
                    "valid_until_raw",
                ],
            },
        },
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "subject_name": {"type": "string"},
                    "subject_type": {
                        "type": "string",
                        "enum": ["entity", "theme"],
                    },
                    "relationship_to_primary_subject": {"type": "string"},
                    "statement": {"type": "string"},
                    "claim_type": {"type": "string"},
                    # Required by the strict schema; null when unsure.
                    "claim_kind": {
                        "type": ["string", "null"],
                        "enum": [*CLAIM_KINDS, None],
                    },
                    # Who makes the claim: the document's own author,
                    # publisher or issuer, or someone it reports.
                    "claim_origin": {
                        "type": ["string", "null"],
                        "enum": ["source", "relayed", None],
                    },
                    "claimant": {"type": ["string", "null"]},
                    "confidence": {"type": "number"},
                    "tier": {"type": "string"},
                    "importance": {"type": "string"},
                    "contradiction_role": {"type": "string"},
                    "sentiment": {"type": ["string", "null"]},
                    "event_time_raw": {"type": ["string", "null"]},
                    "target_horizon": {
                        "type": "string",
                        "enum": ["tactical", "strategic", "visionary"],
                    },
                    "horizon_reasoning": {"type": "string"},
                    "valid_until_raw": {"type": ["string", "null"]},
                },
                "required": [
                    "subject_name",
                    "subject_type",
                    "relationship_to_primary_subject",
                    "statement",
                    "claim_type",
                    "claim_kind",
                    "claim_origin",
                    "claimant",
                    "confidence",
                    "tier",
                    "importance",
                    "contradiction_role",
                    "sentiment",
                    "event_time_raw",
                    "target_horizon",
                    "horizon_reasoning",
                    "valid_until_raw",
                ],
            },
        },
        "fundamental_metrics": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "subject_name": {"type": ["string", "null"]},
                    "ticker": {"type": ["string", "null"]},
                    "relationship_to_primary_subject": {"type": "string"},
                    "metric_name": {"type": "string"},
                    "metric_family": {"type": "string"},
                    "value_text": {"type": "string"},
                    "numeric_value": {"type": ["number", "null"]},
                    "unit": {"type": ["string", "null"]},
                    "currency": {"type": ["string", "null"]},
                    "period_label": {"type": ["string", "null"]},
                    "as_of_raw": {"type": ["string", "null"]},
                    "direction": {"type": ["string", "null"]},
                    "confidence": {"type": "number"},
                    "investment_relevance": {"type": "string"},
                    "next_test": {"type": "string"},
                },
                "required": [
                    "subject_name",
                    "ticker",
                    "relationship_to_primary_subject",
                    "metric_name",
                    "metric_family",
                    "value_text",
                    "numeric_value",
                    "unit",
                    "currency",
                    "period_label",
                    "as_of_raw",
                    "direction",
                    "confidence",
                    "investment_relevance",
                    "next_test",
                ],
            },
        },
        "market_setup_signals": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "subject_name": {"type": ["string", "null"]},
                    "ticker": {"type": ["string", "null"]},
                    "relationship_to_primary_subject": {"type": "string"},
                    "signal_name": {"type": "string"},
                    "signal_family": {"type": "string"},
                    "setup_context": {"type": "string"},
                    "actual_context": {"type": ["string", "null"]},
                    "price_reaction": {"type": ["string", "null"]},
                    "value_text": {"type": ["string", "null"]},
                    "numeric_value": {"type": ["number", "null"]},
                    "unit": {"type": ["string", "null"]},
                    "currency": {"type": ["string", "null"]},
                    "period_label": {"type": ["string", "null"]},
                    "as_of_raw": {"type": ["string", "null"]},
                    "direction": {"type": ["string", "null"]},
                    "confidence": {"type": "number"},
                    "investment_relevance": {"type": "string"},
                    "next_test": {"type": "string"},
                },
                "required": [
                    "subject_name",
                    "ticker",
                    "relationship_to_primary_subject",
                    "signal_name",
                    "signal_family",
                    "setup_context",
                    "actual_context",
                    "price_reaction",
                    "value_text",
                    "numeric_value",
                    "unit",
                    "currency",
                    "period_label",
                    "as_of_raw",
                    "direction",
                    "confidence",
                    "investment_relevance",
                    "next_test",
                ],
            },
        },
    },
    "required": [
        "relevance_assessment",
        "primary_subject",
        "subject_type",
        "entity_type",
        "summary",
        "events",
        "facts",
        "claims",
        "fundamental_metrics",
        "market_setup_signals",
    ],
}


# Relationships reuse cited claims as assertion nodes. Their two role edges keep
# predicate, source, time and lifecycle together instead of asserting an uncited
# company/person edge that survives a withdrawn source.
RELATION_ENDPOINT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "name": {"type": "string"},
        "subject_type": {"type": "string", "enum": ["entity", "theme"]},
        "entity_type": {"type": ["string", "null"]},
    },
    "required": ["name", "subject_type", "entity_type"],
}
RELATIONSHIPS_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "source": RELATION_ENDPOINT_SCHEMA,
            "targets": {
                "type": "array",
                "items": RELATION_ENDPOINT_SCHEMA,
                "minItems": 1,
            },
            "relationship_type": {"type": "string"},
            "supporting_quote": {"type": "string"},
            "confidence": {"type": "number"},
            "event_time_raw": {"type": ["string", "null"]},
            "target_horizon": {
                "type": "string",
                "enum": ["tactical", "strategic", "visionary"],
            },
        },
        "required": [
            "source",
            "targets",
            "relationship_type",
            "supporting_quote",
            "confidence",
            "event_time_raw",
            "target_horizon",
        ],
    },
}
EXTRACTION_SCHEMA["properties"]["relationships"] = RELATIONSHIPS_SCHEMA
EXTRACTION_SCHEMA["required"].append("relationships")
# Subject kinds are an open ontology: a product or technology is not a company.
EXTRACTION_SCHEMA["properties"]["entity_type"].pop("enum", None)
for _object_kind in ("events", "facts", "claims"):
    _item_schema = EXTRACTION_SCHEMA["properties"][_object_kind]["items"]
    _item_schema["properties"]["entity_type"] = {"type": ["string", "null"]}
    _item_schema["required"].append("entity_type")
    _item_schema["properties"]["supporting_quote"] = {"type": ["string", "null"]}
    _item_schema["required"].append("supporting_quote")


INVESTMENT_OBJECT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        key: EXTRACTION_SCHEMA["properties"][key]
        for key in ("fundamental_metrics", "market_setup_signals")
    },
    "required": ["fundamental_metrics", "market_setup_signals"],
}


class ExtractionWorker:
    def __init__(
        self,
        session: AsyncSession,
        *,
        storage: LocalStorage | None = None,
        background_subject_refresh: bool = False,
    ):
        self.session = session
        self.storage = storage or LocalStorage()
        self.edge_state = GraphEdgeStateService(session)
        self.background_subject_refresh = background_subject_refresh
        self._listed_companies: CanonicalCompanyIndex | None = None

    async def process_evidence(self, evidence_id: UUID) -> dict[str, object] | None:
        evidence = (
            await self.session.execute(
                select(RawEvidence).where(RawEvidence.id == evidence_id)
            )
        ).scalar_one_or_none()
        if not evidence:
            return None
        existing_source_item = (
            await self.session.execute(
                select(SourceItem).where(SourceItem.raw_evidence_id == evidence_id)
            )
        ).scalar_one_or_none()
        processing = EvidenceProcessingService(self.session)
        processing_state = await processing.ensure_for_evidence(
            evidence,
            source_item=existing_source_item,
        )
        if evidence.is_processed:
            await self.session.commit()
            return {"processing": processing.summary(processing_state)}
        source_type = (
            await self.session.execute(
                select(Source.source_type).where(Source.id == evidence.source_id)
            )
        ).scalar_one_or_none()
        evidence_directness = await processing.evidence_authority(evidence, source_type)
        if evidence.source_item_type == "conversation_turn" or (
            evidence.metadata_json or {}
        ).get("skip_extraction"):
            processing.record_not_applicable(
                processing_state,
                reason="This evidence type is intentionally excluded from extraction.",
            )
            evidence.is_processed = True
            await self.session.commit()
            return {"processing": processing.summary(processing_state)}
        if (
            existing_source_item is not None
            and processing_state.extraction_status == "pending"
            and existing_source_item.processing_status
            not in {
                "extraction_deferred",
                "extraction_pending",
                "extraction_retry_scheduled",
                "extraction_retry_exhausted",
            }
        ):
            processing.record_extraction_completed(
                processing_state,
                investment_object_status=(
                    "quarantined"
                    if existing_source_item.processing_status
                    in {"rejected_adjacent", "rejected_irrelevant"}
                    else "completed"
                ),
                persisted_object_count=processing_state.persisted_object_count,
            )
            evidence.is_processed = True
            await self.session.commit()
            return {"processing": processing.summary(processing_state)}

        if not evidence.raw_content_ref:
            processing.record_missing_content(
                processing_state,
                error="No stored source content is attached to this evidence.",
            )
            await self.session.commit()
            return {
                "degraded": True,
                "missing_raw_content": True,
                "processing": processing.summary(processing_state),
            }

        from investos.core.provider_health import (
            LLMProviderCooldownError,
            LocalAdmissionTimeout,
            ProviderHealthStore,
        )

        public_evidence = await self.evidence_is_public(evidence)
        public_prompt = public_evidence and not has_extraction_target(
            evidence.metadata_json or {}
        )
        try:
            if not model_route_available(role="bulk", public=public_prompt):
                ProviderHealthStore.require_available()
        except LLMProviderCooldownError:
            await self.session.commit()
            return {
                "deferred": True,
                "outcome": "provider_deferred",
                "processing": processing.summary(processing_state),
            }

        claim = await processing.claim_extraction(
            evidence,
            source_item=existing_source_item,
        )
        if not claim.claimed:
            await self.session.commit()
            return {
                "deferred": claim.reason
                in {"retry_not_due", "retry_exhausted", "already_running"},
                "processing": processing.summary(claim.state),
            }
        processing_state = claim.state
        await self.session.commit()

        try:
            raw_bytes = await self.storage.get_object(evidence.raw_content_ref)
            text_content = raw_bytes.decode("utf-8")
            if not text_content.strip():
                raise SourceTextChanged("The stored source has no readable text.")
            target = evidence.metadata_json or {}
            progress = prepare_source_text(
                text_content,
                processing_state.source_text_state_json,
                intent={
                    "title": evidence.title,
                    **{
                        key: target.get(key)
                        for key in (
                            "subject_name",
                            "subject_type",
                            "research_question",
                            "question_text",
                        )
                    },
                },
            )
            window = next_source_window(
                text_content,
                progress,
                size=settings.EVIDENCE_EXTRACTION_WINDOW_CHARS,
                overlap=settings.EVIDENCE_EXTRACTION_OVERLAP_CHARS,
            )
            processing_state.source_text_state_json = deepcopy(progress)
            evidence.metadata_json = {
                **(evidence.metadata_json or {}),
                "source_text_coverage": source_text_coverage(progress),
            }
            processing.record_content_available(processing_state)
            evidence_metadata = dict(evidence.metadata_json or {})
            evidence_metadata.pop("storage_missing", None)
            evidence.metadata_json = evidence_metadata
            await self.session.commit()
        except (SourceTextChanged, UnicodeDecodeError) as exc:
            processing.record_missing_content(processing_state, error=str(exc))
            await self.session.commit()
            return {
                "degraded": True,
                "source_changed": True,
                "processing": processing.summary(processing_state),
            }
        except FileNotFoundError:
            fallback_summary = (
                evidence.title
                or evidence.url
                or "Stored source content is no longer available locally."
            )
            source_item = await self._upsert_source_item(
                raw_evidence_id=evidence.id,
                source_id=evidence.source_id,
                extracted_text=None,
                summary=fallback_summary,
                processing_status="missing_raw_content",
            )
            evidence.is_processed = False
            metadata = dict(evidence.metadata_json or {})
            metadata["storage_missing"] = True
            evidence.metadata_json = metadata
            processing.record_missing_content(
                processing_state,
                error="Stored source content is no longer available locally.",
            )
            await self.session.commit()
            return {
                "subject_id": None,
                "subject_type": None,
                "summary": fallback_summary,
                "degraded": True,
                "missing_raw_content": True,
                "processing": processing.summary(processing_state),
            }
        # The model call that gave this window's answer; none when it fell back.
        extraction_call = None
        # Whether each event, fact and claim quote was found in the source.
        quotes_found = {"found": 0, "missing": 0}
        submitted_text = text_content[window["input_start"] : window["end"]]
        normalized_date_source = " ".join(submitted_text.split())

        def bind_quote(*args, **kwargs):
            passage = bind_source_passage(*args, **kwargs)
            quotes_found["found" if passage["status"] == "bound" else "missing"] += 1
            return passage

        try:
            answered_call.set(None)
            extracted = await self._extract_structured_data(
                evidence.display_title or "Untitled evidence",
                submitted_text,
                public=public_prompt,
                target_context={
                    **(evidence.metadata_json or {}),
                    "source_text_window": {
                        **window,
                        "document_chars": len(text_content),
                    },
                },
            )
            extraction_call = answered_call.get()
            # Each fact, claim and setup from this window carries the window,
            # and with it the model that read it.
            window = {**window, "produced_by": produced_by()}
        except (LLMProviderCooldownError, LocalAdmissionTimeout) as exc:
            processing.record_provider_deferral(
                processing_state, reason=compact_exception_message(exc)
            )
            await self.session.commit()
            return {
                "deferred": True,
                "outcome": "provider_deferred",
                "processing": processing.summary(processing_state),
            }
        except Exception as exc:
            import logging

            logging.getLogger(__name__).warning(
                "Structured extraction fell back after LLM failure: %s",
                compact_exception_message(exc),
            )
            fallback = self._fallback_structured_data(
                evidence.title or "Untitled evidence",
                text_content,
            )
            error = compact_exception_message(exc)
            source_item = await self._upsert_source_item(
                raw_evidence_id=evidence.id,
                source_id=evidence.source_id,
                extracted_text=text_content,
                summary=fallback["summary"],
                processing_status="extraction_retry_scheduled",
            )
            await self.edge_state.ensure_edge(
                source_type="raw_evidence",
                source_id=evidence.id,
                target_type="source_item",
                target_id=source_item.id,
                relationship_type="processed_into",
            )
            if narrow_after_overrun(
                progress, exc, settings.EVIDENCE_EXTRACTION_WINDOW_CHARS
            ):
                # The same window would overrun again: read less at a time.
                # Narrowing is progress, not a failed attempt of the document.
                processing_state.source_text_state_json = deepcopy(progress)
                processing_state.extraction_attempt_count = max(
                    0, int(processing_state.extraction_attempt_count or 0) - 1
                )
            retry_status = processing.record_extraction_failure(
                processing_state,
                error=error,
            )
            source_item.processing_status = (
                "extraction_retry_exhausted"
                if retry_status == "retry_exhausted"
                else "extraction_retry_scheduled"
            )
            evidence_metadata = dict(evidence.metadata_json or {})
            evidence_metadata["knowledge_promotion_status"] = "deferred"
            evidence_metadata["extraction_degraded"] = True
            evidence.metadata_json = evidence_metadata
            await self.session.commit()
            return {
                "subject_id": None,
                "subject_type": None,
                "subject_name": None,
                "summary": fallback["summary"],
                "quarantined": False,
                "deferred": True,
                "degraded": True,
                "processing": processing.summary(processing_state),
            }

        complete_source_window(progress, window, extracted)
        retain_new_outputs(extracted, progress)
        relevance = self._combined_relevance(progress)
        extracted.update(progress.get("primary_subject") or {})
        extracted["summary"] = "\n\n".join(
            value for value in progress["summaries"] if value
        )
        evidence_metadata = dict(evidence.metadata_json or {})
        evidence_metadata["relevance_assessment"] = relevance.as_metadata()
        evidence_metadata["knowledge_promotion_status"] = (
            "eligible" if relevance.knowledge_eligible else "quarantined"
        )
        if evidence_metadata.pop("extraction_degraded", None) is not None:
            evidence_metadata["extraction_recovered_at"] = datetime.now(UTC).isoformat()
        evidence.metadata_json = evidence_metadata

        source_item = await self._upsert_source_item(
            raw_evidence_id=evidence.id,
            source_id=evidence.source_id,
            extracted_text=text_content,
            summary=extracted["summary"],
            processing_status=relevance.processing_status,
        )

        await self.edge_state.ensure_edge(
            source_type="raw_evidence",
            source_id=evidence.id,
            target_type="source_item",
            target_id=source_item.id,
            relationship_type="processed_into",
        )
        if not relevance.knowledge_eligible:
            all_submitted = processing.record_source_progress(
                processing_state,
                evidence,
                progress,
                persisted_object_count=processing_state.persisted_object_count,
            )
            if not all_submitted:
                source_item.processing_status = "extraction_pending"
                await self.session.commit()
                return {
                    "partial": True,
                    "processing": processing.summary(processing_state),
                }
            deprecated = await EvidenceRelevanceService(self.session).apply_quarantine(
                evidence=evidence,
                source_item=source_item,
                assessment=relevance,
            )
            evidence.is_processed = True
            processing.record_extraction_completed(
                processing_state,
                investment_object_status="quarantined",
                persisted_object_count=0,
            )
            await self.session.commit()
            return {
                "subject_id": None,
                "subject_type": None,
                "subject_name": None,
                "summary": extracted["summary"],
                "relevance_assessment": relevance.as_metadata(),
                "quarantined": True,
                "deprecated_knowledge_count": deprecated,
                "degraded": False,
                "processing": processing.summary(processing_state),
            }

        subject_name = extracted["primary_subject"]
        subject_type = extracted["subject_type"]
        subject_id = await self._get_or_create_subject(
            subject_name,
            subject_type,
            extracted.get("entity_type"),
        )
        await self._ensure_profile(subject_type, subject_id, extracted["summary"])

        audit = KnowledgeAuditService(self.session)
        audit_metadata = {
            "source_text_window": window,
            "raw_evidence_id": str(evidence.id),
            "source_item_id": str(source_item.id),
            "extraction_degraded": False,
            "primary_subject_type": subject_type,
            "primary_subject_id": str(subject_id),
        }
        reason = f"Extracted from source evidence: {evidence.title or evidence.url or 'untitled evidence'}"

        recorded_at = datetime.now(UTC)
        available_at = self._extracted_knowledge_available_at(evidence, recorded_at)
        for payload in extracted["events"]:
            object_subject_type, object_subject_id, _object_subject_name = (
                await self._resolve_knowledge_object_subject(
                    payload,
                    default_subject_type=subject_type,
                    default_subject_id=subject_id,
                    default_subject_name=subject_name,
                )
            )
            event_time = self._event_time_from_payload(
                payload, evidence, normalized_date_source
            )
            event = Event(
                title=payload["title"],
                description=payload["description"],
                event_type=payload["event_type"],
                importance=payload.get("importance"),
                directness=evidence_directness,
                tier=payload.get("tier"),
                event_time=event_time,
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                created_at=recorded_at,
                eligible_action_time=available_at,
                target_horizon=payload.get("target_horizon", "strategic"),
                horizon_reasoning=payload.get("horizon_reasoning"),
            )
            self.session.add(event)
            await self.session.flush()
            await audit.record_change(
                node_type="event",
                node_id=event.id,
                change_type="created",
                reason=reason,
                actor="extraction_worker",
                source_type="source_item",
                source_id=source_item.id,
                subject_type=object_subject_type,
                subject_id=object_subject_id,
                metadata={
                    **audit_metadata,
                    "source_passage": bind_quote(
                        payload,
                        event.description or event.title,
                        text_content,
                        source_item=source_item,
                        window=window,
                        document_hash=progress["document_hash"],
                    ),
                },
            )
            await self.edge_state.ensure_edge(
                source_type="event",
                source_id=event.id,
                target_type="source_item",
                target_id=source_item.id,
                relationship_type="extracted_from",
            )
            await self.edge_state.ensure_edge(
                source_type="event",
                source_id=event.id,
                target_type=object_subject_type,
                target_id=object_subject_id,
                relationship_type="mentions",
                reasoning=payload.get("relationship_to_primary_subject"),
                properties={"origin": "structured_extraction"},
            )
            await self.link_object_context(
                object_type="event",
                object_id=event.id,
                object_subject={
                    "subject_type": object_subject_type,
                    "subject_id": object_subject_id,
                    "subject_name": _object_subject_name,
                },
                primary_subject_type=subject_type,
                primary_subject_id=subject_id,
                payload=payload,
            )

        for payload in extracted["facts"]:
            object_subject_type, object_subject_id, _object_subject_name = (
                await self._resolve_knowledge_object_subject(
                    payload,
                    default_subject_type=subject_type,
                    default_subject_id=subject_id,
                    default_subject_name=subject_name,
                )
            )
            source_passage = bind_quote(
                payload,
                payload["statement"],
                text_content,
                source_item=source_item,
                window=window,
                document_hash=progress["document_hash"],
            )
            event_time = supported_fact_event_time(
                self._event_time_from_payload(
                    payload, evidence, normalized_date_source
                ),
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                date_evidence=source_passage.get("exact"),
            )
            valid_until = self._valid_until_from_payload(
                payload, evidence, normalized_date_source
            )
            temporal = assess_knowledge_time(
                payload["statement"],
                event_time=event_time,
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                valid_until=valid_until,
                item_type="fact",
            )
            fact = Fact(
                statement=payload["statement"],
                fact_type=payload["fact_type"],
                confidence=payload["confidence"],
                source_item_id=source_item.id,
                event_time=event_time,
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                created_at=recorded_at,
                eligible_action_time=available_at,
                tier=payload["tier"],
                importance=payload["importance"],
                directness=evidence_directness,
                novelty=temporal.novelty,
                contradiction_role=payload["contradiction_role"],
                # Extraction records what a source said. Promotion is a later,
                # source-independent corroboration decision.
                promotion_eligible=False,
                target_horizon=payload.get("target_horizon", "strategic"),
                horizon_reasoning=payload.get("horizon_reasoning"),
                valid_until=valid_until,
            )
            self.session.add(fact)
            await self.session.flush()
            await audit.record_change(
                node_type="fact",
                node_id=fact.id,
                change_type="created",
                reason=reason,
                actor="extraction_worker",
                source_type="source_item",
                source_id=source_item.id,
                subject_type=object_subject_type,
                subject_id=object_subject_id,
                metadata={
                    **audit_metadata,
                    "source_passage": source_passage,
                },
            )
            await self.edge_state.ensure_edge(
                source_type="fact",
                source_id=fact.id,
                target_type="source_item",
                target_id=source_item.id,
                relationship_type="extracted_from",
            )
            await self.edge_state.ensure_edge(
                source_type="fact",
                source_id=fact.id,
                target_type=object_subject_type,
                target_id=object_subject_id,
                relationship_type="supports",
                reasoning=payload.get("relationship_to_primary_subject"),
                properties={"origin": "structured_extraction"},
            )
            await self.link_object_context(
                object_type="fact",
                object_id=fact.id,
                object_subject={
                    "subject_type": object_subject_type,
                    "subject_id": object_subject_id,
                    "subject_name": _object_subject_name,
                },
                primary_subject_type=subject_type,
                primary_subject_id=subject_id,
                payload=payload,
            )

        for payload in extracted["claims"]:
            if is_disclosure_claim_type(payload.get("claim_type")):
                payload["claim_kind"] = "conditional"
            object_subject_type, object_subject_id, object_subject_name = (
                await self._resolve_knowledge_object_subject(
                    payload,
                    default_subject_type=subject_type,
                    default_subject_id=subject_id,
                    default_subject_name=subject_name,
                )
            )
            event_time = self._event_time_from_payload(
                payload, evidence, normalized_date_source
            )
            valid_until = self._valid_until_from_payload(
                payload, evidence, normalized_date_source
            )
            temporal = assess_knowledge_time(
                payload["statement"],
                event_time=event_time,
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                valid_until=valid_until,
                item_type="claim",
            )
            claim = Claim(
                statement=payload["statement"],
                claim_type=payload["claim_type"],
                claimant=(
                    compact_text(payload.get("claimant"), max_chars=200)
                    if payload.get("claim_origin") == "relayed"
                    and payload.get("claimant")
                    else evidence.author
                ),
                confidence=payload["confidence"],
                sentiment=payload.get("sentiment"),
                source_item_id=source_item.id,
                event_time=event_time,
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                created_at=recorded_at,
                eligible_action_time=available_at,
                tier=payload["tier"],
                importance=payload["importance"],
                directness=evidence_directness,
                novelty=temporal.novelty,
                contradiction_role=payload["contradiction_role"],
                promotion_eligible=False,
                # Unanswered origin stays unknown, not original.
                is_original=payload.get("claim_origin") == "source",
                target_horizon=payload.get("target_horizon", "strategic"),
                horizon_reasoning=payload.get("horizon_reasoning"),
                valid_until=valid_until,
                claim_kind=(
                    payload.get("claim_kind")
                    if payload.get("claim_kind") in CLAIM_KINDS
                    else None
                ),
            )
            self.session.add(claim)
            await self.session.flush()
            await audit.record_change(
                node_type="claim",
                node_id=claim.id,
                change_type="created",
                reason=reason,
                actor="extraction_worker",
                source_type="source_item",
                source_id=source_item.id,
                subject_type=object_subject_type,
                subject_id=object_subject_id,
                metadata={
                    **audit_metadata,
                    "source_passage": bind_quote(
                        payload,
                        claim.statement,
                        text_content,
                        source_item=source_item,
                        window=window,
                        document_hash=progress["document_hash"],
                    ),
                },
            )
            await self.edge_state.ensure_edge(
                source_type="claim",
                source_id=claim.id,
                target_type="source_item",
                target_id=source_item.id,
                relationship_type="extracted_from",
            )
            await self.edge_state.ensure_edge(
                source_type="claim",
                source_id=claim.id,
                target_type=object_subject_type,
                target_id=object_subject_id,
                relationship_type=(
                    "contradicts"
                    if claim.contradiction_role == "contradicts_consensus"
                    else "supports"
                ),
                reasoning=payload.get("relationship_to_primary_subject"),
                properties={"origin": "structured_extraction"},
            )
            await self.link_object_context(
                object_type="claim",
                object_id=claim.id,
                object_subject={
                    "subject_type": object_subject_type,
                    "subject_id": object_subject_id,
                    "subject_name": object_subject_name,
                },
                primary_subject_type=subject_type,
                primary_subject_id=subject_id,
                payload=payload,
            )

            if claim.claim_kind not in UNSCORED_CLAIM_KINDS and not (
                await source_already_claimed(
                    self.session, source_item.source_id, claim.statement
                )
            ):
                self.session.add(
                    SourceClaimRecord(
                        source_id=source_item.source_id,
                        claim_id=claim.id,
                        claim_time=claim.public_time or claim.ingest_time,
                        assessment="pending",
                        ticker=(
                            object_subject_name
                            if object_subject_type == "entity"
                            else None
                        ),
                    )
                )
                await self.session.flush()

        relationship_result = await self.persist_source_relationships(
            evidence,
            source_item,
            text_content[window["input_start"] : window["end"]],
            extracted.get("relationships", []),
            source_window=window,
            source_document=text_content,
        )
        await record_answer_checks(
            extraction_call,
            {
                "relationships": {
                    "kept": relationship_result["created"]
                    + relationship_result["existing"],
                    "rejected": relationship_result["rejected"],
                },
                "quotes": quotes_found,
            },
        )
        metadata = dict(evidence.metadata_json or {})
        prior_relationships = metadata.get("relationship_extraction") or {}
        relationship_counts = {
            key: int(prior_relationships.get(key) or 0) + value
            for key, value in relationship_result.items()
        }
        metadata["relationship_extraction"] = {
            "version": SOURCE_RELATIONSHIP_EXTRACTOR_VERSION,
            "status": (
                "source_text_partial"
                if source_text_coverage(progress)["remaining_chars"]
                else "partial" if relationship_counts["rejected"] else "completed"
            ),
            "source_text_coverage": source_text_coverage(progress),
            **relationship_counts,
            "actor": "structured_relationship_extraction",
            "recorded_at": datetime.now(UTC).isoformat(),
        }
        evidence.metadata_json = metadata

        # Persist open-ended investment objects from the same structured pass.
        # These are source-dated evidence lanes, not thesis promotions; later
        # reasoning remains free to use, reject, or contradict them.
        for payload in extracted["fundamental_metrics"]:
            object_subject = await self.resolve_investment_object_subject(
                payload,
                default_subject_type=subject_type,
                default_subject_id=subject_id,
            )
            metric = await FundamentalMetricService(self.session).create_metric(
                commit_transaction=False,
                metric_name=payload["metric_name"],
                metric_family=payload.get("metric_family"),
                subject_type=object_subject["subject_type"],
                subject_id=object_subject["subject_id"],
                entity_id=object_subject["entity_id"],
                security_id=object_subject["security_id"],
                ticker=object_subject["ticker"],
                raw_evidence_id=evidence.id,
                source_item_id=source_item.id,
                value_text=payload.get("value_text"),
                numeric_value=payload.get("numeric_value"),
                unit=payload.get("unit"),
                currency=payload.get("currency"),
                period_label=payload.get("period_label"),
                as_of=self.dated_value(
                    payload.get("as_of_raw"), evidence, normalized_date_source
                ),
                event_time=evidence.event_time,
                public_time=evidence.public_time,
                eligible_action_time=evidence.eligible_action_time,
                direction=payload.get("direction"),
                confidence=payload.get("confidence", 0.5),
                investment_relevance=payload.get("investment_relevance"),
                next_test=payload.get("next_test"),
                source_kind="structured_extraction",
                metadata={
                    "source_text_window": window,
                    "extraction_worker": True,
                    "object_subject_name": object_subject["subject_name"],
                    "relationship_to_primary_subject": object_subject["relationship"],
                    "primary_subject_type": subject_type,
                    "primary_subject_id": str(subject_id),
                },
            )
            await self.link_object_context(
                object_type="fundamental_metric",
                object_id=metric.id,
                object_subject=object_subject,
                primary_subject_type=subject_type,
                primary_subject_id=subject_id,
                payload=payload,
            )

        for payload in extracted["market_setup_signals"]:
            object_subject = await self.resolve_investment_object_subject(
                payload,
                default_subject_type=subject_type,
                default_subject_id=subject_id,
            )
            signal = await MarketSetupSignalService(self.session).create_signal(
                commit_transaction=False,
                signal_name=payload["signal_name"],
                signal_family=payload.get("signal_family"),
                subject_type=object_subject["subject_type"],
                subject_id=object_subject["subject_id"],
                entity_id=object_subject["entity_id"],
                security_id=object_subject["security_id"],
                ticker=object_subject["ticker"],
                raw_evidence_id=evidence.id,
                source_item_id=source_item.id,
                setup_context=payload.get("setup_context"),
                actual_context=payload.get("actual_context"),
                price_reaction=payload.get("price_reaction"),
                value_text=payload.get("value_text"),
                numeric_value=payload.get("numeric_value"),
                unit=payload.get("unit"),
                currency=payload.get("currency"),
                period_label=payload.get("period_label"),
                as_of=self.dated_value(
                    payload.get("as_of_raw"), evidence, normalized_date_source
                ),
                event_time=evidence.event_time,
                public_time=evidence.public_time,
                eligible_action_time=evidence.eligible_action_time,
                direction=payload.get("direction"),
                confidence=payload.get("confidence", 0.5),
                investment_relevance=payload.get("investment_relevance"),
                next_test=payload.get("next_test"),
                source_kind="structured_extraction",
                metadata={
                    "source_text_window": window,
                    "extraction_worker": True,
                    "object_subject_name": object_subject["subject_name"],
                    "relationship_to_primary_subject": object_subject["relationship"],
                    "primary_subject_type": subject_type,
                    "primary_subject_id": str(subject_id),
                },
            )
            await self.link_object_context(
                object_type="market_setup_signal",
                object_id=signal.id,
                object_subject=object_subject,
                primary_subject_type=subject_type,
                primary_subject_id=subject_id,
                payload=payload,
            )

        persisted_object_count = (
            processing_state.persisted_object_count
            + relationship_result["created"]
            + sum(
                len(extracted[key])
                for key in (
                    "events",
                    "facts",
                    "claims",
                    "fundamental_metrics",
                    "market_setup_signals",
                )
            )
        )
        all_submitted = processing.record_source_progress(
            processing_state,
            evidence,
            progress,
            persisted_object_count=persisted_object_count,
        )
        if not all_submitted:
            source_item.processing_status = "extraction_pending"
            await WatcherEvidenceService(self.session).record_source_pending(
                subject_id=subject_id,
                subject_type=subject_type,
                raw_evidence_id=evidence.id,
            )
            await self.session.commit()
            return {
                "subject_id": str(subject_id),
                "subject_type": subject_type,
                "subject_name": subject_name,
                "partial": True,
                "processing": processing.summary(processing_state),
            }

        watcher_trigger_count = await WatcherService(
            self.session
        ).evaluate_new_evidence(
            subject_id=subject_id,
            subject_type=subject_type,
            raw_evidence_id=evidence.id,
        )
        evidence.is_processed = True
        processing.record_extraction_completed(
            processing_state,
            investment_object_status="completed",
            persisted_object_count=persisted_object_count,
        )
        queued_refresh = (
            self.background_subject_refresh
            and (evidence.metadata_json or {}).get("trigger") == "publisher_feed_intake"
        )
        subject = {
            "subject_id": subject_id,
            "subject_type": subject_type,
            "subject_name": subject_name,
        }
        if queued_refresh:
            processing.queue_subject_refresh(processing_state, **subject)
        await self.session.commit()
        loop_result = (
            {**subject, "subject_id": str(subject_id)}
            if queued_refresh
            else await self.refresh_extracted_subject(
                evidence, persisted_object_count=persisted_object_count, **subject
            )
        )
        loop_result["watchers_triggered"] = watcher_trigger_count
        loop_result["processing"] = processing.summary(processing_state)
        loop_result["relationships"] = relationship_result
        return loop_result

    async def refresh_extracted_subject(
        self,
        evidence: RawEvidence,
        *,
        subject_id: UUID,
        subject_type: str,
        subject_name: str,
        persisted_object_count: int,
        defer_on_provider_failure: bool = False,
        assess_source: bool = True,
    ) -> dict[str, object]:
        await CoverageWorker(self.session).audit_subject_coverage(
            subject_id=subject_id,
            subject_type=subject_type,
            subject_name=subject_name,
            lead_evidence_id=(
                evidence.id
                if persisted_object_count
                and evidence.url
                and evidence.source_item_type != "conversation_turn"
                else None
            ),
        )
        if assess_source and evidence.source_item_type not in {
            "conversation_turn",
            "manual_note",
        }:
            await SourceLearningService(self.session).learn_from_source(
                source_id=evidence.source_id,
                subject_name=subject_name,
                subject_type=subject_type,
            )
        return await OperatingLoopService(self.session).refresh_subject(
            subject_id=subject_id,
            subject_type=subject_type,
            subject_name=subject_name,
            trigger_reason=f"new evidence arrived: {evidence.title or evidence.source_item_type}",
            raw_evidence_id=evidence.id,
            defer_on_provider_failure=defer_on_provider_failure,
        )

    @staticmethod
    def _extracted_knowledge_available_at(
        evidence: RawEvidence, recorded_at: datetime
    ) -> datetime:
        return knowledge_available_at(
            recorded_at,
            public_time=evidence.public_time,
            ingest_time=evidence.ingest_time,
        )

    async def persist_source_relationships(
        self,
        evidence: RawEvidence,
        source_item: SourceItem,
        text_content: str,
        payloads: list[dict],
        *,
        actor: str = "structured_relationship_extraction",
        source_window: dict | None = None,
        source_document: str | None = None,
    ) -> dict[str, int]:
        """Retain attributed assertions; lexical binding is not semantic verification.

        A relationship is a cited claim with subject/object role edges, rather
        than a timeless direct edge detached from its evidence lifecycle.
        """
        result = {"created": 0, "existing": 0, "rejected": 0}
        if (
            source_item.raw_evidence_id != evidence.id
            or source_item.processing_status
            not in {
                "processed",
                "processed_adjacent_context",
            }
        ):
            return {**result, "rejected": len(payloads)}
        await self.session.execute(
            select(SourceItem.id)
            .where(SourceItem.id == source_item.id)
            .with_for_update()
        )
        normalized_text = " ".join(text_content.split())
        source_type = await self.session.scalar(
            select(Source.source_type).where(Source.id == source_item.source_id)
        )
        directness = await EvidenceProcessingService(self.session).evidence_authority(
            evidence, source_type
        )
        audit = KnowledgeAuditService(self.session)
        pairs = []
        for payload in payloads:
            targets = payload.get("targets")
            if not isinstance(targets, list) or not targets:
                result["rejected"] += 1
                continue
            pairs.extend({**payload, "target": target} for target in targets)
        for payload in pairs:
            quote = " ".join(str(payload.get("supporting_quote") or "").split())
            predicate = str(payload.get("relationship_type") or "").strip()
            endpoints = [payload.get("source") or {}, payload.get("target") or {}]
            names = [
                " ".join(str(endpoint.get("name") or "").split())
                for endpoint in endpoints
            ]
            try:
                confidence = float(payload.get("confidence"))
            except (TypeError, ValueError):
                confidence = float("nan")
            valid = (
                bool(quote)
                and quote in normalized_text
                and re.fullmatch(r"[a-z][a-z0-9_]*", predicate) is not None
                and math.isfinite(confidence)
                and 0 <= confidence <= 1
                and names[0].casefold() != names[1].casefold()
                and all(
                    name
                    and not is_unusable_subject(name)
                    and re.search(
                        r"(?<!\w)" + re.escape(" ".join(name.split())) + r"(?!\w)",
                        normalized_text,
                        re.I,
                    )
                    and endpoint.get("subject_type") in {"entity", "theme"}
                    and (
                        endpoint.get("subject_type") == "theme"
                        or bool(endpoint.get("entity_type"))
                    )
                    for name, endpoint in zip(names, endpoints)
                )
            )
            if not valid:
                result["rejected"] += 1
                await audit.record_change(
                    node_type="raw_evidence",
                    node_id=evidence.id,
                    change_type="relationship_candidate_rejected",
                    actor=actor,
                    reason="The proposed relationship did not satisfy source binding or structural validation.",
                    source_type="source_item",
                    source_id=source_item.id,
                    metadata={
                        "admitted": False,
                        "source": payload.get("source"),
                        "target": payload.get("target"),
                        "relationship_type": predicate,
                        "supporting_quote": quote,
                    },
                )
                continue
            subjects = []
            for name, endpoint in zip(names, endpoints):
                subject_id = await self._get_or_create_subject(
                    name,
                    endpoint["subject_type"],
                    endpoint.get("entity_type"),
                    update_entity_type=False,
                )
                subjects.append((endpoint["subject_type"], subject_id))
            if subjects[0] == subjects[1]:
                result["rejected"] += 1
                continue
            statement = select(Claim).where(
                Claim.source_item_id == source_item.id,
                Claim.statement == quote,
                Claim.claim_type == f"relationship:{predicate}",
                Claim.is_deprecated.is_(False),
            )
            for role, (subject_type, subject_id) in zip(
                ("subject", "object"), subjects
            ):
                statement = statement.where(
                    select(Edge.id)
                    .where(
                        Edge.source_type == "claim",
                        Edge.source_id == Claim.id,
                        Edge.target_type == subject_type,
                        Edge.target_id == subject_id,
                        Edge.relationship_type == f"relationship_{role}",
                    )
                    .exists()
                )
            existing = (await self.session.scalars(statement.limit(1))).first()
            if existing is not None:
                available_at = self._extracted_knowledge_available_at(
                    evidence, existing.created_at
                )
                if (
                    existing.eligible_action_time is None
                    or existing.eligible_action_time < available_at
                ):
                    before = existing.eligible_action_time
                    existing.eligible_action_time = available_at
                    await audit.record_change(
                        node_type="claim",
                        node_id=existing.id,
                        change_type="availability_corrected",
                        actor=actor,
                        reason="An extracted relationship cannot be actionable before it was recorded.",
                        source_type="source_item",
                        source_id=source_item.id,
                        metadata={
                            "previous_eligible_action_time": (
                                before.isoformat() if before else None
                            ),
                            "eligible_action_time": available_at.isoformat(),
                        },
                    )
                result["existing"] += 1
                continue
            raw_date = " ".join(str(payload.get("event_time_raw") or "").split())
            date_bound = bool(raw_date) and raw_date in normalized_text
            event_time = self._event_time_from_payload(
                payload, evidence, normalized_text
            )
            # A historical relationship assertion has no forecast review deadline.
            valid_until = None
            temporal = assess_knowledge_time(
                quote,
                event_time=event_time,
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                valid_until=valid_until,
                item_type="claim",
            )
            recorded_at = datetime.now(UTC)
            available_at = self._extracted_knowledge_available_at(evidence, recorded_at)
            claim = Claim(
                statement=quote,
                claim_type=f"relationship:{predicate}",
                confidence=confidence,
                source_item_id=source_item.id,
                is_verified=False,
                promotion_eligible=False,
                tier="credible_interpretation",
                importance="medium",
                directness=directness,
                novelty=temporal.novelty,
                contradiction_role="neutral",
                event_time=event_time,
                public_time=evidence.public_time,
                ingest_time=evidence.ingest_time,
                created_at=recorded_at,
                eligible_action_time=available_at,
                valid_until=valid_until,
                target_horizon=payload.get("target_horizon") or "strategic",
            )
            self.session.add(claim)
            await self.session.flush()
            await audit.record_change(
                node_type="claim",
                node_id=claim.id,
                change_type="created",
                actor=actor,
                reason="Retained a source-attributed relationship assertion; not independently verified.",
                source_type="source_item",
                source_id=source_item.id,
                metadata={
                    "raw_evidence_id": str(evidence.id),
                    "source_passage": bind_source_passage(
                        payload,
                        claim.statement,
                        (
                            source_document
                            if source_document is not None
                            else text_content
                        ),
                        source_item=source_item,
                        window=source_window,
                    ),
                    "relationship_type": predicate,
                    "event_date_source_bound": date_bound,
                    "proposed_event_time_raw": payload.get("event_time_raw"),
                },
            )
            await self.edge_state.ensure_edge(
                source_type="claim",
                source_id=claim.id,
                target_type="source_item",
                target_id=source_item.id,
                relationship_type="extracted_from",
                properties={"origin": actor},
            )
            for role, (subject_type, subject_id), name in zip(
                ("subject", "object"), subjects, names
            ):
                await self.edge_state.ensure_edge(
                    source_type="claim",
                    source_id=claim.id,
                    target_type=subject_type,
                    target_id=subject_id,
                    relationship_type=f"relationship_{role}",
                    confidence=confidence,
                    reasoning=quote,
                    properties={
                        "origin": actor,
                        "predicate": predicate,
                        "source_item_id": str(source_item.id),
                        "subject_name": name,
                        "name_anchor_quote": re.search(
                            re.escape(name), normalized_text, re.I
                        ).group(0),
                    },
                )
            if not await source_already_claimed(
                self.session, source_item.source_id, claim.statement
            ):
                self.session.add(
                    SourceClaimRecord(
                        source_id=source_item.source_id,
                        claim_id=claim.id,
                        claim_time=claim.public_time or claim.ingest_time,
                        assessment="pending",
                    )
                )
                await self.session.flush()
            result["created"] += 1
        return result

    async def evidence_is_public(self, evidence) -> bool:
        """Whether this evidence's source is public material (#299)."""
        source_type = await self.session.scalar(
            select(Source.source_type).where(Source.id == evidence.source_id)
        )
        return source_type in PUBLIC_SOURCE_TYPES

    async def extract_source_relationships(
        self, title: str, text_content: str, *, public: bool = False
    ) -> list[dict]:
        """The same source-binding contract for a retained-source repair pass."""
        result = await call_llm_json(
            role="bulk",
            system_prompt=SOURCE_RELATIONSHIP_INSTRUCTIONS,
            user_prompt=f"Evidence title: {title}\n\nEvidence text:\n{text_content}",
            public=public,
            schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"relationships": RELATIONSHIPS_SCHEMA},
                "required": ["relationships"],
            },
        )
        return result.get("relationships", [])

    async def retained_source_text(
        self, evidence: RawEvidence, item: SourceItem
    ) -> tuple[str, str]:
        if evidence.raw_content_ref:
            try:
                return (await self.storage.get_object(evidence.raw_content_ref)).decode(
                    "utf-8"
                ), "stored_utf8_text"
            except FileNotFoundError:
                pass
        # A retained source excerpt is usable, but must not stand in for a full original.
        return item.extracted_text or "", "retained_extracted_text"

    async def reindex_source_relationships(
        self,
        evidence_id: UUID,
        *,
        apply: bool = False,
        retry_completed: bool = False,
    ) -> dict[str, object]:
        """Augment retained evidence without recreating existing extraction objects.

        Applying commits this operation; callers should use a dedicated session.
        A dry run rolls back only its savepoint and retains no assertion writes.
        """
        evidence = await self.session.get(RawEvidence, evidence_id)
        item = await self.session.scalar(
            select(SourceItem).where(SourceItem.raw_evidence_id == evidence_id)
        )
        base = {"evidence_id": str(evidence_id), "dry_run": not apply, "model_calls": 0}
        if evidence is None or item is None:
            return {**base, "status": "missing_evidence"}
        if evidence.source_item_type in {
            "conversation_turn",
            "source_feedback",
            "manual_note",
        } or (evidence.metadata_json or {}).get("origin") in {
            "agent_chat",
            "agent_reflection",
        }:
            return {**base, "status": "skipped_derived_origin"}
        if item.processing_status not in {"processed", "processed_adjacent_context"}:
            return {**base, "status": "source_not_eligible"}
        checkpoint = (evidence.metadata_json or {}).get("relationship_extraction") or {}
        if (
            not retry_completed
            and checkpoint.get("version") == SOURCE_RELATIONSHIP_EXTRACTOR_VERSION
            and checkpoint.get("status") in {"completed", "partial"}
        ):
            return {
                **base,
                "status": (
                    "partial_requires_review"
                    if checkpoint["status"] == "partial"
                    else "already_completed"
                ),
            }
        try:
            text_content, representation = await self.retained_source_text(
                evidence, item
            )
        except UnicodeDecodeError:
            return {**base, "status": "missing_source_text"}
        # Retained extracted_text is source text; a model-written summary is not.
        if not text_content.strip():
            return {**base, "status": "missing_source_text"}
        try:
            progress = prepare_source_text(
                text_content,
                checkpoint.get("source_text_state"),
                intent={
                    "title": evidence.title,
                    "extractor": "relationships",
                    "version": SOURCE_RELATIONSHIP_EXTRACTOR_VERSION,
                },
                representation=representation,
            )
            if not source_text_coverage(progress)["remaining_chars"]:
                return {
                    **base,
                    "status": "already_completed",
                    "source_text_coverage": source_text_coverage(progress),
                }
            window = next_source_window(
                text_content,
                progress,
                size=settings.EVIDENCE_EXTRACTION_WINDOW_CHARS,
                overlap=settings.EVIDENCE_EXTRACTION_OVERLAP_CHARS,
            )
        except SourceTextChanged:
            return {**base, "status": "source_changed"}
        window_text = text_content[window["input_start"] : window["end"]]
        try:
            extracted = {
                "relationships": await self.extract_source_relationships(
                    evidence.title or "Untitled evidence",
                    window_text,
                    public=await self.evidence_is_public(evidence),
                )
            }
        except Exception as exc:
            if not narrow_after_overrun(
                progress, exc, settings.EVIDENCE_EXTRACTION_WINDOW_CHARS
            ):
                raise
            coverage = source_text_coverage(progress)
            if apply:
                metadata = dict(evidence.metadata_json or {})
                metadata["relationship_extraction"] = {
                    **checkpoint,
                    "version": SOURCE_RELATIONSHIP_EXTRACTOR_VERSION,
                    "status": "source_text_partial",
                    "source_text_state": progress,
                    "source_text_coverage": coverage,
                    "actor": "source_relationship_backfill",
                    "recorded_at": datetime.now(UTC).isoformat(),
                }
                evidence.metadata_json = metadata
                await self.session.commit()
            return {
                **base,
                "model_calls": 1,
                "status": "window_narrowed",
                "source_text_coverage": coverage,
            }
        complete_source_window(progress, window, extracted)
        retain_new_outputs(extracted, progress)
        payloads = extracted["relationships"]
        coverage = source_text_coverage(progress)
        savepoint = await self.session.begin_nested()
        try:
            counts = await self.persist_source_relationships(
                evidence,
                item,
                window_text,
                payloads,
                actor="source_relationship_backfill",
                source_window=window,
                source_document=text_content,
            )
            rejected = int(checkpoint.get("rejected") or 0) + counts["rejected"]
            status = (
                "source_text_partial"
                if coverage["remaining_chars"]
                else "partial" if rejected else "completed"
            )
            if apply:
                metadata = dict(evidence.metadata_json or {})
                metadata["relationship_extraction"] = {
                    "version": SOURCE_RELATIONSHIP_EXTRACTOR_VERSION,
                    "status": status,
                    **counts,
                    "rejected": rejected,
                    "source_text_state": progress,
                    "source_text_coverage": coverage,
                    "actor": "source_relationship_backfill",
                    "recorded_at": datetime.now(UTC).isoformat(),
                }
                evidence.metadata_json = metadata
                await savepoint.commit()
                await self.session.commit()
            else:
                await savepoint.rollback()
            return {
                **base,
                "model_calls": 1,
                "status": status,
                "source_text_coverage": coverage,
                "assertion_groups": len(payloads),
                "candidates": sum(
                    len(payload.get("targets") or []) for payload in payloads
                ),
                "proposed_relationships": payloads,
                **counts,
            }
        except BaseException:
            if savepoint.is_active:
                await savepoint.rollback()
            raise

    async def reassess_evidence_relevance(self, evidence_id: UUID) -> dict[str, object]:
        evidence = await self.session.get(RawEvidence, evidence_id)
        if evidence is None:
            return {"reviewed": False, "reason": "evidence_not_found"}
        source_item = (
            await self.session.execute(
                select(SourceItem).where(SourceItem.raw_evidence_id == evidence_id)
            )
        ).scalar_one_or_none()
        if source_item is None:
            return {"reviewed": False, "reason": "source_item_not_found"}

        progress = None
        try:
            text_content, representation = await self.retained_source_text(
                evidence, source_item
            )
            if not text_content.strip():
                return {"reviewed": False, "reason": "source_text_unavailable"}
            metadata = evidence.metadata_json or {}
            progress = prepare_source_text(
                text_content,
                (metadata.get("relevance_text_review") or {}).get("source_text_state"),
                intent={
                    "title": evidence.title,
                    **{
                        key: metadata.get(key)
                        for key in (
                            "subject_name",
                            "subject_type",
                            "research_question",
                            "question_text",
                        )
                    },
                },
                representation=representation,
            )
            if not source_text_coverage(progress)["remaining_chars"]:
                return {
                    "reviewed": True,
                    "already_reviewed": True,
                    "source_text_coverage": source_text_coverage(progress),
                    "relevance_assessment": self._combined_relevance(
                        progress
                    ).as_metadata(),
                }
            window = next_source_window(
                text_content,
                progress,
                size=settings.EVIDENCE_EXTRACTION_WINDOW_CHARS,
                overlap=settings.EVIDENCE_EXTRACTION_OVERLAP_CHARS,
            )
            extracted = await self._extract_structured_data(
                evidence.title or "Untitled evidence",
                text_content[window["input_start"] : window["end"]],
                public=await self.evidence_is_public(evidence),
                target_context={
                    **metadata,
                    "source_text_window": {
                        **window,
                        "document_chars": len(text_content),
                    },
                },
            )
        except Exception as exc:
            if progress is not None and narrow_after_overrun(
                progress, exc, settings.EVIDENCE_EXTRACTION_WINDOW_CHARS
            ):
                review = dict(evidence.metadata_json or {})
                review["relevance_text_review"] = {
                    "source_text_state": progress,
                    "source_text_coverage": source_text_coverage(progress),
                }
                evidence.metadata_json = review
                await self.session.commit()
                return {
                    "reviewed": False,
                    "reason": "source_text_window_narrowed",
                    "source_text_coverage": source_text_coverage(progress),
                    "next_action": "Run the relevance review again: the answer "
                    "overran its length limit, so this document is now read in "
                    "smaller parts.",
                }
            return {
                "reviewed": False,
                "reason": "relevance_review_deferred",
                "detail": compact_exception_message(exc),
            }

        complete_source_window(progress, window, extracted)
        assessment = self._combined_relevance(progress)
        metadata = dict(evidence.metadata_json or {})
        coverage = source_text_coverage(progress)
        metadata["relevance_text_review"] = {
            "source_text_state": progress,
            "source_text_coverage": coverage,
        }
        evidence.metadata_json = metadata
        if coverage["remaining_chars"]:
            await self.session.commit()
            return {
                "reviewed": False,
                "reason": "source_text_partial",
                "source_text_coverage": coverage,
                "next_action": "Continue relevance review to inspect the remaining stored text; source-wide relevance has not changed.",
            }
        metadata["relevance_assessment"] = assessment.as_metadata()
        metadata["knowledge_promotion_status"] = (
            "eligible" if assessment.knowledge_eligible else "quarantined"
        )
        evidence.metadata_json = metadata

        deprecated = 0
        reextraction_required = False
        if assessment.knowledge_eligible:
            source_item.processing_status = assessment.processing_status
            if not assessment.target_supported:
                reextraction_required = True
                metadata["knowledge_promotion_status"] = "reextraction_required"
                evidence.metadata_json = metadata
                deprecated = await EvidenceRelevanceService(
                    self.session
                ).deprecate_source_derivatives(
                    evidence=evidence,
                    source_item=source_item,
                    assessment=assessment,
                    reason=(
                        "target not supported after relevance reassessment: "
                        f"{assessment.reason}"
                    ),
                    actor="evidence_relevance",
                )
            await KnowledgeAuditService(self.session).record_change(
                node_type="source_item",
                node_id=source_item.id,
                change_type="relevance_reviewed",
                reason=assessment.reason,
                actor="evidence_relevance",
                source_type="raw_evidence",
                source_id=evidence.id,
                metadata={"relevance_assessment": assessment.as_metadata()},
            )
        else:
            deprecated = await EvidenceRelevanceService(self.session).apply_quarantine(
                evidence=evidence,
                source_item=source_item,
                assessment=assessment,
            )
        await self.session.commit()
        return {
            "reviewed": True,
            "source_text_coverage": coverage,
            "evidence_id": str(evidence.id),
            "source_item_id": str(source_item.id),
            "relevance_assessment": assessment.as_metadata(),
            "quarantined": not assessment.knowledge_eligible,
            "deprecated_knowledge_count": deprecated,
            "reextraction_required": reextraction_required,
        }

    @staticmethod
    def _combined_relevance(progress: dict) -> EvidenceRelevanceAssessment:
        assessments = [
            EvidenceRelevanceAssessment.from_payload(value)
            for value in progress["assessments"]
        ]
        rank = {"irrelevant": 0, "uncertain": 1, "adjacent": 2, "relevant": 3}
        assessment = max(assessments, key=lambda value: rank[value.status])
        return EvidenceRelevanceAssessment(
            assessment.status,
            any(value.target_supported for value in assessments),
            assessment.reason,
            tuple(
                dict.fromkeys(
                    subject
                    for value in assessments
                    for subject in value.supported_subjects
                )
            ),
        )

    async def _resolve_knowledge_object_subject(
        self,
        payload: dict,
        *,
        default_subject_type: str,
        default_subject_id: UUID,
        default_subject_name: str,
    ) -> tuple[str, UUID, str]:
        subject_name = compact_text(payload.get("subject_name"), max_chars=120)
        subject_type = str(payload.get("subject_type") or default_subject_type)
        if subject_type not in {"entity", "theme"}:
            subject_type = default_subject_type
        if not subject_name:
            return default_subject_type, default_subject_id, default_subject_name

        normalized = normalize_subject_name(subject_name).casefold()
        default_normalized = normalize_subject_name(default_subject_name).casefold()
        if subject_type == default_subject_type and normalized == default_normalized:
            return default_subject_type, default_subject_id, default_subject_name

        subject_id = await self._get_or_create_subject(
            subject_name,
            subject_type,
            (
                payload.get("entity_type")
                or self._fallback_entity_type(subject_name, subject_name)
                if subject_type == "entity"
                else None
            ),
        )
        return subject_type, subject_id, subject_name

    async def _upsert_source_item(
        self,
        *,
        raw_evidence_id: UUID,
        source_id: UUID,
        extracted_text: str | None,
        summary: str,
        processing_status: str,
    ) -> SourceItem:
        stmt = (
            pg_insert(SourceItem)
            .values(
                raw_evidence_id=raw_evidence_id,
                source_id=source_id,
                extracted_text=extracted_text,
                summary=summary,
                processing_status=processing_status,
            )
            .on_conflict_do_update(
                index_elements=[SourceItem.raw_evidence_id],
                set_={
                    "source_id": source_id,
                    "extracted_text": extracted_text,
                    "summary": summary,
                    "processing_status": processing_status,
                },
            )
            .returning(SourceItem.id)
        )
        source_item_id = (await self.session.execute(stmt)).scalar_one()
        source_item = (
            await self.session.execute(
                select(SourceItem)
                .where(SourceItem.id == source_item_id)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        return source_item

    def structured_extraction_request(
        self,
        title: str,
        text_content: str,
        *,
        target_context: dict | None = None,
        public: bool = False,
    ) -> dict:
        """The reader's model request for one window of a document: the
        arguments ``call_llm_json`` receives. A connection check sends the same
        request (``connection_check_request``)."""
        fallback_subject = self._detect_subject(title, text_content)
        fallback_type = self._subject_type(fallback_subject, title)
        system_prompt = self._structured_extraction_system_prompt()
        target_context = target_context or {}
        target_subject = compact_text(target_context.get("subject_name"), max_chars=120)
        target_type = compact_text(target_context.get("subject_type"), max_chars=32)
        target_question = compact_text(
            target_context.get("research_question")
            or target_context.get("question_text"),
            max_chars=500,
        )
        open_discovery = (
            "This is open discovery. The headline is a source label, including headlines phrased as questions. "
            "Identify the subject, what it does, and any concrete business, market, policy or economic significance established by the text. "
            "Retain grounded indirect leads as adjacent context. Portfolio exposure requires separate evidence.\n"
            if not target_subject and not target_question
            else ""
        )
        user_prompt = (
            "Research intent is context to test, not evidence:\n"
            f"- intended subject: {target_subject or 'not specified'}"
            f" ({target_type or 'not specified'})\n"
            f"- intended question: {target_question or 'not specified'}\n"
            f"{open_discovery}"
            f"Fallback subject guess: {fallback_subject} ({fallback_type})\n"
            f"Source window coordinates (Unicode codepoints; preceding overlap is context): {target_context.get('source_text_window') or 'not supplied'}\n"
            "Extract only from the supplied window; unseen source text is not available.\n"
            f"Evidence title: {title}\n\n"
            f"Evidence text:\n{text_content}"
        )
        return {
            "role": "bulk",
            # Research intent (subject, question) is private research history.
            "public": public and not has_extraction_target(target_context),
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "schema": EXTRACTION_SCHEMA,
            "timeout_seconds": settings.EXTRACTION_LLM_TIMEOUT_SECONDS,
        }

    async def connection_check_request(self) -> dict | None:
        """The reader's request over a recent public document, for testing a
        model connection with real work rather than a one-line prompt.

        Over the 7 days to 2026-12-08 a one-line check passed and the next real
        request on the same connection failed 189 times of 453: the check was
        104 characters, real requests a median of about 15,900. Public material
        only, so any connection may receive it. None when nothing is stored."""
        document = (
            await self.session.execute(
                select(RawEvidence.display_title, SourceItem.extracted_text)
                .join(SourceItem, SourceItem.raw_evidence_id == RawEvidence.id)
                .join(Source, Source.id == RawEvidence.source_id)
                .where(
                    Source.source_type.in_(PUBLIC_SOURCE_TYPES),
                    func.length(SourceItem.extracted_text)
                    >= settings.EVIDENCE_EXTRACTION_WINDOW_CHARS // 2,
                )
                .order_by(RawEvidence.created_at.desc())
                .limit(1)
            )
        ).first()
        if document is None:
            return None
        title, text = document
        return self.structured_extraction_request(
            title or "Untitled evidence",
            text[: settings.EVIDENCE_EXTRACTION_WINDOW_CHARS],
            public=True,
        )

    async def _extract_structured_data(
        self,
        title: str,
        text_content: str,
        *,
        target_context: dict | None = None,
        public: bool = False,
    ) -> dict:
        fallback_subject = self._detect_subject(title, text_content)
        fallback_type = self._subject_type(fallback_subject, title)
        target_context = target_context or {}
        target_subject = compact_text(target_context.get("subject_name"), max_chars=120)
        # A local reasoning model reads a document as well at low effort.
        with reasoning_effort("low"):
            extracted = await call_llm_json(
                **self.structured_extraction_request(
                    title, text_content, target_context=target_context, public=public
                )
            )
        extracted["primary_subject"] = compact_text(
            extracted.get("primary_subject") or fallback_subject, max_chars=120
        )
        extracted["subject_type"] = extracted.get("subject_type") or fallback_type
        extracted["entity_type"] = extracted.get(
            "entity_type"
        ) or self._fallback_entity_type(
            extracted["primary_subject"],
            title,
        )
        extracted["summary"] = compact_text(
            extracted.get("summary") or title, max_chars=900
        )
        relevance = EvidenceRelevanceAssessment.from_payload(
            extracted.get("relevance_assessment")
        )
        unsupported_target = bool(target_subject and not relevance.target_supported)
        target_key = normalize_subject_name(target_subject).casefold()

        def names_target(name: str | None) -> bool:
            return normalize_subject_name(name).casefold() == target_key

        if unsupported_target and relevance.knowledge_eligible:
            conflicts = names_target(extracted["primary_subject"])
            relevance = EvidenceRelevanceAssessment(
                status="uncertain" if conflicts else "adjacent",
                target_supported=False,
                reason=(
                    "The extraction named the intended subject as primary while reporting "
                    "that the source does not support it. "
                    if conflicts
                    else "The source may contain adjacent context. "
                )
                + relevance.reason,
                supported_subjects=tuple(
                    name
                    for name in relevance.supported_subjects
                    if not names_target(name)
                ),
            )
        extracted["relevance_assessment"] = relevance.as_metadata()
        for field in (
            "relationships",
            "events",
            "facts",
            "claims",
            "fundamental_metrics",
            "market_setup_signals",
        ):
            extracted.setdefault(field, [])
        if not relevance.knowledge_eligible:
            extracted["relationships"] = []
            extracted["events"] = []
            extracted["facts"] = []
            extracted["claims"] = []
            extracted["fundamental_metrics"] = []
            extracted["market_setup_signals"] = []
        else:
            if unsupported_target:
                for field in (
                    "events",
                    "facts",
                    "claims",
                    "fundamental_metrics",
                    "market_setup_signals",
                ):
                    extracted[field] = [
                        item
                        for item in extracted[field]
                        if not any(
                            names_target(item.get(key))
                            for key in ("subject_name", "ticker")
                        )
                    ]
                relationships = []
                for item in extracted["relationships"]:
                    if names_target((item.get("source") or {}).get("name")):
                        continue
                    targets = [
                        endpoint
                        for endpoint in item.get("targets", [])
                        if not names_target(endpoint.get("name"))
                    ]
                    if targets:
                        relationships.append({**item, "targets": targets})
                extracted["relationships"] = relationships
            for key in ("events", "facts", "claims"):
                for payload in extracted[key]:
                    payload["subject_name"] = compact_text(
                        payload.get("subject_name") or extracted["primary_subject"],
                        max_chars=120,
                    )
                    payload["subject_type"] = (
                        payload.get("subject_type") or extracted["subject_type"]
                    )
                    payload["relationship_to_primary_subject"] = compact_text(
                        payload.get("relationship_to_primary_subject") or "direct",
                        max_chars=240,
                    )
        return extracted

    async def extract_investment_objects(
        self, title: str, text_content: str, *, public: bool = False
    ) -> dict:
        """Re-extract only source-dated investment objects from saved evidence.

        Historical reindexing deliberately does not recreate facts, claims, events,
        profiles, or conclusions. It reuses the live extraction definitions while
        keeping the write boundary in the backfill service.
        """
        extracted = await call_llm_json(
            role="bulk",
            system_prompt=(
                self._structured_extraction_system_prompt()
                + " For this historical reindexing pass, return only fundamental_metrics "
                "and market_setup_signals supported directly by the supplied evidence. "
                "Omit an object rather than filling a missing value from general knowledge. "
            ),
            user_prompt=f"Evidence title: {title}\n\nEvidence text:\n{text_content}",
            public=public,
            schema=INVESTMENT_OBJECT_SCHEMA,
        )
        return {
            "fundamental_metrics": extracted.get("fundamental_metrics", []),
            "market_setup_signals": extracted.get("market_setup_signals", []),
        }

    @staticmethod
    def _structured_extraction_system_prompt() -> str:
        return (
            SOURCE_RELATIONSHIP_INSTRUCTIONS
            + "Extract atomic market research objects from stored evidence for Prophet. "
            "Begin by assessing the supplied document itself against the stated research intent. The research title, intended "
            "subject, query, ticker, or fallback guess are context to test and are not evidence that the document supports them. "
            "When research intent is explicit, set relevance_assessment.status to relevant only when the document directly supports the intended subject or question; "
            "adjacent when it contains attributable investment context about another named subject; irrelevant when it does not "
            "materially address the intent; and uncertain when the available text cannot establish relevance. Set target_supported "
            "false when the intended subject is absent or unsupported. "
            "Never treat the source title as an operator question. When no intent is supplied, assess open discovery against the source-supported economic significance; "
            "retain adjacent evidence with a concrete relationship and no stronger implication than its source supports. "
            "A statement that the document omits the target is an extraction diagnostic and must not appear in facts or claims. For an "
            "irrelevant or uncertain document, return empty event, fact, claim, fundamental-metric, and market-setup arrays. "
            "Preserve the distinction between event, fact, and claim. "
            "For each event, fact and claim, provide supporting_quote as the smallest complete verbatim passage that preserves "
            "its attribution, negation, correction, conditions and time qualifiers. Never rewrite the quotation. "
            "Include enough verbatim context to distinguish repeated wording within the supplied window and preserve any forecast period; use null if unavailable. "
            "These quotations establish source location, not semantic verification. A correction, denial, quoted report or former role "
            "must not become an unqualified current fact. Keep corrections and the earlier assertion separately attributable. "
            "Summarize what the subject does, what changed, and the documented consequence. Keep the dates and measurement basis, "
            "including differences between operating measures and net results. Attribute reported claims in the summary. "
            "Facts should reflect stronger evidence than claims. "
            "When subject_type is entity, classify its entity_type with an accurate open-ended kind. "
            "Examples include company, person, organization, product, technology, index, commodity and currency. "
            "A product, an article title, an investment idea or a group of people must not be mislabeled as a company. "
            "Provide entity_type for secondary subjects too, rather than borrowing the primary subject's kind. "
            "Use tiers from this set only: hard_fact, strong_derived, credible_interpretation, weak_signal. "
            "For each claim, set claim_kind: forecast = it asserts something about the future that later "
            "evidence can confirm or refute (targets, predictions, expected outcomes); assessment = a judgment or "
            "opinion about the present (a valuation view, a quality judgment); reported_fact = it reports what "
            "someone did or said, or what is the case now (an announcement, who holds an office); "
            "conditional = it says what could or may happen under a condition without asserting that it will "
            "(risk factors, hypotheticals, safe-harbor and other disclaimers). "
            "For each claim, set claim_origin: source = the document's own author, publisher or issuer makes it "
            "(a company's release about itself, the outlet's own analysis); relayed = the document reports "
            "someone else's claim (an analyst, an official, another outlet). Set claimant to who makes a relayed "
            "claim, as the document names them, and null otherwise. "
            "For every event, fact and claim, use importance from: critical, high, medium, low, judged by whether the item could change an investment view "
            "of its subject: critical = would change a view or force action now (results against expectations, guidance "
            "changes, mergers or acquisitions, regulatory or legal action with financial consequence, insolvency, CEO or "
            "CFO changes); high = a material input to a view (large contracts, product or pricing economics, significant "
            "estimate revisions); medium = relevant context (routine updates, minor contracts, commentary); low = background "
            "(company descriptions, boilerplate, restated history). Most items in a document are medium or low; reserve "
            "critical for the few that would change a view. "
            "Use contradiction_role from: supports_consensus, contradicts_consensus, neutral, ambiguous. "
            "Crucially, identify the TIME HORIZON for every object:\n"
            "- 'tactical': Short-term noise, yesterday's news, Q3 guidance, current metrics. Decays quickly.\n"
            "- 'strategic': Multi-year targets, cycle views, major capital plans. Stable for 1-3 years.\n"
            "- 'visionary': Permanent thesis anchors, long-term projections (e.g. AGI 2040, Mars colony). These stay relevant forever regardless of age.\n"
            "Copy the exact target date or period phrase from the source into valid_until_raw and copy the exact observation date into as_of_raw. "
            "For every event, fact, and claim, set event_time_raw to the actual underlying event or assertion date only when "
            "the evidence states or directly implies it (e.g. an earnings report on June 24, 2026); otherwise use null. "
            "A year, fiscal quarter, or other reporting period is not an event date. Keep the period in the statement and do not invent a day for it. "
            "Do not use the article publication date or ingestion time as event_time_raw. For facts and claims, set "
            "valid_until_raw only when the evidence states a deadline, forecast target, or period after which the assertion "
            "can be outcome-tested; otherwise use null. Historical quotations and old metrics must retain their original "
            "period and must never be labeled as current merely because they were ingested today. "
            "For earnings, guidance, deals, announcements, or other market events, do not collapse the source into a generic event node. "
            "When present, extract separate facts or claims for the pre-event expectation/hurdle, actual result or deal terms, "
            "price reaction, analyst estimate or guidance revisions, investor positioning, market sentiment, institutional or ownership flows, "
            "peer read-through, and portfolio-relevant transmission mechanism. "
            "When evidence states concrete company metrics, preserve them as source-dated facts or claims with metric name, value, "
            "unit, fiscal period or as-of date, source context, and the stated or implied investment relevance. "
            "Metric families include valuation, profitability, growth, margins, balance-sheet debt/leverage, liquidity, "
            "interest coverage, dilution, capital intensity, estimate revisions, competitive positioning, peer comparisons, "
            "and sector-specific operating KPIs; this is an illustrative ontology, not a closed checklist, so keep any "
            "company- or industry-specific metric that helps explain demand, supply, margins, financing, valuation, or timing. "
            "When the source materially describes a business model, preserve source-backed facts and claims about who pays, the value "
            "delivered, revenue and cost drivers, customer or supplier dependencies, reinvestment needs, and where value is captured. "
            "Likewise preserve material externalities or second-order effects only when the source supports a concrete transmission route "
            "to demand, cost, regulation, reputation, stakeholder behavior, or valuation; do not invent or moralize them. "
            "Also return those concrete measurements in fundamental_metrics so they become first-class source-dated records. "
            "For every metric and market-setup signal, identify the actual measured subject in subject_name and ticker when available, "
            "and describe its open-ended relationship_to_primary_subject. Do not attach a peer, index, sector, or macro measurement "
            "to the primary company merely because it appeared in research about that company. "
            "When a source provides material investment objects for multiple named subjects, cover each named subject before adding "
            "secondary detail for any one subject. Rank objects by source materiality and portfolio relevance rather than source order. "
            "For every event, fact, and claim, identify the actual subject supported by that individual object in subject_name and "
            "subject_type, and explain its relationship_to_primary_subject. Do not attach an object to the research target merely "
            "because the search was run for that target. "
            "metric_name and metric_family are open-ended labels, not fixed enums. Only include a metric when the source provides "
            "a concrete value or clearly stated measurement; never invent a number. State why it matters and the next falsifiable check. "
            "Do not transcribe a financial table row by row: from a table, extract the headline results and the figures that change "
            "a view (guidance, segment results, adjusted or non-GAAP measures, operating measures such as units or customers). "
            "Return pre-event expectations, investor hurdles, positioning, sentiment, implied moves, ownership/flow context, actual result, "
            "and price reaction in market_setup_signals when present. signal_name and signal_family are also open-ended. Preserve the "
            "difference between what the market expected and what happened; omit the signal when the source does not support it. "
            "Explain your reasoning for the horizon in horizon_reasoning. "
            "DO NOT extract obvious or purely internal system/portfolio telemetry. "
            "Facts and claims must focus purely on external market reality, fundamentals, events, qualitative research, and analysis. "
            "Keep arrays bounded and avoid duplicates."
        )

    @staticmethod
    def _event_time_from_payload(
        payload: dict, evidence: RawEvidence, normalized_source: str
    ) -> datetime | None:
        reference_time = (
            evidence.public_time or evidence.ingest_time or datetime.now(UTC)
        )
        return ExtractionWorker._source_calendar_time(
            payload.get("event_time_raw"), normalized_source, reference_time
        )

    @staticmethod
    def _source_calendar_time(
        value: str | None, normalized_source: str, reference_time: datetime
    ) -> datetime | None:
        phrase = " ".join(value.split()) if isinstance(value, str) else ""
        if not phrase or phrase not in normalized_source:
            return None
        return parse_explicit_calendar_datetime(phrase, reference_time=reference_time)

    @staticmethod
    def _valid_until_from_payload(
        payload: dict,
        evidence: RawEvidence,
        normalized_source: str,
    ) -> datetime | None:
        reference_time = (
            evidence.public_time or evidence.ingest_time or datetime.now(UTC)
        )
        explicit = ExtractionWorker._source_calendar_time(
            payload.get("valid_until_raw"), normalized_source, reference_time
        )
        if explicit is not None:
            return explicit
        # The model's own reading of the claim outranks the wording heuristic:
        # a reported fact, an assessment or a conditional statement names no
        # forecast period, even when it says "expected" ("cooler than expected
        # in October") or "could" ("could miss its 2027 targets").
        if payload.get("claim_kind") in ("reported_fact", "assessment", "conditional"):
            return None

        def forecast_end(text: str) -> datetime | None:
            return infer_forecast_period_end(
                text, reference_time=reference_time
            ) or infer_expired_forecast_time(text, reference_time=reference_time)

        statement = " ".join((payload.get("statement") or "").split())
        due_at = forecast_end(statement)
        if due_at is None or statement in normalized_source:
            return due_at
        quote = " ".join((payload.get("supporting_quote") or "").split())
        return (
            due_at
            if quote and quote in normalized_source and forecast_end(quote) == due_at
            else None
        )

    def _fallback_structured_data(self, title: str, text_content: str) -> dict:
        fallback_subject = self._detect_subject(title, text_content)
        fallback_type = self._subject_type(fallback_subject, title)
        excerpt = compact_text(text_content.strip(), max_chars=700) or compact_text(
            title, max_chars=300
        )
        summary = (
            excerpt
            if excerpt
            else f"Prophet stored this evidence for {fallback_subject}, but structured extraction could not complete."
        )
        return {
            "relevance_assessment": {
                "status": "uncertain",
                "target_supported": False,
                "reason": "Structured extraction did not complete, so relevance could not be established.",
                "supported_subjects": [],
            },
            "primary_subject": compact_text(fallback_subject, max_chars=120),
            "subject_type": fallback_type,
            "entity_type": (
                self._fallback_entity_type(fallback_subject, title)
                if fallback_type == "entity"
                else None
            ),
            "summary": summary,
            "relationships": [],
            "events": [],
            "facts": [],
            "claims": [],
            "fundamental_metrics": [],
            "market_setup_signals": [],
        }

    @staticmethod
    def dated_value(
        value: str | None, evidence: RawEvidence, normalized_source: str
    ) -> datetime | None:
        if not value:
            return evidence.public_time or evidence.event_time
        reference_time = (
            evidence.public_time or evidence.ingest_time or datetime.now(UTC)
        )
        return ExtractionWorker._source_calendar_time(
            value, normalized_source, reference_time
        )

    async def resolve_investment_object_subject(
        self,
        payload: dict,
        *,
        default_subject_type: str,
        default_subject_id: UUID,
    ) -> dict[str, object]:
        subject_name = compact_text(payload.get("subject_name"), max_chars=120) or None
        ticker = compact_text(payload.get("ticker"), max_chars=32)
        ticker = ticker.upper() if ticker else None
        relationship = (
            compact_text(payload.get("relationship_to_primary_subject"), max_chars=120)
            or "direct"
        )
        security = None
        entity = None
        if ticker:
            row = (
                await self.session.execute(
                    select(Security, Entity)
                    .join(Entity, Security.entity_id == Entity.id)
                    .where(Security.ticker.ilike(ticker), Security.is_active.is_(True))
                    .limit(1)
                )
            ).first()
            if row is not None:
                security, entity = row
        if entity is None and subject_name:
            entity = (
                await self.session.execute(
                    select(Entity).where(Entity.name.ilike(subject_name)).limit(1)
                )
            ).scalar_one_or_none()
            if entity is not None:
                security = (
                    await self.session.execute(
                        select(Security)
                        .where(
                            Security.entity_id == entity.id,
                            Security.is_active.is_(True),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
        if entity is not None:
            return {
                "subject_type": "entity",
                "subject_id": entity.id,
                "entity_id": entity.id,
                "security_id": security.id if security is not None else None,
                "ticker": ticker
                or (security.ticker.upper() if security is not None else None),
                "subject_name": entity.name,
                "relationship": relationship,
            }
        if subject_name or ticker:
            return {
                "subject_type": "portfolio",
                "subject_id": None,
                "entity_id": None,
                "security_id": None,
                "ticker": ticker,
                "subject_name": subject_name,
                "relationship": relationship,
            }
        return {
            "subject_type": default_subject_type,
            "subject_id": default_subject_id,
            "entity_id": (
                default_subject_id if default_subject_type == "entity" else None
            ),
            "security_id": None,
            "ticker": None,
            "subject_name": None,
            "relationship": relationship,
        }

    async def link_object_context(
        self,
        *,
        object_type: str,
        object_id: UUID,
        object_subject: dict[str, object],
        primary_subject_type: str,
        primary_subject_id: UUID,
        payload: dict,
    ) -> None:
        if (
            object_subject.get("subject_type") == primary_subject_type
            and object_subject.get("subject_id") == primary_subject_id
        ):
            return
        await self.edge_state.ensure_edge(
            source_type=object_type,
            source_id=object_id,
            target_type=primary_subject_type,
            target_id=primary_subject_id,
            relationship_type="context_for",
            confidence=max(0.0, min(1.0, float(payload.get("confidence", 1.0)))),
            reasoning=payload.get("investment_relevance")
            or payload.get("relationship_to_primary_subject"),
            properties={
                "origin": "structured_extraction",
                "relationship_to_primary_subject": payload.get(
                    "relationship_to_primary_subject"
                ),
                "object_subject_name": object_subject.get("subject_name"),
                "object_ticker": object_subject.get("ticker"),
            },
        )

    def _detect_subject(self, title: str, text_content: str) -> str:
        title_stub = title.rsplit(".", 1)[0].replace("_", " ").strip()
        if title_stub and title_stub.lower() not in {
            "untitled evidence",
            "manual note",
        }:
            cleaned = normalize_subject_name(title_stub)
            if not is_unusable_subject(cleaned):
                return cleaned[:120]
        match = CAPITALIZED_PHRASE_RE.search(text_content)
        if match:
            cleaned = normalize_subject_name(match.group(1))
            if not is_unusable_subject(cleaned):
                return cleaned
        return _UNCLASSIFIED_SUBJECT

    def _subject_type(self, subject_name: str, title: str) -> str:
        lowered = f"{subject_name} {title}".lower()
        if subject_name == _UNCLASSIFIED_SUBJECT:
            return "theme"
        if is_topic_subject_name(subject_name):
            return "theme"
        if any(
            keyword in lowered
            for keyword in ["theme", "macro", "inflation", "rates", "ai"]
        ):
            return "theme"
        return "entity"

    def _fallback_entity_type(self, subject_name: str, title: str) -> str:
        lowered = f"{subject_name} {title}".lower()
        if any(
            keyword in lowered
            for keyword in [
                "sec",
                "bulletin",
                "staff",
                "department",
                "commission",
                "ministry",
                "agency",
            ]
        ):
            return "organization"
        if any(
            keyword in lowered
            for keyword in [
                "analyst",
                "ceo",
                "founder",
                "chair",
                "john ",
                "tim ",
                "cathie ",
                "tom lee",
                "elon ",
            ]
        ):
            return "person"
        if any(
            keyword in lowered
            for keyword in ["index", "s&p", "nasdaq", "dow jones", "benchmark"]
        ):
            return "index"
        if any(
            keyword in lowered
            for keyword in ["usd", "eur", "currency", "yen", "dollar"]
        ):
            return "currency"
        if any(
            keyword in lowered for keyword in ["gold", "silver", "oil", "commodity"]
        ):
            return "commodity"
        return "company"

    async def _get_or_create_subject(
        self,
        subject_name: str,
        subject_type: str,
        entity_type: str | None = None,
        *,
        update_entity_type: bool = True,
    ) -> UUID:
        # Clean internal run-label prefixes before anything touches the entity table.
        cleaned = normalize_subject_name(subject_name)
        if is_unusable_subject(cleaned):
            # Funnel noise into one shared bucket instead of spawning a new junk row.
            cleaned = _UNCLASSIFIED_SUBJECT
            subject_type = "theme"
        subject_name = cleaned
        # Documents are read side by side. Two that name the same new subject
        # would each find it missing and add it; one at a time, the second
        # finds the first's. Held until this document's next save.
        await self.session.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtext(
                        f"{'theme' if subject_type == 'theme' else 'entity'}:"
                        f"{subject_name}"
                    )
                )
            )
        )

        if subject_type == "theme":
            theme = (
                await self.session.execute(
                    select(Theme).where(Theme.name == subject_name).limit(1)
                )
            ).scalar_one_or_none()
            if theme:
                return theme.id
            theme = Theme(name=subject_name, status="active")
            self.session.add(theme)
            await self.session.flush()
            return theme.id

        security = await SecurityCatalogService(
            self.session
        ).resolve_issuer_symbol_label(subject_name)
        if security is not None:
            return security.entity_id

        kind = entity_type or self._fallback_entity_type(subject_name, subject_name)
        # A listed company first: a record that merely shares this spelling is
        # a duplicate cleanup will merge into it, so evidence goes there now.
        listed = await self._listed_company_for(subject_name, kind)
        if listed is not None:
            return listed
        entity = (
            await self.session.execute(
                select(Entity).where(Entity.name == subject_name).limit(1)
            )
        ).scalar_one_or_none()
        if entity:
            if (
                update_entity_type
                and entity.entity_type == "company"
                and kind != "company"
                and not self._is_listed(entity.id)
            ):
                # A listed company is a company whatever one mention calls it.
                entity.entity_type = kind
            return entity.id
        entity = Entity(name=subject_name, entity_type=kind)
        self.session.add(entity)
        await self.session.flush()
        return entity.id

    async def _listed_company_for(self, name: str, kind: str | None) -> UUID | None:
        """The listed company this name already denotes, by the cleanup's own rule.

        Entity cleanup merges a new record into a listed company when the two
        are the same kind and the names match. Filing the evidence there in
        the first place keeps it on the company now, rather than on a duplicate
        until the next cleanup run, which then recreated the same duplicate.
        """
        from investos.services.entity_hygiene import EntityHygieneService

        if self._listed_companies is None:
            catalog = await EntityHygieneService(
                self.session
            )._canonical_security_entities()
            self._listed_companies = EntityHygieneService._index_canonical_companies(
                catalog
            )
        target = EntityHygieneService._duplicate_entity_target_name(
            name, self._listed_companies
        )
        if target is None or not EntityHygieneService._same_kind(
            kind, target["entity"].entity_type
        ):
            return None
        return target["entity_id"]

    def _is_listed(self, entity_id: UUID) -> bool:
        return (
            self._listed_companies is not None
            and entity_id in self._listed_companies.entity_ids
        )

    async def _ensure_profile(
        self, subject_type: str, subject_id: UUID, summary: str
    ) -> None:
        profile = (
            await self.session.execute(
                select(Profile)
                .where(
                    Profile.subject_type == subject_type,
                    Profile.subject_id == subject_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if profile is None:
            profile = Profile(
                subject_type=subject_type,
                subject_id=subject_id,
                executive_summary=summary,
            )
            self.session.add(profile)
        elif not (profile.executive_summary or "").strip():
            await self.session.execute(
                update(Profile)
                .where(
                    Profile.id == profile.id,
                    or_(
                        Profile.executive_summary.is_(None),
                        func.trim(Profile.executive_summary) == "",
                    ),
                )
                .values(executive_summary=summary)
                .execution_options(synchronize_session="fetch")
            )
        await self.session.flush()
