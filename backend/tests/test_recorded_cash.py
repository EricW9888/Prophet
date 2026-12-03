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
    """2026-12-03: Settings held 0.0 while the ledger held $2,146.24, and paper
    copies of the portfolio started without its cash."""
    runtime = RuntimeSettings()
    runtime.portfolio.remaining_buying_power = 0.0
    monkeypatch.setattr(RuntimeSettingsStore, "load", lambda: runtime)
    future = datetime.now(UTC) + timedelta(days=3650)
    workflow_session.add(
        CashLedgerEntry(
            id=uuid4(),
            executed_at=future,
            amount=2146.24,
            balance_after=2146.24,
            entry_type="deposit",
        )
    )
    await workflow_session.flush()
    assert await recorded_cash(workflow_session) == 2146.24
    service = ShadowService(workflow_session)
    assert await service._recorded_cash() == 2146.24
    assert service._actual_portfolio_total([], 2146.24) == 2146.24
