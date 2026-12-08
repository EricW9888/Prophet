"""A Chat turn with every model stage replaced, for tests of what the turn
gives the model and what it saves. It records each analysis context."""

from copy import deepcopy
from unittest.mock import AsyncMock

from investos.services.agent import QUESTION_RESEARCH_PLAN_SCHEMA, AgentService
from investos.services.answer_coverage import ANSWER_COVERAGE_SCHEMA
from investos.services.reasoning import ReasoningService
from tests.test_answer_coverage import fixture


def mock_analysis_turn(monkeypatch, *, route="analyze"):
    plan, _, critique = fixture()
    plan.update(
        retrieval_query="synthetic question",
        research_mode="stored_context",
        external_research_required=False,
        portfolio_context_role="not_needed",
        coverage_scope="question_specific",
        use_historical_analogies=False,
        reason="Synthetic question",
    )
    seen = {"contexts": [], "router": [], "planner": []}

    async def router(self, message, **kwargs):
        seen["router"].append(kwargs)
        return {
            "route": route,
            "requires_fresh_research": False,
            "subject_hint": {
                "subject_kind": "portfolio",
                "search_text": "",
                "reason": "Synthetic",
            },
        }

    async def models(**kwargs):
        if kwargs["schema"] == ANSWER_COVERAGE_SCHEMA:
            return {
                "information_need_reviews": deepcopy(
                    critique["information_need_reviews"]
                )
            }
        assert kwargs["schema"] == QUESTION_RESEARCH_PLAN_SCHEMA
        seen["planner"].append(kwargs)
        return deepcopy(plan)

    async def analyze(self, context, **kwargs):
        seen["contexts"].append(context)
        return {
            "stance": "neutral",
            "confidence_band": "low",
            "thesis_summary": "The attached file lists one holding.",
            "reasoning": "Read the attached file.",
            "material_assertions": [],
            "assumptions": [],
            "supporting_evidence_ids": [],
        }

    async def unchanged(self, payload, resolved, context, result, lenses):
        return result

    async def actions(self, **kwargs):
        return self._fast_path_orchestration(
            kwargs["payload"], kwargs["reasoning_result"]
        )

    monkeypatch.setattr(AgentService, "_classify_turn_intent", router)
    for name in (
        "_maybe_conversational_handoff",
        "_dispatch_dynamic_subagents",
        "_maybe_auto_research_after_gap",
    ):
        monkeypatch.setattr(
            AgentService,
            name,
            AsyncMock(return_value={} if "subagents" in name else None),
        )
    monkeypatch.setattr("investos.services.agent.call_llm_json", models)
    monkeypatch.setattr(ReasoningService, "_reason_with_llm", analyze)
    monkeypatch.setattr(AgentService, "_synthesize_and_refine", unchanged)
    monkeypatch.setattr(
        "investos.services.reasoning.call_llm_json",
        AsyncMock(return_value=deepcopy(critique)),
    )
    monkeypatch.setattr(AgentService, "_plan_agent_actions", actions)
    return seen
