"""Stateful test of market data subscriptions against a simulated TWS.

Hypothesis subscribes to streaming market data, snapshots, each
tick-by-tick type and market depth, then cancels and resubscribes. The
contracts share identities as real ones do: a continuous future and its
front month share a conId, two spreads share IBKR's combo conId, and one
stock is unqualified. Meanwhile the simulated TWS sends ticks for live and
cancelled reqIds, ends snapshots, resets depth books, refuses streams,
loses every stream (notice 1101, after which the client resubscribes to
each) and drops the socket.

After each step the test checks that:

- the subscription registry holds exactly the live streams;
- the live streams on a contract share one pooled Ticker, which ends
  (leaves the pool, its updateEvent done) with the last of them, and the
  next stream starts a new, empty one;
- a live Ticker holds no field that only an ended stream filled;
- a tick updates its ticker only while its stream is live;
- each stream is cancelled with IBKR at most once, and a snapshot never.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

import ib_async as ibi
from ib_async.depth import DepthOperation
from ib_async.ticker import Ticker
from ib_async.util import getLoop
from tests._property import machine
from tests._sim import Ask, SimulatedTws

STOCK_A = ibi.Stock("A", "SMART", "USD", conId=10)
STOCK_B = ibi.Stock("B", "SMART", "USD", conId=11)
FRONT = ibi.Future("ES", "202612", "CME", conId=20)
CONTINUOUS = ibi.Contract(
    secType="CONTFUT", symbol="ES", exchange="CME", currency="USD", conId=20
)
COMBO_CON_ID = 28812380  # IBKR's conId for many different spreads
SPREAD_AB = ibi.Bag(
    symbol="A",
    exchange="SMART",
    currency="USD",
    conId=COMBO_CON_ID,
    comboLegs=[
        ibi.ComboLeg(conId=10, ratio=1, action="BUY", exchange="SMART"),
        ibi.ComboLeg(conId=11, ratio=1, action="SELL", exchange="SMART"),
    ],
)
SPREAD_AES = ibi.Bag(
    symbol="A",
    exchange="SMART",
    currency="USD",
    conId=COMBO_CON_ID,
    comboLegs=[
        ibi.ComboLeg(conId=10, ratio=1, action="BUY", exchange="SMART"),
        ibi.ComboLeg(conId=20, ratio=1, action="SELL", exchange="CME"),
    ],
)
UNQUALIFIED = ibi.Stock("U", "SMART", "USD")
CONTRACTS = [STOCK_A, STOCK_B, FRONT, CONTINUOUS, SPREAD_AB, SPREAD_AES, UNQUALIFIED]

SNAPSHOT = "snapshot"
TICK_BY_TICK = ("Last", "AllLast", "BidAsk", "MidPoint")
KINDS = ["mktData", SNAPSHOT, *TICK_BY_TICK, "mktDepth"]


def identity(contract: ibi.Contract) -> int | None:
    """The registry's index key for a contract: its hash, or None."""
    return hash(contract) if contract.isHashable() else None


@dataclass(eq=False)
class Stream:
    """A subscription made by the test, and its expected state."""

    kind: str  # "mktData", "snapshot", a tick-by-tick type or "mktDepth"
    contract: ibi.Contract
    ask: Ask
    ticker: Ticker[None]
    epoch: int
    live: bool = True

    @property
    def indexKind(self) -> str:
        return "mktData" if self.kind == SNAPSHOT else self.kind


class MarketDataSimulation(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.loop = getLoop()
        self.tws = SimulatedTws(self.loop)
        self.streams: list[Stream] = []
        # The live pooled ticker for each contract identity: one while a
        # stream feeds it.
        self.pool: dict[int, Ticker[None]] = {}
        # Every pooled ticker ever handed out, so a new one is never an
        # ended one.
        self.everPooled: list[Ticker[None]] = []
        self.epoch = 0

    @property
    def ib(self) -> ibi.IB[None]:
        return self.tws.ib

    def liveStreams(self) -> list[Stream]:
        return [s for s in self.streams if s.live]

    def indexed(self, contract: ibi.Contract, kind: str) -> Stream | None:
        """The live indexed stream for ``contract`` and ``kind``, or None.

        This is the stream the registry should find by contract."""
        key = identity(contract)
        if key is None:
            return None
        for s in self.liveStreams():
            if (
                s.kind != SNAPSHOT
                and s.indexKind == kind
                and identity(s.contract) == key
            ):
                return s
        return None

    def pick(self, data: st.DataObject, candidates: list[Stream]) -> Stream:
        return candidates[data.draw(st.integers(0, len(candidates) - 1))]

    def feeding(self, key: int) -> list[Stream]:
        """The live streams that feed the pooled ticker of ``key``."""
        return [
            s
            for s in self.liveStreams()
            if s.kind != SNAPSHOT and identity(s.contract) == key
        ]

    def end(self, stream: Stream) -> None:
        """``stream`` ended. The last stream on a pooled ticker ends it."""
        stream.live = False
        if stream.kind == SNAPSHOT:
            return
        key = identity(stream.contract)
        assert key is not None
        if not self.feeding(key):
            del self.pool[key]

    # -- client operations -----------------------------------------------

    @rule(kind=st.sampled_from(KINDS), which=st.integers(0, len(CONTRACTS) - 1))
    def subscribe(self, kind: str, which: int) -> None:
        contract = CONTRACTS[which]
        if not self.tws.connected:
            return
        indexKind = "mktData" if kind == SNAPSHOT else kind
        joined = self.indexed(contract, indexKind)
        if kind != SNAPSHOT and identity(contract) is None:
            # A stream needs a qualified contract. Its ticker is pooled by
            # the contract's hash, and an unqualified contract has none.
            with pytest.raises(ValueError, match="can't be hashed"):
                self._subscribe(kind, contract)
            return
        before = len(self.tws.asks)
        ticker = self._subscribe(kind, contract)
        self.tws.run()
        if joined is not None:
            # The open stream is reused: no second request, same ticker.
            assert len(self.tws.asks) == before
            assert ticker is joined.ticker
            return
        assert len(self.tws.asks) == before + 1
        ask = self.tws.asks[-1]
        if kind == SNAPSHOT:
            assert ticker not in self.pool.values()
        else:
            key = identity(contract)
            assert key is not None
            if key in self.pool:
                # Another live stream feeds the contract's ticker.
                assert ticker is self.pool[key]
            else:
                # A new, empty ticker: never one that ended.
                assert ticker not in self.everPooled  # Tickers compare by identity
                assert not ticker.updateEvent.done()
                assert ticker.isUnset(ticker.last) and ticker.isUnset(ticker.bid)
                assert not ticker.dom
                self.pool[key] = ticker
                self.everPooled.append(ticker)
        self.streams.append(Stream(kind, contract, ask, ticker, self.epoch))

    def _subscribe(self, kind: str, contract: ibi.Contract) -> Ticker[None]:
        if kind == "mktData":
            return self.ib.reqMktData(contract)
        if kind == SNAPSHOT:
            return self.ib.reqMktData(contract, snapshot=True)
        if kind == "mktDepth":
            return self.ib.reqMktDepth(contract)
        return self.ib.reqTickByTickData(contract, kind)

    @rule(
        kind=st.sampled_from(["mktData", *TICK_BY_TICK, "mktDepth"]),
        which=st.integers(0, len(CONTRACTS) - 1),
    )
    def cancel(self, kind: str, which: int) -> None:
        contract = CONTRACTS[which]
        if not self.tws.connected:
            return
        stream = self.indexed(contract, kind)
        before = len(self.tws.cancels)
        if kind == "mktData":
            found = self.ib.cancelMktData(contract)
        elif kind == "mktDepth":
            self.ib.cancelMktDepth(contract)
            found = stream is not None
        else:
            found = self.ib.cancelTickByTickData(contract, kind)
        self.tws.run()
        assert found == (stream is not None), (kind, contract)
        assert len(self.tws.cancels) == before + (1 if found else 0)
        if stream is not None:
            self.end(stream)

    # -- server messages -------------------------------------------------

    @rule(data=st.data(), price=st.floats(1, 100).map(lambda p: round(p, 2)))
    def send_tick(self, data: st.DataObject, price: float) -> None:
        """Send a tick for a stream.

        A tick for a live stream updates its ticker. A tick for a cancelled
        reqId is dropped; TWS sends a few of these after a cancel."""
        if not self.streams:
            return
        stream = self.pick(data, self.streams)
        assert isinstance(stream, Stream)
        ticker = stream.ticker
        before = (ticker.last, ticker.bid, ticker.ask, len(ticker.tickByTicks))
        depthBefore = len(ticker.domTicks)
        if stream.indexKind == "mktData":
            self.tws.lastTick(stream.ask, price)
            expected: tuple[float | None, float | None, float | None, int] = (
                price,
                before[1],
                before[2],
                before[3],
            )
        elif stream.kind in TICK_BY_TICK:
            self.tws.tickByTick(stream.ask, stream.kind, price)
            expected = (
                price if stream.kind in ("Last", "AllLast") else before[0],
                price if stream.kind == "BidAsk" else before[1],
                price + 1 if stream.kind == "BidAsk" else before[2],
                before[3] + 1,
            )
        else:
            self.tws.depth(stream.ask, 0, DepthOperation.INSERT, 1, price)
            expected = before
        after = (ticker.last, ticker.bid, ticker.ask, len(ticker.tickByTicks))
        if stream.live and stream.epoch == self.epoch:
            assert after == expected, stream.kind
            if stream.kind == "mktDepth":
                assert ticker.dom.bids[0].price == price
                assert len(ticker.domTicks) == depthBefore + 1
        else:
            assert after == before and len(ticker.domTicks) == depthBefore

    @rule(data=st.data())
    def end_snapshot(self, data: st.DataObject) -> None:
        candidates = [s for s in self.liveStreams() if s.kind == SNAPSHOT]
        if not candidates:
            return
        stream = self.pick(data, candidates)
        assert isinstance(stream, Stream)
        before = len(self.tws.cancels)
        self.tws.snapshotEnd(stream.ask)
        self.end(stream)
        assert len(self.tws.cancels) == before  # a snapshot is never cancelled

    @rule(data=st.data())
    def reset_depth_book(self, data: st.DataObject) -> None:
        candidates = [s for s in self.liveStreams() if s.kind == "mktDepth"]
        if not candidates:
            return
        stream = self.pick(data, candidates)
        assert isinstance(stream, Stream)
        levels = len(stream.ticker.dom.bids) + len(stream.ticker.dom.asks)
        ticksBefore = len(stream.ticker.domTicks)
        self.tws.depthReset(stream.ask)
        assert not stream.ticker.dom
        assert len(stream.ticker.domTicks) == ticksBefore + levels

    @rule(data=st.data())
    def refuse_stream(self, data: st.DataObject) -> None:
        """Send error 354 (not subscribed) for a stream.

        IBKR serves nothing after it, so the subscription ends without a
        cancel, a snapshot's and a stream's alike. The next request for the
        contract is sent, not deduplicated onto the refused one."""
        candidates = self.liveStreams()
        if not candidates:
            return
        stream = self.pick(data, candidates)
        assert isinstance(stream, Stream)
        before = len(self.tws.cancels)
        self.tws.refuseStream(stream.ask)
        self.end(stream)
        assert len(self.tws.cancels) == before

    @rule()
    def data_lost(self) -> None:
        """TWS loses its link to IBKR and gets it back without the streams
        (notice 1101). The client resubscribes to each live stream under a
        new reqId, in registry order, after cancelling the old one (never a
        snapshot's); each keeps its Ticker, and a depth book starts over."""
        if not self.tws.connected:
            return
        order = [sub.reqId for sub in self.tws.wrapper.subscriptions]
        before = len(self.tws.asks)
        self.tws.dataLost()
        resent = self.tws.asks[before:]
        assert len(resent) == len(order) == len(self.liveStreams())
        for stream in self.liveStreams():
            assert stream.ask.reqId is not None
            again = resent[order.index(stream.ask.reqId)]
            assert again.kind == stream.ask.kind
            assert again.args[1:] == stream.ask.args[1:]
            assert again.reqId is not None
            assert stream.ask.cancelled == (stream.kind != SNAPSHOT)
            assert self.tws.wrapper.subscriptions.get_ticker(again.reqId) is (
                stream.ticker
            )
            if stream.kind == "mktDepth":
                assert not stream.ticker.dom
            stream.ask = again

    @rule()
    def disconnect(self) -> None:
        if not self.tws.connected:
            return
        self.tws.disconnect()
        for stream in self.streams:
            stream.live = False
        self.pool.clear()
        self.epoch += 1

    @rule()
    def reconnect(self) -> None:
        self.tws.reconnect()

    # -- invariants ------------------------------------------------------

    @invariant()
    def each_end_is_counted_once(self) -> None:
        self.tws.assertEachEndCountedOnce()

    @invariant()
    def registry_holds_live_streams(self) -> None:
        registry = self.tws.wrapper.subscriptions
        assert {sub.reqId for sub in registry} == {
            s.ask.reqId for s in self.liveStreams()
        }
        for s in self.liveStreams():
            assert s.ask.reqId is not None
            assert registry.get_ticker(s.ask.reqId) is s.ticker
        for contract in CONTRACTS:
            for kind in ("mktData", *TICK_BY_TICK, "mktDepth"):
                found = registry.find_market_data_for_contract(contract, kind)
                expected = self.indexed(contract, kind)
                assert (found is None) == (expected is None), (contract, kind)
                if found is not None and expected is not None:
                    assert found.reqId == expected.ask.reqId

    @invariant()
    def the_pool_holds_the_live_tickers(self) -> None:
        for contract in CONTRACTS:
            key = identity(contract)
            if key is not None:
                assert self.ib.ticker(contract) is self.pool.get(key), contract
        assert set(map(id, self.ib.tickers())) == set(map(id, self.pool.values()))
        for key in self.pool:
            assert self.feeding(key), key
        for s in self.streams:
            if s.kind == SNAPSHOT:
                assert s.ticker not in self.ib.tickers()

    @invariant()
    def a_live_ticker_holds_only_live_streams_fields(self) -> None:
        """A field only an ended stream filled is cleared: the last trade
        without market data or a Last/AllLast stream, the quote without
        market data or a BidAsk stream, the book without depth."""
        for key, ticker in self.pool.items():
            kinds = {s.kind for s in self.feeding(key)}
            if not kinds & {"mktData", "Last", "AllLast"}:
                assert ticker.isUnset(ticker.last), kinds
            if not kinds & {"mktData", "BidAsk"}:
                assert ticker.isUnset(ticker.bid), kinds
                assert ticker.isUnset(ticker.ask), kinds
            if "mktDepth" not in kinds:
                assert not ticker.dom, kinds

    @invariant()
    def streams_cancelled_at_most_once_snapshots_never(self) -> None:
        cancels = self.tws.cancels
        assert len(cancels) == len(set(cancels)), cancels
        snapshotReqIds = {s.ask.reqId for s in self.streams if s.kind == SNAPSHOT}
        assert not snapshotReqIds & {reqId for _, reqId in cancels}

    @invariant()
    def ended_tickers_are_done(self) -> None:
        """Tickers are set done when their data stops.

        A snapshot has its own Ticker. Its updateEvent is done once the
        snapshot ends or the socket drops. A pooled Ticker's updateEvent is
        done once its last stream ends, as when the socket drops."""
        for s in self.streams:
            if s.kind == SNAPSHOT:
                assert s.ticker.updateEvent.done() == (not s.live), s.kind
            else:
                pooled = s.ticker in self.pool.values()
                assert s.ticker.updateEvent.done() == (not pooled), s.kind

    def teardown(self) -> None:
        """Cancel every stream, end every snapshot, and check that the
        registry is empty."""
        for s in self.liveStreams():
            if s.kind == SNAPSHOT:
                self.tws.snapshotEnd(s.ask)
            elif s.kind == "mktData":
                assert self.ib.cancelMktData(s.contract)
            elif s.kind == "mktDepth":
                self.ib.cancelMktDepth(s.contract)
            else:
                assert self.ib.cancelTickByTickData(s.contract, s.kind)
            s.live = False
        self.tws.run()
        self.registry_holds_live_streams()
        self.streams_cancelled_at_most_once_snapshots_never()
        assert len(self.tws.wrapper.subscriptions) == 0


TestMarketDataSimulation = MarketDataSimulation.TestCase
TestMarketDataSimulation.settings = machine()
