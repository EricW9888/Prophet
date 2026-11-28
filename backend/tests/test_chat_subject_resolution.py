"""A question naming a company resolves to the company, not to its products."""

from uuid import uuid4

import pytest

from investos.models.entity import Entity, Security
from investos.models.portfolio import Position
from investos.services.agent import AgentService
from tests.test_investor_workflows import workflow_session  # noqa: F401


async def held_company_with_products(session):
    tag = uuid4().hex[:6]
    word = f"Zr{tag}"
    company = Entity(name=f"{word}, Inc.", entity_type="company")
    # More product and segment records than the six candidates kept, as on a
    # real instance where a well-covered company has many named products.
    products = [
        Entity(name=f"{word} {part}", entity_type="product")
        for part in (
            "Model A",
            "Drive Assist",
            "Vision",
            "Energy Storage",
            "Truck",
            "Robot",
            "Shuttle",
        )
    ]
    session.add_all([company, *products])
    await session.flush()
    ticker = f"Z{tag[:3].upper()}"
    security = Security(
        entity_id=company.id,
        ticker=ticker,
        asset_class="equity",
        instrument_type="common_stock",
    )
    session.add(security)
    await session.flush()
    session.add(
        Position(
            security_id=security.id,
            direction="long",
            list_type="holding",
            quantity=1,
            market_value=10,
        )
    )
    await session.flush()
    return word, ticker, company


@pytest.mark.parametrize("hint_kind", ["ticker", "name", "model_unavailable"])
async def test_a_plain_company_name_resolves_to_the_company(
    workflow_session, hint_kind
):
    word, ticker, company = await held_company_with_products(workflow_session)
    hint = {
        "ticker": {"subject_kind": "entity", "ticker": ticker, "search_text": word},
        "name": {"subject_kind": "entity", "ticker": "", "search_text": word},
        # The 3-second hint call failed or timed out.
        "model_unavailable": {"subject_kind": "none"},
    }[hint_kind]

    resolved = await AgentService(workflow_session).resolve_context(
        message=f"what do i need to know about {word.lower()}",
        subject_id=None,
        subject_type=None,
        subject_hint=hint,
    )

    assert resolved.subject_id == company.id


async def test_hint_candidates_rank_the_ticker_and_own_name_above_mentions(
    workflow_session,
):
    word, ticker, company = await held_company_with_products(workflow_session)
    service = AgentService(workflow_session)

    by_ticker = await service._candidates_for_subject_hint(
        {"subject_kind": "entity", "ticker": ticker, "search_text": word}
    )
    by_name = await service._candidates_for_subject_hint(
        {"subject_kind": "entity", "ticker": "", "search_text": word}
    )

    assert by_ticker[0].subject_id == company.id and by_ticker[0].score == 60
    assert by_name[0].subject_id == company.id and by_name[0].score == 50
    assert all(candidate.score < 50 for candidate in by_name[1:])
