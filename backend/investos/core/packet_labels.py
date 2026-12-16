"""Short labels for the records a model is asked to cite back.

Asked to repeat a 36-character identifier, a model often shortens it to its
first eight characters, and an exact match then drops a citation the model
made correctly. A packet shows each citable record under a short label that is
unique within that packet. The labels in an answer resolve back exactly, and
what is stored keeps the canonical reference.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


class PacketLabels:
    """Labels for one packet: ``kind:1``, ``kind:2`` ... in first-seen order.

    ``kind`` names every label; without it a reference's own prefix (the text
    before its first colon) is used, so ``fundamental:<uuid>`` becomes
    ``fundamental:3``.
    """

    def __init__(self, refs: Iterable[object], *, kind: str | None = None) -> None:
        self.ref_for: dict[str, str] = {}
        self.label_for: dict[str, str] = {}
        counts: dict[str, int] = {}
        for value in refs:
            ref = str(value)
            if not ref or ref in self.label_for:
                continue
            prefix = kind or (ref.split(":", 1)[0] if ":" in ref else "ref")
            counts[prefix] = counts.get(prefix, 0) + 1
            label = f"{prefix}:{counts[prefix]}"
            self.label_for[ref] = label
            self.ref_for[label] = ref

    def relabel(self, value: Any) -> Any:
        """Return a copy of ``value`` with every labelled reference replaced."""
        if isinstance(value, str):
            return self.label_for.get(value, value)
        if isinstance(value, dict):
            return {key: self.relabel(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self.relabel(item) for item in value]
        return value

    def restore(self, value: Any) -> Any:
        """Return a copy of a model's answer with each cited label replaced by
        its reference. Prose is kept as written; only whole values change."""
        if isinstance(value, str):
            return self.ref_for.get(value.strip(), value)
        if isinstance(value, dict):
            return {key: self.restore(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self.restore(item) for item in value]
        return value

    def resolve(self, cited: Iterable[object] | None) -> tuple[list[str], list[str]]:
        """Map cited labels to references: ``(resolved, unresolved)``.

        A canonical reference cited as itself also resolves. Order is kept and
        repeats are dropped; anything else is returned as cited, for the caller
        to reject or report.
        """
        resolved: list[str] = []
        unresolved: list[str] = []
        for value in cited or []:
            text = str(value).strip()
            ref = self.ref_for.get(text) or (text if text in self.label_for else None)
            if ref is None:
                if text and text not in unresolved:
                    unresolved.append(text)
            elif ref not in resolved:
                resolved.append(ref)
        return resolved, unresolved
