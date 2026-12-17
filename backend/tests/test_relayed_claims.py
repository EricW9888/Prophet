"""Outlets repeating one party's claim are one origin, not several (#432)."""

from datetime import UTC, datetime

from investos.core.prompting import compact_evidence_nodes
from investos.models.knowledge import Claim
from investos.services.corroboration import CorroborationService
from investos.services.retrieval import RetrievalService
from tests.test_corroboration import _packet, _result
from tests.test_investor_workflows import workflow_session  # noqa: F401
from tests.test_source_relationships import source_fixture


async def claim_from_its_own_outlet(session, *, claimant, is_original, byline=None):
    evidence, item = await source_fixture(session, "Demand is improving.")
    evidence.author = byline
    claim = Claim(
        source_item_id=item.id,
        statement="Demand is improving.",
        claim_type="analyst_view",
        claim_kind="assessment",
        claimant=claimant,
        is_original=is_original,
        confidence=0.8,
        tier="credible_interpretation",
        importance="medium",
        directness="direct",
        novelty="new",
        contradiction_role="neutral",
        created_at=datetime(2026, 6, 1, tzinfo=UTC),
    )
    session.add(claim)
    await session.flush()
    return claim


def independent_sources(*nodes):
    result = _result([node["id"] for node in nodes])
    return CorroborationService().assess_result(result, _packet(*nodes))[
        "independent_supporting_source_count"
    ]


async def test_outlets_relaying_one_party_count_as_one_source(
    workflow_session,  # noqa: F811
):
    session = workflow_session
    relayed = await claim_from_its_own_outlet(
        session, claimant="Example Research analyst", is_original=False
    )
    echoed = await claim_from_its_own_outlet(
        session, claimant="example research  ANALYST", is_original=False
    )
    other_party = await claim_from_its_own_outlet(
        session, claimant="A second research firm", is_original=False
    )
    own = await claim_from_its_own_outlet(session, claimant=None, is_original=True)
    # Origin unknown: the claimant is only the page's byline, not a relayed party.
    bylined = await claim_from_its_own_outlet(
        session, claimant="Jordan Writer", is_original=False, byline="Jordan Writer"
    )

    nodes = {
        node["id"]: node
        for node in await RetrievalService(session)._load_nodes(
            [relayed.id, echoed.id, other_party.id, own.id, bylined.id]
        )
    }
    for node in nodes.values():
        node["id"] = str(node["id"])
    relayed, echoed, other_party, own, bylined = (
        nodes[claim.id] for claim in (relayed, echoed, other_party, own, bylined)
    )

    assert relayed["relayed_from"] == "Example Research analyst"
    assert own["relayed_from"] is None and bylined["relayed_from"] is None
    # The model reading the packet sees it too.
    prompt_nodes = compact_evidence_nodes([relayed, own])
    assert prompt_nodes[0]["relayed_from"] == "Example Research analyst"
    assert "relayed_from" not in prompt_nodes[1]
    assert independent_sources(relayed, echoed) == 1
    assert independent_sources(relayed, other_party) == 2
    assert independent_sources(relayed, own, bylined) == 3
    await session.rollback()
