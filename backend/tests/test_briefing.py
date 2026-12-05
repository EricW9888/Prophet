"""What matters now: recall, a relative ranking by the model, and its fallbacks."""

from unittest.mock import AsyncMock

import pytest

from investos.services import briefing
from investos.services.briefing import BriefingStory


def _stories(count):
    return [
        BriefingStory(
            key=f"evidence:{index}", statements=[f"Synthetic statement {index}"]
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
                "why_it_matters": "Synthetic reason 3",
            },
            {
                "story": 9,
                "statement": 1,
                "kind": "danger",
                "why_it_matters": "Invented",
            },
            {
                "story": 3,
                "statement": 1,
                "kind": "context",
                "why_it_matters": "Repeated",
            },
            {
                "story": 1,
                "statement": 1,
                "kind": "opportunity",
                "why_it_matters": "Synthetic reason 1",
            },
        ],
    )
    assert [story.key for story in ranked] == ["evidence:3", "evidence:1"]
    assert ranked[0].kind == "danger"
    assert ranked[0].why_it_matters == "Synthetic reason 3"


def test_the_explanation_uses_its_selected_claim_and_its_own_timing():
    story = BriefingStory(
        key="evidence:multi-topic",
        subjects=["Acquirer", "Supplier"],
        when="2026-01-03",
        when_label="published",
        statements=["Acquirer opened talks.", "Supplier delayed equipment delivery."],
        statement_context=[
            briefing.BriefingStatementContext(
                subject="Acquirer", when="2026-01-03", when_label="published"
            ),
            briefing.BriefingStatementContext(
                subject="Supplier", when="2026-01-02", when_label="happened"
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
                "why_it_matters": "If shipment slips further, customer capacity may be delayed.",
                "next_check": "Has Supplier disclosed a new shipment date?",
            },
        ],
    )
    assert len(ranked) == 1
    assert ranked[0].lead_statement == "Supplier delayed equipment delivery."
    assert ranked[0].subjects == ["Supplier"]
    assert (ranked[0].when, ranked[0].when_label) == ("2026-01-02", "happened")
    assert ranked[0].next_check == "Has Supplier disclosed a new shipment date?"


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(briefing, "_path", lambda: tmp_path / "briefing.json")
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
                    "why_it_matters": "Synthetic",
                }
            ]
        }
    )
    monkeypatch.setattr(briefing, "call_llm_json", model)
    return model


async def test_a_ranking_is_stored_and_unchanged_candidates_skip_the_model(isolated):
    assert (await briefing.refresh_briefing(None))["status"] == "ranked"
    stored = briefing.read_briefing()
    assert stored.basis == "model"
    assert [story.key for story in stored.stories] == ["evidence:2"]
    # The holdings go to the model with the stories, so it can judge relevance.
    prompt = isolated.await_args.kwargs["user_prompt"]
    assert '"weight_pct": 100.0' in prompt and "Synthetic statement 1" in prompt

    assert (await briefing.refresh_briefing(None))["status"] == "unchanged"
    assert isolated.await_count == 1


async def test_without_a_ranking_the_recall_order_is_served_and_labelled(isolated):
    current = await briefing.current_briefing(None)
    assert current.basis == "recall"
    assert [story.key for story in current.stories] == ["evidence:1", "evidence:2"]
    isolated.assert_not_awaited()


async def test_an_old_ranking_without_linked_statements_falls_back_to_feed(isolated):
    from datetime import UTC, datetime

    legacy = _stories(1)[0]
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
    assert (await briefing.refresh_briefing(None))["status"] == "ranked"
    briefing.holdings_context.return_value[0]["day_change_pct"] = -4.0
    assert (await briefing.refresh_briefing(None))["status"] == "ranked"
    assert isolated.await_count == 2


async def test_a_ranking_records_the_model_that_wrote_it(isolated, monkeypatch):
    """Rankings alternated between the main model and a small local fallback,
    with nothing saying which (2026-12-03)."""
    from investos.core.llm import answered_by

    async def answered_by_fallback(**kwargs):
        answered_by.set(("connection-1", "ollama", "synthetic-local:9b"))
        return {
            "ranked": [
                {"story": 1, "statement": 1, "kind": "context", "why_it_matters": "x"}
            ]
        }

    monkeypatch.setattr(briefing, "call_llm_json", answered_by_fallback)
    assert (await briefing.refresh_briefing(None))["status"] == "ranked"
    stored = briefing.read_briefing()
    assert (stored.connection, stored.provider, stored.model) == (
        "connection-1",
        "ollama",
        "synthetic-local:9b",
    )


def test_the_instructions_forbid_added_facts_and_reversed_direction():
    prompt = briefing.SYSTEM_PROMPT
    assert "add no names, events, numbers" in prompt
    assert "a loss that narrowed" in prompt
