"""The fixed value sets IBKR documents for request and order parameters:
the single source of truth.

``generated.py`` (one enum per family) is generated from this catalog by
``scripts/generate_enums.py``; ``make ruff`` fails when it is out of date.

A family whose values are strings is generated as a ``StrEnum``, one whose
values are numbers as an ``IntEnum``. A member is its value: it passes
anywhere the plain string or number does, and is sent as it. Parameters
that take a family are annotated ``Family | str`` (or ``| int``), so a
plain value still reaches IBKR, which has the final word.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..util import checkUnique


@dataclass(frozen=True, slots=True)
class Member:
    """One value of a family, the name of its enum member, and what it
    means (empty when the name says it)."""

    name: str
    value: str | int
    doc: str = ""


@dataclass(frozen=True, slots=True)
class Family:
    """The values of one kind, generated as an enum."""

    name: str
    doc: str
    # In the order to document them.
    members: tuple[Member, ...]

    def __post_init__(self) -> None:
        kinds = {type(m.value) for m in self.members}
        if len(kinds) != 1:
            raise ValueError(f"{self.name}: members mix strings and numbers")
        # A second member of the same value would be a silent enum alias.
        checkUnique(f"{self.name} member names", [m.name for m in self.members])
        checkUnique(f"{self.name} member values", [str(m.value) for m in self.members])

    @property
    def base(self) -> str:
        """The enum class the family is generated as."""
        return "StrEnum" if isinstance(self.members[0].value, str) else "IntEnum"


ACTION = Family(
    name="Action",
    doc="An order's or a combo leg's action.",
    members=(
        Member("BUY", "BUY"),
        Member("SELL", "SELL"),
        Member("SSHORT", "SSHORT", "Sell short."),
        Member("SLONG", "SLONG", "Sell long, for institutional accounts."),
    ),
)

TIME_IN_FORCE = Family(
    name="TimeInForce",
    doc="How long an order stays working: an Order's ``tif``.",
    members=(
        Member("DAY", "DAY", "Until the end of the trading day."),
        Member("GTC", "GTC", "Good until cancelled."),
        Member("IOC", "IOC", "Immediate or cancel: fill what fills now."),
        Member("GTD", "GTD", "Good until the Order's ``goodTillDate``."),
        Member("OPG", "OPG", "At the opening: market or limit on open."),
        Member("FOK", "FOK", "Fill or kill: all at once, or cancel."),
        Member("DTC", "DTC", "Day until cancelled."),
        Member("AUC", "AUC", "In the auction: an auction order's."),
    ),
)

SEC_TYPE = Family(
    name="SecType",
    doc="A contract's security type: a Contract's ``secType``.",
    members=(
        Member("STK", "STK", "Stock or ETF."),
        Member("OPT", "OPT", "Option."),
        Member("FUT", "FUT", "Future."),
        Member("CONTFUT", "CONTFUT", "Continuous future."),
        Member("CASH", "CASH", "Forex pair."),
        Member("IND", "IND", "Index."),
        Member("CFD", "CFD", "Contract for difference."),
        Member("BOND", "BOND", "Bond."),
        Member("CMDTY", "CMDTY", "Commodity."),
        Member("FOP", "FOP", "Futures option."),
        Member("FUND", "FUND", "Mutual fund."),
        Member("WAR", "WAR", "Warrant."),
        Member("IOPT", "IOPT", "Structured product (Dutch warrant)."),
        Member("BAG", "BAG", "Combo."),
        Member("CRYPTO", "CRYPTO", "Crypto currency."),
        Member("NEWS", "NEWS", "News."),
        Member("EVENT", "EVENT", "Bet on an event."),
        Member("EC", "EC", "Event contract (a binary yes or no result)."),
    ),
)

RIGHT = Family(
    name="Right",
    doc="An option's right. IBKR also takes ``'CALL'`` and ``'PUT'``.",
    members=(Member("CALL", "C"), Member("PUT", "P")),
)

TICK_BY_TICK_TYPE = Family(
    name="TickByTickType",
    doc="The ticks a tick-by-tick request streams.",
    members=(
        Member("LAST", "Last", "Trades that set the last price."),
        Member(
            "ALL_LAST",
            "AllLast",
            "Every trade, also those that do not set the last price, such as "
            "combo and average price trades.",
        ),
        Member("BID_ASK", "BidAsk", "Bid and ask quotes."),
        Member("MIDPOINT", "MidPoint", "The bid-ask midpoint."),
    ),
)

MARKET_DATA_TYPE = Family(
    name="MarketDataType",
    doc="The type of market data IBKR serves a request with, as it reports "
    "it. :meth:`.IB.reqMarketDataType` sets the type asked for.",
    members=(
        Member("LIVE", 1, "Streamed in real time; needs a market data subscription."),
        Member("FROZEN", 2, "The last data recorded at the market's close."),
        Member("DELAYED", 3, "Free data, 15 to 20 minutes delayed."),
        Member(
            "DELAYED_FROZEN",
            4,
            "Delayed data as it stood at the close, for an account without "
            "market data subscriptions.",
        ),
    ),
)

FA_DATA_TYPE = Family(
    name="FaDataType",
    doc="The financial advisor configuration :meth:`.IB.requestFA` and "
    ":meth:`.IB.replaceFA` read and write. (Profiles, type 2, are gone "
    "since server version 177.)",
    members=(
        Member("GROUPS", 1, "Groups of accounts with one allocation method."),
        Member("ALIASES", 3, "Names for the accounts."),
    ),
)

SERVER_LOG_LEVEL = Family(
    name="ServerLogLevel",
    doc="How much TWS or IB Gateway logs: :meth:`.IB.setServerLogLevel`.",
    members=(
        Member("SYSTEM", 1),
        Member("ERROR", 2),
        Member("WARNING", 3),
        Member("INFORMATION", 4),
        Member("DETAIL", 5),
    ),
)

EXERCISE_ACTION = Family(
    name="ExerciseAction",
    doc="What :meth:`.IB.exerciseOptions` does with an option.",
    members=(
        Member("EXERCISE", 1, "Exercise the option."),
        Member("LAPSE", 2, "Let the option lapse."),
    ),
)

OCA_TYPE = Family(
    name="OcaType",
    doc="What a fill, in full or in part, does to the other orders of its "
    "one-cancels-all group: an Order's ``ocaType``, set by "
    ":meth:`.IB.oneCancelsAll`. Block is overfill protection.",
    members=(
        Member("CANCEL_WITH_BLOCK", 1, "Cancel the others, with block."),
        Member("REDUCE_WITH_BLOCK", 2, "Reduce the others in proportion, with block."),
        Member(
            "REDUCE_NON_BLOCK", 3, "Reduce the others in proportion, without block."
        ),
    ),
)

FAMILIES: tuple[Family, ...] = (
    ACTION,
    TIME_IN_FORCE,
    SEC_TYPE,
    RIGHT,
    TICK_BY_TICK_TYPE,
    MARKET_DATA_TYPE,
    FA_DATA_TYPE,
    SERVER_LOG_LEVEL,
    EXERCISE_ACTION,
    OCA_TYPE,
)

checkUnique("family names", [f.name for f in FAMILIES])
