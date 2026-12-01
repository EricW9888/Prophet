"""A failure that changes what Prophet shows must leave a trace.

On 2026-12-01 a price refresh failed inside `except Exception: pass`, and
two parts of one page showed different account values. Reasoning recoveries
failed the same way while two-thirds of a week's answers fell back to a
template. A handler that catches everything and records nothing now fails
this test, unless its code says it is best effort and why.
"""

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "investos"
RECORDS = (
    "logger",
    "logging",
    "log_",
    "warning(",
    "error(",
    "exception(",
    "raise",
    "record_",
    "telemetry",
    "detail",
    "failure",
    "errors",
    "append(",
    "status",
)


def _catches_everything(handler: ast.ExceptHandler) -> bool:
    kind = handler.type
    if kind is None:
        return True
    names = kind.elts if isinstance(kind, ast.Tuple) else [kind]
    return any(
        getattr(name, "id", getattr(name, "attr", None))
        in {"Exception", "BaseException"}
        for name in names
    )


def _does_nothing(handler: ast.ExceptHandler) -> bool:
    return all(
        isinstance(statement, (ast.Pass, ast.Continue))
        or (
            isinstance(statement, ast.Return)
            and (statement.value is None or isinstance(statement.value, ast.Constant))
        )
        for statement in handler.body
    )


def silent_handlers() -> list[str]:
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.ExceptHandler):
                continue
            if not _catches_everything(node) or not _does_nothing(node):
                continue
            if any(word in ast.unparse(node) for word in RECORDS):
                continue
            end = node.body[-1].end_lineno or node.lineno
            span = "\n".join(lines[node.lineno - 3 : end]).lower()
            if "best effort" in span:
                continue
            found.append(f"{path.relative_to(PACKAGE.parent)}:{node.lineno}")
    return found


def test_no_handler_swallows_every_error_without_a_trace():
    assert silent_handlers() == [], (
        "These handlers catch every error and record nothing. Log what failed "
        "and what it means, or say in a comment why ignoring it is best effort."
    )


async def test_a_failed_overview_refresh_shows_the_stored_prices(monkeypatch, caplog):
    from unittest.mock import AsyncMock

    from investos.api.routes import portfolio as route

    session = AsyncMock()
    refresh = AsyncMock(side_effect=RuntimeError("quote save failed"))
    overview = AsyncMock(return_value="stored overview")
    monkeypatch.setattr(
        route,
        "MarketDataService",
        lambda s: type("M", (), {"refresh_live_prices": refresh})(),
    )
    monkeypatch.setattr(
        route, "PortfolioService", lambda s: type("P", (), {"overview": overview})()
    )
    monkeypatch.setitem(route._last_overview_refresh, "at", -1e9)

    assert (
        await route.get_portfolio_overview(refresh=True, session=session)
        == "stored overview"
    )
    # Unsaved prices are discarded, so this page agrees with every other one.
    session.rollback.assert_awaited_once()
    assert "Overview price refresh failed" in caplog.text


async def test_startup_loads_the_compiled_libraries_first(monkeypatch):
    from investos import main

    calls = []
    monkeypatch.setattr(
        main, "load_compiled_dependencies", lambda: calls.append("loaded")
    )
    monkeypatch.setattr(main, "shared_ssl_context", lambda: calls.append("tls"))

    class Stop(Exception):
        pass

    monkeypatch.setattr(
        main, "AutomationCoordinator", lambda: (_ for _ in ()).throw(Stop())
    )
    try:
        async with main.lifespan(main.app):
            pass
    except Stop:
        pass
    assert calls[:1] == ["loaded"]
