"""A page captured by research is named by its own title in source references."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

from investos.models.evidence import RawEvidence
from investos.services.evidence_provenance import build_evidence_source_reference
from investos.services.graph import GraphService
from investos.services.source import SourceService
from tests.test_investor_workflows import source_records, workflow_session  # noqa: F401


def _evidence(metadata):
    return RawEvidence(
        id=uuid4(),
        url="https://synthetic.test/article",
        title="Research on Synthetic Co: What changed in the quarter?",
        source_item_type="web_research",
        metadata_json=metadata,
        author=None,
        created_at=datetime(2026, 12, 2, tzinfo=UTC),
    )


def _source():
    return SimpleNamespace(
        id=uuid4(), name="synthetic.test", source_type="web_research", url=None
    )


def test_a_research_capture_is_named_by_its_page(monkeypatch):
    monkeypatch.setattr(
        "investos.services.evidence_provenance.SourceService._evidence_origin_summary",
        lambda evidence, source: {
            "origin_kind": "research",
            "origin_label": "Research",
            "origin_detail": None,
        },
    )
    source = _source()
    source.name = "Synthetic issuer research"
    with_page = build_evidence_source_reference(
        source_item_id=None,
        raw_evidence=_evidence({"page_title": "Synthetic Co beats estimates"}),
        source=source,
    )
    assert with_page.title == "Synthetic Co beats estimates"
    assert with_page.source_name == "Synthetic issuer research"
    assert with_page.publication_host == "synthetic.test"
    # Captures from before page titles were kept keep the evidence title.
    legacy = build_evidence_source_reference(
        source_item_id=None, raw_evidence=_evidence({}), source=_source()
    )
    assert legacy.title.startswith("Research on Synthetic Co")


async def test_captured_source_does_not_use_the_generated_research_title(
    workflow_session,
):
    session = workflow_session
    record, _ = await source_records(session)
    record.url = "https://synthetic.test/source?edition=international"
    record.title = "Source outcome follow-up for Synthetic Co"
    record.metadata_json = {
        "content_origin": "direct_page",
        "search_title": record.title,
    }
    await session.flush()

    expected = "Captured source from synthetic.test"
    assert record.display_title == expected
    assert (
        await session.scalar(
            select(RawEvidence.display_title).where(RawEvidence.id == record.id)
        )
        == expected
    )
    source = await SourceService(session).get_evidence_detail(record.id)
    assert source["title"] == expected
    assert source["metadata"]["search_title"] == record.title
    hits = await GraphService(session).search_nodes(query=record.title, limit=10)
    assert any(hit.node_id == record.id and hit.label == expected for hit in hits)


async def test_wrong_subject_receipt_is_searchable_by_page_title(workflow_session):
    session = workflow_session
    record, _ = await source_records(session)
    record.title = "Discovery for Example Materials"
    record.metadata_json = {
        "page_title": "Regional utility rate schedule",
        "knowledge_promotion_status": "quarantined",
    }
    await session.commit()
    source = await SourceService(session).get_evidence_detail(record.id)
    assert source["title"] == "Regional utility rate schedule"
    result = await GraphService(session).search_nodes(query=source["title"], limit=10)
    assert any(
        hit.node_id == record.id
        and hit.label == source["title"]
        and hit.subtitle == "Excluded from active knowledge"
        for hit in result
    )
