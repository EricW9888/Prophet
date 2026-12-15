"""Captures are named by their page's own title, with its character references read."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from investos.db import engine
from investos.services.ingestion import _extract_title

# The shared engine's connections belong to the session's event loop.
pytestmark = pytest.mark.asyncio(loop_scope="session")


def _load_migration():
    path = (
        Path(__file__).parents[1]
        / "alembic"
        / "versions"
        / "a1c3e5f7b9d2_name_research_captures_by_their_page.py"
    )
    spec = importlib.util.spec_from_file_location("capture_page_titles", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_page_title_reads_its_character_references():
    page = "<html><head><title>Stock Price, Chart &amp;\n News &#8211; Q&#39;s</title>"
    assert _extract_title(page) == "Stock Price, Chart & News \u2013 Q's"


async def test_earlier_captures_take_their_page_title_and_keep_the_run_name():
    schema = f"capture_titles_{uuid4().hex}"
    run = "Autonomous Discovery: Determine whether the supplied evidence"
    rows = {
        "run_named": (
            run,
            {"search_title": run, "page_title": "Price, Chart &amp; News"},
        ),
        "no_page_title": (run, {"search_title": run}),
        "own_title": ("Filed report", {"page_title": "Filed report &amp; exhibits"}),
        "not_research": ("Mailbox note", {"sender": "synthetic"}),
    }
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await connection.execute(
                text(
                    "CREATE TABLE raw_evidence (id text PRIMARY KEY, title text, metadata_json jsonb)"
                )
            )
            for key, (title, metadata) in rows.items():
                await connection.execute(
                    text(
                        "INSERT INTO raw_evidence VALUES (:id, :title, CAST(:metadata AS jsonb))"
                    ),
                    {"id": key, "title": title, "metadata": json.dumps(metadata)},
                )
            await connection.run_sync(_load_migration()._name_captures_by_page)
            stored = {
                row.id: (row.title, row.metadata_json)
                for row in await connection.execute(
                    text("SELECT id, title, metadata_json FROM raw_evidence")
                )
            }
        finally:
            await transaction.rollback()

    assert stored["run_named"][0] == "Price, Chart & News"
    assert stored["run_named"][1]["search_title"] == run
    assert stored["no_page_title"][0] == run
    # A capture already named otherwise keeps its name; its page title is decoded.
    assert stored["own_title"] == (
        "Filed report",
        {"page_title": "Filed report & exhibits"},
    )
    assert stored["not_research"][0] == "Mailbox note"
