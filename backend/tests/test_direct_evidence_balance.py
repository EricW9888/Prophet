"""A well-covered company's claims and events still reach its evidence packet."""

from datetime import UTC, datetime, timedelta

from investos.models.entity import Entity
from investos.models.graph import Edge
from investos.models.knowledge import Claim, Event, Fact
from investos.services.retrieval import RetrievalService, interleave
from tests.test_investor_workflows import source_records, workflow_session  # noqa: F401


def test_interleave_takes_turns_and_keeps_each_order():
    assert interleave([1, 2, 3, 4], ["a"], ["x", "y"]) == [1, "a", "x", 2, "y", 3, 4]
    assert interleave([], []) == []


async def test_many_facts_do_not_push_out_claims_and_events(workflow_session):
    session = workflow_session
    _, source_item = await source_records(session)
    company = Entity(name="Synthetic Coverage Co", entity_type="company")
    session.add(company)
    await session.flush()
    now = datetime.now(UTC)
    common = dict(
        source_item_id=source_item.id,
        confidence=0.8,
        tier="hard_fact",
        importance="medium",
        directness="primary",
        novelty="confirming",
        contradiction_role="neutral",
    )
    facts = [
        Fact(
            statement=f"Operating detail {i}",
            fact_type="operational",
            created_at=now - timedelta(minutes=i),
            **common,
        )
        for i in range(30)
    ]
    # Older than every fact: concatenation put them after all thirty.
    claims = [
        Claim(
            statement=f"Management expects change {i}",
            claim_type="forecast",
            created_at=now - timedelta(days=2, minutes=i),
            **common,
        )
        for i in range(2)
    ]
    events = [
        Event(
            title=f"Product recall {i}",
            description=None,
            event_type="recall",
            created_at=now - timedelta(days=3, minutes=i),
        )
        for i in range(2)
    ]
    session.add_all([*facts, *claims, *events])
    await session.flush()
    for node_type, nodes in (("fact", facts), ("claim", claims), ("event", events)):
        for node in nodes:
            session.add(
                Edge(
                    source_type=node_type,
                    source_id=node.id,
                    target_type="entity",
                    target_id=company.id,
                    relationship_type="about",
                )
            )
    await session.flush()

    packet = await RetrievalService(session).retrieve_evidence(
        query="what do I need to know", subject_id=company.id, subject_type="entity"
    )
    direct = set(packet.direct_evidence_ids)

    assert {claim.id for claim in claims} <= direct
    assert {event.id for event in events} <= direct
    assert len(packet.direct_evidence_ids) == 15

    # Historical is older evidence the direct window did not take; nothing repeats.
    historical = packet.historical_evidence_ids
    assert historical and not set(historical) & direct
    assert not set(packet.connected_evidence_ids) & direct
    oldest_facts = {fact.id for fact in facts[-5:]}
    assert oldest_facts <= set(historical)


async def test_a_filings_results_outrank_its_boilerplate(workflow_session):
    session = workflow_session
    _, source_item = await source_records(session)
    company = Entity(name="Synthetic Filing Co", entity_type="company")
    session.add(company)
    await session.flush()
    written = datetime.now(UTC)
    common = dict(
        source_item_id=source_item.id,
        confidence=0.8,
        tier="hard_fact",
        directness="primary",
        novelty="confirming",
        contradiction_role="neutral",
        created_at=written,
    )
    # One extraction writes every item of a filing in the same moment.
    boilerplate = [
        Fact(
            statement=f"Forward-looking statement {i}",
            fact_type="other",
            importance="low",
            **common,
        )
        for i in range(8)
    ]
    results = Fact(
        statement="Quarterly revenue guidance",
        fact_type="financial",
        importance="high",
        **common,
    )
    visionary = [
        Fact(
            statement=f"Long-run ambition {i}",
            fact_type="other",
            importance="medium",
            target_horizon="visionary",
            **{**common, "created_at": written - timedelta(days=30)},
        )
        for i in range(6)
    ]
    session.add_all([*boilerplate, results, *visionary])
    await session.flush()
    for fact in [*boilerplate, results, *visionary]:
        session.add(
            Edge(
                source_type="fact",
                source_id=fact.id,
                target_type="entity",
                target_id=company.id,
                relationship_type="about",
            )
        )
    await session.flush()

    packet = await RetrievalService(session).retrieve_evidence(
        query="latest results", subject_id=company.id, subject_type="entity"
    )
    first = packet.direct_evidence_ids[:6]
    assert first[0] == results.id
    # Long-horizon anchors take turns; they do not fill the first slots.
    assert sum(node in {fact.id for fact in visionary} for node in first) <= 2


def test_anchors_take_one_slot_in_four():
    from investos.services.retrieval import one_in_every

    assert one_in_every([1, 2, 3, 4, 5, 6], ["a", "b"], every=4) == [
        1,
        2,
        3,
        "a",
        4,
        5,
        6,
        "b",
    ]
    assert one_in_every([], ["a", "b"], every=4) == ["a", "b"]
    assert one_in_every([1], ["a"], every=4) == [1, "a"]
