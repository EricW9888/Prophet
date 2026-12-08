"""Prophet's act-now-or-wait paper runs are renamed, and only those."""

import importlib.util
from pathlib import Path

from sqlalchemy import text

from tests.test_investor_workflows import workflow_session  # noqa: F401

MIGRATION = (
    Path(__file__).resolve().parents[1]
    / "alembic/versions/52b5c021b52a_name_runs_by_their_question.py"
)


async def _apply(monkeypatch, session, step):
    spec = importlib.util.spec_from_file_location("rename_runs", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    statements = []
    monkeypatch.setattr(migration.op, "execute", statements.append, raising=False)
    getattr(migration, step)()
    for statement in statements:
        await session.execute(text(statement))
    return sorted(
        (await session.execute(text("SELECT name FROM shadow_experiments"))).scalars()
    )


async def test_the_rename_keeps_the_ticker_and_leaves_other_runs_alone(
    monkeypatch, workflow_session  # noqa: F811
):
    # A temporary table of the same name is read before the real one.
    await workflow_session.execute(
        text("CREATE TEMP TABLE shadow_experiments (name text) ON COMMIT DROP")
    )
    await workflow_session.execute(
        text(
            "INSERT INTO shadow_experiments VALUES "
            "('Operating loop: SYNA'), ('My own Operating loop: test'), ('Custom run')"
        )
    )

    assert await _apply(monkeypatch, workflow_session, "upgrade") == [
        "Act now or wait: SYNA",
        "Custom run",
        "My own Operating loop: test",
    ]
    assert await _apply(monkeypatch, workflow_session, "downgrade") == [
        "Custom run",
        "My own Operating loop: test",
        "Operating loop: SYNA",
    ]
