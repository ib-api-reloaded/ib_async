"""High-level interface to Interactive Brokers."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import datetime
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import Flag, auto
from operator import attrgetter
from types import TracebackType
from typing import TYPE_CHECKING, Generic, Literal, Self, TypeVar, overload

from eventkit import Event

from ib_async import util
from ib_async._requests import (
    CompositeKey,
    ReqIdKey,
    Request,
    RequestKey,
    RequestTable,
    SingletonKey,
    WhatIfKey,
)
from ib_async._subscriptions import (
    AccountSummarySub,
    HistoricalBarsSub,
    MktDataSub,
    MktDepthSub,
    PnLSingleSub,
    PnLSub,
    RealTimeBarsSub,
    ScannerSub,
    TickByTickSub,
    sendHistoricalData,
)
from ib_async.client import Client
from ib_async.contract import Contract, ContractDescription, ContractDetails
from ib_async.datarequests import (
    BarSizeSetting,
    HistoricalData,
    HistoricalTicksData,
    RealTimeBarsData,
    WhatToShow,
    checkDuration,
)
from ib_async.enums import (
    Action,
    ExerciseAction,
    FaDataType,
    MarketDataType,
    OcaType,
    SecType,
    ServerLogLevel,
    TickByTickType,
)
from ib_async.ids import ClientId, ConId, OrderId, ReqId
from ib_async.objects import (
    AccountValue,
    BarDataList,
    DepthMktDataDescription,
    EmptyT,
    Execution,
    ExecutionFilter,
    FamilyCode,
    Fill,
    HistogramData,
    HistoricalNews,
    HistoricalSchedule,
    HistoricalTick,
    HistoricalTickBidAsk,
    HistoricalTickLast,
    IBDefaults,
    NewsArticle,
    NewsBulletin,
    NewsProvider,
    NewsTick,
    OptionChain,
    OptionComputation,
    OptionStrikes,
    PnL,
    PnLSingle,
    PortfolioItem,
    Position,
    PriceIncrement,
    RealTimeBarList,
    ScanDataList,
    ScannerSubscription,
    SmartComponent,
    SoftDollarTier,
    TagValue,
    TimedOutRequest,
    TradeLogEntry,
    WshEventData,
)
from ib_async.order import (
    BracketOrder,
    Order,
    OrderCancel,
    OrderState,
    OrderStatus,
    OrderValue,
    Trade,
)
from ib_async.ordertypes import LimitOrder, StopOrder
from ib_async.ordertypes.spec import Adjustment, Algo, Routing
from ib_async.runtime import RuntimeState
from ib_async.streams import Stream
from ib_async.ticker import Ticker
from ib_async.wrapper import RequestError, Wrapper

if TYPE_CHECKING:
    from ib_async._pb.ApiConfig_pb2 import ApiConfig
    from ib_async._pb.ConfigResponse_pb2 import ConfigResponse
    from ib_async._pb.LockAndExitConfig_pb2 import LockAndExitConfig
    from ib_async._pb.MessageConfig_pb2 import MessageConfig
    from ib_async._pb.OrdersConfig_pb2 import OrdersConfig
    from ib_async._pb.UpdateConfigResponse_pb2 import UpdateConfigResponse
    from ib_async._pb.UpdateConfigWarning_pb2 import UpdateConfigWarning
    from ib_async._requests import RequestArgs

# The result of an awaitable the IB waits for.
_T = TypeVar("_T")
# A row a request collects.
_R = TypeVar("_R")

# What reqHistoricalTicks answers: one kind of tick, by whatToShow.
HistoricalTicks = (
    list[HistoricalTick] | list[HistoricalTickBidAsk] | list[HistoricalTickLast]
)


def _tagValueList(options: Sequence[TagValue]) -> list[TagValue]:
    """A fresh list of TagValue options from any sequence, so the request
    (and anything that stores or replays it) never shares or mutates the
    caller's object."""
    return list(options)


class StartupFetch(Flag):
    POSITIONS = auto()
    ORDERS_OPEN = auto()
    ORDERS_COMPLETE = auto()
    ACCOUNT_UPDATES = auto()
    SUB_ACCOUNT_UPDATES = auto()
    EXECUTIONS = auto()


StartupFetchNONE = StartupFetch(0)

# A request connect sends at startup, as the call that sends it.
_StartupRequest = Callable[[], Awaitable[list[Position] | list[Trade] | None]]

StartupFetchALL = (
    StartupFetch.POSITIONS
    | StartupFetch.ORDERS_OPEN
    | StartupFetch.ORDERS_COMPLETE
    | StartupFetch.ACCOUNT_UPDATES
    | StartupFetch.SUB_ACCOUNT_UPDATES
    | StartupFetch.EXECUTIONS
)

# The options of each underlying type reqOptionStrikes takes.
_OPTION_SEC_TYPES: Mapping[str, str] = {"STK": "OPT", "FUT": "FOP", "CONTFUT": "FOP"}


@dataclass(slots=True, frozen=True)
class _OptionListing:
    """What reqOptionStrikes groups strikes by: one expiration of one
    trading class and multiplier, on one underlying contract."""

    expiration: str
    tradingClass: str
    multiplier: Decimal | None
    underlyingConId: ConId


def _qualifyInPlace(contract: Contract, qualified: Contract) -> None:
    """Fill in the caller's ``contract`` with every field of ``qualified``,
    as IBKR's details give it: qualifyContracts qualifies the contracts it
    is given, in place."""
    for f in dataclasses.fields(qualified):
        setattr(contract, f.name, getattr(qualified, f.name))


@dataclass(slots=True, frozen=True)
class _Qualification:
    """IBKR's contract details for one contract to qualify, and the ones
    that could be it."""

    replies: list[ContractDetails]
    candidates: list[ContractDetails]

    @classmethod
    def of(cls, requested: Contract, replies: list[ContractDetails]) -> _Qualification:
        """Every reply is a candidate, except that of several replies only
        those of the requested secType are: IBKR answers a FOP request
        with EC and FOP contracts."""
        if len(replies) > 1 and requested.secType:
            candidates = [
                d
                for d in replies
                if d.contract is not None and d.contract.secType == requested.secType
            ]
        else:
            candidates = list(replies)
        return cls(replies, candidates)

    @property
    def winner(self) -> ContractDetails | None:
        """The only candidate; None for none or several."""
        return self.candidates[0] if len(self.candidates) == 1 else None

    def fill(self, contract: Contract) -> None:
        """Fill in ``contract`` from the winner, which then holds it as its
        contract. A request for SMART keeps SMART: a reply's own exchange
        would narrow it."""
        winner = self.winner
        assert winner is not None and winner.contract is not None  # noqa: S101 - narrows for the type checker
        smart = contract.exchange == "SMART"
        _qualifyInPlace(contract, winner.contract)
        if smart:
            contract.exchange = "SMART"
        winner.contract = contract


def _optionSearches(underlying: Contract, months: Sequence[str]) -> list[Contract]:
    """The contract details searches for the options on ``underlying``
    expiring in ``months``: built new, with only what scopes the search
    (symbol, month, exchange, currency). A conId, localSymbol or trading
    class taken from the underlying would pin the search to the
    underlying itself; without a month it lists every expiration there
    is."""
    secType = _OPTION_SEC_TYPES.get(underlying.secType)
    if secType is None:
        raise ValueError(
            f"reqOptionStrikes takes a stock or future, not {underlying.secType!r}; "
            "for index options use reqSecDefOptParams and filter by tradingClass"
        )
    if not underlying.symbol:
        raise ValueError(
            "reqOptionStrikes searches by the underlying's symbol: qualify it first"
        )
    if not months:
        raise ValueError(
            "reqOptionStrikes needs at least one month, YYYYMM or YYYYMMDD"
        )
    if not all(
        [isinstance(m, str) and m.isdigit() and len(m) in (6, 8) for m in months]
    ):
        raise ValueError(f"months are YYYYMM or YYYYMMDD strings, not {months!r}")
    if secType == "FOP" and not underlying.exchange:
        raise ValueError("a future's options need the future's exchange, such as CME")
    exchange = underlying.exchange if secType == "FOP" else "SMART"
    return [
        Contract(
            secType=secType,
            symbol=underlying.symbol,
            lastTradeDateOrContractMonth=month,
            exchange=exchange,
            currency=underlying.currency,
        )
        for month in dict.fromkeys(months)
    ]


class IB(Generic[EmptyT]):
    """
    Provides both a blocking and an asynchronous interface
    to the IB API, using asyncio networking and event loop.

    The IB class offers direct access to the current state, such as
    orders, executions, positions, tickers etc. This state is
    automatically kept in sync with the TWS/IBG application.

    This class has most request methods of the TWS API, with the
    same names and parameters (except for the reqId parameter
    which is not needed anymore).
    Request methods that return a result come in two versions:

    * Blocking: Will block until complete and return the result.
      The current state will be kept updated while the request is ongoing;

    * Asynchronous: All methods that have the "Async" postfix.
      Implemented as coroutines or methods that return a Future and
      intended for advanced users.

    **The One Rule:**

    While some of the request methods are blocking from the perspective
    of the user, the framework will still keep spinning in the background
    and handle all messages received from TWS/IBG. It is important to
    not block the framework from doing its work. If, for example,
    the user code spends much time in a calculation, or uses time.sleep()
    with a long delay, the framework will stop spinning, messages
    accumulate and things may go awry.

    The one rule when working with the IB class is therefore that

    **user code may not block for too long**.

    To be clear, the IB request methods are okay to use and do not
    count towards the user operation time, no matter how long the
    request takes to finish.

    So what is "too long"? That depends on the situation. If, for example,
    the timestamp of tick data is to remain accurate within a millisecond,
    then the user code must not spend longer than a millisecond. If, on
    the other extreme, there is very little incoming data and there
    is no desire for accurate timestamps, then the user code can block
    for hours.

    If a user operation takes a long time then it can be farmed out
    to a different process.
    Alternatively the operation can be made such that it periodically
    calls IB.sleep(0); This will let the framework handle any pending
    work and return when finished. The operation should be aware
    that the current state may have been updated during the sleep(0) call.

    For introducing a delay, never use time.sleep() but use
    :meth:`.sleep` instead.

    Parameters:
        RequestTimeout (float): Timeout (in seconds) to wait for a
          blocking request to finish before raising ``asyncio.TimeoutError``.
          The default value of 0 will wait indefinitely.
          Note: This timeout is not used for the ``*Async`` methods.
          A request on a request id ends when IBKR answers or refuses it.
          The following requests have no request id, so no error can end
          them: :meth:`reqCurrentTime`, :meth:`reqIds`,
          :meth:`reqAccountUpdates`, :meth:`reqOpenOrders`,
          :meth:`reqAllOpenOrders`,
          :meth:`reqCompletedOrders`, :meth:`reqPositions`,
          :meth:`reqMktDepthExchanges`, :meth:`reqScannerParameters`,
          :meth:`reqNewsProviders`, :meth:`reqCurrentTimeInMillisAsync`
          and :meth:`reqFamilyCodesAsync`. If IBKR never answers, the wait
          ends only at this timeout, at a timeout around the ``*Async``
          call, or at a disconnect. The last two have no blocking form, so
          only a timeout around the call bounds them. At connect, the
          connect ``timeout`` bounds the ones connect sends, unless it is
          0 or None. :meth:`reqMarketRule` and :meth:`requestFA` have no
          request id either, and time out on their own.
        RaiseRequestErrors (bool):
          Specifies the behaviour when certain API requests fail:

          * :data:`False`: Silently return the request's empty result: an
            empty list, or None for a request that answers one object;
          * :data:`True`: Raise a :class:`.RequestError`.
        MaxSyncedSubAccounts (int): Do not use sub-account updates
          if the number of sub-accounts exceeds this number (50 by default).
        TimezoneTWS (str): The time zone TWS (or the gateway) is set to,
          such as ``"US/Eastern"``. TWS sends some times without a zone, as
          a wall clock in its own zone; they are read in this zone, or in
          the default time zone (``IBDefaults.timezone``) when it is empty.
          Times sent with a zone, or in the hyphenated UTC form, do not use
          it. Every time is then shown in the default time zone.

    Events:
        * ``connectedEvent`` ():
          Is emitted after connecting and synchronizing with TWS/gateway.

        * ``disconnectedEvent`` ():
          Is emitted after disconnecting from TWS/gateway.

        * ``updateEvent`` ():
          Is emitted after a network packet has been handled.

        * ``pendingTickersEvent`` (tickers: Set[:class:`.Ticker`]):
          Emits the set of tickers that have been updated during the last
          update and for which there are new ticks, tickByTicks or domTicks.

        * ``barUpdateEvent`` (bars: :class:`.BarDataList`,
          hasNewBar: bool): Emits the bar list that has been updated in
          real time. If a new bar has been added then hasNewBar is True,
          when the last bar has changed it is False.

        * ``newOrderEvent`` (trade: :class:`.Trade`):
          Emits a newly placed trade.

        * ``orderModifyEvent`` (trade: :class:`.Trade`):
          Emits when order is modified.

        * ``placeOrderEvent`` (trade: :class:`.Trade`, order: :class:`.Order`):
          Emits on every :meth:`placeOrder`, new order or modification,
          right after it is sent, with the exact order that was sent. A
          modification leaves ``trade.order`` on the terms TWS last
          acknowledged until TWS echoes the change, so ``order`` is the
          only place the new terms can be read when the modification is
          sent.

        * ``cancelOrderEvent`` (trade: :class:`.Trade`):
          Emits a trade directly after requesting for it to be cancelled.

        * ``openOrderEvent`` (trade: :class:`.Trade`):
          Emits the trade with open order.

        * ``orderStatusEvent`` (trade: :class:`.Trade`):
          Emits the changed order status of the ongoing trade.

        * ``execDetailsEvent`` (trade: :class:`.Trade`, fill: :class:`.Fill`):
          Emits the fill together with the ongoing trade it belongs to.

        * ``commissionReportEvent`` (trade: :class:`.Trade`,
          fill: :class:`.Fill`, report: :class:`.CommissionReport`):
          The commission report is emitted after the fill that it belongs to.

        * ``updatePortfolioEvent`` (item: :class:`.PortfolioItem`):
          A portfolio item has changed.

        * ``positionEvent`` (position: :class:`.Position`):
          A position has changed.

        * ``accountValueEvent`` (value: :class:`.AccountValue`):
          An account value has changed.

        * ``accountSummaryEvent`` (value: :class:`.AccountValue`):
          An account value has changed.

        * ``pnlEvent`` (entry: :class:`.PnL`):
          A profit- and loss entry is updated.

        * ``pnlSingleEvent`` (entry: :class:`.PnLSingle`):
          A profit- and loss entry for a single position is updated.

        * ``tickNewsEvent`` (news: :class:`.NewsTick`):
          Emit a new news headline with the associated contract when
          available.

        * ``newsBulletinEvent`` (bulletin: :class:`.NewsBulletin`):
          Emit a new news bulletin.

        * ``rerouteMktDataReqEvent`` (stream: :class:`.Stream`, conId: int,
          exchange: str):
          Emits when IBKR reroutes a market data stream to another contract.

        * ``rerouteMktDepthReqEvent`` (stream: :class:`.Stream`, conId: int,
          exchange: str):
          Emits when IBKR reroutes a market depth stream to another contract.

        * ``scannerDataEvent`` (data: :class:`.ScanDataList`):
          Emit data from a scanner subscription.

        * ``wshMetaEvent`` (dataJson: str):
          Emit WSH metadata.

        * ``wshEvent`` (dataJson: str):
          Emit WSH event data (such as earnings dates, dividend dates,
          options expiration dates, splits, spinoffs and conferences).

        * ``errorEvent`` (reqId: int, errorCode: int, errorString: str,
          contract: :class:`.Contract`):
          Emits the reqId/orderId and TWS error code and string (see
          https://interactivebrokers.github.io/tws-api/message_codes.html)
          together with the contract the error applies to (or None if no
          contract applies).

        * ``streamErrorEvent`` (stream: :class:`.Stream`, errorCode: int,
          errorString: str, ended: bool):
          Emits, after ``errorEvent``, for an error or warning about a live
          stream: the stream as it was when the error arrived, and whether
          ib_async ended the stream because of it. One contract can carry
          several streams, which the contract alone does not tell apart.

        * ``timeoutEvent`` (idlePeriod: float):
          Is emitted if no data is received for longer than the timeout period
          specified with :meth:`.setTimeout`. The value emitted is the period
          in seconds since the last update.

        * ``requestTimeoutEvent`` (request: :class:`.TimedOutRequest`):
          A request's time limit passed before IBKR answered it. The call
          returns its usual result for a timeout, an empty one or None, so
          this event tells a timeout apart from an empty answer.

        Note that it is not advisable to place new requests inside an event
        handler as it may lead to too much recursion.
    """

    events = (
        "connectedEvent",
        "disconnectedEvent",
        "updateEvent",
        "pendingTickersEvent",
        "barUpdateEvent",
        "newOrderEvent",
        "orderModifyEvent",
        "placeOrderEvent",
        "cancelOrderEvent",
        "openOrderEvent",
        "orderStatusEvent",
        "execDetailsEvent",
        "commissionReportEvent",
        "updatePortfolioEvent",
        "positionEvent",
        "accountValueEvent",
        "accountSummaryEvent",
        "pnlEvent",
        "pnlSingleEvent",
        "scannerDataEvent",
        "tickNewsEvent",
        "newsBulletinEvent",
        "rerouteMktDataReqEvent",
        "rerouteMktDepthReqEvent",
        "wshMetaEvent",
        "wshEvent",
        "errorEvent",
        "streamErrorEvent",
        "timeoutEvent",
        "requestTimeoutEvent",
    )

    RequestTimeout: float = 0
    RaiseRequestErrors: bool = False
    MaxSyncedSubAccounts: int = 50
    TimezoneTWS: str = ""

    @overload
    def __init__(
        self: IB[None],
        defaults: None = None,
        *,
        resubscribeOnDataLoss: bool = True,
    ) -> None: ...

    @overload
    def __init__(
        self, defaults: IBDefaults[EmptyT], *, resubscribeOnDataLoss: bool = True
    ) -> None: ...

    def __init__(
        self,
        defaults: IBDefaults[EmptyT] | None = None,
        *,
        resubscribeOnDataLoss: bool = True,
    ) -> None:
        """``defaults`` sets the values market data shows where IBKR has no
        number (see :class:`.IBDefaults`); its ``EmptyT`` is this IB's.
        Each IB gets its own ``IBDefaults()`` when none is given.

        ``resubscribeOnDataLoss`` decides what happens when IBKR reports
        that it lost the session's subscriptions (notice 1101, "restored -
        data lost"). ib_async always resubscribes to the account updates
        and positions it keeps up. With True, the default, it also
        resubscribes to every live subscription (market data,
        tick-by-tick, depth, real-time and kept-up-to-date bars, scanners,
        PnL, the account summary) and re-requests the news bulletins and
        market data type the application set: each Ticker, bar list and
        PnL goes on updating. With False, the application's subscriptions
        stay as IBKR left them, and the application decides from the
        notice. Requests that were in flight, orders included, are never
        re-requested."""
        self.resubscribeOnDataLoss = resubscribeOnDataLoss
        self._createEvents()
        # Without ``defaults`` the Wrapper's field factory makes the IB's own.
        self.wrapper: Wrapper[EmptyT] = (
            Wrapper(self) if defaults is None else Wrapper(self, defaults=defaults)
        )
        self.client: Client[EmptyT] = Client(self.wrapper, self.wrapper.tally)
        self.errorEvent += self._onError
        self.client.apiEnd += self.disconnectedEvent
        self._logger = logging.getLogger("ib_async.ib")

    def _createEvents(self) -> None:
        self.connectedEvent = Event("connectedEvent")
        self.disconnectedEvent = Event("disconnectedEvent")
        self.updateEvent = Event("updateEvent")
        self.pendingTickersEvent = Event("pendingTickersEvent")
        self.barUpdateEvent = Event("barUpdateEvent")
        self.newOrderEvent = Event("newOrderEvent")
        self.orderModifyEvent = Event("orderModifyEvent")
        self.placeOrderEvent = Event("placeOrderEvent")
        self.cancelOrderEvent = Event("cancelOrderEvent")
        self.openOrderEvent = Event("openOrderEvent")
        self.orderStatusEvent = Event("orderStatusEvent")
        self.execDetailsEvent = Event("execDetailsEvent")
        self.commissionReportEvent = Event("commissionReportEvent")
        self.updatePortfolioEvent = Event("updatePortfolioEvent")
        self.positionEvent = Event("positionEvent")
        self.accountValueEvent = Event("accountValueEvent")
        self.accountSummaryEvent = Event("accountSummaryEvent")
        self.pnlEvent = Event("pnlEvent")
        self.pnlSingleEvent = Event("pnlSingleEvent")
        self.scannerDataEvent = Event("scannerDataEvent")
        self.tickNewsEvent = Event("tickNewsEvent")
        self.newsBulletinEvent = Event("newsBulletinEvent")
        self.rerouteMktDataReqEvent = Event("rerouteMktDataReqEvent")
        self.rerouteMktDepthReqEvent = Event("rerouteMktDepthReqEvent")
        self.wshMetaEvent = Event("wshMetaEvent")
        self.wshEvent = Event("wshEvent")
        self.errorEvent = Event("errorEvent")
        self.streamErrorEvent = Event("streamErrorEvent")
        self.timeoutEvent = Event("timeoutEvent")
        self.requestTimeoutEvent = Event("requestTimeoutEvent")

    def __del__(self) -> None:
        # ``__del__`` runs during garbage collection — exceptions
        # raised here are converted to ``unraisable`` warnings the
        # caller cannot catch. Swallow disconnect-time errors so a
        # GC'd never-fully-handshaken IB (the most common test shape)
        # does not pollute the warning stream and confuse pytest's
        # traceback rendering.
        with contextlib.suppress(Exception):
            self.disconnect()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, *_exc: type[BaseException] | BaseException | TracebackType | None
    ) -> None:
        self.disconnect()

    def __repr__(self) -> str:
        conn = (
            f"connected to {self.client.host}:"
            f"{self.client.port} clientId={self.client.clientId}"
            if self.client.isConnected()
            else "not connected"
        )
        return f"<{self.__class__.__qualname__} {conn}>"

    def connect(
        self,
        host: str = "127.0.0.1",
        port: int = 7497,
        clientId: ClientId = 1,
        timeout: float = 4,
        readonly: bool = False,
        account: str = "",
        raiseSyncErrors: bool = False,
        fetchFields: StartupFetch = StartupFetchALL,
    ) -> Self:
        """
        Connect to a running TWS or IB gateway application.
        After the connection is made the client is fully synchronized
        and ready to serve requests.

        This method is blocking.

        Args:
            host: Host name or IP address.
            port: Port number.
            clientId: ID number to use for this client; must be unique per
              connection. Setting clientId=0 will automatically merge manual
              TWS trading with this client.
            timeout: If establishing the connection takes longer than
              ``timeout`` seconds then the ``asyncio.TimeoutError`` exception
              is raised. Set to 0 to disable timeout.
            readonly: Set to ``True`` when API is in read-only mode.
            account: Main account to receive portfolio and account updates
                for (IBKR streams portfolio updates for one account at a
                time). Needed for :meth:`portfolio` when the login manages
                several accounts; with only one, that one is used.
            raiseSyncErrors: When ``True`` this will cause an initial
              sync request error to raise a `ConnectionError``.
              When ``False`` the error will only be logged at error level.
           fetchFields: By default, all account data is loaded and cached
              when a new connection is made. You can optionally disable all
              or some of the account attribute fetching during a connection
              using the StartupFetch field flags. See ``StartupFetch`` in ``ib.py``
              for member details. There is also StartupFetchNONE and StartupFetchALL
              as shorthand. Individual flag field members can be added or removed
              to the ``fetchFields`` parameter as needed.

        Open orders: connect reads the master client ID configured in TWS.
        If ``clientId`` matches it, connect loads every API client's open
        orders, since TWS also sends this client their updates. Otherwise
        it loads only its own.
        """
        return self._run(
            self.connectAsync(
                host,
                port,
                clientId,
                timeout,
                readonly,
                account,
                raiseSyncErrors,
                fetchFields,
            )
        )

    def disconnect(self) -> str | None:
        """
        Disconnect from a TWS or IB gateway application.
        This will clear all session state.
        """
        if not self.client.isConnected():
            return None

        stats = self.client.connectionStats()

        status = (
            f"Disconnecting from {self.client.host}:{self.client.port}, "
            f"{util.formatSI(stats.numBytesSent)}B sent "
            f"in {stats.numMsgSent} messages, "
            f"{util.formatSI(stats.numBytesRecv)}B received "
            f"in {stats.numMsgRecv} messages, "
            f"session time {util.formatSI(stats.duration)}s."
        )

        self._logger.info(status)

        # ``client.disconnect`` is the single voluntary teardown path:
        # it snapshots ``wasReady`` before flipping ``connState`` to
        # DISCONNECTED, closes the socket, then calls
        # ``wrapper.connectionClosed`` (which fails in-flight requests,
        # closes Subscriptions, transitions live trades to Disconnected, and
        # finally calls ``wrapper.reset``). Calling
        # ``wrapper.connectionClosed`` here as well would double-fire
        # ``globalErrorEvent`` and double-reset the wrapper because
        # ``client.disconnect`` reads ``wasReady`` BEFORE the wrapper
        # state is touched, so the second invocation still sees the
        # connection as ready and re-runs the teardown.
        self.client.disconnect()

        return status

    def isConnected(self) -> bool:
        """Is there an API connection to TWS or IB gateway?"""
        return self.client.isReady()

    def runtimeState(self) -> RuntimeState:
        """The client's state now, for metrics and debugging: the
        connection, the current connection's traffic and pacing, the
        requests waiting for an answer, the live subscriptions, and the
        counters totalled since this IB was created (see
        :mod:`ib_async.runtime`).

        Every part is frozen and read in one step, so the parts agree.
        Call it on the event loop's thread, as every IB method."""
        return RuntimeState(
            time=datetime.datetime.now(datetime.UTC),
            connection=self.client.connectionState(),
            transport=self.client.transportState(),
            requests=self.wrapper.requests.state(),
            subscriptions=self.wrapper.subscriptions.state(),
            counters=self.wrapper.tally.counters(),
        )

    def _onError(
        self, reqId: ReqId, errorCode: int, errorString: str, contract: Contract | None
    ) -> None:
        # 1101 "Connectivity between IB and TWS has been restored - data
        # lost": IBKR says market and account data subscriptions must be
        # requested again (see __init__'s resubscribeOnDataLoss).
        # 1102 "... data maintained": IBKR keeps them, and nothing is
        # requested (https://interactivebrokers.github.io/tws-api/message_codes.html).
        if errorCode == 1101:
            self.wrapper.restoreAfterDataLoss(self.resubscribeOnDataLoss)

    run = staticmethod(util.run)
    schedule = staticmethod(util.schedule)
    sleep = staticmethod(util.sleep)
    timeRange = staticmethod(util.timeRange)
    timeRangeAsync = staticmethod(util.timeRangeAsync)
    waitUntil = staticmethod(util.waitUntil)

    def _run(self, awaitable: Awaitable[_T]) -> _T:
        return util.run(awaitable, timeout=self.RequestTimeout)

    # Each ``req*Async`` method below opens a typed Request in its table on
    # ``self.wrapper.requests`` and sends the matching wire message. The
    # helpers below open a request on a new reqId, cancel a request with
    # IBKR when its awaiter finishes for any reason, start or join a
    # single-flight request, and wait with a timeout.

    def _reqIdRequest(
        self,
        table: RequestTable[_T, _R],
        *,
        contract: Contract | None = None,
        container: list[_R] | None = None,
    ) -> contextlib.AbstractContextManager[Request[_T, _R]]:
        """Allocate a new reqId and open a :class:`ReqIdKey` request in
        ``table`` for the block that sends it (see
        :meth:`RequestTable.sending`).

        Send the wire message in the block with ``request.reqId`` (read
        from the key, which a bust event may move), and await
        ``request.future`` after it."""
        return table.sending(
            ReqIdKey(self.client.getReqId()), contract=contract, container=container
        )

    def _withdraw(
        self, opened: Request[_T, _R], cancel: Callable[[ReqId], None]
    ) -> None:
        """End request ``opened`` and stop expecting any answer for it.

        Sends the wire ``cancel`` for its current reqId, unless the
        connection is gone or the request was already cancelled (for
        example by ``ib.cancelHeadTimeStamp``)."""
        if self.client.isConnected() and not opened.withdrawn:
            cancel(opened.reqId)
        self.wrapper.requests.withdraw(opened.key)

    @contextlib.contextmanager
    def _cancelling(
        self, opened: Request[_T, _R], cancel: Callable[[ReqId], None]
    ) -> Iterator[None]:
        """Call :meth:`_withdraw` on ``opened`` when the block exits,
        whether it was answered, refused, timed out or cancelled."""
        try:
            yield
        finally:
            self._withdraw(opened, cancel)

    def _abandonHistorical(self, opened: Request[_T, _R]) -> None:
        """Clean up historical data request ``opened`` after a timeout or
        cancellation.

        Withdraws it (see :meth:`_withdraw`) and closes its keepUpToDate
        subscription, if any, on its current reqId."""
        reqId = opened.reqId
        self._withdraw(opened, self.client.cancelHistoricalData)
        sub = self.wrapper.subscriptions.get_sub(reqId)
        if sub is not None:
            sub.close(send_cancel=False)

    def _startSingletonRequest(
        self,
        table: RequestTable[_T, _R],
        key: RequestKey,
        send: Callable[[], None],
        args: RequestArgs = (),
    ) -> asyncio.Future[_T]:
        """Open or join the single-flight request ``key`` in ``table`` and
        return this caller's future.

        Only the call that opens the request runs ``send()`` (the wire
        ``client.req*`` call). Concurrent callers join the in-flight
        request instead of sending a duplicate. Each caller has its own
        future, so one caller's timeout or cancel does not affect the
        others (see :meth:`RequestTable.share`).

        ``args`` are the arguments ``send`` sends that IBKR's answer does
        not echo. A caller with different ``args`` is refused, so it is
        not given the answer to a different request.

        If ``send()`` raises (e.g. the server is too old for the request,
        or there is no connection), the request is cancelled before the
        exception propagates, so no caller waits on a future that can
        never settle.
        """
        shared = table.share(key, args=args)
        if shared.isNew:
            try:
                send()
            except BaseException:
                self.wrapper.requests.cancel(key, "not sent", sent=False)
                raise
        return shared.future

    async def _awaitOrTimeout(
        self,
        future: Awaitable[_T],
        timeout: float,
        name: str,
        reqId: ReqId | None = None,
        contract: Contract | None = None,
    ) -> _T | None:
        """Await ``future`` for up to ``timeout`` seconds (0 means no
        timeout). Returns its result, or None after logging a timeout
        tagged with ``name`` and reporting it (:meth:`_timedOut`).

        A timeout cancels ``future``, which ends its request (for a
        single-flight request, once its last caller has left). A late wire
        callback then has nothing to settle.
        """
        try:
            return await asyncio.wait_for(future, timeout or None)
        except TimeoutError:
            self._logger.error(f"{name}: Timeout")
            self._timedOut(name, timeout, reqId, contract)
            return None

    def _timedOut(
        self,
        name: str,
        timeout: float,
        reqId: ReqId | None = None,
        contract: Contract | None = None,
    ) -> None:
        """Count a request whose time limit passed and emit
        ``requestTimeoutEvent``. The caller has ended the request; the
        call's result stays as it was."""
        self.wrapper.tally.requestsTimedOut += 1
        self.requestTimeoutEvent.emit(TimedOutRequest(name, timeout, reqId, contract))

    def waitOnUpdate(self, timeout: float = 0) -> bool:
        """
        Wait on any new update to arrive from the network.

        Args:
            timeout: Maximum time in seconds to wait.
                If 0 then no timeout is used.

        .. note::
            A loop with ``waitOnUpdate`` should not be used to harvest
            tick data from tickers, since some ticks can go missing.
            This happens when multiple updates occur almost simultaneously;
            The ticks from the first update are then cleared.
            Use events instead to prevent this.

        Returns:
            ``True`` if not timed-out, ``False`` otherwise.
        """
        if timeout:
            try:
                util.run(asyncio.wait_for(self.updateEvent, timeout))
            except TimeoutError:
                return False
        else:
            util.run(self.updateEvent)

        return True

    def loopUntil(
        self, condition: Callable[[], _T] | None = None, timeout: float = 0
    ) -> Iterator[_T | bool | None]:
        """
        Iterate until condition is met, with optional timeout in seconds.
        The yielded value is that of the condition or False when timed out.

        Args:
            condition: Predicate function that is tested after every network
            update.
            timeout: Maximum time in seconds to wait.
                If 0 then no timeout is used.
        """
        endTime = time.time() + timeout
        while True:
            test = condition and condition()
            if test:
                yield test
                return

            if timeout and time.time() > endTime:
                yield False
                return

            yield test

            self.waitOnUpdate(endTime - time.time() if timeout else 0)

    def setTimeout(self, timeout: float = 60) -> None:
        """
        Set a timeout for receiving messages from TWS/IBG, emitting
        ``timeoutEvent`` if there is no incoming data for too long.

        The timeout fires once per connected session but can be set again
        after firing or after a reconnect.

        Args:
            timeout: Timeout in seconds.
        """
        self.wrapper.setTimeout(timeout)

    def managedAccounts(self) -> list[str]:
        """List of account names."""
        return list(self.wrapper.accounts)

    def accountValues(self, account: str = "") -> list[AccountValue]:
        """
        List of account values for the given account,
        or of all accounts if account is left blank.

        Args:
            account: If specified, filter for this account name.
        """
        if account:
            return [
                v for v in self.wrapper.accountValues.values() if v.account == account
            ]

        return list(self.wrapper.accountValues.values())

    def accountSummary(self, account: str = "") -> list[AccountValue]:
        """
        List of account values for the given account,
        or of all accounts if account is left blank.

        The first call subscribes to IBKR's account summary and blocks
        until it is in; IBKR then keeps it up to date (it sends changes
        every three minutes), and later calls return at once. The
        subscription is one per connection and lasts until
        :meth:`cancelAccountSummary` or a disconnect. :meth:`accountValues`
        needs no subscription of its own: connect keeps those values up to
        date.

        Args:
            account: If specified, filter for this account name.
        """
        return self._run(self.accountSummaryAsync(account))

    def portfolio(self, account: str = "") -> list[PortfolioItem]:
        """
        List of portfolio items for the given account,
        or of all retrieved portfolio items if account is left blank.

        IBKR sends portfolio items for one account at a time: the account
        given to :meth:`connect`, the only managed account, or the one last
        passed to :meth:`reqAccountUpdates`. With several managed accounts
        and none chosen, this stays empty; :meth:`positions` covers every
        account.

        Args:
            account: If specified, filter for this account name.
        """
        if account:
            return list(self.wrapper.portfolio[account].values())

        return [v for d in self.wrapper.portfolio.values() for v in d.values()]

    def _accountForUpdates(
        self, account: str, accounts: list[str], fetchFields: StartupFetch
    ) -> str:
        """Pick the account that connect subscribes to for portfolio and
        account updates.

        Returns the given account, else the only managed account, else "".
        IBKR streams portfolio updates for one account at a time, so with
        several accounts and none chosen, :meth:`portfolio` stays empty.
        In that case, if connect fetches account updates, log a message
        explaining why."""
        if account:
            return account
        if len(accounts) == 1:
            return accounts[0]
        if accounts and fetchFields & StartupFetch.ACCOUNT_UPDATES:
            self._logger.info(
                f"{len(accounts)} managed accounts and none chosen: "
                "portfolio() stays empty, since IBKR sends portfolio updates "
                "for one account at a time; choose one with "
                "connect(account=...) or reqAccountUpdates(account)"
            )
        return ""

    def positions(self, account: str = "") -> list[Position]:
        """
        List of positions for the given account,
        or of all accounts if account is left blank.

        Args:
            account: If specified, filter for this account name.
        """
        if account:
            return list(self.wrapper.positions[account].values())

        return [v for d in self.wrapper.positions.values() for v in d.values()]

    def pnl(self, account: str = "", modelCode: str = "") -> list[PnL]:
        """
        List of subscribed :class:`.PnL` objects (profit and loss),
        optionally filtered by account and/or modelCode.

        The :class:`.PnL` objects are kept live updated.

        Args:
            account: If specified, filter for this account name.
            modelCode: If specified, filter for this account model.
        """
        return [
            sub.pnl
            for sub in self.wrapper.subscriptions.pnl_subs()
            if (not account or sub.account == account)
            and (not modelCode or sub.modelCode == modelCode)
        ]

    def pnlSingle(
        self, account: str = "", modelCode: str = "", conId: ConId = 0
    ) -> list[PnLSingle]:
        """
        List of subscribed :class:`.PnLSingle` objects (profit and loss for
        single positions).

        The :class:`.PnLSingle` objects are kept live updated.

        Args:
            account: If specified, filter for this account name.
            modelCode: If specified, filter for this account model.
            conId: If specified, filter for this contract ID.
        """
        return [
            sub.pnlSingle
            for sub in self.wrapper.subscriptions.pnl_single_subs()
            if (not account or sub.account == account)
            and (not modelCode or sub.modelCode == modelCode)
            and (not conId or sub.conId == conId)
        ]

    def tradeForOrderId(self, orderId: OrderId) -> Trade | None:
        """Return this client's :class:`Trade` for ``orderId``, or ``None``.

        Mirrors the lookup :meth:`Wrapper.error` performs internally.
        Trades are never evicted, so a ``None`` here is positive evidence
        that ``orderId`` is not an order id of ours.
        """
        return self.wrapper.trades.get((self.wrapper.clientId, orderId))

    def trades(self) -> list[Trade]:
        """List of all order trades from this session."""
        return list(self.wrapper.trades.values())

    def openTrades(self) -> list[Trade]:
        """List of all open order trades."""
        return [
            v
            for v in self.wrapper.trades.values()
            if v.orderStatus.status not in OrderStatus.DoneStates
        ]

    def orders(self) -> list[Order]:
        """List of all orders from this session."""
        return [trade.order for trade in self.wrapper.trades.values()]

    def openOrders(self) -> list[Order]:
        """List of all open orders."""
        return [
            trade.order
            for trade in self.wrapper.trades.values()
            if trade.orderStatus.status not in OrderStatus.DoneStates
        ]

    def fills(self) -> list[Fill]:
        """List of all fills from this session."""
        return list(self.wrapper.fills.values())

    def executions(self) -> list[Execution]:
        """List of all executions from this session."""
        return [fill.execution for fill in self.wrapper.fills.values()]

    def ticker(self, contract: Contract) -> Ticker[EmptyT] | None:
        """
        The live Ticker of the instrument, or None if no stream feeds it.

        The streams on one instrument (:meth:`reqMktData`,
        :meth:`reqTickByTickData`, :meth:`reqMktDepth`) share a Ticker
        while any of them runs. When one ends and others go on, the
        fields only it filled are cleared. When the last ends (a cancel,
        an error that ends it, a disconnect), the Ticker ends: its
        ``updateEvent`` is done, it keeps its last values for whoever
        holds it, and the next stream for the instrument gets a new
        Ticker. Snapshots have Tickers of their own and are not found
        here.

        Any qualified Contract for the instrument finds it (by conId; a bag
        by its legs in their order). The Ticker may not be ready yet if
        called directly after :meth:`.reqMktData`.

        Args:
            contract: Contract to get ticker for.
        """
        return self.wrapper.subscriptions.ticker_for_contract(contract)

    def tickers(self) -> list[Ticker[EmptyT]]:
        """The live Tickers: those a stream feeds (see :meth:`ticker`)."""
        return self.wrapper.subscriptions.pooled_tickers()

    def pendingTickers(self) -> list[Ticker[EmptyT]]:
        """Get a list of all tickers that have pending ticks or domTicks."""
        return list(self.wrapper.pendingTickers)

    def realtimeBars(self) -> list[BarDataList | RealTimeBarList]:
        """
        Get a list of all live updated bars. These can be 5 second realtime
        bars or live updated historical bars.
        """
        result: list[BarDataList | RealTimeBarList] = [
            sub.bars for sub in self.wrapper.subscriptions.subs_of_type(RealTimeBarsSub)
        ]
        result.extend(
            [
                sub.bars
                for sub in self.wrapper.subscriptions.subs_of_type(HistoricalBarsSub)
            ]
        )
        return result

    def streams(self, contract: Contract | None = None) -> dict[ReqId, Stream]:
        """Every live stream (market data, snapshots, tick-by-tick, market
        depth, real-time and kept-up-to-date bars, scanners, PnL), keyed by
        the reqId IBKR knows it by. Each is its own
        :mod:`ib_async.streams` type.

        With ``contract``, only the streams on that instrument, matched as
        market data is: by conId, a bag by its legs, an unqualified
        contract by its fields. Any Contract object for the instrument
        finds them, such as ``ticker.contract`` or a fresh one."""
        return self.wrapper.subscriptions.streams(contract)

    def stream(self, reqId: ReqId) -> Stream | None:
        """The live :class:`.Stream` IBKR knows by ``reqId``, or None.

        For code that handles raw wrapper callbacks, which carry only a
        reqId, and for matching TWS's API log. Orders share the id space:
        :meth:`tradeForOrderId` answers for an order. A stream requested again
        under a new reqId (after a bust event or notice 1101) is found under
        the new one, so look it up rather than keeping the reqId. An error that ends a stream
        removes it before ``errorEvent`` fires: ``streamErrorEvent`` carries
        the stream instead."""
        sub = self.wrapper.subscriptions.get_sub(reqId)
        return None if sub is None else sub.stream()

    def newsTicks(self) -> list[NewsTick]:
        """
        List of ticks with headline news.
        The article itself can be retrieved with :meth:`.reqNewsArticle`.
        """
        return self.wrapper.newsTicks

    def newsBulletins(self) -> list[NewsBulletin]:
        """List of IB news bulletins."""
        return list(self.wrapper.msgId2NewsBulletin.values())

    def reqTickers(
        self, *contracts: Contract, regulatorySnapshot: bool = False
    ) -> list[Ticker[EmptyT]]:
        """
        Request and return a list of snapshot tickers.
        The list is returned when all tickers are ready.

        This method is blocking.

        Args:
            contracts: Contracts to get tickers for.
            regulatorySnapshot: Request NBBO snapshots (may incur a fee).
        """
        return self._run(
            self.reqTickersAsync(*contracts, regulatorySnapshot=regulatorySnapshot)
        )

    def qualifyContracts(self, *contracts: Contract) -> list[Contract | None]:
        """
        Fully qualify the given contracts in-place. This will fill in
        the missing fields in the contract, especially the conId.

        Returns one entry per contract, in order: the contract itself,
        filled in, or None when IBKR knows no such contract or several.
        Of several replies, only those of the contract's secType count,
        if it has one. A contract asked for on SMART keeps SMART.

        This method is blocking.

        Args:
            contracts: Contracts to qualify.
        """
        return self._run(self.qualifyContractsAsync(*contracts))

    def qualifyContractDetails(
        self, *contracts: Contract
    ) -> list[ContractDetails | None]:
        """
        Qualify the given contracts in place, as :meth:`qualifyContracts`
        does, and return the details each was qualified from, in one
        request per contract.

        Returns one entry per contract, in order: its ContractDetails,
        whose ``contract`` is the given contract, filled in; or None when
        IBKR knows no such contract or several.

        This method is blocking.

        Args:
            contracts: Contracts to qualify.
        """
        return self._run(self.qualifyContractDetailsAsync(*contracts))

    def bracketOrder(
        self,
        action: Action | str,
        quantity: float,
        limitPrice: float,
        takeProfitPrice: float,
        stopLossPrice: float,
        *,
        algo: Algo | None = None,
        routing: Routing | None = None,
        adjust: Adjustment | None = None,
        **kwargs: OrderValue,
    ) -> BracketOrder:
        """
        Create a limit order that is bracketed by a take-profit order and
        a stop-loss order. Submit the bracket like:

        .. code-block:: python

            for o in bracket:
                ib.placeOrder(contract, o)

        https://interactivebrokers.github.io/tws-api/bracket_order.html

        Args:
            action: An :class:`.Action`, such as 'BUY' or 'SELL'.
            quantity: Size of order.
            limitPrice: Limit price of entry order.
            takeProfitPrice: Limit price of profit order.
            stopLossPrice: Stop price of loss order.
        """
        if action not in ("BUY", "SELL"):
            raise ValueError(f"action must be 'BUY' or 'SELL', got {action!r}")
        reverseAction = "BUY" if action == "SELL" else "SELL"
        parent = LimitOrder(
            action,
            quantity,
            limitPrice,
            orderId=self.client.getReqId(),
            transmit=False,
            algo=algo,
            routing=routing,
            adjust=adjust,
            **kwargs,
        )
        takeProfit = LimitOrder(
            reverseAction,
            quantity,
            takeProfitPrice,
            orderId=self.client.getReqId(),
            transmit=False,
            parentId=parent.orderId,
            algo=algo,
            routing=routing,
            adjust=adjust,
            **kwargs,
        )
        stopLoss = StopOrder(
            reverseAction,
            quantity,
            stopLossPrice,
            orderId=self.client.getReqId(),
            transmit=True,
            parentId=parent.orderId,
            algo=algo,
            routing=routing,
            adjust=adjust,
            **kwargs,
        )

        return BracketOrder(parent, takeProfit, stopLoss)

    @staticmethod
    def oneCancelsAll(
        orders: list[Order], ocaGroup: str, ocaType: OcaType | int
    ) -> list[Order]:
        """
        Place the trades in the same One Cancels All (OCA) group.

        https://interactivebrokers.github.io/tws-api/oca.html

        Args:
            orders: The orders that are to be placed together.
            ocaGroup: The group's name, the same for each order.
            ocaType: An :class:`.OcaType`: what a fill does to the others.
        """
        for o in orders:
            o.ocaGroup = ocaGroup
            o.ocaType = ocaType
        return orders

    def whatIfOrder(self, contract: Contract, order: Order) -> OrderState:
        """
        Retrieve commission and margin impact without actually
        placing the order. The given order will not be modified in any way.

        This method is blocking.

        A preview the broker refuses answers an OrderState with
        `whatIfRefused` True and the broker's `whatIfErrorCode` /
        `whatIfErrorString` (unless `RaiseRequestErrors` is set, which
        raises RequestError as for every other request).

        Args:
            contract: Contract to test.
            order: Order to test.
        """
        return self._run(self.whatIfOrderAsync(contract, order))

    def placeOrder(self, contract: Contract, order: Order) -> Trade:
        """
        Place a new order or modify an existing order.
        Returns a Trade that is kept live updated with
        status changes, fills, etc.

        Args:
            contract: Contract to use for order.
            order: The order to be placed.

        Raises:
            ValueError: ``includeEarly`` or ``conditionsIncludeEarly`` is
                set and the server version is older than 228, which has
                no field for them. Nothing is sent.
        """
        orderId = order.orderId or self.client.getReqId()
        self.client.placeOrder(orderId, contract, order)
        now = datetime.datetime.now(self.wrapper.defaultTimezone)
        key = self.wrapper.orderKey(self.wrapper.clientId, orderId, order.permId)
        trade = self.wrapper.trades.get(key)
        if trade:
            # this is a modification of an existing order; TWS decides
            # whether a finished order can still be modified and reports
            # a rejection through the usual error path
            if trade.orderStatus.status in OrderStatus.DoneStates:
                self._logger.warning(
                    "Modifying order %s that is already %s",
                    orderId,
                    trade.orderStatus.status,
                )
            logEntry = TradeLogEntry(now, trade.orderStatus.status, "Modify")
            trade.log.append(logEntry)
            trade.modified = True
            trade.modifyUnconfirmed = trade.serverOrder is not None
            self._logger.info(f"placeOrder: Modify order {trade}")
            trade.modifyEvent.emit(trade)
            self.orderModifyEvent.emit(trade)
        else:
            # this is a new order
            order.clientId = self.wrapper.clientId
            order.orderId = orderId
            orderStatus = OrderStatus(orderId=orderId, status=OrderStatus.PendingSubmit)
            logEntry = TradeLogEntry(now, orderStatus.status)
            trade = Trade(contract, order, orderStatus, [], [logEntry])
            self.wrapper.trades[key] = trade
            self._logger.info(f"placeOrder: New order {trade}")
            self.newOrderEvent.emit(trade)

        self.placeOrderEvent.emit(trade, order)
        return trade

    def cancelOrder(
        self,
        order: Order,
        manualCancelOrderTime: str = "",
        orderCancel: OrderCancel | None = None,
    ) -> Trade | None:
        """
        Cancel the order and return the Trade it belongs to.

        The cancel is always sent, and TWS decides whether the order can
        still be cancelled. A trade that is done keeps its status until TWS
        reports another: an Inactive order becomes Cancelled when TWS
        confirms the cancel, and a Filled one stays Filled.

        Args:
            order: The order to be canceled.
            manualCancelOrderTime: For audit trail. Convenience kwarg —
                ignored if ``orderCancel`` is also supplied.
            orderCancel: Full ``OrderCancel`` envelope carrying CME
                tagging fields (``manualOrderCancelTime``,
                ``extOperator``, ``manualOrderIndicator``), required
                for compliant cancels.
        """
        if orderCancel is None and manualCancelOrderTime:
            orderCancel = OrderCancel(manualOrderCancelTime=manualCancelOrderTime)
        self.client.cancelOrder(order.orderId, orderCancel)
        now = datetime.datetime.now(self.wrapper.defaultTimezone)
        key = self.wrapper.orderKey(order.clientId, order.orderId, order.permId)
        trade = self.wrapper.trades.get(key)
        if trade:
            if not trade.isDone():
                status = trade.orderStatus.status
                if status == OrderStatus.PendingSubmit and not order.transmit:
                    newStatus = OrderStatus.Cancelled
                else:
                    newStatus = OrderStatus.PendingCancel

                logEntry = TradeLogEntry(now, newStatus)
                trade.log.append(logEntry)
                trade.orderStatus.status = newStatus
                self._logger.info(f"cancelOrder: {trade}")
                trade.cancelEvent.emit(trade)
                trade.statusEvent.emit(trade)
                self.cancelOrderEvent.emit(trade)
                self.orderStatusEvent.emit(trade)
                if newStatus == OrderStatus.Cancelled:
                    trade.cancelledEvent.emit(trade)
        else:
            self._logger.error(f"cancelOrder: Unknown orderId {order.orderId}")

        return trade

    def reqGlobalCancel(self, orderCancel: OrderCancel | None = None) -> None:
        """
        Cancel all active trades including those placed by other
        clients or TWS/IB gateway.

        Args:
            orderCancel: Optional ``OrderCancel`` envelope carrying
                CME-tagging fields (``extOperator``,
                ``manualOrderIndicator``), required for compliant
                global cancels.
        """
        self.client.reqGlobalCancel(orderCancel)
        self._logger.info("reqGlobalCancel")

    def reqCurrentTime(self) -> datetime.datetime:
        """
        Request TWS current time.

        This method is blocking.
        """
        return self._run(self.reqCurrentTimeAsync())

    def reqIds(self) -> OrderId:
        """
        Ask TWS for its next valid order id and reserve an order id for
        this client from it.

        TWS answers with the lowest order id it accepts from this client
        now, after any ids it has bound itself. The answer raises this
        client's id sequence, which order ids and request ids share, to
        at least that id, and the id returned is taken from the sequence:
        at least TWS's answer, and never given to another order or
        request of this session. Each call reserves a new id, as
        ``client.getReqId()`` does. :meth:`placeOrder` assigns ids itself,
        so this is for an application that keeps its own order ids.

        This method is blocking.
        """
        return self._run(self.reqIdsAsync())

    def reqAccountUpdates(self, account: str = "") -> None:
        """
        This is called at startup - no need to call again.

        Request account and portfolio values of the account
        and keep updated. Returns when both account values and portfolio
        are filled.

        This method is blocking.

        Args:
            account: If specified, filter for this account name.
        """
        self._run(self.reqAccountUpdatesAsync(account))

    def reqAccountUpdatesMulti(self, account: str = "", modelCode: str = "") -> None:
        """
        It is recommended to use :meth:`.accountValues` instead.

        Request account values of multiple accounts and keep updated.

        This method is blocking.

        Args:
            account: If specified, filter for this account name.
            modelCode: If specified, filter for this account model.
        """
        self._run(self.reqAccountUpdatesMultiAsync(account, modelCode))

    def reqAccountSummary(self) -> None:
        """
        It is recommended to use :meth:`.accountSummary` instead.

        Subscribe to the account summary of all accounts, which IBKR keeps
        up to date until :meth:`cancelAccountSummary`. Returns when the
        summary is filled.

        IBKR allows two account summary subscriptions at a time; this
        connection holds at most one. A call while one is live cancels it
        and subscribes again, for a fresh summary.

        This method is blocking.
        """
        self._run(self.reqAccountSummaryAsync())

    def cancelAccountSummary(self) -> None:
        """Cancel the account summary subscription, if one is live. The
        values stay in :meth:`accountSummary` without updates until its
        next call, which subscribes again."""
        held = self.wrapper.subscriptions.account_summary()
        if held is not None:
            held.close()

    def reqAutoOpenOrders(self, autoBind: bool = True) -> None:
        """
        Bind manual TWS orders so that they can be managed from this client.
        The clientId must be 0 and the TWS API setting "Use negative numbers
        to bind automatic orders" must be checked.

        This request is automatically called when clientId=0.

        https://interactivebrokers.github.io/tws-api/open_orders.html
        https://interactivebrokers.github.io/tws-api/modifying_orders.html

        Args:
            autoBind: Set binding on or off.
        """
        self.client.reqAutoOpenOrders(autoBind)

    def reqOpenOrders(self) -> list[Trade]:
        """
        Request and return a list of open orders.

        This method can give stale information where a new open order is not
        reported or an already filled or cancelled order is reported as open.
        It is recommended to use the more reliable and much faster
        :meth:`.openTrades` or :meth:`.openOrders` methods instead.

        Since TWS API 10.48 the response also includes deactivated
        orders: parked at IBKR, not executing until transmitted again.
        ``trade.order.deactivate`` is True for those.

        This method is blocking.
        """
        return self._run(self.reqOpenOrdersAsync())

    def reqAllOpenOrders(self) -> list[Trade]:
        """
        Request and return a list of all open orders over all clients.
        Note that the orders of other clients will not be kept in sync,
        use the master clientId mechanism instead to see other
        client's orders that are kept in sync. As with
        :meth:`.reqOpenOrders`, deactivated orders are included and
        carry ``trade.order.deactivate == True``.
        """
        return self._run(self.reqAllOpenOrdersAsync())

    def reqCompletedOrders(self, apiOnly: bool) -> list[Trade]:
        """
        Request and return a list of completed trades.

        Args:
            apiOnly: Request only API orders (not manually placed TWS orders).
        """
        return self._run(self.reqCompletedOrdersAsync(apiOnly))

    def reqExecutions(self, execFilter: ExecutionFilter | None = None) -> list[Fill]:
        """
        It is recommended to use :meth:`.fills`  or
        :meth:`.executions` instead.

        Request and return a list of fills.

        This method is blocking.

        Args:
            execFilter: If specified, return executions that match the filter.
        """
        return self._run(self.reqExecutionsAsync(execFilter))

    def reqPositions(self) -> list[Position]:
        """
        It is recommended to use :meth:`.positions` instead.

        Request and return a list of positions for all accounts.

        This method is blocking.
        """
        return self._run(self.reqPositionsAsync())

    def reqPositionsMulti(
        self, account: str = "", modelCode: str = ""
    ) -> list[Position]:
        """
        Request and return the positions of an account and/or model (for
        financial advisors), each with its ``modelCode``.

        Unlike :meth:`.positions`, a position here can be one model's share
        of an account's position; these are not added to :meth:`.positions`.

        This method is blocking.

        Args:
            account: If specified, the positions of this account or advisor group.
            modelCode: If specified, the positions of this model.
        """
        return self._run(self.reqPositionsMultiAsync(account, modelCode))

    def reqPnL(self, account: str, modelCode: str = "") -> PnL:
        """
        Start a subscription for profit and loss events.

        Returns a :class:`.PnL` object that is kept live updated.
        The result can also be queried from :meth:`.pnl`.

        https://interactivebrokers.github.io/tws-api/pnl.html

        Args:
            account: Subscribe to this account.
            modelCode: If specified, filter for this account model.
        """
        # Silent dedupe: a second reqPnL for the same (account, modelCode)
        # returns the existing PnL instead of asserting (the previous
        # behavior crashed callers that retried after a transient error).
        existing = self.wrapper.subscriptions.get_pnl(account, modelCode)
        if existing is not None:
            return existing.pnl

        reqId = self.client.getReqId()
        pnl = PnL(account, modelCode)
        sub = PnLSub(
            reqId=reqId,
            contract=Contract(),  # PnL is not contract-bound
            pnl=pnl,
            account=account,
            modelCode=modelCode,
        )
        with self.wrapper.subscriptions.sending(sub):
            sub._send(self.client)
        return pnl

    def cancelPnL(self, account: str, modelCode: str = "") -> None:
        """
        Cancel PnL subscription.

        Args:
            account: Cancel for this account.
            modelCode: If specified, cancel for this account model.
        """
        sub = self.wrapper.subscriptions.get_pnl(account, modelCode)
        if sub is None:
            self._logger.error(
                f"cancelPnL: No subscription for account {account}, "
                f"modelCode {modelCode}"
            )
            return
        sub.close()  # sends cancelPnL(reqId) and unregisters

    def reqPnLSingle(self, account: str, modelCode: str, conId: ConId) -> PnLSingle:
        """
        Start a subscription for profit and loss events for single positions.

        Returns a :class:`.PnLSingle` object that is kept live updated.
        The result can also be queried from :meth:`.pnlSingle`.

        https://interactivebrokers.github.io/tws-api/pnl.html

        Args:
            account: Subscribe to this account.
            modelCode: Filter for this account model.
            conId: Filter for this contract ID.
        """
        # Silent dedupe: same shape as reqPnL.
        existing = self.wrapper.subscriptions.get_pnl_single(account, modelCode, conId)
        if existing is not None:
            return existing.pnlSingle

        reqId = self.client.getReqId()
        pnlSingle = PnLSingle(account, modelCode, conId)
        sub = PnLSingleSub(
            reqId=reqId,
            contract=Contract(conId=conId),
            pnlSingle=pnlSingle,
            account=account,
            modelCode=modelCode,
            conId=conId,
        )
        with self.wrapper.subscriptions.sending(sub):
            sub._send(self.client)
        return pnlSingle

    def cancelPnLSingle(self, account: str, modelCode: str, conId: ConId) -> None:
        """
        Cancel PnLSingle subscription for the given account, modelCode
        and conId.

        Args:
            account: Cancel for this account name.
            modelCode: Cancel for this account model.
            conId: Cancel for this contract ID.
        """
        sub = self.wrapper.subscriptions.get_pnl_single(account, modelCode, conId)
        if sub is None:
            self._logger.error(
                "cancelPnLSingle: No subscription for "
                f"account {account}, modelCode {modelCode}, conId {conId}"
            )
            return
        sub.close()

    def reqContractDetails(self, contract: Contract) -> list[ContractDetails]:
        """
        Get a list of contract details that match the given contract.
        If the returned list is empty then the contract is not known;
        If the list has multiple values then the contract is ambiguous.

        The fully qualified contract is available in the
        ContractDetails.contract attribute.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/contract_details.html

        Args:
            contract: The contract to get details for.
        """
        return self._run(self.reqContractDetailsAsync(contract))

    def reqMatchingSymbols(self, pattern: str) -> list[ContractDescription] | None:
        """
        Request contract descriptions of contracts that match a pattern.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/matching_symbols.html

        Args:
            pattern: The first few letters of the ticker symbol, or for
                longer strings a character sequence matching a word in
                the security name.
        """
        return self._run(self.reqMatchingSymbolsAsync(pattern))

    def reqMarketRule(self, marketRuleId: int) -> list[PriceIncrement] | None:
        """
        Request price increments rule.

        https://interactivebrokers.github.io/tws-api/minimum_increment.html

        Args:
            marketRuleId: ID of market rule.
                The market rule IDs for a contract can be obtained
                via :meth:`.reqContractDetails` from
                :class:`.ContractDetails`.marketRuleIds,
                which contains a comma separated string of market rule IDs.
        """
        return self._run(self.reqMarketRuleAsync(marketRuleId))

    def reqRealTimeBars(
        self,
        contract: Contract,
        barSize: int,
        whatToShow: RealTimeBarsData,
        useRTH: bool,
        realTimeBarsOptions: Sequence[TagValue] = (),
    ) -> RealTimeBarList:
        """
        Request realtime 5 second bars.

        https://interactivebrokers.github.io/tws-api/realtime_bars.html

        Args:
            contract: Contract of interest.
            barSize: Must be 5.
            whatToShow: The data the bars are built from: one of
                :data:`~ib_async.datarequests.RealTimeBarsData`, as a string
                or a :class:`~ib_async.datarequests.WhatToShow`.
            useRTH: If True then only show data from within Regular
                Trading Hours, if False then show all data.
            realTimeBarsOptions: Unknown.
        """
        realTimeBarsOptions = _tagValueList(realTimeBarsOptions)
        reqId = self.client.getReqId()
        bars = RealTimeBarList()
        bars.reqId = reqId
        bars.contract = contract
        bars.barSize = barSize
        bars.whatToShow = whatToShow
        bars.useRTH = useRTH
        bars.realTimeBarsOptions = realTimeBarsOptions or []
        sub = RealTimeBarsSub(reqId=reqId, contract=contract, bars=bars)
        with self.wrapper.subscriptions.sending(sub):
            sub._send(self.client)
        return bars

    def cancelRealTimeBars(self, bars: RealTimeBarList) -> None:
        """
        Cancel the realtime bars subscription.

        Args:
            bars: The bar list that was obtained from ``reqRealTimeBars``.
        """
        sub = self.wrapper.subscriptions.get_sub(bars.reqId)
        if sub is None:
            self._logger.error(
                f"cancelRealTimeBars: No subscription for reqId {bars.reqId}"
            )
            return
        sub.close()  # sends cancelRealTimeBars(reqId) + sets bars done

    def reqHistoricalData(
        self,
        contract: Contract,
        endDateTime: datetime.datetime | datetime.date | str | None,
        durationStr: str,
        barSizeSetting: BarSizeSetting,
        whatToShow: HistoricalData,
        useRTH: bool,
        formatDate: int = 1,
        keepUpToDate: bool = False,
        chartOptions: Sequence[TagValue] = (),
        timeout: float = 60,
    ) -> BarDataList:
        """
        Request historical bar data.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/historical_bars.html

        Args:
            contract: Contract of interest.
            endDateTime: Can be set to '' to indicate the current time,
                or it can be given as a datetime.date or datetime.datetime,
                or it can be given as a string in 'yyyyMMdd HH:mm:ss' format.
                If no timezone is given then the TWS login timezone is used.
            durationStr: Time span of all the bars: a positive whole
                number, a space and a unit
                (:class:`~ib_async.datarequests.DurationUnit`), such as
                '60 S', '30 D', '13 W', '6 M', '10 Y'. Anything else raises
                ValueError before the request is sent.
            barSizeSetting: Time period of one bar: one of
                :data:`~ib_async.datarequests.BarSizeSetting`, as a string
                or a :class:`~ib_async.datarequests.BarSize`.
            whatToShow: The data the bars are built from: one of
                :data:`~ib_async.datarequests.HistoricalData`, as a string
                or a :class:`~ib_async.datarequests.WhatToShow`. For
                'SCHEDULE' use :meth:`.reqHistoricalSchedule`.
            useRTH: If True then only show data from within Regular
                Trading Hours, if False then show all data.
            formatDate: For an intraday request setting to 2 will cause
                the returned date fields to be timezone-aware
                datetime.datetime with UTC timezone, instead of local timezone
                as used by TWS. Setting to 3 makes TWS drop the year from
                every bar timestamp; the year is recovered from the
                response bounds once the whole series has arrived.
            keepUpToDate: If True then a realtime subscription is started
                to keep the bars updated; ``endDateTime`` must be set
                empty ('') then.
            chartOptions: Unknown.
            timeout: Timeout in seconds after which to cancel the request
                and return an empty bar series. Set to ``0`` to wait
                indefinitely.
        """
        chartOptions = _tagValueList(chartOptions)
        return self._run(
            self.reqHistoricalDataAsync(
                contract,
                endDateTime,
                durationStr,
                barSizeSetting,
                whatToShow,
                useRTH,
                formatDate,
                keepUpToDate,
                chartOptions,
                timeout,
            )
        )

    def cancelHistoricalData(self, bars: BarDataList) -> None:
        """
        Cancel the update subscription for the historical bars.

        Args:
            bars: The bar list that was obtained from ``reqHistoricalData``
                with a keepUpToDate subscription.

        """
        sub = self.wrapper.subscriptions.get_sub(bars.reqId)
        if sub is None:
            self._logger.error(
                f"cancelHistoricalData: No subscription for reqId {bars.reqId}"
            )
            return
        sub.close()  # sends cancelHistoricalData(reqId) + sets bars done
        # a request still filling the bars (after a bust event) ends too
        self.wrapper.requests.withdraw(ReqIdKey(bars.reqId))

    def reqHistoricalSchedule(
        self,
        contract: Contract,
        numDays: int | str,
        endDateTime: datetime.datetime | datetime.date | str | None = "",
        useRTH: bool = True,
        barSizeSetting: BarSizeSetting = "1 day",
        formatDate: int = 1,
        chartOptions: list[TagValue] | None = None,
        timeout: float = 60,
    ) -> HistoricalSchedule:
        """
        Request historical schedule.

        This method is blocking.

        Args:
            contract: Contract of interest.
            numDays: Span of the schedule. An int is a number of days and is
                sent as IBKR's ``'<n> D'`` duration; a str is the duration
                itself, checked as ``durationStr`` of
                :meth:`reqHistoricalData` is, so any unit IBKR accepts can
                be requested directly — ``'2 W'``, ``'6 M'``, ``'1 Y'``.
                IBKR caps a request at one year and rejects a day count
                beyond that, which is only expressible through the str form.
            endDateTime: Can be set to '' to indicate the current time,
                or it can be given as a datetime.date or datetime.datetime,
                or it can be given as a string in 'yyyyMMdd HH:mm:ss' format.
                If no timezone is given then the TWS login timezone is used.
            useRTH: If True then show schedule for Regular Trading Hours,
                if False then for extended hours.
            barSizeSetting: Bar size the schedule is built against, one of
                :data:`~ib_async.datarequests.BarSizeSetting`. IBKR returns
                schedules only on '1 day' bars, the default.
            formatDate: Date format IBKR stamps on the returned schedule
                strings. :class:`.HistoricalSchedule` carries them
                unparsed, so this passes straight through.
            chartOptions: Unknown.
            timeout: Timeout in seconds after which to cancel the request
                and return an empty schedule. Set to ``0`` to wait
                indefinitely.
        """
        return self._run(
            self.reqHistoricalScheduleAsync(
                contract,
                numDays,
                endDateTime,
                useRTH,
                barSizeSetting,
                formatDate,
                chartOptions,
                timeout,
            )
        )

    def reqHistoricalTicks(
        self,
        contract: Contract,
        startDateTime: str | datetime.date,
        endDateTime: str | datetime.date,
        numberOfTicks: int,
        whatToShow: HistoricalTicksData,
        useRth: bool,
        ignoreSize: bool = False,
        miscOptions: Sequence[TagValue] = (),
    ) -> HistoricalTicks:
        """
        Request historical ticks. The time resolution of the ticks
        is one second.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/historical_time_and_sales.html

        Args:
            contract: Contract to query.
            startDateTime: Can be given as a datetime.date or
                datetime.datetime, or it can be given as a string in
                'yyyyMMdd HH:mm:ss' format.
                If no timezone is given then the TWS login timezone is used.
            endDateTime: One of ``startDateTime`` or ``endDateTime`` can
                be given, the other must be blank.
            numberOfTicks: Number of ticks to request (1000 max). The actual
                result can contain a bit more to accommodate all ticks in
                the latest second.
            whatToShow: The ticks to return: one of
                :data:`~ib_async.datarequests.HistoricalTicksData`, as a
                string or a :class:`~ib_async.datarequests.WhatToShow`.
            useRth: If True then only show data from within Regular
                Trading Hours, if False then show all data.
            ignoreSize: Ignore bid/ask ticks that only update the size.
            miscOptions: Unknown.
        """
        miscOptions = _tagValueList(miscOptions)
        return self._run(
            self.reqHistoricalTicksAsync(
                contract,
                startDateTime,
                endDateTime,
                numberOfTicks,
                whatToShow,
                useRth,
                ignoreSize,
                miscOptions,
            )
        )

    def reqMarketDataType(self, marketDataType: MarketDataType | int) -> None:
        """
        Set the market data type used for :meth:`.reqMktData`. The type
        IBKR then serves each stream with is ``Ticker.marketDataType``.

        Args:
            marketDataType: A :class:`.MarketDataType`, or its number:

                * 1 = Live
                * 2 = Frozen
                * 3 = Delayed
                * 4 = Delayed frozen

        https://interactivebrokers.github.io/tws-api/market_data_type.html
        """
        self.wrapper.subscriptions.session.sendMarketDataType(
            self.client, marketDataType
        )

    def reqHeadTimeStamp(
        self,
        contract: Contract,
        whatToShow: HistoricalData,
        useRTH: bool,
        formatDate: int = 1,
    ) -> datetime.datetime | datetime.date | None:
        """
        Get the datetime of earliest available historical data
        for the contract.

        Args:
            contract: Contract of interest.
            whatToShow: The data whose start to find: one of
                :data:`~ib_async.datarequests.HistoricalData`, as a string
                or a :class:`~ib_async.datarequests.WhatToShow`.
            useRTH: If True then only show data from within Regular
                Trading Hours, if False then show all data.
            formatDate: If set to 2 then the result is returned as a
                timezone-aware datetime.datetime with UTC timezone.

        Returns:
            The datetime, or a date when IBKR answers with a bare date
            (``yyyymmdd``); None when IBKR refuses the request (unless
            :attr:`RaiseRequestErrors`, when it raises).
        """
        return self._run(
            self.reqHeadTimeStampAsync(contract, whatToShow, useRTH, formatDate)
        )

    def reqMktData(
        self,
        contract: Contract,
        genericTickList: str = "",
        snapshot: bool = False,
        regulatorySnapshot: bool = False,
        mktDataOptions: Sequence[TagValue] = (),
    ) -> Ticker[EmptyT]:
        """
        Subscribe to tick data or request a snapshot.
        Returns the Ticker that holds the market data. The ticker will
        initially be empty and gradually (after a couple of seconds)
        be filled.

        https://interactivebrokers.github.io/tws-api/md_request.html

        Args:
            contract: Contract of interest.
            genericTickList: Comma separated IDs of desired
                generic ticks that will cause corresponding Ticker fields
                to be filled:

                =====  ================================================
                ID     Ticker fields
                =====  ================================================
                100    ``putVolume``, ``callVolume`` (for options)
                101    ``putOpenInterest``, ``callOpenInterest`` (for options)
                104    ``histVolatility`` (for options)
                105    ``avOptionVolume`` (for options)
                106    ``impliedVolatility`` (for options)
                162    ``indexFuturePremium``
                165    ``low13week``, ``high13week``, ``low26week``,
                       ``high26week``, ``low52week``, ``high52week``,
                       ``avVolume``
                221    ``markPrice``
                225    ``auctionVolume``, ``auctionPrice``,
                       ``auctionImbalance``
                233    ``last``, ``lastSize``, ``rtVolume``, ``rtTime``,
                       ``vwap`` (Time & Sales)
                236    ``shortable``, ``shortableShares``
                293    ``tradeCount``
                294    ``tradeRate``
                295    ``volumeRate``
                375    ``rtTradeVolume``
                411    ``rtHistVolatility``
                456    ``dividends`` (of type
                       :class:`ib_async.objects.Dividends`)
                588    ``futuresOpenInterest``
                595    ``volumeRate3Min``, ``volumeRate5Min``,
                       ``volumeRate10Min`` (the volume traded in the last
                       3, 5 and 10 minutes)
                760    ``comboImpliedBid``, ``comboImpliedAsk`` (for a
                       combo, implied from its legs; server version 227
                       and later)
                =====  ================================================

            snapshot: If True then request a one-time snapshot, otherwise
                subscribe to a stream of realtime tick data.
            regulatorySnapshot: Request NBBO snapshot (may incur a fee).
            mktDataOptions: Unknown

        Snapshot vs. streaming Ticker identity:
            For ``snapshot=False`` the returned Ticker is the one the
            contract's live streams share (the same object returned by
            :meth:`ticker` while a stream runs). It ends with the last of
            them: its ``updateEvent`` is done and it keeps its last values,
            and a later request gets a new, empty Ticker (see
            :meth:`ticker`).
            For ``snapshot=True`` the returned Ticker is a *private*,
            point-in-time object that streams do not share: it starts
            empty and is filled only with this snapshot's ticks, so a read
            immediately after the call sees ``None`` rather than a value
            left over from a prior snapshot. (If a streaming subscription
            is already live on the contract, its live Ticker is returned
            instead and no new request is issued.)

        Calling again for a subscribed contract:
            While a streaming subscription for the contract is live,
            another call returns that subscription's Ticker without
            sending a new request, even if ``genericTickList`` or
            ``mktDataOptions`` differ. To change them, call
            :meth:`cancelMktData` for the contract first, then subscribe
            again, which returns a new Ticker unless another stream keeps
            the old one live.
        """
        mktDataOptions = _tagValueList(mktDataOptions)
        # Idempotent re-subscribe: a second call for the same qualified
        # contract — or the same spread/bag, matched by its synthetic
        # comboLeg identity — returns the existing ticker without issuing a
        # second IB request. A stream needs a qualified contract (or a
        # bag): its Ticker is pooled by the contract's hash, which an
        # unqualified one does not have; only a snapshot, with a Ticker of
        # its own, takes an unqualified contract.
        # This also covers ``snapshot=True`` while a stream is live: the
        # stream keeps its Ticker fresh, so reusing it is safe and avoids a
        # redundant snapshot request.
        existing = self.wrapper.subscriptions.find_market_data_for_contract(
            contract, "mktData"
        )
        if existing is not None:
            return existing.ticker  # type: ignore[attr-defined]

        reqId = self.client.getReqId()
        # A snapshot gets a private, unpooled Ticker so a racing read can
        # never observe scalar prices carried over from a prior snapshot of
        # the same contract. A stream joins the Ticker the contract's live
        # streams share, or starts a new one if none is live.
        if snapshot:
            ticker = self.wrapper.subscriptions.new_snapshot_ticker(contract)
        else:
            ticker = self.wrapper.subscriptions.get_or_create_ticker(contract)
        sub = MktDataSub(
            reqId=reqId,
            contract=contract,
            ticker=ticker,
            snapshot=snapshot,
            genericTickList=genericTickList,
            regulatorySnapshot=regulatorySnapshot,
            mktDataOptions=mktDataOptions,
        )
        with self.wrapper.subscriptions.sending(sub):
            sub._send(self.client)
        return ticker

    def cancelMktData(self, contract: Contract) -> bool:
        """
        Unsubscribe from realtime streaming tick data.

        If other streams (tick-by-tick, depth) go on feeding the contract's
        Ticker, the fields only market data filled are cleared; if this
        was the last, the Ticker ends (see :meth:`ticker`).

        Args:
            contract: The contract of a previously subscribed ticker to unsubscribe.

        Returns:
            Returns True if cancel was successful.
            Returns False if 'contract' was not found.
        """
        sub = self.wrapper.subscriptions.find_market_data_for_contract(
            contract, "mktData"
        )
        if sub is None:
            self._logger.error(f"cancelMktData: No subscription for {contract}")
            return False
        sub.close()  # sends cancelMktData(reqId) and unregisters
        return True

    def reqTickByTickData(
        self,
        contract: Contract,
        tickType: TickByTickType | str,
        numberOfTicks: int = 0,
        ignoreSize: bool = False,
    ) -> Ticker[EmptyT]:
        """
        Subscribe to tick-by-tick data and return the Ticker that
        holds the ticks in ticker.tickByTicks.

        https://interactivebrokers.github.io/tws-api/tick_data.html

        Args:
            contract: Contract of interest.
            tickType: A :class:`.TickByTickType`: 'Last', 'AllLast', 'BidAsk'
                or 'MidPoint'.
            numberOfTicks: Number of ticks or 0 for unlimited.
            ignoreSize: Ignore bid/ask ticks that only update the size.
        """
        # Idempotent re-subscribe per (contract, tickType): a second
        # call for the same qualified contract+kind (or the same
        # spread/bag, matched by its synthetic comboLeg identity) returns
        # the existing Ticker without issuing a duplicate IB request. A
        # stream needs a qualified contract (or a bag), as for reqMktData.
        existing = self.wrapper.subscriptions.find_market_data_for_contract(
            contract, tickType
        )
        if existing is not None:
            return existing.ticker  # type: ignore[attr-defined]

        reqId = self.client.getReqId()
        ticker = self.wrapper.subscriptions.get_or_create_ticker(contract)
        sub = TickByTickSub(
            reqId=reqId,
            contract=contract,
            ticker=ticker,
            tickType=tickType,
            numberOfTicks=numberOfTicks,
            ignoreSize=ignoreSize,
        )
        with self.wrapper.subscriptions.sending(sub):
            sub._send(self.client)
        return ticker

    def cancelTickByTickData(
        self, contract: Contract, tickType: TickByTickType | str
    ) -> bool:
        """
        Unsubscribe from tick-by-tick data. If this was the last stream on
        the contract's Ticker, the Ticker ends (see :meth:`ticker`).

        Args:
            contract: The contract of a previously subscribed ticker to unsubscribe.

        Returns:
            Returns True if cancel was successful.
            Returns False if 'contract' was not found.
        """
        sub = self.wrapper.subscriptions.find_market_data_for_contract(
            contract, tickType
        )
        if sub is None:
            self._logger.error(
                f"cancelTickByTickData: No subscription for {contract} / {tickType}"
            )
            return False
        sub.close()
        return True

    def reqSmartComponents(self, bboExchange: str) -> list[SmartComponent]:
        """
        Obtain mapping from single letter codes to exchange names.

        Note: The exchanges must be open when using this request, otherwise an
        empty list is returned.
        """
        return self._run(self.reqSmartComponentsAsync(bboExchange))

    def reqMktDepthExchanges(self) -> list[DepthMktDataDescription]:
        """
        Get those exchanges that have have multiple market makers
        (and have ticks returned with marketMaker info).
        """
        return self._run(self.reqMktDepthExchangesAsync())

    def reqMktDepth(
        self,
        contract: Contract,
        numRows: int = 5,
        isSmartDepth: bool = False,
        mktDepthOptions: Sequence[TagValue] | None = None,
    ) -> Ticker[EmptyT]:
        """
        Subscribe to market depth data (a.k.a. DOM, L2 or order book).

        https://interactivebrokers.github.io/tws-api/market_depth.html

        Args:
            contract: Contract of interest.
            numRows: Number of depth level on each side of the order book
                (5 max).
            isSmartDepth: Consolidate the order book across exchanges.
            mktDepthOptions: Unknown.

        Returns:
            The Ticker that holds the market depth in ``ticker.domBids``
            and ``ticker.domAsks`` and the list of MktDepthData in
            ``ticker.domTicks``.
        """
        # Idempotent re-subscribe: a second reqMktDepth on the same
        # qualified contract returns the existing Ticker without issuing
        # a duplicate request.
        existing = self.wrapper.subscriptions.find_market_data_for_contract(
            contract, "mktDepth"
        )
        if existing is not None:
            return existing.ticker  # type: ignore[attr-defined]

        reqId = self.client.getReqId()
        # The book starts empty: a new Ticker has none, and a Ticker that
        # other streams kept had its book cleared when its last depth
        # stream ended.
        ticker = self.wrapper.subscriptions.get_or_create_ticker(contract)
        sub = MktDepthSub(
            reqId=reqId,
            contract=contract,
            ticker=ticker,
            isSmartDepth=isSmartDepth,
            numRows=numRows,
            mktDepthOptions=mktDepthOptions,
        )
        with self.wrapper.subscriptions.sending(sub):
            sub._send(self.client)
        return ticker

    def cancelMktDepth(self, contract: Contract, isSmartDepth: bool = False) -> None:
        """
        Unsubscribe from market depth data.

        If other streams go on feeding the contract's Ticker, its book is
        cleared; if this was the last, the Ticker ends (see :meth:`ticker`).

        Args:
            contract: The contract subscribed to, or any Contract for the
                same instrument.
        """
        sub = self.wrapper.subscriptions.find_market_data_for_contract(
            contract, "mktDepth"
        )
        if sub is None:
            self._logger.error(f"cancelMktDepth: No subscription for {contract}")
            return
        sub.close()  # sends cancelMktDepth(reqId, isSmartDepth)

    def reqHistogramData(
        self, contract: Contract, useRTH: bool, period: str
    ) -> list[HistogramData]:
        """
        Request histogram data.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/histograms.html

        Args:
            contract: Contract to query.
            useRTH: If True then only show data from within Regular
                Trading Hours, if False then show all data.
            period: Period of which data is being requested, for example
                '3 days'.
        """
        return self._run(self.reqHistogramDataAsync(contract, useRTH, period))

    def reqScannerData(
        self,
        subscription: ScannerSubscription,
        scannerSubscriptionOptions: Sequence[TagValue] = (),
        scannerSubscriptionFilterOptions: Sequence[TagValue] = (),
    ) -> ScanDataList:
        """
        Do a blocking market scan by starting a subscription and canceling it
        after the initial list of results are in.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/market_scanners.html

        Args:
            subscription: Basic filters.
            scannerSubscriptionOptions: Unknown.
            scannerSubscriptionFilterOptions: Advanced generic filters.
        """
        scannerSubscriptionOptions = _tagValueList(scannerSubscriptionOptions)
        scannerSubscriptionFilterOptions = _tagValueList(
            scannerSubscriptionFilterOptions
        )
        return self._run(
            self.reqScannerDataAsync(
                subscription,
                scannerSubscriptionOptions,
                scannerSubscriptionFilterOptions,
            )
        )

    def reqScannerSubscription(
        self,
        subscription: ScannerSubscription,
        scannerSubscriptionOptions: Sequence[TagValue] = (),
        scannerSubscriptionFilterOptions: Sequence[TagValue] = (),
    ) -> ScanDataList:
        """
        Subscribe to market scan data.

        https://interactivebrokers.github.io/tws-api/market_scanners.html

        Args:
            subscription: What to scan for.
            scannerSubscriptionOptions: Unknown.
            scannerSubscriptionFilterOptions: Unknown.
        """
        scannerSubscriptionOptions = _tagValueList(scannerSubscriptionOptions)
        scannerSubscriptionFilterOptions = _tagValueList(
            scannerSubscriptionFilterOptions
        )
        reqId = self.client.getReqId()
        dataList = ScanDataList()
        dataList.reqId = reqId
        dataList.subscription = subscription
        dataList.scannerSubscriptionOptions = scannerSubscriptionOptions or []
        dataList.scannerSubscriptionFilterOptions = (
            scannerSubscriptionFilterOptions or []
        )
        sub = ScannerSub(reqId=reqId, contract=Contract(), dataList=dataList)
        with self.wrapper.subscriptions.sending(sub):
            sub._send(self.client)
        return dataList

    def cancelScannerSubscription(self, dataList: ScanDataList) -> None:
        """
        Cancel market data subscription.

        https://interactivebrokers.github.io/tws-api/market_scanners.html

        Args:
            dataList: The scan data list that was obtained from
                :meth:`.reqScannerSubscription`.
        """
        sub = self.wrapper.subscriptions.get_sub(dataList.reqId)
        if sub is None:
            self._logger.error(
                f"cancelScannerSubscription: No subscription for reqId {dataList.reqId}"
            )
            return
        sub.close()

    def reqScannerParameters(self) -> str:
        """
        Requests an XML list of scanner parameters.

        This method is blocking.
        """
        return self._run(self.reqScannerParametersAsync())

    def calculateImpliedVolatility(
        self,
        contract: Contract,
        optionPrice: float,
        underPrice: float,
        implVolOptions: Sequence[TagValue] = (),
    ) -> OptionComputation | None:
        """
        Calculate the volatility given the option price. Returns None
        when TWS refuses or does not answer within 4 seconds.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/option_computations.html

        Args:
            contract: Option contract.
            optionPrice: Option price to use in calculation.
            underPrice: Price of the underlier to use in calculation
            implVolOptions: Unknown
        """
        implVolOptions = _tagValueList(implVolOptions)
        return self._run(
            self.calculateImpliedVolatilityAsync(
                contract, optionPrice, underPrice, implVolOptions
            )
        )

    def calculateOptionPrice(
        self,
        contract: Contract,
        volatility: float,
        underPrice: float,
        optPrcOptions: Sequence[TagValue] = (),
    ) -> OptionComputation | None:
        """
        Calculate the option price given the volatility. Returns None
        when TWS refuses or does not answer within 4 seconds.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/option_computations.html

        Args:
            contract: Option contract.
            volatility: Option volatility to use in calculation.
            underPrice: Price of the underlier to use in calculation
            optPrcOptions: Unknown
        """
        optPrcOptions = _tagValueList(optPrcOptions)
        return self._run(
            self.calculateOptionPriceAsync(
                contract, volatility, underPrice, optPrcOptions
            )
        )

    def reqSecDefOptParams(
        self,
        underlyingSymbol: str,
        futFopExchange: str,
        underlyingSecType: SecType | str,
        underlyingConId: ConId,
    ) -> list[OptionChain]:
        """
        Get the option chain.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/options.html

        Args:
            underlyingSymbol: Symbol of underlier contract.
            futFopExchange: Exchange (only for ``FuturesOption``, otherwise
                leave blank).
            underlyingSecType: The type of the underlying security, a
                :class:`.SecType` such as 'STK' or 'FUT'.
            underlyingConId: conId of the underlying contract.
        """
        return self._run(
            self.reqSecDefOptParamsAsync(
                underlyingSymbol, futFopExchange, underlyingSecType, underlyingConId
            )
        )

    def reqOptionStrikes(
        self, underlying: Contract, *months: str
    ) -> list[OptionStrikes]:
        """
        The strikes listed for each expiration of the options on a stock or
        future, expiring in the given months.

        :meth:`reqSecDefOptParams` returns each chain's expirations and
        strikes as two lists, so its strikes are those of all its
        expirations together, many of which a given expiration does not
        list. This asks contract details for the options of each month
        instead, and groups what exists: one :class:`OptionStrikes` per
        expiration, trading class, multiplier and underlying contract,
        sorted by expiration.

        A stock's options are looked up on SMART; a future's on the
        future's exchange, which the future must carry (such as
        ``Future("ES", exchange="CME")``). A future's options expiring in a
        month can be on several futures months: ``underlyingConId`` tells
        them apart. ``underlying`` itself is not changed.

        IBKR paces these lookups: a large one can hold the next for up to
        a minute, so ask for the months needed rather than many.

        This method is blocking.

        Args:
            underlying: The stock or future (secType STK, FUT or CONTFUT),
                with its symbol.
            months: Expiration months as YYYYMM, or single expiration days
                as YYYYMMDD.

        Example::

            es = Future("ES", "202612", "CME")
            for chain in ib.reqOptionStrikes(es, "202612"):
                print(chain.expiration, chain.tradingClass, chain.strikes[:3])
        """
        return self._run(self.reqOptionStrikesAsync(underlying, *months))

    def exerciseOptions(
        self,
        contract: Contract,
        exerciseAction: ExerciseAction | int,
        exerciseQuantity: int,
        account: str,
        override: int,
        manualOrderTime: str = "",
        customerAccount: str = "",
        professionalCustomer: bool = False,
    ) -> None:
        """
        Exercise an options contract.

        https://interactivebrokers.github.io/tws-api/options.html

        Args:
            contract: The option contract to be exercised.
            exerciseAction: An :class:`.ExerciseAction`:

                * 1 = exercise the option
                * 2 = let the option lapse
            exerciseQuantity: Number of contracts to be exercised.
            account: Destination account.
            override:
                * 0 = no override
                * 1 = override the system's natural action
            manualOrderTime: The time the exercise was decided, for
                regulatory reporting (``yyyyMMdd HH:mm:ss zone``).
            customerAccount: The customer account, for advisors.
            professionalCustomer: Whether the customer is a professional.
        """
        reqId = self.client.getReqId()
        self.client.exerciseOptions(
            reqId,
            contract,
            exerciseAction,
            exerciseQuantity,
            account,
            override,
            manualOrderTime=manualOrderTime,
            customerAccount=customerAccount,
            professionalCustomer=professionalCustomer,
        )

    def reqNewsProviders(self) -> list[NewsProvider]:
        """
        Get a list of news providers.

        This method is blocking.
        """
        return self._run(self.reqNewsProvidersAsync())

    def reqNewsArticle(
        self,
        providerCode: str,
        articleId: str,
        newsArticleOptions: Sequence[TagValue] = (),
    ) -> NewsArticle | None:
        """
        Get the body of a news article.

        This method is blocking.

        https://interactivebrokers.github.io/tws-api/news.html

        Args:
            providerCode: Code indicating news provider, like 'BZ' or 'FLY'.
            articleId: ID of the specific article.
            newsArticleOptions: Unknown.
        """
        newsArticleOptions = _tagValueList(newsArticleOptions)
        return self._run(
            self.reqNewsArticleAsync(providerCode, articleId, newsArticleOptions)
        )

    def reqHistoricalNews(
        self,
        conId: ConId,
        providerCodes: str,
        startDateTime: str | datetime.date,
        endDateTime: str | datetime.date,
        totalResults: int,
        historicalNewsOptions: Sequence[TagValue] = (),
        timeout: float = 60,
    ) -> list[HistoricalNews] | None:
        """
        Get historical news headline.

        https://interactivebrokers.github.io/tws-api/news.html

        This method is blocking.

        Args:
            conId: Search news articles for contract with this conId.
            providerCodes: A '+'-separated list of provider codes, like
                'BZ+FLY'.
            startDateTime: The (exclusive) start of the date range.
                Can be given as a datetime.date or datetime.datetime,
                or it can be given as a string in 'yyyyMMdd HH:mm:ss' format.
                If no timezone is given then the TWS login timezone is used.
            endDateTime: The (inclusive) end of the date range.
                Can be given as a datetime.date or datetime.datetime,
                or it can be given as a string in 'yyyyMMdd HH:mm:ss' format.
                If no timezone is given then the TWS login timezone is used.
            totalResults: Maximum number of headlines to fetch (300 max).
            historicalNewsOptions: Unknown.
            timeout: Seconds to wait for the headlines; on timeout the
                result is None. 0 waits for as long as it takes.

        Note: IBKR's server does not reliably keep to the date range.
        Results can run back from ``startDateTime`` regardless of
        ``endDateTime``.
        """
        historicalNewsOptions = _tagValueList(historicalNewsOptions)
        return self._run(
            self.reqHistoricalNewsAsync(
                conId,
                providerCodes,
                startDateTime,
                endDateTime,
                totalResults,
                historicalNewsOptions,
                timeout,
            )
        )

    def reqNewsBulletins(self, allMessages: bool) -> None:
        """
        Subscribe to IB news bulletins.

        https://interactivebrokers.github.io/tws-api/news.html

        Args:
            allMessages: If True then fetch all messages for the day.
        """
        self.wrapper.subscriptions.session.sendNewsBulletins(self.client, allMessages)

    def cancelNewsBulletins(self) -> None:
        """Cancel subscription to IB news bulletins."""
        self.wrapper.subscriptions.session.cancelNewsBulletins(self.client)

    def requestFA(self, faDataType: FaDataType | int) -> str | None:
        """
        Request the FA configuration of one data type, as XML.

        This method is blocking.

        Args:
            faDataType: An :class:`.FaDataType`:

                * 1 = Groups: Offer traders a way to create a group of
                  accounts and apply a single allocation method to all
                  accounts in the group.
                * 2 = Profiles: Let you allocate shares on an
                  account-by-account basis using a predefined calculation
                  value. Servers from version 177 no longer have them:
                  asking one raises ``ValueError``, without sending.
                * 3 = Account Aliases: Let you easily identify the accounts
                  by meaningful names rather than account numbers.
        """
        return self._run(self.requestFAAsync(faDataType))

    def replaceFA(self, faDataType: FaDataType | int, xml: str) -> None:
        """
        Replaces Financial Advisor's settings.

        Args:
            faDataType: See :meth:`.requestFA`.
            xml: The XML-formatted configuration string.
        """
        reqId = self.client.getReqId()
        self.client.replaceFA(reqId, faDataType, xml)

    def reqWshMetaData(self) -> None:
        """
        Request Wall Street Horizon metadata.

        https://interactivebrokers.github.io/tws-api/fundamentals.html
        """
        if self.wrapper._wshMetaReqId:
            self._logger.warning("reqWshMetaData already active")
        else:
            reqId = self.client.getReqId()
            self.wrapper._wshMetaReqId = reqId
            self.client.reqWshMetaData(reqId)

    def cancelWshMetaData(self) -> None:
        """Cancel WSH metadata."""
        reqId = self.wrapper._wshMetaReqId
        if not reqId:
            self._logger.warning("reqWshMetaData not active")
        else:
            self.client.cancelWshMetaData(reqId)
            self.wrapper._wshMetaReqId = 0
            # its awaiter, if any, is cancelled rather than left waiting
            self.wrapper.requests.withdraw(ReqIdKey(reqId))

    def reqWshEventData(self, data: WshEventData) -> None:
        """
        Request Wall Street Horizon event data.

        :meth:`.reqWshMetaData` must have been called first before using this
        method.

        Args:
            data: Filters for selecting the corporate event data.

        https://interactivebrokers.github.io/tws-api/wshe_filters.html
        """
        if self.wrapper._wshEventReqId:
            self._logger.warning("reqWshEventData already active")
        else:
            reqId = self.client.getReqId()
            self.wrapper._wshEventReqId = reqId
            self.client.reqWshEventData(reqId, data)

    def cancelWshEventData(self) -> None:
        """Cancel active WSH event data."""
        reqId = self.wrapper._wshEventReqId
        if not reqId:
            self._logger.warning("reqWshEventData not active")
        else:
            self.client.cancelWshEventData(reqId)
            self.wrapper._wshEventReqId = 0
            # its awaiter, if any, is cancelled rather than left waiting
            self.wrapper.requests.withdraw(ReqIdKey(reqId))

    def getWshMetaData(self) -> str:
        """
        Blocking convenience method that returns the WSH metadata (that is
        the available filters and event types) as a JSON string.

        Please note that a `Wall Street Horizon subscription
        <https://www.wallstreethorizon.com/interactive-brokers>`_
        is required.

        .. code-block:: python

            # Get the list of available filters and event types:
            meta = ib.getWshMetaData()
            print(meta)
        """
        return self._run(self.getWshMetaDataAsync())

    def getWshEventData(self, data: WshEventData) -> str:
        """
        Blocking convenience method that returns the WSH event data as
        a JSON string.
        :meth:`.getWshMetaData` must have been called first before using this
        method.

        Please note that a  `Wall Street Horizon subscription
        <https://www.wallstreethorizon.com/interactive-brokers>`_
        is required.

        .. code-block:: python

            # For IBM (with conId=8314) query the:
            #   - Earnings Dates (wshe_ed)
            #   - Board of Directors meetings (wshe_bod)
            data = WshEventData(
                filter = '''{
                  "country": "All",
                  "watchlist": ["8314"],
                  "limit_region": 10,
                  "limit": 10,
                  "wshe_ed": "true",
                  "wshe_bod": "true"
                }''')
            events = ib.getWshEventData(data)
            print(events)
        """
        return self._run(self.getWshEventDataAsync(data))

    def reqUserInfo(self) -> str | None:
        """Get the White Branding ID of the user."""
        return self._run(self.reqUserInfoAsync())

    # now entering the parallel async universe

    async def _startupOpenOrdersAsync(self) -> list[Trade]:
        """The open orders connect loads. If this client's ID is the master
        client ID configured in TWS, every API client's, since TWS also
        sends this client their updates. Otherwise only this client's: it
        gets no updates for other clients' orders, so a Trade for one would
        never change. A config TWS refuses counts as no match."""
        try:
            config = await self.reqConfigAsync()
        except RequestError as error:
            self._logger.warning("TWS refused its config: %s", error)
            config = None
        settings = config.api.settings if config is not None else None
        master = (
            settings is not None
            and settings.HasField("masterClientId")
            and settings.masterClientId == self.wrapper.clientId
        )
        if master:
            return await self.reqAllOpenOrdersAsync()
        return await self.reqOpenOrdersAsync()

    def _startupRequests(
        self,
        fetchFields: StartupFetch,
        readonly: bool,
        account: str,
        accounts: list[str],
    ) -> dict[str, _StartupRequest]:
        """Return the requests connect sends to sync state, by name, each
        as the call that sends it. Nothing is sent here.

        Only requests selected by ``fetchFields`` are included."""
        reqs: dict[str, _StartupRequest] = {}
        if fetchFields & StartupFetch.POSITIONS:
            reqs["positions"] = self.reqPositionsAsync
        if not readonly and fetchFields & StartupFetch.ORDERS_OPEN:
            reqs["open orders"] = self._startupOpenOrdersAsync
        if not readonly and fetchFields & StartupFetch.ORDERS_COMPLETE:
            reqs["completed orders"] = functools.partial(
                self.reqCompletedOrdersAsync, False
            )
        if account and fetchFields & StartupFetch.ACCOUNT_UPDATES:
            reqs["account updates"] = functools.partial(
                self.reqAccountUpdatesAsync, account
            )
        if (
            len(accounts) <= self.MaxSyncedSubAccounts
            and fetchFields & StartupFetch.SUB_ACCOUNT_UPDATES
        ):
            for acc in accounts:
                reqs[f"account updates for {acc}"] = functools.partial(
                    self.reqAccountUpdatesMultiAsync, acc
                )
        return reqs

    async def connectAsync(
        self,
        host: str = "127.0.0.1",
        port: int = 7497,
        clientId: ClientId = 1,
        timeout: float | None = 4,
        readonly: bool = False,
        account: str = "",
        raiseSyncErrors: bool = False,
        fetchFields: StartupFetch = StartupFetchALL,
    ) -> Self:
        """Async sibling of :meth:`connect`."""
        clientId = int(clientId)
        self.wrapper.clientId = clientId
        timeout = timeout or None
        try:
            # establish API connection
            await self.client.connectAsync(host, port, clientId, timeout)

            # autobind manual orders
            if clientId == 0:
                self.reqAutoOpenOrders(True)

            accounts = self.client.getAccounts()
            account = self._accountForUpdates(account, accounts, fetchFields)

            reqs = self._startupRequests(fetchFields, readonly, account, accounts)

            # run initializing requests concurrently and log any that fails
            tasks = [asyncio.wait_for(send(), timeout) for send in reqs.values()]
            errors = []
            resps = await asyncio.gather(*tasks, return_exceptions=True)
            for name, resp in zip(reqs, resps, strict=True):
                if isinstance(resp, asyncio.TimeoutError):
                    msg = f"{name} request timed out"
                    errors.append(msg)
                    self._logger.error(msg)
                    # A request times out only under a limit.
                    assert timeout is not None  # noqa: S101 - narrows for the type checker
                    self._timedOut(name, timeout)
                elif isinstance(resp, BaseException):
                    # Such as a RequestError with RaiseRequestErrors.
                    msg = f"{name} request failed: {resp!r}"
                    errors.append(msg)
                    self._logger.error(msg)

            # the request for executions must come after all orders are in
            if fetchFields & StartupFetch.EXECUTIONS:
                try:
                    await asyncio.wait_for(self.reqExecutionsAsync(), timeout)
                except TimeoutError:
                    msg = "executions request timed out"
                    errors.append(msg)
                    self._logger.error(msg)
                    assert timeout is not None  # noqa: S101 - narrows for the type checker
                    self._timedOut("executions", timeout)
                except RequestError as error:
                    # A refusal with RaiseRequestErrors, reported as for
                    # the requests above.
                    msg = f"executions request failed: {error!r}"
                    errors.append(msg)
                    self._logger.error(msg)

            if raiseSyncErrors and len(errors) > 0:
                raise ConnectionError(errors)

            # final check if socket is still ready
            if not self.client.isReady():
                raise ConnectionError("Socket connection broken while connecting")

            self._logger.info("Synchronization complete")
            self.connectedEvent.emit()
        except BaseException:
            self.disconnect()
            raise

        return self

    @overload
    async def qualifyContractsAsync(
        self, *contracts: Contract, returnAll: Literal[False] = False
    ) -> list[Contract | None]:
        """Without returnAll, an ambiguous contract is None, never a list."""

    @overload
    async def qualifyContractsAsync(
        self, *contracts: Contract, returnAll: bool
    ) -> list[Contract | list[Contract | None] | None]:
        """With returnAll, an ambiguous contract is the list of its
        candidates."""

    async def qualifyContractsAsync(
        self, *contracts: Contract, returnAll: bool = False
    ) -> list[Contract | None] | list[Contract | list[Contract | None] | None]:
        """Looks up all contract details, but only returns matching Contract objects.

        If 'returnAll' is True, instead of returning 'None' on an ambiguous contract request,
        the return slot will have a list of the matching contracts. Previously the conflicts
        were only sent to the log, which isn't useful if you are logging to a file and not watching
        immediately.

        Note: return value has elements in same position as input request. If a contract
              cannot be qualified (bad values, ambiguous), the return value for the contract
              position in the result is None.
        """
        result: list[Contract | list[Contract | None] | None] = []
        qualifications = await self._qualifyAsync(contracts)
        for contract, q in zip(contracts, qualifications, strict=True):
            if q.winner is not None:
                result.append(contract)
            elif q.replies and returnAll:
                result.append([d.contract for d in q.candidates])
            else:
                result.append(None)
        return result

    async def qualifyContractDetailsAsync(
        self, *contracts: Contract
    ) -> list[ContractDetails | None]:
        """Async sibling of :meth:`qualifyContractDetails`."""
        return [q.winner for q in await self._qualifyAsync(contracts)]

    async def _qualifyAsync(
        self, contracts: Sequence[Contract]
    ) -> list[_Qualification]:
        """Ask IBKR for each contract's details and fill in each contract
        that has exactly one candidate; log the unknown and ambiguous."""
        repliesLists = await asyncio.gather(
            *[self.reqContractDetailsAsync(c) for c in contracts]
        )
        qualifications: list[_Qualification] = []
        for contract, replies in zip(contracts, repliesLists, strict=True):
            q = _Qualification.of(contract, replies)
            if q.winner is not None:
                q.fill(contract)
            elif not replies:
                self._logger.warning(f"Unknown contract: {contract}")
            else:
                possibles = [d.contract for d in q.candidates]
                self._logger.warning(
                    f"Ambiguous contract: {contract}, possibles are {possibles}"
                )
            qualifications.append(q)
        return qualifications

    async def reqTickersAsync(
        self, *contracts: Contract, regulatorySnapshot: bool = False
    ) -> list[Ticker[EmptyT]]:
        """Async sibling of :meth:`reqTickers`.

        Each returned Ticker is a *private*, point-in-time snapshot object,
        not the Ticker a contract's streams share: it is filled only with
        this call's snapshot ticks, so it never carries scalar prices left
        over from a prior snapshot of the same contract, and it is frozen
        once the snapshot completes. Use ``reqMktData(snapshot=False)`` /
        :meth:`ticker` for the live, continuously-updated Ticker.
        """
        # Each contract gets its own snapshot subscription. Snapshot
        # MktDataSubs are registered by reqId only — they are
        # deliberately not indexed by contract and kind, so that
        # concurrent snapshots for the same contract coexist with each
        # other (and with any live streaming subscription).
        futures: list[asyncio.Future[None]] = []
        subs: list[MktDataSub[EmptyT]] = []
        tickers: list[Ticker[EmptyT]] = []
        snapshots = self.wrapper.requests.snapshots
        try:
            for contract in contracts:
                # Private, unpooled Ticker per snapshot — see
                # SubscriptionRegistry.new_snapshot_ticker.
                ticker = self.wrapper.subscriptions.new_snapshot_ticker(contract)
                with self._reqIdRequest(snapshots, contract=contract) as opened:
                    sub = MktDataSub(
                        reqId=opened.reqId,
                        contract=contract,
                        ticker=ticker,
                        snapshot=True,
                        regulatorySnapshot=regulatorySnapshot,
                    )
                    with self.wrapper.subscriptions.sending(sub):
                        sub._send(self.client)
                futures.append(opened.future)
                tickers.append(ticker)
                subs.append(sub)

            await asyncio.gather(*futures)
        finally:
            # IB auto-completes snapshots; close locally without sending a
            # cancel just to unregister from the SubscriptionRegistry.
            # ``finally`` so a refused contract, a per-future error
            # (RaiseRequestErrors=True) or a cancellation does not leak
            # the other snapshot subs in the registry's reqId /
            # market-data indexes. ``close`` is idempotent on
            # already-closed subs.
            for sub in subs:
                sub.close(send_cancel=False)

        return tickers

    def whatIfOrderAsync(
        self, contract: Contract, order: Order
    ) -> Awaitable[OrderState]:
        """Async sibling of :meth:`whatIfOrder`."""
        whatIfOrder = copy.copy(order)
        whatIfOrder.whatIf = True
        orderId = self.client.getReqId()
        # WhatIf responses arrive via ``openOrder`` (with ``whatIf=True``)
        # and are settled by the wrapper handler keyed on the orderId.
        # Use ``WhatIfKey`` so the open key matches the settle key — a
        # plain ``ReqIdKey`` here would never resolve.
        # A refused whatIf answers an OrderState carrying the refusal.
        with self.wrapper.requests.whatIf.sending(
            WhatIfKey(orderId), contract=contract
        ) as req:
            self.client.placeOrder(orderId, contract, whatIfOrder)
        return req.future

    def reqCurrentTimeAsync(self) -> Awaitable[datetime.datetime]:
        """Async sibling of :meth:`reqCurrentTime`."""
        return self._startSingletonRequest(
            self.wrapper.requests.currentTime,
            SingletonKey("currentTime"),
            self.client.reqCurrentTime,
        )

    async def reqIdsAsync(self) -> OrderId:
        """Async sibling of :meth:`reqIds`."""
        # IBKR ignores reqIds' numIds argument (deprecated in the TWS API).
        await self._startSingletonRequest(
            self.wrapper.requests.nextValidId,
            SingletonKey("nextValidId"),
            lambda: self.client.reqIds(1),
        )
        # Wrapper.nextValidId has raised the id sequence to TWS's answer.
        # Order ids and request ids share that sequence, so the id comes
        # from it: one no other order or request of this session gets.
        return self.client.getReqId()

    def reqCurrentTimeInMillisAsync(self) -> Awaitable[int]:
        """Return the IB server clock in milliseconds since the Unix epoch."""
        return self._startSingletonRequest(
            self.wrapper.requests.currentTimeInMillis,
            SingletonKey("currentTimeInMillis"),
            self.client.reqCurrentTimeInMillis,
        )

    def reqAccountUpdatesAsync(self, account: str) -> Awaitable[None]:
        """Async sibling of :meth:`reqAccountUpdates`. Answers None when the
        values are in."""
        # IBKR's answer names an account, not necessarily the one asked
        # for ("" for the only one): one account's request at a time.
        session = self.wrapper.subscriptions.session
        return self._startSingletonRequest(
            self.wrapper.requests.accountValues,
            SingletonKey("accountValues"),
            lambda: session.sendAccountUpdates(self.client, account),
            args=(account,),
        )

    def reqAccountUpdatesMultiAsync(
        self, account: str, modelCode: str = ""
    ) -> Awaitable[None]:
        """Async sibling of :meth:`reqAccountUpdatesMulti`. Answers None when
        the values are in, or when TWS refuses the request (with
        ``RaiseRequestErrors``, a refusal raises ``RequestError``)."""
        with self._reqIdRequest(self.wrapper.requests.accountUpdatesMulti) as opened:
            self.client.reqAccountUpdatesMulti(opened.reqId, account, modelCode, False)
        return opened.future

    async def accountSummaryAsync(self, account: str = "") -> list[AccountValue]:
        """Async sibling of :meth:`accountSummary`."""
        # Subscribed on demand, since the first summary takes ca. 250 ms;
        # while the subscription is live its values are current.
        held = self.wrapper.subscriptions.account_summary()
        if held is None or self._accountSummaryOwed() is not None:
            await self.reqAccountSummaryAsync()

        if account:
            return [
                v for v in self.wrapper.acctSummary.values() if v.account == account
            ]

        return list(self.wrapper.acctSummary.values())

    def _accountSummaryOwed(self) -> asyncio.Future[None] | None:
        """The first summary the live account summary subscription still
        owes, or None once it is in or when no subscription is live."""
        held = self.wrapper.subscriptions.account_summary()
        if held is None:
            return None
        req = self.wrapper.requests.accountSummary.get(ReqIdKey(held.reqId))
        return None if req is None else req.future

    def reqAccountSummaryAsync(self) -> Awaitable[None]:
        """Async sibling of :meth:`reqAccountSummary`. Answers None when the
        summary is in, or when TWS refuses the request (with
        ``RaiseRequestErrors``, a refusal raises ``RequestError``)."""
        if (owed := self._accountSummaryOwed()) is not None:
            # Its first summary is still on the way: answer with it.
            # Replacing the subscription would leave that caller waiting.
            return asyncio.shield(owed)
        if (held := self.wrapper.subscriptions.account_summary()) is not None:
            # IBKR allows two at a time: cancel the live one first, so
            # this connection holds one.
            held.close()
        tags = (
            "AccountType,NetLiquidation,TotalCashValue,SettledCash,"
            "AccruedCash,BuyingPower,EquityWithLoanValue,"
            "PreviousDayEquityWithLoanValue,GrossPositionValue,RegTEquity,"
            "RegTMargin,SMA,InitMarginReq,MaintMarginReq,AvailableFunds,"
            "ExcessLiquidity,Cushion,FullInitMarginReq,FullMaintMarginReq,"
            "FullAvailableFunds,FullExcessLiquidity,LookAheadNextChange,"
            "LookAheadInitMarginReq,LookAheadMaintMarginReq,"
            "LookAheadAvailableFunds,LookAheadExcessLiquidity,"
            "HighestSeverity,DayTradesRemaining,DayTradesRemainingT+1,"
            "DayTradesRemainingT+2,DayTradesRemainingT+3,"
            "DayTradesRemainingT+4,Leverage,$LEDGER:ALL"
        )
        with self._reqIdRequest(self.wrapper.requests.accountSummary) as opened:
            sub = AccountSummarySub(reqId=opened.reqId, contract=Contract(), tags=tags)
            with self.wrapper.subscriptions.sending(sub):
                sub._send(self.client)
        return opened.future

    def reqOpenOrdersAsync(self) -> Awaitable[list[Trade]]:
        """Async sibling of :meth:`reqOpenOrders`."""
        # reqOpenOrders and reqAllOpenOrders share one answer, which does
        # not say which was asked: one of them at a time.
        return self._startSingletonRequest(
            self.wrapper.requests.openOrders,
            SingletonKey("openOrders"),
            self.client.reqOpenOrders,
            args=("this client",),
        )

    def reqAllOpenOrdersAsync(self) -> Awaitable[list[Trade]]:
        """Async sibling of :meth:`reqAllOpenOrders`."""
        return self._startSingletonRequest(
            self.wrapper.requests.openOrders,
            SingletonKey("openOrders"),
            self.client.reqAllOpenOrders,
            args=("all",),
        )

    def reqCompletedOrdersAsync(self, apiOnly: bool) -> Awaitable[list[Trade]]:
        """Async sibling of :meth:`reqCompletedOrders`."""
        return self._startSingletonRequest(
            self.wrapper.requests.completedOrders,
            SingletonKey("completedOrders"),
            lambda: self.client.reqCompletedOrders(apiOnly),
            args=(apiOnly,),
        )

    def reqExecutionsAsync(
        self, execFilter: ExecutionFilter | None = None
    ) -> Awaitable[list[Fill]]:
        """Async sibling of :meth:`reqExecutions`."""
        execFilter = execFilter or ExecutionFilter()
        with self._reqIdRequest(self.wrapper.requests.executions) as opened:
            self.client.reqExecutions(opened.reqId, execFilter)
        return opened.future

    def reqPositionsAsync(self) -> Awaitable[list[Position]]:
        """Async sibling of :meth:`reqPositions`."""
        session = self.wrapper.subscriptions.session
        return self._startSingletonRequest(
            self.wrapper.requests.positions,
            SingletonKey("positions"),
            lambda: session.sendPositions(self.client),
        )

    async def reqPositionsMultiAsync(
        self, account: str = "", modelCode: str = ""
    ) -> list[Position]:
        """Async sibling of :meth:`reqPositionsMulti`."""
        with self._reqIdRequest(self.wrapper.requests.positionsMulti) as opened:
            self.client.reqPositionsMulti(opened.reqId, account, modelCode)
        # a subscription that keeps sending updates; this asks once
        with self._cancelling(opened, self.client.cancelPositionsMulti):
            return await opened.future

    def reqContractDetailsAsync(
        self, contract: Contract
    ) -> Awaitable[list[ContractDetails]]:
        """Async sibling of :meth:`reqContractDetails`."""
        with self._reqIdRequest(
            self.wrapper.requests.contractDetails, contract=contract
        ) as opened:
            self.client.reqContractDetails(opened.reqId, contract)
        return opened.future

    async def reqMatchingSymbolsAsync(
        self, pattern: str
    ) -> list[ContractDescription] | None:
        """Async sibling of :meth:`reqMatchingSymbols`."""
        with self._reqIdRequest(self.wrapper.requests.matchingSymbols) as opened:
            self.client.reqMatchingSymbols(opened.reqId, pattern)
        return await self._awaitOrTimeout(
            opened.future, 4, "reqMatchingSymbolsAsync", opened.reqId
        )

    async def reqMarketRuleAsync(
        self, marketRuleId: int
    ) -> list[PriceIncrement] | None:
        """Async sibling of :meth:`reqMarketRule`."""
        future = self._startSingletonRequest(
            self.wrapper.requests.marketRule,
            CompositeKey("marketRule", (marketRuleId,)),
            lambda: self.client.reqMarketRule(marketRuleId),
        )
        return await self._awaitOrTimeout(future, 1, "reqMarketRuleAsync")

    async def reqHistoricalDataAsync(
        self,
        contract: Contract,
        endDateTime: datetime.datetime | datetime.date | str | None,
        durationStr: str,
        barSizeSetting: BarSizeSetting,
        whatToShow: HistoricalData,
        useRTH: bool,
        formatDate: int = 1,
        keepUpToDate: bool = False,
        chartOptions: Sequence[TagValue] = (),
        timeout: float = 60,
    ) -> BarDataList:
        """Async sibling of :meth:`reqHistoricalData`."""
        checkDuration(durationStr)
        if whatToShow == WhatToShow.SCHEDULE:
            raise ValueError(
                "whatToShow SCHEDULE is answered with a schedule, not bars: "
                "use reqHistoricalSchedule"
            )
        chartOptions = _tagValueList(chartOptions)
        bars = BarDataList()
        bars.contract = contract
        bars.endDateTime = endDateTime
        bars.durationStr = durationStr
        bars.barSizeSetting = barSizeSetting
        bars.whatToShow = whatToShow
        bars.useRTH = useRTH
        bars.formatDate = formatDate
        bars.keepUpToDate = keepUpToDate
        bars.chartOptions = chartOptions or []
        with self._reqIdRequest(
            self.wrapper.requests.historicalData, contract=contract, container=bars
        ) as opened:
            reqId = bars.reqId = opened.reqId
            live = (
                HistoricalBarsSub(reqId=reqId, contract=contract, bars=bars)
                if keepUpToDate
                else None
            )
            with self.wrapper.subscriptions.sending(live):
                sendHistoricalData(self.client, reqId, bars)
        future = opened.future
        task = asyncio.wait_for(future, timeout) if timeout else future
        try:
            await task
        except TimeoutError:
            self._abandonHistorical(opened)
            self._logger.warning(f"reqHistoricalData: Timeout for {contract}")
            self._timedOut("reqHistoricalDataAsync", timeout, opened.reqId, contract)
            bars.clear()
        except asyncio.CancelledError:
            self._abandonHistorical(opened)
            raise

        return bars

    async def reqHistoricalScheduleAsync(
        self,
        contract: Contract,
        numDays: int | str,
        endDateTime: datetime.datetime | datetime.date | str | None = "",
        useRTH: bool = True,
        barSizeSetting: BarSizeSetting = "1 day",
        formatDate: int = 1,
        chartOptions: list[TagValue] | None = None,
        timeout: float = 60,
    ) -> HistoricalSchedule:
        """Async sibling of :meth:`reqHistoricalSchedule`."""
        # An int keeps the historical shorthand; a str is the caller's own
        # duration and goes out as given, which is the only way to ask for
        # a unit other than days — IBKR rejects a day count past its
        # one-year ceiling and wants '1 Y' instead.
        duration = checkDuration(
            numDays if isinstance(numDays, str) else f"{numDays} D"
        )
        end = util.formatIBDatetime(endDateTime)
        with self._reqIdRequest(
            self.wrapper.requests.historicalSchedule, contract=contract
        ) as opened:
            self.client.reqHistoricalData(
                opened.reqId,
                contract,
                end,
                duration,
                barSizeSetting,
                WhatToShow.SCHEDULE,
                useRTH,
                formatDate,
                False,
                chartOptions,
            )

        # Bounded: IBKR drops rather than answers some durations, which
        # would leave the caller hanging with no reqId to cancel by hand.
        future = opened.future
        task = asyncio.wait_for(future, timeout) if timeout else future
        try:
            return await task
        except TimeoutError:
            self._abandonHistorical(opened)
            self._logger.warning(f"reqHistoricalSchedule: Timeout for {contract}")
            self._timedOut(
                "reqHistoricalScheduleAsync", timeout, opened.reqId, contract
            )
            return HistoricalSchedule()
        except asyncio.CancelledError:
            self._abandonHistorical(opened)
            raise

    def reqHistoricalTicksAsync(
        self,
        contract: Contract,
        startDateTime: str | datetime.date,
        endDateTime: str | datetime.date,
        numberOfTicks: int,
        whatToShow: HistoricalTicksData,
        useRth: bool,
        ignoreSize: bool = False,
        miscOptions: Sequence[TagValue] = (),
    ) -> Awaitable[HistoricalTicks]:
        """Async sibling of :meth:`reqHistoricalTicks`."""
        miscOptions = _tagValueList(miscOptions)
        start = util.formatIBDatetime(startDateTime)
        end = util.formatIBDatetime(endDateTime)

        def send(reqId: ReqId) -> None:
            self.client.reqHistoricalTicks(
                reqId,
                contract,
                start,
                end,
                numberOfTicks,
                whatToShow,
                useRth,
                ignoreSize,
                miscOptions,
            )

        # IBKR answers each whatToShow with its own kind of tick.
        requests = self.wrapper.requests
        kind = whatToShow.upper()
        if kind == WhatToShow.BID_ASK:
            return self._sendReqIdRequest(
                requests.historicalTicksBidAsk, send, contract
            )
        if kind == WhatToShow.TRADES:
            return self._sendReqIdRequest(requests.historicalTicksLast, send, contract)
        return self._sendReqIdRequest(requests.historicalTicks, send, contract)

    def _sendReqIdRequest(
        self,
        table: RequestTable[_T, _R],
        send: Callable[[ReqId], None],
        contract: Contract | None = None,
    ) -> asyncio.Future[_T]:
        """Open a :class:`ReqIdKey` request in ``table``, call ``send``
        with its reqId, and return its future (see :meth:`_reqIdRequest`)."""
        with self._reqIdRequest(table, contract=contract) as opened:
            send(opened.reqId)
        return opened.future

    async def reqHeadTimeStampAsync(
        self,
        contract: Contract,
        whatToShow: HistoricalData,
        useRTH: bool,
        formatDate: int,
    ) -> datetime.datetime | datetime.date | None:
        """Async sibling of :meth:`reqHeadTimeStamp`."""
        with self._reqIdRequest(
            self.wrapper.requests.headTimestamp, contract=contract
        ) as opened:
            self.client.reqHeadTimeStamp(
                opened.reqId, contract, whatToShow, useRTH, formatDate
            )
        # IBKR holds a head timestamp request open, against its limit on
        # open historical requests, until it is cancelled.
        with self._cancelling(opened, self.client.cancelHeadTimeStamp):
            return await opened.future

    def reqSmartComponentsAsync(
        self, bboExchange: str
    ) -> Awaitable[list[SmartComponent]]:
        """Async sibling of :meth:`reqSmartComponents`."""
        with self._reqIdRequest(self.wrapper.requests.smartComponents) as opened:
            self.client.reqSmartComponents(opened.reqId, bboExchange)
        return opened.future

    def reqMktDepthExchangesAsync(self) -> Awaitable[list[DepthMktDataDescription]]:
        """Async sibling of :meth:`reqMktDepthExchanges`."""
        return self._startSingletonRequest(
            self.wrapper.requests.mktDepthExchanges,
            SingletonKey("mktDepthExchanges"),
            self.client.reqMktDepthExchanges,
        )

    def reqHistogramDataAsync(
        self, contract: Contract, useRTH: bool, period: str
    ) -> Awaitable[list[HistogramData]]:
        """Async sibling of :meth:`reqHistogramData`."""
        with self._reqIdRequest(
            self.wrapper.requests.histogramData, contract=contract
        ) as opened:
            self.client.reqHistogramData(opened.reqId, contract, useRTH, period)
        return opened.future

    async def reqScannerDataAsync(
        self,
        subscription: ScannerSubscription,
        scannerSubscriptionOptions: Sequence[TagValue] = (),
        scannerSubscriptionFilterOptions: Sequence[TagValue] = (),
    ) -> ScanDataList:
        """Async sibling of :meth:`reqScannerData`."""
        scannerSubscriptionOptions = _tagValueList(scannerSubscriptionOptions)
        scannerSubscriptionFilterOptions = _tagValueList(
            scannerSubscriptionFilterOptions
        )
        dataList = self.reqScannerSubscription(
            subscription,
            scannerSubscriptionOptions or [],
            scannerSubscriptionFilterOptions or [],
        )

        # The request answers dataList itself, which it collects into.
        req = self.wrapper.requests.scannerData.open(
            ReqIdKey(dataList.reqId), container=dataList, answered=lambda _: dataList
        )
        try:
            return await req.future
        finally:
            # However the scan ends (answered, refused, or abandoned by a
            # timeout or cancellation), tear down through the Subscription
            # so the registry indexes drop the entry and
            # ``dataList.updateEvent`` is set done; a bare
            # ``client.cancelScannerSubscription`` would leak the
            # ScannerSub and leave any awaiter on the event hung.
            sub = self.wrapper.subscriptions.get_sub(dataList.reqId)
            if sub is not None:
                sub.close(send_cancel=self.client.isConnected())
            self.wrapper.requests.withdraw(ReqIdKey(dataList.reqId))

    def reqScannerParametersAsync(self) -> Awaitable[str]:
        """Async sibling of :meth:`reqScannerParameters`."""
        return self._startSingletonRequest(
            self.wrapper.requests.scannerParams,
            SingletonKey("scannerParams"),
            self.client.reqScannerParameters,
        )

    async def calculateImpliedVolatilityAsync(
        self,
        contract: Contract,
        optionPrice: float,
        underPrice: float,
        implVolOptions: Sequence[TagValue] = (),
    ) -> OptionComputation | None:
        """Async sibling of :meth:`calculateImpliedVolatility`."""
        implVolOptions = _tagValueList(implVolOptions)
        with self._reqIdRequest(
            self.wrapper.requests.optionComputations, contract=contract
        ) as opened:
            self.client.calculateImpliedVolatility(
                opened.reqId, contract, optionPrice, underPrice, implVolOptions
            )
        with self._cancelling(opened, self.client.cancelCalculateImpliedVolatility):
            return await self._awaitOrTimeout(
                opened.future,
                4,
                "calculateImpliedVolatilityAsync",
                opened.reqId,
                contract,
            )

    async def calculateOptionPriceAsync(
        self,
        contract: Contract,
        volatility: float,
        underPrice: float,
        optPrcOptions: Sequence[TagValue] = (),
    ) -> OptionComputation | None:
        """Async sibling of :meth:`calculateOptionPrice`."""
        optPrcOptions = _tagValueList(optPrcOptions)
        with self._reqIdRequest(
            self.wrapper.requests.optionComputations, contract=contract
        ) as opened:
            self.client.calculateOptionPrice(
                opened.reqId, contract, volatility, underPrice, optPrcOptions
            )
        with self._cancelling(opened, self.client.cancelCalculateOptionPrice):
            return await self._awaitOrTimeout(
                opened.future, 4, "calculateOptionPriceAsync", opened.reqId, contract
            )

    def reqSecDefOptParamsAsync(
        self,
        underlyingSymbol: str,
        futFopExchange: str,
        underlyingSecType: SecType | str,
        underlyingConId: ConId,
    ) -> Awaitable[list[OptionChain]]:
        """Async sibling of :meth:`reqSecDefOptParams`."""
        with self._reqIdRequest(self.wrapper.requests.secDefOptParams) as opened:
            self.client.reqSecDefOptParams(
                opened.reqId,
                underlyingSymbol,
                futFopExchange,
                underlyingSecType,
                underlyingConId,
            )
        return opened.future

    async def reqOptionStrikesAsync(
        self, underlying: Contract, *months: str
    ) -> list[OptionStrikes]:
        """Async sibling of :meth:`reqOptionStrikes`."""
        strikes: dict[_OptionListing, set[float]] = {}
        # One month at a time: IBKR paces these lookups anyway.
        for search in _optionSearches(underlying, months):
            for details in await self.reqContractDetailsAsync(search):
                option = details.contract
                # A futures option search also finds CME event contracts
                # (secType EC): binary payouts, not options.
                if option is None or option.secType != search.secType:
                    continue
                multiplier = Decimal(option.multiplier) if option.multiplier else None
                listing = _OptionListing(
                    expiration=option.lastTradeDateOrContractMonth,
                    tradingClass=option.tradingClass,
                    multiplier=multiplier,
                    underlyingConId=details.underConId,
                )
                strikes.setdefault(listing, set()).add(option.strike)
        chains = [
            OptionStrikes(
                expiration=listing.expiration,
                tradingClass=listing.tradingClass,
                multiplier=listing.multiplier,
                underlyingConId=listing.underlyingConId,
                strikes=tuple(sorted(found)),
            )
            for listing, found in strikes.items()
        ]
        return sorted(
            chains, key=attrgetter("expiration", "tradingClass", "underlyingConId")
        )

    def reqNewsProvidersAsync(self) -> Awaitable[list[NewsProvider]]:
        """Async sibling of :meth:`reqNewsProviders`."""
        return self._startSingletonRequest(
            self.wrapper.requests.newsProviders,
            SingletonKey("newsProviders"),
            self.client.reqNewsProviders,
        )

    def reqNewsArticleAsync(
        self,
        providerCode: str,
        articleId: str,
        newsArticleOptions: Sequence[TagValue] = (),
    ) -> Awaitable[NewsArticle | None]:
        """Async sibling of :meth:`reqNewsArticle`."""
        newsArticleOptions = _tagValueList(newsArticleOptions)
        with self._reqIdRequest(self.wrapper.requests.newsArticle) as opened:
            self.client.reqNewsArticle(
                opened.reqId, providerCode, articleId, newsArticleOptions
            )
        return opened.future

    async def reqHistoricalNewsAsync(
        self,
        conId: ConId,
        providerCodes: str,
        startDateTime: str | datetime.date,
        endDateTime: str | datetime.date,
        totalResults: int,
        historicalNewsOptions: Sequence[TagValue] = (),
        timeout: float = 60,
    ) -> list[HistoricalNews] | None:
        """Async sibling of :meth:`reqHistoricalNews`."""
        historicalNewsOptions = _tagValueList(historicalNewsOptions)
        start = util.formatIBDatetime(startDateTime)
        end = util.formatIBDatetime(endDateTime)
        with self._reqIdRequest(self.wrapper.requests.historicalNews) as opened:
            self.client.reqHistoricalNews(
                opened.reqId,
                conId,
                providerCodes,
                start,
                end,
                totalResults,
                historicalNewsOptions,
            )
        return await self._awaitOrTimeout(
            opened.future, timeout, "reqHistoricalNewsAsync", opened.reqId
        )

    async def requestFAAsync(self, faDataType: FaDataType | int) -> str | None:
        """Async sibling of :meth:`requestFA`. Answers the XML, or None if
        TWS does not answer within 4 seconds."""
        future = self._startSingletonRequest(
            self.wrapper.requests.requestFA,
            CompositeKey("requestFA", (int(faDataType),)),
            lambda: self.client.requestFA(faDataType),
        )
        return await self._awaitOrTimeout(future, 4, "requestFAAsync")

    async def getWshMetaDataAsync(self) -> str:
        """Async sibling of :meth:`getWshMetaData`."""
        if self.wrapper._wshMetaReqId:
            self.cancelWshMetaData()

        self.reqWshMetaData()
        req = self.wrapper.requests.wshData.open(ReqIdKey(self.wrapper._wshMetaReqId))
        future = req.future
        await future

        return future.result()

    async def getWshEventDataAsync(self, data: WshEventData) -> str:
        """Async sibling of :meth:`getWshEventData`."""
        if self.wrapper._wshEventReqId:
            self.cancelWshEventData()

        self.reqWshEventData(data)
        req = self.wrapper.requests.wshData.open(ReqIdKey(self.wrapper._wshEventReqId))
        future = req.future
        await future

        self.cancelWshEventData()
        return future.result()

    def reqUserInfoAsync(self) -> Awaitable[str | None]:
        """Async sibling of :meth:`reqUserInfo`."""
        with self._reqIdRequest(self.wrapper.requests.userInfo) as opened:
            self.client.reqUserInfo(opened.reqId)
        return opened.future

    # --- Public API expansion ----

    def setServerLogLevel(self, logLevel: ServerLogLevel | int) -> None:
        """Set the TWS / IB Gateway server-side log verbosity, a
        :class:`.ServerLogLevel`: 1=SYSTEM, 2=ERROR, 3=WARNING,
        4=INFORMATION, 5=DETAIL. Fire-and-forget.
        """
        self.client.setServerLogLevel(logLevel)

    def reqSoftDollarTiersAsync(self) -> Awaitable[list[SoftDollarTier]]:
        """Fetch the soft-dollar tier list available to this account."""
        with self._reqIdRequest(self.wrapper.requests.softDollarTiers) as opened:
            self.client.reqSoftDollarTiers(opened.reqId)
        return opened.future

    def reqFamilyCodesAsync(self) -> Awaitable[list[FamilyCode]]:
        """Fetch the FamilyCode list (FA users only)."""
        return self._startSingletonRequest(
            self.wrapper.requests.familyCodes,
            SingletonKey("familyCodes"),
            self.client.reqFamilyCodes,
        )

    def cancelHeadTimeStamp(self, reqId: ReqId) -> None:
        """Cancel an in-flight reqHeadTimeStamp.

        Sends the wire cancel and settles the in-flight registry entry
        so the awaiting ``reqHeadTimeStampAsync`` future raises
        ``CancelledError`` instead of hanging forever (TWS does not
        send any End frame after a head-timestamp cancel).
        """
        self.client.cancelHeadTimeStamp(reqId)
        self.wrapper.requests.withdraw(ReqIdKey(reqId))

    def cancelHistogramData(self, reqId: ReqId) -> None:
        """Cancel an in-flight reqHistogramData.

        Settles the registry future so the awaiter wakes; see
        :meth:`cancelHeadTimeStamp` for the rationale.
        """
        self.client.cancelHistogramData(reqId)
        self.wrapper.requests.withdraw(ReqIdKey(reqId))

    def cancelContractData(self, reqId: ReqId) -> None:
        """Cancel an in-flight reqContractDetails.

        Settles the registry future so the awaiter wakes.
        """
        self.client.cancelContractData(reqId)
        self.wrapper.requests.withdraw(ReqIdKey(reqId))

    def cancelHistoricalTicks(self, reqId: ReqId) -> None:
        """Cancel an in-flight reqHistoricalTicks.

        Settles the registry future so the awaiter wakes.
        """
        self.client.cancelHistoricalTicks(reqId)
        self.wrapper.requests.withdraw(ReqIdKey(reqId))

    def queryDisplayGroups(self, reqId: ReqId) -> None:
        """Query the TWS display-group list. Server replies via
        ``Wrapper.displayGroupList(reqId, groups)``."""
        self.client.queryDisplayGroups(reqId)

    def subscribeToGroupEvents(self, reqId: ReqId, groupId: int) -> None:
        """Subscribe to TWS display-group event stream. Updates flow
        via ``Wrapper.displayGroupUpdated(reqId, contractInfo)``."""
        self.client.subscribeToGroupEvents(reqId, groupId)

    def updateDisplayGroup(self, reqId: ReqId, contractInfo: str) -> None:
        """Push a contract change into a TWS display group."""
        self.client.updateDisplayGroup(reqId, contractInfo)

    def unsubscribeFromGroupEvents(self, reqId: ReqId) -> None:
        """Unsubscribe from TWS display-group event stream."""
        self.client.unsubscribeFromGroupEvents(reqId)

    def reqConfigAsync(self) -> Awaitable[ConfigResponse | None]:
        """Fetch the TWS / IB Gateway runtime config. The future settles with
        the raw ``ConfigResponse`` proto carrying nested
        LockAndExitConfig / ApiConfig / MessageConfig / OrdersConfig
        sub-messages, or None when TWS refuses the request."""
        with self._reqIdRequest(self.wrapper.requests.config) as opened:
            self.client.reqConfig(opened.reqId)
        return opened.future

    def updateConfigAsync(
        self,
        lockAndExit: LockAndExitConfig | None = None,
        messages: list[MessageConfig] | None = None,
        api: ApiConfig | None = None,
        orders: OrdersConfig | None = None,
        acceptedWarnings: list[UpdateConfigWarning] | None = None,
        resetAPIOrderSequence: bool = False,
    ) -> Awaitable[UpdateConfigResponse | None]:
        """Push a TWS / IB Gateway config update. The future settles
        with the raw ``UpdateConfigResponse`` proto carrying status +
        changed-fields list, or None when TWS refuses the request."""
        with self._reqIdRequest(self.wrapper.requests.updateConfig) as opened:
            self.client.updateConfig(
                opened.reqId,
                lockAndExit=lockAndExit,
                messages=messages,
                api=api,
                orders=orders,
                acceptedWarnings=acceptedWarnings,
                resetAPIOrderSequence=resetAPIOrderSequence,
            )
        return opened.future


if __name__ == "__main__":
    loop = util.getLoop()
    loop.set_debug(True)
    util.logToConsole(logging.DEBUG)
    ib = IB()
    ib.connect("127.0.0.1", 7497, clientId=1)
    ib.disconnect()
