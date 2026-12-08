"""Testing a model connection sends Prophet's real work, not a one-line prompt.

After a one-line check passed, the next real request on the same connection
failed 189 times of 453 (7 days to 2026-12-08): the check was 104 characters,
real requests a median of about 15,900.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from investos.config import settings
from investos.models.evidence import RawEvidence, SourceItem
from investos.models.source import Source
from investos.workers.extraction import EXTRACTION_SCHEMA, ExtractionWorker
from tests.test_investor_workflows import workflow_session  # noqa: F401

DOCUMENT = "Revenue rose on data-centre demand. " * 400


async def _document(session, source_type, title, *, minutes_ago):
    source = Source(name=f"Check {uuid4().hex}", source_type=source_type)
    session.add(source)
    await session.flush()
    evidence = RawEvidence(
        source_id=source.id,
        source_item_type=source_type,
        title=title,
        created_at=datetime.now(UTC) + timedelta(days=1, minutes=-minutes_ago),
    )
    session.add(evidence)
    await session.flush()
    session.add(
        SourceItem(
            raw_evidence_id=evidence.id,
            source_id=source.id,
            extracted_text=DOCUMENT,
            processing_status="processed",
        )
    )
    await session.flush()


async def test_the_check_is_the_readers_request_over_a_public_document(
    workflow_session,  # noqa: F811
):
    # The newest document is private (a note), so the check takes the public one.
    await _document(workflow_session, "filing", "Public filing", minutes_ago=5)
    await _document(workflow_session, "manual_note", "Private note", minutes_ago=1)

    request = await ExtractionWorker(workflow_session).connection_check_request()

    assert request["role"] == "bulk" and request["public"] is True
    assert request["schema"] is EXTRACTION_SCHEMA
    assert request["timeout_seconds"] == settings.EXTRACTION_LLM_TIMEOUT_SECONDS
    assert "Evidence title: Public filing" in request["user_prompt"]
    assert "Private note" not in request["user_prompt"]
    # One reading window, the size the reader sends.
    assert len(request["user_prompt"]) > settings.EVIDENCE_EXTRACTION_WINDOW_CHARS
    assert request["system_prompt"] == (
        ExtractionWorker(workflow_session)._structured_extraction_system_prompt()
    )
