"""Model calls are timed by the shared rule, never by a number at the call site.

A fixed limit shorter than the models take made a step skip every request and
fall back to a template (the research planner gave 5 seconds; no connection
answers that fast). An outer clock around a call cuts off a model that is still
producing output, which the shared rule would let finish."""

import ast
from pathlib import Path

MODEL_CALLS = {"call_llm_json", "call_llm_json_streaming", "call_llm_tools"}
ROOT = Path(__file__).resolve().parents[1] / "investos"


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _configured(value: ast.AST) -> bool:
    """Only a configured limit, as set: no literal, constant, or clamp around it.
    A clamp such as max(20, min(limit, 45)) is a fixed limit in disguise."""
    return (
        isinstance(value, ast.Attribute)
        and isinstance(value.value, ast.Name)
        and value.value.id == "settings"
    )


def _offences():
    for path in sorted(ROOT.rglob("*.py")):
        if path.name == "llm.py" and path.parent.name == "core":
            continue  # the shared rule itself
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _name(node.func)
            where = f"{path.relative_to(ROOT.parent)}:{node.lineno}"
            if name in MODEL_CALLS:
                for keyword in node.keywords:
                    if keyword.arg == "timeout_seconds" and not _configured(
                        keyword.value
                    ):
                        yield f"{where} gives a model call a limit of its own"
            if name == "wait_for" and node.args:
                inner = node.args[0]
                if isinstance(inner, ast.Call) and _name(inner.func) in MODEL_CALLS:
                    yield f"{where} puts an outer clock around a model call"


def test_no_model_call_carries_its_own_clock():
    assert list(_offences()) == []
