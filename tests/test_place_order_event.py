"""placeOrderEvent carries the exact order each placeOrder sent.

A modification leaves ``trade.order`` on the terms TWS last acknowledged
until TWS echoes the change, so the event's order is the only place the new
terms can be read when the modification is sent.
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal

import ib_async as ibi
from ib_async import Order, Trade
from ib_async.util import getLoop
from tests._sim import CONTRACT, SimulatedTws


def test_a_new_order_emits_the_order_it_sent() -> None:
    tws = SimulatedTws(getLoop())
    sent: list[tuple[Trade, Order]] = []
    tws.ib.placeOrderEvent += lambda trade, order: sent.append((trade, order))

    trade = tws.ib.placeOrder(CONTRACT, ibi.LimitOrder("BUY", 5, 50.00))

    assert sent == [(trade, trade.order)]
    assert sent[0][1] is trade.order


def test_a_modification_emits_the_new_terms_before_tws_echoes_them() -> None:
    tws = SimulatedTws(getLoop())
    trade = tws.ib.placeOrder(CONTRACT, ibi.LimitOrder("BUY", 5, 50.00))
    tws.run()
    tws.acknowledge(tws.orders[trade.order.orderId])
    sent: list[tuple[Trade, Order]] = []
    modified: list[Trade] = []
    tws.ib.placeOrderEvent += lambda trade, order: sent.append((trade, order))
    tws.ib.orderModifyEvent += modified.append

    revision = dataclasses.replace(trade.order, lmtPrice=Decimal(51))
    returned = tws.ib.placeOrder(CONTRACT, revision)

    assert returned is trade
    assert modified == [trade]
    assert sent == [(trade, revision)]
    # the live order keeps the acknowledged terms until TWS echoes the change
    assert trade.order.lmtPrice == Decimal(50)
    assert sent[0][1].lmtPrice == Decimal(51)
