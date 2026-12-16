"""What matters now: recall, a relative ranking by the model, and its fallbacks."""

from unittest.mock import AsyncMock

import pytest

from investos.services import briefing
from investos.services.briefing import BriefingStory


def _stories(count):
    return [
        BriefingStory(
            key=f"evidence:{index}",
            evidence_id=f"receipt-{index}",
            statements=[f"Synthetic statement {index}"],
            statement_context=[
                briefing.BriefingStatementContext(
                    source_passage=f"Original synthetic statement {index}."
                )
            ],
        )
        for index in range(1, count + 1)
    ]


def test_the_models_order_is_kept_and_invented_or_repeated_numbers_are_ignored():
    stories = _stories(3)
    ranked = briefing.apply_ranking(
        stories,
        [
            {
                "story": 3,
                "statement": 1,
                "kind": "danger",
                "impact": {
                    "basis": {"story": 3, "statement": 1},
                    "condition": "If the supply delay persists,",
                    "consequence": "then customers may postpone production.",
                },
            },
            {
                "story": 9,
                "statement": 1,
                "kind": "danger",
            },
            {
                "story": 3,
                "statement": 1,
                "kind": "context",
            },
            {
                "story": 1,
                "statement": 1,
                "kind": "opportunity",
            },
        ],
    )
    assert [story.key for story in ranked] == ["evidence:3", "evidence:1"]
    assert ranked[0].kind == "danger"
    assert ranked[0].why_it_matters == (
        "If the supply delay persists, customers may postpone production."
    )
    assert ranked[0].impact_basis.evidence_id == "receipt-3"


def test_the_explanation_uses_its_selected_claim_and_its_own_timing():
    story = BriefingStory(
        key="evidence:multi-topic",
        evidence_id="receipt-multi-topic",
        subjects=["Acquirer", "Supplier"],
        when="2026-01-03",
        when_label="published",
        statements=["Acquirer opened talks.", "Supplier delayed equipment delivery."],
        statement_context=[
            briefing.BriefingStatementContext(
                subject="Acquirer", when="2026-01-03", when_label="published"
            ),
            briefing.BriefingStatementContext(
                subject="Supplier",
                when="2026-01-02",
                when_label="happened",
                claim_kind="reported_fact",
                source_passage="Supplier has delayed the new equipment delivery.",
            ),
        ],
    )
    ranked = briefing.apply_ranking(
        [story],
        [
            {"story": 1, "statement": 3, "kind": "danger"},
            {
                "story": 1,
                "statement": 2,
                "kind": "danger",
                "impact": {
                    "basis": {"story": 1, "statement": 2},
                    "condition": "shipment slips further",
                    "consequence": "customer capacity may be delayed.",
                },
                "next_check": "Has Supplier disclosed a new shipment date?",
            },
        ],
    )
    assert len(ranked) == 1
    assert ranked[0].lead_statement == "Supplier delayed equipment delivery."
    assert ranked[0].subjects == ["Supplier"]
    assert (ranked[0].when, ranked[0].when_label) == ("2026-01-02", "happened")
    assert ranked[0].next_check == "Has Supplier disclosed a new shipment date?"
    assert ranked[0].lead_claim_kind == "reported_fact"
    assert ranked[0].impact_basis.source_passage == (
        "Supplier has delayed the new equipment delivery."
    )


def test_grouped_reporting_takes_one_slot_and_same_page_can_cover_another_event():
    reports = _stories(3)
    reports[0].statements = [
        "An agency is considering export licenses.",
        "A port closure is delaying equipment shipments.",
    ]
    reports[1].statements = ["A second outlet relayed the planned licensing change."]
    reports[2].statements = ["A supplier reports lower transit costs."]
    ranked = briefing.apply_ranking(
        reports,
        [
            {
                "story": 1,
                "statement": 1,
                "kind": "context",
                "related_reporting": [
                    {"story": 2, "statement": 1},
                    {"story": 3, "statement": 12},
                ],
                "impact": {
                    "basis": {"story": 3, "statement": 1},
                    "condition": "the license changes",
                    "consequence": "manufacturers will save on shipping.",
                },
            },
            {"story": 2, "statement": 1, "kind": "opportunity"},
            {"story": 1, "statement": 2, "kind": "danger"},
            {"story": 3, "statement": 1, "kind": "context"},
        ],
    )
    assert [story.lead_statement for story in ranked] == [
        reports[0].statements[0],
        reports[0].statements[1],
        reports[2].statements[0],
    ]
    assert [r.evidence_id for r in ranked[0].related_reporting] == ["receipt-2"]
    assert ranked[0].impact_basis is None and ranked[0].why_it_matters is None


def test_receipt_without_a_bound_passage_keeps_the_next_check_without_an_impact():
    story = _stories(1)[0]
    story.statement_context[0].source_passage = None
    [card] = briefing.apply_ranking(
        [story],
        [
            {
                "story": 1,
                "statement": 1,
                "kind": "context",
                "impact": {
                    "basis": {"story": 1, "statement": 1},
                    "condition": "orders increase",
                    "consequence": "capacity utilization may rise.",
                },
                "next_check": "Did the company report a change in its orders?",
            }
        ],
    )
    assert card.next_check is not None
    assert card.impact_basis is None and card.why_it_matters is None


def test_relevance_can_explain_a_card_without_claiming_an_economic_consequence():
    story = _stories(1)[0]
    reason = "The regulator's proposed reporting deadline sets a date to reassess compliance costs."
    [card] = briefing.apply_ranking(
        [story],
        [
            {
                "story": 1,
                "statement": 1,
                "kind": "context",
                "relevance": {
                    "basis": {"story": 1, "statement": 1},
                    "explanation": reason,
                },
                "next_check": "When will the regulator publish the final deadline?",
            }
        ],
    )
    assert card.decision_relevance == reason
    assert card.relevance_basis.evidence_id == story.evidence_id
    assert card.relevance_basis.source_passage == "Original synthetic statement 1."
    assert card.why_it_matters is None


@pytest.mark.parametrize(
    "basis", [{"story": 1, "statement": 1}, {"story": 2, "statement": 1}]
)
def test_relevance_cannot_use_an_unbound_passage_or_an_unrelated_document(basis):
    stories = _stories(2)
    stories[0].statement_context[0].source_passage = None
    [card] = briefing.apply_ranking(
        stories,
        [
            {
                "story": 1,
                "statement": 1,
                "kind": "context",
                "relevance": {"basis": basis, "explanation": "Unverified explanation."},
            }
        ],
    )
    assert card.decision_relevance is None
    assert card.relevance_basis is None


async def test_cached_cards_identify_the_document_host_instead_of_the_catalog():
    from uuid import uuid4

    evidence_id = uuid4()
    story = _stories(1)[0].model_copy(
        update={
            "evidence_id": str(evidence_id),
            "source_name": "Synthetic stock profile",
            "url": "https://issuer.example.test/",
        }
    )
    session = AsyncMock()
    session.execute.return_value = [
        (evidence_id, "https://www.news.example.test/article")
    ]
    result = await briefing._label_saved_publishers(
        session, briefing.Briefing(stories=[story])
    )
    [card] = result.stories
    assert card.source_name == "news.example.test"
    assert card.url == "https://www.news.example.test/article"
    assert story.source_name == "Synthetic stock profile"


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(briefing, "_path", lambda: tmp_path / "briefing.json")
    monkeypatch.setattr(
        briefing, "_feedback_path", lambda: tmp_path / "briefing-feedback.json"
    )
    monkeypatch.setattr(
        briefing, "candidate_stories", AsyncMock(return_value=_stories(2))
    )
    monkeypatch.setattr(
        briefing,
        "holdings_context",
        AsyncMock(
            return_value=[
                {
                    "ticker": "SYN",
                    "name": "Synthetic",
                    "weight_pct": 100.0,
                    "day_change_pct": 1.0,
                }
            ]
        ),
    )
    model = AsyncMock(
        return_value={
            "ranked": [
                {
                    "story": 2,
                    "statement": 1,
                    "kind": "danger",
                }
            ]
        }
    )
    monkeypatch.setattr(briefing, "call_llm_json", model)
    monkeypatch.setattr(
        briefing,
        "review_ranking",
        AsyncMock(side_effect=lambda proposals, *_args, **_kwargs: proposals),
    )
    return model


async def test_the_briefing_releases_its_database_connection_before_model_work(
    isolated, monkeypatch
):
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from investos.config import settings

    engine = create_async_engine(
        settings.SQLALCHEMY_DATABASE_URI, pool_size=1, max_overflow=0, pool_timeout=1
    )

    async def candidates(session):
        await session.execute(text("select 1"))
        return _stories(2)

    async def read_while_the_model_is_working():
        async with engine.connect() as connection:
            assert await connection.scalar(text("select 1")) == 1

    async def rank(**_):
        await read_while_the_model_is_working()
        return isolated.return_value

    async def review(proposals, *_args, **_kwargs):
        await read_while_the_model_is_working()
        return proposals

    monkeypatch.setattr(briefing, "candidate_stories", candidates)
    monkeypatch.setattr(briefing, "call_llm_json", rank)
    monkeypatch.setattr(briefing, "review_ranking", review)
    try:
        async with async_sessionmaker(engine)() as session:
            assert (await briefing.refresh_briefing(session))["status"] == "ranked"
    finally:
        await engine.dispose()


async def test_a_ranking_is_stored_and_unchanged_candidates_skip_the_model(isolated):
    result = await briefing.refresh_briefing(AsyncMock())
    assert result["status"] == "ranked"
    stored = briefing.read_briefing()
    assert stored.basis == "model"
    assert [story.key for story in stored.stories] == ["evidence:2"]
    assert result["publication"]["generated_at"] == stored.generated_at.isoformat()
    story = stored.stories[0]
    assert result["publication"]["stories"] == [
        {
            "evidence_id": story.evidence_id,
            "title": story.title,
            "statement": story.lead_statement,
            "relevance_evidence_id": None,
        }
    ]
    # The holdings go to the model with the stories, so it can judge relevance.
    prompt = isolated.await_args.kwargs["user_prompt"]
    assert '"weight_pct": 100.0' in prompt and "Synthetic statement 1" in prompt

    unchanged = await briefing.refresh_briefing(AsyncMock())
    assert unchanged["status"] == "unchanged"
    assert "publication" not in unchanged
    assert isolated.await_count == 1


async def test_unsupported_new_ranking_keeps_the_last_completed_briefing(isolated):
    from investos.core.providers import StructuredGenerationError

    await briefing.refresh_briefing(AsyncMock())
    saved = briefing.read_briefing()
    briefing.holdings_context.return_value[0]["day_change_pct"] = -4.0
    isolated.return_value = {"ranked": [{"story": 1, "statement": 20}]}
    with pytest.raises(
        StructuredGenerationError, match="briefing_has_no_supported_statements"
    ):
        await briefing.refresh_briefing(AsyncMock())
    assert briefing.read_briefing() == saved


@pytest.mark.parametrize(
    ("is_running", "last_status", "expected"),
    [
        (True, "deferred", "running"),
        (False, "deferred", "waiting_for_model"),
        (False, "error", "failed"),
        (False, "ok", None),
    ],
)
async def test_briefing_response_reports_refresh_state_without_replacing_cards(
    isolated, is_running, last_status, expected
):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from investos.api.routes.briefing import router
    from investos.db import get_session

    await briefing.refresh_briefing(AsyncMock())
    saved = briefing.read_briefing()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_session] = lambda: None
    job = SimpleNamespace(
        name="briefing_refresh",
        enabled=True,
        is_running=is_running,
        last_status=last_status,
        detail="private model diagnostic",
    )
    app.state.automation = SimpleNamespace(status=lambda: [job])
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/briefing")
    response.raise_for_status()
    assert briefing.Briefing.model_validate(response.json()) == saved.model_copy(
        update={"refresh_state": expected}
    )
    assert "private model diagnostic" not in response.text


async def test_without_a_ranking_the_recall_order_is_served_and_labelled(isolated):
    current = await briefing.current_briefing(None)
    assert current.basis == "recall"
    assert [story.key for story in current.stories] == ["evidence:1", "evidence:2"]
    isolated.assert_not_awaited()


async def test_review_removes_unrelated_reporting_and_already_answered_check(
    monkeypatch,
):
    from datetime import UTC, datetime

    reporting = {"story": 2, "statement": 1}
    unrelated = {"story": 3, "statement": 1}
    proposals = [
        {
            "story": 1,
            "statement": 1,
            "kind": "context",
            "related_reporting": [unrelated, reporting],
            "impact": {
                "basis": reporting,
                "condition": "the plant opens",
                "consequence": "the company will earn higher margins",
            },
            "next_check": "Did management say it had approved the plant?",
        },
    ]
    model = AsyncMock(
        return_value={
            "decisions": [
                {
                    "card": 1,
                    "keep": True,
                    "keep_impact": False,
                    "relevance": {
                        "basis": {"story": 1, "statement": 1},
                        "explanation": "The issuer's denial removes the reported plant approval from the investment case.",
                    },
                    "related_reporting": [reporting, {"story": 4, "statement": 1}],
                    "next_check": None,
                }
            ]
        }
    )
    monkeypatch.setattr(briefing, "call_llm_json", model)
    [reviewed] = await briefing.review_ranking(
        proposals,
        [
            {
                "story": 1,
                "statements": [
                    {
                        "statement": 1,
                        "text": "The issuer denied approving a plant.",
                        "source_passage": "The board has not approved a plant.",
                    }
                ],
            },
            {"story": 2},
            {"story": 3},
            {"story": 4, "irrelevant": "unselected material"},
        ],
        now=datetime.now(UTC),
    )
    assert reviewed["impact"] is None
    assert reviewed["relevance"]["basis"] == {"story": 1, "statement": 1}
    assert "issuer's denial" in reviewed["relevance"]["explanation"]
    assert reviewed["next_check"] is None
    assert reviewed["related_reporting"] == [reporting]
    assert (
        "The board has not approved a plant." in model.await_args.kwargs["user_prompt"]
    )
    assert "unselected material" not in model.await_args.kwargs["user_prompt"]


async def test_incomplete_review_preserves_the_last_reviewed_briefing(isolated):
    from investos.core.providers import StructuredGenerationError

    await briefing.refresh_briefing(AsyncMock())
    saved = briefing.read_briefing()
    briefing.holdings_context.return_value[0]["day_change_pct"] = -4.0
    briefing.review_ranking.side_effect = StructuredGenerationError(
        "briefing_review_incomplete"
    )
    with pytest.raises(StructuredGenerationError, match="briefing_review_incomplete"):
        await briefing.refresh_briefing(AsyncMock())
    assert briefing.read_briefing() == saved


async def test_an_old_ranking_without_linked_statements_falls_back_to_feed(isolated):
    from datetime import UTC, datetime

    legacy = _stories(1)[0]
    legacy.lead_statement = legacy.statements[0]
    legacy.why_it_matters = "A previously generated assessment"
    briefing._write(
        briefing.Briefing(
            basis="model", generated_at=datetime.now(UTC), stories=[legacy]
        )
    )
    current = await briefing.current_briefing(None)
    assert current.basis == "recall"
    assert current.stories[0].why_it_matters is None
    isolated.assert_not_awaited()


async def test_changed_market_reaction_invalidates_the_existing_ranking(isolated):
    assert (await briefing.refresh_briefing(AsyncMock()))["status"] == "ranked"
    briefing.holdings_context.return_value[0]["day_change_pct"] = -4.0
    assert (await briefing.refresh_briefing(AsyncMock()))["status"] == "ranked"
    assert isolated.await_count == 2


async def test_a_ranking_records_the_model_that_wrote_it(isolated, monkeypatch):
    """Rankings alternated between the main model and a small local fallback,
    with nothing saying which (2026-12-03)."""
    from uuid import UUID

    from investos.core.llm import answered_by, answered_call

    async def answered_by_fallback(**kwargs):
        answered_by.set(("connection-1", "ollama", "synthetic-local:9b"))
        answered_call.set(UUID(int=7))
        return {
            "ranked": [
                {"story": 1, "statement": 1, "kind": "context", "why_it_matters": "x"}
            ]
        }

    monkeypatch.setattr(briefing, "call_llm_json", answered_by_fallback)
    assert (await briefing.refresh_briefing(AsyncMock()))["status"] == "ranked"
    stored = briefing.read_briefing()
    assert stored.produced_by == {
        "model": "synthetic-local:9b",
        "connection": "connection-1",
        "provider": "ollama",
        "model_call_id": str(UUID(int=7)),
    }


def test_the_instructions_forbid_added_facts_and_reversed_direction():
    prompt = briefing.SYSTEM_PROMPT
    assert "add no names, events, numbers" in prompt
    assert "a loss that narrowed" in prompt


async def test_the_issuers_denial_beside_a_quoted_report_reaches_the_ranker(
    monkeypatch,
):
    """2026-12-06: a denied fab plan was briefed as an opportunity. The denial
    followed the quoted sentence in the filing; only the sentence was passed."""
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from uuid import uuid4

    report = "Media reports claimed Synthco plans to build a plant in Ohio."
    denial = " Synthco has neither pursued nor decided on any such plant."
    evidence_id, source_item_id = uuid4(), uuid4()
    item = SimpleNamespace(
        id=uuid4(),
        item_type="fact",
        text=report,
        subject_name="Synthco",
        subject_id=None,
        subject_type=None,
        source_name="sec.gov",
        display_time=datetime(2026, 12, 1, tzinfo=UTC),
        display_time_label="published",
        claim_kind=None,
        tier="hard_fact",
        directness="primary",
        sources=[
            SimpleNamespace(
                raw_evidence_id=uuid4(),
                source_item_id=uuid4(),
                title="Unrelated coverage",
                source_name="Watchlist",
                publication_host="other.example.test",
                url="https://other.example.test/filing",
                url_kind="evidence_item",
                model_dump=lambda: {},
            ),
            SimpleNamespace(
                raw_evidence_id=evidence_id,
                source_item_id=source_item_id,
                title="Synthco report",
                source_name="Company profile",
                publication_host="example.test",
                url="https://example.test/filing",
                url_kind="evidence_item",
                model_dump=lambda: {},
            ),
        ],
    )

    async def timeline(**kwargs):
        return [item]

    async def attach(self, nodes):
        for node in nodes:
            node["source_passage"] = {
                "status": "bound",
                "source_item_id": str(source_item_id),
                "raw_evidence_id": str(evidence_id),
                "quote_selector": {"exact": report, "prefix": "", "suffix": denial},
            }

    monkeypatch.setattr("investos.api.routes.timeline.get_timeline", timeline)
    monkeypatch.setattr(briefing.SourcePassageService, "attach", attach)
    [story] = await briefing.candidate_stories(None)
    assert story.evidence_id == str(evidence_id)
    assert story.source_name == "example.test"
    context = story.statement_context[0]
    assert context.source_passage == report
    assert context.source_context == f"{report}{denial}"
    assert "source_context" in briefing.SYSTEM_PROMPT
    assert "source_context" in briefing.REVIEW_PROMPT


async def test_a_dismissed_story_is_not_served_or_offered_again(isolated):
    """2026-12-06: Today's stories had no way to say "not relevant", so Prophet
    could not learn or measure whether it was useful."""
    current = await briefing.current_briefing(None)
    assert [story.key for story in current.stories] == ["evidence:1", "evidence:2"]
    assert briefing.usefulness()["shown"] == 2

    briefing.record_feedback("evidence:1", "dismissed")
    briefing.record_feedback("evidence:2", "investigated")
    current = await briefing.current_briefing(None)
    assert [story.key for story in current.stories] == ["evidence:2"]
    assert briefing.usefulness() == {
        "shown": 2,
        "investigated": 1,
        "tracked": 0,
        "dismissed": 1,
        "acted_share": 0.5,
    }


async def test_tracking_a_story_watches_its_company_for_the_answer(
    isolated, monkeypatch
):
    from uuid import uuid4

    entity_id = uuid4()
    story = BriefingStory(
        key="evidence:9",
        subjects=["Synthetic Co"],
        subject_id=str(entity_id),
        subject_type="entity",
        statements=["A plan was reported."],
        next_check="Has Synthetic Co confirmed the plan?",
    )
    monkeypatch.setattr(briefing, "candidate_stories", AsyncMock(return_value=[story]))
    registered = {}

    class Watches:
        def __init__(self, session):
            pass

        async def register_watcher(self, **kwargs):
            registered.update(kwargs)
            return type("Watch", (), {"id": "watch-1"})()

    monkeypatch.setattr("investos.services.watcher.WatcherService", Watches)

    class Session:
        async def scalars(self, statement):
            return ["SYN"]

    await briefing.track_story(Session(), "evidence:9")
    assert registered["entity_id"] == entity_id
    assert registered["ticker"] == "SYN"
    assert registered["objective"].endswith("Has Synthetic Co confirmed the plan?")
    assert registered["source"] == "briefing"
    [shown] = (await briefing.current_briefing(None)).stories
    assert shown.tracked
    assert briefing.usefulness()["tracked"] == 1
    assert briefing.usefulness()["acted_share"] == 1.0


async def test_a_story_without_a_company_or_follow_up_cannot_be_tracked(isolated):
    import pytest

    with pytest.raises(ValueError):
        await briefing.track_story(None, "evidence:1")
    with pytest.raises(LookupError):
        await briefing.track_story(None, "evidence:404")


def test_unknown_feedback_is_refused(isolated):
    import pytest

    with pytest.raises(ValueError):
        briefing.record_feedback("evidence:1", "liked")


async def test_a_question_sent_about_a_shown_story_counts_as_investigated(isolated):
    await briefing.current_briefing(None)
    briefing.record_investigated("evidence:2")
    briefing.record_investigated("evidence:not-shown")
    assert briefing.read_feedback().investigated.keys() == {"evidence:2"}
