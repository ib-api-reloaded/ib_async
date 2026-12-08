"""Internal request correlation registry.

Each in-flight request is tracked as a :class:`Request` under a typed
:class:`RequestKey`. A request holds:

* the :class:`asyncio.Future` the caller awaits;
* the container that response handlers append rows to;
* metadata: the originating contract and, for a request shared by
  concurrent callers, each caller's own future.

Each kind of request has its own :class:`RequestTable`, typed by what the
request answers and by the rows it collects. IB opens a request in the
table of its kind and the wrapper answers it there, so the answer's type is
checked against the IB method's. The :class:`RequestRegistry` holds the
tables and indexes every request by key across them. It also counts the
answers still expected for requests whose callers stopped waiting, so those
messages are not mistaken for live updates. The error handler, the decoder
and IB's cancels have only a key or a reqId; they use the registry.

Key types are distinct so lookups cannot cross namespaces. IBKR uses one
counter for both request IDs and order IDs; typed keys keep the internal
mapping unambiguous.

A request can end in three ways:

* **Answered.** Rows arrive (:meth:`RequestTable.append`), then the end
  message (:meth:`~RequestTable.finish`, :meth:`~RequestTable.finishRows`)
  or an error (:meth:`RequestRegistry.refuse`,
  :meth:`~RequestRegistry.set_error`). This settles the future and every
  follower's future.
* **Withdrawn.** The request is cancelled here because IBKR will not answer
  it: IBKR was told to cancel it, or it was never sent
  (:meth:`~RequestRegistry.cancel`, :meth:`~RequestRegistry.withdraw`).
  Awaiters get CancelledError and no answer is expected.
* **Abandoned.** The caller stops waiting first (a timeout or a cancelled
  task), so the future is done before the answer arrives. IBKR still
  answers, in the order the requests were sent. The registry counts the
  expected answers per key and discards the next rows and end message for
  that key. After that, messages for the key go to a newer request or are
  treated as live updates (:meth:`~RequestRegistry.answering`). An expected
  answer that has not arrived after ``OWED_FOR`` seconds is forgotten.

:mod:`ib_async.ib` opens, shares and cancels requests. :mod:`ib_async.wrapper`
answers them, moves a request that IBKR asks to have resent, and opens one
to refill bars. The per-tick dispatch path does not use this module; it uses
a separate flat ``reqId -> Ticker`` mapping.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import KW_ONLY, dataclass, field
from typing import TYPE_CHECKING, Generic, Never, Protocol, TypeAlias, TypeVar

from ib_async.objects import HistoricalSchedule
from ib_async.order import OrderState
from ib_async.runtime import RequestState, Tally
from ib_async.util import getLoop

if TYPE_CHECKING:
    from datetime import date, datetime

    from ib_async._pb.ConfigResponse_pb2 import ConfigResponse
    from ib_async._pb.UpdateConfigResponse_pb2 import UpdateConfigResponse
    from ib_async.contract import (
        Contract,
        ContractDescription,
        ContractDetails,
        ScanData,
    )
    from ib_async.ids import OrderId, ReqId
    from ib_async.objects import (
        BarData,
        DepthMktDataDescription,
        FamilyCode,
        Fill,
        HistogramData,
        HistoricalNews,
        HistoricalTick,
        HistoricalTickBidAsk,
        HistoricalTickLast,
        NewsArticle,
        NewsProvider,
        OptionChain,
        OptionComputation,
        Position,
        PriceIncrement,
        ScanDataList,
        SmartComponent,
        SoftDollarTier,
    )
    from ib_async.order import Trade

_logger = logging.getLogger("ib_async.requests")

#: What a request answers.
T = TypeVar("T")
#: A row a request collects. ``Never`` for a request answered with a value.
R = TypeVar("R")

#: A shared request's arguments that its answer does not show.
RequestArgs: TypeAlias = tuple[str | int, ...]


# --------------------------------------------------------------------------
# Discriminated key types
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RequestKey:
    """Tagged-union base class for request keys.

    Use one of the four concrete subclasses so the registry's namespace
    stays disjoint by type. Two keys are equal iff their concrete type
    and field values match.
    """


@dataclass(frozen=True, slots=True)
class ReqIdKey(RequestKey):
    """Wraps an IBKR-allocated sequential request ID.

    Used for one-shot data requests whose reqId is assigned client-side
    via ``Client.getReqId()`` and echoed back on every response and the
    end-of-stream callback (e.g. ``reqContractDetails``,
    ``reqHistoricalData``, ``reqExecutions``).
    """

    reqId: ReqId


@dataclass(frozen=True, slots=True)
class SingletonKey(RequestKey):
    """A globally-named request whose response stream has no reqId on the
    wire.

    Examples: ``openOrders``, ``completedOrders``, ``positions``,
    ``currentTime``, ``mktDepthExchanges``, ``newsProviders``,
    ``scannerParams``, ``accountValues``.
    """

    name: str


@dataclass(frozen=True, slots=True)
class CompositeKey(RequestKey):
    """Parameterised singleton: a name plus a tuple of arguments.

    Example: ``CompositeKey("marketRule", (marketRuleId,))`` keeps
    distinct in-flight requests for distinct rule IDs without colliding
    in the global namespace.
    """

    name: str
    args: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class WhatIfKey(RequestKey):
    """Wraps the orderId of a ``placeOrder(whatIf=True)`` request.

    Distinct from :class:`ReqIdKey` so a stray contract-details error
    using the same numeric id cannot collide with a margin-impact
    future.
    """

    orderId: OrderId


# --------------------------------------------------------------------------
# Request record
# --------------------------------------------------------------------------


@dataclass(slots=True)
class Request(Generic[T, R]):
    """One in-flight request and its accumulated state.

    When ``settled`` is True the entry has been removed from the registry
    because the request was answered, withdrawn (``withdrawn`` is set) or
    abandoned; see the module docstring. A request whose future is done is
    finished even if its entry has not been removed yet.
    """

    key: RequestKey
    future: asyncio.Future[T]
    # The requests of its table, by key. The registry keeps the request
    # there and in its own index (RequestRegistry._add, _remove).
    byKey: dict[RequestKey, Request[T, R]] = field(repr=False, compare=False)
    container: list[R] = field(default_factory=list)
    contract: Contract | None = None
    # Makes the answer from the rows when the end message comes. None for
    # a request answered with a value.
    answered: Callable[[list[R]], T] | None = None
    # Makes the answer from the error code and message when IBKR refuses
    # the request, unless refusals raise (IB.RaiseRequestErrors). If None,
    # the answer is what ``answered`` makes of the rows.
    refusal: Callable[[int, str], T] | None = None
    # Arguments of a shared request that are not visible in its answer.
    # A caller with different arguments cannot share the request.
    args: RequestArgs = ()
    # One future per caller still waiting on a shared request
    # (see RequestTable.share).
    followers: list[asyncio.Future[T]] = field(default_factory=list)
    settled: bool = False
    # Set by cancel(): IBKR was already told to cancel, or was never asked.
    withdrawn: bool = False

    @property
    def live(self) -> bool:
        return not self.settled and not self.future.done()

    @property
    def done(self) -> bool:
        """True once the future is done: answered, failed or cancelled."""
        return self.future.done()

    @property
    def callers(self) -> int:
        """Number of callers waiting on a shared request."""
        return len(self.followers)

    @property
    def reqId(self) -> ReqId:
        """The current reqId of a request on a :class:`ReqIdKey`.

        A bust event (10225) resends the request under a new reqId and
        moves its key (:meth:`RequestRegistry.move`), so read the reqId
        from the key when cancelling instead of storing it."""
        if not isinstance(self.key, ReqIdKey):
            raise TypeError(f"{self.key!r} is no reqId's")
        return self.key.reqId

    def settle(self, result: T) -> None:
        """Settle the future and all follower futures with ``result``."""
        self.settled = True
        for future in (self.future, *self.followers):
            if not future.done():
                future.set_result(result)

    def answerRows(self) -> None:
        """Settle with the answer the rows make."""
        answered = self.answered
        if answered is None:
            self.fail(TypeError(f"{self.key!r} answers a value, not rows"))
        else:
            self.settle(answered(self.container))

    def refuse(self, code: int, text: str) -> None:
        """Settle with the answer to a refusal: what ``refusal`` makes of
        the error, or else what ``answered`` makes of the rows."""
        if self.refusal is not None:
            self.settle(self.refusal(code, text))
        elif self.answered is not None:
            self.settle(self.answered(self.container))
        else:
            # Only requests by reqId or orderId are refused; their kinds
            # all have an answer for it.
            self.fail(RuntimeError(f"{self.key!r} has no answer to refusal {code}"))

    def fail(self, exc: BaseException) -> None:
        """Fail the future and all follower futures with ``exc``."""
        self.settled = True
        for future in (self.future, *self.followers):
            if not future.done():
                future.set_exception(exc)
        if self.followers and not self.future.cancelled():
            # The followers pass the error to their awaiters. Nothing awaits
            # the shared future, so retrieve its exception here.
            self.future.exception()

    def disconnect(self, exc: BaseException) -> None:
        """Fail the request with ``exc`` and mark each failure set here as
        read (see :meth:`RequestRegistry.fail_all`)."""
        failing = [f for f in (self.future, *self.followers) if not f.done()]
        self.fail(exc)
        for future in failing:
            future.exception()

    def cancel(self, reason: str) -> None:
        """Withdraw the request: its awaiters get CancelledError."""
        self.settled = True
        self.withdrawn = True
        for future in (self.future, *self.followers):
            future.cancel(reason)

    def enlist(self) -> None:
        """Add the request to its table."""
        self.byKey[self.key] = self

    def unlist(self) -> None:
        """Remove the request from its table."""
        del self.byKey[self.key]

    def rekey(self, newKey: RequestKey) -> None:
        """Move the request to ``newKey`` in its table."""
        del self.byKey[self.key]
        self.key = newKey
        self.byKey[newKey] = self


class _Entry(Protocol):
    """A request of any kind, as the registry handles it: by key, without
    its answer type."""

    settled: bool

    @property
    def key(self) -> RequestKey: ...

    @property
    def contract(self) -> Contract | None: ...

    @property
    def live(self) -> bool: ...

    @property
    def done(self) -> bool: ...

    @property
    def callers(self) -> int: ...

    @property
    def withdrawn(self) -> bool: ...

    @property
    def reqId(self) -> ReqId: ...

    def refuse(self, code: int, text: str) -> None: ...

    def fail(self, exc: BaseException) -> None: ...

    def disconnect(self, exc: BaseException) -> None: ...

    def cancel(self, reason: str) -> None: ...

    def enlist(self) -> None: ...

    def unlist(self) -> None: ...

    def rekey(self, newKey: RequestKey) -> None: ...


# Seconds to keep expecting an answer for an abandoned request. IBKR may
# never send it (for example, a refusal that does not name the request).
# Without a limit, the stale expectation would swallow the answer to the
# key's next request.
OWED_FOR = 60.0


@dataclass(frozen=True, slots=True)
class _Owed:
    """Number of answers expected for abandoned requests of one key, and
    the deadline after which they are forgotten."""

    count: int
    until: float


@dataclass(frozen=True, slots=True)
class Shared(Generic[T]):
    """A caller's share of a request (see :meth:`RequestTable.share`)."""

    future: asyncio.Future[T]  # this caller's future
    isNew: bool  # True if the request is new and this caller must send it


def refusedAsNone(_code: int, _text: str) -> None:
    """``refused`` for a single-object request: answer None when IBKR
    refuses it."""
    return None


def refusedAsEmptySchedule(_code: int, _text: str) -> HistoricalSchedule:
    """``refused`` for reqHistoricalSchedule: answer an empty schedule when
    IBKR refuses it, as on its timeout."""
    return HistoricalSchedule()


def refusedWhatIf(code: int, text: str) -> OrderState:
    """``refused`` for a whatIf order: answer an OrderState that carries
    the refusal."""
    return OrderState(whatIfErrorCode=code, whatIfErrorString=text)


def asRows(rows: list[R]) -> list[R]:
    """``answered`` for a request that answers the rows it collected."""
    return rows


# --------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------


@dataclass(slots=True, eq=False)
class RequestTable(Generic[T, R]):
    """The in-flight requests of one kind, typed by what they answer (T)
    and the rows they collect (R).

    ``answered`` makes the answer from the rows at the end message
    (:meth:`finishRows`); a request may bring its own when it opens.
    ``refused`` makes the answer to a refusal; without it a refused
    request answers what ``answered`` makes of its rows. Lookups are
    O(1); late or duplicate callbacks are no-ops.
    """

    _registry: RequestRegistry = field(repr=False)
    _: KW_ONLY
    answered: Callable[[list[R]], T] | None = None
    refused: Callable[[int, str], T] | None = None
    _reqs: dict[RequestKey, Request[T, R]] = field(
        default_factory=dict, init=False, repr=False
    )

    def __contains__(self, key: RequestKey) -> bool:
        req = self._reqs.get(key)
        return req is not None and req.live

    def get(self, key: RequestKey) -> Request[T, R] | None:
        """Return the live :class:`Request` for ``key``, or ``None``.

        A finished request is treated as absent.
        """
        req = self._reqs.get(key)
        if req is None or not req.live:
            return None
        return req

    def open(
        self,
        key: RequestKey,
        *,
        container: list[R] | None = None,
        contract: Contract | None = None,
        args: RequestArgs = (),
        answered: Callable[[list[R]], T] | None = None,
    ) -> Request[T, R]:
        """Open a request for ``key``, awaited on ``request.future``.

        Raises :class:`RuntimeError` if a live request for the key exists,
        in any table, instead of silently replacing it. Use :meth:`share`
        for a request shared among callers.

        ``container`` defaults to a fresh empty list. ``answered``
        replaces the table's for this request.
        """
        registry = self._registry
        registry._clear(key)
        future: asyncio.Future[T] = getLoop().create_future()
        req = Request(
            key=key,
            future=future,
            byKey=self._reqs,
            container=[] if container is None else container,
            contract=contract,
            answered=self.answered if answered is None else answered,
            refusal=self.refused,
            args=args,
        )
        registry._add(req)
        # If the awaiter finishes the future (a timeout or a cancelled
        # task), remove the request. Otherwise it would stay registered
        # and keep collecting late data.
        future.add_done_callback(lambda _: registry._abandoned(req))
        return req

    @contextlib.contextmanager
    def sending(
        self,
        key: RequestKey,
        *,
        container: list[R] | None = None,
        contract: Contract | None = None,
        answered: Callable[[list[R]], T] | None = None,
    ) -> Iterator[Request[T, R]]:
        """Open a request for ``key`` (see :meth:`open`) for the block that
        sends it.

        The block holds the wire ``client.req*`` call. If it raises (the
        encoder refused an argument), nothing was sent and no answer
        comes, so the request is cancelled and the exception propagates.
        The caller never gets the future; left open, the request would
        wait until the next disconnect. ``open`` runs before the block, so
        a request already in flight is refused before anything is sent.
        """
        req = self.open(key, container=container, contract=contract, answered=answered)
        try:
            yield req
        except BaseException:
            self._registry.cancel(key, "not sent", sent=False)
            raise

    def share(self, key: RequestKey, *, args: RequestArgs = ()) -> Shared[T]:
        """Join the request for ``key`` that concurrent callers share.

        Returns this caller's own future and whether the request is new
        (the caller must send it) or already in flight.

        The future settles when the request does. Cancelling it (a timeout
        or a cancelled task) leaves the request running for the other
        callers. When the last caller leaves, the request is cancelled.
        ``args`` are request arguments that are not visible in the answer.
        If they differ from the live request's ``args``, :class:`ValueError`
        is raised, because that answer would not match this request.
        """
        req = self.get(key)
        isNew = req is None
        if req is None:
            req = self.open(key, args=args)
        elif req.args != args:
            raise ValueError(
                f"{key!r} is in flight with {req.args!r}; one with {args!r} "
                "must wait for its answer"
            )
        else:
            self._registry.tally.requestsJoined += 1
        shared = req
        mine: asyncio.Future[T] = shared.future.get_loop().create_future()

        def leave(_: asyncio.Future[T]) -> None:
            if not mine.cancelled():
                return
            shared.followers.remove(mine)
            if not shared.followers:
                shared.future.cancel()

        shared.followers.append(mine)
        mine.add_done_callback(leave)
        return Shared(mine, isNew)

    def append(self, key: RequestKey, row: R) -> bool:
        """Append ``row`` to the request's container. No-op if the
        request is missing or finished, or the row belongs to an
        abandoned request. Returns True if the row was appended."""
        req = self._reqs.get(key)
        if self._registry._owing(key) or req is None or not req.live:
            return False
        req.container.append(row)
        return True

    def extend(self, key: RequestKey, rows: Sequence[R]) -> None:
        """Extend the request's container with ``rows``.

        Same as :meth:`append`, for callbacks that deliver several rows
        at once (e.g. historical ticks).
        """
        req = self._reqs.get(key)
        if self._registry._owing(key) or req is None or not req.live:
            return
        req.container.extend(rows)

    def finish(self, key: RequestKey, value: T) -> None:
        """Finish the request for ``key`` with ``value``. Idempotent. An
        end message for an abandoned request settles nothing."""
        req = self._ending(key)
        if req is not None:
            self._registry.tally.requestsAnswered += 1
            req.settle(value)

    def finishRows(self, key: RequestKey) -> None:
        """Finish the request for ``key`` with the answer its rows make.
        Idempotent. An end message for an abandoned request settles
        nothing."""
        req = self._ending(key)
        if req is not None:
            self._registry.tally.requestsAnswered += 1
            req.answerRows()

    def _ending(self, key: RequestKey) -> Request[T, R] | None:
        """Handle an end message for ``key``.

        Removes and returns the request of this table it ends, or returns
        None if the message belongs to an abandoned request."""
        registry = self._registry
        if registry._endOwed(key):
            return None
        req = self._reqs.get(key)
        if req is not None:
            registry._remove(req)
        return req


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------


@dataclass(slots=True, eq=False)
class RequestRegistry:
    """Owns the lifecycle of in-flight :class:`Request` entries.

    Holds one :class:`RequestTable` per kind of request, and indexes every
    request by key across them. Lookups by key are O(1); counting and
    iterating walk the entries. The per-tick dispatch path does not use
    this object. Methods are idempotent where needed, so late or duplicate
    callbacks are no-ops instead of raising KeyError. The module docstring
    describes how a request ends and how answers for abandoned requests
    are kept apart from live updates.
    """

    # Clock used for the OWED_FOR deadlines, in seconds.
    clock: Callable[[], float] = time.monotonic
    # The session's counters (ib_async.runtime), shared with the registry
    # that replaces this one after a disconnect. Each request's end is
    # counted once, where it ends.
    tally: Tally = field(default_factory=Tally)
    # Every request, of every table, by key.
    _reqs: dict[RequestKey, _Entry] = field(default_factory=dict, init=False)
    # Per key, the answers still expected for abandoned requests. Ordered
    # by deadline, oldest first: an entry is always (re)inserted with the
    # latest deadline.
    _owed: dict[RequestKey, _Owed] = field(default_factory=dict, init=False)

    # -- tables: singletons and composites --------------------------------
    currentTime: RequestTable[datetime, Never] = field(init=False, repr=False)
    currentTimeInMillis: RequestTable[int, Never] = field(init=False, repr=False)
    nextValidId: RequestTable[OrderId, Never] = field(init=False, repr=False)
    accountValues: RequestTable[None, Never] = field(init=False, repr=False)
    openOrders: RequestTable[list[Trade], Trade] = field(init=False, repr=False)
    completedOrders: RequestTable[list[Trade], Trade] = field(init=False, repr=False)
    positions: RequestTable[list[Position], Position] = field(init=False, repr=False)
    mktDepthExchanges: RequestTable[list[DepthMktDataDescription], Never] = field(
        init=False, repr=False
    )
    scannerParams: RequestTable[str, Never] = field(init=False, repr=False)
    newsProviders: RequestTable[list[NewsProvider], Never] = field(
        init=False, repr=False
    )
    familyCodes: RequestTable[list[FamilyCode], Never] = field(init=False, repr=False)
    marketRule: RequestTable[list[PriceIncrement], Never] = field(
        init=False, repr=False
    )
    requestFA: RequestTable[str, Never] = field(init=False, repr=False)
    # -- tables: by reqId -------------------------------------------------
    snapshots: RequestTable[None, Never] = field(init=False, repr=False)
    accountUpdatesMulti: RequestTable[None, Never] = field(init=False, repr=False)
    accountSummary: RequestTable[None, Never] = field(init=False, repr=False)
    executions: RequestTable[list[Fill], Fill] = field(init=False, repr=False)
    positionsMulti: RequestTable[list[Position], Position] = field(
        init=False, repr=False
    )
    contractDetails: RequestTable[list[ContractDetails], ContractDetails] = field(
        init=False, repr=False
    )
    matchingSymbols: RequestTable[list[ContractDescription], Never] = field(
        init=False, repr=False
    )
    historicalData: RequestTable[list[BarData], BarData] = field(init=False, repr=False)
    # Refills of answered bars after a resend (Wrapper.resubscribe).
    refills: RequestTable[list[BarData] | None, BarData] = field(init=False, repr=False)
    historicalSchedule: RequestTable[HistoricalSchedule, Never] = field(
        init=False, repr=False
    )
    historicalTicks: RequestTable[list[HistoricalTick], HistoricalTick] = field(
        init=False, repr=False
    )
    historicalTicksBidAsk: RequestTable[
        list[HistoricalTickBidAsk], HistoricalTickBidAsk
    ] = field(init=False, repr=False)
    historicalTicksLast: RequestTable[list[HistoricalTickLast], HistoricalTickLast] = (
        field(init=False, repr=False)
    )
    headTimestamp: RequestTable[datetime | date | None, Never] = field(
        init=False, repr=False
    )
    smartComponents: RequestTable[list[SmartComponent], Never] = field(
        init=False, repr=False
    )
    histogramData: RequestTable[list[HistogramData], Never] = field(
        init=False, repr=False
    )
    softDollarTiers: RequestTable[list[SoftDollarTier], Never] = field(
        init=False, repr=False
    )
    # Each request answers the ScanDataList it brings (see IB.reqScannerDataAsync).
    scannerData: RequestTable[ScanDataList, ScanData] = field(init=False, repr=False)
    optionComputations: RequestTable[OptionComputation | None, Never] = field(
        init=False, repr=False
    )
    secDefOptParams: RequestTable[list[OptionChain], OptionChain] = field(
        init=False, repr=False
    )
    newsArticle: RequestTable[NewsArticle | None, Never] = field(init=False, repr=False)
    historicalNews: RequestTable[list[HistoricalNews], HistoricalNews] = field(
        init=False, repr=False
    )
    wshData: RequestTable[str, Never] = field(init=False, repr=False)
    userInfo: RequestTable[str | None, Never] = field(init=False, repr=False)
    config: RequestTable[ConfigResponse | None, Never] = field(init=False, repr=False)
    updateConfig: RequestTable[UpdateConfigResponse | None, Never] = field(
        init=False, repr=False
    )
    # -- tables: by orderId -----------------------------------------------
    whatIf: RequestTable[OrderState, Never] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.currentTime = RequestTable(self)
        self.currentTimeInMillis = RequestTable(self)
        self.nextValidId = RequestTable(self)
        self.accountValues = RequestTable(self, refused=refusedAsNone)
        self.openOrders = RequestTable(self, answered=asRows)
        self.completedOrders = RequestTable(self, answered=asRows)
        self.positions = RequestTable(self, answered=asRows)
        self.mktDepthExchanges = RequestTable(self, refused=lambda _c, _t: [])
        self.scannerParams = RequestTable(self, refused=lambda _c, _t: "")
        self.newsProviders = RequestTable(self, refused=lambda _c, _t: [])
        self.familyCodes = RequestTable(self, refused=lambda _c, _t: [])
        self.marketRule = RequestTable(self, refused=lambda _c, _t: [])
        self.requestFA = RequestTable(self, refused=lambda _c, _t: "")
        self.snapshots = RequestTable(self, refused=refusedAsNone)
        self.accountUpdatesMulti = RequestTable(self, refused=refusedAsNone)
        self.accountSummary = RequestTable(self, refused=refusedAsNone)
        self.executions = RequestTable(self, answered=asRows)
        self.positionsMulti = RequestTable(self, answered=asRows)
        self.contractDetails = RequestTable(self, answered=asRows)
        self.matchingSymbols = RequestTable(self, refused=lambda _c, _t: [])
        self.historicalData = RequestTable(self, answered=asRows)
        self.refills = RequestTable(self, answered=asRows, refused=refusedAsNone)
        self.historicalSchedule = RequestTable(self, refused=refusedAsEmptySchedule)
        self.historicalTicks = RequestTable(self, answered=asRows)
        self.historicalTicksBidAsk = RequestTable(self, answered=asRows)
        self.historicalTicksLast = RequestTable(self, answered=asRows)
        self.headTimestamp = RequestTable(self, refused=refusedAsNone)
        self.smartComponents = RequestTable(self, refused=lambda _c, _t: [])
        self.histogramData = RequestTable(self, refused=lambda _c, _t: [])
        self.softDollarTiers = RequestTable(self, refused=lambda _c, _t: [])
        self.scannerData = RequestTable(self)
        self.optionComputations = RequestTable(self, refused=refusedAsNone)
        self.secDefOptParams = RequestTable(self, answered=asRows)
        self.newsArticle = RequestTable(self, refused=refusedAsNone)
        self.historicalNews = RequestTable(self, answered=asRows)
        self.wshData = RequestTable(self, refused=lambda _c, _t: "")
        self.userInfo = RequestTable(self, refused=refusedAsNone)
        self.config = RequestTable(self, refused=refusedAsNone)
        self.updateConfig = RequestTable(self, refused=refusedAsNone)
        self.whatIf = RequestTable(self, refused=refusedWhatIf)

    # -- queries ---------------------------------------------------------

    def __contains__(self, key: RequestKey) -> bool:
        req = self._reqs.get(key)
        return req is not None and req.live

    def __len__(self) -> int:
        return len(self._live())

    def __iter__(self) -> Iterator[_Entry]:
        """The live requests."""
        return iter(self._live())

    def _live(self) -> list[_Entry]:
        return [req for req in self._reqs.values() if req.live]

    def answering(self, key: RequestKey) -> bool:
        """Return True if messages for ``key`` belong to a request.

        That is a live request, or an abandoned one whose answer is still
        expected. Messages that belong to no request are live updates."""
        return key in self._reqs or self._owing(key) > 0

    def _owing(self, key: RequestKey) -> int:
        """Number of answers still expected for ``key``; drops the count
        once its deadline has passed."""
        owed = self._owed.get(key)
        if owed is None:
            return 0
        if self.clock() > owed.until:
            del self._owed[key]
            self.tally.answersForgotten += owed.count
            _logger.debug("%r: no longer waiting for %d owed answers", key, owed.count)
            return 0
        return owed.count

    def find_by_reqid(self, reqId: ReqId) -> _Entry | None:
        """Return the request whose key is ``ReqIdKey(reqId)`` or
        ``WhatIfKey(reqId)``, or ``None``.

        Used by the error handler, which only has the integer ``reqId``
        and does not know which key type the request was opened with.
        """

        for key in (ReqIdKey(reqId), WhatIfKey(reqId)):
            req = self._reqs.get(key)
            if req is not None and req.live:
                return req
        return None

    def entry(self, key: RequestKey) -> _Entry | None:
        """Return the live request for ``key``, of any table, or ``None``.

        A finished request is treated as absent.
        """

        req = self._reqs.get(key)
        if req is None or not req.live:
            return None
        return req

    # -- lifecycle -------------------------------------------------------

    def _clear(self, key: RequestKey) -> None:
        """Make way for a new request on ``key``.

        Raises :class:`RuntimeError` if a live request for the key exists.
        An abandoned one not yet removed is removed, and its answer is
        still expected."""
        existing = self._reqs.get(key)
        if existing is not None:
            if existing.live:
                raise RuntimeError(f"request already in flight: {key!r}")
            self._abandoned(existing)

    def _add(self, req: _Entry) -> None:
        """Add ``req`` to the index and to its table."""
        self._reqs[req.key] = req
        req.enlist()
        self.tally.requestsOpened += 1

    def _remove(self, req: _Entry) -> None:
        """Remove ``req`` from the index and from its table."""
        del self._reqs[req.key]
        req.unlist()

    def move(self, key: RequestKey, newKey: RequestKey) -> _Entry | None:
        """Move the request for ``key`` to ``newKey`` after it is resent
        under that key. Returns the request, or None if there is none."""
        req = self._reqs.pop(key, None)
        if req is not None:
            req.rekey(newKey)
            self._reqs[newKey] = req
        return req

    def _abandoned(self, req: _Entry) -> None:
        """Remove ``req`` after its caller stopped waiting, and expect its
        answer for the next ``OWED_FOR`` seconds."""
        key = req.key
        if self._reqs.get(key) is not req:
            return
        self._remove(req)
        req.settled = True
        self.tally.requestsAbandoned += 1
        now = self.clock()
        count = self._owing(key) + 1
        # Reinsert at the end with the latest deadline. This keeps entries
        # in deadline order, with expired ones at the front.
        self._owed.pop(key, None)
        self._owed[key] = _Owed(count, now + OWED_FOR)
        _logger.debug("%r: ended before its answer, which is owed", key)
        for expired in [k for k, o in self._owed.items() if o.until < now]:
            self.tally.answersForgotten += self._owed.pop(expired).count
            _logger.debug("%r: no longer waiting for its owed answers", expired)

    def _endOwed(self, key: RequestKey) -> bool:
        """Count an end message for ``key`` against its owed answers.
        Returns True if it was one, so it settles nothing."""
        owed = self._owing(key)
        if not owed:
            return False
        if owed > 1:
            self._owed[key] = _Owed(owed - 1, self._owed[key].until)
        else:
            del self._owed[key]
        self.tally.answersDiscarded += 1
        _logger.debug("%r: an owed answer ended, settling nothing", key)
        return True

    def _ended(self, key: RequestKey) -> _Entry | None:
        """Handle an end message for ``key``.

        Removes and returns the request it ends, or returns None if the
        message belongs to an abandoned request."""
        if self._endOwed(key):
            return None
        req = self._reqs.get(key)
        if req is not None:
            self._remove(req)
        return req

    def withdraw(self, key: RequestKey) -> None:
        """The request for ``key`` was cancelled with IBKR. Stop expecting
        any answer for it, live or abandoned."""
        self._owed.pop(key, None)
        self.cancel(key, "cancelled")

    def owedReqIdKey(self, reqId: ReqId) -> RequestKey | None:
        """Return ``ReqIdKey(reqId)`` or ``WhatIfKey(reqId)`` if it belongs
        to an abandoned request whose answer is still expected, else None."""
        for key in (ReqIdKey(reqId), WhatIfKey(reqId)):
            if self._owing(key):
                return key
        return None

    def set_error(self, key: RequestKey, exc: BaseException) -> None:
        """Fail the request for ``key`` with ``exc``. Idempotent."""

        req = self._ended(key)
        if req is not None:
            self.tally.requestsFailed += 1
            req.fail(exc)

    def refuse(self, key: RequestKey, errorCode: int, errorString: str) -> None:
        """Settle a request that IBKR refused, with the answer its table
        gives a refusal. Idempotent. A refusal of an abandoned request
        settles nothing."""

        req = self._ended(key)
        if req is not None:
            self.tally.requestsRefused += 1
            req.refuse(errorCode, errorString)

    def cancel(self, key: RequestKey, reason: str = "", *, sent: bool = True) -> None:
        """Cancel a request that IBKR will not answer, because it was
        cancelled with IBKR or, with ``sent=False``, never sent.

        The awaiter and all followers get :class:`asyncio.CancelledError`.
        Answers expected for earlier abandoned requests of the key are
        still expected; :meth:`withdraw` clears those too. Idempotent."""

        req = self._reqs.get(key)
        if req is None:
            return
        self._remove(req)
        if sent:
            self.tally.requestsWithdrawn += 1
        else:
            self.tally.requestsNotSent += 1
        req.cancel(reason or repr(key))

    def fail_all(self, exc: BaseException) -> None:
        """Settle every live request with ``exc``.

        Used on disconnect so no awaiter hangs on a future that will never
        resolve. Afterwards the registry is empty and no answers are
        expected.

        The client reports the disconnect itself (``apiEnd``,
        ``IB.disconnectedEvent``). A caller that dropped its future before
        the disconnect gets no second report: each failure set here is
        marked as read, so the loop does not report "Future exception was
        never retrieved". An awaiter still gets ``exc`` raised.
        """

        for req in list(self._reqs.values()):
            # A request whose caller already stopped waiting (its removal
            # still pending on the loop) ended as abandoned.
            if req.done:
                self.tally.requestsAbandoned += 1
            else:
                self.tally.requestsDisconnected += 1
            self._remove(req)
            req.disconnect(exc)
        self._owed.clear()

    def state(self) -> RequestState:
        """The requests waiting for an answer, by kind of key. Reading it
        changes nothing: expired owed answers are left out, not dropped."""
        reqIds = singletons = composites = whatIfs = callers = 0
        for req in self._reqs.values():
            if not req.live:
                continue
            key = req.key
            if isinstance(key, ReqIdKey):
                reqIds += 1
            elif isinstance(key, SingletonKey):
                singletons += 1
            elif isinstance(key, CompositeKey):
                composites += 1
            elif isinstance(key, WhatIfKey):
                whatIfs += 1
            callers += req.callers
        now = self.clock()
        owed = 0
        for entry in self._owed.values():
            if entry.until >= now:
                owed += entry.count
        return RequestState(
            reqIdRequests=reqIds,
            singletonRequests=singletons,
            compositeRequests=composites,
            whatIfRequests=whatIfs,
            waitingCallers=callers,
            owedAnswers=owed,
        )
