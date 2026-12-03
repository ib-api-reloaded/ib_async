"""Pin ``dataclassDelta``: what changed between two states of one record,
under the same display policy as ``dataclassRepr``."""

from __future__ import annotations

import dataclasses
import datetime as dt
from decimal import Decimal

import pytest

from ib_async.contract import Future
from ib_async.objects import TradeLogEntry
from ib_async.order import Order, OrderStatus, Trade
from ib_async.ordertypes import LimitOrder
from ib_async.util import dataclassDelta

EASTERN = dt.timezone(dt.timedelta(hours=-5))


def _at(second: int, micro: int) -> dt.datetime:
    return dt.datetime(2026, 12, 3, 10, 19, second, micro, tzinfo=EASTERN)


def _trade() -> Trade:
    order = LimitOrder("SELL", Decimal(1), Decimal("27549.75"), tif="GTC")
    order.orderId = 12906
    return Trade(
        contract=Future(symbol="NQ", exchange="CME", localSymbol="NQZ6"),
        order=order,
        orderStatus=OrderStatus(orderId=12906, status="Submitted"),
        log=[TradeLogEntry(_at(23, 241661), "Submitted")],
    )


def _snapshot(trade: Trade) -> Trade:
    return dataclasses.replace(
        trade,
        order=dataclasses.replace(trade.order),
        orderStatus=dataclasses.replace(trade.orderStatus),
        log=list(trade.log),
        fills=list(trade.fills),
    )


def test_an_unchanged_record_has_no_delta() -> None:
    trade = _trade()

    assert dataclassDelta(_snapshot(trade), trade) == ""


def test_nested_changes_and_a_grown_list_read_as_what_changed() -> None:
    """The 10:19:25.736 update of order 12906: its status moved and its log
    gained one entry; nothing else is repeated."""

    trade = _trade()
    before = _snapshot(trade)
    trade.orderStatus.status = "PreSubmitted"
    trade.order.lmtPrice = Decimal("27544.0")
    trade.log.append(TradeLogEntry(_at(25, 735251), "Submitted"))

    assert dataclassDelta(before, trade) == (
        "order.lmtPrice=27549.75→27544.0, "
        "orderStatus.status='Submitted'→'PreSubmitted', "
        "log+=[TradeLogEntry(time=2026-12-03T10:19:25.735251-05:00, "
        "status='Submitted')]"
    )


def test_a_field_that_comes_to_carry_information_reads_as_its_value() -> None:
    trade = _trade()
    before = _snapshot(trade)
    trade.orderStatus.filled = Decimal(1)

    assert dataclassDelta(before, trade) == "orderStatus.filled=1"


def test_a_field_that_stops_carrying_information_reads_as_unset() -> None:
    trade = _trade()
    trade.orderStatus.whyHeld = "child"
    before = _snapshot(trade)
    trade.orderStatus.whyHeld = ""

    assert dataclassDelta(before, trade) == "orderStatus.whyHeld='child'→unset"


def test_a_nested_record_appearing_prints_whole() -> None:
    trade = _trade()
    before = _snapshot(trade)
    trade.serverOrder = Order(orderId=12906, action="SELL", ocaType=3)

    assert dataclassDelta(before, trade) == (
        "serverOrder=Order(orderId=12906, action='SELL', ocaType=3)"
    )


def test_a_list_that_did_not_only_grow_prints_old_and_new() -> None:
    trade = _trade()
    before = _snapshot(trade)
    trade.log[0] = TradeLogEntry(_at(23, 241661), "PreSubmitted")

    assert dataclassDelta(before, trade) == (
        "log=[TradeLogEntry(time=2026-12-03T10:19:23.241661-05:00, "
        "status='Submitted')]→[TradeLogEntry(time=2026-12-03T10:19:23.241661-05:00, "
        "status='PreSubmitted')]"
    )


def test_records_of_different_types_are_refused() -> None:
    with pytest.raises(TypeError, match="cannot compare"):
        dataclassDelta(OrderStatus(), Order())
