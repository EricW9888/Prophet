"""A page captured by research is named by its own title in source references."""

from types import SimpleNamespace
from uuid import uuid4

from investos.services.evidence_provenance import build_evidence_source_reference


def _evidence(metadata):
    return SimpleNamespace(
        id=uuid4(),
        url="https://synthetic.test/article",
        title="Research on Synthetic Co: What changed in the quarter?",
        source_item_type="web_research",
        metadata_json=metadata,
        author=None,
        created_at="2026-12-02T00:00:00Z",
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
    with_page = build_evidence_source_reference(
        source_item_id=None,
        raw_evidence=_evidence({"page_title": "Synthetic Co beats estimates"}),
        source=_source(),
    )
    assert with_page.title == "Synthetic Co beats estimates"
    # Captures from before page titles were kept keep the evidence title.
    legacy = build_evidence_source_reference(
        source_item_id=None, raw_evidence=_evidence({}), source=_source()
    )
    assert legacy.title.startswith("Research on Synthetic Co")
