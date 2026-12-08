"""Backend text that reaches the screen uses the reader's words.

Status messages, job summaries, transaction notes and chat replies are written
in the backend and shown as-is. They follow the same vocabulary as the
frontend's visible text, from the shared ``frontend/tests/vocabulary.json``.
Model prompts are not checked: they are not shown.
"""

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "backend" / "investos"

# Keyword arguments, dictionary keys and attributes whose text is shown.
SHOWN = {
    "assistant_message",
    "detail",
    "explanation",
    "headline",
    "label",
    "message",
    "notes",
    "queued_message",
    "reason",
    "status_message",
    "summary",
    "title",
}


# Text that is also matched as data, so its wording cannot change by itself.
# Ledger matching compares transaction notes
# (portfolio._canonical_transaction_notes), and existing trades carry this
# wording; renaming it would stop them matching their confirmation emails.
KNOWN = {
    ("backend/investos/services/mailbox.py", "Deterministic"),
    ("backend/investos/services/mailbox.py", "Ingested"),
}


def _terms():
    data = json.loads(
        (ROOT / "frontend" / "tests" / "vocabulary.json").read_text(encoding="utf-8")
    )
    return [(re.compile(term["pattern"]), term["use"]) for term in data["terms"]]


def _text(node):
    return " ".join(
        sub.value
        for sub in ast.walk(node)
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
    )


def _shown_values(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield from ((k.arg, k.value) for k in node.keywords if k.arg)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    yield key.value, value
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute):
                    yield target.attr, node.value


def internal_words(source, terms):
    found = []
    for key, value in _shown_values(ast.parse(source)):
        if key not in SHOWN:
            continue
        for pattern, use in terms:
            hit = pattern.search(_text(value))
            if hit:
                found.append((value.lineno, hit.group(0), use))
    return found


def test_shown_backend_text_uses_the_readers_words():
    terms = _terms()
    found = [
        f'{path.relative_to(ROOT).as_posix()}:{line}: "{word}" -> {use}'
        for path in sorted(PACKAGE.rglob("*.py"))
        for line, word, use in internal_words(path.read_text(encoding="utf-8"), terms)
        if (path.relative_to(ROOT).as_posix(), word) not in KNOWN
    ]
    assert found == [], "Use the reader's word:\n" + "\n".join(found)


def test_the_check_finds_shown_text_and_skips_prompts():
    terms = _terms()
    source = (
        'job.detail = "Evidence ingestion failed."\n'
        'reply = {"assistant_message": f"Deterministic parse of {x}"}\n'
        'Status(status_message="Shadow is on")\n'
        'prompt = "Use deterministic tools and ingest sources."\n'
        'call(content="Raw evidence follows")\n'
    )
    assert [word for _, word, _ in internal_words(source, terms)] == [
        "ingestion",
        "Deterministic",
        "Shadow",
    ]


def test_job_summaries_count_in_words_not_brackets():
    """Background-job summaries are the sentences Status and Activity show."""
    from investos.services.automation import _counted

    assert _counted(1, "issue") == "1 issue"
    assert _counted(3, "issue") == "3 issues"
    assert _counted(2, "duplicate watch", "duplicate watches") == "2 duplicate watches"
    source = (ROOT / "backend/investos/services/automation.py").read_text(
        encoding="utf-8"
    )
    brackets = [(re.compile(r"\((?:s|es|ies)\)"), "a counted word")]
    assert internal_words(source, brackets) == []
