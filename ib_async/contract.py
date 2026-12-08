"""Financial instrument types used by Interactive Brokers."""

from __future__ import annotations

import dataclasses
import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import NamedTuple, TypedDict, Unpack

from ib_async import util
from ib_async.enums.generated import Right
from ib_async.ids import ConId


@dataclass
class Contract:
    """
    ``Contract(**kwargs)`` can create any contract using keyword
    arguments. To simplify working with contracts, there are also more
    specialized contracts that take optional positional arguments.
    Some examples::

        Contract(conId=270639)
        Stock('AMD', 'SMART', 'USD')
        Stock('INTC', 'SMART', 'USD', primaryExchange='NASDAQ')
        Forex('EURUSD')
        CFD('IBUS30')
        Future('ES', '20180921', 'GLOBEX')
        Option('SPY', '20170721', 240, 'C', 'SMART')
        Bond(secIdType='ISIN', secId='US03076KAA60')
        Crypto('BTC', 'PAXOS', 'USD')

    Args:
        conId (int): The unique IB contract identifier.
        symbol (str): The contract (or its underlying) symbol.
        secType (str): The security type:

            * 'STK' = Stock (or ETF)
            * 'OPT' = Option
            * 'FUT' = Future
            * 'IND' = Index
            * 'FOP' = Futures option
            * 'CASH' = Forex pair
            * 'CFD' = CFD
            * 'BAG' = Combo
            * 'WAR' = Warrant
            * 'BOND' = Bond
            * 'CMDTY' = Commodity
            * 'NEWS' = News
            * 'FUND' = Mutual fund
            * 'CRYPTO' = Crypto currency
            * 'EVENT' = Bet on an event
        lastTradeDateOrContractMonth (str): The contract's last trading
            day or contract month (for Options and Futures).
            Strings with format YYYYMM will be interpreted as the
            Contract Month whereas YYYYMMDD will be interpreted as
            Last Trading Day.
        strike (float): The option's strike price.
        right (str): Put or Call.
            Valid values are 'P', 'PUT', 'C', 'CALL', or '' for non-options.
        multiplier (str): The instrument's multiplier (i.e. options, futures).
        exchange (str): The destination exchange.
        currency (str): The underlying's currency.
        localSymbol (str): The contract's symbol within its primary exchange.
            For options, this will be the OCC symbol.
        primaryExchange (str): The contract's primary exchange.
            For smart routed contracts, used to define contract in case
            of ambiguity. Should be defined as native exchange of contract,
            e.g. ISLAND for MSFT. For exchanges which contain a period in name,
            will only be part of exchange name prior to period, i.e. ENEXT
            for ENEXT.BE.
        tradingClass (str): The trading class name for this contract.
            Available in TWS contract description window as well.
            For example, GBL Dec '13 future's trading class is "FGBL".
        includeExpired (bool): If set to true, contract details requests
            and historical data queries can be performed pertaining to
            expired futures contracts. Expired options or other instrument
            types are not available.
        secIdType (str): Security identifier type. Examples for Apple:

                * secIdType='ISIN', secId='US0378331005'
                * secIdType='CUSIP', secId='037833100'
        secId (str): Security identifier.
        comboLegsDescription (str): Description of the combo legs.
        comboLegs (List[ComboLeg]): The legs of a combined contract definition.
        deltaNeutralContract (DeltaNeutralContract): Delta and underlying
            price for Delta-Neutral combo orders.
    """

    secType: str = ""
    conId: ConId = 0
    symbol: str = ""
    lastTradeDateOrContractMonth: str = ""
    lastTradeDate: str = ""
    strike: float = 0.0
    right: str = ""
    multiplier: str = ""
    exchange: str = ""
    primaryExchange: str = ""
    currency: str = ""
    localSymbol: str = ""
    tradingClass: str = ""
    includeExpired: bool = False
    secIdType: str = ""
    secId: str = ""
    description: str = ""
    issuerId: str = ""
    comboLegsDescrip: str = ""
    comboLegs: list[ComboLeg] = field(default_factory=list)
    deltaNeutralContract: DeltaNeutralContract | None = None

    @staticmethod
    def create(**kwargs: Unpack[_CreateKwargs]) -> Contract:
        """
        Create and a return a specialized contract based on the given secType,
        or a general Contract with that secType when no class has it (such
        as IOPT, NEWS or EVENT) or secType is not given.
        """
        cls = _CLASS_BY_SEC_TYPE.get(kwargs.get("secType", ""), Contract)
        if cls is not Contract:
            kwargs.pop("secType", "")
        return cls(**kwargs)

    @staticmethod
    def recreate(c: Contract) -> Contract:
        """Convert an existing generic Contract into its most specific type."""
        # create() picks the class and the secType it sets; the other
        # fields are copied as they are.
        recreated = Contract.create(secType=c.secType)
        for f in dataclasses.fields(c):
            if f.name != "secType":
                setattr(recreated, f.name, getattr(c, f.name))
        return recreated

    def isHashable(self) -> bool:
        """Whether this contract can be hashed: a bag always (by its legs
        in their order, whatever its conId: IBKR gives many different
        spreads one combo conId, such as 28812380, and a bag of the user's
        own often has 0), any other contract once qualified (by its
        conId)."""
        return self.secType == "BAG" or bool(self.conId)

    def __eq__(self, other: object) -> bool:
        # Equal by conId, as they hash, except for a bag (IBKR gives many
        # different spreads the same combo conId) and a continuous future
        # against the front contract it shares its conId with: those compare
        # every field. (Equal contracts hash alike; a bag of the user's own
        # and IBKR's copy of it hash alike by their legs, but differ in conId.)
        # A bag's legs are compared, and hashed, in the order given: IBKR
        # quotes a spread by its legs as listed and may quote one order and
        # not another, and an order's leg prices pair with them by position.
        if not isinstance(other, Contract):
            return False
        kinds = (self.secType, other.secType)
        byConId = "BAG" not in kinds and kinds.count("CONTFUT") != 1
        if byConId and self.conId and self.conId == other.conId:
            return True
        return util.dataclassAsDict(self) == util.dataclassAsDict(other)

    def __hash__(self) -> int:
        if self.secType == "BAG":
            legs = tuple([util.dataclassAsTuple(leg) for leg in self.comboLegs])
            return hash((legs, self.symbol, self.exchange))

        if not self.isHashable():
            raise ValueError(
                f"Contract {self} can't be hashed because no 'conId' value exists. Qualify contract to populate 'conId'."
            )

        # CONTFUT gets the same conId as the front contract, invert it here
        return -self.conId if self.secType == "CONTFUT" else self.conId

    def __repr__(self) -> str:
        attrs = util.dataclassDisplayFields(self)

        if self.__class__ is not Contract:
            attrs.pop("secType", "")

        clsName = self.__class__.__qualname__

        return f"{clsName}({util.dataclassDisplayPairs(attrs)})"

    __str__ = __repr__


# The Contract fields each contract class takes as keyword arguments:
# every field its own parameters and secType do not already set.
class _ContractKwargs(TypedDict, total=False):
    conId: ConId
    lastTradeDate: str
    primaryExchange: str
    tradingClass: str
    includeExpired: bool
    secIdType: str
    secId: str
    description: str
    issuerId: str
    comboLegsDescrip: str
    comboLegs: list[ComboLeg]
    deltaNeutralContract: DeltaNeutralContract | None


class _OptionKwargs(_ContractKwargs, total=False):
    localSymbol: str


class _FutureKwargs(_ContractKwargs, total=False):
    strike: float
    right: str


class _ContFutureKwargs(_FutureKwargs, total=False):
    lastTradeDateOrContractMonth: str


class _StockKwargs(_ContFutureKwargs, _OptionKwargs, total=False):
    multiplier: str


class _BagKwargs(_StockKwargs, total=False):
    symbol: str
    exchange: str
    currency: str


class _CreateKwargs(_BagKwargs, total=False):
    secType: str


class Stock(Contract):
    def __init__(
        self,
        symbol: str = "",
        exchange: str = "",
        currency: str = "",
        **kwargs: Unpack[_StockKwargs],
    ) -> None:
        """
        Stock contract.

        Args:
            symbol: Symbol name.
            exchange: Destination exchange.
            currency: Underlying currency.
        """
        Contract.__init__(
            self,
            secType="STK",
            symbol=symbol,
            exchange=exchange,
            currency=currency,
            **kwargs,
        )


class Option(Contract):
    def __init__(
        self,
        symbol: str = "",
        lastTradeDateOrContractMonth: str = "",
        strike: float = 0.0,
        right: Right | str = "",
        exchange: str = "",
        multiplier: str = "",
        currency: str = "",
        **kwargs: Unpack[_OptionKwargs],
    ) -> None:
        """
        Option contract.

        Args:
            symbol: Symbol name.
            lastTradeDateOrContractMonth: The option's last trading day
                or contract month.

                * YYYYMM format: To specify last month
                * YYYYMMDD format: To specify last trading day
            strike: The option's strike price.
            right: Put or call option.
                A :class:`.Right`, or 'P', 'PUT', 'C' or 'CALL'.
            exchange: Destination exchange.
            multiplier: The contract multiplier.
            currency: Underlying currency.
        """
        Contract.__init__(
            self,
            "OPT",
            symbol=symbol,
            lastTradeDateOrContractMonth=lastTradeDateOrContractMonth,
            strike=strike,
            right=right,
            exchange=exchange,
            multiplier=multiplier,
            currency=currency,
            **kwargs,
        )


class Future(Contract):
    def __init__(
        self,
        symbol: str = "",
        lastTradeDateOrContractMonth: str = "",
        exchange: str = "",
        localSymbol: str = "",
        multiplier: str = "",
        currency: str = "",
        **kwargs: Unpack[_FutureKwargs],
    ) -> None:
        """
        Future contract.

        Args:
            symbol: Symbol name.
            lastTradeDateOrContractMonth: The option's last trading day
                or contract month.

                * YYYYMM format: To specify last month
                * YYYYMMDD format: To specify last trading day
            exchange: Destination exchange.
            localSymbol: The contract's symbol within its primary exchange.
            multiplier: The contract multiplier.
            currency: Underlying currency.
        """
        Contract.__init__(
            self,
            "FUT",
            symbol=symbol,
            lastTradeDateOrContractMonth=lastTradeDateOrContractMonth,
            exchange=exchange,
            localSymbol=localSymbol,
            multiplier=multiplier,
            currency=currency,
            **kwargs,
        )


class ContFuture(Contract):
    def __init__(
        self,
        symbol: str = "",
        exchange: str = "",
        localSymbol: str = "",
        multiplier: str = "",
        currency: str = "",
        **kwargs: Unpack[_ContFutureKwargs],
    ) -> None:
        """
        Continuous future contract.

        Args:
            symbol: Symbol name.
            exchange: Destination exchange.
            localSymbol: The contract's symbol within its primary exchange.
            multiplier: The contract multiplier.
            currency: Underlying currency.
        """
        Contract.__init__(
            self,
            "CONTFUT",
            symbol=symbol,
            exchange=exchange,
            localSymbol=localSymbol,
            multiplier=multiplier,
            currency=currency,
            **kwargs,
        )


class Forex(Contract):
    def __init__(
        self,
        pair: str = "",
        exchange: str = "IDEALPRO",
        symbol: str = "",
        currency: str = "",
        **kwargs: Unpack[_StockKwargs],
    ) -> None:
        """
        Foreign exchange currency pair.

        Args:
            pair: Shortcut for specifying symbol and currency, like 'EURUSD'.
            exchange: Destination exchange.
            symbol: Base currency.
            currency: Quote currency.
        """
        if pair:
            if len(pair) != 6:
                raise ValueError(f"pair must be 6 letters like 'EURUSD', got {pair!r}")
            symbol = symbol or pair[:3]
            currency = currency or pair[3:]

        Contract.__init__(
            self, "CASH", symbol=symbol, exchange=exchange, currency=currency, **kwargs
        )

    def __repr__(self) -> str:
        attrs = util.dataclassDisplayFields(self)
        attrs.pop("secType")
        s = "Forex("
        if "symbol" in attrs and "currency" in attrs:
            pair = f"{attrs.pop('symbol')}{attrs.pop('currency')}"
            s += "'" + pair + "'" + (", " if attrs else "")
        s += util.dataclassDisplayPairs(attrs)
        s += ")"
        return s

    __str__ = __repr__

    def pair(self) -> str:
        """Short name of pair."""
        return self.symbol + self.currency


class Index(Contract):
    def __init__(
        self,
        symbol: str = "",
        exchange: str = "",
        currency: str = "",
        **kwargs: Unpack[_StockKwargs],
    ) -> None:
        """
        Index.

        Args:
            symbol: Symbol name.
            exchange: Destination exchange.
            currency: Underlying currency.
        """
        Contract.__init__(
            self, "IND", symbol=symbol, exchange=exchange, currency=currency, **kwargs
        )


class CFD(Contract):
    def __init__(
        self,
        symbol: str = "",
        exchange: str = "",
        currency: str = "",
        **kwargs: Unpack[_StockKwargs],
    ) -> None:
        """
        Contract For Difference.

        Args:
            symbol: Symbol name.
            exchange: Destination exchange.
            currency: Underlying currency.
        """
        Contract.__init__(
            self, "CFD", symbol=symbol, exchange=exchange, currency=currency, **kwargs
        )


class Commodity(Contract):
    def __init__(
        self,
        symbol: str = "",
        exchange: str = "",
        currency: str = "",
        **kwargs: Unpack[_StockKwargs],
    ) -> None:
        """
        Commodity.

        Args:
            symbol: Symbol name.
            exchange: Destination exchange.
            currency: Underlying currency.
        """
        Contract.__init__(
            self, "CMDTY", symbol=symbol, exchange=exchange, currency=currency, **kwargs
        )


class Bond(Contract):
    def __init__(self, **kwargs: Unpack[_BagKwargs]) -> None:
        """Bond."""
        Contract.__init__(self, "BOND", **kwargs)


class FuturesOption(Contract):
    def __init__(
        self,
        symbol: str = "",
        lastTradeDateOrContractMonth: str = "",
        strike: float = 0.0,
        right: Right | str = "",
        exchange: str = "",
        multiplier: str = "",
        currency: str = "",
        **kwargs: Unpack[_OptionKwargs],
    ) -> None:
        """
        Option on a futures contract.

        Args:
            symbol: Symbol name.
            lastTradeDateOrContractMonth: The option's last trading day
                or contract month.

                * YYYYMM format: To specify last month
                * YYYYMMDD format: To specify last trading day
            strike: The option's strike price.
            right: Put or call option.
                A :class:`.Right`, or 'P', 'PUT', 'C' or 'CALL'.
            exchange: Destination exchange.
            multiplier: The contract multiplier.
            currency: Underlying currency.
        """
        Contract.__init__(
            self,
            "FOP",
            symbol=symbol,
            lastTradeDateOrContractMonth=lastTradeDateOrContractMonth,
            strike=strike,
            right=right,
            exchange=exchange,
            multiplier=multiplier,
            currency=currency,
            **kwargs,
        )


class MutualFund(Contract):
    def __init__(self, **kwargs: Unpack[_BagKwargs]) -> None:
        """Mutual fund."""
        Contract.__init__(self, "FUND", **kwargs)


class Warrant(Contract):
    def __init__(self, **kwargs: Unpack[_BagKwargs]) -> None:
        """Warrant option."""
        Contract.__init__(self, "WAR", **kwargs)


class Bag(Contract):
    def __init__(self, **kwargs: Unpack[_BagKwargs]) -> None:
        """Bag contract."""
        Contract.__init__(self, "BAG", **kwargs)


class Crypto(Contract):
    def __init__(
        self,
        symbol: str = "",
        exchange: str = "",
        currency: str = "",
        **kwargs: Unpack[_StockKwargs],
    ) -> None:
        """
        Crypto currency contract.

        Args:
            symbol: Symbol name.
            exchange: Destination exchange.
            currency: Underlying currency.
        """
        Contract.__init__(
            self,
            secType="CRYPTO",
            symbol=symbol,
            exchange=exchange,
            currency=currency,
            **kwargs,
        )


# The class Contract.create makes for a secType: each sets that secType
# itself. A secType without a class here stays a Contract with that
# secType, so a contract IBKR sends keeps the type IBKR gave it.
_CLASS_BY_SEC_TYPE: dict[str, type[Contract]] = {
    "STK": Stock,
    "OPT": Option,
    "FUT": Future,
    "CONTFUT": ContFuture,
    "CASH": Forex,
    "IND": Index,
    "CFD": CFD,
    "BOND": Bond,
    "CMDTY": Commodity,
    "FOP": FuturesOption,
    "FUND": MutualFund,
    "WAR": Warrant,
    "BAG": Bag,
    "CRYPTO": Crypto,
}


class TagValue(NamedTuple):
    tag: str
    value: str


@dataclass
class ComboLeg:
    conId: ConId = 0
    ratio: int = 0
    action: str = ""
    exchange: str = ""
    openClose: int = 0
    shortSaleSlot: int = 0
    designatedLocation: str = ""
    exemptCode: int = -1


@dataclass
class DeltaNeutralContract:
    conId: ConId = 0
    delta: float = 0.0
    price: float = 0.0


class TradingSession(NamedTuple):
    start: dt.datetime
    end: dt.datetime


@dataclass(slots=True, frozen=True)
class IneligibilityReason:
    id: str = ""
    description: str = ""


@dataclass
class ContractDetails:
    contract: Contract | None = None
    marketName: str = ""
    # Decimal-typed numeric fields default to ``None`` for "unset" so
    # ``if details.minTick:`` evaluates falsy when the wire didn't
    # carry a value. ``Decimal('NaN')`` would be truthy and silently
    # break those checks across user code.
    minTick: Decimal | None = None
    orderTypes: str = ""
    validExchanges: str = ""
    priceMagnifier: int = 0
    underConId: ConId = 0
    longName: str = ""
    contractMonth: str = ""
    industry: str = ""
    category: str = ""
    subcategory: str = ""
    timeZoneId: str = ""
    tradingHours: str = ""
    liquidHours: str = ""
    evRule: str = ""
    evMultiplier: Decimal | None = None
    aggGroup: int | None = None
    underSymbol: str = ""
    underSecType: str = ""
    marketRuleIds: str = ""
    secIdList: list[TagValue] = field(default_factory=list)
    realExpirationDate: str = ""
    lastTradeTime: str = ""
    stockType: str = ""
    minSize: Decimal | None = None
    sizeIncrement: Decimal | None = None
    suggestedSizeIncrement: Decimal | None = None
    minAlgoSize: Decimal | None = None
    lastPricePrecision: Decimal | None = None
    lastSizePrecision: Decimal | None = None
    # minCashQtySize: Decimal | None = None
    cusip: str = ""
    ratings: str = ""
    descAppend: str = ""
    bondType: str = ""
    couponType: str = ""
    callable: bool = False
    putable: bool = False
    coupon: Decimal | None = None
    convertible: bool = False
    maturity: str = ""
    issueDate: str = ""
    nextOptionDate: str = ""
    nextOptionType: str = ""
    nextOptionPartial: bool = False
    notes: str = ""
    fundName: str = ""
    fundFamily: str = ""
    fundType: str = ""
    fundFrontLoad: str = ""
    fundBackLoad: str = ""
    fundBackLoadTimeInterval: str = ""
    fundManagementFee: str = ""
    fundClosed: bool = False
    fundClosedForNewInvestors: bool = False
    fundClosedForNewMoney: bool = False
    fundNotifyAmount: str = ""
    fundMinimumInitialPurchase: str = ""
    fundSubsequentMinimumPurchase: str = ""
    fundBlueSkyStates: str = ""
    fundBlueSkyTerritories: str = ""
    fundDistributionPolicyIndicator: str = ""
    fundAssetType: str = ""
    ineligibilityReasonList: list[IneligibilityReason] = field(default_factory=list)
    eventContract1: str = ""
    eventContractDescription1: str = ""
    eventContractDescription2: str = ""
    # How the contract settles on expiry: "Physical" or "Cash".
    settlementMethod: str = ""

    def tradingSessions(self) -> list[TradingSession]:
        return self._parseSessions(self.tradingHours)

    def liquidSessions(self) -> list[TradingSession]:
        return self._parseSessions(self.liquidHours)

    def _parseSessions(self, s: str) -> list[TradingSession]:
        """Parse the IBKR session date range text format into native Python objects.

        Note: The IBKR date range format looks like:
            timeZoneId='US/Eastern',
            tradingHours='20240721:CLOSED;20240722:0400-20240722:2000;20240723:0400-20240723:'
                '2000;20240724:0400-20240724:2000;20240725:0400-20240725:2000;'
                '20240726:0400-20240726:2000',
            liquidHours='20240721:CLOSED;20240722:0930-20240722:1600;20240723:0930-20240723:'
                '1600;20240724:0930-20240724:1600;20240725:0930-20240725:1600;'
                '20240726:0930-20240726:1600',
        """

        # if the time values don't exist, we can't parse anything, so return nothing.
        if not (s or self.timeZoneId):
            return []

        tz = util.ZoneInfo(self.timeZoneId)
        sessions = []
        for sess in s.split(";"):
            if not sess or "CLOSED" in sess:
                continue
            sessions.append(
                TradingSession(
                    *[
                        dt.datetime.strptime(t, "%Y%m%d:%H%M").replace(tzinfo=tz)
                        for t in sess.split("-")
                    ]
                )
            )
        return sessions


@dataclass
class ContractDescription:
    contract: Contract | None = None
    derivativeSecTypes: list[str] = field(default_factory=list)


@dataclass
class ScanData:
    rank: int
    contractDetails: ContractDetails
    distance: str
    benchmark: str
    projection: str
    legsStr: str
