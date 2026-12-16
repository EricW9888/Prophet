"""The discovery model reads the packet's content, not its bookkeeping."""

import json

from investos.services import shadow as shadow_module
from investos.services.shadow import ShadowService

SETUP = {
    "id": "11111111-1111-1111-1111-111111111111",
    "evidence_ref": "setup:11111111-1111-1111-1111-111111111111",
    "signal_name": "Guidance raised",
    "setup_context": "Synthetic guidance moved above consensus.",
    "public_time": "2026-11-20T00:00:00+00:00",
    "entity_id": "22222222-2222-2222-2222-222222222222",
    "raw_evidence_id": "33333333-3333-3333-3333-333333333333",
    "metadata": {"ingested_by": "synthetic", "trace": "x" * 400},
}


def _packet():
    return {
        "captured_at": "2026-11-26T00:00:00+00:00",
        "portfolio": {"total_market_value": 1000.0, "remaining_buying_power": 0.0},
        "candidates": [
            {
                "position_id": "44444444-4444-4444-4444-444444444444",
                "security_id": "55555555-5555-5555-5555-555555555555",
                "ticker": "SYNA",
                "market_setup_signals": [SETUP],
            }
        ],
        "existing_shadow_families": [
            {"family_id": "fam-1", "identity": {"subjects": ["portfolio"]}}
        ],
        "evidence_registry": [
            {
                "ref": SETUP["evidence_ref"],
                "ticker": "SYNA",
                "summary": SETUP["setup_context"],
            }
        ],
        "available_evidence_refs": [SETUP["evidence_ref"]],
    }


async def test_the_model_reads_content_and_its_citations_still_resolve(monkeypatch):
    seen = {}

    async def fake_llm(*, system_prompt, user_prompt, schema, **_):
        seen["prompt"] = user_prompt
        return {"evidence_refs": ["setup:1"]}

    monkeypatch.setattr(shadow_module, "call_llm_json", fake_llm)
    profile, _, _ = await ShadowService(None).evaluate_discovery_context(_packet())

    sent = json.loads(seen["prompt"])["point_in_time_opportunity_packet"]
    [candidate] = sent["candidates"]
    [setup] = candidate["market_setup_signals"]
    assert candidate["ticker"] == "SYNA"
    assert setup["evidence_ref"] == "setup:1"
    assert setup["setup_context"] == SETUP["setup_context"]
    assert sent["existing_shadow_families"][0]["family_id"] == "fam-1"
    assert sent["available_evidence_refs"] == ["setup:1"]
    for omitted in ("evidence_registry", "metadata", "raw_evidence_id", "22222222"):
        assert omitted not in seen["prompt"]
    # The label the model cites resolves against the full stored packet.
    assert profile["evidence_refs"] == [SETUP["evidence_ref"]]
    assert profile["evidence_snapshot"][0]["summary"] == SETUP["setup_context"]
