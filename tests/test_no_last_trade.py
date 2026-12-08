"""IBKR's marker for no last trade, a last price of -1 with size 0.

For a contract that trades it shows as the empty price whatever tick
came first; for an index, whose values come with size 0 and can be -1
(TICK-NYSE), it does so only once a close above 0 has arrived. The
tests use None as the empty price and size, so a -1 left in place shows.
"""

from __future__ import annotations

import pytest

import ib_async as ibi
from ib_async import Contract, IBDefaults

LAST, DELAYED_LAST, CLOSE = 4, 68, 9
TRADED = ["STK", "OPT", "FUT", "CASH", "BAG"]


def _ticker(secType: str, conId: int = 1) -> tuple[ibi.IB[None], ibi.Ticker[None]]:
    ib: ibi.IB[None] = ibi.IB(defaults=IBDefaults(emptyPrice=None, emptySize=None))
    contract = Contract(secType=secType, symbol="X", conId=conId)
    ticker = ib.wrapper.subscriptions.get_or_create_ticker(contract)
    ib.wrapper.subscriptions._ticker_by_reqid[conId] = ticker
    return ib, ticker


def _loggedTypes(ticker: ibi.Ticker[None]) -> list[int]:
    return [tick.tickType for tick in ticker.ticks]


@pytest.mark.parametrize("tickType", [LAST, DELAYED_LAST])
@pytest.mark.parametrize("secType", TRADED)
def test_no_last_trade_before_the_close_shows_empty(
    secType: str, tickType: int
) -> None:
    ib, ticker = _ticker(secType)

    ib.wrapper.priceSizeTick(1, tickType, -1.0, 0.0)
    ib.wrapper.priceSizeTick(1, CLOSE, 354.0, 0.0)

    assert (ticker.last, ticker.lastSize) == (None, None)
    assert _loggedTypes(ticker) == [CLOSE]


@pytest.mark.parametrize("secType", TRADED)
def test_no_last_trade_after_the_close_shows_empty(secType: str) -> None:
    ib, ticker = _ticker(secType)

    ib.wrapper.priceSizeTick(1, CLOSE, 354.0, 0.0)
    ib.wrapper.priceSizeTick(1, LAST, -1.0, 0.0)

    assert (ticker.last, ticker.lastSize) == (None, None)


def test_a_traded_last_keeps_its_price() -> None:
    ib, ticker = _ticker("STK")

    ib.wrapper.priceSizeTick(1, LAST, 101.5, 100.0)

    assert (ticker.last, ticker.lastSize) == (101.5, 100.0)
    assert _loggedTypes(ticker) == [LAST]


def test_an_index_without_a_close_keeps_minus_one_as_its_value() -> None:
    """TICK-NYSE: -1 with size 0 is a reading, and it has no close."""
    ib, ticker = _ticker("IND")

    ib.wrapper.priceSizeTick(1, LAST, -1.0, 0.0)

    assert (ticker.last, ticker.lastSize) == (-1.0, 0.0)
    assert _loggedTypes(ticker) == [LAST]


def test_an_index_with_a_positive_close_shows_no_last_as_empty() -> None:
    ib, ticker = _ticker("IND")

    ib.wrapper.priceSizeTick(1, CLOSE, 5800.0, 0.0)
    ib.wrapper.priceSizeTick(1, LAST, -1.0, 0.0)

    assert (ticker.last, ticker.lastSize) == (None, None)


def test_an_index_reading_with_size_zero_is_kept() -> None:
    ib, ticker = _ticker("IND")

    ib.wrapper.priceSizeTick(1, CLOSE, 5800.0, 0.0)
    ib.wrapper.priceSizeTick(1, LAST, 5812.25, 0.0)

    assert ticker.last == 5812.25


def test_a_contract_of_unknown_type_is_read_as_an_index_could_be() -> None:
    ib, ticker = _ticker("")

    ib.wrapper.priceSizeTick(1, LAST, -1.0, 0.0)
    assert ticker.last == -1.0

    ib.wrapper.priceSizeTick(1, CLOSE, 20.0, 0.0)
    ib.wrapper.priceSizeTick(1, LAST, -1.0, 0.0)
    assert ticker.last is None


def test_tick_by_tick_uses_the_same_rule() -> None:
    ib, stock = _ticker("STK", conId=1)
    ib.wrapper.subscriptions._ticker_by_reqid[2] = index = (
        ib.wrapper.subscriptions.get_or_create_ticker(
            Contract(secType="IND", symbol="TICK-NYSE", conId=2)
        )
    )

    for reqId in (1, 2):
        ib.wrapper.tickByTickAllLast(
            reqId, 1, 0, -1.0, 0.0, ibi.TickAttribLast(), "", ""
        )

    stockTick, indexTick = stock.tickByTicks[-1], index.tickByTicks[-1]
    assert isinstance(stockTick, ibi.TickByTickAllLast)
    assert isinstance(indexTick, ibi.TickByTickAllLast)
    assert (stock.last, stockTick.price) == (None, None)
    assert (index.last, indexTick.price) == (-1.0, -1.0)
