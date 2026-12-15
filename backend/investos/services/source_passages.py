"""Bind derived assertions to inspectable text, without claiming entailment."""

import re
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import Integer, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from investos.models.evidence import SourceItem
from investos.models.knowledge_mutation import KnowledgeMutation


def text_digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


# The quotation matcher's version, apart from the locator format ("version").
# 2: whitespace, quotation marks and dashes are folded, and an elided quotation
# binds part by part. A quotation an older matcher left unbound is checked
# again by the current one, against the same text (`rebind_unbound`).
MATCHER_VERSION = 2


def bind_source_passage(
    payload: dict,
    statement: str,
    text: str,
    *,
    source_item: SourceItem,
    window: dict | None = None,
    document_hash: str | None = None,
) -> dict:
    quote = payload.get("supporting_quote")
    base = {
        "version": 1,
        "matcher": MATCHER_VERSION,
        "status": "unbound",
        "assertion_hash": text_digest(statement),
        "source_item_id": str(source_item.id),
        "raw_evidence_id": str(source_item.raw_evidence_id),
        "document_hash": document_hash or text_digest(text),
        "coordinate_unit": "unicode_codepoints",
        "semantic_verification": False,
        "proposed_quote": quote if isinstance(quote, str) else None,
    }
    if not isinstance(quote, str) or not quote.strip():
        return {**base, "reason": "No supporting quotation was supplied."}
    start = (window or {}).get("input_start", 0)
    end = (window or {}).get("end", len(text))
    spans = locate_quote(quote, text, start, end)
    if spans is None:
        return {
            **base,
            "reason": "The passage could not be located uniquely in the submitted text.",
        }
    bound = {
        **base,
        "status": "bound",
        "exact": ELISION.join(text[a:b] for a, b in spans),
        "start": spans[0][0],
        "end": spans[-1][1],
        "source_window": {"start": start, "end": end},
    }
    if len(spans) > 1:
        bound["segments"] = [{"start": a, "end": b} for a, b in spans]
    return bound


# Alternative spellings of one character. Models retype curly quotation marks
# and dashes as plain ones, and swap double quotes for single inside JSON.
_FOLD = {
    **dict.fromkeys(
        '\u2018\u2019\u201a\u201b\u2032\u0060\u00b4"\u201c\u201d\u201e\u201f\u2033', "'"
    ),
    **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-"),
}
_ENCLOSING = "'"
ELISION = " \u2026 "
_ELLIPSIS = re.compile(r"\s*(?:\.{3,}|\u2026)\s*")


def _folded(text: str, start: int, end: int) -> tuple[str, list[int]]:
    """The text without whitespace, with one spelling per character, and where
    each remaining character sits in the original."""
    chars, where = [], []
    for index in range(start, end):
        char = text[index]
        if char.isspace():
            continue
        chars.append(_FOLD.get(char, char))
        where.append(index)
    return "".join(chars), where


def locate_quote(
    quote: str, text: str, start: int = 0, end: int | None = None
) -> list[tuple[int, int]] | None:
    """Where each part of a quotation sits in the text, in source order.

    Only whitespace and the spelling of quotation marks and dashes may differ.
    Parts the quotation elides with an ellipsis are located separately. Each
    part must occur exactly once: a repeated passage can mean different things
    where it stands. Returns None unless every part is found once."""
    end = len(text) if end is None else end
    haystack, where = _folded(text, start, end)
    spans: list[tuple[int, int]] = []
    for part in _ELLIPSIS.split(quote):
        needle = _folded(part, 0, len(part))[0].strip(_ENCLOSING)
        if not needle:
            continue
        found = haystack.find(needle)
        if found < 0 or haystack.find(needle, found + 1) >= 0:
            return None
        last = found + len(needle) - 1
        spans.append((where[found], where[last] + 1))
    if not spans:
        return None
    spans.sort()
    merged = [spans[0]]
    for a, b in spans[1:]:
        if a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    return merged


def project_source_passage(
    binding: dict | None,
    statement: str,
    item: SourceItem | None,
    *,
    context_chars: int = 320,
    document_hash: str | None = None,
) -> dict:
    if not binding:
        return {
            "status": "unknown",
            "reason": "No source passage was retained for this record.",
        }
    if binding.get("version") != 1:
        return {
            "status": "unbound",
            "reason": "The source locator version is unsupported.",
        }
    if binding.get("status") != "bound":
        return {"status": "unbound", "reason": binding.get("reason")}
    if binding.get("assertion_hash") != text_digest(statement):
        return {
            "status": "assertion_changed",
            "reason": "The assertion changed after its quotation was recorded.",
        }
    text = (item.extracted_text or "") if item else ""
    start, end = binding.get("start"), binding.get("end")
    if (
        item is None
        or str(item.id) != binding.get("source_item_id")
        or str(item.raw_evidence_id) != binding.get("raw_evidence_id")
        or (document_hash or text_digest(text)) != binding.get("document_hash")
        or isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
        or not 0 <= start < end <= len(text)
        or _bound_text(binding, text) != binding.get("exact")
    ):
        return {
            "status": "source_changed",
            "reason": "The retained source no longer matches the recorded quotation.",
        }
    context_start = max(0, start - context_chars)
    context_end = min(len(text), end + context_chars)
    return {
        "status": "bound",
        "source_item_id": str(item.id),
        "raw_evidence_id": str(item.raw_evidence_id),
        "document_hash": binding["document_hash"],
        "assertion_hash": binding["assertion_hash"],
        "coordinate_unit": "unicode_codepoints",
        "quote_selector": {
            "type": "TextQuoteSelector",
            "exact": binding["exact"],
            "prefix": text[context_start:start],
            "suffix": text[end:context_end],
        },
        "position_selector": {
            "type": "TextPositionSelector",
            "start": start,
            "end": end,
        },
        "context_start": context_start,
        "context_end": context_end,
        "document_chars": len(text),
        "context_is_excerpt": context_start > 0 or context_end < len(text),
        "semantic_verification": False,
    }


def _bound_text(binding: dict, text: str) -> str | None:
    """The recorded parts read again from the retained text."""
    segments = binding.get("segments") or [
        {"start": binding.get("start"), "end": binding.get("end")}
    ]
    parts = []
    for segment in segments:
        a, b = segment.get("start"), segment.get("end")
        if (
            isinstance(a, bool)
            or isinstance(b, bool)
            or not isinstance(a, int)
            or not isinstance(b, int)
            or not 0 <= a < b <= len(text)
        ):
            return None
        parts.append(text[a:b])
    return ELISION.join(parts)


class SourcePassageService:
    def __init__(self, session: AsyncSession):
        self.session = session

    @staticmethod
    def _item_id(binding: dict | None) -> UUID | None:
        try:
            return UUID(str((binding or {}).get("source_item_id")))
        except (ValueError, TypeError, AttributeError):
            return None

    async def creation_bindings(self, node_ids: list[UUID]) -> dict:
        creations = await self.session.execute(
            select(
                KnowledgeMutation.node_type,
                KnowledgeMutation.node_id,
                KnowledgeMutation.metadata_json["source_passage"],
            )
            .where(
                KnowledgeMutation.node_id.in_(node_ids),
                KnowledgeMutation.change_type == "created",
            )
            .order_by(KnowledgeMutation.created_at.desc(), KnowledgeMutation.id.desc())
        )
        bindings = {}
        for kind, node_id, passage in creations:
            bindings.setdefault((kind, str(node_id)), passage)
        return bindings

    async def attach(
        self, nodes: list[dict], *, items: dict[UUID, SourceItem] | None = None
    ) -> None:
        eligible = [
            node for node in nodes if node.get("type") in {"fact", "claim", "event"}
        ]
        if not eligible:
            return
        bindings = await self.creation_bindings(
            [UUID(str(node["id"])) for node in eligible]
        )
        retained = dict(items or {})
        needed = {
            self._item_id(binding)
            for binding in bindings.values()
            if isinstance(binding, dict)
            and binding.get("status") == "bound"
            and self._item_id(binding) is not None
        } - retained.keys()
        if needed:
            retained.update(
                {
                    item.id: item
                    for item in await self.session.scalars(
                        select(SourceItem).where(SourceItem.id.in_(needed))
                    )
                }
            )
        digests = {
            item_id: text_digest(item.extracted_text or "")
            for item_id, item in retained.items()
        }
        # Historical repair may have inspected the original after a legacy prefix
        # was stored in SourceItem. Reuse the original-text reader and hash check.
        from investos.services.translation import TranslationService

        for item_id, item in list(retained.items()):
            expected = {
                binding.get("document_hash")
                for binding in bindings.values()
                if isinstance(binding, dict)
                and binding.get("source_item_id") == str(item_id)
                and binding.get("status") == "bound"
            }
            if expected and digests[item_id] not in expected:
                try:
                    evidence, content, digest = await TranslationService(
                        self.session
                    ).original(item.raw_evidence_id)
                except (LookupError, ValueError):
                    continue
                if digest in expected:
                    retained[item_id] = SimpleNamespace(
                        id=item.id, raw_evidence_id=evidence.id, extracted_text=content
                    )
                    digests[item_id] = digest
        for node in eligible:
            binding = bindings.get((node["type"], str(node["id"])))
            item_id = self._item_id(binding)
            source_ids = {
                str(source.get("source_item_id"))
                for source in [node.get("source"), *(node.get("sources") or [])]
                if isinstance(source, dict)
            }
            if binding and item_id is not None and str(item_id) not in source_ids:
                node["source_passage"] = {
                    "status": "source_changed",
                    "reason": "The assertion's source association changed.",
                }
            else:
                node["source_passage"] = project_source_passage(
                    binding,
                    str(node.get("text") or ""),
                    retained.get(item_id),
                    document_hash=digests.get(item_id),
                )

    async def _text_for(self, item: SourceItem | None, document_hash: str | None):
        """The text a quotation was proposed against, or None if it changed."""
        if item is None or not document_hash:
            return None
        text = item.extracted_text or ""
        if text_digest(text) == document_hash:
            return text
        from investos.services.translation import TranslationService

        try:
            _, content, digest = await TranslationService(self.session).original(
                item.raw_evidence_id
            )
        except (LookupError, ValueError):
            return None
        return content if digest == document_hash else None

    async def rebind_unbound(self, *, limit: int) -> dict:
        """Check quotations an older matcher left unbound with the current one.

        Each is searched in the same text, confirmed by its document hash, and
        the same window the model was shown. The earlier binding is kept in
        `superseded_source_passages`. A record is checked once per matcher."""
        passage = KnowledgeMutation.metadata_json["source_passage"]
        rows = (
            await self.session.scalars(
                select(KnowledgeMutation)
                .where(
                    KnowledgeMutation.change_type == "created",
                    passage["status"].astext == "unbound",
                    func.coalesce(passage["matcher"].astext.cast(Integer), 1)
                    < MATCHER_VERSION,
                )
                .order_by(KnowledgeMutation.created_at, KnowledgeMutation.id)
                .limit(max(1, limit))
            )
        ).all()
        item_ids = {
            self._item_id(row.metadata_json["source_passage"]) for row in rows
        } - {None}
        items = (
            {
                item.id: item
                for item in await self.session.scalars(
                    select(SourceItem).where(SourceItem.id.in_(item_ids))
                )
            }
            if item_ids
            else {}
        )
        texts: dict[tuple[UUID | None, str | None], str | None] = {}
        result = {"checked": len(rows), "bound": 0, "source_changed": 0}
        for row in rows:
            earlier = row.metadata_json["source_passage"]
            item_id = self._item_id(earlier)
            key = (item_id, earlier.get("document_hash"))
            if key not in texts:
                texts[key] = await self._text_for(items.get(item_id), key[1])
            text = texts[key]
            if text is None:
                result["source_changed"] += 1
                current = {
                    **earlier,
                    "matcher": MATCHER_VERSION,
                    "reason": "The source text changed after the quotation was proposed.",
                }
            else:
                current = bind_source_passage(
                    {"supporting_quote": earlier.get("proposed_quote")},
                    "",
                    text,
                    source_item=SimpleNamespace(
                        id=item_id, raw_evidence_id=earlier.get("raw_evidence_id")
                    ),
                    window=row.metadata_json.get("source_text_window"),
                    document_hash=earlier.get("document_hash"),
                )
                current["assertion_hash"] = earlier.get("assertion_hash")
                result["bound"] += current["status"] == "bound"
            row.metadata_json = {
                **row.metadata_json,
                "source_passage": current,
                "superseded_source_passages": [
                    *(row.metadata_json.get("superseded_source_passages") or []),
                    earlier,
                ],
            }
        await self.session.flush()
        return result
