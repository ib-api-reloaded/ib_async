"""Order types used by Interactive Brokers."""

from __future__ import annotations

import copy
import dataclasses
import numbers
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from types import GenericAlias, MappingProxyType, UnionType
from typing import ClassVar, NamedTuple, Self, TypeAlias, get_args, get_type_hints

from eventkit import Event

from .contract import Contract, TagValue
from .ids import ClientId, ConId, OrderId, PermId
from .objects import Fill, SoftDollarTier, TradeLogEntry, _CommissionAlias
from .util import (
    UNSET_DOUBLE,
    dataclassDisplayFields,
    dataclassDisplayPairs,
    dataclassRepr,
)


@dataclass
class Order:
    """
    Order for trading contracts.

    https://interactivebrokers.github.io/tws-api/available_orders.html
    """

    orderId: OrderId = 0
    clientId: ClientId = 0
    permId: PermId = 0
    action: str = ""
    # Primary quantity / price fields are ``Decimal | None`` — ``None``
    # means the wire didn't carry a value, which is falsy under
    # ``if order.lmtPrice:`` checks. ``Decimal('NaN')`` would be
    # silently truthy and break those checks across user code.
    totalQuantity: Decimal | None = None
    orderType: str = ""
    lmtPrice: Decimal | None = None
    auxPrice: Decimal | None = None
    tif: str = ""
    activeStartTime: str = ""
    activeStopTime: str = ""
    ocaGroup: str = ""
    ocaType: int = 0
    orderRef: str = ""
    transmit: bool = True
    parentId: OrderId = 0
    blockOrder: bool = False
    sweepToFill: bool = False
    displaySize: int = 0
    triggerMethod: int = 0
    outsideRth: bool = False
    hidden: bool = False
    goodAfterTime: str = ""
    goodTillDate: str = ""
    rule80A: str = ""
    allOrNone: bool = False
    # ``None`` is the unset sentinel for every optional numeric field —
    # the wire encoder translates None to IBKR's UNSET_INTEGER / UNSET_DOUBLE
    # magic values at send time, but user code never sees those.
    minQty: int | None = None
    percentOffset: Decimal | None = None
    overridePercentageConstraints: bool = False
    trailStopPrice: Decimal | None = None
    trailingPercent: Decimal | None = None
    faGroup: str = ""
    faMethod: str = ""
    faPercentage: str = ""
    designatedLocation: str = ""
    openClose: str = "O"
    origin: int = 0
    shortSaleSlot: int = 0
    exemptCode: int = -1
    discretionaryAmt: float = 0.0
    optOutSmartRouting: bool = False
    startingPrice: Decimal | None = None
    stockRefPrice: Decimal | None = None
    delta: Decimal | None = None
    stockRangeLower: Decimal | None = None
    stockRangeUpper: Decimal | None = None
    randomizePrice: bool = False
    randomizeSize: bool = False
    volatility: Decimal | None = None
    volatilityType: int | None = None
    deltaNeutralOrderType: str = ""
    deltaNeutralAuxPrice: Decimal | None = None
    deltaNeutralConId: ConId = 0
    deltaNeutralSettlingFirm: str = ""
    deltaNeutralClearingAccount: str = ""
    deltaNeutralClearingIntent: str = ""
    deltaNeutralOpenClose: str = ""
    deltaNeutralShortSale: bool = False
    deltaNeutralShortSaleSlot: int = 0
    deltaNeutralDesignatedLocation: str = ""
    continuousUpdate: bool = False
    referencePriceType: int | None = None
    scaleInitLevelSize: int | None = None
    scaleSubsLevelSize: int | None = None
    scalePriceIncrement: Decimal | None = None
    scalePriceAdjustValue: Decimal | None = None
    scalePriceAdjustInterval: int | None = None
    scaleProfitOffset: Decimal | None = None
    scaleAutoReset: bool = False
    scaleInitPosition: int | None = None
    scaleInitFillQty: int | None = None
    scaleRandomPercent: bool = False
    scaleTable: str = ""
    hedgeType: str = ""
    hedgeParam: str = ""
    account: str = ""
    settlingFirm: str = ""
    clearingAccount: str = ""
    clearingIntent: str = ""
    algoStrategy: str = ""
    algoParams: list[TagValue] = field(default_factory=list)
    smartComboRoutingParams: list[TagValue] = field(default_factory=list)
    algoId: str = ""
    whatIf: bool = False
    notHeld: bool = False
    solicited: bool = False
    modelCode: str = ""
    orderComboLegs: list[OrderComboLeg] = field(default_factory=list)
    orderMiscOptions: list[TagValue] = field(default_factory=list)
    referenceContractId: ConId = 0
    peggedChangeAmount: float = 0.0
    isPeggedChangeAmountDecrease: bool = False
    referenceChangeAmount: float = 0.0
    referenceExchangeId: str = ""
    adjustedOrderType: str = ""
    triggerPrice: Decimal | None = None
    adjustedStopPrice: Decimal | None = None
    adjustedStopLimitPrice: Decimal | None = None
    adjustedTrailingAmount: Decimal | None = None
    adjustableTrailingUnit: int = 0
    lmtPriceOffset: Decimal | None = None
    conditions: list[OrderCondition] = field(default_factory=list)
    conditionsCancelOrder: bool = False
    conditionsIgnoreRth: bool = False
    # Let conditions also evaluate during the overnight session. IBKR
    # marks it deprecated in 10.53, in favor of conditionsIncludeEarly.
    conditionsIncludeOvernight: bool = False
    # Let conditions also evaluate during the early pre-session. Needs
    # Server version 228 (TWS API 10.53).
    conditionsIncludeEarly: bool = False
    extOperator: str = ""
    # Attached-order (stop-loss / profit-take) cross-references. The wire
    # ships them on the ``PlaceOrderRequest.attachedOrders`` sub-message
    # rather than ``Order`` itself, but the domain dataclass keeps them
    # here so user code at the call site has a single object to populate.
    slOrderId: OrderId | None = None
    slOrderType: str = ""
    ptOrderId: OrderId | None = None
    ptOrderType: str = ""
    softDollarTier: SoftDollarTier = field(default_factory=SoftDollarTier)
    cashQty: Decimal | None = None
    mifid2DecisionMaker: str = ""
    mifid2DecisionAlgo: str = ""
    mifid2ExecutionTrader: str = ""
    mifid2ExecutionAlgo: str = ""
    dontUseAutoPriceForHedge: bool = False
    isOmsContainer: bool = False
    discretionaryUpToLimitPrice: bool = False
    autoCancelDate: str = ""
    filledQuantity: Decimal | None = None
    refFuturesConId: ConId = 0
    autoCancelParent: bool = False
    shareholder: str = ""
    imbalanceOnly: bool = False
    routeMarketableToBbo: bool = False
    parentPermId: PermId = 0
    usePriceMgmtAlgo: bool = False
    duration: int | None = None
    postToAts: int | None = None
    advancedErrorOverride: str = ""
    manualOrderTime: str = ""
    minTradeQty: int | None = None
    minCompeteSize: int | None = None
    competeAgainstBestOffset: Decimal | None = None
    midOffsetAtWhole: Decimal | None = None
    midOffsetAtHalf: Decimal | None = None
    # Compliance / origination fields. Read on receive, written on send.
    customerAccount: str = ""
    professionalCustomer: bool = False
    bondAccruedInterest: Decimal | None = None
    # Fill during the extended trading hours and the overnight session.
    # IBKR marks it deprecated in 10.53, in favor of includeEarly.
    includeOvernight: bool = False
    # Fill during the extended trading hours and the early pre-session.
    # Needs server version 228 (TWS API 10.53).
    includeEarly: bool = False
    # ``manualOrderIndicator`` pairs with ``extOperator`` for CME-tagged
    # placements. ``None`` means unset; the wire encoder skips the
    # field at send time.
    manualOrderIndicator: int | None = None
    # ``submitter`` identifies the originating session for compliance
    # logging. Empty means IBKR did not supply one for this order.
    submitter: str = ""
    # ``allowPreOpen`` / ``ignoreOpenAuction`` control auction-window
    # routing. ``deactivate`` parks the order: it stays stored at IBKR
    # but is not submitted and cannot execute until it is transmitted
    # again from the API, TWS, or Client Portal — unlike
    # ``transmit=False``, which never leaves the TWS session and is lost
    # at logout. ``postOnly`` rejects an order that would immediately
    # match (maker-only constraint). ``seekPriceImprovement`` /
    # ``whatIfType`` / ``hedgeMaxSize`` parameterize specialized order
    # types. All accept ``None`` to mean "leave at server default".
    allowPreOpen: bool = False
    deactivate: bool = False
    postOnly: bool = False
    ignoreOpenAuction: bool = False
    seekPriceImprovement: int | None = None
    whatIfType: int | None = None
    hedgeMaxSize: int | None = None

    def __repr__(self) -> str:
        attrs = dataclassDisplayFields(self)
        if not self.softDollarTier:
            attrs.pop("softDollarTier", None)

        clsName = self.__class__.__qualname__
        return f"{clsName}({dataclassDisplayPairs(attrs)})"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        return self is other

    def __hash__(self) -> int:
        return id(self)

    # The Decimal fields where IBKR gives +Infinity a meaning, kept instead
    # of unset: COMPETE_AGAINST_BEST_OFFSET_UP_TO_MID.
    _INFINITE_FIELDS: ClassVar[frozenset[str]] = frozenset({"competeAgainstBestOffset"})

    def __post_init__(self) -> None:
        # Coerce user-supplied ``float`` / ``int`` / ``str`` values of the
        # Decimal fields to ``Decimal`` via ``str()``, so
        # ``Order(lmtPrice=50.5)`` lands the right type without every caller
        # writing ``Decimal('50.5')``.
        # Always coerce, even pre-coerced ``Decimal`` inputs, so a stray
        # ``Decimal('NaN')`` from user code lands as ``None`` instead of
        # as a silently-truthy ``Decimal('NaN')`` that breaks every
        # downstream ``if order.lmtPrice:`` guard and puts "NaN" on the
        # wire.
        for name in _DECIMAL_FIELDS:
            v = getattr(self, name)
            if v is not None:
                setattr(self, name, orderDecimal(name, v))


def takesInfinity(field: str) -> bool:
    """Whether IBKR gives +Infinity a meaning in Order's Decimal
    ``field``, which then holds it rather than unset."""
    return field in Order._INFINITE_FIELDS


def orderDecimal(field: str, value: OrderValue) -> Decimal | None:
    """``value`` as Order's Decimal ``field`` holds it: a finite Decimal
    (:func:`finiteDecimal`), or +Infinity too where IBKR gives it a
    meaning (:func:`takesInfinity`); None for anything else."""
    if takesInfinity(field):
        return decimalOrInfinity(value)
    return finiteDecimal(value)


def finiteDecimal(value: OrderValue | OrderItem | numbers.Real) -> Decimal | None:
    """Coerce a user-supplied numeric to ``Decimal | None``.

    Floats are converted through ``str()`` so binary-float error (e.g.
    ``Decimal(0.1) → Decimal('0.1000000000000000055...')``) does not leak
    into fractional-share quantities or option prices. numpy numbers also
    convert through their printed value.

    ``None``, ``""``, ``float('nan')``, ``float('inf')``, ``Decimal('NaN')``,
    ``Decimal('Infinity')``, a bool, and a non-numeric string all return
    ``None``. ``None`` means unset, so ``if order.lmtPrice:`` checks stay
    correct. A ``Decimal('NaN')`` would be truthy, pass that check, and
    corrupt the wire message. IBKR's unset double (``UNSET_DOUBLE``)
    returns ``None`` too, as in :func:`decimalOrInfinity`.
    """
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value if _isDecimalValue(value) else None
    if isinstance(value, bool):
        return None  # True is no price
    if isinstance(value, numbers.Integral):
        return Decimal(int(value))  # exactly, numpy's ints too
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if _isDecimalValue(result) else None


def _isDecimalValue(number: Decimal) -> bool:
    """Whether ``number`` is a value: finite and not IBKR's unset double."""
    return number.is_finite() and float(number) != UNSET_DOUBLE


# competeAgainstBestOffset for a Pegged to Best order that competes up to the
# midpoint; sent as "Infinity".
COMPETE_AGAINST_BEST_OFFSET_UP_TO_MID = Decimal("Infinity")


def decimalOrInfinity(value: OrderValue) -> Decimal | None:
    """Like ``finiteDecimal``, but keep +Infinity as Decimal("Infinity").

    Used for fields where IBKR gives +Infinity a meaning; any spelling of
    it IBKR sends or reads is accepted. IBKR's unset double becomes None,
    as for any other field."""
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if number.is_nan():
        return None
    if number == COMPETE_AGAINST_BEST_OFFSET_UP_TO_MID:
        return COMPETE_AGAINST_BEST_OFFSET_UP_TO_MID
    if float(number) == UNSET_DOUBLE:
        return None
    return finiteDecimal(value)


# TWS reports a completed order's outcome as descriptive text
# in ``OrderState.completedStatus`` rather than the status names IBKR
# documents for that field. Each pattern maps one observed phrasing to
# the terminal status it means; text matching none stays unrecognised so
# the caller's fallback decides instead of a guess. An order that reached
# its GTD or DAY expiry reads "Expired (N)"; IBKR cancels an unfilled order
# at its expiry, so it is Cancelled.
_COMPLETED_STATUS_TEXT: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Filled Size: \d[\d,]*(?:\.\d+)?"), "Filled"),
    (re.compile(r"Cancelled by .+", re.DOTALL), "Cancelled"),
    (re.compile(r"Expired \(\d+\)"), "Cancelled"),
)


@dataclass
class OrderStatus:
    orderId: OrderId = 0
    status: str = ""
    # Quantity / price fields default to ``None`` so unset is falsy.
    # ``Decimal('NaN')`` would be silently truthy and break ``if filled:``
    # checks across user code.
    filled: Decimal | None = None
    remaining: Decimal | None = None
    avgFillPrice: Decimal | None = None
    permId: PermId = 0
    parentId: OrderId = 0
    lastFillPrice: Decimal | None = None
    clientId: ClientId = 0
    whyHeld: str = ""
    mktCapPrice: Decimal | None = None

    # One display policy for the whole order plane: the generated repr
    # printed every unset price as ``None`` and every quantity as
    # ``Decimal('0.0')``, which buried the two fields a status line is
    # actually about. ``dataclass`` never overwrites a ``__repr__`` the
    # class body already defines, so this binding wins.
    __repr__ = dataclassRepr
    __str__ = dataclassRepr

    @property
    def total(self) -> Decimal | None:
        """Total size of this requested order: ``filled`` + ``remaining``.

        Returns ``None`` when either side is unset — there is no honest
        sum we can report. Callers that want a definite zero-floor
        should substitute via ``order.total or Decimal('0')``.
        """
        if self.filled is None or self.remaining is None:
            return None
        return self.filled + self.remaining

    PendingSubmit: ClassVar[str] = "PendingSubmit"
    PendingCancel: ClassVar[str] = "PendingCancel"
    PreSubmitted: ClassVar[str] = "PreSubmitted"
    Submitted: ClassVar[str] = "Submitted"
    ApiPending: ClassVar[str] = "ApiPending"
    ApiCancelled: ClassVar[str] = "ApiCancelled"
    ApiUpdate: ClassVar[str] = "ApiUpdate"
    Cancelled: ClassVar[str] = "Cancelled"
    Filled: ClassVar[str] = "Filled"
    Inactive: ClassVar[str] = "Inactive"
    Disconnected: ClassVar[str] = "Disconnected"
    ValidationError: ClassVar[str] = "ValidationError"

    # order has either been completed, cancelled, or destroyed by IBKR's risk management
    DoneStates: ClassVar[frozenset[str]] = frozenset(
        ["Filled", "Cancelled", "ApiCancelled", "Inactive"]
    )

    # Local transport loss cannot prove whether a remotely working order
    # filled, remained active, or was cancelled. Keep this distinct from
    # broker-reported Inactive, which is a terminal rejection.
    UncertainStates: ClassVar[frozenset[str]] = frozenset(["Disconnected"])

    # order is capable of executing at sometime in the future, including
    # while a cancel is pending (IBKR: an execution may still arrive)
    ActiveStates: ClassVar[frozenset[str]] = frozenset(
        [
            "PendingSubmit",
            "ApiPending",
            "PreSubmitted",
            "Submitted",
            "PendingCancel",
            "ValidationError",
            "ApiUpdate",
        ]
    )

    # order hasn't triggered "live" yet (but it could become live and execute before we receive a notice)
    WaitingStates: ClassVar[frozenset[str]] = frozenset(
        [
            "PendingSubmit",
            "ApiPending",
            "PreSubmitted",
        ]
    )

    # order is live and "working" at the broker against public exchanges
    WorkingStates: ClassVar[frozenset[str]] = frozenset(
        [
            "Submitted",
            # ValidationError can happen on submit or modify.
            # If ValidationError happens on submit, the states go PreSubmitted -> ValidationError -> Submitted (if it can be ignored automatically), so order is still live.
            # If ValidationError happens on modify, the update is just ValidationError with no new Submitted, so the previous order state remains active.
            "ValidationError",
            "ApiUpdate",
        ]
    )

    @staticmethod
    def terminalFromCompleted(status: str) -> str | None:
        """The terminal status a completed-order replay reports, or None.

        Accepts a plain ``DoneStates`` name as-is and maps the descriptive
        text TWS sends (``"Filled Size: 10"``, ``"Cancelled by
        Trader"``, ``"Cancelled by System:\\n..."``, ``"Expired (5)"`` for
        an order that reached its GTD or DAY expiry) to the status it
        names. Returns None for anything else, including the empty string.
        """
        if status in OrderStatus.DoneStates:
            return status
        for pattern, terminal in _COMPLETED_STATUS_TEXT:
            if pattern.fullmatch(status):
                return terminal
        return None


@dataclass(slots=True, frozen=True)
class OrderCancel:
    """The CME tagging fields of a cancel: ``IB.cancelOrder`` sends all
    three, ``IB.reqGlobalCancel`` sends ``extOperator`` and
    ``manualOrderIndicator``. An empty string or ``None`` is left off the
    wire.
    """

    manualOrderCancelTime: str = ""
    extOperator: str = ""
    manualOrderIndicator: int | None = None


@dataclass(slots=True, frozen=True)
class OrderAllocation:
    """Per-account allocation snapshot carried on an ``OrderState``
    for FA / model orders.
    """

    account: str = ""
    position: Decimal | None = None
    positionDesired: Decimal | None = None
    positionAfter: Decimal | None = None
    desiredAllocQty: Decimal | None = None
    allowedAllocQty: Decimal | None = None
    isMonetary: bool = False


# A value OrderState.transform() converts: a margin string or a commission
# as OrderState holds it, or as a transformer made it.
OrderStateValue: TypeAlias = str | Decimal | float | None


@dataclass
class OrderState:
    status: str = ""
    initMarginBefore: str = ""
    maintMarginBefore: str = ""
    equityWithLoanBefore: str = ""
    initMarginChange: str = ""
    maintMarginChange: str = ""
    equityWithLoanChange: str = ""
    initMarginAfter: str = ""
    maintMarginAfter: str = ""
    equityWithLoanAfter: str = ""
    # OutsideRTH variants — same str-typed margin shape, but for
    # the after-hours session window the wire reports separately.
    initMarginBeforeOutsideRTH: str = ""
    maintMarginBeforeOutsideRTH: str = ""
    equityWithLoanBeforeOutsideRTH: str = ""
    initMarginChangeOutsideRTH: str = ""
    maintMarginChangeOutsideRTH: str = ""
    equityWithLoanChangeOutsideRTH: str = ""
    initMarginAfterOutsideRTH: str = ""
    maintMarginAfterOutsideRTH: str = ""
    equityWithLoanAfterOutsideRTH: str = ""
    marginCurrency: str = ""
    # Monetary fields are ``Decimal | None`` end-to-end so user code
    # treats unset as falsy without the ``Decimal('NaN')`` truthy trap.
    # ``commissionAndFees`` is the IBKR-aligned canonical name in v3.0+;
    # ``commission`` (below the fields) is its deprecated v2.x name, until
    # v4.0.
    commissionAndFees: Decimal | None = None
    minCommission: Decimal | None = None
    maxCommission: Decimal | None = None
    commissionCurrency: str = ""
    warningText: str = ""
    suggestedSize: Decimal | None = None
    rejectReason: str = ""
    orderAllocations: list[OrderAllocation] = field(default_factory=list)
    completedTime: str = ""
    completedStatus: str = ""
    # The order's working state, added in TWS API 10.53; read when TWS
    # sends it.
    # IBKR's schema describes each in a few words and no more.
    averagePrice: Decimal | None = None  # the average fill price
    submittedQuantity: Decimal | None = None  # the quantity submitted
    currentPrice: Decimal | None = None  # the current price of the order
    brokerToClientAssignedNumber: str = ""
    exchangeToFund: str = ""
    recentSubmitModifyTime: str = ""  # when last submitted or modified
    submitTime: str = ""
    routingStrategy: str = ""
    assignedTo: str = ""  # the user or desk the order is assigned to
    trailingKey: str = ""
    crossType: str = ""
    ticketOwnerSession: str = ""
    scaleProgress: int | None = None  # the progress of a scale order
    # whatIf previews only: the broker's REFUSAL of the preview, which arrives
    # as an error reply instead of an openOrder answer (e.g. 201 "Order
    # rejected - reason:MARGIN CALCULATION IS NOT SUPPORTED FOR THIS
    # CONTRACT"). A refused preview carries no margin or commission facts.
    # 0 / "" for every answered preview and every live order state.
    whatIfErrorCode: int = 0
    whatIfErrorString: str = ""

    commission: ClassVar[_CommissionAlias[Decimal | None]] = _CommissionAlias()

    @property
    def whatIfRefused(self) -> bool:
        """True when the broker refused this whatIf preview (see `whatIfErrorCode`)."""
        return self.whatIfErrorCode != 0

    # The fields transform() converts: the margins (the OutsideRTH ones
    # too, so numeric() and formatted() convert every margin field alike)
    # and the commissions.
    _TRANSFORMED: ClassVar[tuple[str, ...]] = (
        "initMarginBefore",
        "maintMarginBefore",
        "equityWithLoanBefore",
        "initMarginChange",
        "maintMarginChange",
        "equityWithLoanChange",
        "initMarginAfter",
        "maintMarginAfter",
        "equityWithLoanAfter",
        "initMarginBeforeOutsideRTH",
        "maintMarginBeforeOutsideRTH",
        "equityWithLoanBeforeOutsideRTH",
        "initMarginChangeOutsideRTH",
        "maintMarginChangeOutsideRTH",
        "equityWithLoanChangeOutsideRTH",
        "initMarginAfterOutsideRTH",
        "maintMarginAfterOutsideRTH",
        "equityWithLoanAfterOutsideRTH",
        "commissionAndFees",
        "minCommission",
        "maxCommission",
    )

    def transform(
        self, transformer: Callable[[OrderStateValue], OrderStateValue]
    ) -> Self:
        """Convert the numeric values of this OrderState into a new OrderState transformed by 'using'"""
        # A transformer changes the fields' types, which the dataclass
        # constructor would not accept, so they are set on a copy.
        transformed = copy.copy(self)
        for name in self._TRANSFORMED:
            setattr(transformed, name, transformer(getattr(self, name)))
        return transformed

    def numeric(self, digits: int = 2) -> OrderStateNumeric:
        """Return a new OrderState with the current values values to floats instead of strings as returned from IBKR directly."""

        def floatOrNone(what: OrderStateValue, precision: int) -> float | None:
            """Attempt to convert input to a float, but if we fail (value is just empty string) return None"""
            if what is None:
                return None
            try:
                # convert
                floated = float(what)

                # if the conversion is IBKR speak for "this value is not set" then give us None
                if floated == UNSET_DOUBLE:
                    return None

                # else, round to the requested precision
                return round(floated, precision)
            except (TypeError, ValueError):
                # initial conversion failed so just return None in its place
                return None

        return self._numericCopy().transform(lambda x: floatOrNone(x, digits))

    def formatted(self, digits: int = 2) -> OrderStateNumeric:
        """Return a new OrderState with the current values as formatted strings."""

        def formatValue(value: OrderStateValue) -> str | None:
            # Round once, at display precision, from the original margin or fee.
            number = finiteDecimal(value)
            return f"{number:,.{digits}f}" if number is not None else None

        return self._numericCopy().transform(formatValue)

    def _numericCopy(self) -> OrderStateNumeric:
        # transform() keeps the class it is given, so start with an
        # OrderStateNumeric for both numeric() and formatted().
        return OrderStateNumeric(
            **{f.name: getattr(self, f.name) for f in dataclasses.fields(self)}
        )


@dataclass
class OrderStateNumeric(OrderState):
    """Just a type helper for mypy to check against if you convert OrderState to .numeric().

    Usage:

    state_numeric: OrderStateNumeric = state.numeric(digits=2)"""

    initMarginBefore: float | None = None  # type: ignore[assignment]
    maintMarginBefore: float | None = None  # type: ignore[assignment]
    equityWithLoanBefore: float | None = None  # type: ignore[assignment]
    initMarginChange: float | None = None  # type: ignore[assignment]
    maintMarginChange: float | None = None  # type: ignore[assignment]
    equityWithLoanChange: float | None = None  # type: ignore[assignment]
    initMarginAfter: float | None = None  # type: ignore[assignment]
    maintMarginAfter: float | None = None  # type: ignore[assignment]
    equityWithLoanAfter: float | None = None  # type: ignore[assignment]
    initMarginBeforeOutsideRTH: float | None = None  # type: ignore[assignment]
    maintMarginBeforeOutsideRTH: float | None = None  # type: ignore[assignment]
    equityWithLoanBeforeOutsideRTH: float | None = None  # type: ignore[assignment]
    initMarginChangeOutsideRTH: float | None = None  # type: ignore[assignment]
    maintMarginChangeOutsideRTH: float | None = None  # type: ignore[assignment]
    equityWithLoanChangeOutsideRTH: float | None = None  # type: ignore[assignment]
    initMarginAfterOutsideRTH: float | None = None  # type: ignore[assignment]
    maintMarginAfterOutsideRTH: float | None = None  # type: ignore[assignment]
    equityWithLoanAfterOutsideRTH: float | None = None  # type: ignore[assignment]
    commissionAndFees: float | None = None  # type: ignore[assignment]
    minCommission: float | None = None  # type: ignore[assignment]
    maxCommission: float | None = None  # type: ignore[assignment]


@dataclass
class OrderComboLeg:
    price: Decimal | None = None

    def __post_init__(self) -> None:
        # As for Order's Decimal fields: floats and strings coerce, and a
        # value that is not a finite number is unset.
        self.price = finiteDecimal(self.price)


# Trade is deliberately not @dataclass(slots=True). __post_init__ assigns
# seven Event attributes that would first need to become declared fields
# with a ``created`` guard (see ``Ticker`` for the pattern), and slot
# enforcement would break user code that attaches arbitrary attributes to
# Trade instances for application-side bookkeeping.
@dataclass
class Trade:
    """
    Trade keeps track of an order, its status and all its fills.

    Events:
        * ``statusEvent`` (trade: :class:`.Trade`)
        * ``modifyEvent`` (trade: :class:`.Trade`)
        * ``fillEvent`` (trade: :class:`.Trade`, fill: :class:`.Fill`)
        * ``commissionReportEvent`` (trade: :class:`.Trade`,
          fill: :class:`.Fill`, commissionReport: :class:`.CommissionReport`)
        * ``filledEvent`` (trade: :class:`.Trade`)
        * ``cancelEvent`` (trade: :class:`.Trade`)
        * ``cancelledEvent`` (trade: :class:`.Trade`)
    """

    contract: Contract = field(default_factory=Contract)
    order: Order = field(default_factory=Order)
    orderStatus: OrderStatus = field(default_factory=OrderStatus)
    fills: list[Fill] = field(default_factory=list)
    log: list[TradeLogEntry] = field(default_factory=list)
    advancedError: str = ""

    # Most recent unmerged TWS-authored snapshot of this order's state.
    # ``order`` is updated through the MUTABLE_ORDER_FIELDS allowlist in
    # ``Wrapper.openOrder`` to keep user-set fields safe from TWS
    # placeholder values; ``serverOrder`` is the raw TWS view, so callers
    # who need a field that isn't in the allowlist can still read it
    # without waiting for the allowlist to grow. ``None`` until the first
    # ``openOrder`` callback for this trade.
    serverOrder: Order | None = None

    # Same display policy as ``Order`` / ``OrderStatus`` — a Trade printed
    # on a log line shows its contract, its order, its status and its fills
    # on ONE line, and nothing that was never set.
    __repr__ = dataclassRepr
    __str__ = dataclassRepr

    # TODO: replace these with an enum?
    events: ClassVar[tuple[str, ...]] = (
        "statusEvent",
        "modifyEvent",
        "fillEvent",
        "commissionReportEvent",
        "filledEvent",
        "cancelEvent",
        "cancelledEvent",
    )

    def __post_init__(self) -> None:
        # True once a modification of an order TWS has acknowledged is sent,
        # and it stays True. TWS does not confirm a modification: the status
        # for an accepted one looks like a repeated status, which TWS often
        # sends, and it carries no order terms. While True, an error in
        # ``wrapper._ENDS_UNMODIFIED_ORDER_CODES`` leaves this order live until
        # TWS reports a status that ends it.
        self.modifyUnconfirmed: bool = False
        # True once this order has been sent again, whether or not TWS had
        # acknowledged it. Error 103 then refuses one of the later messages.
        self.modified: bool = False
        # True once an error that ends other orders left this one live.
        self.endHeld: bool = False
        self.statusEvent = Event("statusEvent")
        self.modifyEvent = Event("modifyEvent")
        self.fillEvent = Event("fillEvent")
        self.commissionReportEvent = Event("commissionReportEvent")
        self.filledEvent = Event("filledEvent")
        self.cancelEvent = Event("cancelEvent")
        self.cancelledEvent = Event("cancelledEvent")

    def isWaiting(self) -> bool:
        """True if sent to IBKR but not "Submitted" for live execution yet."""
        return self.orderStatus.status in OrderStatus.WaitingStates

    def isWorking(self) -> bool:
        """True if the order is live and "working" at the broker against
        public exchanges (e.g. Submitted)."""
        return self.orderStatus.status in OrderStatus.WorkingStates

    def isActive(self) -> bool:
        """True if eligible for execution, false otherwise."""
        return self.orderStatus.status in OrderStatus.ActiveStates

    def isDone(self) -> bool:
        """True if completely filled or cancelled, false otherwise."""
        return self.orderStatus.status in OrderStatus.DoneStates

    def isUncertain(self) -> bool:
        """True when local state cannot prove the broker order outcome."""
        return self.orderStatus.status in OrderStatus.UncertainStates

    def filled(self) -> Decimal:
        """Number of shares filled across all observed executions.

        Returns ``Decimal('0')`` when no fills exist or none have a
        share quantity yet — never ``None``, since "the trade has
        zero shares filled so far" is a definite answer that user
        code can do arithmetic on.

        Every execution of the order counts (for a combo, those of the bag
        itself), including one IBKR sends as a correction of an earlier one
        (an execId differing only after the final period; ib_async logs a
        warning for it). ``orderStatus.filled`` is TWS's own total.
        """
        fills = self.fills
        if self.contract.secType == "BAG":
            # don't count fills for the leg contracts
            fills = [f for f in fills if f.contract.secType == "BAG"]

        total = Decimal(0)
        for f in fills:
            shares = f.execution.shares
            if shares is not None:
                total += shares
        return total

    def remaining(self) -> Decimal:
        """Number of shares remaining to be filled.

        Returns ``Decimal('0')`` when ``order.totalQuantity`` is
        unset — there is no honest non-zero "remaining" to report
        without a known total. Negative outcomes (over-fill) propagate
        unchanged.
        """
        total = self.order.totalQuantity
        if total is None:
            return Decimal(0)
        return total - self.filled()


class BracketOrder(NamedTuple):
    parent: Order
    takeProfit: Order
    stopLoss: Order


@dataclass
class OrderCondition:
    @staticmethod
    def createClass(condType: int) -> type[OrderCondition]:
        d: dict[int, type[OrderCondition]] = {
            1: PriceCondition,
            3: TimeCondition,
            4: MarginCondition,
            5: ExecutionCondition,
            6: VolumeCondition,
            7: PercentChangeCondition,
        }
        return d[condType]

    def And(self) -> Self:
        self.conjunction = "a"
        return self

    def Or(self) -> Self:
        self.conjunction = "o"
        return self


@dataclass
class PriceCondition(OrderCondition):
    condType: int = 1
    conjunction: str = "a"
    isMore: bool = True
    price: float = 0.0
    conId: ConId = 0
    exch: str = ""
    triggerMethod: int = 0


@dataclass
class TimeCondition(OrderCondition):
    condType: int = 3
    conjunction: str = "a"
    isMore: bool = True
    time: str = ""


@dataclass
class MarginCondition(OrderCondition):
    condType: int = 4
    conjunction: str = "a"
    isMore: bool = True
    percent: int = 0


@dataclass
class ExecutionCondition(OrderCondition):
    condType: int = 5
    conjunction: str = "a"
    secType: str = ""
    exch: str = ""
    symbol: str = ""


@dataclass
class VolumeCondition(OrderCondition):
    condType: int = 6
    conjunction: str = "a"
    isMore: bool = True
    volume: int = 0
    conId: ConId = 0
    exch: str = ""


@dataclass
class PercentChangeCondition(OrderCondition):
    condType: int = 7
    conjunction: str = "a"
    isMore: bool = True
    changePercent: float = 0.0
    conId: ConId = 0
    exch: str = ""


# An item of a list an Order field holds, or of a sequence a caller gives
# for one: a TagValue, a combo leg, a condition, or a combo leg's price
# (which an order type turns into the leg).
OrderItem: TypeAlias = TagValue | OrderComboLeg | OrderCondition | Decimal | float | str

# A value of an Order field, as Order holds it or as a caller gives it: a
# float or a string for a Decimal field, any sequence for a list field.
OrderValue: TypeAlias = (
    Decimal | float | int | bool | str | Sequence[OrderItem] | SoftDollarTier | None
)

# The type of a scalar Order field.
OrderScalar: TypeAlias = (
    type[Decimal] | type[float] | type[int] | type[bool] | type[str]
)


def _scalar(
    hint: OrderScalar | type[SoftDollarTier] | UnionType | GenericAlias,
) -> OrderScalar | None:
    """The scalar type an Order field annotated ``hint`` holds (Decimal,
    float, int, bool or str), if any."""
    kinds = get_args(hint) or (hint,)
    held = [t for t in (Decimal, float, int, bool, str) if t in kinds]
    return held[0] if held else None


# The scalar type each scalar Order field holds, by field; resolved here,
# at the end of the module, once every type the annotations name is
# defined.
ORDER_FIELD_TYPES: Mapping[str, OrderScalar] = MappingProxyType(
    {
        name: scalar
        for name, hint in get_type_hints(Order).items()
        if name in Order.__dataclass_fields__ and (scalar := _scalar(hint)) is not None
    }
)
# The Decimal fields, which Order.__post_init__ coerces.
_DECIMAL_FIELDS: tuple[str, ...] = tuple(
    [name for name, scalar in ORDER_FIELD_TYPES.items() if scalar is Decimal]
)
