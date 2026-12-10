"""Completed-order replay must never fabricate permanently-open ghost trades.

If ``reqCompletedOrders`` replay materializes Trades whose
``orderStatus.status`` is not a DoneState (unset/unrecognized
``completedStatus``), they would live in ``openTrades()``/``openOrders()``
forever — rendered as open orders no client could cancel (and with
``orderStatus.clientId`` defaulted to 0, per-client cancel matching would
skip them). The completed-orders channel is terminal BY DEFINITION: any trade
it creates or touches must satisfy ``Trade.isDone()``, preserve the raw
broker status in the trade log, and carry the owning clientId.
"""

from __future__ import annotations

import pytest

import ib_async as ibi
from ib_async._requests import SingletonKey
from ib_async.order import Order, OrderState, OrderStatus


def _completed(
    ib: ibi.IB[None],
    permId: int,
    status: str,
    clientId: int = 169,
    completedStatus: str = "",
) -> ibi.Trade:
    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 100 + permId
    order = Order(orderId=9000 + permId, permId=permId, clientId=clientId)
    ib.wrapper.requests.completedOrders.open(SingletonKey("completedOrders"))
    ib.wrapper.completedOrder(
        contract, order, OrderState(status=status, completedStatus=completedStatus)
    )
    ib.wrapper.completedOrdersEnd()
    return ib.wrapper.permId2Trade[permId]


def test_unset_status_classifies_inactive_and_stays_out_of_open_trades() -> None:
    ib = ibi.IB()
    trade = _completed(ib, 42, status="")

    assert trade.isDone()
    assert trade.orderStatus.status == OrderStatus.Inactive
    assert trade not in ib.openTrades()
    assert trade in ib.trades()
    # Ground truth preserved: the raw broker status is journaled on the trade.
    assert any("raw status ''" in entry.message for entry in trade.log)


def test_unrecognized_status_classifies_inactive_with_raw_log() -> None:
    ib = ibi.IB()
    trade = _completed(ib, 43, status="SomeNewBrokerStatus")

    assert trade.isDone()
    assert trade.orderStatus.status == OrderStatus.Inactive
    assert trade not in ib.openTrades()
    assert any(
        "raw status 'SomeNewBrokerStatus'" in entry.message for entry in trade.log
    )


def test_recognized_terminal_status_is_preserved_verbatim() -> None:
    ib = ibi.IB()
    trade = _completed(ib, 44, status="Filled")

    assert trade.isDone()
    assert trade.orderStatus.status == "Filled"
    assert trade not in ib.openTrades()
    # No raw-status annotation when the broker status was already terminal.
    assert not any("raw status" in entry.message for entry in trade.log)


def test_completed_trade_carries_owning_client_id() -> None:
    ib = ibi.IB()
    trade = _completed(ib, 45, status="Cancelled", clientId=169)

    assert trade.orderStatus.clientId == 169


def test_existing_live_trade_is_normalized_terminal_by_completed_echo() -> None:
    ib = ibi.IB()
    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 146
    order = Order(orderId=9046, permId=46, clientId=169)
    # A live openOrder snapshot wires up the Trade first.
    ib.wrapper.requests.openOrders.open(SingletonKey("openOrders"))
    ib.wrapper.openOrder(9046, contract, order, OrderState(status="Submitted"))
    ib.wrapper.openOrderEnd()
    live = ib.wrapper.permId2Trade[46]
    assert not live.isDone()

    # The completed echo with an unrecognized status must still terminalize it.
    ib.wrapper.requests.completedOrders.open(SingletonKey("completedOrders"))
    ib.wrapper.completedOrder(contract, order, OrderState(status=""))
    ib.wrapper.completedOrdersEnd()

    assert live.isDone()
    assert live.orderStatus.status == OrderStatus.Inactive
    assert live not in ib.openTrades()


# TWS API 10.51 fills ``completedStatus`` with descriptive text and
# leaves ``status`` empty; these cases mirror that wire shape.
TWS_1051_PHRASINGS = [
    ("Filled Size: 10", OrderStatus.Filled),
    ("Filled Size: 0.5", OrderStatus.Filled),
    ("Filled Size: 1,000", OrderStatus.Filled),
    ("Cancelled by Trader", OrderStatus.Cancelled),
    (
        "Cancelled by System:\nCancel parent on new cancelling order",
        OrderStatus.Cancelled,
    ),
    # An order that reached its GTD or DAY expiry (#273).
    ("Expired (5)", OrderStatus.Cancelled),
]


@pytest.mark.parametrize(("text", "terminal"), TWS_1051_PHRASINGS)
def test_terminal_from_completed_maps_tws_1051_phrasings(
    text: str, terminal: str
) -> None:
    assert OrderStatus.terminalFromCompleted(text) == terminal


@pytest.mark.parametrize("status", sorted(OrderStatus.DoneStates))
def test_terminal_from_completed_keeps_plain_done_states(status: str) -> None:
    assert OrderStatus.terminalFromCompleted(status) == status


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Submitted",
        "SomeNewBrokerStatus",
        "Filled Size:",
        "Cancelled by ",
        "Expired",
        "Expired ()",
    ],
)
def test_terminal_from_completed_rejects_everything_else(text: str) -> None:
    assert OrderStatus.terminalFromCompleted(text) is None


@pytest.mark.parametrize(("text", "terminal"), TWS_1051_PHRASINGS)
def test_tws_1051_completed_status_text_reports_its_terminal_state(
    caplog: pytest.LogCaptureFixture, text: str, terminal: str
) -> None:
    ib = ibi.IB()
    trade = _completed(ib, 50, status="", completedStatus=text)

    assert trade.isDone()
    assert trade.orderStatus.status == terminal
    assert trade not in ib.openTrades()
    assert "reported non-terminal status" not in caplog.text
    assert any(f"raw status {text!r}" in entry.message for entry in trade.log)


def test_tws_1051_text_terminalizes_an_existing_live_trade_correctly() -> None:
    """The completed echo for an order this session already saw live
    must land on Filled, not the Inactive fallback."""
    ib = ibi.IB()
    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 151
    order = Order(orderId=9051, permId=51, clientId=169)
    ib.wrapper.requests.openOrders.open(SingletonKey("openOrders"))
    ib.wrapper.openOrder(9051, contract, order, OrderState(status="Submitted"))
    ib.wrapper.openOrderEnd()
    live = ib.wrapper.permId2Trade[51]

    ib.wrapper.requests.completedOrders.open(SingletonKey("completedOrders"))
    ib.wrapper.completedOrder(
        contract, order, OrderState(status="", completedStatus="Filled Size: 10")
    )
    ib.wrapper.completedOrdersEnd()

    assert live.orderStatus.status == OrderStatus.Filled
    assert live not in ib.openTrades()


def test_an_expired_order_stays_cancelled_after_the_completed_replay(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An order whose live status is already Cancelled keeps Cancelled
    when reqCompletedOrders replays it as "Expired (N)"; it is not
    rewritten to the Inactive fallback."""
    ib = ibi.IB()
    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 173
    order = Order(orderId=9073, permId=73, clientId=169, tif="GTD")
    ib.wrapper.requests.openOrders.open(SingletonKey("openOrders"))
    ib.wrapper.openOrder(9073, contract, order, OrderState(status="Submitted"))
    ib.wrapper.openOrderEnd()
    live = ib.wrapper.permId2Trade[73]
    ib.wrapper.orderStatus(9073, "Cancelled", None, None, None, 73, 0, None, 169, "")
    assert live.orderStatus.status == OrderStatus.Cancelled

    ib.wrapper.requests.completedOrders.open(SingletonKey("completedOrders"))
    ib.wrapper.completedOrder(
        contract, order, OrderState(status="", completedStatus="Expired (5)")
    )
    ib.wrapper.completedOrdersEnd()

    assert live.orderStatus.status == OrderStatus.Cancelled
    assert "reported non-terminal status" not in caplog.text
