from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from investos.models.entity import Entity, Security
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.graph import Edge
from investos.models.knowledge import Claim
from investos.models.knowledge_mutation import KnowledgeMutation
from investos.models.portfolio import Position
from investos.models.source import Source
from investos.services.evidence_relevance import (
    EvidenceRelevanceAssessment,
    EvidenceRelevanceService,
)
from investos.services.graph import GraphService
from investos.services.integrity import IntegrityService
from investos.workers.extraction import EXTRACTION_SCHEMA, ExtractionWorker
from tests.test_investor_workflows import workflow_session


def relationship(person: str, company: str, quote: str) -> dict:
    return {
        "source": {"name": person, "subject_type": "entity", "entity_type": "person"},
        "targets": [
            {"name": company, "subject_type": "entity", "entity_type": "company"}
        ],
        "relationship_type": "co_founded",
        "supporting_quote": quote,
        "confidence": 0.9,
        "event_time_raw": "April 1, 1993",
        "target_horizon": "strategic",
    }


async def source_fixture(session, quote: str):
    source = Source(name=f"Synthetic filing {uuid4()}", source_type="filing")
    session.add(source)
    await session.flush()
    evidence = RawEvidence(
        source_id=source.id,
        source_item_type="web_research",
        title="Source relationships",
        is_processed=True,
    )
    session.add(evidence)
    await session.flush()
    item = SourceItem(
        raw_evidence_id=evidence.id,
        source_id=source.id,
        extracted_text=quote,
        summary=quote,
        processing_status="processed",
    )
    session.add(item)
    await session.flush()
    return evidence, item


@pytest.mark.asyncio
async def test_relationship_assertions_keep_both_endpoints_provenance_and_source_lifecycle(
    workflow_session,
):
    session = workflow_session
    token = uuid4().hex[:8]
    person, company = f"Casey Vale {token}", f"Helix Labs {token}"
    quote = f"{person} co-founded {company} on April 1, 1993."
    evidence, item = await source_fixture(session, quote)
    worker = ExtractionWorker(session)
    payload = [relationship(person, company, quote)]
    result = await worker.persist_source_relationships(evidence, item, quote, payload)
    assert result["created"] == 1
    assert (await worker.persist_source_relationships(evidence, item, quote, payload))[
        "existing"
    ] == 1
    assertion = (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).one()
    assert (
        assertion.statement == quote
        and not assertion.is_verified
        and not assertion.promotion_eligible
    )
    assert assertion.claim_type == "relationship:co_founded"
    entities = {
        e.name: e
        for e in (
            await session.scalars(
                select(Entity).where(Entity.name.in_([person, company]))
            )
        ).all()
    }
    assert entities[person].entity_type == "person"
    edges = (
        await session.scalars(
            select(Edge).where(
                Edge.source_type == "claim", Edge.source_id == assertion.id
            )
        )
    ).all()
    assert {(e.relationship_type, e.target_id) for e in edges} == {
        ("relationship_subject", entities[person].id),
        ("relationship_object", entities[company].id),
        ("extracted_from", item.id),
    }
    view = await GraphService(session).get_neighborhood(
        node_type="entity", node_id=entities[person].id, depth=2, limit=30
    )
    assert f"entity:{entities[company].id}" in {n.key for n in view.nodes}
    projected = [e for e in view.edges if e.supporting_claim_id == assertion.id]
    assert len(projected) == 1 and projected[0].relationship_type == "co_founded"
    assert projected[0].supporting_claim_verified is False
    assert projected[0].source_key == f"entity:{entities[person].id}"
    assert projected[0].target_key == f"entity:{entities[company].id}"
    compared = await GraphService(session).compare_nodes(
        node_a_type="entity",
        node_a_id=entities[person].id,
        node_b_type="entity",
        node_b_id=entities[company].id,
    )
    assert any(
        e.supporting_claim_id == assertion.id for e in compared.direct_relationships
    )
    security = Security(
        entity_id=entities[company].id,
        ticker=f"X{token}",
        asset_class="equity",
        instrument_type="common_stock",
    )
    session.add(security)
    await session.flush()
    session.add(
        Position(
            security_id=security.id, direction="long", list_type="holding", quantity=1
        )
    )
    await session.flush()
    person_detail = await GraphService(session).get_node_detail(
        node_type="entity", node_id=entities[person].id
    )
    assert any(
        connection.node_id == assertion.id for connection in person_detail.connections
    )
    assert person_detail.properties["portfolio_linkage_status"] == "unresolved"
    assert not person_detail.properties.get("linked_companies")
    detail = await GraphService(session).get_node_detail(
        node_type="claim", node_id=assertion.id
    )
    assert not detail.properties.get("linked_companies")
    assert not detail.properties.get("portfolio_mechanism")
    assert str(detail.citations[0].raw_evidence_id) == str(evidence.id)
    assert detail.properties["creation_method"] == "Source extraction"
    assert detail.properties["recorded_at"] == assertion.created_at.isoformat()
    assert (
        detail.properties["available_to_prophet_at"]
        == assertion.eligible_action_time.isoformat()
    )
    assert assertion.valid_until is None
    assert assertion.eligible_action_time >= assertion.created_at
    second_evidence, second_item = await source_fixture(session, quote)
    assert (
        await worker.persist_source_relationships(
            second_evidence, second_item, quote, payload
        )
    )["created"] == 1
    second = (
        await session.scalars(
            select(Claim).where(Claim.source_item_id == second_item.id)
        )
    ).one()
    await EvidenceRelevanceService(session).deprecate_source_derivatives(
        evidence=evidence,
        source_item=item,
        assessment=EvidenceRelevanceAssessment(
            status="irrelevant",
            target_supported=False,
            reason="Synthetic withdrawal",
            supported_subjects=(),
        ),
        reason="Synthetic source withdrawn",
    )
    assert assertion.is_deprecated and not second.is_deprecated
    view = await GraphService(session).get_neighborhood(
        node_type="entity", node_id=entities[person].id, depth=2, limit=30
    )
    keys = {n.key for n in view.nodes}
    assert f"claim:{assertion.id}" not in keys and f"claim:{second.id}" in keys
    assert not any(e.supporting_claim_id == assertion.id for e in view.edges)
    assert any(e.supporting_claim_id == second.id for e in view.edges)
    await session.rollback()


@pytest.mark.asyncio
async def test_ambiguous_quotation_preserves_claim_without_direct_projection(
    workflow_session,
):
    session = workflow_session
    token = uuid4().hex[:8]
    person, company = f"Casey Vale {token}", f"Helix Labs {token}"
    quote = f"{person} co-founded {company}."
    original = f"Rumor: {quote} The source later denied this claim: {quote}"
    evidence, item = await source_fixture(session, original)
    counts = await ExtractionWorker(session).persist_source_relationships(
        evidence, item, original, [relationship(person, company, quote)]
    )
    assert counts["created"] == 1
    claim = (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).one()
    graph = GraphService(session)
    detail = await graph.get_node_detail(node_type="claim", node_id=claim.id)
    assert detail.source_passage["status"] == "unbound"
    assert detail.citations[0].raw_evidence_id == evidence.id
    assert not claim.promotion_eligible
    issuer = (await session.scalars(select(Entity).where(Entity.name == company))).one()
    view = await graph.get_neighborhood(
        node_type="entity", node_id=issuer.id, limit=25, depth=2
    )
    assert f"claim:{claim.id}" in {node.key for node in view.nodes}
    assert not any(edge.supporting_claim_id == claim.id for edge in view.edges)


@pytest.mark.asyncio
async def test_unsupported_quotes_endpoints_and_self_links_create_no_relationships(
    workflow_session,
):
    session = workflow_session
    quote = "Casey Vale spoke at an industry conference. Helix Labs also attended."
    evidence, item = await source_fixture(session, quote)
    worker = ExtractionWorker(session)
    before = await session.scalar(select(func.count()).select_from(Entity))
    invented = relationship(
        "Casey Vale", "Helix Labs", "Casey Vale co-founded Helix Labs."
    )
    missing = relationship("Casey Vale", "Absent Company", quote)
    self_link = relationship("Casey Vale", "Casey Vale", quote)
    result = await worker.persist_source_relationships(
        evidence, item, quote, [invented, missing, self_link]
    )
    assert result["created"] == 0 and result["rejected"] == 3
    assert await session.scalar(select(func.count()).select_from(Entity)) == before
    assert not (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).all()
    rejected = (
        await session.scalars(
            select(KnowledgeMutation).where(
                KnowledgeMutation.node_id == evidence.id,
                KnowledgeMutation.change_type == "relationship_candidate_rejected",
            )
        )
    ).all()
    assert len(rejected) == 3 and all(
        event.metadata_json["admitted"] is False for event in rejected
    )
    await session.rollback()


@pytest.mark.asyncio
async def test_unbound_dates_and_role_ends_do_not_create_assertion_deadlines(
    workflow_session,
):
    session = workflow_session
    token = uuid4().hex[:8]
    person, company = f"Casey Vale {token}", f"Helix Labs {token}"
    quote = f"{person} co-founded {company}."
    evidence, item = await source_fixture(session, quote)
    payload = relationship(person, company, quote)
    payload["event_time_raw"] = "2026-11-12"
    payload["valid_until_raw"] = "2026-11-12"
    assert (
        await ExtractionWorker(session).persist_source_relationships(
            evidence, item, quote, [payload]
        )
    )["created"] == 1
    claim = (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).one()
    assert claim.event_time is None and claim.valid_until is None


@pytest.mark.asyncio
async def test_contextual_names_and_grouped_counterparties_keep_each_cited_connection(
    workflow_session,
):
    session = workflow_session
    token = uuid4().hex[:8]
    person, first, second = (
        f"Casey Vale {token}",
        f"Helix Labs {token}",
        f"Cedar Tools {token}",
    )
    quote = "He co-founded both companies."
    document = f"{person} worked with {first} and {second}. {quote}"
    evidence, item = await source_fixture(session, document)
    payload = relationship(person, first, quote)
    payload["targets"].append(
        {"name": second, "subject_type": "entity", "entity_type": "company"}
    )
    worker = ExtractionWorker(session)
    result = await worker.persist_source_relationships(
        evidence, item, document, [payload]
    )
    assert result["created"] == 2 and result["rejected"] == 0
    assert (
        await worker.persist_source_relationships(evidence, item, document, [payload])
    )["existing"] == 2
    claims = (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).all()
    assert len(claims) == 2 and all(
        claim.statement == quote and not claim.is_verified for claim in claims
    )
    person_entity = (
        await session.scalars(select(Entity).where(Entity.name == person))
    ).one()
    view = await GraphService(session).get_neighborhood(
        node_type="entity", node_id=person_entity.id, depth=2, limit=30
    )
    assert len([edge for edge in view.edges if edge.supporting_claim_id]) == 2


def test_relationship_schema_is_open_ended_and_not_limited_to_company_subjects():
    assert "maxItems" not in EXTRACTION_SCHEMA["properties"]["relationships"]
    schema = EXTRACTION_SCHEMA["properties"]["relationships"]["items"]
    assert "enum" not in schema["properties"]["relationship_type"]
    assert "enum" not in schema["properties"]["source"]["properties"]["entity_type"]
    assert "enum" not in EXTRACTION_SCHEMA["properties"]["entity_type"]


@pytest.mark.asyncio
async def test_integrity_reports_and_repairs_backdated_relationship_availability(
    workflow_session,
):
    session = workflow_session
    person, company = f"Casey Vale {uuid4().hex[:8]}", f"Helix Labs {uuid4().hex[:8]}"
    quote = f"{person} co-founded {company}."
    evidence, item = await source_fixture(session, quote)
    await ExtractionWorker(session).persist_source_relationships(
        evidence, item, quote, [relationship(person, company, quote)]
    )
    claim = (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).one()
    source_time = evidence.ingest_time
    claim.eligible_action_time = source_time
    await session.flush()
    service = IntegrityService(session)
    assert (await service.audit_state()).counts.relationship_availability_gaps == 1
    assert (await service._repair_relationship_availability(limit=20, dry_run=True))[
        "repaired"
    ] == 1
    assert claim.eligible_action_time == source_time
    assert (await service._repair_relationship_availability(limit=20, dry_run=False))[
        "repaired"
    ] == 1
    await session.flush()
    assert claim.eligible_action_time >= claim.created_at
    assert evidence.ingest_time == source_time
    assert (await service.audit_state()).counts.relationship_availability_gaps == 0


@pytest.mark.asyncio
async def test_validated_relationship_groups_are_not_silently_sliced(monkeypatch):
    import fastjsonschema

    quote = "Casey Vale co-founded Helix Labs on April 1, 1993."
    groups = [relationship("Casey Vale", "Helix Labs", quote) for _ in range(12)]
    payload = {
        "primary_subject": "Helix Labs",
        "subject_type": "entity",
        "entity_type": "company",
        "summary": quote,
        "relevance_assessment": {
            "status": "relevant",
            "target_supported": True,
            "reason": "Explicit source",
            "supported_subjects": ["Helix Labs"],
        },
        "events": [],
        "facts": [],
        "claims": [],
        "fundamental_metrics": [],
        "market_setup_signals": [],
        "relationships": groups,
    }
    fastjsonschema.validate(EXTRACTION_SCHEMA, payload)
    monkeypatch.setattr(
        "investos.workers.extraction.call_llm_json", AsyncMock(return_value=payload)
    )
    worker = ExtractionWorker(None)
    normalized = await worker._extract_structured_data("Synthetic filing", quote)
    assert normalized["relationships"] == groups
    assert (
        await worker.extract_source_relationships("Synthetic filing", quote) == groups
    )


@pytest.mark.asyncio
async def test_reindex_preview_is_reversible_and_apply_is_checkpointed(
    workflow_session,
):
    session = workflow_session
    token = uuid4().hex[:8]
    person, company = f"Casey Vale {token}", f"Helix Labs {token}"
    quote = f"{person} co-founded {company} on April 1, 1993."
    evidence, item = await source_fixture(session, quote)
    await session.commit()
    worker = ExtractionWorker(session)
    worker.extract_source_relationships = AsyncMock(
        return_value=[relationship(person, company, quote)]
    )
    result = await worker.reindex_source_relationships(evidence.id)
    assert result["dry_run"] and result["created"] == 1
    assert not (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).all()
    assert not (evidence.metadata_json or {}).get("relationship_extraction")
    applied = await worker.reindex_source_relationships(evidence.id, apply=True)
    assert applied["created"] == 1 and not applied["dry_run"]
    assert (
        evidence.metadata_json["relationship_extraction"]["actor"]
        == "source_relationship_backfill"
    )
    assert (await worker.reindex_source_relationships(evidence.id, apply=True))[
        "model_calls"
    ] == 0
    assert worker.extract_source_relationships.await_count == 2


@pytest.mark.asyncio
async def test_partial_reindex_waits_for_explicit_review_instead_of_repeating_model_calls(
    workflow_session,
):
    session = workflow_session
    person, company = f"Casey Vale {uuid4().hex[:8]}", f"Helix Labs {uuid4().hex[:8]}"
    quote = f"{person} co-founded {company}."
    evidence, item = await source_fixture(session, quote)
    await session.commit()
    bad = relationship(person, company, "A quotation absent from the document.")
    worker = ExtractionWorker(session)
    worker.extract_source_relationships = AsyncMock(
        return_value=[relationship(person, company, quote), bad]
    )
    assert (await worker.reindex_source_relationships(evidence.id, apply=True))[
        "status"
    ] == "partial"
    repeat = await worker.reindex_source_relationships(evidence.id, apply=True)
    assert repeat["status"] == "partial_requires_review" and repeat["model_calls"] == 0
    worker.extract_source_relationships.assert_awaited_once()


@pytest.mark.asyncio
async def test_product_kinds_and_existing_subject_identity_are_preserved(
    workflow_session,
):
    session = workflow_session
    token = uuid4().hex[:8]
    product, company = f"Ion Compiler {token}", f"Cedar Tools {token}"
    quote = f"{product} is a software product developed by {company}."
    evidence, item = await source_fixture(session, quote)
    payload = relationship(product, company, quote)
    payload["source"]["entity_type"] = "product"
    payload["relationship_type"] = "developed_by"
    worker = ExtractionWorker(session)
    assert (
        await worker.persist_source_relationships(evidence, item, quote, [payload])
    )["created"] == 1
    entity = (await session.scalars(select(Entity).where(Entity.name == product))).one()
    assert entity.entity_type == "product"
    second_evidence, second_item = await source_fixture(session, quote)
    payload["source"]["entity_type"] = "company"
    assert (
        await worker.persist_source_relationships(
            second_evidence, second_item, quote, [payload]
        )
    )["created"] == 1
    assert (
        entity.entity_type == "product"
    ), "A relation extraction must not silently reclassify an existing identity"
    assert (
        await session.scalar(
            select(func.count()).select_from(Entity).where(Entity.name == product)
        )
        == 1
    )
    await session.rollback()


@pytest.mark.asyncio
async def test_live_extraction_retains_relationships_and_cross_subject_context(
    workflow_session, monkeypatch
):
    token = uuid4().hex[:8]
    person, company = f"Casey Vale {token}", f"Helix Labs {token}"
    quote = f"{person} co-founded {company} on April 1, 1993."
    for target in [
        "investos.workers.extraction.CoverageWorker.audit_subject_coverage",
        "investos.workers.extraction.SourceLearningService.learn_from_source",
    ]:
        monkeypatch.setattr(target, AsyncMock(return_value={}))
    monkeypatch.setattr(
        "investos.workers.extraction.OperatingLoopService.refresh_subject",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        "investos.workers.extraction.WatcherService.evaluate_new_evidence",
        AsyncMock(return_value=0),
    )
    session = workflow_session
    evidence, item = await source_fixture(session, quote)
    evidence.is_processed = False
    item.processing_status = "extraction_pending"
    evidence.raw_content_ref = "synthetic/source.txt"
    await session.flush()
    worker = ExtractionWorker(session)
    worker.storage.get_object = AsyncMock(return_value=quote.encode())
    worker._extract_structured_data = AsyncMock(
        return_value={
            "primary_subject": company,
            "subject_type": "entity",
            "entity_type": "company",
            "summary": quote,
            "relevance_assessment": {
                "status": "relevant",
                "target_supported": True,
                "reason": "Synthetic source names both subjects",
                "supported_subjects": [person, company],
            },
            "events": [
                {
                    "subject_name": person,
                    "subject_type": "entity",
                    "entity_type": "person",
                    "relationship_to_primary_subject": "Co-founder of the company",
                    "title": "Company founding",
                    "description": quote,
                    "event_type": "founding",
                    "event_time_raw": "1993-04-01",
                }
            ],
            "facts": [],
            "claims": [],
            "fundamental_metrics": [],
            "market_setup_signals": [],
            "relationships": [relationship(person, company, quote)],
        }
    )
    outcome = await worker.process_evidence(evidence.id)
    assert worker._extract_structured_data.await_count == 1, outcome
    entities = {
        e.name: e
        for e in (
            await session.scalars(
                select(Entity).where(Entity.name.in_([person, company]))
            )
        ).all()
    }
    context_edges = (
        await session.scalars(
            select(Edge).where(
                Edge.target_type == "entity",
                Edge.target_id == entities[company].id,
                Edge.relationship_type == "context_for",
            )
        )
    ).all()
    assert context_edges, "Cross-subject event context was discarded"
    claims = (
        await session.scalars(select(Claim).where(Claim.source_item_id == item.id))
    ).all()
    assert len(claims) == 1 and claims[0].claim_type == "relationship:co_founded"
    # This product path commits; its synthetic records live only in the disposable test DB.


async def test_extraction_records_its_checks_with_the_model_call_that_answered(
    workflow_session, monkeypatch
):
    from investos.core.llm import answered_call

    token = uuid4().hex[:8]
    person, company = f"Casey Vale {token}", f"Helix Labs {token}"
    quote = f"{person} co-founded {company} on April 1, 1993."
    for target in [
        "investos.workers.extraction.CoverageWorker.audit_subject_coverage",
        "investos.workers.extraction.SourceLearningService.learn_from_source",
    ]:
        monkeypatch.setattr(target, AsyncMock(return_value={}))
    monkeypatch.setattr(
        "investos.workers.extraction.OperatingLoopService.refresh_subject",
        AsyncMock(return_value={}),
    )
    monkeypatch.setattr(
        "investos.workers.extraction.WatcherService.evaluate_new_evidence",
        AsyncMock(return_value=0),
    )
    recorded = AsyncMock()
    monkeypatch.setattr("investos.workers.extraction.record_answer_checks", recorded)
    session = workflow_session
    evidence, item = await source_fixture(session, quote)
    evidence.is_processed = False
    item.processing_status = "extraction_pending"
    evidence.raw_content_ref = "synthetic/source.txt"
    await session.flush()
    worker = ExtractionWorker(session)
    worker.storage.get_object = AsyncMock(return_value=quote.encode())
    call_id = uuid4()

    def event(title, supporting_quote):
        return {
            "subject_name": company,
            "subject_type": "entity",
            "entity_type": "company",
            "relationship_to_primary_subject": "The company itself",
            "title": title,
            "description": quote,
            "event_type": "founding",
            "event_time_raw": "1993-04-01",
            "supporting_quote": supporting_quote,
        }

    async def answer(*args, **kwargs):
        answered_call.set(call_id)  # as the model client does when one answers
        return {
            "primary_subject": company,
            "subject_type": "entity",
            "entity_type": "company",
            "summary": quote,
            "relevance_assessment": {
                "status": "relevant",
                "target_supported": True,
                "reason": "Synthetic source names both subjects",
                "supported_subjects": [person, company],
            },
            "events": [
                event("Company founding", quote),
                event("Company founding announced", "words that are not in it"),
            ],
            "facts": [],
            "claims": [],
            "fundamental_metrics": [],
            "market_setup_signals": [],
            "relationships": [
                relationship(person, company, quote),
                relationship(person, company, "a quotation the source lacks"),
            ],
        }

    worker._extract_structured_data = answer
    await worker.process_evidence(evidence.id)
    recorded.assert_awaited_once_with(
        call_id,
        {
            "relationships": {"kept": 1, "rejected": 1},
            "quotes": {"found": 1, "missing": 1},
        },
    )
