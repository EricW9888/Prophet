from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from investos.models.coverage import UnresolvedQuestion
from investos.models.entity import Security
from investos.models.fundamental import FundamentalMetric
from investos.models.market_setup import MarketSetupSignal
from investos.services.artifact_hygiene import label_from_profile_texts
from investos.services.entity_hygiene import EntityHygieneService
from investos.services.ingestion import FetchedUrlDocument
from investos.services.integrity import IntegrityService
from investos.services.research import ResearchSearchResult, ResearchService
from investos.services.review import ReviewService
from investos.services.theme_hygiene import ThemeHygieneService
from investos.workers.extraction import (
    EXTRACTION_SCHEMA,
    ExtractionWorker,
    is_topic_subject_name,
    is_unusable_subject,
    normalize_subject_name,
)


def test_normalize_search_query_strips_recursive_research_wrappers():
    assert ResearchService._normalize_search_query(
        "Research on Research on Unclassified Research: What additional evidence would materially strengthen the current view?"
    ).startswith("Unclassified Research")


def test_extraction_schema_requires_document_relevance_and_actual_subjects():
    assert "relevance_assessment" in EXTRACTION_SCHEMA["required"]
    relevance = EXTRACTION_SCHEMA["properties"]["relevance_assessment"]
    assert set(relevance["required"]) == set(relevance["properties"])
    for object_type in ("events", "facts", "claims"):
        item_schema = EXTRACTION_SCHEMA["properties"][object_type]["items"]
        assert "subject_name" in item_schema["required"]
        assert "subject_type" in item_schema["required"]
        assert "relationship_to_primary_subject" in item_schema["required"]


async def test_irrelevant_near_match_cannot_promote_absence_as_tesla_fact(
    monkeypatch,
):
    async def fake_call_llm_json(**_kwargs):
        return {
            "relevance_assessment": {
                "status": "irrelevant",
                "target_supported": False,
                "reason": "The report is about a 2012 Ford recall and does not cover Tesla.",
                "supported_subjects": ["Ford Motor Company"],
            },
            "primary_subject": "Ford Motor Company",
            "subject_type": "entity",
            "entity_type": "company",
            "summary": "A 2012 Ford recall report.",
            "events": [],
            "facts": [
                {
                    "subject_name": "Tesla",
                    "subject_type": "entity",
                    "relationship_to_primary_subject": "absent",
                    "statement": "The document contains zero mentions of Tesla.",
                    "fact_type": "absence",
                    "confidence": 0.98,
                    "tier": "hard_fact",
                    "importance": "critical",
                    "contradiction_role": "contradicts_consensus",
                    "event_time_raw": None,
                    "target_horizon": "strategic",
                    "horizon_reasoning": "Not applicable.",
                    "valid_until_raw": None,
                }
            ],
            "claims": [],
            "fundamental_metrics": [],
            "market_setup_signals": [],
        }

    monkeypatch.setattr("investos.workers.extraction.call_llm_json", fake_call_llm_json)
    worker = ExtractionWorker.__new__(ExtractionWorker)

    result = await worker._extract_structured_data(
        "Research on TSLA recall PE 23-019",
        "PE12-019 concerns a 2012 Ford vehicle recall.",
        target_context={
            "subject_name": "TSLA · Tesla",
            "subject_type": "entity",
            "research_question": "What does PE 23-019 establish about Tesla?",
        },
    )

    assert result["relevance_assessment"]["status"] == "irrelevant"
    assert result["relevance_assessment"]["target_supported"] is False
    assert result["facts"] == []
    assert result["claims"] == []
    assert result["events"] == []


async def test_adjacent_evidence_keeps_its_supported_subject_without_target_attachment(
    monkeypatch,
):
    async def fake_call_llm_json(**_kwargs):
        return {
            "relevance_assessment": {
                "status": "relevant",
                "target_supported": False,
                "reason": "The report supports Ford, not Tesla.",
                "supported_subjects": ["Ford Motor Company"],
            },
            "primary_subject": "Ford Motor Company",
            "subject_type": "entity",
            "entity_type": "company",
            "summary": "Ford recall context.",
            "events": [],
            "facts": [
                {
                    "subject_name": "Ford Motor Company",
                    "subject_type": "entity",
                    "relationship_to_primary_subject": "direct",
                    "statement": "Ford issued the recall described by PE12-019.",
                    "fact_type": "regulatory",
                    "confidence": 0.9,
                    "tier": "hard_fact",
                    "importance": "medium",
                    "contradiction_role": "neutral",
                    "event_time_raw": "2012-11-30",
                    "target_horizon": "tactical",
                    "horizon_reasoning": "Historical recall event.",
                    "valid_until_raw": None,
                }
            ],
            "claims": [],
            "fundamental_metrics": [],
            "market_setup_signals": [],
        }

    monkeypatch.setattr("investos.workers.extraction.call_llm_json", fake_call_llm_json)
    worker = ExtractionWorker.__new__(ExtractionWorker)

    result = await worker._extract_structured_data(
        "Research on Tesla",
        "A report about Ford Motor Company.",
        target_context={"subject_name": "Tesla", "subject_type": "entity"},
    )

    assert result["relevance_assessment"]["status"] == "adjacent"
    assert result["facts"][0]["subject_name"] == "Ford Motor Company"
    assert result["facts"][0]["relationship_to_primary_subject"] == "direct"


def test_extraction_prompt_treats_absence_as_diagnostic_not_market_knowledge():
    prompt = ExtractionWorker._structured_extraction_system_prompt()

    assert "context to test" in prompt
    assert "must not appear in facts or claims" in prompt
    assert "actual subject supported by that individual object" in prompt


async def test_untargeted_source_headline_is_not_a_research_question(monkeypatch):
    call = AsyncMock(
        return_value={
            "primary_subject": "Example Retailer",
            "subject_type": "entity",
            "summary": "A reported supplier dispute at a discount retailer.",
        }
    )
    monkeypatch.setattr("investos.workers.extraction.call_llm_json", call)
    worker = ExtractionWorker.__new__(ExtractionWorker)
    title = "What is going on with Example Retailer?"
    await worker._extract_structured_data(title, "A creditor restricted store funding.")
    prompt = call.await_args.kwargs["user_prompt"]
    assert "intended question: not specified" in prompt
    assert f"Evidence title: {title}" in prompt
    assert "open discovery" in prompt
    await worker._extract_structured_data(
        title,
        "A creditor restricted store funding.",
        target_context={
            "research_question": "Which suppliers will be paid?",
        },
    )
    prompt = call.await_args.kwargs["user_prompt"]
    assert "intended question: Which suppliers will be paid?" in prompt
    assert "open discovery" not in prompt


async def test_research_continues_after_irrelevant_top_result(monkeypatch):
    evidence_ids = [uuid4(), uuid4()]
    session = MagicMock()
    session.commit = AsyncMock()
    service = ResearchService(session)
    service._find_recent_duplicate_research = AsyncMock(return_value=None)
    service._update_discovery_outcome = AsyncMock()
    service._append_usage_log = MagicMock()
    service._log_research_action = MagicMock()
    service._discover = AsyncMock(
        return_value=ResearchSearchResult(
            searched=True,
            reason="ok",
            query="TSLA PE 23-019",
            results=[
                {"url": "https://example.com/pe12-019", "title": "PE12-019"},
                {"url": "https://example.com/pe23-019", "title": "PE23-019"},
            ],
            request_id="test-request",
            provider="searxng",
            provider_attempts=[],
            variants_tried=["TSLA PE 23-019"],
            observation_ids_by_url={},
        )
    )
    service.ingestion.fetch_url_document = AsyncMock(
        side_effect=[
            FetchedUrlDocument(
                content="A Ford recall report.",
                url="https://example.com/pe12-019",
                canonical_url="https://example.com/pe12-019",
                title=None,
            ),
            FetchedUrlDocument(
                content="A Tesla report.",
                url="https://example.com/pe23-019",
                canonical_url="https://example.com/pe23-019",
                title=None,
            ),
        ]
    )
    service.ingestion.ingest_text = AsyncMock(
        side_effect=[SimpleNamespace(id=item) for item in evidence_ids]
    )
    service.source_learning.get_or_create_source_for_url = AsyncMock(
        return_value=SimpleNamespace(
            source=SimpleNamespace(id=uuid4()),
            inferred_type="web_research",
        )
    )

    class FakeExtractionWorker:
        calls = 0

        def __init__(self, _session):
            pass

        async def process_evidence(self, _evidence_id):
            self.__class__.calls += 1
            if self.__class__.calls == 1:
                return {
                    "quarantined": True,
                    "relevance_assessment": {"status": "irrelevant"},
                }
            return {
                "quarantined": False,
                "relevance_assessment": {"status": "relevant"},
            }

    monkeypatch.setattr(
        "investos.services.research.configured_research_providers",
        lambda _settings: ["searxng"],
    )
    monkeypatch.setattr(
        "investos.services.research.ExtractionWorker", FakeExtractionWorker
    )

    result = await service._search_and_ingest(
        query="TSLA PE 23-019",
        title="Tesla recall research",
        source_item_type="web_research",
        metadata_json={"subject_name": "Tesla", "subject_type": "entity"},
        process_after_ingest=True,
    )

    assert FakeExtractionWorker.calls == 2
    assert result.started is True
    assert result.reason == "ok"
    assert result.evidence_id == evidence_ids[1]
    outcomes = [
        call.kwargs["outcome"]
        for call in service._update_discovery_outcome.await_args_list
    ]
    assert "rejected_irrelevant" in outcomes


async def test_research_activity_preserves_explicit_extraction_retry_state(monkeypatch):
    evidence_id = uuid4()
    session = MagicMock()
    session.commit = AsyncMock()
    service = ResearchService(session)
    service._find_recent_duplicate_research = AsyncMock(return_value=None)
    service._update_discovery_outcome = AsyncMock()
    service._append_usage_log = MagicMock()
    service._log_research_action = MagicMock()
    service._discover = AsyncMock(
        return_value=ResearchSearchResult(
            searched=True,
            reason="ok",
            query="Example company filing",
            results=[
                {
                    "url": "https://example.com/filing",
                    "title": "Example filing",
                }
            ],
            request_id="test-request",
            provider="searxng",
            provider_attempts=[],
            variants_tried=["Example company filing"],
            observation_ids_by_url={},
        )
    )
    service.ingestion.fetch_url_document = AsyncMock(
        return_value=FetchedUrlDocument(
            content="A directly attributable company filing.",
            url="https://example.com/filing",
            canonical_url="https://example.com/filing",
            title=None,
        )
    )
    service.ingestion.ingest_text = AsyncMock(
        return_value=SimpleNamespace(id=evidence_id)
    )
    service.source_learning.get_or_create_source_for_url = AsyncMock(
        return_value=SimpleNamespace(
            source=SimpleNamespace(id=uuid4()),
            inferred_type="official",
        )
    )

    class FakeExtractionWorker:
        def __init__(self, _session):
            pass

        async def process_evidence(self, _evidence_id):
            return {
                "deferred": True,
                "processing": {
                    "extraction_status": "retry_scheduled",
                    "next_extraction_attempt_at": "2026-09-09T12:00:00+00:00",
                },
            }

    monkeypatch.setattr(
        "investos.services.research.configured_research_providers",
        lambda _settings: ["searxng"],
    )
    monkeypatch.setattr(
        "investos.services.research.ExtractionWorker", FakeExtractionWorker
    )

    result = await service._search_and_ingest(
        query="Example company filing",
        title="Example filing",
        source_item_type="web_research",
        metadata_json={"subject_name": "Example Co.", "subject_type": "entity"},
        process_after_ingest=True,
    )

    assert result.started is False
    assert result.reason == "retry_scheduled"
    service._update_discovery_outcome.assert_awaited_with(
        None,
        outcome="retry_scheduled",
        evidence_id=evidence_id,
        error=None,
    )
    activity = service._log_research_action.call_args.kwargs
    assert activity["status"] == "retry_scheduled"
    assert activity["metadata_json"]["processing"]["extraction_status"] == (
        "retry_scheduled"
    )


def test_artifact_research_query_detection_blocks_recursive_internal_questions():
    assert ResearchService._is_artifact_research_query(
        "What additional evidence would materially strengthen the current view on Research on Unclassified Research?"
    )
    assert ResearchService._is_artifact_research_query(
        "Research on Research on Research on Unclassified Research: strongest counter-argument"
    )


def test_artifact_research_query_detection_allows_real_holding_questions():
    assert not ResearchService._is_artifact_research_query(
        "Can MEMA hit 26% CAGR over the long run?"
    )
    assert not ResearchService._is_artifact_subject_name("MEMA · Memory Alpha Corp.")


def test_internal_missing_classes_questions_are_artifacts():
    question = "What is the expected performance of the model on the missing classes?"
    assert IntegrityService.is_artifact_text(question)
    assert ResearchService._is_artifact_research_query(question)
    assert ReviewService._is_artifact_question(question)


def test_lineage_signature_metadata_is_versioned_idempotent_and_preserves_fields():
    text = " ".join(
        f"memory demand pricing supply margin cycle evidence token {index}"
        for index in range(30)
    )

    metadata = IntegrityService.lineage_signature_metadata(
        {"existing": "preserved"}, text
    )

    assert metadata is not None
    assert metadata["existing"] == "preserved"
    assert metadata["lineage_signature_version"] == 1
    assert metadata["lineage_signature_status"] == "ready"
    assert len(metadata["near_duplicate_signature"]) == 16
    assert IntegrityService.lineage_signature_metadata(metadata, text) is None


def test_lineage_signature_metadata_checkpoints_short_and_malformed_legacy_rows():
    metadata = IntegrityService.lineage_signature_metadata(
        {"lineage_signature_version": "bad"}, "short evidence"
    )
    assert metadata is not None
    assert metadata["lineage_signature_status"] == "insufficient_text"
    assert metadata["near_duplicate_signature"] is None
    assert metadata["signature_token_count"] == 2
    assert (
        IntegrityService.lineage_signature_metadata(
            {"lineage_signature_version": 1}, "short evidence"
        )
        is not None
    )


def test_integrity_registry_includes_investment_graph_nodes():
    assert IntegrityService._model_for("security") is Security
    assert IntegrityService._model_for("fundamental_metric") is FundamentalMetric
    assert IntegrityService._model_for("market_setup_signal") is MarketSetupSignal
    assert IntegrityService._model_for("unresolved_question") is UnresolvedQuestion


def test_integrity_registry_does_not_guess_unknown_node_models():
    assert IntegrityService._model_for("future_investment_object") is None


async def test_integrity_preserves_edges_with_unknown_node_types():
    edge_id = uuid4()
    edge_result = MagicMock()
    edge_result.all.return_value = [
        (
            edge_id,
            "future_investment_object",
            uuid4(),
            "portfolio",
            uuid4(),
        )
    ]
    session = MagicMock()
    session.execute = AsyncMock(return_value=edge_result)

    assert await IntegrityService(session)._orphan_edge_ids() == []


def test_comma_ticker_basket_is_not_a_subject_entity():
    assert is_unusable_subject("MEMA, MEMB, OPTC, INFR, AUTO")
    assert is_unusable_subject("Portfolio holdings (MEMA, AUTO, MEMB, OPTC, INFR)")
    assert ResearchService._is_artifact_subject_name("MEMA, MEMB, OPTC, INFR, AUTO")
    assert ResearchService._is_artifact_subject_name(
        "Portfolio holdings (MEMA, AUTO, MEMB, OPTC, INFR)"
    )
    assert not is_unusable_subject("Memory Alpha Corp.")


def test_leaked_action_labels_are_artifact_class_entities():
    assert EntityHygieneService._classify("Oops") == "artifact"
    assert EntityHygieneService._classify("Skip") == "artifact"
    assert EntityHygieneService._classify("Both") == "artifact"
    assert EntityHygieneService._classify("u") == "artifact"
    assert EntityHygieneService._classify("$20,000 position size") == "artifact"
    assert EntityHygieneService._classify("35% position") == "artifact"
    assert EntityHygieneService._classify("Which market approves first?") == "artifact"
    assert EntityHygieneService._classify("30 Jan 2026 CR expiration") == "artifact"
    assert EntityHygieneService._classify("there / anything / else") == "artifact"
    assert EntityHygieneService._classify("eHouse Studio") == "unusable"
    assert (
        EntityHygieneService._classify("mTab Halo Insight Management System")
        == "unusable"
    )
    assert EntityHygieneService._classify("Memory Alpha Corp.") is None


def test_auto_sector_subjects_are_not_internal_artifacts():
    assert not ResearchService._is_artifact_subject_name(
        "Auto insurance premium drivers"
    )
    assert not ResearchService._is_artifact_subject_name(
        "Autonomous-vehicle regulatory outlook"
    )
    assert (
        normalize_subject_name("Auto insurance premium drivers")
        == "Auto insurance premium drivers"
    )


def test_topic_like_subjects_go_to_theme_layer_not_entity_layer():
    assert is_topic_subject_name("robotaxi")
    assert is_topic_subject_name("data center industry")
    assert is_topic_subject_name("vendor lock-in")
    assert is_topic_subject_name("high bandwidth flash storage")
    assert not is_topic_subject_name("eHouse Studio")
    assert not is_topic_subject_name("mTab Halo Insight Management System")
    assert not is_topic_subject_name("$20,000 position size")
    assert not is_topic_subject_name(
        "Which markets have regulatory approval timelines?"
    )

    worker = ExtractionWorker.__new__(ExtractionWorker)
    assert worker._subject_type("robotaxi", "research note") == "theme"
    assert worker._subject_type("data center industry", "research note") == "theme"
    assert worker._subject_type("eHouse Studio", "research note") == "entity"


def test_topic_entities_are_reclassification_candidates_not_deletion_only():
    assert EntityHygieneService._classify("robotaxi") == "unusable"
    assert EntityHygieneService._is_migratable_topic_label("robotaxi")
    assert EntityHygieneService._is_migratable_topic_label("data center industry")
    assert not EntityHygieneService._is_migratable_topic_label("u")
    assert not EntityHygieneService._is_migratable_topic_label("$20,000 position size")
    assert not EntityHygieneService._is_migratable_topic_label(
        "Which specific markets have approval timelines?"
    )


def test_entity_hygiene_reclassifies_substantive_broad_labels_not_products():
    substantive_profile = [
        SimpleNamespace(
            executive_summary="Universities are entering a structurally tighter financial regime.",
            business_model=None,
            bull_case=None,
            bear_case=None,
            key_drivers=None,
            competitor_landscape=None,
            strategist_reasoning=None,
            source_rationale=None,
        )
    ]
    placeholder_profile = [
        SimpleNamespace(
            executive_summary=(
                "Prophet does not have stored research on this topic yet. Portfolio has 14 "
                "positions including AUTO, MEMA, INFR, MEMB, MEDH. A research pass would help "
                "build a proper evidence base."
            ),
            business_model=None,
            bull_case=None,
            bear_case=None,
            key_drivers=None,
            competitor_landscape=None,
            strategist_reasoning=None,
            source_rationale=None,
        )
    ]

    assert EntityHygieneService._should_reclassify_unusable_entity(
        "universities", substantive_profile
    )
    assert EntityHygieneService._should_reclassify_unusable_entity(
        "industry", substantive_profile
    )
    assert not EntityHygieneService._should_reclassify_unusable_entity(
        "eHouse Studio", substantive_profile
    )
    assert not EntityHygieneService._should_reclassify_unusable_entity(
        "university", placeholder_profile
    )
    assert EntityHygieneService._placeholder_only_entity(placeholder_profile)
    assert (
        EntityHygieneService._theme_name_from_profiles(
            "universities", substantive_profile
        )
        == "Universities are entering a structurally tighter financial regime"
    )


def test_profile_label_skips_meta_evidence_packet_sentences():
    assert (
        label_from_profile_texts(
            [
                "The evidence packet is thin and generic. For most integrators, CAC is driven by long sales cycles.",
            ]
        )
        == "For most integrators, CAC is driven by long sales cycles"
    )
    assert (
        label_from_profile_texts(
            [
                "The stored evidence packet is empty. However, the portfolio is heavily concentrated in policy-sensitive names.",
            ]
        )
        == "The portfolio is heavily concentrated in policy-sensitive names"
    )


def test_duplicate_entity_matcher_merges_sndk_aliases_to_canonical_security():
    canonical_entries = [
        {"ticker": "MEMA", "name": "Memory Alpha Corp.", "is_active_holding": True},
        {"ticker": "MEMB", "name": "Memory Beta Inc.", "is_active_holding": True},
    ]

    target = EntityHygieneService._duplicate_entity_target_name(
        "MEMA · Memory Alpha Corp",
        canonical_entries,
    )

    assert target is not None
    assert target["ticker"] == "MEMA"
    assert target["match_reason"] == "explicit ticker MEMA"


def test_duplicate_entity_matcher_keeps_multi_ticker_baskets_out_of_entity_merge():
    canonical_entries = [
        {"ticker": "MEMA", "name": "Memory Alpha Corp.", "is_active_holding": True},
        {"ticker": "AUTO", "name": "Auto Dynamics", "is_active_holding": True},
        {"ticker": "MEMB", "name": "Memory Beta Inc.", "is_active_holding": True},
    ]

    assert (
        EntityHygieneService._duplicate_entity_target_name(
            "Portfolio holdings (MEMA, AUTO, MEMB)",
            canonical_entries,
        )
        is None
    )


def test_duplicate_entity_matcher_does_not_treat_product_name_as_underlying_ticker():
    canonical_entries = [
        {"ticker": "MEMA", "name": "Memory Alpha Corp.", "is_active_holding": True},
        {
            "ticker": "MEMX",
            "name": "Tradr 2X Long Memory Alpha Daily ETF",
            "is_active_holding": False,
        },
    ]

    target = EntityHygieneService._duplicate_entity_target_name(
        "Tradr 2X Long Memory Alpha Daily ETF",
        canonical_entries,
    )

    assert target is not None
    assert target["ticker"] == "MEMX"
    assert target["match_reason"] == "same name"


async def test_entity_merge_retargets_first_class_investment_objects():
    session = AsyncMock()
    session.execute.side_effect = [
        SimpleNamespace(rowcount=2),
        SimpleNamespace(rowcount=1),
        SimpleNamespace(rowcount=3),
        SimpleNamespace(rowcount=0),
    ]
    service = EntityHygieneService(session)

    moved = await service._retarget_investment_objects_to_entity(uuid4(), uuid4())

    assert moved == {"fundamental_metrics": 3, "market_setup_signals": 3}
    statements = [str(call.args[0]) for call in session.execute.await_args_list]
    assert (
        sum("UPDATE fundamental_metrics" in statement for statement in statements) == 2
    )
    assert (
        sum("UPDATE market_setup_signals" in statement for statement in statements) == 2
    )


async def test_entity_reclassification_moves_first_class_objects_to_theme_layer():
    session = AsyncMock()
    session.execute.side_effect = [
        SimpleNamespace(rowcount=2),
        SimpleNamespace(rowcount=0),
        SimpleNamespace(rowcount=1),
        SimpleNamespace(rowcount=0),
    ]
    service = EntityHygieneService(session)

    moved = await service._retarget_investment_objects_to_theme(uuid4(), uuid4())

    assert moved == {"fundamental_metrics": 2, "market_setup_signals": 1}
    statements = [str(call.args[0]) for call in session.execute.await_args_list]
    assert any("subject_type=:subject_type" in statement for statement in statements)
    assert (
        sum("UPDATE fundamental_metrics" in statement for statement in statements) == 2
    )
    assert (
        sum("UPDATE market_setup_signals" in statement for statement in statements) == 2
    )


def test_clean_research_title_preserves_real_subject_from_metadata():
    assert (
        ResearchService._clean_research_title(
            title="Auto research: MEMA · Memory Alpha Corp.: long-run CAGR test",
            query="Can MEMA hit 26% CAGR over the long run?",
            metadata_json={"subject_name": "MEMA · Memory Alpha Corp."},
        )
        == "Research on MEMA · Memory Alpha Corp.: Can MEMA hit 26% CAGR over the long run?"
    )


def test_theme_hygiene_treats_generic_profile_placeholder_as_non_substantive():
    profile = SimpleNamespace(
        executive_summary=(
            "Prophet does not have stored research on this topic yet. Portfolio has 14 "
            "positions including AUTO, MEMA, INFR, MEMB, MEDH. A research pass would help "
            "build a proper evidence base."
        ),
        business_model=None,
        bull_case=None,
        bear_case=None,
        key_drivers=None,
        competitor_landscape=None,
        strategist_reasoning=None,
        source_rationale=None,
        active_contradictions=[],
    )

    assert ThemeHygieneService._is_artifact_theme_name(
        "Research on MEMA · Memory Alpha Corp."
    )
    assert not ThemeHygieneService._profile_has_substantive_text(profile)

    profile.executive_summary = (
        "HBM demand changes NAND supply allocation and matters directly to MEMB/MEMA."
    )
    assert ThemeHygieneService._profile_has_substantive_text(profile)


def test_theme_hygiene_treats_placeholder_variants_as_non_substantive():
    profile = SimpleNamespace(
        executive_summary=(
            "InvestOS does not have stored research on this topic yet. Portfolio has 14 "
            "positions including AUTO, MEMA, INFR, MEMB, MEDH. A research pass would help "
            "build a proper evidence base."
        ),
        business_model=None,
        bull_case=None,
        bear_case=None,
        key_drivers=None,
        competitor_landscape=None,
        strategist_reasoning=None,
        source_rationale=None,
        active_contradictions=[],
    )

    assert not ThemeHygieneService._profile_has_substantive_text(profile)

    profile.executive_summary = (
        "Prophet has some relevant stored context for this subject, but not enough "
        "targeted evidence on this specific angle to make a high-conviction "
        "opportunity call yet. Portfolio has 14 positions including AUTO, MEMA, "
        "INFR, MEMB, MEDH. The right next step is to investigate likely beneficiaries, "
        "losers, and possible reallocations rather than stop at current holdings."
    )

    assert not ThemeHygieneService._profile_has_substantive_text(profile)


def test_theme_hygiene_cleans_artifact_names_without_domain_hardcoding():
    assert (
        ThemeHygieneService._clean_artifact_theme_name(
            "Research on: What is the daily dollar liquidity of the position relative to portfolio size?"
        )
        == "What is the daily dollar liquidity of the position relative to portfolio size?"
    )
    assert (
        ThemeHygieneService._clean_artifact_theme_name(
            "Autonomous reflection: AUTO: Auto Dynamics remains a 33 % portfolio weight"
        )
        == "AUTO - Auto Dynamics remains a 33 % portfolio weight"
    )
    assert (
        ThemeHygieneService._clean_artifact_theme_name(
            "Research on: What additional evidence would materially strengthen the current view on Research on: margins"
        )
        is None
    )


def test_theme_hygiene_uses_profile_label_for_truncated_artifact_names():
    profile = SimpleNamespace(
        executive_summary=(
            "Auto Dynamics requires a hybrid valuation framework that weights auto manufacturing "
            "fundamentals against probability-weighted AI optionality."
        ),
        business_model=None,
        bull_case=None,
        bear_case=None,
        key_drivers=None,
        competitor_landscape=None,
        strategist_reasoning=None,
        source_rationale=None,
        active_contradictions=[],
    )

    assert ThemeHygieneService._clean_artifact_theme_name(
        "Research on: What valuation framework should govern the decision here: auto manufacturer, AI/robotics option value, or a",
        [profile],
    ) == (
        "Auto Dynamics requires a hybrid valuation framework that weights auto manufacturing "
        "fundamentals against probability-weighted AI optionality"
    )
    assert ThemeHygieneService._clean_artifact_theme_name(
        "Autonomous reflection: AUTO: Auto Dynamics remains a 33 % portfolio weight (~$1",
        [profile],
    ) == (
        "AUTO - Auto Dynamics requires a hybrid valuation framework that weights auto "
        "manufacturing fundamentals against probability-weighted AI optionality"
    )


def test_theme_hygiene_preserves_substantive_conclusions():
    empty_no_view = SimpleNamespace(
        current_thesis_summary="",
        current_stance="no_view",
        confidence_band="very_low",
        key_supporting_evidence_ids=[],
        key_contradicting_evidence_ids=[],
        what_would_falsify=[],
        what_would_strengthen=[],
    )
    actual_view = SimpleNamespace(
        current_thesis_summary="HBM demand constrains DRAM supply and can support NAND pricing.",
        current_stance="bullish",
        confidence_band="low",
        key_supporting_evidence_ids=[],
        key_contradicting_evidence_ids=[],
        what_would_falsify=[],
        what_would_strengthen=[],
    )

    assert not ThemeHygieneService._conclusion_has_substantive_state(empty_no_view)
    assert ThemeHygieneService._conclusion_has_substantive_state(actual_view)


def test_a_code_or_share_class_starting_with_a_ticker_is_not_the_issuer():
    canonical_entries = [
        {"ticker": "Q", "name": "Quill Instruments Inc.", "is_active_holding": False},
        {"ticker": "QRT", "name": "Quarto Realty Trust", "is_active_holding": False},
    ]

    for label in (
        "QRT-2316",
        "QRT-466 (Brandname + QRT-382)",
        "Class Q Common Stock",
        "Q 2031 notes",
    ):
        assert (
            EntityHygieneService._duplicate_entity_target_name(label, canonical_entries)
            is None
        ), label
    for label, ticker in (("QRT", "QRT"), ("QRT Inc.", "QRT"), ("Q", "Q")):
        target = EntityHygieneService._duplicate_entity_target_name(
            label, canonical_entries
        )
        assert target is not None and target["ticker"] == ticker, label


def test_only_the_same_kind_of_record_is_a_duplicate():
    assert EntityHygieneService._same_kind("company", "Company")
    assert EntityHygieneService._same_kind("equity_security", "equity security")
    assert EntityHygieneService._same_kind(None, "company")
    for other in ("product", "person", "fund", "security_class", "equity_plan"):
        assert not EntityHygieneService._same_kind(other, "company"), other


def test_a_fund_named_after_a_stock_is_not_merged_into_the_company():
    canonical_entries = [
        {"ticker": "MEMA", "name": "Memory Alpha Corp.", "is_active_holding": True},
    ]

    for fund in (
        "Tradr 2X Short MEMA Daily ETF",
        "Leveraged MEMA Bull 2X Shares",
        "MEMA Option Income Strategy ETF",
    ):
        assert (
            EntityHygieneService._duplicate_entity_target_name(fund, canonical_entries)
            is None
        ), fund
    # The ticker alone, or with the issuer's own name, still identifies it.
    for label in ("MEMA", "MEMA · Memory Alpha Corp", "Memory Alpha (MEMA)"):
        target = EntityHygieneService._duplicate_entity_target_name(
            label, canonical_entries
        )
        assert target is not None and target["ticker"] == "MEMA", label


def _captured(
    url,
    *,
    title="Titan Machinery call",
    query="titan machinery call topics",
    status=None,
):
    metadata = {"normalized_query": query}
    if status:
        metadata["relevance_assessment"] = {"status": status}
    return SimpleNamespace(url=url, title=title, metadata_json=metadata)


def test_another_result_of_the_same_search_is_not_a_duplicate():
    first = _captured("https://example.com/mail", status="irrelevant")
    keys = {
        "title_key": ResearchService._comparison_key("Titan Machinery call"),
        "query_key": ResearchService._comparison_key("titan machinery call topics"),
    }
    # Ranks 2 to 5 of the search that captured the first page.
    assert (
        ResearchService._recent_duplicate(
            [first], url_key="https://example.com/transcript", **keys
        )
        is None
    )
    # The same page again is a duplicate.
    assert (
        ResearchService._recent_duplicate(
            [first], url_key="https://example.com/mail", **keys
        )
        is first
    )


def test_a_capture_judged_irrelevant_does_not_stop_the_research_running_again():
    keys = {
        "title_key": ResearchService._comparison_key("Titan Machinery call"),
        "query_key": ResearchService._comparison_key("titan machinery call topics"),
        "url_key": "",
    }
    rejected = _captured("https://example.com/mail", status="irrelevant")
    assert ResearchService._recent_duplicate([rejected], **keys) is None
    answered = _captured("https://example.com/transcript", status="relevant")
    assert ResearchService._recent_duplicate([rejected, answered], **keys) is answered


async def test_research_tries_deeper_pages_before_a_site_front_page(monkeypatch):
    session = MagicMock()
    session.commit = AsyncMock()
    service = ResearchService(session)
    service._find_recent_duplicate_research = AsyncMock(return_value=None)
    service._update_discovery_outcome = AsyncMock()
    service._append_usage_log = MagicMock()
    service._log_research_action = MagicMock()
    service._discover = AsyncMock(
        return_value=ResearchSearchResult(
            searched=True,
            reason="ok",
            query="Titan Machinery guidance",
            results=[
                {"url": "https://www.example.com/", "title": "Home"},
                {"url": "https://www.example.com/news/q3-results", "title": "Q3"},
            ],
            request_id="test-request",
            provider="searxng",
            provider_attempts=[],
            variants_tried=["Titan Machinery guidance"],
            observation_ids_by_url={},
        )
    )
    service.ingestion.fetch_url_document = AsyncMock(
        return_value=FetchedUrlDocument(
            content="Third-quarter results and guidance.",
            url="https://www.example.com/news/q3-results",
            canonical_url="https://www.example.com/news/q3-results",
            title=None,
        )
    )
    service.ingestion.ingest_text = AsyncMock(return_value=SimpleNamespace(id=uuid4()))
    service.source_learning.get_or_create_source_for_url = AsyncMock(
        return_value=SimpleNamespace(
            source=SimpleNamespace(id=uuid4()), inferred_type="web_research"
        )
    )
    monkeypatch.setattr(
        "investos.services.research.configured_research_providers",
        lambda _settings: ["searxng"],
    )

    result = await service._search_and_ingest(
        query="Titan Machinery guidance",
        title="Titan Machinery guidance",
        source_item_type="web_research",
        metadata_json={"subject_name": "Titan Machinery", "subject_type": "entity"},
        process_after_ingest=False,
    )

    assert result.started is True
    service.ingestion.fetch_url_document.assert_awaited_once_with(
        "https://www.example.com/news/q3-results"
    )
    # The page keeps its rank in the search, for later measurement.
    stored = service.ingestion.ingest_text.await_args
    assert "'discovery_result_rank': 2" in repr(stored)


def test_a_page_named_capture_still_counts_as_the_same_research_run():
    from types import SimpleNamespace

    run = "Research on Synthetic Co: memory pricing"
    capture = SimpleNamespace(
        title="Memory prices rise again",
        url="https://news.example/memory",
        metadata_json={"search_title": run, "page_title": "Memory prices rise again"},
    )
    key = ResearchService._comparison_key
    # Without a URL: the run already ran.
    assert (
        ResearchService._recent_duplicate(
            [capture], title_key=key(run), query_key="", url_key=""
        )
        is capture
    )
    # With a URL: this page was already captured for this run.
    assert (
        ResearchService._recent_duplicate(
            [capture], title_key=key(run), query_key="", url_key=capture.url
        )
        is capture
    )
    # Another run that happens to share the page's title is not this run.
    assert (
        ResearchService._recent_duplicate(
            [capture],
            title_key=key("Memory prices rise again"),
            query_key="",
            url_key="",
        )
        is None
    )


def test_duplicate_entity_matcher_joins_the_same_full_name_even_when_it_is_a_ticker():
    canonical_entries = [
        {"ticker": "AGX", "name": "AGX Corporation", "entity_id": "a"},
        {"ticker": "EXA", "name": "The EXA Corporation", "entity_id": "b"},
        {"ticker": "META1", "name": "Metaform", "entity_id": "c"},
        {"ticker": "TWIN", "name": "Twin Holdings", "entity_id": "d"},
        {"ticker": "TWIN2", "name": "Twin Holdings", "entity_id": "e"},
    ]

    for name, ticker in [
        ("AGX Corporation", "AGX"),
        ("the  EXA corporation", "EXA"),
        ("Metaform", "META1"),
    ]:
        target = EntityHygieneService._duplicate_entity_target_name(
            name, canonical_entries
        )
        assert target is not None and target["ticker"] == ticker, name
        assert target["match_reason"] == "same name"
    # Two listed companies with that name: which one is not known.
    assert (
        EntityHygieneService._duplicate_entity_target_name(
            "Twin Holdings", canonical_entries
        )
        is None
    )


def test_a_merge_keeps_the_name_written_as_words_over_its_capitals():
    def entity(name):
        return SimpleNamespace(
            name=name,
            aliases=None,
            sector=None,
            industry=None,
            country=None,
            description=None,
        )

    target = entity("METAFORM")
    EntityHygieneService._merge_entity_fields(entity("Metaform"), target)
    assert target.name == "Metaform"
    kept = entity("Abivax SA")
    EntityHygieneService._merge_entity_fields(entity("ABIVAX SA"), kept)
    assert kept.name == "Abivax SA"
