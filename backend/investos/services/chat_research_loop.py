"""Chat's research loop: the model decides what to look up, sees each result,
and stops when it has what the question needs.

Before this, Chat chose its outside research with fixed rules plus several
short model calls (3-12 s limits) that the providers could not answer in time,
so the rules decided in practice. Here one model call per step chooses the
next action from the question, what Prophet already stores, and every earlier
step's real result: search the web, read a page, or stop. The step limit and
time budget only end the loop; whatever was found still goes to the analysis.

Steps are structured JSON rather than provider tool calls, so every model
connection can run the loop, including local and command-line models.

A fourth action, analyze, runs Python the model writes over a read-only
snapshot of Prophet's data in an isolated sandbox (analysis_sandbox.py), so a
question that needs computing (a correlation, a lead-lag test, a screen) is
answered from a calculation, not from the model's arithmetic.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession

from investos.core.llm import call_llm_json, compact_exception_message
from investos.core.prompting import compact_context_text
from investos.core.research_providers import MAX_NEWS_WINDOW_HOURS

logger = logging.getLogger(__name__)

MAX_STEPS = 6
TIME_BUDGET_SECONDS = 300
RESULTS_KEPT = 8
SNIPPET_CHARS = 520
PAGE_CHARS = 2400

STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["search", "read", "analyze", "done"]},
        "query": {"type": "string"},
        "code": {"type": "string"},
        "recent_days": {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_NEWS_WINDOW_HOURS // 24,
        },
        "url": {"type": "string"},
        "reason": {"type": "string"},
        "still_missing": {"type": ["string", "null"]},
    },
    "required": ["action", "reason"],
}

SYSTEM_PROMPT = (
    "You gather outside evidence for an investor's question before Prophet "
    "answers it. Each turn, choose one action:\n"
    '- "search": a web search. Give "query" (specific: company, product, event, '
    'period) and, for news, "recent_days".\n'
    '- "read": read one page from earlier search results in full. Give its "url".\n'
    '- "analyze": compute something from Prophet\'s own data. Give "code": a '
    "complete Python script that reads the files below with pandas or duckdb, "
    "computes, and prints a short result (a few lines or a small table). It runs "
    "without network access; numpy, pandas, scipy, statsmodels, scikit-learn and "
    "duckdb are installed. You see what it prints, or its error.\n"
    '- "done": stop, because the stored evidence and what you found are enough '
    'to answer, or more searching will not help. Also give "still_missing": '
    "one specific search for outside evidence that would still improve the "
    "answer and is worth researching in the background, or null when nothing "
    "important is missing.\n"
    "Search when the question needs facts Prophet does not store: recent "
    "events, prices, guidance, announcements, other companies. Read a result "
    "when its snippet is not enough. Analyze when the answer needs a number "
    "computed from many rows (returns, correlations, counts, trends, a screen); "
    "check the result before relying on it. Do not repeat a search you already ran. "
    "Choose done straight away when the stored evidence already answers the "
    'question. Say why in "reason", in one short sentence the investor can read.'
)

Progress = Callable[[str, str, dict[str, Any] | None], Awaitable[None]]


class ChatResearchLoop:
    def __init__(
        self,
        session: AsyncSession,
        *,
        search=None,
        read_page=None,
        analyze=None,
        now=time.monotonic,
    ):
        self.session = session
        self._search = search or self._web_search
        self._read_page = read_page or self._read_url
        self._analyze = analyze or self._run_analysis
        self._now = now

    async def run(
        self,
        *,
        question: str,
        subject_name: str,
        subject_type: str,
        stored_evidence: str,
        research_objective: str = "",
        progress: Progress | None = None,
    ) -> dict[str, Any]:
        started = self._now()
        steps: list[dict[str, Any]] = []
        results: dict[str, dict[str, Any]] = {}
        analyses: list[dict[str, Any]] = []
        queries: list[str] = []
        stop_reason = "step_limit"
        still_missing = ""
        for _ in range(MAX_STEPS):
            if self._now() - started >= TIME_BUDGET_SECONDS:
                stop_reason = "time_budget"
                break
            try:
                step = await call_llm_json(
                    SYSTEM_PROMPT,
                    _step_prompt(
                        question,
                        subject_name,
                        subject_type,
                        research_objective,
                        stored_evidence,
                        steps,
                        results,
                        analyses,
                    ),
                    STEP_SCHEMA,
                    role="chat",
                )
            except Exception as exc:
                # The analysis still answers from what was found so far.
                logger.warning(
                    "Research loop stopped: %s", compact_exception_message(exc)
                )
                stop_reason = "model_unavailable"
                steps.append(
                    {
                        "action": "stopped",
                        "reason": "No model could choose the next step.",
                    }
                )
                break
            action = str(step.get("action") or "done")
            reason = str(step.get("reason") or "").strip()
            if action == "search" and str(step.get("query") or "").strip():
                query = str(step["query"]).strip()
                if query.lower() in (q.lower() for q in queries):
                    steps.append(
                        {
                            "action": "search",
                            "query": query,
                            "reason": reason,
                            "outcome": "Already searched.",
                        }
                    )
                    continue
                queries.append(query)
                days = step.get("recent_days")
                await _say(
                    progress, "research", f"Searching: {query}", {"reason": reason}
                )
                window = (
                    min(days, MAX_NEWS_WINDOW_HOURS // 24)
                    if isinstance(days, int) and days > 0
                    else None
                )
                try:
                    found, outcome = await self._search(query, window)
                except Exception as exc:
                    # A failed search is the step's result, not the end of the turn.
                    found, outcome = (
                        [],
                        f"Search failed: {compact_exception_message(exc)}",
                    )
                if window is not None and window < days:
                    outcome = f"{outcome} Searched the last {window} days, the longest window available."
                for item in found:
                    results.setdefault(item["url"], item)
                steps.append(
                    {
                        "action": "search",
                        "query": query,
                        "reason": reason,
                        "outcome": outcome,
                        "result_count": len(found),
                    }
                )
            elif action == "read" and str(step.get("url") or "").strip():
                url = str(step["url"]).strip()
                await _say(
                    progress,
                    "research",
                    f"Reading {_site(url)}",
                    {"reason": reason, "url": url},
                )
                page, outcome = await self._read_page(url)
                if page:
                    results[url] = {**results.get(url, {}), **page, "read": True}
                steps.append(
                    {"action": "read", "url": url, "reason": reason, "outcome": outcome}
                )
            elif action == "analyze" and str(step.get("code") or "").strip():
                await _say(
                    progress, "research", "Analyzing Prophet's data", {"reason": reason}
                )
                ran = await self._analyze(str(step["code"]))
                analyses.append(
                    {
                        "reason": reason,
                        "code": str(step["code"]),
                        "ok": ran.ok,
                        "output": ran.output,
                        "outcome": ran.reason,
                    }
                )
                steps.append(
                    {"action": "analyze", "reason": reason, "outcome": ran.reason}
                )
            else:
                stop_reason = "enough"
                still_missing = " ".join(str(step.get("still_missing") or "").split())
                steps.append({"action": "done", "reason": reason})
                break
        kept = sorted(
            results.values(),
            key=lambda item: (not item.get("read"), item.get("rank", 99)),
        )[:RESULTS_KEPT]
        searched = bool(queries)
        return {
            "required": searched,
            "reason": next((s["reason"] for s in steps if s.get("reason")), ""),
            "searched": searched,
            "status": "ok" if kept else ("no_results" if searched else "not_needed"),
            "query": "; ".join(queries),
            "checked_at": datetime.now(UTC).isoformat(),
            "results": kept,
            "analyses": analyses,
            "steps": steps,
            "stop_reason": stop_reason,
            # The model's own view of what is left when it chose to stop; None
            # when a limit or an unavailable model ended the loop instead.
            "still_missing": still_missing or None,
            "variants_tried": queries[:4],
        }

    async def _web_search(self, query: str, recent_days: int | None):
        from investos.services.research import ResearchService

        result = await ResearchService(self.session).search(
            query=query,
            title=f"Chat research: {query[:96]}",
            search_depth="advanced",
            include_raw_content=False,
            metadata_json={"trigger": "chat_research_loop"},
            timeout_seconds=20.0,
            news_window_hours=recent_days * 24 if recent_days else None,
        )
        found = [
            {
                "title": str(item.get("title") or "").strip(),
                "url": str(item.get("url") or "").strip(),
                "content": compact_context_text(
                    str(item.get("content") or ""), max_chars=SNIPPET_CHARS
                ),
                "published_date": item.get("published_date"),
                "rank": rank,
            }
            for rank, item in enumerate(result.results or [])
            if isinstance(item, dict) and str(item.get("url") or "").strip()
        ]
        if found:
            return found, f"{len(found)} results."
        return found, f"No results ({result.reason})."

    async def _run_analysis(self, code: str):
        from investos.services.analysis_sandbox import AnalysisSandbox

        return await AnalysisSandbox(self.session).run(code)

    async def _read_url(self, url: str):
        from investos.services.ingestion import IngestionService

        try:
            document = await IngestionService(self.session).fetch_url_document(url)
        except Exception as exc:
            return None, f"Could not read it: {compact_exception_message(exc)}"
        text = compact_context_text(document.content or "", max_chars=PAGE_CHARS)
        if not text:
            return None, "The page had no readable text."
        return (
            {
                "title": (document.title or "").strip(),
                "url": url,
                "content": text,
                "published_date": (
                    document.public_time.isoformat() if document.public_time else None
                ),
            },
            "Read.",
        )


def _step_prompt(
    question, subject_name, subject_type, objective, stored, steps, results, analyses
):
    import json

    from investos.services.analysis_sandbox import data_description

    return json.dumps(
        {
            "question": question,
            "data_files_for_analyze": data_description(),
            "analyses_so_far": [
                {
                    "reason": item["reason"],
                    "code": item["code"],
                    "outcome": item["outcome"],
                    "output": item["output"],
                }
                for item in analyses
            ][-3:],
            "subject": f"{subject_name} ({subject_type})",
            "research_objective": objective,
            "stored_evidence": stored,
            "steps_so_far": steps,
            "results_so_far": [
                {
                    "title": item.get("title"),
                    "url": item.get("url"),
                    "published": item.get("published_date"),
                    "read": bool(item.get("read")),
                    "text": item.get("content"),
                }
                for item in results.values()
            ][:12],
            "steps_left": MAX_STEPS - len(steps),
        },
        ensure_ascii=False,
        default=str,
    )


def _site(url: str) -> str:
    host = urlsplit(url).hostname or url
    return host.removeprefix("www.")


async def _say(progress, stage, text, detail=None):
    if progress is None:
        return
    result = progress(stage, text, detail)
    if hasattr(result, "__await__"):
        await result


def stored_evidence_summary(packet_context: dict, *, limit: int = 14) -> str:
    """What Prophet already stores for the question, one dated line each, so
    the loop searches only for what is missing."""
    lines: list[str] = []
    for key, label in (
        ("direct_evidence", "direct"),
        ("contradiction_evidence", "contradicting"),
        ("connected_evidence", "connected"),
        ("historical_evidence", "historical"),
    ):
        for node in packet_context.get(key) or []:
            if not isinstance(node, dict) or len(lines) >= limit:
                continue
            text = compact_context_text(str(node.get("text") or ""), max_chars=200)
            if not text:
                continue
            when = str(node.get("public_time") or node.get("created_at") or "")[:10]
            lines.append(f"[{label}{', ' + when if when else ''}] {text}")
    if not lines:
        return "Prophet stores no evidence for this question yet."
    return "\n".join(lines)
