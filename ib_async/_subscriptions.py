"""Internal subscription registry.

A :class:`Subscription` is a long-lived live data flow from IB whose
lifecycle is independent of any single one-shot request: market data,
tick-by-tick, market depth, real-time bars, historical bars with
``keepUpToDate``, scanner subscriptions, PnL streams and the account
summary.

Each concrete type is self-managing — it knows its own ``reqId``,
contract, accumulator object, and how to send its request and its
cancel — and the :class:`SubscriptionRegistry` owns the per-shape
indexes used for hot-path tick dispatch and idempotent close. The
registry also keeps the session's requests that have no reqId
(:class:`SessionRequests`), so it knows everything the connection asked
IBKR to keep sending.

Designed to be used only by :mod:`ib_async.wrapper`.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, fields
from typing import TYPE_CHECKING, ClassVar, Generic, Protocol, TypeVar

from ib_async import util
from ib_async.contract import TagValue
from ib_async.objects import EmptyT
from ib_async.runtime import SubscriptionState, Tally
from ib_async.streams import (
    AccountSummaryStream,
    ContractStream,
    HistoricalBarsStream,
    MarketDataStream,
    MarketDepthStream,
    PnLSingleStream,
    PnLStream,
    RealTimeBarsStream,
    ScannerStream,
    SnapshotStream,
    Stream,
    TickByTickStream,
)
from ib_async.ticker import Ticker

if TYPE_CHECKING:
    from ib_async.client import Client
    from ib_async.contract import Contract
    from ib_async.objects import (
        BarDataList,
        PnL,
        PnLSingle,
        RealTimeBarList,
        ScanDataList,
    )
    from ib_async.wrapper import Wrapper


_S = TypeVar("_S", bound="Subscription")
# The client's empty-value type (EmptyT). Requests and cancels do not
# depend on it, so they take a client of any.
_E = TypeVar("_E")


# --------------------------------------------------------------------------
# Subscription base + concrete types
# --------------------------------------------------------------------------


class _Registered(Protocol):
    """What a :class:`Subscription` needs from the registry it is in: its
    cancel sent with the registry's client, and the indexes to leave on
    close."""

    def _sendCancel(self, sub: Subscription) -> None: ...

    def _unregister(self, sub: Subscription) -> None: ...


@dataclass
class Subscription:
    """Lifecycle-aware base class for live IB data flows.

    Subclasses fill in ``KIND`` (used by the registry to index
    market-data-style subscriptions by contract identity and kind), ``ticker``
    or another accumulator field, and the two protocol hooks
    ``_send_cancel`` and ``_set_done``.

    A subscription is registered with a :class:`SubscriptionRegistry`
    via :meth:`SubscriptionRegistry.add`, which stamps ``_registry`` on
    the instance so :meth:`close` can find its way home. After
    :meth:`close` returns, the subscription is detached: its registry
    reference is cleared and the registry no longer indexes it.
    """

    # The (string) market-data kind used to index market-data-style
    # subscriptions (``"mktData"``, ``"Last"``, ``"AllLast"``,
    # ``"BidAsk"``, ``"MidPoint"``, ``"mktDepth"``). ``None`` means the
    # subscription is not market-data-shaped and is not stored in the
    # ``by_market_data_key`` index. Subclasses override.
    KIND: ClassVar[str | None] = None

    reqId: int
    contract: Contract
    closed: bool = False

    # Set by :meth:`SubscriptionRegistry.add`. Cleared on close. Not part
    # of the public API.
    _registry: _Registered | None = field(default=None, repr=False)

    # ---- public API ------------------------------------------------------

    def close(self, *, send_cancel: bool = True) -> None:
        """Idempotent. Tear down the subscription.

        With ``send_cancel=True`` (default) the subclass-defined
        :meth:`_send_cancel` is invoked so the IB client sends the
        appropriate ``cancel*`` message. The disconnect path uses
        ``send_cancel=False`` because the socket is already gone.

        Always: removes the subscription from every registry index, sets
        ``closed=True``, fires :meth:`_set_done` so any per-subscriber
        ``updateEvent`` wakes its awaiters, and clears the registry
        back-reference.
        """

        if self.closed:
            return
        self.closed = True
        registry = self._registry
        try:
            if send_cancel and registry is not None:
                registry._sendCancel(self)
        finally:
            if registry is not None:
                registry._unregister(self)
            self._set_done()
            self._registry = None

    # ---- subclass protocol ----------------------------------------------

    def _send(self, client: Client[_E]) -> None:
        """Send the type-specific request under ``reqId``: to subscribe,
        and to resubscribe when IBKR stopped serving it. Override per
        subclass."""
        raise NotImplementedError(type(self).__name__)

    def _beforeResubscribe(self) -> None:
        """Clear what IBKR's answer to the resubscription replaces.
        Default: nothing, since IBKR sends current values."""

    def _send_cancel(self, client: Client[_E]) -> None:
        """Send the type-specific cancel message. Override per subclass."""

    def _set_done(self) -> None:
        """Mark any per-subscriber ``updateEvent`` as done so awaiters
        woken by :meth:`close` do not block forever past disconnect.

        Default: no-op. Subclasses that own a unique subscriber object
        (bars list, scanner data list, a snapshot's Ticker) override. A
        streamed Ticker is shared, and the registry ends it with its last
        stream.
        """

    def _tickerFields(self) -> frozenset[str]:
        """The lasting Ticker fields this stream fills (see
        ``_MARKET_DATA_FIELDS``). Default: none."""
        return frozenset()

    def _movedTo(self, reqId: int) -> None:
        """Take ``reqId`` as this subscription's own (it was sent again
        under it). Subclasses whose subscriber object carries the reqId
        (a bars list) keep it in step."""
        self.reqId = reqId

    def stream(self) -> Stream:
        """This subscription as its public :mod:`ib_async.streams` type.
        Every concrete subscription builds its own."""
        raise NotImplementedError(type(self).__name__)


# ---- market-data family -----------------------------------------------------

# The lasting Ticker fields each kind of stream fills. When a stream ends
# while others go on filling its Ticker, the registry clears the fields no
# remaining stream fills (see SubscriptionRegistry._unregister). Market
# data fills every field but the Ticker's identity and settings, the
# update times every stream advances, and what tick-by-tick and depth
# fill alone. Tick-by-tick Last and AllLast fill the last trade, BidAsk the
# quote, MidPoint nothing that lasts. Depth fills the book.
_MARKET_DATA_FIELDS: frozenset[str] = frozenset(
    [f.name for f in fields(Ticker)]
) - frozenset(
    [
        "contract",
        "time",
        "timestamp",
        "tickByTicks",
        "dom",
        "domTicks",
        "defaults",
        "created",
        "updateEvent",
    ]
)
_LAST_FIELDS: frozenset[str] = frozenset(
    ["last", "lastSize", "prevLast", "prevLastSize"]
)
_BID_ASK_FIELDS: frozenset[str] = frozenset(
    [
        "bid",
        "bidSize",
        "ask",
        "askSize",
        "prevBid",
        "prevBidSize",
        "prevAsk",
        "prevAskSize",
    ]
)
_TICK_BY_TICK_FIELDS: dict[str, frozenset[str]] = {
    "Last": _LAST_FIELDS,
    "AllLast": _LAST_FIELDS,
    "BidAsk": _BID_ASK_FIELDS,
}
_DEPTH_FIELDS: frozenset[str] = frozenset(["dom"])


@dataclass
class MktDataSub(Subscription, Generic[EmptyT]):
    """``IB.reqMktData`` — streaming top-of-book + generic ticks.

    A streaming subscription's :class:`Ticker` is shared per contract by
    mktData, tickByTick and mktDepth; the registry ends it with its last
    stream. A snapshot has its own Ticker, which is set done when the
    snapshot ends because nothing will update it again.
    """

    KIND: ClassVar[str | None] = "mktData"

    ticker: Ticker[EmptyT] = None  # type: ignore[assignment]
    snapshot: bool = False
    genericTickList: str = ""
    regulatorySnapshot: bool = False
    mktDataOptions: Sequence[TagValue] = ()

    def stream(self) -> MarketDataStream[EmptyT] | SnapshotStream[EmptyT]:
        if self.snapshot:
            return SnapshotStream(self.reqId, self.contract, self.ticker)
        return MarketDataStream(self.reqId, self.contract, self.ticker)

    def _send(self, client: Client[_E]) -> None:
        client.reqMktData(
            self.reqId,
            self.contract,
            self.genericTickList,
            self.snapshot,
            self.regulatorySnapshot,
            self.mktDataOptions,
        )

    def _send_cancel(self, client: Client[_E]) -> None:
        # Snapshots auto-complete on the IB side; cancelling them is a
        # protocol error.
        if not self.snapshot:
            client.cancelMktData(self.reqId)

    def _set_done(self) -> None:
        if self.snapshot and self.ticker is not None:
            self.ticker.updateEvent.set_done()

    def _tickerFields(self) -> frozenset[str]:
        return _MARKET_DATA_FIELDS


@dataclass
class TickByTickSub(Subscription, Generic[EmptyT]):
    """``IB.reqTickByTickData`` — per-trade or per-quote stream.

    The four IB tick types (``"Last"``, ``"AllLast"``, ``"BidAsk"``,
    ``"MidPoint"``) share this single class. The market-data index in
    :class:`SubscriptionRegistry` reads :attr:`tickType` directly rather
    than the class-level ``KIND`` (which stays ``None``), so each
    instance can have its own kind without mutating shared state.
    """

    ticker: Ticker[EmptyT] = None  # type: ignore[assignment]
    tickType: str = ""
    numberOfTicks: int = 0
    ignoreSize: bool = False

    def stream(self) -> TickByTickStream[EmptyT]:
        return TickByTickStream(self.reqId, self.contract, self.ticker, self.tickType)

    def _send(self, client: Client[_E]) -> None:
        client.reqTickByTickData(
            self.reqId,
            self.contract,
            self.tickType,
            self.numberOfTicks,
            self.ignoreSize,
        )

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelTickByTickData(self.reqId)

    def _tickerFields(self) -> frozenset[str]:
        return _TICK_BY_TICK_FIELDS.get(self.tickType, frozenset())


@dataclass
class MktDepthSub(Subscription, Generic[EmptyT]):
    """``IB.reqMktDepth`` — DOM (level-2) book updates."""

    KIND: ClassVar[str | None] = "mktDepth"

    ticker: Ticker[EmptyT] = None  # type: ignore[assignment]
    isSmartDepth: bool = False
    numRows: int = 5
    mktDepthOptions: Sequence[TagValue] | None = None

    def stream(self) -> MarketDepthStream[EmptyT]:
        return MarketDepthStream(self.reqId, self.contract, self.ticker)

    def _send(self, client: Client[_E]) -> None:
        client.reqMktDepth(
            self.reqId,
            self.contract,
            self.numRows,
            self.isSmartDepth,
            self.mktDepthOptions,
        )

    def _beforeResubscribe(self) -> None:
        # IBKR sends the whole book again, as inserts.
        if self.ticker is not None:
            self.ticker._clearFields(_DEPTH_FIELDS)

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelMktDepth(self.reqId, self.isSmartDepth)

    def _tickerFields(self) -> frozenset[str]:
        return _DEPTH_FIELDS


# ---- bar / scanner family ---------------------------------------------------


def sendHistoricalData(client: Client[_E], reqId: int, bars: BarDataList) -> None:
    """Send the historical data request ``bars`` describes, under
    ``reqId``. A request without keepUpToDate has no subscription; with
    it, :class:`HistoricalBarsSub` sends it the same way."""
    client.reqHistoricalData(
        reqId,
        bars.contract,
        util.formatIBDatetime(bars.endDateTime),
        bars.durationStr,
        bars.barSizeSetting,
        bars.whatToShow,
        bars.useRTH,
        bars.formatDate,
        bars.keepUpToDate,
        bars.chartOptions,
    )


@dataclass
class RealTimeBarsSub(Subscription):
    """``IB.reqRealTimeBars``."""

    bars: RealTimeBarList = None  # type: ignore[assignment]

    def stream(self) -> RealTimeBarsStream:
        return RealTimeBarsStream(self.reqId, self.contract, self.bars)

    def _send(self, client: Client[_E]) -> None:
        bars = self.bars
        client.reqRealTimeBars(
            self.reqId,
            bars.contract,
            bars.barSize,
            bars.whatToShow,
            bars.useRTH,
            bars.realTimeBarsOptions,
        )

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelRealTimeBars(self.reqId)

    def _set_done(self) -> None:
        if self.bars is not None:
            self.bars.updateEvent.set_done()

    def _movedTo(self, reqId: int) -> None:
        super()._movedTo(reqId)
        if self.bars is not None:
            self.bars.reqId = reqId


@dataclass
class HistoricalBarsSub(Subscription):
    """``IB.reqHistoricalData(keepUpToDate=True)`` live extension."""

    bars: BarDataList = None  # type: ignore[assignment]

    def stream(self) -> HistoricalBarsStream:
        return HistoricalBarsStream(self.reqId, self.contract, self.bars)

    def _send(self, client: Client[_E]) -> None:
        sendHistoricalData(client, self.reqId, self.bars)

    def _beforeResubscribe(self) -> None:
        # IBKR answers with every bar again.
        if self.bars is not None:
            self.bars.clear()

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelHistoricalData(self.reqId)

    def _set_done(self) -> None:
        if self.bars is not None:
            self.bars.updateEvent.set_done()

    def _movedTo(self, reqId: int) -> None:
        super()._movedTo(reqId)
        if self.bars is not None:
            self.bars.reqId = reqId


@dataclass
class ScannerSub(Subscription):
    """``IB.reqScannerSubscription``."""

    dataList: ScanDataList = None  # type: ignore[assignment]

    def stream(self) -> ScannerStream:
        return ScannerStream(self.reqId, self.dataList)

    def _send(self, client: Client[_E]) -> None:
        dataList = self.dataList
        client.reqScannerSubscription(
            self.reqId,
            dataList.subscription,
            dataList.scannerSubscriptionOptions,
            dataList.scannerSubscriptionFilterOptions,
        )

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelScannerSubscription(self.reqId)

    def _movedTo(self, reqId: int) -> None:
        super()._movedTo(reqId)
        if self.dataList is not None:
            self.dataList.reqId = reqId

    def _set_done(self) -> None:
        if self.dataList is not None:
            self.dataList.updateEvent.set_done()


# ---- PnL family -------------------------------------------------------------


@dataclass
class PnLSub(Subscription):
    """``IB.reqPnL``."""

    pnl: PnL = None  # type: ignore[assignment]
    account: str = ""
    modelCode: str = ""

    def stream(self) -> PnLStream:
        return PnLStream(self.reqId, self.account, self.modelCode, self.pnl)

    def _send(self, client: Client[_E]) -> None:
        client.reqPnL(self.reqId, self.account, self.modelCode)

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelPnL(self.reqId)


@dataclass
class AccountSummarySub(Subscription):
    """``IB.reqAccountSummary``. IBKR keeps sending the summary until it is
    cancelled and allows only two at a time, so there is at most one per
    connection."""

    tags: str = ""

    def stream(self) -> AccountSummaryStream:
        return AccountSummaryStream(self.reqId)

    def _send(self, client: Client[_E]) -> None:
        client.reqAccountSummary(self.reqId, "All", self.tags)

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelAccountSummary(self.reqId)


@dataclass
class PnLSingleSub(Subscription):
    """``IB.reqPnLSingle``."""

    pnlSingle: PnLSingle = None  # type: ignore[assignment]
    account: str = ""
    modelCode: str = ""
    conId: int = 0

    def stream(self) -> PnLSingleStream:
        return PnLSingleStream(
            self.reqId, self.contract, self.account, self.modelCode, self.pnlSingle
        )

    def _send(self, client: Client[_E]) -> None:
        client.reqPnLSingle(self.reqId, self.account, self.modelCode, self.conId)

    def _send_cancel(self, client: Client[_E]) -> None:
        client.cancelPnLSingle(self.reqId)


# ---- session requests -------------------------------------------------------


@dataclass(slots=True)
class SessionRequests:
    """The session's requests that IBKR keeps answering and that have no
    reqId. Each is sent through here, so the connection knows what it
    asked for when IBKR loses it (notice 1101).

    Account updates and positions are the framework's: connect starts
    them and the user cannot cancel them. News bulletins and the market
    data type are the user's."""

    # The account whose updates are subscribed, or None.
    accountUpdates: str | None = None
    positions: bool = False
    # allMessages of the news bulletin subscription, or None.
    newsBulletins: bool | None = None
    # The market data type the user set, or None.
    marketDataType: int | None = None

    def sendAccountUpdates(self, client: Client[_E], account: str) -> None:
        client.reqAccountUpdates(True, account)
        self.accountUpdates = account

    def sendPositions(self, client: Client[_E]) -> None:
        client.reqPositions()
        self.positions = True

    def sendNewsBulletins(self, client: Client[_E], allMessages: bool) -> None:
        client.reqNewsBulletins(allMessages)
        self.newsBulletins = allMessages

    def cancelNewsBulletins(self, client: Client[_E]) -> None:
        client.cancelNewsBulletins()
        self.newsBulletins = None

    def sendMarketDataType(self, client: Client[_E], marketDataType: int) -> None:
        client.reqMarketDataType(marketDataType)
        self.marketDataType = marketDataType

    def resubscribeFramework(self, client: Client[_E]) -> None:
        """Resubscribe to the account updates and positions the session
        subscribed to."""
        if self.accountUpdates is not None:
            self.sendAccountUpdates(client, self.accountUpdates)
        if self.positions:
            self.sendPositions(client)

    def resubscribeUser(self, client: Client[_E]) -> None:
        """Re-request the market data type and the news bulletin
        subscription the user set."""
        if self.marketDataType is not None:
            self.sendMarketDataType(client, self.marketDataType)
        if self.newsBulletins is not None:
            self.sendNewsBulletins(client, self.newsBulletins)


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------


@dataclass(slots=True, eq=False)
class SubscriptionRegistry(Generic[EmptyT]):
    """Owns lifecycle and lookup for every live :class:`Subscription`.

    The registry is the single source of truth: every index it holds is
    maintained atomically on :meth:`add` and :meth:`_unregister`. The
    per-tick hot path uses :meth:`get_ticker` (one ``dict.get`` over the
    flat ``reqId -> Ticker`` view); subscription metadata lookups use
    :meth:`get_sub` and :meth:`find_market_data`.

    The registry holds a back-reference to the owning :class:`Wrapper`
    so a :meth:`Subscription.close` call can find the IB client to send
    its cancel. The reference is set at construction time.
    """

    # The owning Wrapper, for a Subscription.close to find the IB client.
    _wrapper: Wrapper[EmptyT] | None = field(default=None, repr=False)
    # The session's counters (ib_async.runtime), shared with the registry
    # that replaces this one after a disconnect.
    tally: Tally = field(default_factory=Tally, repr=False)
    _by_reqid: dict[int, Subscription] = field(default_factory=dict, init=False)
    # Hot-path view; equal value identity to ``MktDataSub.ticker`` /
    # ``TickByTickSub.ticker`` / ``MktDepthSub.ticker`` for the same
    # reqId. Tick handlers do one dict.get on this map.
    _ticker_by_reqid: dict[int, Ticker[EmptyT]] = field(
        default_factory=dict, init=False
    )
    # Per-contract Ticker pool. The streams on a contract (mktData,
    # tickByTick, mktDepth) share one Ticker, which is in the pool while
    # a stream feeds it (see _unregister). Keyed by ``hash(contract)``,
    # as the market-data index.
    _tickers: dict[int, Ticker[EmptyT]] = field(default_factory=dict, init=False)
    # Pool key -> the registered streams that feed that Ticker.
    _feeders: dict[int, list[Subscription]] = field(default_factory=dict, init=False)
    # (identity, kind) -> Subscription, where identity is the
    # contract's hash (see _market_data_identity) and kind is the
    # IB-level market-data type ("mktData", "Last", "AllLast",
    # "BidAsk", "MidPoint", "mktDepth").
    _by_market_data_key: dict[tuple[int, str], Subscription] = field(
        default_factory=dict, init=False
    )
    # (account, modelCode) -> PnLSub.
    _by_pnl_key: dict[tuple[str, str], PnLSub] = field(default_factory=dict, init=False)
    # (account, modelCode, conId) -> PnLSingleSub.
    _by_pnl_single_key: dict[tuple[str, str, int], PnLSingleSub] = field(
        default_factory=dict, init=False
    )
    # The account summary subscription, if one is live.
    _account_summary: AccountSummarySub | None = field(default=None, init=False)
    # The session's requests without a reqId.
    session: SessionRequests = field(default_factory=SessionRequests, init=False)

    # ---- registration ---------------------------------------------------

    def add(self, sub: Subscription) -> None:
        """Register ``sub`` and stamp the registry back-reference.

        Raises :class:`KeyError` if the reqId is already in use, or if a
        market-data subscription already exists for the
        ``(identity, kind)`` pair (caller should idempotently dedupe via
        :meth:`find_market_data_for_contract` first).
        """
        self._index(sub)
        self.tally.subscriptionsAdded += 1

    def _index(self, sub: Subscription) -> None:
        """Enter ``sub`` in every index (see :meth:`add`)."""
        if sub.reqId in self._by_reqid:
            raise KeyError(f"reqId {sub.reqId} already registered")

        kind = self._market_data_kind(sub)
        if kind is not None:
            identity = self._market_data_identity(sub.contract)
            if identity is not None:
                mkey = (identity, kind)
                if mkey in self._by_market_data_key:
                    raise KeyError(
                        f"market-data subscription for {mkey!r} already registered"
                    )
                self._by_market_data_key[mkey] = sub

        if isinstance(sub, PnLSub):
            self._by_pnl_key[(sub.account, sub.modelCode)] = sub
        elif isinstance(sub, PnLSingleSub):
            self._by_pnl_single_key[(sub.account, sub.modelCode, sub.conId)] = sub
        elif isinstance(sub, AccountSummarySub):
            if self._account_summary is not None:
                raise KeyError("an account summary subscription is already registered")
            self._account_summary = sub

        self._by_reqid[sub.reqId] = sub
        ticker = getattr(sub, "ticker", None)
        if ticker is not None:
            self._ticker_by_reqid[sub.reqId] = ticker
        if (key := self._poolKey(sub)) is not None:
            self._feeders.setdefault(key, []).append(sub)

        sub._registry = self

    @contextlib.contextmanager
    def sending(self, sub: Subscription | None) -> Iterator[None]:
        """Register ``sub`` for the block that sends its request.

        The block holds the wire ``client.req*`` call. If it raises (the
        encoder refused an argument), nothing was sent, so ``sub`` is
        closed without a cancel and the exception propagates. Left
        registered, a market-data subscription would make the corrected
        call return a Ticker that never updates, since streams are
        deduplicated by contract. ``add`` runs before the block, so a
        duplicate is refused before anything is sent. ``None`` registers
        nothing, for a request that has no subscription. Closing ``sub``
        ends a pooled Ticker created for this call, as any last stream
        does.
        """
        if sub is not None:
            self.add(sub)
        try:
            yield
        except BaseException:
            if sub is not None:
                self.tally.subscriptionsNotSent += 1
                sub.close(send_cancel=False)
            raise

    def _poolKey(self, sub: Subscription) -> int | None:
        """The pool key of the Ticker ``sub`` feeds, or None if it feeds
        no pooled Ticker.

        Only streams feed pooled Tickers; their contracts are hashable. A
        snapshot's Ticker is private, and its contract may be unqualified,
        which has no hash."""
        if isinstance(sub, MktDataSub):
            if sub.snapshot:
                return None
        elif not isinstance(sub, TickByTickSub | MktDepthSub):
            return None
        if not sub.contract.isHashable():
            return None
        key = hash(sub.contract)
        return key if self._tickers.get(key) is sub.ticker else None

    def _sendCancel(self, sub: Subscription) -> None:
        """Send closing ``sub``'s cancel with the IB client."""
        if self._wrapper is not None:
            sub._send_cancel(self._wrapper.ib.client)

    def _unregister(self, sub: Subscription) -> None:
        """Remove ``sub`` from every index. Called from :meth:`Subscription.close`.

        A pooled Ticker shows only live streams. If other streams still
        feed ``sub``'s Ticker, the fields ``sub`` filled that none of them
        fills are cleared. If ``sub`` was the last, the Ticker ends: it
        leaves the pool, keeps its last values for whoever holds it, and
        its updateEvent is set done. The next stream for the contract gets
        a new Ticker."""
        key = self._poolKey(sub)
        self._unindex(sub)
        self.tally.subscriptionsEnded += 1
        if key is None:
            return
        ticker = self._tickers[key]
        if others := self._feeders.get(key):
            stillFilled = frozenset[str]().union(*[o._tickerFields() for o in others])
            ticker._clearFields(sub._tickerFields() - stillFilled)
        else:
            del self._tickers[key]
            ticker.updateEvent.set_done()

    def _unindex(self, sub: Subscription) -> None:
        """Remove ``sub`` from every index (see :meth:`_unregister`)."""
        if (key := self._poolKey(sub)) is not None and key in self._feeders:
            remaining = [f for f in self._feeders[key] if f is not sub]
            if remaining:
                self._feeders[key] = remaining
            else:
                del self._feeders[key]
        self._by_reqid.pop(sub.reqId, None)
        self._ticker_by_reqid.pop(sub.reqId, None)

        kind = self._market_data_kind(sub)
        if kind is not None:
            identity = self._market_data_identity(sub.contract)
            if identity is not None:
                self._by_market_data_key.pop((identity, kind), None)

        if isinstance(sub, PnLSub):
            self._by_pnl_key.pop((sub.account, sub.modelCode), None)
        elif isinstance(sub, PnLSingleSub):
            self._by_pnl_single_key.pop((sub.account, sub.modelCode, sub.conId), None)
        elif isinstance(sub, AccountSummarySub) and self._account_summary is sub:
            self._account_summary = None

    def move(self, sub: Subscription, reqId: int) -> None:
        """Register ``sub`` under ``reqId`` instead (it was sent again
        under it). The subscription goes on, so nothing is counted."""
        self._unindex(sub)
        sub._movedTo(reqId)
        self._index(sub)

    # ---- queries --------------------------------------------------------

    def get_sub(self, reqId: int) -> Subscription | None:
        """Return the :class:`Subscription` registered for ``reqId``, or ``None``."""

        return self._by_reqid.get(reqId)

    def get_ticker(self, reqId: int) -> Ticker[EmptyT] | None:
        """Hot-path lookup: one ``dict.get`` to find the ticker for a tick reqId."""

        return self._ticker_by_reqid.get(reqId)

    def streams(self, contract: Contract | None = None) -> dict[int, Stream]:
        """Every registered subscription as its :class:`Stream`, by reqId;
        with ``contract``, the streams on that instrument only (see
        :meth:`_same_instrument`)."""
        found: dict[int, Stream] = {}
        for reqId, sub in self._by_reqid.items():
            stream = sub.stream()
            if contract is None or (
                isinstance(stream, ContractStream)
                and self._same_instrument(contract, stream.contract)
            ):
                found[reqId] = stream
        return found

    @classmethod
    def _same_instrument(cls, contract: Contract, other: Contract) -> bool:
        """Whether ``other`` is the instrument ``contract`` is, by the
        identity market data is indexed by (conId; a bag's legs), or by
        equal fields when ``contract`` has none (unqualified)."""
        identity = cls._market_data_identity(contract)
        if identity is None:
            return other == contract
        return cls._market_data_identity(other) == identity

    # ---- ticker pool ----------------------------------------------------

    def get_or_create_ticker(self, contract: Contract) -> Ticker[EmptyT]:
        """Return the pooled :class:`Ticker` for ``contract``, allocating
        one with the wrapper's :class:`IBDefaults` if no entry exists yet.
        """

        key = hash(contract)
        ticker = self._tickers.get(key)
        if ticker is None:
            # Hard runtime check — an ``assert`` would silently vanish
            # under ``python -O`` and the next access of ``self._wrapper.defaults``
            # would crash with a less-specific ``AttributeError``.
            if self._wrapper is None:
                raise RuntimeError(
                    "SubscriptionRegistry must be wrapper-bound to allocate Tickers"
                )
            ticker = Ticker(contract=contract, defaults=self._wrapper.defaults)
            self._tickers[key] = ticker
        return ticker

    def new_snapshot_ticker(self, contract: Contract) -> Ticker[EmptyT]:
        """Allocate a fresh, *unpooled* :class:`Ticker` for a one-shot snapshot.

        Unlike :meth:`get_or_create_ticker`, the returned Ticker is **not**
        stored in the per-contract pool. A snapshot is a point-in-time read
        whose lifecycle ends at ``tickSnapshotEnd``; giving it a private
        Ticker means it:

          * starts clean — it can never hand back scalar prices left over
            from a *prior* snapshot of the same contract, and
          * is isolated — it can never blank, nor be blanked by, a
            concurrent streaming / tick-by-tick / market-depth consumer that
            shares the contract's pooled Ticker.

        The snapshot Ticker is reachable only through the ``reqId`` index
        (``_ticker_by_reqid``) while its subscription is live, so tick
        dispatch still routes the snapshot's ticks to it. It drops out of
        every registry index when that subscription closes (on
        ``tickSnapshotEnd`` or teardown); thereafter only the caller holds
        it.
        """

        # Hard runtime check — mirrors :meth:`get_or_create_ticker`; an
        # ``assert`` would vanish under ``python -O``.
        if self._wrapper is None:
            raise RuntimeError(
                "SubscriptionRegistry must be wrapper-bound to allocate Tickers"
            )
        return Ticker(contract=contract, defaults=self._wrapper.defaults)

    def ticker_for_contract(self, contract: Contract) -> Ticker[EmptyT] | None:
        """Return the pooled Ticker for ``contract`` if one exists. Used
        by :meth:`IB.ticker` as the public lookup."""

        return self._tickers.get(hash(contract))

    def pooled_tickers(self) -> list[Ticker[EmptyT]]:
        """Snapshot of every pooled Ticker. Used by :meth:`IB.tickers`
        and by :meth:`Wrapper.connectionClosed` to set done on every
        Ticker's ``updateEvent``."""

        return list(self._tickers.values())

    def find_market_data(self, identity: int, kind: str) -> Subscription | None:
        """Low-level lookup of a market-data subscription by its index
        *identity int* and ``kind``.

        The identity is a contract's hash (see
        :meth:`_market_data_identity`): its ``conId`` for a qualified
        contract, negated for a CONTFUT, and a bag's synthetic comboLeg
        hash. Callers that hold the :class:`Contract` should prefer
        :meth:`find_market_data_for_contract`, which resolves the identity
        for them — critically for bags, which are indexed by their legs,
        never by their ``conId`` (often 0, and shared by many different
        spreads), and so can never be found by ``conId`` here.
        """

        return self._by_market_data_key.get((identity, kind))

    def find_market_data_for_contract(
        self, contract: Contract, kind: str
    ) -> Subscription | None:
        """Return any in-flight market-data subscription for ``contract`` and
        ``kind``, resolving the contract's market-data identity first.

        Used by ``IB.reqMktData`` / ``IB.reqTickByTickData`` /
        ``IB.reqMktDepth`` for idempotent re-subscribe (the second call
        returns the existing subscription instead of double-billing) and by
        the matching ``IB.cancel*`` methods to find the subscription to
        close. Bags/spreads (whatever their ``conId``) resolve to their
        conId-independent synthetic comboLeg hash, so they are found here
        (a raw ``find_market_data(contract.conId, kind)`` call could never
        locate them). Returns ``None`` for unindexable contracts
        (unqualified and non-bag).
        """

        identity = self._market_data_identity(contract)
        if identity is None:
            return None
        return self._by_market_data_key.get((identity, kind))

    def account_summary(self) -> AccountSummarySub | None:
        """Return the live :class:`AccountSummarySub`, or ``None``."""

        return self._account_summary

    def get_pnl(self, account: str, modelCode: str) -> PnLSub | None:
        """Return the :class:`PnLSub` for ``(account, modelCode)`` or ``None``."""

        return self._by_pnl_key.get((account, modelCode))

    def get_pnl_single(
        self, account: str, modelCode: str, conId: int
    ) -> PnLSingleSub | None:
        """Return the :class:`PnLSingleSub` for ``(account, modelCode, conId)``
        or ``None``."""

        return self._by_pnl_single_key.get((account, modelCode, conId))

    def pnl_subs(self) -> Iterator[PnLSub]:
        """Iterate every live :class:`PnLSub` via the typed PnL index.

        Faster than :meth:`subs_of_type(PnLSub)` because it skips the
        full-registry scan and the isinstance check. Iterates over a
        snapshot so concurrent close in a callback can't trip
        ``RuntimeError: dictionary changed size during iteration``.
        """

        return iter(list(self._by_pnl_key.values()))

    def pnl_single_subs(self) -> Iterator[PnLSingleSub]:
        """Iterate every live :class:`PnLSingleSub` via the typed PnL index.

        Faster than :meth:`subs_of_type(PnLSingleSub)` because it skips
        the full-registry scan and the isinstance check. Iterates over
        a snapshot for the same safety reason as :meth:`pnl_subs`.
        """

        return iter(list(self._by_pnl_single_key.values()))

    def subs_of_type(self, sub_class: type[_S]) -> Iterator[_S]:
        """Iterate every live subscription that is an instance of ``sub_class``.

        Used by the public IB accessors that historically read parallel
        legacy maps (``IB.pnl()``, ``IB.pnlSingle()``,
        ``IB.realtimeBars()``). One indexed lookup per Subscription
        type is fine here — these accessors are not on the per-tick
        hot path.

        Iterates over a snapshot so a concurrent close in a callback
        downstream of the consumer can't trip ``RuntimeError:
        dictionary changed size during iteration`` — same defensive
        pattern as :meth:`pnl_subs` / :meth:`pnl_single_subs`.
        """

        return iter(
            [sub for sub in self._by_reqid.values() if isinstance(sub, sub_class)]
        )

    def __contains__(self, reqId: int) -> bool:
        return reqId in self._by_reqid

    def __len__(self) -> int:
        return len(self._by_reqid)

    def __iter__(self) -> Iterator[Subscription]:
        # Snapshot so that consumers that don't materialize eagerly
        # are still safe against a callback closing a subscription
        # mid-iteration (matches :meth:`subs_of_type` /
        # :meth:`pnl_subs` defensive style).
        return iter(list(self._by_reqid.values()))

    # ---- bulk lifecycle -------------------------------------------------

    def close_all(self, *, send_cancel: bool = False) -> None:
        """Close every live subscription.

        Disconnect path uses ``send_cancel=False`` because the socket is
        already gone; manual teardown could pass ``True``. After this
        returns the registry is empty.
        """

        for sub in list(self._by_reqid.values()):
            sub.close(send_cancel=send_cancel)

    def state(self) -> SubscriptionState:
        """The live subscriptions, by kind."""
        marketData = snapshots = tickByTick = depth = 0
        realTimeBars = historicalBars = scanners = pnl = pnlSingle = 0
        for sub in self._by_reqid.values():
            if isinstance(sub, MktDataSub):
                if sub.snapshot:
                    snapshots += 1
                else:
                    marketData += 1
            elif isinstance(sub, TickByTickSub):
                tickByTick += 1
            elif isinstance(sub, MktDepthSub):
                depth += 1
            elif isinstance(sub, RealTimeBarsSub):
                realTimeBars += 1
            elif isinstance(sub, HistoricalBarsSub):
                historicalBars += 1
            elif isinstance(sub, ScannerSub):
                scanners += 1
            elif isinstance(sub, PnLSub):
                pnl += 1
            elif isinstance(sub, PnLSingleSub):
                pnlSingle += 1
        return SubscriptionState(
            marketData=marketData,
            snapshots=snapshots,
            tickByTick=tickByTick,
            marketDepth=depth,
            realTimeBars=realTimeBars,
            historicalBars=historicalBars,
            scanners=scanners,
            pnl=pnl,
            pnlSingle=pnlSingle,
            accountSummary=int(self._account_summary is not None),
            newsBulletins=int(self.session.newsBulletins is not None),
            pooledTickers=len(self._tickers),
        )

    # ---- internals ------------------------------------------------------

    @staticmethod
    def _market_data_kind(sub: Subscription) -> str | None:
        """Resolve the dedup-index *kind* for a market-data-shaped subscription.

        Returning ``None`` keeps the subscription out of
        ``by_market_data_key`` (the ``(identity, kind)`` dedup index) but
        still places it in ``by_reqid`` and ``ticker_by_reqid``. That is
        the right behaviour for non-market-data subscriptions and for a
        snapshot :class:`MktDataSub` — concurrent snapshots for the same
        contract are legitimate (each call is its own one-shot), so they
        must not dedup against each other.

        Whether the *contract* is indexable at all (qualified, or a bag
        with a stable synthetic identity) is decided separately by
        :meth:`_market_data_identity`; :meth:`add` requires both a
        non-``None`` kind and a non-``None`` identity before indexing.

        :class:`TickByTickSub` carries its kind on the instance
        (``tickType``); other concrete classes use the class-level
        ``KIND``.
        """

        if isinstance(sub, TickByTickSub):
            return sub.tickType or None
        if isinstance(sub, MktDataSub):
            return None if sub.snapshot else "mktData"
        if isinstance(sub, MktDepthSub):
            return type(sub).KIND
        return None

    @staticmethod
    def _market_data_identity(contract: Contract) -> int | None:
        """Stable identity int used as the first element of the
        ``(identity, kind)`` market-data index key.

          * Qualified contracts → ``hash(contract)``: their ``conId``,
            negated for a CONTFUT, which is not the front future it shares
            its conId with (as :meth:`Contract.__eq__` says, and as the
            Ticker pool keys it), so the two never share a subscription.
          * Bags/spreads → ``hash(contract)``, the synthetic comboLeg hash
            from :meth:`Contract.__hash__`, whatever their conId: a bag's
            conId is often 0, and IBKR gives many different spreads one
            combo conId, so only the legs tell spreads apart. The legs count
            in the order given, as IBKR quotes them, so the same legs listed
            in another order are another request with its own Ticker. Each
            distinct spread gets its own entry, deduped on re-subscribe and
            cancellable by contract. (Like the per-contract Ticker pool,
            also keyed by ``hash(contract)``, this carries a vanishingly
            small chance of colliding with a qualified contract's
            ``conId``.)
          * Genuinely-unqualified contracts (``conId == 0`` and not a
            ``BAG``) → ``None``: they have no stable identity, so multiple
            unrelated callers must NOT collapse into a single ``(0, kind)``
            entry (``hash()`` of such a contract also raises).
        """

        return hash(contract) if contract.isHashable() else None
