"""Stateful test of order handling against a simulated TWS.

Hypothesis places single orders and bracket orders, modifies and cancels
them, and cancels all orders at once. Another API client places orders
too, which this IB sees as the master client. The simulated TWS
acknowledges, fills, cancels and rejects orders, refuses modifications,
and repeats executions and statuses it has already sent. The socket drops
and reconnects. These steps run in any order. Fills are partial or full.
The commission report arrives before or after the execution.

After each step the test checks that every trade's status, fills, log and
events match the messages sent for it. At the end the server fills every
working order, and the test checks that no trade is still open.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

import ib_async as ibi
from ib_async import CommissionReport, Fill, OrderStatus, Trade
from ib_async.util import getLoop
from ib_async.wrapper import _REFUSED_CANCEL_CODES
from tests._property import machine
from tests._sim import CONTRACT, PlacedOrder, SimulatedTws

OTHER_CLIENT = 3


@dataclass(eq=False)
class Counts:
    """Number of times each trade event fired."""

    status: int = 0
    fill: int = 0
    commission: int = 0
    filled: int = 0
    cancelled: int = 0


@dataclass(eq=False)
class Tracked:
    """An order placed by the test, and its expected state."""

    trade: Trade
    placed: PlacedOrder
    quantity: Decimal
    counts: Counts
    epoch: int
    fills: list[Decimal] = field(default_factory=list)
    reports: int = 0  # commission reports delivered
    clientCancelled: bool = False
    # A modification of an acknowledged order that TWS has neither accepted
    # nor refused. The model keeps this itself, because the test checks the
    # wrapper's own view of the order against it.
    modifyUnanswered: bool = False
    # Modifications sent, acknowledged order or not, that TWS has not yet
    # refused as a duplicate id. A refusal can come after an acknowledgement.
    modificationsSent: int = 0
    # Placed by another API client; this IB, the master client, only sees it.
    otherClient: bool = False
    # The status TWS last reported. None before the first report, and None
    # again after the client sends a cancel.
    serverStatus: str | None = None
    ended: str = ""  # "filled", "cancelled", "rejected", "disconnected"

    @property
    def expectedStatus(self) -> str:
        if self.ended == "filled":
            return OrderStatus.Filled
        if self.ended in ("cancelled", "rejected"):
            return OrderStatus.Cancelled
        if self.ended == "disconnected":
            return OrderStatus.Disconnected
        if self.serverStatus is not None:
            return self.serverStatus
        if self.clientCancelled:
            return OrderStatus.PendingCancel
        return OrderStatus.PendingSubmit


class Counter(Protocol):
    """A handler for any of a trade's events."""

    def __call__(self, *_: Trade | Fill | CommissionReport) -> None: ...


def track(trade: Trade) -> Counts:
    counts = Counts()

    def bump(name: str) -> Counter:
        def on(*_: Trade | Fill | CommissionReport) -> None:
            setattr(counts, name, getattr(counts, name) + 1)

        return on

    trade.statusEvent += bump("status")
    trade.fillEvent += bump("fill")
    trade.commissionReportEvent += bump("commission")
    trade.filledEvent += bump("filled")
    trade.cancelledEvent += bump("cancelled")
    return counts


class OrderSimulation(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.loop = getLoop()
        self.tws = SimulatedTws(self.loop)
        self.tracked: list[Tracked] = []
        self.epoch = 0
        # The other client's order ids start where this client's do.
        self.lastOtherId = 999

    def newOtherId(self) -> int:
        self.lastOtherId += 1
        return self.lastOtherId

    @property
    def ib(self) -> ibi.IB[None]:
        return self.tws.ib

    def live(self) -> list[Tracked]:
        """Orders still working at the server on the current connection."""
        return [t for t in self.tracked if t.epoch == self.epoch and not t.ended]

    def ownLive(self) -> list[Tracked]:
        """Live orders this client placed, which it can modify or cancel."""
        return [t for t in self.live() if not t.otherClient]

    def pick(self, data: st.DataObject, candidates: list[Tracked]) -> Tracked:
        return candidates[data.draw(st.integers(0, len(candidates) - 1))]

    # -- client operations -----------------------------------------------

    @rule(limit=st.booleans(), quantity=st.integers(1, 6))
    def place(self, limit: bool, quantity: int) -> None:
        if not self.tws.connected:
            return
        order = (
            ibi.LimitOrder("BUY", quantity, 50.00)
            if limit
            else ibi.MarketOrder("BUY", quantity)
        )
        trade = self.ib.placeOrder(CONTRACT, order)
        self.tws.run()
        placed = self.tws.orders[trade.order.orderId]
        self.tracked.append(
            Tracked(trade, placed, Decimal(quantity), track(trade), self.epoch)
        )

    @rule(quantity=st.integers(1, 6))
    def place_bracket(self, quantity: int) -> None:
        """Place a bracket order. It has a limit entry, a take-profit limit
        and a stop-loss. The take-profit and stop-loss have the entry as
        parent. Only the stop-loss has transmit set, and placing it sends
        the whole bracket."""
        if not self.tws.connected:
            return
        parent, takeProfit, stopLoss = self.ib.bracketOrder(
            "BUY", quantity, 50.00, 55.00, 45.00
        )
        assert takeProfit.parentId == stopLoss.parentId == parent.orderId
        assert (parent.transmit, takeProfit.transmit, stopLoss.transmit) == (
            False,
            False,
            True,
        )
        for order in (parent, takeProfit, stopLoss):
            trade = self.ib.placeOrder(CONTRACT, order)
            self.tws.run()
            placed = self.tws.orders[trade.order.orderId]
            assert placed.order.parentId == order.parentId
            self.tracked.append(
                Tracked(trade, placed, Decimal(quantity), track(trade), self.epoch)
            )

    @rule(data=st.data(), price=st.integers(40, 60))
    def modify(self, data: st.DataObject, price: int) -> None:
        candidates = [t for t in self.ownLive() if t.trade.order.orderType == "LMT"]
        if not candidates or not self.tws.connected:
            return
        tracked = self.pick(data, candidates)
        tracked.trade.order.lmtPrice = Decimal(price)
        self.ib.placeOrder(CONTRACT, tracked.trade.order)
        self.tws.run()
        tracked.modifyUnanswered = tracked.placed.acknowledged
        tracked.modificationsSent += 1

    @rule(limit=st.booleans(), quantity=st.integers(1, 6))
    def other_client_places(self, limit: bool, quantity: int) -> None:
        """Another API client places an order, and TWS reports it to this IB,
        the master client. Its order ids overlap this client's."""
        if not self.tws.connected:
            return
        order = (
            ibi.LimitOrder("SELL", quantity, 50.00)
            if limit
            else ibi.MarketOrder("SELL", quantity)
        )
        placed = self.tws.otherClientOrder(OTHER_CLIENT, self.newOtherId(), order)
        self.tws.acknowledge(placed)
        trade = self.ib.wrapper.trades[(OTHER_CLIENT, placed.orderId)]
        assert trade.order.clientId == OTHER_CLIENT
        self.tracked.append(
            Tracked(
                trade,
                placed,
                Decimal(quantity),
                track(trade),
                self.epoch,
                otherClient=True,
                serverStatus=OrderStatus.Submitted,
            )
        )

    @rule(quantity=st.integers(2, 6), reportFirst=st.booleans())
    def other_client_fills_before_its_open_order(
        self, quantity: int, reportFirst: bool
    ) -> None:
        """Another client's order fills in part before this IB has its
        openOrder. The Trade the openOrder builds takes the fill in and
        fires its events once."""
        if not self.tws.connected:
            return
        order = ibi.LimitOrder("SELL", quantity, 50.00)
        placed = self.tws.otherClientOrder(OTHER_CLIENT, self.newOtherId(), order)
        execId = self.tws.fill(placed, Decimal(1), reportFirst=reportFirst)
        seen: list[tuple[str, str]] = []

        def onExec(trade: Trade, fill: Fill) -> None:
            seen.append(("execDetails", fill.execution.execId))

        def onReport(trade: Trade, fill: Fill, report: CommissionReport) -> None:
            seen.append(("commission", report.execId))

        self.ib.execDetailsEvent += onExec
        self.ib.commissionReportEvent += onReport
        self.tws.acknowledge(placed)
        self.ib.execDetailsEvent -= onExec
        self.ib.commissionReportEvent -= onReport
        assert seen == [("execDetails", execId), ("commission", execId)]
        trade = self.ib.wrapper.trades[(OTHER_CLIENT, placed.orderId)]
        counts = track(trade)
        counts.fill = counts.commission = 1  # fired above, before tracking
        self.tracked.append(
            Tracked(
                trade,
                placed,
                Decimal(quantity),
                counts,
                self.epoch,
                fills=[Decimal(1)],
                reports=1,
                otherClient=True,
                serverStatus=OrderStatus.Submitted,
            )
        )

    @rule(data=st.data())
    def cancel(self, data: st.DataObject) -> None:
        candidates = [t for t in self.ownLive() if not t.clientCancelled]
        if not candidates or not self.tws.connected:
            return
        tracked = self.pick(data, candidates)
        untransmitted = (
            tracked.serverStatus is None
            and not tracked.ended
            and not tracked.trade.order.transmit
        )
        self.ib.cancelOrder(tracked.trade.order)
        self.tws.run()
        if untransmitted:
            # The client cancels an untransmitted order immediately if TWS
            # has not acknowledged it yet. TWS then confirms the cancel.
            assert tracked.trade.orderStatus.status == OrderStatus.Cancelled
            self.tws.cancelOrder(tracked.placed)
            tracked.ended = "cancelled"
            return
        tracked.clientCancelled = True
        tracked.serverStatus = None  # the cancel is now the latest change

    # -- server messages -------------------------------------------------

    @rule(data=st.data())
    def tws_acknowledges(self, data: st.DataObject) -> None:
        candidates = self.live()
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        self.tws.acknowledge(tracked.placed)
        tracked.serverStatus = OrderStatus.Submitted
        tracked.modifyUnanswered = False

    @rule(data=st.data(), portion=st.floats(0, 1), reportFirst=st.booleans())
    def tws_fills(self, data: st.DataObject, portion: float, reportFirst: bool) -> None:
        candidates = self.live()
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        remaining = tracked.quantity - sum(tracked.fills, Decimal(0))
        shares = max(Decimal(1), Decimal(int(portion * int(remaining))))
        shares = min(shares, remaining)
        self.tws.fill(tracked.placed, shares, reportFirst=reportFirst)
        tracked.fills.append(shares)
        tracked.reports += 1
        if sum(tracked.fills, Decimal(0)) >= tracked.quantity:
            tracked.ended = "filled"
        else:
            tracked.serverStatus = OrderStatus.Submitted

    @rule(data=st.data())
    def tws_cancels(self, data: st.DataObject) -> None:
        candidates = self.live()
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        self.tws.cancelOrder(tracked.placed)
        tracked.ended = "cancelled"

    @rule(data=st.data())
    def tws_rejects(self, data: st.DataObject) -> None:
        # TWS rejects an order before it reports any status for it.
        candidates = [t for t in self.live() if not t.placed.lastStatus]
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        self.tws.rejectOrder(tracked.placed)
        tracked.ended = "rejected"

    @rule(data=st.data(), code=st.sampled_from(sorted(_REFUSED_CANCEL_CODES)))
    def tws_refuses_cancel(self, data: st.DataObject, code: int) -> None:
        """TWS refuses a cancel this client sent. The order is unchanged,
        working or already ended, and no status follows, so the model does
        not change."""
        candidates = [
            t
            for t in self.tracked
            if t.clientCancelled and t.epoch == self.epoch and not t.otherClient
        ]
        if not candidates or not self.tws.connected:
            return
        tracked = self.pick(data, candidates)
        self.tws.refuseCancel(tracked.placed, code)

    @rule(data=st.data(), code=st.sampled_from([201, 439, 440]))
    def tws_refuses_modification(self, data: st.DataObject, code: int) -> None:
        """TWS refuses an unanswered modification of an acknowledged order.
        The order keeps working and no status follows."""
        candidates = [t for t in self.live() if t.modifyUnanswered]
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        self.tws.refuseModification(tracked.placed, code)
        tracked.serverStatus = OrderStatus.ValidationError

    @rule(data=st.data())
    def tws_refuses_a_duplicate_id(self, data: st.DataObject) -> None:
        """TWS refuses a modification with 103, before or after it has
        acknowledged the order. The order keeps working and no status
        follows."""
        candidates = [t for t in self.live() if t.modificationsSent]
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        self.tws.refuseModification(tracked.placed, 103)
        tracked.modificationsSent -= 1
        tracked.serverStatus = OrderStatus.ValidationError

    @rule(data=st.data())
    def tws_repeats_fill(self, data: st.DataObject) -> None:
        """TWS sends an execution and its commission report again. The
        trade gets no new fill and fires no events."""
        candidates = [
            t for t in self.tracked if t.trade.fills and t.epoch == self.epoch
        ]
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        fill = tracked.trade.fills[
            data.draw(st.integers(0, len(tracked.trade.fills) - 1))
        ]
        self.tws.repeatFill(fill.execution.execId)

    @rule(data=st.data())
    def tws_repeats_status(self, data: st.DataObject) -> None:
        """TWS sends the last order status again. A repeated Submitted after
        a client cancel is the latest word from TWS, as an acknowledgement
        is. Otherwise the trade does not change."""
        candidates = [
            t for t in self.tracked if t.placed.lastStatus and t.epoch == self.epoch
        ]
        if not candidates:
            return
        tracked = self.pick(data, candidates)
        self.tws.repeatStatus(tracked.placed)
        if not tracked.ended and tracked.placed.lastStatus == OrderStatus.Submitted:
            tracked.serverStatus = OrderStatus.Submitted

    @rule()
    def global_cancel(self) -> None:
        """The client calls reqGlobalCancel, and TWS cancels every working
        order."""
        if not self.tws.connected:
            return
        self.ib.reqGlobalCancel()
        self.tws.run()
        cancelled = self.tws.globalCancel()
        for tracked in self.live():
            assert tracked.placed in cancelled
            tracked.ended = "cancelled"

    @rule()
    def disconnect(self) -> None:
        if not self.tws.connected:
            return
        self.tws.disconnect()
        for tracked in self.tracked:
            if not tracked.ended:
                tracked.ended = "disconnected"
        self.epoch += 1

    @rule()
    def reconnect(self) -> None:
        self.tws.reconnect()

    # -- invariants ------------------------------------------------------

    @invariant()
    def each_end_is_counted_once(self) -> None:
        self.tws.assertEachEndCountedOnce()

    @invariant()
    def trades_in_expected_state(self) -> None:
        for t in self.tracked:
            trade = t.trade
            assert trade.orderStatus.status == t.expectedStatus, (
                t.expectedStatus,
                trade,
            )
            assert trade.isDone() == (t.ended in ("filled", "cancelled", "rejected"))
            assert trade.isUncertain() == (t.ended == "disconnected")
            # A pending cancel is active: an execution can still arrive.
            assert trade.isActive() == (not trade.isDone() and not trade.isUncertain())
            assert trade.log, trade
            assert trade.log[-1].status == trade.orderStatus.status, trade.log[-1]

    @invariant()
    def fills_match_and_are_delivered_once(self) -> None:
        for t in self.tracked:
            trade = t.trade
            delivered = sum(t.fills, Decimal(0))
            assert trade.filled() == delivered, trade
            assert trade.remaining() == t.quantity - delivered, trade
            assert len(trade.fills) == len(t.fills), trade
            execIds = [f.execution.execId for f in trade.fills]
            assert len(set(execIds)) == len(execIds)
            # Every fill has its commission report, whichever arrived first.
            for f in trade.fills:
                assert f.commissionReport.execId == f.execution.execId, f
                assert f.commissionReport.commissionAndFees == Decimal(1), f
            assert t.counts.fill == len(t.fills), t.counts
            assert t.counts.commission == t.reports, t.counts
            assert t.counts.filled <= 1 and t.counts.cancelled <= 1, t.counts
            assert (t.counts.filled == 1) == (t.ended == "filled"), t.counts

    @invariant()
    def ib_views_match_trades(self) -> None:
        current = [t for t in self.tracked if t.epoch == self.epoch]
        assert set(map(id, self.ib.trades())) == {id(t.trade) for t in current}
        assert set(map(id, self.ib.openTrades())) == {
            id(t.trade) for t in current if not t.trade.isDone()
        }
        execIds = {f.execution.execId for t in current for f in t.trade.fills}
        assert {f.execution.execId for f in self.ib.fills()} == execIds

    def teardown(self) -> None:
        """Fill every working order and check that no trade is left open."""
        for t in self.live():
            if not t.placed.acknowledged:
                self.tws_acknowledges_one(t)
            remaining = t.quantity - sum(t.fills, Decimal(0))
            if remaining > 0:
                self.tws.fill(t.placed, remaining)
                t.fills.append(remaining)
                t.reports += 1
            t.ended = "filled"
        self.trades_in_expected_state()
        self.fills_match_and_are_delivered_once()
        self.ib_views_match_trades()
        assert all([t.trade.isDone() or t.trade.isUncertain() for t in self.tracked])
        assert self.ib.openTrades() == []

    def tws_acknowledges_one(self, tracked: Tracked) -> None:
        self.tws.acknowledge(tracked.placed)
        tracked.serverStatus = OrderStatus.Submitted


TestOrderSimulation = OrderSimulation.TestCase
TestOrderSimulation.settings = machine()


def test_fill_before_open_order_gets_commission_event() -> None:
    """A fill can arrive before the order's openOrder.

    The fill finds the trade by its order ids, and its commission report
    must find the trade the same way."""
    tws = SimulatedTws(getLoop())
    trade = tws.ib.placeOrder(CONTRACT, ibi.MarketOrder("BUY", 1))
    counts = track(trade)
    tws.fill(tws.orders[trade.order.orderId], Decimal(1))
    assert (counts.fill, counts.commission, counts.filled) == (1, 1, 1)
    assert trade.fills[0].commissionReport.commissionAndFees == Decimal(1)
