"""A closed position with no recorded trades has an unknown result, not zero."""

from types import SimpleNamespace

from investos.services.portfolio import PortfolioService


def _position(lots):
    return SimpleNamespace(
        security=SimpleNamespace(ticker="SYN", instrument_type="equity", entity=None),
        lots=lots,
    )


def test_no_lots_means_no_realized_figure():
    position = _position([])
    PortfolioService._decorate_position(
        PortfolioService.__new__(PortfolioService), position
    )
    assert position.realized_pnl is None


def test_recorded_lots_sum_as_before():
    position = _position(
        [SimpleNamespace(realized_pnl=12.5), SimpleNamespace(realized_pnl=-2.5)]
    )
    PortfolioService._decorate_position(
        PortfolioService.__new__(PortfolioService), position
    )
    assert position.realized_pnl == 10.0
