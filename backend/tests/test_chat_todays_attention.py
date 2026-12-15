"""Chat answers "what needs my attention" from the list Today shows."""

from datetime import UTC, datetime

import pytest

from investos.services import agent as agent_module
from investos.services.agent import AGENT_TOOLS, AgentService
from investos.services.briefing import Briefing, BriefingStory


@pytest.mark.asyncio
async def test_attention_tool_returns_todays_stories_in_order_for_the_model(
    monkeypatch,
):
    stories = [
        BriefingStory(
            key="a",
            title="Supplier halts shipments",
            kind="danger",
            subjects=["Example Holding"],
            lead_statement="The supplier halted shipments.",
            statements=["The supplier halted shipments."],
            why_it_matters="Most of the holding's revenue depends on this supplier.",
            next_check="Whether shipments resume this week.",
        ),
        BriefingStory(
            key="b",
            title="Rival misses guidance",
            kind="opportunity",
            subjects=["Example Rival"],
            lead_statement="The rival missed guidance.",
            statements=["The rival missed guidance."],
        ),
    ]

    async def briefing(session):
        return Briefing(
            basis="model",
            generated_at=datetime(2026, 12, 15, tzinfo=UTC),
            stories=stories,
        )

    monkeypatch.setattr("investos.services.briefing.current_briefing", briefing)
    service = AgentService.__new__(AgentService)
    service.session = None
    payload = await service._todays_attention_payload()
    assert [story["title"] for story in payload["stories"]] == [
        "Supplier halts shipments",
        "Rival misses guidance",
    ]
    assert payload["stories"][0]["kind"] == "danger"
    assert payload["stories"][0]["next_check"] == "Whether shipments resume this week."
    assert payload["ranked_by"] == "a model ranking of current developments"
    # No scripted reply: the model writes the answer from this list.
    assert (
        service._deterministic_operating_answer(
            {"query_type": "todays_attention", "todays_attention": payload}
        )
        is None
    )


def test_router_sends_attention_questions_to_today_and_dates_to_the_calendar():
    names = {tool["function"]["name"] for tool in AGENT_TOOLS}
    assert "get_todays_attention" in names
    source = open(agent_module.__file__, encoding="utf-8").read()
    assert (
        "Use get_todays_attention when the user asks what needs their attention"
        in source
    )
    assert "what to pay attention to" not in source


@pytest.mark.asyncio
async def test_portfolio_lookahead_leaves_paper_run_watches_to_their_run(monkeypatch):
    from investos.models.watcher import PAPER_RUN_SOURCE
    from investos.services.portfolio_lookahead import PortfolioLookaheadService
    from investos.services.watcher import WatcherService

    async def watches(self):
        return [
            {"id": 1, "source": "chat", "objective": "Sell above the target"},
            {"id": 2, "source": PAPER_RUN_SOURCE, "objective": "Shadow: hold"},
        ]

    monkeypatch.setattr(WatcherService, "list_active_with_countdowns", watches)
    service = PortfolioLookaheadService.__new__(PortfolioLookaheadService)
    service.session = None
    assert [watch["id"] for watch in await service._investor_watches()] == [1]
