"""Background model calls use the shared time limit.

A short explicit limit on work nobody waits for only throws away provider work:
on 2026-12-02 relation review (25 s) and three assessors (10-12 s) failed
almost every run against a provider answering in 10-175 s. Interactive paths,
where the owner waits, may still set their own limits.
"""

import ast
from pathlib import Path

from investos.config import settings

SERVICES = Path(__file__).resolve().parents[1] / "investos"
MODEL_CALLS = {"call_llm_json", "call_llm_tools", "call_llm_json_streaming"}
# The owner waits on these: Chat's steps, translation he starts, and the
# history import he starts from Settings.
INTERACTIVE = {"services/agent.py", "services/translation.py"}
INTERACTIVE_FUNCTIONS = {("services/portfolio.py", "_parse_llm_csv_rows")}


def _short_limits():
    found = []
    for path in SERVICES.rglob("*.py"):
        relative = path.relative_to(SERVICES).as_posix()
        if relative in INTERACTIVE:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        exempt = set()
        for function in ast.walk(tree):
            if (
                isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
                and (relative, function.name) in INTERACTIVE_FUNCTIONS
            ):
                exempt.update(id(inner) for inner in ast.walk(function))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or id(node) in exempt:
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name not in MODEL_CALLS:
                continue
            for keyword in node.keywords:
                seconds = _seconds(keyword.value)
                if (
                    keyword.arg == "timeout_seconds"
                    and seconds is not None
                    and seconds < settings.LLM_TIMEOUT_SECONDS
                ):
                    found.append(f"{relative}:{node.lineno} ({seconds}s)")
    return found


def _seconds(value):
    """A literal number, or a setting's current value (``settings.NAME``).

    Limits hidden in settings slipped past the literal-only check: paper-run
    checkpoints, pattern discovery and opportunity questions ran at 45 s.
    """
    if isinstance(value, ast.Constant) and isinstance(value.value, (int, float)):
        return value.value
    if (
        isinstance(value, ast.Attribute)
        and isinstance(value.value, ast.Name)
        and value.value.id == "settings"
    ):
        setting = getattr(settings, value.attr, None)
        if isinstance(setting, (int, float)) and not isinstance(setting, bool):
            return setting
    return None


def test_no_background_model_call_sets_a_limit_below_the_shared_one():
    assert _short_limits() == []
