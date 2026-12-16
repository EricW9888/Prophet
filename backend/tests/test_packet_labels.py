"""A model cites packet records by short labels, which resolve back exactly."""

import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from investos.core.packet_labels import PacketLabels
from investos.services import market_setup as market_setup_module
from investos.services import shadow as shadow_module
from investos.services import source as source_module
from investos.services.market_setup import MarketSetupSignalService
from investos.services.shadow import ShadowService
from investos.services.source import SourceService
from tests.test_claim_kind_assessment import bundle


def test_labels_are_short_unique_and_resolve_exactly():
    first, second, market = (
        f"fundamental:{uuid4()}",
        f"fundamental:{uuid4()}",
        "market:SYNA:2026-11-30",
    )
    labels = PacketLabels([first, second, market, first])

    assert labels.label_for == {
        first: "fundamental:1",
        second: "fundamental:2",
        market: "market:1",
    }
    packet = {
        "items": [{"evidence_ref": first, "note": "kept"}],
        "refs": (second, market),
    }
    assert labels.relabel(packet) == {
        "items": [{"evidence_ref": "fundamental:1", "note": "kept"}],
        "refs": ["fundamental:2", "market:1"],
    }
    # A label or a canonical reference resolves; a shortened identifier does not.
    resolved, unresolved = labels.resolve(
        ["fundamental:2", first, "fundamental:2", first[:20], " market:1 "]
    )
    assert resolved == [second, first, market]
    assert unresolved == [first[:20]]
    assert PacketLabels([str(uuid4())], kind="evidence").ref_for.keys() == {
        "evidence:1"
    }


async def test_discovery_shows_labels_and_keeps_canonical_references(monkeypatch):
    fundamental, setup = f"fundamental:{uuid4()}", f"setup:{uuid4()}"
    seen = {}

    async def fake_llm(*, user_prompt, **_):
        seen["prompt"] = user_prompt
        return {
            "should_launch": True,
            "evidence_refs": ["fundamental:1", "setup:1", "setup:9"],
        }

    monkeypatch.setattr(shadow_module, "call_llm_json", fake_llm)
    context = {
        "captured_at": "2026-12-01T00:00:00+00:00",
        "portfolio": {},
        "fundamental_metrics": [{"evidence_ref": fundamental, "value": 1}],
        "setup_signals": [{"evidence_ref": setup}],
        "available_evidence_refs": sorted([fundamental, setup]),
        "evidence_registry": [{"ref": fundamental}, {"ref": setup}],
    }

    profile, _, _ = await ShadowService(None).evaluate_discovery_context(context)

    assert fundamental.split(":", 1)[1] not in seen["prompt"]
    packet = json.loads(seen["prompt"])["point_in_time_opportunity_packet"]
    assert packet["available_evidence_refs"] == ["fundamental:1", "setup:1"]
    assert profile["evidence_refs"] == [fundamental, setup, "setup:9"]
    assert profile["evidence_snapshot"] == [{"ref": fundamental}, {"ref": setup}]


async def test_a_claim_verdict_citing_a_label_is_applied_to_its_evidence(monkeypatch):
    data = bundle("forecast")
    evidence_id = data["follow_up_evidence"][0]["id"]
    prompts = []

    async def fake_llm(**kwargs):
        prompts.append(json.loads(kwargs["user_prompt"]))
        return {
            "assessment": "correct",
            "confidence": 0.9,
            "rationale": "evidence:1 reports the doubling.",
            "limitations": "",
            "assessment_evidence_ids": ["evidence:1"],
            "claim_kind": "forecast",
        }

    monkeypatch.setattr(
        SourceService, "_source_claim_assessment_bundle", AsyncMock(return_value=data)
    )
    monkeypatch.setattr(source_module, "call_llm_json", fake_llm)

    result = await SourceService(session=None).propose_claim_assessment(
        claim_record_id=data["record"].id, apply=False
    )

    assert prompts[0]["later_evidence"][0]["id"] == "evidence:1"
    assert evidence_id not in json.dumps(prompts[0])
    assert [str(item) for item in result["assessment_evidence"]] == [evidence_id]
    assert result["should_apply"] is True


async def test_a_setup_verdict_citing_a_label_is_applied_to_its_evidence(monkeypatch):
    clock = datetime(2026, 11, 1, tzinfo=timezone.utc)
    evidence_id = str(uuid4())
    signal = SimpleNamespace(
        id=uuid4(),
        outcome_status="unscored",
        signal_name="Synthetic setup",
        signal_family="synthetic",
        ticker="SYNA",
        setup_context="Orders rise ahead of results.",
        direction="up",
        event_time=clock,
        public_time=clock,
        as_of=clock,
        created_at=clock,
        actual_context=None,
        price_reaction=None,
        investment_relevance=None,
        next_test=None,
        raw_evidence_id=None,
        source_item_id=None,
    )
    session = Mock()
    session.execute = AsyncMock(
        return_value=Mock(**{"scalar_one_or_none.return_value": signal})
    )
    prompts = []

    async def fake_llm(**kwargs):
        prompts.append(json.loads(kwargs["user_prompt"]))
        return {
            "assessment": "validated",
            "confidence": 0.9,
            "rationale": "evidence:1 shows the orders.",
            "limitations": "",
            "assessment_evidence_ids": ["evidence:1"],
        }

    monkeypatch.setattr(
        MarketSetupSignalService, "_assessment_due", lambda self, signal, **_: True
    )
    monkeypatch.setattr(
        MarketSetupSignalService, "_assessment_subjects", lambda self, signal: []
    )
    monkeypatch.setattr(
        SourceService,
        "follow_up_graph_evidence",
        AsyncMock(
            return_value=[
                {"id": evidence_id, "node_type": "raw_evidence", "text": "Orders rose."}
            ]
        ),
    )
    monkeypatch.setattr(market_setup_module, "call_llm_json", fake_llm)

    result = await MarketSetupSignalService(session).propose_outcome_assessment(
        signal_id=signal.id
    )

    assert prompts[0]["later_evidence"][0]["id"] == "evidence:1"
    assert [str(item) for item in result["assessment_evidence"]] == [evidence_id]
    assert result["should_apply"] is True


async def test_chat_cites_evidence_by_label_and_keeps_its_ids(monkeypatch):
    from investos.services import reasoning as reasoning_module

    first, second = str(uuid4()), str(uuid4())
    packet = {
        "direct_evidence": [{"id": first, "text": "Orders rose."}],
        "historical_evidence": [{"id": second, "text": "Orders fell last year."}],
    }
    seen = {}

    async def fake_llm(*, user_prompt, **_):
        seen["prompt"] = user_prompt
        return {
            "supporting_evidence_ids": ["evidence:1"],
            "material_assertions": [
                {
                    "statement": "Orders rose.",
                    "supporting_evidence_ids": ["evidence:1", "evidence:2"],
                }
            ],
            "reasoning": "evidence:1 is the newer report.",
        }

    monkeypatch.setattr(reasoning_module, "call_llm_json", fake_llm)

    result = await reasoning_module.call_llm_citing(packet, packet, schema={})

    assert first not in seen["prompt"] and second not in seen["prompt"]
    assert result["supporting_evidence_ids"] == [first]
    assert result["material_assertions"][0]["supporting_evidence_ids"] == [
        first,
        second,
    ]
    assert result["reasoning"] == "evidence:1 is the newer report."


async def test_a_watch_and_its_evidence_are_cited_by_label(monkeypatch):
    from investos.services import watcher_evidence as watcher_module
    from investos.services.watcher_evidence import WatcherEvidenceService

    watcher = SimpleNamespace(id=uuid4(), ticker="SYNA")
    item_id = str(uuid4())
    seen = {}

    async def fake_llm(*, user_prompt, **_):
        seen["prompt"] = user_prompt
        return {
            "evaluations": [
                {
                    "watcher_id": "watch:1",
                    "outcome": "triggered",
                    "evidence_refs": [{"type": "fact", "id": "item:1"}],
                    "confidence": 0.9,
                }
            ]
        }

    monkeypatch.setattr(watcher_module, "call_llm_json", fake_llm)
    monkeypatch.setattr(
        WatcherEvidenceService,
        "_watcher_context",
        staticmethod(lambda w: {"watcher_id": str(w.id)}),
    )
    candidates = {"objects": [{"type": "fact", "id": item_id, "text": "Orders rose."}]}

    result = await WatcherEvidenceService(None)._evaluate_in_parts(
        [watcher], candidates
    )

    assert str(watcher.id) not in seen["prompt"] and item_id not in seen["prompt"]
    [decision] = result["evaluations"]
    assert decision["watcher_id"] == str(watcher.id)
    assert decision["evidence_refs"] == [{"type": "fact", "id": item_id}]


def test_every_model_call_asking_for_evidence_ids_uses_labels():
    """A new call that asks a model to repeat evidence IDs must label them."""
    import ast
    import importlib
    from pathlib import Path

    services = Path(__file__).resolve().parents[1] / "investos" / "services"
    asks_for_ids = re.compile(r"(evidence_ids|evidence_refs)$")

    def wants_ids(schema) -> bool:
        if isinstance(schema, dict):
            return any(
                (isinstance(key, str) and asks_for_ids.search(key)) or wants_ids(value)
                for key, value in schema.items()
            )
        if isinstance(schema, list):
            return any(wants_ids(item) for item in schema)
        return False

    unlabelled, checked = [], set()
    for path in sorted(services.glob("*.py")):
        module = importlib.import_module(f"investos.services.{path.stem}")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            body = ast.unparse(function)
            for call in ast.walk(function):
                name = getattr(getattr(call, "func", None), "id", None)
                if name != "call_llm_json":
                    continue
                schema = next(
                    (k.value for k in call.keywords if k.arg == "schema"), None
                )
                value = (
                    getattr(module, schema.id, None)
                    if isinstance(schema, ast.Name)
                    else None
                )
                if not wants_ids(value):
                    continue
                checked.add(path.name)
                if not re.search(r"[Ll]abels\b", body):
                    unlabelled.append(f"{path.name}:{function.name}")
    assert not unlabelled
    # The scan reached the known direct callers, so an empty result means something.
    assert {"source.py", "market_setup.py", "shadow.py"} <= checked
