"""A model cites packet records by short labels, which resolve back exactly."""

import json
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
