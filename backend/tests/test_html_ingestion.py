import asyncio
import io
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from reportlab.pdfgen import canvas

from investos.api.routes.ingestion import ingest_url
from investos.core.url_security import (
    PublicDocument,
    UrlFetchNetworkError,
    fetch_public_document,
)
from investos.schemas.evidence import UrlEvidenceCreate
from investos.services.ingestion import (
    FetchedUrlDocument,
    IngestionService,
    SourceContentUnavailable,
    _html_to_text,
    retained_edgar_document_url,
)
from investos.services.source import SourceService
from tests.test_chat_attachments import pdf_bytes


def html_document(url, html):
    return PublicDocument(url, html.encode(), "text/html", "utf-8")


def test_page_text_excludes_executable_code_and_decodes_entities():
    html = '<html><style>hidden { color: red }</style><script>if (a < b) { window.fake = "invented claim"; }</script><main><p>Revenue &amp; margins</p><p>Actual report.</p></main></html>'
    assert _html_to_text(html) == "Revenue & margins Actual report."
    # A missing closing raw-text tag must not leak executable content either.
    assert _html_to_text("Visible<script>" + "<script>" * 10000) == "Visible"


def test_inline_xbrl_text_preserves_visible_facts_and_omits_the_hidden_header():
    html = (
        '<html xmlns:report="http://www.xbrl.org/2013/inlineXBRL">'
        '<div style="display:none"><report:header><report:hidden>'
        "<report:nonNumeric>internal-only</report:nonNumeric>"
        "</report:hidden><report:resources>context units</report:resources>"
        "</report:header></div>"
        "<main>Revenue <report:nonFraction>120</report:nonFraction> million."
        "<report:continuation> See note 1.</report:continuation></main></html>"
    )
    assert _html_to_text(html) == "Revenue 120 million. See note 1."


def test_retained_primary_filing_link_requires_the_same_sec_accession():
    index = "https://www.sec.gov/Archives/edgar/data/123/000000012326000456/0000000123-26-000456-index.htm"
    primary = (
        "https://www.sec.gov/Archives/edgar/data/123/000000012326000456/annual.htm"
    )
    assert retained_edgar_document_url(index, primary) == primary
    assert retained_edgar_document_url(index, index) is None
    assert (
        retained_edgar_document_url(index, primary.replace("000456", "000457")) is None
    )
    assert (
        retained_edgar_document_url(index, primary.replace("www.sec.gov", "other.test"))
        is None
    )


async def test_url_entry_point_retains_assisted_origin_in_source_receipts(monkeypatch):
    ingest = AsyncMock(return_value=object())
    monkeypatch.setattr(IngestionService, "ingest_url", ingest)
    await ingest_url(UrlEvidenceCreate(url="https://example.test/source"), None)
    arguments = ingest.call_args.kwargs
    origin = SourceService._evidence_origin_summary(
        SimpleNamespace(
            metadata_json=arguments["metadata_json"],
            source_item_type=arguments["source_item_type"],
            url=arguments["url"],
        ),
        SimpleNamespace(source_type="web_research"),
    )
    assert origin["origin_kind"] == "manual"
    assert origin["origin_label"] == "Submitted URL"
    assert "not independently discovered" in origin["origin_detail"]


async def test_real_url_document_parsing_does_not_block_event_loop(monkeypatch):
    service = IngestionService(None)
    service._fetch_public_document = AsyncMock(
        return_value=html_document("https://example.test/a", "<p>Actual report</p>")
    )
    original = service._parse_url_document
    entered = threading.Event()
    release = threading.Event()

    def slow_parse(url, html):
        entered.set()
        assert release.wait(2)
        return original(url, html)

    monkeypatch.setattr(service, "_parse_url_document", slow_parse)
    task = asyncio.create_task(service.fetch_url_document("https://example.test/a"))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        # This coroutine can run while the actual parsing path is occupied.
        await asyncio.sleep(0)
    finally:
        release.set()
    result = await task
    assert result.content == "Actual report"


@pytest.mark.parametrize(
    "document_location",
    ["inline", "joint_filing", "different_filing", "different_site"],
)
async def test_edgar_index_fetches_sequence_one_from_the_same_filing(document_location):
    directory = "/Archives/edgar/data/123456/000012345626000001/"
    index = f"https://www.sec.gov{directory}0000123456-26-000001-index.htm"
    joint_document = "/Archives/edgar/data/789012/000012345626000001/xslSCHEDULE_13D_X02/primary_doc.xml"
    href = {
        "inline": f"/ix?doc={directory}operating-update.htm",
        "joint_filing": joint_document,
        "different_filing": joint_document.replace(
            "000012345626000001", "000012345626000002"
        ),
        "different_site": "/ix?doc=https://example.test/unrelated.htm",
    }[document_location]
    document_path = (
        joint_document
        if document_location == "joint_filing"
        else f"{directory}operating-update.htm"
    )
    document = f"https://www.sec.gov{document_path}"
    html = f"""<table summary="Document Format Files">
       <tr><th>Seq</th><th>Description</th><th>Document</th></tr>
       <tr><td>1</td><td>Current report</td><td><a href="{href}">Main document</a></td></tr>
       <tr><td>2</td><td>Exhibit</td><td><a href="exhibit.htm">Exhibit</a></td></tr>
       </table>"""
    service = IngestionService(None)
    service._fetch_public_document = AsyncMock(
        side_effect=[
            html_document(index, html),
            html_document(document, "<p>The commission declined the application.</p>"),
        ]
    )
    if document_location not in {"inline", "joint_filing"}:
        with pytest.raises(ValueError, match="supported primary filing"):
            await service.fetch_url_document(index)
        service._fetch_public_document.assert_awaited_once_with(index)
        return
    result = await service.fetch_url_document(index)
    assert result.url == index
    assert result.canonical_url == document
    assert result.source_item_type == "filing"
    assert result.content == "The commission declined the application."
    assert [
        call.args[0] for call in service._fetch_public_document.await_args_list
    ] == [
        index,
        document,
    ]


@pytest.mark.parametrize("matches_accession", [True, False])
async def test_edgar_missing_index_reads_primary_document_from_complete_submission(
    matches_accession,
):
    root = "https://www.sec.gov/Archives/edgar/data/123456"
    accession = "0000123456-26-000001"
    index = f"{root}/000012345626000001/{accession}-index.htm"
    complete = f"{root}/{accession}.txt"
    submitted_accession = accession if matches_accession else "0000123456-26-000002"
    sgml = f"""<SEC-HEADER>
ACCESSION NUMBER: {submitted_accession}
</SEC-HEADER>
<DOCUMENT>
<TYPE>EX-99
<SEQUENCE>2
<FILENAME>exhibit.htm
<TEXT>
<p>The exhibit reports quarterly deliveries.</p>
</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>8-K
<SEQUENCE>1
<FILENAME>report.htm
<TEXT>
<p>The commission declined the application.</p>
</TEXT>
</DOCUMENT>
"""
    service = IngestionService(None)
    service._fetch_public_document = AsyncMock(
        side_effect=[
            UrlFetchNetworkError("Missing index", status_code=404),
            PublicDocument(complete, sgml.encode(), "text/plain", "utf-8"),
        ]
    )

    if not matches_accession:
        with pytest.raises(SourceContentUnavailable, match="requested accession"):
            await service.fetch_url_document(index)
        return
    result = await service.fetch_url_document(index)

    assert result.url == index
    assert result.canonical_url == complete
    assert result.source_item_type == "filing"
    # The primary document comes first; the press-release exhibit follows,
    # labelled, instead of being dropped.
    assert result.content.startswith("The commission declined the application.")
    assert "Exhibit EX-99" in result.content
    assert result.content.endswith("The exhibit reports quarterly deliveries.")
    assert result.public_time is None
    assert result.capture_metadata["edgar_primary_filename"] == "report.htm"
    assert result.capture_metadata["edgar_exhibits"] == [{"type": "EX-99"}]
    assert [
        call.args[0] for call in service._fetch_public_document.await_args_list
    ] == [
        index,
        complete,
    ]


async def test_url_intake_retains_material_after_previous_character_cutoff():
    service = IngestionService(None)
    content = (
        "Administrative disclosure.\n" * 1200
        + "Correction: the operating license has not been granted."
    )
    published = datetime(2026, 11, 1, tzinfo=UTC)
    service.fetch_url_document = AsyncMock(
        return_value=FetchedUrlDocument(
            url="https://example.test/report",
            canonical_url="https://example.test/report",
            title="Synthetic report",
            content=content,
            public_time=published,
        )
    )
    service._get_or_create_source = AsyncMock(return_value=SimpleNamespace(id=uuid4()))
    service.ingest_text = AsyncMock(return_value=object())
    await service.ingest_url("https://example.test/report", process_now=False)
    payload = service.ingest_text.await_args.args[0]
    assert payload.content == content
    assert payload.public_time == published
    assert service.ingest_text.await_args.kwargs["process_now"] is False


@pytest.mark.parametrize("mime", ["application/pdf", "application/octet-stream"])
async def test_public_pdf_redirect_keeps_page_text_and_provenance(monkeypatch, mime):
    start = "https://example.test/latest-report"
    original = "https://example.test/download/284"

    async def resolve(_host, _port):
        return ["93.184.216.34"]

    def response(request):
        if request.url.path == "/latest-report":
            return httpx.Response(302, headers={"Location": original})
        return httpx.Response(200, headers={"Content-Type": mime}, content=pdf_bytes())

    async def guarded_fetch(url, **kwargs):
        return await fetch_public_document(
            url, resolver=resolve, transport=httpx.MockTransport(response), **kwargs
        )

    monkeypatch.setattr(
        "investos.services.ingestion.fetch_public_document", guarded_fetch
    )
    service = IngestionService(None)
    service._get_or_create_source = AsyncMock(return_value=SimpleNamespace(id=uuid4()))
    service.ingest_text = AsyncMock()
    await service.ingest_url(start, process_now=False)
    payload = service.ingest_text.await_args.args[0]
    assert payload.url == start
    assert payload.metadata_json["canonical_source_url"] == original
    assert payload.metadata_json["representation"] == "pdf_text"
    assert payload.metadata_json["content_type"] == "text/plain"
    assert payload.metadata_json["source_coverage"]["pages_with_text"] == 2
    assert "[Page 2]\nSynthetic page 2" in payload.content


async def test_empty_pdf_text_layer_cannot_become_evidence():
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.rect(72, 72, 200, 100, stroke=1)
    pdf.showPage()
    pdf.save()
    service = IngestionService(None)
    service._fetch_public_document = AsyncMock(
        return_value=PublicDocument(
            "https://example.test/scan", buffer.getvalue(), "application/pdf", "utf-8"
        )
    )
    with pytest.raises(SourceContentUnavailable, match="no readable text layer"):
        await service.fetch_url_document("https://example.test/scan")


async def test_an_earnings_8k_is_read_with_its_press_release_exhibits():
    directory = "/Archives/edgar/data/123456/000012345626000009/"
    index = f"https://www.sec.gov{directory}0000123456-26-000009-index.htm"
    primary = f"https://www.sec.gov{directory}report.htm"
    release = f"https://www.sec.gov{directory}ex99-1.htm"
    letter = f"https://www.sec.gov{directory}ex99-2.htm"
    html = f"""<table summary="Document Format Files">
       <tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>
       <tr><td>1</td><td>8-K</td><td><a href="{directory}report.htm">report.htm</a></td><td>8-K</td><td>30000</td></tr>
       <tr><td>2</td><td>PRESS RELEASE</td><td><a href="{directory}ex99-1.htm">ex99-1.htm</a></td><td>EX-99.1</td><td>90000</td></tr>
       <tr><td>3</td><td>SHAREHOLDER LETTER</td><td><a href="{directory}ex99-2.htm">ex99-2.htm</a></td><td>EX-99.2</td><td>90000</td></tr>
       <tr><td>4</td><td>XBRL SCHEMA</td><td><a href="{directory}schema.xsd">schema.xsd</a></td><td>EX-101.SCH</td><td>9000</td></tr>
       </table>"""
    service = IngestionService(None)
    service._fetch_public_document = AsyncMock(
        side_effect=[
            html_document(index, html),
            html_document(
                primary, "<p>Item 2.02. The release is attached as Exhibit 99.1.</p>"
            ),
            html_document(
                release, "<p>Quarterly deliveries were 412,000 vehicles.</p>"
            ),
            UrlFetchNetworkError("Gone", status_code=404),
        ]
    )

    result = await service.fetch_url_document(index)

    assert result.content.startswith("Item 2.02. The release is attached")
    assert "Exhibit EX-99.1: PRESS RELEASE" in result.content
    assert "Quarterly deliveries were 412,000 vehicles." in result.content
    # One unreadable exhibit is noted, not fatal; the XBRL schema is not read.
    assert result.capture_metadata["edgar_exhibits"] == [
        {"type": "EX-99.1", "url": release},
        {"type": "EX-99.2", "url": letter, "error": "UrlFetchNetworkError"},
    ]
    assert [c.args[0] for c in service._fetch_public_document.await_args_list] == [
        index,
        primary,
        release,
        letter,
    ]


def test_the_sec_acceptance_time_is_read_from_the_filing_index():
    """2026-12-06: 99% of a week's filings had no publication time, so an
    issuer's denial in one counted as undated and left the briefing."""
    from datetime import UTC, datetime

    from investos.services.ingestion import edgar_accepted_time

    html = """<div class="formGrouping">
      <div class="infoHead">Filing Date</div><div class="info">2026-12-01</div>
      <div class="infoHead">Accepted</div>
      <div class="info">2026-12-01 06:03:49</div></div>"""
    assert edgar_accepted_time(html) == datetime(2026, 12, 1, 11, 3, 49, tzinfo=UTC)
    assert edgar_accepted_time("<p>No acceptance block</p>") is None


async def test_a_filing_without_its_own_date_takes_the_sec_acceptance_time():
    from datetime import UTC, datetime

    directory = "/Archives/edgar/data/123456/000012345626000003/"
    index = f"https://www.sec.gov{directory}0000123456-26-000003-index.htm"
    document = f"https://www.sec.gov{directory}report.htm"
    html = f"""<div class="infoHead">Accepted</div>
       <div class="info">2026-12-01 06:03:49</div>
       <table summary="Document Format Files">
       <tr><th>Seq</th><th>Description</th><th>Document</th></tr>
       <tr><td>1</td><td>Current report</td><td><a href="{directory}report.htm">Main</a></td></tr>
       </table>"""
    service = IngestionService(None)
    service._fetch_public_document = AsyncMock(
        side_effect=[
            html_document(index, html),
            html_document(document, "<p>The company has not decided.</p>"),
        ]
    )
    result = await service.fetch_url_document(index)
    assert result.public_time == datetime(2026, 12, 1, 11, 3, 49, tzinfo=UTC)


async def test_a_redirect_to_a_sign_in_form_is_not_captured_as_the_page():
    service = IngestionService(None)
    sign_in = (
        "<html><title>Sign in - Accounts</title><form><input type=email name=identifier>"
        '<input type="password" name="hiddenPassword"></form></html>'
    )
    service._fetch_public_document = AsyncMock(
        return_value=html_document(
            "https://accounts.example.test/signin?continue=x", sign_in
        )
    )
    with pytest.raises(SourceContentUnavailable, match="sign-in form") as raised:
        await service.fetch_url_document("https://example.test/find-your-phone")
    assert raised.value.retryable is False

    # An article with a login box in its header was not redirected: it is kept.
    article = '<main><p>Quarterly revenue rose.</p></main><form><input type="password"></form>'
    service._fetch_public_document = AsyncMock(
        return_value=html_document("https://example.test/news/a/", article)
    )
    document = await service.fetch_url_document("https://example.test/news/a")
    assert "Quarterly revenue rose." in document.content

    # A redirect to a page that asks for no password is an ordinary move.
    service._fetch_public_document = AsyncMock(
        return_value=html_document(
            "https://example.test/news/b", "<p>Moved article.</p>"
        )
    )
    assert (
        "Moved article."
        in (await service.fetch_url_document("https://example.test/b")).content
    )
