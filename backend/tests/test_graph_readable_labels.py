"""Graph labels are words, not stored codes."""

from types import SimpleNamespace

import pytest

from investos.services.graph import GraphService
from investos.services.ownership_signals import OwnershipSignalService


def test_a_conclusion_without_a_summary_is_named_by_its_stance_in_words():
    service = GraphService.__new__(GraphService)
    for stance, label in [("no_view", "No view yet"), ("bullish", "Bullish view")]:
        node = SimpleNamespace(current_thesis_summary=None, current_stance=stance)
        assert service._node_label("conclusion", node) == label
    summarized = SimpleNamespace(
        current_thesis_summary="Margins recover", current_stance="bullish"
    )
    assert service._node_label("conclusion", summarized) == "Margins recover"


async def test_an_ownership_signal_is_named_by_its_own_sentence(monkeypatch):
    created = {}

    class FakeSetups:
        def __init__(self, session):
            pass

        async def create_signal(self, **fields):
            created.update(fields)

    monkeypatch.setattr(
        "investos.services.market_setup.MarketSetupSignalService", FakeSetups
    )
    service = OwnershipSignalService(session=None)

    async def no_weights():
        return {}

    monkeypatch.setattr(service, "portfolio_weights_by_ticker", no_weights)
    evidence = SimpleNamespace(
        id="e1",
        source_item_type="insider_disclosure",
        title="Doe Jane (director) sold 5,000 SYNQ shares at an average $102.40",
        metadata_json={
            "ticker": "SYNQ",
            "transaction_code": "S",
            "transaction_type": "sold",
        },
        url=None,
        event_time=None,
        public_time=None,
    )
    await service._store_market_setup_signal(
        evidence, SimpleNamespace(source_type="filing")
    )
    assert created["signal_name"] == evidence.title


@pytest.mark.asyncio(loop_scope="session")
async def test_a_security_on_the_map_is_named_by_its_ticker_and_company():
    from uuid import uuid4

    from investos.db import async_session_maker
    from investos.models.entity import Entity, Security

    async with async_session_maker() as session:
        entity = Entity(name="Compression Partners LP", entity_type="company")
        session.add(entity)
        await session.flush()
        security = Security(
            entity_id=entity.id,
            ticker=f"C{uuid4().hex[:5].upper()}",
            asset_class="equity",
            instrument_type="common_stock",
        )
        session.add(security)
        await session.flush()
        service = GraphService(session)
        node = await service._load_node("security", security.id)
        assert service._node_label("security", node) == security.ticker
        assert service._node_subtitle("security", node) == "Compression Partners LP"
        assert service._node_body("security", node) == (
            f"{security.ticker} · Compression Partners LP, listed as common stock."
        )
        await session.rollback()


def test_every_record_type_the_map_loads_has_a_name_on_screen():
    """A type without its own name shows its raw ID or internal name."""
    from pathlib import Path
    from types import SimpleNamespace

    from investos.services.graph_registry import durable_graph_model_map

    labels = (
        Path(__file__).resolve().parents[2] / "frontend/src/lib/graph-labels.ts"
    ).read_text(encoding="utf-8")
    types = {*durable_graph_model_map(), "portfolio"}
    unnamed = sorted(t for t in types if f'nodeType === "{t}"' not in labels)
    assert unnamed == []
    record = SimpleNamespace(id="raw-id")
    service = GraphService(None)
    for node_type in types:
        try:
            label = service._node_label(node_type, record)
        except AttributeError:
            continue  # the type has its own case, which reads its own fields
        assert label != "raw-id", node_type
