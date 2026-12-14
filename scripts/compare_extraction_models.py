"""Compare model connections on the same documents with Prophet's own reader.

Each document is sent through the document reader's real request
(``ExtractionWorker.structured_extraction_request``) once per named
connection. The answer is scored with the checks Prophet applies when it
saves extraction results: whether each supporting quote is found, once, in the
submitted text (``bind_source_passage``). It also reports how many items each
answer proposed, and the time it took.

Nothing is saved. Model calls are not written to the model-call ledger, and
provider cooldowns go to a temporary copy, so the running instance's routing
is unchanged. The documents come from a JSON file of ``{"id", "title",
"text"}`` objects, which you export beforehand, read-only.

Only the named connection is tried: routing's usual fallback to the next
connection is switched off, so a failure costs no other provider's quota and is
recorded as a failure.
"""

import argparse
import asyncio
import json
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from investos.core import llm  # noqa: E402
from investos.core.provider_health import ProviderHealthStore  # noqa: E402
from investos.services.source_passages import bind_source_passage  # noqa: E402
from investos.workers.extraction import ExtractionWorker  # noqa: E402

ITEM_FIELDS = ("events", "facts", "claims", "relationships")


def score(answer: dict, text: str) -> dict:
    source_item = SimpleNamespace(id=uuid4(), raw_evidence_id=uuid4())
    counts: dict[str, dict[str, int]] = {}
    for field in ITEM_FIELDS:
        found = missing = unquoted = 0
        for item in answer.get(field) or []:
            if not isinstance(item, dict):
                continue
            quote = item.get("supporting_quote")
            if not isinstance(quote, str) or not quote.strip():
                unquoted += 1
                continue
            statement = str(item.get("statement") or item.get("description") or "")
            passage = bind_source_passage(
                item, statement, text, source_item=source_item
            )
            if passage["status"] == "bound":
                found += 1
            else:
                missing += 1
        counts[field] = dict(found=found, missing=missing, unquoted=unquoted)
    return counts


async def one(worker, connection: str, document: dict, timeout: int) -> dict:
    """One document through one connection. A connection that is cooling down
    is waited for, up to the call's time limit, so a single refusal does not
    turn every later document into an instant failure."""
    deadline = time.perf_counter() + timeout
    while True:
        row = await attempt(worker, connection, document, timeout)
        if "CooldownError" not in row.get("error", ""):
            return row
        if time.perf_counter() + 60 > deadline:
            return row
        await asyncio.sleep(60)


async def attempt(worker, connection: str, document: dict, timeout: int) -> dict:
    request = worker.structured_extraction_request(
        document["title"], document["text"], target_context={}, public=True
    )
    row = dict(connection=connection, document=document["id"])
    started = time.perf_counter()
    llm.chosen_route.set(connection)
    llm.answered_by.set(None)
    try:
        # Awaited directly: wait_for would run it in a copied context, and the
        # record of which connection answered would not reach this one.
        answer = await llm.call_llm_json(**{**request, "timeout_seconds": timeout})
        who = llm.answered_by.get()
        if not who or who[0] != connection:
            row["error"] = f"answered by {who[0] if who else 'the main provider'}"
        else:
            row["model"] = who[2]
            row["checks"] = score(answer, document["text"])
    except Exception as exc:
        row["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    row["seconds"] = round(time.perf_counter() - started, 1)
    return row


async def run(args) -> None:
    output = Path(args.output)
    if output.exists():
        raise SystemExit("Choose a new output path; earlier results are kept.")
    documents = json.loads(Path(args.documents).read_text(encoding="utf-8"))
    worker = ExtractionWorker(None)  # builds requests only; no database use
    rows: list[dict] = []

    async def lane(connection: str) -> None:
        for document in documents:
            row = await one(worker, connection, document, args.timeout)
            rows.append(row)
            output.write_text(
                json.dumps(
                    dict(started=started, documents=len(documents), rows=rows),
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(json.dumps(row), flush=True)

    started = datetime.now(UTC).isoformat()
    await asyncio.gather(*(lane(name) for name in args.connection))


async def _no_ledger(*args, **kwargs):
    return None


async def isolated(args) -> None:
    snapshot = ProviderHealthStore._read()
    with tempfile.TemporaryDirectory(prefix="prophet-model-compare-") as directory:
        health = Path(directory) / "provider-health.json"
        with (
            patch.object(ProviderHealthStore, "_path", staticmethod(lambda: health)),
            patch.object(llm, "_record_model_call", _no_ledger),
            # The chosen connection only: no fallback to the configured order.
            patch.object(llm, "_failover_connections", lambda *a, **k: []),
        ):
            ProviderHealthStore._write(snapshot)
            await run(args)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--documents", required=True)
    parser.add_argument(
        "--connection",
        action="append",
        required=True,
        help="A connection name from Settings; repeat to compare several",
    )
    parser.add_argument("--output", required=True)
    parser.add_argument("--timeout", type=int, default=300)
    asyncio.run(isolated(parser.parse_args()))
