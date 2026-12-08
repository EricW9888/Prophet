"""Source feedback lists the documents Prophet took knowledge from."""

from uuid import uuid4

from investos.models.evidence import EvidenceProcessingState, RawEvidence
from investos.models.source import Source
from investos.services.source import SourceService
from tests.test_investor_workflows import workflow_session  # noqa: F401


async def _evidence(session, title, objects):
    source = Source(name=f"Feed {uuid4().hex}", source_type="official")
    session.add(source)
    await session.flush()
    evidence = RawEvidence(source_id=source.id, source_item_type="filing", title=title)
    session.add(evidence)
    await session.flush()
    if objects is not None:
        session.add(
            EvidenceProcessingState(
                raw_evidence_id=evidence.id, persisted_object_count=objects
            )
        )
        await session.flush()
    return evidence


async def test_only_documents_prophet_used_are_offered_for_rating(
    workflow_session,  # noqa: F811
):
    tag = uuid4().hex[:8]
    used = await _evidence(workflow_session, f"Used {tag}", 3)
    await _evidence(workflow_session, f"Read, nothing kept {tag}", 0)
    await _evidence(workflow_session, f"Never read {tag}", None)

    service = SourceService(workflow_session)
    everything = {row["title"] for row in await service.list_recent_evidence(200)}
    offered = {
        row["title"] for row in await service.list_recent_evidence(200, used_only=True)
    }

    assert {f"Used {tag}", f"Never read {tag}"} <= everything
    assert f"Used {tag}" in offered
    assert not {f"Read, nothing kept {tag}", f"Never read {tag}"} & offered
    assert str(used.id) in {
        str(row["id"])
        for row in await service.list_recent_evidence(200, used_only=True)
    }
