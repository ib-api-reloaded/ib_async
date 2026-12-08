"""Notice 1101 ("restored - data lost"): the client resubscribes.

IBKR says market and account data subscriptions must be requested again
after notice 1101
(https://interactivebrokers.github.io/tws-api/message_codes.html). The
client always resubscribes to the account updates and positions the
session keeps up. With ``IB(resubscribeOnDataLoss=True)``, the default, it
also resubscribes to every live subscription, under a new reqId after a
cancel of the old one, and re-requests the news bulletins and market data
type the application set: each Ticker, bar list and PnL goes on updating.
Requests in flight are not re-requested. Notice 1102 ("data maintained")
requests nothing.
"""

from __future__ import annotations

import ib_async as ibi
from ib_async.util import getLoop
from tests._sim import Ask, SimulatedTws

STOCK = ibi.Stock("SPY", "SMART", "USD", conId=756733)
SCAN = ibi.ScannerSubscription(
    instrument="STK", locationCode="STK.US", scanCode="TOP_PERC_GAIN"
)
# The requests of the subscriptions _subscribeEverything makes.
STREAMS = {
    "reqMktData",
    "reqTickByTickData",
    "reqMktDepth",
    "reqRealTimeBars",
    "reqScannerSubscription",
    "reqPnL",
    "reqPnLSingle",
    "reqAccountSummary",
}


def _tws(resubscribe: bool = True) -> SimulatedTws[None]:
    tws = SimulatedTws(getLoop())
    tws.ib.resubscribeOnDataLoss = resubscribe
    return tws


def _subscribeEverything(tws: SimulatedTws[None]) -> None:
    ib = tws.ib
    ib.reqMktData(STOCK, "233", mktDataOptions=[ibi.TagValue("a", "b")])
    ib.reqTickByTickData(STOCK, "Last", 10, True)
    ib.reqMktDepth(STOCK, 10, True)
    ib.reqRealTimeBars(STOCK, 5, "TRADES", True)
    ib.reqScannerSubscription(SCAN)
    ib.reqPnL("DU1")
    ib.reqPnLSingle("DU1", "", 756733)
    tws.start(ib.reqAccountSummaryAsync())
    tws.run()


def _open(tws: SimulatedTws[None]) -> dict[str, Ask]:
    """The open stream requests, by kind (one each)."""
    asks = [a for a in tws.openAsks() if a.kind in STREAMS]
    found = {a.kind: a for a in asks}
    assert len(found) == len(asks)
    return found


def _kindsSentSince(tws: SimulatedTws[None], count: int) -> list[str]:
    return [a.kind for a in tws.asks[count:]]


def test_each_subscription_is_resubscribed_under_a_new_reqId() -> None:
    tws = _tws()
    _subscribeEverything(tws)
    first = _open(tws)

    tws.dataLost()

    resubscribed = _open(tws)
    assert set(resubscribed) == set(first) == STREAMS
    for kind in STREAMS:
        old, new = first[kind], resubscribed[kind]
        assert new.reqId != old.reqId, kind
        # The same request, but for the reqId.
        assert new.args[1:] == old.args[1:], kind
        # The old reqId was cancelled first, in case IBKR still served it.
        assert old.cancelled, kind
    assert set(tws.ib.streams()) == {a.reqId for a in resubscribed.values()}
    counters = tws.ib.runtimeState().counters
    assert counters.subscriptionsResubscribed == len(STREAMS)
    tws.assertEachEndCountedOnce()


def test_tickers_bars_and_pnl_go_on_updating() -> None:
    tws = _tws()
    ib = tws.ib
    ticker = ib.reqMktData(STOCK)
    bars = ib.reqRealTimeBars(STOCK, 5, "TRADES", True)
    pnl = ib.reqPnL("DU1")
    tws.run()

    tws.dataLost()
    [marketData] = tws.openAsks("reqMktData")
    [realTimeBars] = tws.openAsks("reqRealTimeBars")
    [pnlAsk] = tws.openAsks("reqPnL")
    tws.lastTick(marketData, 101.0)
    tws.realTimeBar(realTimeBars, 5.0)
    tws.pnlUpdate(pnlAsk, 7.0)
    tws.run()

    assert ib.ticker(STOCK) is ticker
    assert ticker.last == 101.0
    assert len(bars) == 1
    assert pnl.dailyPnL == 7.0


def test_a_ticker_keeps_its_values_until_ibkr_sends_new_ones() -> None:
    tws = _tws()
    ticker = tws.ib.reqMktData(STOCK)
    [ask] = tws.openAsks("reqMktData")
    tws.lastTick(ask, 100.0)
    tws.run()

    tws.dataLost()

    assert ticker.last == 100.0


def test_resubscribed_bars_and_scans_cancel_under_their_new_reqId() -> None:
    tws = _tws()
    ib = tws.ib
    bars = ib.reqRealTimeBars(STOCK, 5, "TRADES", True)
    scan = ib.reqScannerSubscription(SCAN)
    tws.run()
    tws.dataLost()
    [barsAsk] = tws.openAsks("reqRealTimeBars")
    [scanAsk] = tws.openAsks("reqScannerSubscription")
    assert (bars.reqId, scan.reqId) == (barsAsk.reqId, scanAsk.reqId)

    ib.cancelRealTimeBars(bars)
    ib.cancelScannerSubscription(scan)

    assert ("cancelRealTimeBars", barsAsk.reqId) in tws.cancels
    assert ("cancelScannerSubscription", scanAsk.reqId) in tws.cancels
    assert ib.streams() == {}


def test_the_depth_book_starts_over() -> None:
    """IBKR answers the resubscription with the whole book, as inserts."""
    tws = _tws()
    ticker = tws.ib.reqMktDepth(STOCK)
    [ask] = tws.openAsks("reqMktDepth")
    tws.depth(ask, 0, 0, 1, 100.0)
    tws.run()
    assert [level.price for level in ticker.domBids] == [100.0]

    tws.dataLost()
    assert list(ticker.domBids) == []
    [resubscribed] = tws.openAsks("reqMktDepth")
    tws.depth(resubscribed, 0, 0, 1, 99.0)
    tws.run()

    assert [level.price for level in ticker.domBids] == [99.0]


def test_kept_up_to_date_bars_are_refilled_not_appended() -> None:
    tws = _tws()
    request = tws.start(
        tws.ib.reqHistoricalDataAsync(
            STOCK, "", "1 D", "1 min", "TRADES", True, keepUpToDate=True
        )
    )
    [ask] = tws.openAsks("reqHistoricalData")
    tws.answer(ask, rows=3)
    bars = request.result()
    assert len(bars) == 3
    updates: list[bool] = []
    bars.updateEvent += lambda _, hasNewBar: updates.append(hasNewBar)

    tws.dataLost()
    assert len(bars) == 0
    [resubscribed] = [
        a for a in tws.asks if a.kind == "reqHistoricalData" and a.reqId != ask.reqId
    ]
    assert bars.reqId == resubscribed.reqId
    tws.answer(resubscribed, rows=2)
    tws.run()

    assert len(bars) == 2
    assert updates == [True]


def test_a_snapshot_in_flight_is_answered_under_its_new_reqId() -> None:
    tws = _tws()
    request = tws.start(tws.ib.reqTickersAsync(STOCK))
    [ask] = tws.openAsks("reqMktData")

    tws.dataLost()
    [resubscribed] = tws.openAsks("reqMktData")
    assert resubscribed.reqId != ask.reqId
    assert resubscribed.args[1:] == ask.args[1:]
    tws.lastTick(resubscribed, 50.0)
    tws.snapshotEnd(resubscribed)
    tws.run()

    [ticker] = request.result()
    assert ticker.last == 50.0


def test_session_requests_are_requested_again() -> None:
    tws = _tws()
    ib = tws.ib
    tws.start(ib.reqAccountUpdatesAsync("DU1"))
    tws.start(ib.reqPositionsAsync())
    ib.reqMarketDataType(3)
    ib.reqNewsBulletins(True)
    tws.run()
    count = len(tws.asks)

    tws.dataLost()

    resent = tws.asks[count:]
    assert sorted([(a.kind, a.args) for a in resent]) == [
        ("reqAccountUpdates", (True, "DU1")),
        ("reqMarketDataType", (3,)),
        ("reqNewsBulletins", (True,)),
        ("reqPositions", ()),
    ]


def test_the_market_data_type_is_requested_before_the_streams() -> None:
    tws = _tws()
    ib = tws.ib
    ib.reqMarketDataType(3)
    ib.reqMktData(STOCK)
    tws.run()
    count = len(tws.asks)

    tws.dataLost()

    assert _kindsSentSince(tws, count) == ["reqMarketDataType", "reqMktData"]


def test_cancelled_news_bulletins_are_not_requested_again() -> None:
    tws = _tws()
    ib = tws.ib
    ib.reqNewsBulletins(False)
    assert ib.runtimeState().subscriptions.newsBulletins == 1
    ib.cancelNewsBulletins()
    assert ib.runtimeState().subscriptions.newsBulletins == 0
    count = len(tws.asks)

    tws.dataLost()

    assert _kindsSentSince(tws, count) == []


def test_without_resubscribe_only_the_framework_resubscribes() -> None:
    """The client always resubscribes to the account updates and positions
    connect keeps up; what the application started stays as IBKR left it."""
    tws = _tws(resubscribe=False)
    ib = tws.ib
    tws.start(ib.reqAccountUpdatesAsync("DU1"))
    tws.start(ib.reqPositionsAsync())
    ib.reqMarketDataType(3)
    ib.reqNewsBulletins(True)
    ib.reqMktData(STOCK)
    tws.run()
    [marketData] = tws.openAsks("reqMktData")
    count = len(tws.asks)

    tws.dataLost()

    assert sorted(_kindsSentSince(tws, count)) == ["reqAccountUpdates", "reqPositions"]
    assert list(ib.streams()) == [marketData.reqId]
    assert tws.cancels == []
    assert ib.runtimeState().counters.subscriptionsResubscribed == 0


def test_requests_in_flight_are_not_requested_again() -> None:
    """The client cannot know whether IBKR received them."""
    tws = _tws()
    tws.start(tws.ib.reqContractDetailsAsync(STOCK))
    count = len(tws.asks)

    tws.dataLost()

    assert _kindsSentSince(tws, count) == []


def test_1102_sends_nothing() -> None:
    tws = _tws()
    _subscribeEverything(tws)
    tws.start(tws.ib.reqAccountUpdatesAsync("DU1"))
    tws.run()
    count = len(tws.asks)

    tws.dataMaintained()

    assert len(tws.asks) == count
    assert tws.cancels == []
