"""What matters now: the attention view's stories, ranked relative to each other.

Relevance is largely relative and hard to quantify (the owner, 2026-12-02), so
fixed weights do not settle it. Code does broad recall and measures what can be
measured: holdings with their weights and day changes, each story's subjects,
statements, dates and sources. One model call ranks the stories against each
other and against the portfolio, marking each a danger, an opportunity or
context, with one sentence on why it matters to this investor. It runs as a
background job; readers get the latest ranking, or the recall order labelled as
not yet ranked.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from investos.config import settings
from investos.core.llm import answered_by, call_llm_json
from investos.core.prompting import hash_llm_request

# Stories offered to the model, and the most it may keep.
CANDIDATE_STORIES = 20
STATEMENTS_PER_STORY = 3
RANKED_STORIES = 8

BRIEFING_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "ranked": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "story": {"type": "integer"},
                    "kind": {
                        "type": "string",
                        "enum": ["danger", "opportunity", "context"],
                    },
                    "why_it_matters": {"type": "string"},
                },
                "required": ["story", "kind", "why_it_matters"],
            },
        },
    },
    "required": ["ranked"],
}

SYSTEM_PROMPT = (
    "You rank developments for one investor by what matters to them now. "
    "You receive their holdings (weight of holdings value, today's price change) and numbered stories, "
    "each the statements Prophet took from one source document. Rank the stories relative to each other "
    "and to this portfolio: dangers and opportunities that could change a view of a holding, of something "
    "tied to one, or of the market they depend on come first. Size matters: the same news means more for a "
    "large position. Routine filings, governance boilerplate, restated history and statements about where "
    "data came from rank low or are left out. Keep at most "
    f"{RANKED_STORIES} stories; leave out the rest. For each kept story give kind (danger, opportunity or "
    "context) and one concrete sentence on why it matters to this investor, naming the holding or exposure. "
    "Distinguish an observed development from its possible economic effects. "
    "Use only supplied evidence when describing actual causation, market reaction, or what was priced in. "
    "If a mechanism is plausible but unverified, describe it as conditional and identify the evidence gap. "
    "Say only what the story's statements say: add no names, events, numbers or motives that are not in "
    "them. Keep the direction they report: a loss that narrowed, or debt that fell, is an improvement, "
    "not distress. A possible consequence is written as a condition ('if ..., ...'), never as a fact."
)


class BriefingStory(BaseModel):
    key: str
    title: str | None = None
    source_name: str | None = None
    url: str | None = None
    evidence_id: str | None = None
    subjects: list[str] = Field(default_factory=list)
    statements: list[str] = Field(default_factory=list)
    when: str | None = None
    when_label: str | None = None
    kind: Literal["danger", "opportunity", "context"] | None = None
    why_it_matters: str | None = None


class Briefing(BaseModel):
    basis: Literal["model", "recall"] = "recall"
    generated_at: datetime | None = None
    # The model that wrote this ranking, and whether it was the main
    # connection or a fallback (2026-12-03: rankings alternated between the
    # main model and a small local fallback, with nothing saying which).
    model: str | None = None
    connection: str | None = None
    provider: str | None = None
    candidates_hash: str | None = None
    stories: list[BriefingStory] = Field(default_factory=list)


def _path() -> Path:
    return Path(settings.RUNTIME_SETTINGS_PATH).with_suffix(".briefing.json")


def read_briefing() -> Briefing | None:
    path = _path()
    if not path.exists():
        return None
    try:
        return Briefing.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(briefing: Briefing) -> None:
    from investos.services.runtime_settings import RuntimeSettingsStore

    RuntimeSettingsStore._write_private_json(_path(), briefing)


async def candidate_stories(session: AsyncSession) -> list[BriefingStory]:
    """The attention view's items, grouped by source document, best first."""
    from investos.api.routes.timeline import get_timeline

    items = await get_timeline(limit=60, view="attention", session=session)
    stories: dict[str, BriefingStory] = {}
    for item in items:
        source = item.sources[0] if item.sources else None
        key = f"evidence:{source.raw_evidence_id}" if source else f"item:{item.id}"
        story = stories.get(key)
        if story is None:
            if len(stories) >= CANDIDATE_STORIES:
                continue
            story = stories[key] = BriefingStory(
                key=key,
                title=(source.title if source else None),
                source_name=(source.source_name if source else item.source_name),
                url=(source.url if source else None),
                evidence_id=(str(source.raw_evidence_id) if source else None),
                when=item.display_time.isoformat() if item.display_time else None,
                when_label=item.display_time_label,
            )
        if item.subject_name and item.subject_name not in story.subjects:
            story.subjects.append(item.subject_name)
        if len(story.statements) < STATEMENTS_PER_STORY:
            story.statements.append(item.text)
    return list(stories.values())


async def holdings_context(session: AsyncSession) -> list[dict]:
    """Holdings with their share of holdings value and today's change, the
    measured part of relevance."""
    from investos.services.portfolio import PortfolioService

    overview = await PortfolioService(session).overview()
    holdings = [h for h in overview.holdings if (h.market_value or 0) > 0]
    total = sum(float(h.market_value or 0) for h in holdings) or 1.0
    rows = []
    for holding in sorted(holdings, key=lambda h: -(h.market_value or 0)):
        day = (holding.valuation or {}).get("day_change_pct")
        rows.append(
            {
                "ticker": holding.ticker,
                "name": holding.entity_name,
                "weight_pct": round(
                    100.0 * float(holding.market_value or 0) / total, 1
                ),
                "day_change_pct": None if day is None else round(float(day), 2),
            }
        )
    return rows


def apply_ranking(
    stories: list[BriefingStory], ranked: list[dict]
) -> list[BriefingStory]:
    """Keep the model's order; a story number it invented or repeated is ignored."""
    chosen: list[BriefingStory] = []
    used: set[int] = set()
    for entry in ranked:
        index = entry.get("story")
        if (
            not isinstance(index, int)
            or index in used
            or not 1 <= index <= len(stories)
        ):
            continue
        used.add(index)
        story = stories[index - 1].model_copy(
            update={
                "kind": entry.get("kind"),
                "why_it_matters": str(entry.get("why_it_matters") or "").strip()
                or None,
            }
        )
        chosen.append(story)
        if len(chosen) >= RANKED_STORIES:
            break
    return chosen


async def refresh_briefing(session: AsyncSession) -> dict:
    """Rank the current candidates if they changed since the last ranking."""
    stories = await candidate_stories(session)
    holdings = await holdings_context(session)
    numbered = [
        {
            "story": index,
            "subjects": story.subjects,
            "source": story.source_name,
            "document": story.title,
            "date": story.when,
            "date_kind": story.when_label,
            "statements": story.statements,
        }
        for index, story in enumerate(stories, 1)
    ]
    payload = {"holdings": holdings, "stories": numbered}
    digest = hash_llm_request(
        label="portfolio_briefing",
        system_prompt=SYSTEM_PROMPT,
        user_payload={**payload, "story_keys": [story.key for story in stories]},
        schema=BRIEFING_SCHEMA,
    )
    current = read_briefing()
    if current and current.basis == "model" and current.candidates_hash == digest:
        return {"status": "unchanged", "stories": len(current.stories)}
    if not stories:
        _write(
            Briefing(
                basis="model", generated_at=datetime.now(UTC), candidates_hash=digest
            )
        )
        return {"status": "empty", "stories": 0}
    result = await call_llm_json(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=True),
        schema=BRIEFING_SCHEMA,
    )
    ranked = apply_ranking(stories, list(result.get("ranked") or []))
    connection, provider, model = answered_by.get() or (None, None, None)
    _write(
        Briefing(
            basis="model",
            generated_at=datetime.now(UTC),
            candidates_hash=digest,
            stories=ranked,
            model=model,
            connection=connection,
            provider=provider,
        )
    )
    return {"status": "ranked", "stories": len(ranked), "candidates": len(stories)}


async def current_briefing(session: AsyncSession) -> Briefing:
    """The latest model ranking, or the recall order when none exists yet."""
    stored = read_briefing()
    if stored and stored.basis == "model" and stored.generated_at:
        return stored
    stories = await candidate_stories(session)
    return Briefing(basis="recall", stories=stories[:RANKED_STORIES])
