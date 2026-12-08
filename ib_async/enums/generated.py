"""The value-set enums, generated from ``catalog.py`` by
``scripts/generate_enums.py``. Do not edit: change the catalog and regenerate."""

from __future__ import annotations

from enum import IntEnum, StrEnum

__all__ = [
    "Action",
    "ExerciseAction",
    "FaDataType",
    "MarketDataType",
    "OcaType",
    "Right",
    "SecType",
    "ServerLogLevel",
    "TickByTickType",
    "TimeInForce",
]


class Action(StrEnum):
    """An order's or a combo leg's action."""

    BUY = "BUY"
    SELL = "SELL"
    #: Sell short.
    SSHORT = "SSHORT"
    #: Sell long, for institutional accounts.
    SLONG = "SLONG"


class TimeInForce(StrEnum):
    """How long an order stays working: an Order's ``tif``."""

    #: Until the end of the trading day.
    DAY = "DAY"
    #: Good until cancelled.
    GTC = "GTC"
    #: Immediate or cancel: fill what fills now.
    IOC = "IOC"
    #: Good until the Order's ``goodTillDate``.
    GTD = "GTD"
    #: At the opening: market or limit on open.
    OPG = "OPG"
    #: Fill or kill: all at once, or cancel.
    FOK = "FOK"
    #: Day until cancelled.
    DTC = "DTC"
    #: In the auction: an auction order's.
    AUC = "AUC"


class SecType(StrEnum):
    """A contract's security type: a Contract's ``secType``."""

    #: Stock or ETF.
    STK = "STK"
    #: Option.
    OPT = "OPT"
    #: Future.
    FUT = "FUT"
    #: Continuous future.
    CONTFUT = "CONTFUT"
    #: Forex pair.
    CASH = "CASH"
    #: Index.
    IND = "IND"
    #: Contract for difference.
    CFD = "CFD"
    #: Bond.
    BOND = "BOND"
    #: Commodity.
    CMDTY = "CMDTY"
    #: Futures option.
    FOP = "FOP"
    #: Mutual fund.
    FUND = "FUND"
    #: Warrant.
    WAR = "WAR"
    #: Structured product (Dutch warrant).
    IOPT = "IOPT"
    #: Combo.
    BAG = "BAG"
    #: Crypto currency.
    CRYPTO = "CRYPTO"
    #: News.
    NEWS = "NEWS"
    #: Bet on an event.
    EVENT = "EVENT"
    #: Event contract (a binary yes or no result).
    EC = "EC"


class Right(StrEnum):
    """An option's right. IBKR also takes ``'CALL'`` and ``'PUT'``."""

    CALL = "C"
    PUT = "P"


class TickByTickType(StrEnum):
    """The ticks a tick-by-tick request streams."""

    #: Trades that set the last price.
    LAST = "Last"
    #: Every trade, also those that do not set the last price, such as combo and average price trades.
    ALL_LAST = "AllLast"
    #: Bid and ask quotes.
    BID_ASK = "BidAsk"
    #: The bid-ask midpoint.
    MIDPOINT = "MidPoint"


class MarketDataType(IntEnum):
    """The type of market data IBKR serves a request with, as it reports it. :meth:`.IB.reqMarketDataType` sets the type asked for."""

    #: Streamed in real time; needs a market data subscription.
    LIVE = 1
    #: The last data recorded at the market's close.
    FROZEN = 2
    #: Free data, 15 to 20 minutes delayed.
    DELAYED = 3
    #: Delayed data as it stood at the close, for an account without market data subscriptions.
    DELAYED_FROZEN = 4


class FaDataType(IntEnum):
    """The financial advisor configuration :meth:`.IB.requestFA` and :meth:`.IB.replaceFA` read and write. (Profiles, type 2, are gone since server version 177.)"""

    #: Groups of accounts with one allocation method.
    GROUPS = 1
    #: Names for the accounts.
    ALIASES = 3


class ServerLogLevel(IntEnum):
    """How much TWS or IB Gateway logs: :meth:`.IB.setServerLogLevel`."""

    SYSTEM = 1
    ERROR = 2
    WARNING = 3
    INFORMATION = 4
    DETAIL = 5


class ExerciseAction(IntEnum):
    """What :meth:`.IB.exerciseOptions` does with an option."""

    #: Exercise the option.
    EXERCISE = 1
    #: Let the option lapse.
    LAPSE = 2


class OcaType(IntEnum):
    """What a fill, in full or in part, does to the other orders of its one-cancels-all group: an Order's ``ocaType``, set by :meth:`.IB.oneCancelsAll`. Block is overfill protection."""

    #: Cancel the others, with block.
    CANCEL_WITH_BLOCK = 1
    #: Reduce the others in proportion, with block.
    REDUCE_WITH_BLOCK = 2
    #: Reduce the others in proportion, without block.
    REDUCE_NON_BLOCK = 3
