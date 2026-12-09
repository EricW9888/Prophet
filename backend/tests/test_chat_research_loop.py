"""Chat's research loop: the model picks each search and page to read, sees
the results, and stops when it has enough."""

import pytest

from investos.services.chat_research_loop import (
    MAX_STEPS,
    ChatResearchLoop,
    stored_evidence_summary,
)


def scripted(monkeypatch, steps):
    """The model's choices, in order; records what it was shown each time."""
    shown = []
    remaining = list(steps)

    async def choose(system, user, schema, **kwargs):
        shown.append(user)
        step = remaining.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    monkeypatch.setattr("investos.services.chat_research_loop.call_llm_json", choose)
    return shown


def fake_tools():
    searched, read = [], []

    async def search(query, recent_days):
        searched.append((query, recent_days))
        return (
            [
                {
                    "title": f"Result for {query}",
                    "url": f"https://news.example/{len(searched)}",
                    "content": "snippet",
                    "rank": 0,
                }
            ],
            "1 results.",
        )

    async def read_page(url):
        read.append(url)
        return (
            {"title": "Full story", "url": url, "content": "full text"},
            "Read.",
        )

    return search, read_page, searched, read


async def test_the_model_searches_reads_what_it_found_and_stops(monkeypatch):
    shown = scripted(
        monkeypatch,
        [
            {
                "action": "search",
                "query": "Acme guidance cut",
                "recent_days": 7,
                "reason": "Stored evidence has no news from this week.",
            },
            {
                "action": "read",
                "url": "https://news.example/1",
                "reason": "The snippet does not give the new range.",
            },
            {"action": "done", "reason": "The article gives the new range."},
        ],
    )
    search, read_page, searched, read = fake_tools()
    said = []

    async def progress(stage, text, detail=None):
        said.append(text)

    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="Did Acme cut guidance?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="[direct, 2026-11-01] Acme guided revenue of $1B.",
        progress=progress,
    )
    assert searched == [("Acme guidance cut", 7)]
    assert read == ["https://news.example/1"]
    assert result["searched"] and result["status"] == "ok"
    assert result["stop_reason"] == "enough"
    [page] = result["results"]
    assert page["read"] and page["content"] == "full text"
    assert [s["action"] for s in result["steps"]] == ["search", "read", "done"]
    assert said == ["Searching: Acme guidance cut", "Reading news.example"]
    # Each step sees what earlier steps returned.
    assert "Result for Acme guidance cut" in shown[1]
    assert "full text" in shown[2]


async def test_enough_stored_evidence_means_no_outside_search(monkeypatch):
    scripted(monkeypatch, [{"action": "done", "reason": "Stored filings answer it."}])
    search, read_page, searched, _ = fake_tools()
    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="What was revenue last year?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="[direct] Revenue $1B (10-K).",
    )
    assert searched == [] and not result["searched"]
    assert result["status"] == "not_needed" and result["results"] == []


async def test_a_model_failure_keeps_what_was_found(monkeypatch):
    scripted(
        monkeypatch,
        [
            {"action": "search", "query": "Acme news", "reason": "Need news."},
            RuntimeError("provider down"),
        ],
    )
    search, read_page, _, _ = fake_tools()
    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="What happened to Acme?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="",
    )
    assert result["stop_reason"] == "model_unavailable"
    assert len(result["results"]) == 1 and result["status"] == "ok"


async def test_a_repeated_search_is_not_run_twice_and_the_step_limit_ends_it(
    monkeypatch,
):
    scripted(
        monkeypatch,
        [{"action": "search", "query": "Acme news", "reason": "Need news."}]
        * MAX_STEPS,
    )
    search, read_page, searched, _ = fake_tools()
    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="What happened to Acme?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="",
    )
    assert searched == [("Acme news", None)]
    assert result["stop_reason"] == "step_limit"
    assert len(result["steps"]) == MAX_STEPS


async def test_the_time_budget_ends_the_loop_with_what_was_found(monkeypatch):
    scripted(
        monkeypatch,
        [
            {"action": "search", "query": "Acme news", "reason": "Need news."},
            {"action": "search", "query": "Acme rivals", "reason": "Compare."},
        ],
    )
    clock = iter([0, 0, 400])
    search, read_page, searched, _ = fake_tools()
    result = await ChatResearchLoop(
        None, search=search, read_page=read_page, now=lambda: next(clock)
    ).run(
        question="What happened to Acme?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="",
    )
    assert searched == [("Acme news", None)]
    assert result["stop_reason"] == "time_budget" and result["results"]


def test_stored_evidence_is_summarised_one_dated_line_each():
    text = stored_evidence_summary(
        {
            "direct_evidence": [
                {
                    "text": "Acme guided revenue of $1B.",
                    "created_at": "2026-11-01T00:00:00",
                }
            ],
            "contradiction_evidence": [{"text": "Analysts expect $0.9B."}],
        }
    )
    assert text.splitlines() == [
        "[direct, 2026-11-01] Acme guided revenue of $1B.",
        "[contradicting] Analysts expect $0.9B.",
    ]
    assert (
        stored_evidence_summary({})
        == "Prophet stores no evidence for this question yet."
    )


@pytest.mark.parametrize("searched", [True, False])
async def test_chat_uses_the_loop_and_keeps_no_search_out_of_the_answer(
    monkeypatch, searched
):
    from investos.services.agent import AgentService

    async def run(self, **kwargs):
        return {
            "searched": searched,
            "status": "ok" if searched else "not_needed",
            "results": [],
            "steps": [],
            "stop_reason": "enough",
        }

    monkeypatch.setattr(
        "investos.services.chat_research_loop.ChatResearchLoop.run", run
    )
    service = AgentService.__new__(AgentService)
    service.session = None
    result = await service._research_loop_context(
        message="Did Acme cut guidance?",
        subject_name="Acme",
        subject_type="entity",
        packet_context={},
        question_research_plan={"research_mode": "subject"},
    )
    context, verdict = AgentService._split_research_loop(result)
    assert (context is not None) == searched
    assert verdict == {"model_stopped": True, "still_missing": None}


async def test_the_model_analyzes_prophets_data_and_sees_what_it_printed(
    monkeypatch,
):
    from investos.services.analysis_sandbox import RunResult

    code = "import pandas as pd\nprint(pd.read_csv('/data/prices.csv.gz').shape)"
    shown = scripted(
        monkeypatch,
        [
            {
                "action": "analyze",
                "code": code,
                "reason": "The question needs a return computed over two years.",
            },
            {"action": "done", "reason": "The computed return answers it."},
        ],
    )
    search, read_page, _, _ = fake_tools()
    ran = []

    async def analyze(source):
        ran.append(source)
        return RunResult(True, "(502, 4)", "Ran.")

    result = await ChatResearchLoop(
        None, search=search, read_page=read_page, analyze=analyze
    ).run(
        question="How did my holdings do over two years?",
        subject_name="Portfolio",
        subject_type="portfolio",
        stored_evidence="",
    )
    assert ran == [code]
    assert result["analyses"][0]["output"] == "(502, 4)"
    assert result["searched"] is False
    # The next choice is made knowing the files and what the code printed.
    assert "/data/prices.csv.gz" in shown[0]
    assert "(502, 4)" in shown[1]


async def test_a_failed_search_is_a_step_result_and_the_loop_goes_on(monkeypatch):
    scripted(
        monkeypatch,
        [
            {"action": "search", "query": "Acme news", "reason": "Need news."},
            {"action": "search", "query": "Acme filings", "reason": "Try filings."},
            {"action": "done", "reason": "Enough."},
        ],
    )
    _, read_page, _, _ = fake_tools()
    calls = []

    async def search(query, recent_days):
        calls.append(query)
        if query == "Acme news":
            raise ValueError("synthetic provider refusal")
        return (
            [{"title": "Filing", "url": "https://x.example/1", "content": ""}],
            "1.",
        )

    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="What happened to Acme?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="",
    )
    assert calls == ["Acme news", "Acme filings"]
    assert result["steps"][0]["outcome"] == (
        "Search failed: ValueError: synthetic provider refusal"
    )
    assert len(result["results"]) == 1


async def test_a_news_window_past_a_year_searches_the_longest_available(monkeypatch):
    scripted(
        monkeypatch,
        [
            {
                "action": "search",
                "query": "Acme history",
                "recent_days": 900,
                "reason": "Long view.",
            },
            {"action": "done", "reason": "Enough."},
        ],
    )
    search, read_page, searched, _ = fake_tools()
    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="How has Acme done?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="",
    )
    assert searched == [("Acme history", 365)]
    assert "Searched the last 365 days" in result["steps"][0]["outcome"]


async def test_the_done_step_names_what_is_still_missing(monkeypatch):
    scripted(
        monkeypatch,
        [
            {"action": "search", "query": "Acme news", "reason": "Need news."},
            {
                "action": "done",
                "reason": "Enough for now.",
                "still_missing": "  Acme  2027 capacity plans ",
            },
        ],
    )
    search, read_page, _, _ = fake_tools()
    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="What happened to Acme?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="",
    )
    assert result["stop_reason"] == "enough"
    assert result["still_missing"] == "Acme 2027 capacity plans"


async def test_a_loop_ended_by_a_limit_names_nothing_missing(monkeypatch):
    scripted(
        monkeypatch,
        [{"action": "search", "query": "Acme news", "reason": "Need news."}],
    )
    search, read_page, _, _ = fake_tools()
    monkeypatch.setattr("investos.services.chat_research_loop.MAX_STEPS", 1)
    result = await ChatResearchLoop(None, search=search, read_page=read_page).run(
        question="What happened to Acme?",
        subject_name="Acme",
        subject_type="entity",
        stored_evidence="",
    )
    assert result["stop_reason"] == "step_limit"
    assert result["still_missing"] is None


def _gap_service(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from investos.services.agent import AgentService

    service = AgentService.__new__(AgentService)
    service.session = None
    planner = AsyncMock(
        return_value={
            "should_research": True,
            "query": "planner query",
            "target_label": "Acme",
            "information_needs": [],
            "reason": "planner",
        }
    )
    monkeypatch.setattr(service, "_auto_research_plan", planner)
    started = AsyncMock(
        return_value=SimpleNamespace(
            started=True,
            reason="started",
            evidence_id=None,
            processed=False,
            loop_detail=None,
        )
    )
    monkeypatch.setattr(
        "investos.services.agent.ResearchService.run_ad_hoc_request", started
    )
    return service, planner, started


async def _after_gap(service, verdict):
    from types import SimpleNamespace
    from uuid import uuid4

    return await service._maybe_auto_research_after_gap(
        payload=SimpleNamespace(message="What is Acme's outlook for next year?"),
        resolved_subject_id=uuid4(),
        resolved_subject_type="entity",
        resolved_subject_name="Acme",
        packet_context={},
        reasoning_result={"stance": "uncertain", "confidence_band": "low"},
        research_verdict=verdict,
    )


async def test_follow_up_research_uses_what_the_research_step_named(monkeypatch):
    service, planner, started = _gap_service(monkeypatch)
    result = await _after_gap(
        service, {"model_stopped": True, "still_missing": "Acme 2027 guidance"}
    )
    planner.assert_not_awaited()
    assert started.await_args.kwargs["query"] == "Acme 2027 guidance"
    assert result["query"] == "Acme 2027 guidance"


async def test_nothing_missing_means_no_follow_up_research(monkeypatch):
    service, planner, started = _gap_service(monkeypatch)
    assert (
        await _after_gap(service, {"model_stopped": True, "still_missing": None})
        is None
    )
    planner.assert_not_awaited()
    started.assert_not_awaited()


async def test_without_the_models_verdict_the_planner_still_decides(monkeypatch):
    service, planner, started = _gap_service(monkeypatch)
    await _after_gap(service, {"model_stopped": False, "still_missing": None})
    planner.assert_awaited_once()
    assert started.await_args.kwargs["query"] == "planner query"
