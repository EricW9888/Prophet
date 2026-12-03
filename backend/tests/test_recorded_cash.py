"""Current cash has one source: the ledger's latest balance."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from investos.models.portfolio import CashLedgerEntry
from investos.services.portfolio import recorded_cash
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from investos.services.shadow import ShadowService
from tests.test_investor_workflows import workflow_session  # noqa: F401


async def test_simulate_reads_the_ledger_not_the_old_settings_field(
    monkeypatch, workflow_session  # noqa: F811
):
    runtime = RuntimeSettings()
    runtime.portfolio.remaining_buying_power = 0.0
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)
    future = datetime.now(UTC) + timedelta(days=3650)
    workflow_session.add(
        CashLedgerEntry(
            id=uuid4(),
            executed_at=future,
            amount=725.50,
            balance_after=725.50,
            entry_type="deposit",
        )
    )
    await workflow_session.flush()
    assert await recorded_cash(workflow_session) == 725.50
    service = ShadowService(workflow_session)
    assert await service._recorded_cash() == (725.50, "cash_ledger")
    assert service._actual_portfolio_total([], 725.50) == 725.50

    snapshot = {"snapshot_summary": {"remaining_buying_power": 75.50}}
    assert await service._comparison_cash(snapshot) == (75.50, "starting_cash")

    snapshot["snapshot_summary"]["cash_basis"] = "cash_ledger"
    assert await service._comparison_cash(snapshot) == (725.50, "cash_ledger")
