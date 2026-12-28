"""Wrapper to handle incoming messages."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import time
from collections import OrderedDict, defaultdict
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date as date_
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Final, Generic, TypeAlias, overload
from zoneinfo import ZoneInfo

from ib_async._requests import (
    CompositeKey,
    ReqIdKey,
    RequestKey,
    RequestRegistry,
    SingletonKey,
    WhatIfKey,
)
from ib_async._subscriptions import (
    AccountSummarySub,
    HistoricalBarsSub,
    MktDataSub,
    PnLSingleSub,
    PnLSub,
    RealTimeBarsSub,
    ScannerSub,
    Subscription,
    SubscriptionRegistry,
)
from ib_async.contract import (
    Contract,
    ContractDescription,
    ContractDetails,
    ScanData,
)
from ib_async.depth import DepthOperation
from ib_async.ids import ClientId, ConId, ExecId, OrderId, PermId, ReqId
from ib_async.objects import (
    AccountValue,
    BarData,
    BarDataList,
    CommissionReport,
    DepthMktDataDescription,
    Dividends,
    EfpData,
    EmptyT,
    Execution,
    FamilyCode,
    Fill,
    HistogramData,
    HistoricalNews,
    HistoricalSchedule,
    HistoricalSession,
    HistoricalTick,
    HistoricalTickBidAsk,
    HistoricalTickLast,
    IBDefaults,
    MktDepthData,
    NewsArticle,
    NewsBulletin,
    NewsProvider,
    NewsTick,
    OptionChain,
    OptionComputation,
    PortfolioItem,
    Position,
    PriceIncrement,
    RealTimeBar,
    ScanDataList,
    SoftDollarTier,
    TickAttrib,
    TickAttribBidAsk,
    TickAttribLast,
    TickByTickAllLast,
    TickByTickBidAsk,
    TickByTickMidPoint,
    TickData,
    TradeLogEntry,
)
from ib_async.order import Order, OrderState, OrderStatus, Trade
from ib_async.runtime import Tally
from ib_async.streams import Stream
from ib_async.ticker import HaltedStatus, MarketDataType, Ticker
from ib_async.util import (
    UNSET_DOUBLE,
    UNSET_INTEGER,
    dataclassAsDict,
    getLoop,
    globalErrorEvent,
    isIBShortDatetime,
    parseIBDatetime,
    parseIBShortDatetimes,
)

if TYPE_CHECKING:
    from ib_async._pb.ConfigResponse_pb2 import ConfigResponse
    from ib_async._pb.UpdateConfigResponse_pb2 import UpdateConfigResponse
    from ib_async.ib import IB
    from ib_async.objects import SmartComponent


OrderKeyType: TypeAlias = PermId | tuple[ClientId, OrderId]
TickDict: TypeAlias = dict[int, str]

PRICE_TICK_MAP: Final[TickDict] = {
    6: "high",
    72: "high",
    7: "low",
    73: "low",
    9: "close",
    75: "close",
    14: "open",
    76: "open",
    15: "low13week",
    16: "high13week",
    17: "low26week",
    18: "high26week",
    19: "low52week",
    20: "high52week",
    35: "auctionPrice",
    37: "markPrice",
    50: "bidYield",
    103: "bidYield",
    51: "askYield",
    104: "askYield",
    52: "lastYield",
    57: "lastRthTrade",
    78: "creditmanMarkPrice",
    79: "creditmanSlowMarkPrice",
    92: "etfNavClose",
    93: "etfNavPriorClose",
    94: "etfNavBid",
    95: "etfNavAsk",
    96: "etfNavLast",
    97: "etfFrozenNavLast",
    98: "etfNavHigh",
    99: "etfNavLow",
    101: "estimatedIpoMidpoint",
    102: "finalIpoLast",
    # Odd-lot quotes (TickType 105 ODD_LOT_BID / 106 ODD_LOT_ASK), for
    # retail-sized orders that round-lot consolidated quotes hide.
    105: "oddLotBid",
    106: "oddLotAsk",
    # A combo's bid and ask implied from its legs (generic tick 760),
    # from server version 227 (TWS API 10.53).
    112: "comboImpliedBid",
    113: "comboImpliedAsk",
}


SIZE_TICK_MAP: Final[TickDict] = {
    8: "volume",
    74: "volume",
    63: "volumeRate3Min",
    64: "volumeRate5Min",
    65: "volumeRate10Min",
    21: "avVolume",
    22: "openInterest",
    27: "callOpenInterest",
    28: "putOpenInterest",
    29: "callVolume",
    30: "putVolume",
    34: "auctionVolume",
    36: "auctionImbalance",
    61: "regulatoryImbalance",
    86: "futuresOpenInterest",
    87: "avOptionVolume",
    89: "shortableShares",
    # Odd-lot sizes paired with TickType 105/106 above.
    107: "oddLotBidSize",
    108: "oddLotAskSize",
}

GENERIC_TICK_MAP: Final[TickDict] = {
    23: "histVolatility",
    24: "impliedVolatility",
    31: "indexFuturePremium",
    46: "shortable",
    49: "halted",
    54: "tradeCount",
    55: "tradeRate",
    56: "volumeRate",
    58: "rtHistVolatility",
    60: "bondFactorMultiplier",
    90: "delayedHalted",
}

# Generic-tick types whose value space is signed or carries a sentinel
# meaning at zero/negative — must NOT be passed through the
# ``value > 0 else emptySize`` clamp in :meth:`Wrapper.tickGeneric`.
#
# - 31 INDEX_FUTURE_PREMIUM: legitimately negative when futures trade at a
#   discount to spot. Clamping to ``emptySize`` (0) erases the sign.
# - 49 HALTED / 90 DELAYED_HALTED: IBKR documents the halt code as an
#   integer in {-1=unset, 0=not halted, 1=general halt, 2=volatility
#   halt}. The clamp maps -1 (unset) → 0 (not halted), conflating two
#   distinct states user code uses to gate trading decisions.
_GENERIC_TICK_NO_CLAMP: Final[frozenset[int]] = frozenset({31, 49, 90})
_HALTED_TICKS: Final[frozenset[int]] = frozenset({49, 90})

GREEKS_TICK_MAP: Final[TickDict] = {
    10: "bidGreeks",
    80: "bidGreeks",
    11: "askGreeks",
    81: "askGreeks",
    12: "lastGreeks",
    82: "lastGreeks",
    13: "modelGreeks",
    83: "modelGreeks",
    53: "custGreeks",
}

EFP_TICK_MAP: Final[TickDict] = {
    38: "bidEfp",
    39: "askEfp",
    40: "lastEfp",
    41: "openEfp",
    42: "highEfp",
    43: "lowEfp",
    44: "closeEfp",
}

STRING_TICK_MAP: Final[TickDict] = {
    25: "optionBidExch",
    26: "optionAskExch",
    32: "bidExchange",
    33: "askExchange",
    84: "lastExchange",
    85: "lastRegTime",
    91: "reutersMutualFunds",
    100: "socialMarketAnalytics",
    # Odd-lot quote exchanges (TickType 109 / 110).
    109: "oddLotBidExch",
    110: "oddLotAskExch",
}

TIMESTAMP_TICK_MAP: Final[TickDict] = {
    45: "lastTimestamp",
    88: "delayedLastTimestamp",
}

RT_VOLUME_TICK_MAP: Final[TickDict] = {
    48: "rtVolume",
    77: "rtTradeVolume",
}

# The dividend tick (59) is 'past12,next12,yyyymmdd,amount'. IBKR uses
# commas both between the fields and within a number of 1,000 or more:
# ',1,089.45,20261116,2.199' is no past total, 1089.45 over the next 12
# months, and 2.199 on 2026-11-16. Each field is read by its shape, the
# date by its 8 digits, so a grouped number cannot shift the fields.
_DIVIDEND_AMOUNT: Final[str] = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|)"
_DIVIDEND_TICK: Final[re.Pattern[str]] = re.compile(
    rf"{_DIVIDEND_AMOUNT},{_DIVIDEND_AMOUNT},(\d{{8}}|),{_DIVIDEND_AMOUNT}"
)


def _parseDividends(value: str) -> Dividends:
    """The dividend tick's value; ValueError for any other shape."""
    if (match := _DIVIDEND_TICK.fullmatch(value)) is None:
        raise ValueError(f"not a dividend tick: {value!r}")
    past12, next12, nextDate, nextAmount = match.groups()
    return Dividends(
        _dividendAmount(past12),
        _dividendAmount(next12),
        parseIBDatetime(nextDate) if nextDate else None,
        _dividendAmount(nextAmount),
    )


def _dividendAmount(text: str) -> float | None:
    return float(text.replace(",", "")) if text else None


@dataclass(frozen=True, slots=True)
class _ShortDated:
    """A ``formatDate=3`` bar waiting for its date: the wire string,
    which has no year, and the bar it dates."""

    date: str
    bar: BarData


class RequestError(Exception):
    """
    Exception to raise when the API reports an error that can be tied to
    a single request.
    """

    def __init__(self, reqId: ReqId, code: int, message: str) -> None:
        """
        Args:
          reqId: Original request ID.
          code: Original error code.
          message: Original error message.
        """
        super().__init__(f"[reqId {reqId}] API error: {code}: {message}")
        self.reqId = reqId
        self.code = code
        self.message = message


# An error that names an order is handled in one of five ways. IBKR's error
# callback does not say what happened to the order, so these lists do.
#
# 1. The order is still live, whatever it was doing (_WARNING_CODES), except
#    that _REFUSED_REQUEST_CODES end a new order TWS has not accepted.
# 2. The code ends the order, unless the order was modified after TWS
#    acknowledged it (_ENDS_UNMODIFIED_ORDER_CODES).
# 3. 103 refuses a message that reuses the id of an order TWS has, not that
#    order (_DUPLICATE_ORDER_ID).
# 4. A refused cancel leaves the order as it was (_REFUSED_CANCEL_CODES).
# 5. Any other error ends the order, including 202 (Order cancelled).
#
# Sources, most reliable first:
#
# a. IBKR's error code table, the current one. It lists codes the old page
#    does not (10310 to 10347 among them):
#      https://www.interactivebrokers.com/docs/tws-api/doc/error/codes
#    It gives each code's text, not what the code does to the order. The
#    site refuses automated fetches, so read it in a browser.
# b. IBKR's old message code page, which IBKR has deprecated and which ends
#    at 10284. The texts below are quoted from it unless a code names
#    another source:
#      https://interactivebrokers.github.io/tws-api/message_codes.html
# c. Reports of what TWS did with an order after a code, cited at the code.
#    A quoted IBKR rejection text ("New order rejected - ...") outweighs a
#    forum reply's opinion.
#
# A code moves out of the default (5) only on evidence of what happens to
# the order. Its wording alone is not enough. Reviewed on 2026-11-26 and
# left at the default, since only their texts are known. The texts are
# paraphrased from search excerpts of table a, except 10340's:
#   10310 the Solicited field is for orders initiated or recommended by
#         the broker or advisor and approved by the client.
#   10331 a stop order warning.
#   10332 a cryptocurrency volatility warning.
#   10333 an option exercise at the money warning.
#   10334 confirm the omnibus order account.
#   10340 The following order attribute is not supported: %s
#   10347 the security has limited liquidity.

# Warnings are currently:
# 105 - Order being modified does not match the original order. (?)
# 110 - The price does not conform to the minimum price variation for this contract.
# 165 - Historical market Data Service query message.
# 321 - Server error when validating an API client request.
# 329 - Order modify failed. Cannot change to the new order type.
# 399 - Order message error
# 404 -	Shares for this order are not immediately available for short sale. The order will be held while we attempt to locate the shares.
# 434 -	The order size cannot be zero. (Kept as a warning; why is not
#       recorded. 160, with the same meaning, ends a new order.)
# 481 - Order size was reduced. IBKR support says the order is not rejected; it
#       can mean IBKR has no shares to borrow for a short sale
#       (https://dimon.ca/dmitrys-tws-api-faq/).
# 492 - ? not listed
# 10167 ? not listed
# 10349 - Warning about "Order TIF was set to DAY based on order preset" but does NOT cancel active order
# Notices, not refusals, by IBKR's text:
# 131 - The sweep-to-fill flag and display size are only valid for US stocks
#       routed through SMART, and will be ignored.
# 10018 - Orders use EV warning.
# 10233 - Defaults were inherited from CASH preset during the creation of this
#         order.

# Previously this was included as a Warning condition, but 202 is literally "Order Canceled" error status, so now it is an order-delete error:
# 202 - Order cancelled - Reason:

# Errors that end an order, except one modified after TWS acknowledged it
# (``Trade.modifyUnconfirmed``). This list only holds back an end: a code
# not on any list ends every order, and a code here ends every order but a
# modified one, which stays live. A refused modification leaves the order
# working on its old terms and no status follows. TWS does not confirm a
# modification, so a later error of this kind on a modified order also leaves
# it live until TWS reports a status that ends it. Texts are from source b
# above unless a code names another.
#
# Reported on a modification:
#   201   Order rejected - reason: (an invalid stop price; the order stayed
#         live for the session)
#   439   Order processing failed. Algorithm definition not found. (the order
#         stayed live until cancelled)
# IBKR's text says a change to an order failed:
#   104   Can't modify a filled order. (its Filled status ends it)
#   134   Modify order failed.
#   422   The account and clearing attributes on this order may not be changed.
#   440   Order modify failed. Algorithm cannot be modified.
#   444   Volatility Combo order is not yet acknowledged. Cannot submit changes at this time.
#   10241 Order Quantity is expressed in monetary terms. Modification is not supported via API.
#   10242 Fractional-sized order cannot be modified via API.
#   10341 Parent order id cannot be modified. (table a)
# These check the same fields as 439. No report of them on a modification is
# known:
#   441   Algo attributes validation failed:
#   442   Specified algorithm is not allowed for this order.
#   443   Order processing failed. Unknown algo attribute.
# Validation of the order's terms. No report of them on a modification is
# known; TWS checks a modification's terms as it does a new order's (109,
# 163, 382 and 383 check the precautionary order settings, unless the
# account bypasses them for API orders):
#   109   Price is out of the range defined by the Percentage setting at
#         order defaults frame. The order will not be transmitted.
#   160   The size value cannot be zero.
#   163   The price specified would violate the percentage constraint
#         specified in the default order settings.
#   355   Order size does not conform to market rule.
#   382   The price specified violates the number of ticks constraint
#         specified in the default order settings.
#   383   The size specified violates the size constraint specified in the
#         default order settings.
#   388   Order size is smaller than the minimum requirement.
#   403   Invalid stop price.
#   10240 You must enter a valid Price Cap.
# The API precautionary settings (Global Configuration, API, Precautions).
# TWS sends these only while the matching "Bypass ... for API Orders"
# setting is off; with it on, the order goes out without a message.
#   10311 This order will be directly routed to <exchange>. Direct routed
#         orders may result in higher trade fees. Restriction is specified
#         in Precautionary Settings of Global Configuration/API.
#         A Sierra Chart user quotes it as "New order rejected - This order
#         will be directly routed to ISLAND." Orders were rejected until
#         "Bypass Redirect Order warning for Stock API Orders" was on:
#         https://www.sierrachart.com/SupportBoard.php?ThreadID=81405
#         The full text with the code:
#         https://github.com/IbcAlpha/IBC/issues/222
#   10329 This order will be directly routed to OVERNIGHT. Restriction is
#         specified in Precautionary Settings of Global Configuration/API.
#         https://www.elitetrader.com/et/threads/ib-api-and-overnight-orders.383142/
#         The one report found. The poster's trades filled from TWS; a reply
#         calls the code a notice; nothing shows whether the API order was
#         rejected. It is here because a modified order stays live under
#         either reading. Whether it ends a new order is unconfirmed: if it
#         is a notice, it belongs in _WARNING_CODES. Settle it by placing an
#         order TWS routes to OVERNIGHT with the redirect bypass off.
_ENDS_UNMODIFIED_ORDER_CODES: Final[frozenset[int]] = frozenset(
    {
        104,
        109,
        134,
        160,
        163,
        201,
        355,
        382,
        383,
        388,
        403,
        422,
        439,
        440,
        441,
        442,
        443,
        444,
        10240,
        10241,
        10242,
        10311,
        10329,
        10341,
    }
)

# "Duplicate order ID." It refuses a message whose id an order already has,
# and says nothing about the order that has the id. TWS sends it for a new
# order whose id is not above an earlier one's, and for a modification that
# arrives before TWS has processed the order, which then works as usual. So
# it ends only an order that was sent once and never acknowledged. For one
# sent again and never acknowledged, it does not say which message TWS
# refused. The order stays live, because an application replaces an order it
# believes ended. If TWS refused every message, cancelling the order ends
# the trade.
_DUPLICATE_ORDER_ID: Final = 103

# Errors that refuse a cancel request. The order is unchanged: it keeps
# working, or it has already ended and its status reports how. IBKR's
# PendingCancel likewise means an execution may still arrive. Texts are from
# https://interactivebrokers.github.io/tws-api/message_codes.html
#   136   This order cannot be cancelled.
#   137   VWAP orders can only be cancelled up to three minutes before the
#         start time.
#   161   Cancel attempted when order is not in a cancellable state.
#   10148 OrderId <OrderId> that needs to be cancelled can not be cancelled,
#         state:
_REFUSED_CANCEL_CODES: Final[frozenset[int]] = frozenset({136, 137, 161, 10148})

# Warnings that refuse the request they name. IBKR sends nothing more for
# it, so they end an in-flight request (a what-if order or a data request)
# and a new order TWS has not accepted. An accepted order stays live: the
# refusal was of a modification or a cancel.
#   110   The price does not conform to the minimum price variation for
#         this contract.
#   321   Server error when validating an API client request. Sent, for
#         example, for any order while the API is in Read-Only mode, a
#         what-if order for an incomplete contract, or an unknown model
#         name.
_REFUSED_REQUEST_CODES: Final[frozenset[int]] = frozenset({110, 321})

# Warnings whose text says a modification was refused. TWS sends them only
# for a modification, so they never end an order.
#   105   Order being modified does not match the original order.
#   329   Order modify failed. Cannot change to the new order type.
#   2102  Unable to modify this order as it is still being processed.
_REFUSED_MODIFICATION_CODES: Final[frozenset[int]] = frozenset({105, 329, 2102})

#: Error codes that refuse the latest change to an order TWS has accepted.
#: The order keeps working on the terms it had before that change, so an
#: application that tracks the terms it sent goes back to those. A code that
#: refuses only a cancel (136, 137, 161, 10148) is not here: it changes no
#: terms.
ORDER_CHANGE_REFUSAL_CODES: Final[frozenset[int]] = (
    _ENDS_UNMODIFIED_ORDER_CODES
    | _REFUSED_REQUEST_CODES
    | _REFUSED_MODIFICATION_CODES
    | {_DUPLICATE_ORDER_ID}
)


def _accepted(trade: Trade) -> bool:
    """Whether TWS has accepted the order: it has sent the order back
    (``serverOrder``) or reported a status, which carries the ``permId``
    TWS assigned. A warning before either, such as 10349, does not
    count."""
    return trade.serverOrder is not None or bool(trade.orderStatus.permId)


def _refusesOnlyAChange(trade: Trade, errorCode: int) -> bool:
    """Whether an error that would end ``trade``'s order refuses a change to
    it instead, and so leaves the order live until TWS reports a status that
    ends it."""
    if errorCode == _DUPLICATE_ORDER_ID:
        return trade.modified or _accepted(trade)
    return errorCode in _ENDS_UNMODIFIED_ORDER_CODES and trade.modifyUnconfirmed


def _sameExecution(earlier: Fill, fill: Fill) -> bool:
    """Whether ``fill`` repeats ``earlier``'s execution, as IBKR describes a
    correction ("all parameters identical except for the execID"): same
    order, contract, account, side, shares and cumulative quantity. Two
    real executions of one order differ in cumulative quantity. Combo legs
    differ in contract, and allocations differ in account."""
    a, b = earlier.execution, fill.execution
    return (
        bool(a.permId)
        and a.cumQty is not None
        and (a.permId, a.acctNumber, a.side, a.shares, a.cumQty)
        == (b.permId, b.acctNumber, b.side, b.shares, b.cumQty)
        and earlier.contract.conId == fill.contract.conId
    )


# Connection-state notifications (TWS "system messages" with reqId=-1):
#   1100 - "Connectivity between IB and TWS has been lost."
#   1101 - "Connectivity between IB and TWS has been restored - data lost."
#   1102 - "Connectivity between IB and TWS has been restored - data maintained."
# These arrive on TWS daily reset boundaries and short network hiccups; they
# are advisory, not errors. The Watchdog in ``ibcontroller`` reacts to 1100
# (forces a reconnect) and ``IB._onError`` to 1101 (resubscribes, see
# Wrapper.restoreAfterDataLoss). Promote them to warnings so the log level
# reflects their informational nature; the wire path still emits
# ``errorEvent`` for any subscriber that wants the raw stream. 1300 ("TWS
# socket port has been reset") stays an error because the connection is
# actually torn down.
# 10090 and 10091: part of the requested market data is not subscribed.
# IBKR still sends the rest, and a snapshot still ends with
# tickSnapshotEnd.
_WARNING_CODES: Final[frozenset[int]] = frozenset(
    {
        105,
        110,
        131,
        165,
        321,
        329,
        399,
        404,
        434,
        481,
        492,
        1100,
        1101,
        1102,
        10018,
        10090,
        10091,
        10167,
        10233,
        10349,
    }
)

# Errors after which IBKR does not serve a stream (market data, tick by
# tick, depth, bars, scanner, PnL): the request has to change and be sent
# again. From https://interactivebrokers.github.io/tws-api/message_codes.html
# and IBKR's resolution page for 10089:
#   101   max number of tickers reached
#   200   no security definition for the request
#   309   max number of market depth requests reached
#   316   market depth HALTED, re-subscribe
#   321   server error when validating an API client request (such as
#         "Model name '' is incorrect" for reqPnL); a warning for an
#         accepted order, an error for a stream
#   354   not subscribed to the requested market data
#   10089 requires an additional market data subscription
#   10186 not subscribed, and delayed data not enabled
# Not here, because the stream goes on or IBKR does not say it ended: 102
# (the live request with that id continues), 322, 10197 (competing live
# session), and the warnings above (10090, 10091, 10167).
STREAM_ENDING_CODES: Final[frozenset[int]] = frozenset(
    {101, 200, 309, 316, 321, 354, 10089, 10186}
)


# Cap on the size of ``_pendingCommissionReports``. A commissionReport
# whose execId never gets a paired execDetails on this client (e.g.
# cross-client fills, or a startup-replay race that never resolves)
# would otherwise grow this dict without bound for the lifetime of the
# connection. The cap evicts the oldest parked report on overflow,
# bounding worst-case memory at roughly one CommissionReport instance
# per slot.
_MAX_PENDING_COMMISSION_REPORTS: Final[int] = 1024


# Order fields that TWS may legitimately update at runtime via openOrder
# callbacks for an order we already track. Why a whitelist instead of a full
# merge: TWS sometimes returns placeholder/default values for fields the user
# set locally at placement time, so a blanket copy would clobber user intent.
# (See git history of wrapper.openOrder — this list has grown each time a
# specific live-mutable field was found to be silently dropped.)
#
# Allowlist over denylist by design: the failure mode of a denylist is that a
# TWS placeholder value silently overwrites a user-set field — catastrophic
# for live trading. The failure mode of the allowlist is that a TWS-managed
# runtime field (e.g. a new trailing-stop variant) doesn't auto-propagate to
# ``Trade.order`` until added here — annoying but recoverable, and callers
# can read ``Trade.serverOrder`` for the raw TWS view in the meantime.
MUTABLE_ORDER_FIELDS: Final[tuple[str, ...]] = (
    "permId",
    "totalQuantity",
    "lmtPrice",
    "auxPrice",
    "orderType",
    "orderRef",
    # Trailing-stop runtime state: IBKR ratchets trailStopPrice as the
    # market moves, and users can edit it (or lmtPriceOffset on a
    # TRAIL LIMIT) directly in TWS. Both arrive on every openOrder update.
    "trailStopPrice",
    "trailingPercent",
    "lmtPriceOffset",
    # Adjustable-stop runtime state — same shape as trailing-stop fields:
    # TWS owns these once the order is live and pushes updates via openOrder.
    "adjustedOrderType",
    "triggerPrice",
    "adjustedStopPrice",
    "adjustedStopLimitPrice",
    "adjustedTrailingAmount",
    "adjustableTrailingUnit",
    # Parked / live state: an order can be deactivated or re-transmitted
    # from TWS or Client Portal, not just the API. A stale copy here
    # would ride along on the next modify via ``placeOrder(trade.order)``
    # and silently transmit a parked order, or park a live one.
    "deactivate",
)


@dataclass
class Wrapper(Generic[EmptyT]):
    """Wrapper implementation for use with the IB class."""

    # reference back to IB so wrapper can access API methods
    ib: IB[EmptyT]

    accountValues: dict[tuple[str, str, str, str], AccountValue] = field(init=False)
    """ (account, tag, currency, modelCode) -> AccountValue """

    acctSummary: dict[tuple[str, str, str], AccountValue] = field(init=False)
    """ (account, tag, currency) -> AccountValue """

    portfolio: dict[str, dict[ConId, PortfolioItem]] = field(init=False)
    """ account -> conId -> PortfolioItem """

    positions: dict[str, dict[ConId, Position]] = field(init=False)
    """ account -> conId -> Position """

    trades: dict[OrderKeyType, Trade] = field(init=False)
    """ (client, orderId) or permId -> Trade """

    permId2Trade: dict[PermId, Trade] = field(init=False)
    """ permId -> Trade """

    fills: dict[ExecId, Fill] = field(init=False)
    """ execId -> Fill """

    _liveExecIds: set[ExecId] = field(init=False)
    """Executions already emitted through the live event surface."""

    _attachedExecIds: set[ExecId] = field(init=False)
    """Executions whose Fill is in their Trade's ``fills``. An execution
    belongs to one order, so this answers for its Trade."""

    _fillsByExecIdBase: dict[str, list[Fill]] = field(init=False)
    """The fills for each execId up to its final period, to notice a
    correction (see ``_noteCorrection``)."""

    _fillsAwaitingTrade: dict[PermId, list[ExecId]] = field(init=False)
    """Live executions that arrived before their order had a Trade, by
    permId. The Trade takes them in, with their events, when it appears."""

    # commissionReport callbacks usually arrive AFTER their paired
    # execDetails, but mid-connection races (especially across cross-client
    # fills replayed at startup) can deliver the report first. Park the
    # report by execId here; ``execDetails`` drains it onto the fill on
    # arrival rather than silently dropping the commission. Bounded
    # FIFO (oldest entry evicted past the cap) so an unbounded stream of
    # cross-client / orphan reports never paired by an execDetails on
    # this client cannot grow this dict without limit. Cleared on reset
    # alongside ``fills``.
    _pendingCommissionReports: OrderedDict[ExecId, CommissionReport] = field(init=False)

    newsTicks: list[NewsTick] = field(init=False)

    msgId2NewsBulletin: dict[int, NewsBulletin] = field(init=False)
    """ msgId -> NewsBulletin """

    pendingTickers: set[Ticker[EmptyT]] = field(init=False)

    lastTime: datetime = field(init=False)
    """ UTC time of last network packet arrival. """

    # Like 'lastTime' but in time.time() float format instead of a datetime object
    # (not to be confused with 'lastTimestamp' of Ticker objects which is the timestamp
    #  of the last trade event)
    time: float = field(init=False)

    accounts: list[str] = field(init=False)
    clientId: ClientId = field(init=False)
    # Active reqId for the (singleton) Wall Street Horizon meta /
    # event subscriptions. ``IB.reqWshMetaData`` /
    # ``IB.reqWshEventData`` and their cancel siblings coordinate
    # through these per-connection slots; they are reset to 0 in
    # :meth:`reset` so a watchdog reconnect starts fresh.
    _wshMetaReqId: ReqId = field(init=False)
    _wshEventReqId: ReqId = field(init=False)
    _timeout: float = field(init=False)

    requests: RequestRegistry = field(init=False)
    """Source of truth for in-flight request correlation. Owns each
    request's future, accumulator container, and originating contract.
    See :mod:`ib_async._requests`."""

    subscriptions: SubscriptionRegistry[EmptyT] = field(init=False)
    """Source of truth for live data subscriptions: mktData, tickByTick,
    mktDepth, real-time bars, historical bars with keepUpToDate, scanner,
    PnL. See :mod:`ib_async._subscriptions`."""

    _undated: dict[RequestKey, list[_ShortDated]] = field(init=False)
    """The ``formatDate=3`` bars of each historical request that its end
    message has not dated yet, in arrival order."""

    _logger: logging.Logger = field(
        default_factory=lambda: logging.getLogger("ib_async.wrapper")
    )
    _timeoutHandle: asyncio.TimerHandle | None = None

    # value used when a field has missing, empty, or not populated data
    defaults: IBDefaults[EmptyT] = field(default_factory=IBDefaults)

    # The session's counters (ib_async.runtime). reset() keeps them: each
    # new registry shares them, and the client counts into them too.
    tally: Tally = field(default_factory=Tally, init=False, repr=False)

    def __post_init__(self) -> None:
        # extract values from defaults objects just to use locally
        self.defaultTimezone = self.defaults.timezone
        self.defaultEmptyPrice = self.defaults.emptyPrice
        self.defaultEmptySize = self.defaults.emptySize

        self.reset()

    def reset(self) -> None:
        self.accountValues = {}
        self.acctSummary = {}
        self.portfolio = defaultdict(dict)
        self.positions = defaultdict(dict)
        self.trades = {}
        self.permId2Trade = {}
        self.fills = {}
        self._liveExecIds = set()
        self._attachedExecIds = set()
        self._fillsByExecIdBase = {}
        self._fillsAwaitingTrade = {}
        self._pendingCommissionReports = OrderedDict()
        self.newsTicks = []
        self.msgId2NewsBulletin = {}
        self.pendingTickers = set()
        self.lastTime = datetime.min
        self.time = -1
        self.accounts = []
        self.clientId = -1
        self._wshMetaReqId = 0
        self._wshEventReqId = 0
        self._timeout = 0
        self.requests = RequestRegistry(tally=self.tally)
        self.subscriptions = SubscriptionRegistry(self, tally=self.tally)
        self._undated = {}
        # Cache the bound method on the hot per-tick path so each tick
        # handler does ``self._get_ticker(reqId)`` (one C-level dict.get
        # via the bound-method's __self__) instead of
        # ``self.subscriptions.get_ticker(reqId)`` which allocates a
        # fresh bound-method object per call.
        self._get_ticker = self.subscriptions.get_ticker
        self.setTimeout(0)

    def connectionClosed(self) -> None:
        """Tear down every awaiter and observable in a deterministic order.

        IBKR runs a daily server-side reset; the client is expected to
        observe a socket disconnect, drain every awaiting consumer with
        a final state transition, and let the watchdog resync on
        reconnect. The order below matters:

        1. Fail every in-flight request future so any ``await`` woken
           up from this disconnect raises a ``ConnectionError`` rather
           than blocking forever.
        2. Close every live :class:`Subscription` with
           ``send_cancel=False`` (the socket is gone). Each Subscription
           sets done on its per-subscriber ``updateEvent`` — bars,
           scanner data lists, a snapshot's Ticker — and the last stream
           on a shared Ticker ends it, so consumers awaiting more updates
           wake up.
        3. For every still-live trade, emit a final ``Disconnected``
           transition + audit log entry, then set done on every
           per-trade event. Trades that were already in a done state
           keep their terminal status; we only set done on their events.
        4. Emit ``globalErrorEvent`` so any module-wide observer is
           notified.
        5. ``reset()`` wipes wrapper state. The watchdog reconnects and
           re-syncs from the server.
        """

        error = ConnectionError("Socket disconnect")

        self.tally.disconnects += 1
        self.requests.fail_all(error)
        self.tally.subscriptionsDisconnected += len(self.subscriptions)
        self.subscriptions.close_all(send_cancel=False)

        now = datetime.now(self.defaultTimezone)
        # Snapshot the trades dict because ``trade.statusEvent.emit`` and
        # ``self.ib.orderStatusEvent.emit`` below run user callbacks; a
        # callback that calls ``IB.placeOrder`` would mutate
        # ``self.trades`` mid-iteration and raise RuntimeError.
        for trade in list(self.trades.values()):
            if not trade.isDone():
                trade.orderStatus.status = OrderStatus.Disconnected
                trade.log.append(
                    TradeLogEntry(now, OrderStatus.Disconnected, "Disconnected")
                )
                self.ib.orderStatusEvent.emit(trade)
                trade.statusEvent.emit(trade)
            for event in (
                trade.statusEvent,
                trade.modifyEvent,
                trade.fillEvent,
                trade.filledEvent,
                trade.commissionReportEvent,
                trade.cancelEvent,
                trade.cancelledEvent,
            ):
                event.set_done()

        globalErrorEvent.emit(error)
        self.reset()

    @overload
    def _normalizeDatetime(self, value: datetime) -> datetime: ...

    @overload
    def _normalizeDatetime(self, value: date_) -> date_: ...

    def _normalizeDatetime(self, value: datetime | date_) -> datetime | date_:
        """A time TWS sent, shown in the default time zone.

        The one rule for every time TWS sends. A time with a zone is that
        instant. A time without one is a wall clock in TWS's own zone:
        ``TimezoneTWS``, or the default time zone when that is unset. A date
        has no time zone and is returned unchanged."""
        if not isinstance(value, datetime):
            return value

        if value.tzinfo is None:
            tz = ZoneInfo(str(self.ib.TimezoneTWS)) if self.ib.TimezoneTWS else None
            value = value.replace(tzinfo=tz or self.defaultTimezone)

        return value.astimezone(self.defaultTimezone)

    def contractForReqId(self, reqId: ReqId) -> Contract | None:
        """
        Return the originating contract for ``reqId`` if one is known,
        consulting the subscription side first and falling back to the
        in-flight request side.

        The two registries are the only stores of contract identity:
        :attr:`subscriptions` owns it for live data flows (mktData,
        tickByTick, mktDepth, bars, scanners), and :attr:`requests`
        owns it for one-shot data requests that carried a ``contract``
        through ``open(...)``.
        """
        sub = self.subscriptions.get_sub(reqId)
        if sub is not None:
            return sub.contract

        req = self.requests.entry(ReqIdKey(reqId))
        if req is not None:
            return req.contract
        return None

    def _snapshotContractForReqId(self, reqId: ReqId) -> Contract | None:
        """Return a defensive copy of the contract for ``reqId`` so a
        stored snapshot survives later mutation of the original
        Contract. Used by ``tickNews`` to stamp NewsTick events."""
        contract = self.contractForReqId(reqId)
        return Contract.recreate(contract) if contract else None

    def orderKey(
        self, clientId: ClientId, orderId: OrderId, permId: PermId
    ) -> OrderKeyType:
        # an order placed manually from TWS has no API orderId
        return permId if orderId <= 0 else (clientId, orderId)

    def setTimeout(self, timeout: float) -> None:
        self.lastTime = datetime.now(self.defaultTimezone)
        if self._timeoutHandle:
            self._timeoutHandle.cancel()

        self._timeoutHandle = None
        self._timeout = timeout

        if timeout:
            self._setTimer(timeout)

    def _setTimer(self, delay: float = 0) -> None:
        if self.lastTime == datetime.min:
            return

        now = datetime.now(self.defaultTimezone)
        diff = (now - self.lastTime).total_seconds()

        if not delay:
            delay = self._timeout - diff

        if delay > 0:
            loop = getLoop()
            self._timeoutHandle = loop.call_later(delay, self._setTimer)
        else:
            self._logger.debug("Timeout")
            self.setTimeout(0)
            self.ib.timeoutEvent.emit(diff)

    # Helper methods for tick processing

    def _processTimestampTick(
        self, ticker: Ticker[EmptyT], fieldName: str, value: str
    ) -> None:
        """Convert timestamp string to datetime and set on ticker field."""
        timestamp = int(value)
        # Only populate if timestamp isn't '0' (we don't want to report "last trade: 20,000 days ago")
        if timestamp:
            setattr(
                ticker,
                fieldName,
                datetime.fromtimestamp(timestamp, self.defaultTimezone),
            )

    def _processRtVolumeTick(
        self, ticker: Ticker[EmptyT], tickType: int, value: str
    ) -> tuple[float, float] | None:
        """
        Parse RT Volume or RT Trade Volume tick.

        Format: price;size;ms since epoch;total volume;VWAP;single trade
        Example: 701.28;1;1348075471534;67854;701.46918464;true

        Returns (price, size) tuple if valid, None otherwise.
        """
        priceStr, sizeStr, rtTime, volume, vwap, _ = value.split(";")

        # Parse all fields before assigning any of them to the ticker.
        # A malformed string then leaves the ticker unchanged.
        totalVolume = float(volume) if volume else None
        vwapValue = float(vwap) if vwap else None
        tradeTime = (
            datetime.fromtimestamp(int(rtTime) / 1000, self.defaultTimezone)
            if rtTime
            else None
        )
        trade = None if priceStr == "" else (float(priceStr), float(sizeStr))

        if totalVolume is not None:
            setattr(ticker, RT_VOLUME_TICK_MAP[tickType], totalVolume)
        if vwapValue is not None:
            ticker.vwap = vwapValue
        if tradeTime is not None:
            ticker.rtTime = tradeTime
        return trade

    # wrapper methods

    def connectAck(self) -> None:
        pass

    def nextValidId(self, reqId: ReqId) -> None:
        # Bump the client's reqId sequence so subsequent requests don't
        # collide with the server-side counter. This is the only place
        # the request ids are updated from TWS.
        if reqId > 0:
            self.ib.client.updateReqId(reqId)
        # Answers IB.reqIdsAsync. The nextValidId TWS sends unasked at
        # connect finds no request open and settles nothing.
        self.requests.nextValidId.finish(SingletonKey("nextValidId"), reqId)

    def managedAccounts(self, accountsList: str) -> None:
        self.accounts = [a for a in accountsList.split(",") if a]

    def updateAccountTime(self, timestamp: str) -> None:
        pass

    def updateAccountValue(
        self, tag: str, val: str, currency: str, account: str
    ) -> None:
        key = (account, tag, currency, "")
        acctVal = AccountValue(account, tag, val, currency, "")
        self.accountValues[key] = acctVal
        self.ib.accountValueEvent.emit(acctVal)

    def accountDownloadEnd(self, _account: str) -> None:
        # sent after updateAccountValue and updatePortfolio both finished;
        # the values are in accountValues, and the request answers None
        self.requests.accountValues.finish(SingletonKey("accountValues"), None)

    def accountUpdateMulti(
        self,
        reqId: ReqId,
        account: str,
        modelCode: str,
        tag: str,
        val: str,
        currency: str,
    ) -> None:
        key = (account, tag, currency, modelCode)
        acctVal = AccountValue(account, tag, val, currency, modelCode)
        self.accountValues[key] = acctVal
        self.ib.accountValueEvent.emit(acctVal)

    def accountUpdateMultiEnd(self, reqId: ReqId) -> None:
        # The values are in accountValues; the request answers None.
        self.requests.accountUpdatesMulti.finish(ReqIdKey(reqId), None)

    def accountSummary(
        self, reqId: ReqId, account: str, tag: str, value: str, currency: str
    ) -> None:
        key = (account, tag, currency)
        acctVal = AccountValue(account, tag, value, currency, "")
        self.acctSummary[key] = acctVal
        self.ib.accountSummaryEvent.emit(acctVal)

    def accountSummaryEnd(self, reqId: ReqId) -> None:
        # The values are in acctSummary; the request answers None.
        self.requests.accountSummary.finish(ReqIdKey(reqId), None)

    def updatePortfolio(
        self,
        contract: Contract,
        posSize: Decimal | None,
        marketPrice: Decimal | None,
        marketValue: Decimal | None,
        averageCost: Decimal | None,
        unrealizedPNL: Decimal | None,
        realizedPNL: Decimal | None,
        account: str,
    ) -> None:
        contract = Contract.recreate(contract)
        portfItem = PortfolioItem(
            contract,
            posSize,
            marketPrice,
            marketValue,
            averageCost,
            unrealizedPNL,
            realizedPNL,
            account,
        )
        portfolioItems = self.portfolio[account]

        # ``not posSize`` covers ``None`` (no value on the wire) and
        # ``Decimal('0')`` (closed position) — both mean we should drop
        # the cached entry rather than store a zero-row.
        if not posSize:
            portfolioItems.pop(contract.conId, None)
        else:
            portfolioItems[contract.conId] = portfItem

        # Lazy %-formatting: the object repr is only rendered if INFO is
        # actually enabled, so a WARNING-level production run pays nothing
        # for these per-event handlers.
        self._logger.info("updatePortfolio: %s", portfItem)
        self.ib.updatePortfolioEvent.emit(portfItem)

    def position(
        self,
        account: str,
        contract: Contract,
        posSize: Decimal | None,
        avgCost: Decimal | None,
    ) -> None:
        contract = Contract.recreate(contract)
        position = Position(account, contract, posSize, avgCost)
        positions = self.positions[account]

        # ``not posSize`` covers ``None`` (no value on the wire) and
        # ``Decimal('0')`` (closed position) — both drop the cached entry.
        if not posSize:
            positions.pop(contract.conId, None)
        else:
            # else, add or replace the position in-place
            positions[contract.conId] = position

        self._logger.info("position: %s", position)
        # Append to a live reqPositionsAsync accumulator if one is in
        # flight; the registry call is a no-op otherwise, so the live
        # position-update event below always fires.
        self.requests.positions.append(SingletonKey("positions"), position)

        self.ib.positionEvent.emit(position)

    def positionEnd(self) -> None:
        self.requests.positions.finishRows(SingletonKey("positions"))

    def positionMulti(
        self,
        reqId: ReqId,
        account: str,
        modelCode: str,
        contract: Contract,
        pos: Decimal | None,
        avgCost: Decimal | None,
    ) -> None:
        # The rows of IB.reqPositionsMulti, collected for its request. They
        # stay out of the account-wide ``positions``: a row filtered by
        # model is that model's share, not the account's position.
        # Zero positions are left out, as ``positions()`` leaves them out.
        if pos:
            position = Position(
                account, Contract.recreate(contract), pos, avgCost, modelCode
            )
            self.requests.positionsMulti.append(ReqIdKey(reqId), position)

    def positionMultiEnd(self, reqId: ReqId) -> None:
        self.requests.positionsMulti.finishRows(ReqIdKey(reqId))

    def pnl(
        self,
        reqId: ReqId,
        dailyPnL: float | None,
        unrealizedPnL: float | None,
        realizedPnL: float | None,
    ) -> None:
        sub = self.subscriptions.get_sub(reqId)
        if not isinstance(sub, PnLSub):
            return

        pnl = sub.pnl
        pnl.dailyPnL = dailyPnL
        pnl.unrealizedPnL = unrealizedPnL
        pnl.realizedPnL = realizedPnL
        self.ib.pnlEvent.emit(pnl)

    def pnlSingle(
        self,
        reqId: ReqId,
        pos: Decimal | None,
        dailyPnL: float | None,
        unrealizedPnL: float | None,
        realizedPnL: float | None,
        value: float | None,
    ) -> None:
        sub = self.subscriptions.get_sub(reqId)
        if not isinstance(sub, PnLSingleSub):
            return

        pnlSingle = sub.pnlSingle
        pnlSingle.position = pos
        pnlSingle.dailyPnL = dailyPnL
        pnlSingle.unrealizedPnL = unrealizedPnL
        pnlSingle.realizedPnL = realizedPnL
        pnlSingle.value = value
        self.ib.pnlSingleEvent.emit(pnlSingle)

    def openOrder(
        self, orderId: OrderId, contract: Contract, order: Order, orderState: OrderState
    ) -> None:
        """
        This wrapper is called to:

        * feed in open orders at startup;
        * feed in open orders or order updates from other clients and TWS
          if clientId=master id;
        * feed in manual orders and order updates from TWS if clientId=0;
        * handle openOrders and allOpenOrders responses.
        """
        if order.whatIf:
            # Response to whatIfOrder. TWS sends a first reply without
            # margins, where the margin is empty or the unset double. A
            # second reply carries the margins.
            margin = orderState.initMarginChange
            if margin and float(margin) != UNSET_DOUBLE:
                self.requests.whatIf.finish(WhatIfKey(order.orderId), orderState)
        else:
            key = self.orderKey(order.clientId, order.orderId, order.permId)
            trade = self.trades.get(key)
            # Snapshot of TWS's unmerged view, with `?` placeholders
            # stripped. Stored on the trade as `serverOrder` so callers
            # can read fields that the MUTABLE_ORDER_FIELDS allowlist
            # does not yet propagate into ``trade.order``.
            serverOrderSnapshot = dataclasses.replace(order)
            for orderField in dataclasses.fields(serverOrderSnapshot):
                if getattr(serverOrderSnapshot, orderField.name) == "?":
                    setattr(serverOrderSnapshot, orderField.name, orderField.default)
            if trade:
                for fieldName in MUTABLE_ORDER_FIELDS:
                    setattr(trade.order, fieldName, getattr(order, fieldName))
                trade.serverOrder = serverOrderSnapshot
            else:
                contract = Contract.recreate(contract)
                orderStatus = OrderStatus(orderId=orderId, status=orderState.status)
                # ``trade.order`` and ``trade.serverOrder`` must be
                # distinct ``Order`` instances. ``trade.serverOrder`` is
                # rebuilt wholesale on each subsequent ``openOrder``,
                # while ``trade.order`` keeps user intent and only updates
                # via the MUTABLE_ORDER_FIELDS allowlist. Aliasing them
                # here would leak ``trade.order`` mutations back into the
                # first observed snapshot until the next callback.
                trade = Trade(
                    contract,
                    dataclasses.replace(serverOrderSnapshot),
                    orderStatus,
                    [],
                    [],
                    serverOrder=serverOrderSnapshot,
                )
                self.trades[key] = trade
                self._logger.info("openOrder: %s", trade)

            self.permId2Trade.setdefault(order.permId, trade)
            # An open orders request's answer, collected (or dropped, once
            # its caller gave up on it); otherwise this is a live order
            # update arriving outside any request and fires the live event.
            if self.requests.answering(SingletonKey("openOrders")):
                self.requests.openOrders.append(SingletonKey("openOrders"), trade)
            else:
                self.ib.openOrderEvent.emit(trade)
            self._takeInEarlierFills(trade)

        # make sure that the client issues order ids larger than any
        # order id encountered (even from other clients) to avoid
        # "Duplicate order id" error
        self.ib.client.updateReqId(orderId + 1)

    def openOrderEnd(self) -> None:
        self.requests.openOrders.finishRows(SingletonKey("openOrders"))

    def completedOrder(
        self, contract: Contract, order: Order, orderState: OrderState
    ) -> None:
        # ``completedStatus`` carries the post-hoc terminal state TWS
        # records for completed orders; ``status`` may be unset on this
        # path. Fall back to ``status`` when it is.
        rawStatus = orderState.completedStatus or orderState.status
        terminalStatus = OrderStatus.terminalFromCompleted(rawStatus)
        if terminalStatus is None:
            # The completed-orders channel is terminal BY DEFINITION. An
            # unset or unrecognized status string must never let this trade
            # masquerade as an open working order in openTrades()/openOrders()
            # forever — it would render as a permanently uncancellable "open"
            # order in every consumer. Preserve the raw value in the trade
            # log; classify as Inactive (no longer active at the broker).
            self._logger.warning(
                "completedOrder: permId=%s reported non-terminal status %r; "
                "classifying Inactive",
                order.permId,
                rawStatus,
            )
            terminalStatus = OrderStatus.Inactive
        # Any rewrite — a recognised TWS phrasing or the Inactive fallback —
        # keeps the original text in the trade log.
        statusNormalized = terminalStatus != rawStatus
        existing = self.permId2Trade.get(order.permId)
        if existing is not None:
            # An ``openOrder`` snapshot for this permId already wired up
            # a Trade. ``completedOrder`` is the terminal-state echo at
            # startup; reuse the existing Trade so callers don't see two
            # objects for one order, but mirror the terminal status onto
            # it so ``Trade.isDone()`` is honest. Don't re-emit
            # ``cancelledEvent`` / ``filledEvent`` — those fired on the
            # original transition (or will fire when the matching
            # ``orderStatus`` callback arrives in the same wave).
            if existing.orderStatus.status != terminalStatus:
                existing.orderStatus.status = terminalStatus
            trade = existing
        else:
            contract = Contract.recreate(contract)
            orderStatus = OrderStatus(
                orderId=order.orderId,
                status=terminalStatus,
                # Carry the owning client so consumers that adjudicate manual
                # operations by ``orderStatus.clientId`` (the live-update
                # convention) see the true owner instead of a default 0.
                clientId=order.clientId,
            )
            trade = Trade(contract, order, orderStatus, [], [])
            self.trades[order.permId] = trade
            self.permId2Trade[order.permId] = trade
        if statusNormalized:
            trade.log.append(
                TradeLogEntry(
                    self.lastTime,
                    terminalStatus,
                    f"completed-order replay reported raw status {rawStatus!r}",
                )
            )

        # No-op if the request was already settled (e.g. a stray second
        # wave after completedOrdersEnd already fired), instead of the
        # KeyError the legacy direct-index access used to raise.
        self.requests.completedOrders.append(SingletonKey("completedOrders"), trade)
        self._takeInEarlierFills(trade)

    def completedOrdersEnd(self) -> None:
        self.requests.completedOrders.finishRows(SingletonKey("completedOrders"))

    def orderStatus(
        self,
        orderId: OrderId,
        status: str,
        filled: Decimal | None,
        remaining: Decimal | None,
        avgFillPrice: Decimal | None,
        permId: PermId,
        parentId: OrderId,
        lastFillPrice: Decimal | None,
        clientId: ClientId,
        whyHeld: str,
        mktCapPrice: Decimal | None = None,
    ) -> None:
        key = self.orderKey(clientId, orderId, permId)
        trade = self.trades.get(key)
        if trade:
            msg: str | None
            oldStatus = trade.orderStatus.status
            new = {
                "status": status,
                "filled": filled,
                "remaining": remaining,
                "avgFillPrice": avgFillPrice,
                "permId": permId,
                "parentId": parentId,
                "lastFillPrice": lastFillPrice,
                "clientId": clientId,
                "whyHeld": whyHeld,
                "mktCapPrice": mktCapPrice,
            }
            curr = dataclassAsDict(trade.orderStatus)
            isChanged = curr != {**curr, **new}

            if isChanged:
                # the trade's live status, changed in place
                for name, value in new.items():
                    setattr(trade.orderStatus, name, value)
                msg = ""
            elif (
                status == "Submitted"
                and trade.log
                and trade.log[-1].message == "Modify"
            ):
                # order modifications are acknowledged
                msg = "Modified"
            else:
                msg = None

            if msg is not None:
                logEntry = TradeLogEntry(self.lastTime, status, msg)
                trade.log.append(logEntry)
                self._logger.info("orderStatus: %s", trade)
                self.ib.orderStatusEvent.emit(trade)
                trade.statusEvent.emit(trade)
                if status != oldStatus:
                    if status == OrderStatus.Filled:
                        trade.filledEvent.emit(trade)
                    elif status == OrderStatus.Cancelled or (
                        # the event the held error would have fired
                        status == OrderStatus.Inactive
                        and oldStatus == OrderStatus.ValidationError
                        and (trade.modifyUnconfirmed or trade.endHeld)
                    ):
                        trade.cancelledEvent.emit(trade)
        else:
            self._logger.error(
                "orderStatus: No order found for orderId %s and clientId %s",
                orderId,
                clientId,
            )

    def _noteCorrection(self, fill: Fill) -> None:
        """Log a new execution that looks like IBKR's correction of an
        earlier one. IBKR documents a correction as the same execution sent
        again with an execId that differs only in the digits after the
        final period. Its exact grammar and what follows it (commissions, a
        changed price) are not documented, so the fill is kept as received
        and counts in Trade.filled(); orderStatus.filled is TWS's own
        total."""
        base, _, revision = fill.execution.execId.rpartition(".")
        if not base or not revision.isdigit():
            return
        # Combo legs and allocations can share a base, so each keeps a list.
        siblings = self._fillsByExecIdBase.setdefault(base, [])
        repeated = [e.execution.execId for e in siblings if _sameExecution(e, fill)]
        siblings.append(fill)
        if repeated:
            self._logger.warning(
                "Execution %s looks like a correction of %s (same execution, "
                "execId differs after the final period). Both count in "
                "Trade.filled(); orderStatus.filled is TWS's total.",
                fill.execution.execId,
                ", ".join(repeated),
            )

    def execDetails(
        self, reqId: ReqId, contract: Contract, execution: Execution
    ) -> None:
        """
        This wrapper handles both live fills and responses to
        reqExecutions.
        """
        self._logger.info("execDetails %s", execution)
        if execution.orderId == UNSET_INTEGER:
            # bug in TWS: executions of manual orders have unset value
            execution.orderId = 0

        trade = self._tradeForExecution(execution)

        # A combo's execution contract has no legs (its order's has, and
        # a bag the user built has conId 0): the trade, found by its
        # order, says which bag it is.
        if trade and (
            contract == trade.contract
            or contract.secType == trade.contract.secType == "BAG"
        ):
            contract = trade.contract
        else:
            contract = Contract.recreate(contract)

        execId = execution.execId
        # A row of a reqExecutions answer (even one its caller gave up on)
        # is history; any other execution is a live fill.
        isLive = not self.requests.answering(ReqIdKey(reqId))
        time = self.lastTime if isLive else execution.time
        # If a commissionReport for this execId arrived ahead of the
        # fill (rare cross-client / startup-replay race), drain the
        # parked report onto this fresh Fill so the pair lands together.
        parkedReport = self._pendingCommissionReports.pop(execId, None)
        fill = Fill(contract, execution, parkedReport or CommissionReport(), time)
        if execId not in self.fills:
            self.fills[execId] = fill
            self._noteCorrection(fill)
        else:
            fill = self.fills[execId]

        if trade:
            if execId not in self._attachedExecIds:
                self._attachedExecIds.add(execId)
                trade.fills.append(fill)
                logEntry = TradeLogEntry(
                    time,
                    trade.orderStatus.status,
                    f"Fill {execution.shares}@{execution.price}",
                )
                trade.log.append(logEntry)

            # A request response and a live execution can race for the same
            # execId. Historical ingestion owns storage, while this set owns
            # live delivery, so either arrival order emits the live fact once.
            if isLive and execId not in self._liveExecIds:
                self._liveExecIds.add(execId)
                self._logger.info("execDetails: %s", fill)
                self.ib.execDetailsEvent.emit(trade, fill)
                trade.fillEvent(trade, fill)
                # Out-of-order commissionReport arrived first; emit the paired
                # event now that the live fill and Trade are both known.
                if parkedReport is not None:
                    self.ib.commissionReportEvent.emit(trade, fill, parkedReport)
                    trade.commissionReportEvent.emit(trade, fill, parkedReport)
        elif isLive and execId not in self._liveExecIds:
            # No Trade yet: a fill can come before its order's openOrder,
            # and a master client may not have seen another client's order.
            # The Trade takes the fill in when it appears.
            waiting = self._fillsAwaitingTrade.setdefault(execution.permId, [])
            if execId not in waiting:
                waiting.append(execId)

        if not isLive:
            self.requests.executions.append(ReqIdKey(reqId), fill)

    def _takeInEarlierFills(self, trade: Trade) -> None:
        """Attach the live fills that arrived before ``trade`` existed, and
        fire the events they could not fire then, once each: the
        execution, and the commission report if it came too."""
        for execId in self._fillsAwaitingTrade.pop(trade.order.permId, []):
            if execId in self._liveExecIds or execId in self._attachedExecIds:
                continue
            fill = self.fills[execId]
            self._attachedExecIds.add(execId)
            trade.fills.append(fill)
            execution = fill.execution
            trade.log.append(
                TradeLogEntry(
                    fill.time,
                    trade.orderStatus.status,
                    f"Fill {execution.shares}@{execution.price}",
                )
            )
            self._liveExecIds.add(execId)
            self._logger.info("execDetails: %s", fill)
            self.ib.execDetailsEvent.emit(trade, fill)
            trade.fillEvent.emit(trade, fill)
            report = fill.commissionReport
            if report.execId == execId:
                self.ib.commissionReportEvent.emit(trade, fill, report)
                trade.commissionReportEvent.emit(trade, fill, report)

    def execDetailsEnd(self, reqId: ReqId) -> None:
        self.requests.executions.finishRows(ReqIdKey(reqId))

    def _tradeForExecution(self, execution: Execution) -> Trade | None:
        """Find the trade that ``execution`` fills.

        Looks it up by permId once an openOrder has reported one, otherwise
        by client and order id, because a fill can arrive before any
        openOrder for the order."""
        trade = self.permId2Trade.get(execution.permId)
        if not trade:
            key = self.orderKey(execution.clientId, execution.orderId, execution.permId)
            trade = self.trades.get(key)
        return trade

    def commissionReport(self, commissionReport: CommissionReport) -> None:
        # ``commissionReport.yield_`` and ``realizedPNL`` are
        # ``Decimal | None``; ``None`` is the unset value, so they are
        # passed through as decoded rather than substituted.
        fill = self.fills.get(commissionReport.execId)
        if fill:
            # the fill's own report, completed in place (the fill is
            # frozen, and already handed out)
            report = fill.commissionReport
            if report == commissionReport:
                return  # repeated report, already applied
            for f in dataclasses.fields(commissionReport):
                setattr(report, f.name, getattr(commissionReport, f.name))
            self._logger.info("commissionReport: %s", report)
            trade = self._tradeForExecution(fill.execution)
            if trade and commissionReport.execId in self._liveExecIds:
                self.ib.commissionReportEvent.emit(trade, fill, report)
                trade.commissionReportEvent.emit(trade, fill, report)
            else:
                # Historical request responses update the cached Fill but never
                # enter the live commission event surface.
                pass
        else:
            # Two cases land here:
            #  - commission report is for an execId from another client
            #    (legitimate ignore — was already silently dropped),
            #  - report arrived ahead of its execDetails (rare startup
            #    or cross-client replay race). Park it by execId so
            #    ``execDetails`` can pair it on arrival rather than
            #    losing the commission entirely. Bounded FIFO: evict
            #    the oldest entry once we exceed the cap so an
            #    unbounded stream of orphan reports cannot grow this
            #    dict without limit.
            self._pendingCommissionReports[commissionReport.execId] = commissionReport
            if len(self._pendingCommissionReports) > _MAX_PENDING_COMMISSION_REPORTS:
                self._pendingCommissionReports.popitem(last=False)

    def orderBound(self, permId: PermId, clientId: ClientId, orderId: OrderId) -> None:
        # IBKR's contract on this callback is ``(permId, clientId,
        # orderId)``, and the decoder (``_protoOrderBound``) calls us with
        # that argument order. The body stays a no-op — the wrapper has no
        # domain-side bookkeeping tied to manual-order binding — but the
        # signature follows that contract so subclasses overriding this
        # method see the values under their documented names.
        pass

    def contractDetails(self, reqId: ReqId, contractDetails: ContractDetails) -> None:
        self.requests.contractDetails.append(ReqIdKey(reqId), contractDetails)

    bondContractDetails = contractDetails

    def contractDetailsEnd(self, reqId: ReqId) -> None:
        self.requests.contractDetails.finishRows(ReqIdKey(reqId))

    def symbolSamples(
        self, reqId: ReqId, contractDescriptions: list[ContractDescription]
    ) -> None:
        self.requests.matchingSymbols.finish(ReqIdKey(reqId), contractDescriptions)

    def marketRule(
        self, marketRuleId: int, priceIncrements: list[PriceIncrement]
    ) -> None:
        self.requests.marketRule.finish(
            CompositeKey("marketRule", (marketRuleId,)), priceIncrements
        )

    def marketDataType(self, reqId: ReqId, marketDataId: int | None) -> None:
        """IBKR reports the type of market data it serves ``reqId`` with.
        A message without a type reports nothing."""
        ticker = self._get_ticker(reqId)
        if ticker is None or marketDataId is None:
            return
        try:
            ticker.marketDataType = MarketDataType(marketDataId)
        except ValueError:
            self._logger.warning(
                "unknown market data type %s for reqId %s", marketDataId, reqId
            )
            return
        self.pendingTickers.add(ticker)

    def realtimeBar(self, reqId: ReqId, bar: RealTimeBar) -> None:
        sub = self.subscriptions.get_sub(reqId)
        if not isinstance(sub, RealTimeBarsSub):
            return
        bars = sub.bars
        bars.append(bar)
        self.ib.barUpdateEvent.emit(bars, True)
        bars.updateEvent.emit(bars, True)

    def historicalData(self, reqId: ReqId, date: str, bar: BarData) -> None:
        key = ReqIdKey(reqId)
        if key not in self.requests:
            return

        # ``formatDate=3`` omits the year (``MMdd HH:MM:SS <tz>``), so a
        # bar cannot be dated on its own. Its date stays the default and
        # ``historicalDataEnd`` dates the whole ascending run: the
        # ``HistoricalData`` message carries only ``reqId`` and bars, and
        # IBKR's response bounds arrive in ``HistoricalDataEnd``.
        short = isIBShortDatetime(date)
        if not short:
            bar.date = self._normalizeDatetime(parseIBDatetime(date))

        # The bars of a request, or the refill of bars already answered.
        refills = self.requests.refills
        historical = self.requests.historicalData
        if (refill := refills.get(key)) is not None:
            if refills.append(key, bar) and short:
                self._noteUndated(key, refill.future, _ShortDated(date, bar))
        elif (req := historical.get(key)) is not None:
            if historical.append(key, bar) and short:
                self._noteUndated(key, req.future, _ShortDated(date, bar))

    def _noteUndated(
        self,
        key: RequestKey,
        future: asyncio.Future[list[BarData]] | asyncio.Future[list[BarData] | None],
        shortDated: _ShortDated,
    ) -> None:
        """Hold a ``formatDate=3`` bar of the request for ``key`` until its
        end message dates it.

        The request's end drops what is still held, however it ends:
        answered, refused, failed, withdrawn or abandoned."""
        undated = self._undated.get(key)
        if undated is None:
            run: list[_ShortDated] = []
            self._undated[key] = undated = run
            future.add_done_callback(lambda _: self._dropUndated(key, run))
        undated.append(shortDated)

    def _dropUndated(self, key: RequestKey, undated: list[_ShortDated]) -> None:
        """Drop ``undated`` from ``key``, unless the key holds another run
        by now."""
        if self._undated.get(key) is undated:
            del self._undated[key]

    def historicalDataEnd(self, reqId: ReqId, _start: str, _end: str) -> None:
        key = ReqIdKey(reqId)
        # Dropped however the end is handled, so an owed or refused answer
        # leaves nothing behind.
        undated = self._undated.pop(key, [])
        refills = self.requests.refills
        if refills.get(key) is not None:
            self._dateShortBars(undated, _start, _end)
            refills.finishRows(key)
            return

        historical = self.requests.historicalData
        if historical.get(key) is not None:
            self._dateShortBars(undated, _start, _end)

        historical.finishRows(key)

    def _dateShortBars(
        self, undated: list[_ShortDated], startDateStr: str, endDateStr: str
    ) -> None:
        """Stamp years onto the ``formatDate=3`` bars held for a request.

        The response bounds IB reports alongside the dataset are full
        ``yyyymmdd`` timestamps even when the bars themselves are not, so
        they anchor the run. When neither bound survives parsing the run
        is anchored on the current time instead, which is right for every
        request that ends at or near now and is still better than
        dropping the whole dataset.
        """
        if not undated:
            return

        start = self._parseResponseBound(startDateStr)
        end = self._parseResponseBound(endDateStr)
        if start is None and end is None:
            self._logger.warning(
                "historicalData: formatDate=3 bars arrived without usable "
                "response bounds; inferring the year from the current date"
            )

        dates = parseIBShortDatetimes(
            [shortDated.date for shortDated in undated], start=start, end=end
        )
        for shortDated, date in zip(undated, dates, strict=True):
            shortDated.bar.date = self._normalizeDatetime(date)

    @staticmethod
    def _parseResponseBound(s: str) -> datetime | None:
        """Parse a historical start/end bound, tolerating anything odd.

        A bound that IB omits, truncates, or stamps with a timezone this
        host doesn't know must not take the dataset down with it.
        """
        if not s:
            return None

        try:
            parsed = parseIBDatetime(s)
        except (ValueError, KeyError, OverflowError, OSError, TypeError):
            # malformed text, unknown time zone, out-of-range epoch
            return None

        if isinstance(parsed, datetime):
            return parsed

        # A bare date (yyyymmdd) bounds the run from the start of that day.
        return datetime(parsed.year, parsed.month, parsed.day)

    def historicalDataUpdate(self, reqId: ReqId, date: str, bar: BarData) -> None:
        sub = self.subscriptions.get_sub(reqId)
        if not isinstance(sub, HistoricalBarsSub):
            return
        bars = sub.bars
        if not bars:
            return

        if self._undated.get(ReqIdKey(sub.reqId)):
            # The historical run this subscription extends is still
            # awaiting ``historicalDataEnd`` to date its ``formatDate=3``
            # bars, so there is nothing to order this update against yet.
            return

        lastDate = bars[-1].date
        if isIBShortDatetime(date):
            # A live update carries no response bounds at all, but the
            # bars already dated for this subscription do: an update sits
            # on or just past the last one.
            [dated] = parseIBShortDatetimes(
                [date],
                start=lastDate if isinstance(lastDate, datetime) else None,
            )
            bar.date = self._normalizeDatetime(dated)
        else:
            bar.date = self._normalizeDatetime(parseIBDatetime(date))

        if bar.date < lastDate:
            return

        hasNewBar = len(bars) == 0 or bar.date > lastDate
        if hasNewBar:
            bars.append(bar)
        elif bars[-1] != bar:
            bars[-1] = bar
        else:
            return

        self.ib.barUpdateEvent.emit(bars, hasNewBar)
        bars.updateEvent.emit(bars, hasNewBar)

    def headTimestamp(self, reqId: ReqId, headTimestamp: str) -> None:
        # ``parseIBDatetime`` raises ``ValueError`` for any input it cannot
        # parse, including an unknown timezone name. Any failure is reported
        # as the request's error, so the frame is not silently dropped and
        # the awaiter does not hang.
        try:
            dt = self._normalizeDatetime(parseIBDatetime(headTimestamp))
            self.requests.headTimestamp.finish(ReqIdKey(reqId), dt)
        except Exception as exc:  # noqa: BLE001 - delivered to the awaiter
            self.requests.set_error(ReqIdKey(reqId), exc)

    def historicalTicks(
        self, reqId: ReqId, ticks: list[HistoricalTick], done: bool
    ) -> None:
        self.requests.historicalTicks.extend(ReqIdKey(reqId), ticks)
        if done:
            self.requests.historicalTicks.finishRows(ReqIdKey(reqId))

    def historicalTicksBidAsk(
        self, reqId: ReqId, ticks: list[HistoricalTickBidAsk], done: bool
    ) -> None:
        self.requests.historicalTicksBidAsk.extend(ReqIdKey(reqId), ticks)
        if done:
            self.requests.historicalTicksBidAsk.finishRows(ReqIdKey(reqId))

    def historicalTicksLast(
        self, reqId: ReqId, ticks: list[HistoricalTickLast], done: bool
    ) -> None:
        self.requests.historicalTicksLast.extend(ReqIdKey(reqId), ticks)
        if done:
            self.requests.historicalTicksLast.finishRows(ReqIdKey(reqId))

    # additional wrapper method provided by Client
    def priceSizeTick(
        self,
        reqId: ReqId,
        tickType: int,
        price: float | None,
        size: float,
        attrib: TickAttrib | None = None,
    ) -> None:
        # ``attrib`` carries the canAutoExecute / pastLimit / preOpen flags
        # decoded from the wire ``attrMask`` bitfield; None when the caller
        # has none.
        ticker = self._get_ticker(reqId)
        if not ticker:
            # Stray tick after :meth:`IB.cancelMktData` is normal — TWS
            # still emits a handful of ticks for ~1-2 seconds after the
            # cancel lands.
            self._logger.debug(f"priceSizeTick: Unknown reqId: {reqId}")
            return

        if price is None:
            # IBKR sent no price: the tick has nothing to show. A price of
            # 0 would read as a real one.
            return

        # The flags of the last price tick; without ``attrib`` the Ticker
        # keeps the flags it has.
        if attrib is not None:
            ticker.tickAttrib = attrib

        # The values the ticker shows: the wire's, or the empty values of
        # ``defaults`` for a side IBKR reports as having no quote.
        shownPrice: float | EmptyT = price
        shownSize: float | EmptyT = size

        # Allow overwriting IBKR's default "empty price" of -1 when there is no qty/size on a side.
        # https://interactivebrokers.github.io/tws-api/tick_types.html
        if tickType in {1, 66}:
            # Note: Keep these size==0 overrides INSIDE each tickType where it is needed because
            #       other tickTypes like open/high/low/close are values with size=0 but those
            #       are still valid prices to receive.
            # Bid/Ask updates always have a Price+Size delivered at the same time, while the
            # other properties are mainly price-only delivery methods.
            if size == 0:
                shownPrice = self.defaultEmptyPrice
                shownSize = self.defaultEmptySize

            ticker.prevBid = ticker.bid
            ticker.prevBidSize = ticker.bidSize
            ticker.bid = shownPrice
            ticker.bidSize = shownSize
        elif tickType in {2, 67}:
            if size == 0:
                shownPrice = self.defaultEmptyPrice
                shownSize = self.defaultEmptySize

            ticker.prevAsk = ticker.ask
            ticker.prevAskSize = ticker.askSize
            ticker.ask = shownPrice
            ticker.askSize = shownSize
        elif tickType in {4, 68}:
            if self._isNoLastTrade(ticker, price, size):
                shownPrice = self.defaultEmptyPrice
                shownSize = self.defaultEmptySize

            # BUG? IBKR is sometimes sending a GOOD VALUE followed by a PREVIOUS value all under tickType=4?
            # e.g. I get the SPX close delivered first with size=0, then I get another data point with size=1 priced one point lower,
            # but since the older price is delivered second, it replaces the "last" value with a wrong value? Not sure if it's
            # an IBKR data problem or a logic problem somewhere here?
            # More research: IBKR also shows the bad value in their own app, so there is a data bug in their own server logic somewhere.

            ticker.prevLast = ticker.last
            ticker.prevLastSize = ticker.lastSize
            ticker.last = shownPrice
            ticker.lastSize = shownSize
        else:
            if tickType not in PRICE_TICK_MAP:
                # a tick type IBKR added after this release: skip it
                self._logger.debug(
                    "unmapped tickType %s (%r) for %s", tickType, price, ticker.contract
                )
                return

            setattr(ticker, PRICE_TICK_MAP[tickType], price)

        self._logTick(ticker, tickType, shownPrice, shownSize)
        self.pendingTickers.add(ticker)

    def _isNoLastTrade(self, ticker: Ticker[EmptyT], price: float, size: float) -> bool:
        """Whether a last-price tick is IBKR's marker for no last trade: a
        price of -1 with a size of 0.

        A trade has a size, so for a contract that trades the marker is
        always the marker, whichever tick (such as the close) comes first.
        An index (secType IND) reports its value with a size of 0, and some
        indexes are -1 as a value: TICK-NYSE ranges from -10,000 to 10,000.
        Those have no close. For an index, or a contract whose secType is
        not known, -1 with size 0 is the marker only once a close above 0
        shows the values are positive."""
        if price != -1 or size != 0:
            return False
        secType = ticker.contract.secType if ticker.contract else ""
        if secType not in {"IND", ""}:
            return True
        close = ticker.close
        return self.defaults.isPrice(close) and close > 0

    def _logTick(
        self,
        ticker: Ticker[EmptyT],
        tickType: int,
        price: float | EmptyT | None,
        size: float | EmptyT,
    ) -> None:
        """Append a tick to ``ticker.ticks`` if it carries a price or a size
        other than 0. A tick with only empty values and zeros (a side
        emptied, a size tick with no price and no size) is not logged,
        whatever values ``defaults`` uses."""
        defaults = self.defaults
        if (defaults.isPrice(price) and price != 0) or (
            defaults.isSize(size) and size != 0
        ):
            ticker.ticks.append(TickData(self.lastTime, tickType, price, size))

    def tickSize(self, reqId: ReqId, tickType: int, size: float) -> None:
        ticker = self._get_ticker(reqId)
        if not ticker:
            # Stray size tick after cancel; see :meth:`priceSizeTick`.
            self._logger.debug(f"tickSize: Unknown reqId: {reqId}")
            return

        # The price logged with the tick: the price of the tick's side, or
        # an empty value when that side has none.
        price: float | EmptyT | None = self.defaultEmptyPrice

        # https://interactivebrokers.github.io/tws-api/tick_types.html
        if tickType in {0, 69}:
            if size == ticker.bidSize:
                return

            ticker.prevBidSize = ticker.bidSize
            if size == 0:
                ticker.bid = self.defaultEmptyPrice
                ticker.bidSize = self.defaultEmptySize
            else:
                price = ticker.bid
                ticker.bidSize = size
        elif tickType in {3, 70}:
            if size == ticker.askSize:
                return

            ticker.prevAskSize = ticker.askSize
            if size == 0:
                ticker.ask = self.defaultEmptyPrice
                ticker.askSize = self.defaultEmptySize
            else:
                price = ticker.ask
                ticker.askSize = size
        elif tickType in {5, 71}:
            price = ticker.last

            if ticker.isUnset(price):
                return

            if size != ticker.lastSize:
                ticker.prevLastSize = ticker.lastSize
                ticker.lastSize = size
        else:
            if tickType not in SIZE_TICK_MAP:
                # a tick type IBKR added after this release: skip it
                self._logger.debug(
                    "unmapped tickType %s (%r) for %s", tickType, size, ticker.contract
                )
                return

            setattr(ticker, SIZE_TICK_MAP[tickType], size)

        self._logTick(ticker, tickType, price, size)
        self.pendingTickers.add(ticker)

    def tickSnapshotEnd(self, reqId: ReqId) -> None:
        self.requests.snapshots.finish(ReqIdKey(reqId), None)
        # A snapshot's subscription lifecycle ends here: IB auto-completes
        # snapshots, so close it (without a wire cancel — cancelling a
        # snapshot is a protocol error) to drop the one-shot subscription
        # and its private Ticker from the registry. Without this, every
        # ``reqMktData(snapshot=True)`` would leave its sub (and Ticker)
        # pinned in the reqId index for the life of the connection. Close
        # is idempotent, so ``reqTickersAsync`` re-closing in its
        # ``finally`` is a no-op.
        sub = self.subscriptions.get_sub(reqId)
        if isinstance(sub, MktDataSub) and sub.snapshot:
            sub.close(send_cancel=False)

    def tickByTickAllLast(
        self,
        reqId: ReqId,
        tickType: int,
        time: int,
        price: float | None,
        size: float,
        tickAttribLast: TickAttribLast,
        exchange: str,
        specialConditions: str,
    ) -> None:
        ticker = self._get_ticker(reqId)
        if not ticker:
            # Stray tick after :meth:`IB.cancelTickByTickData`.
            self._logger.debug(f"tickByTickAllLast: Unknown reqId: {reqId}")
            return

        if price is None:
            # IBKR sent no price: a price of 0 would read as a trade at 0.
            return

        shownPrice: float | EmptyT = price
        shownSize: float | EmptyT = size
        if self._isNoLastTrade(ticker, price, size):
            shownPrice = self.defaultEmptyPrice
            shownSize = self.defaultEmptySize

        ticker.prevLast = ticker.last
        ticker.prevLastSize = ticker.lastSize
        ticker.last = shownPrice
        ticker.lastSize = shownSize

        # Wire-reported exchange tick time (epoch seconds) is authoritative;
        # ``self.lastTime`` is a local-clock fallback used only when the
        # wire delivered no time field.
        tickTime = (
            datetime.fromtimestamp(time, self.defaultTimezone)
            if time
            else self.lastTime
        )
        tick = TickByTickAllLast(
            tickType,
            tickTime,
            shownPrice,
            shownSize,
            tickAttribLast,
            exchange,
            specialConditions,
        )

        ticker.tickByTicks.append(tick)
        self.pendingTickers.add(ticker)

    def tickByTickBidAsk(
        self,
        reqId: ReqId,
        time: int,
        bidPrice: float,
        askPrice: float,
        bidSize: float,
        askSize: float,
        tickAttribBidAsk: TickAttribBidAsk,
    ) -> None:
        ticker = self._get_ticker(reqId)
        if not ticker:
            # Stray tick after :meth:`IB.cancelTickByTickData`.
            self._logger.debug(f"tickByTickBidAsk: Unknown reqId: {reqId}")
            return

        if bidPrice != ticker.bid:
            ticker.prevBid = ticker.bid
            ticker.bid = bidPrice if bidPrice > 0 else self.defaultEmptyPrice

        if bidSize != ticker.bidSize:
            ticker.prevBidSize = ticker.bidSize
            ticker.bidSize = bidSize if bidSize > 0 else self.defaultEmptySize

        if askPrice != ticker.ask:
            ticker.prevAsk = ticker.ask
            ticker.ask = askPrice if askPrice > 0 else self.defaultEmptyPrice

        if askSize != ticker.askSize:
            ticker.prevAskSize = ticker.askSize
            ticker.askSize = askSize if askSize > 0 else self.defaultEmptySize

        tickTime = (
            datetime.fromtimestamp(time, self.defaultTimezone)
            if time
            else self.lastTime
        )
        tick = TickByTickBidAsk(
            tickTime, bidPrice, askPrice, bidSize, askSize, tickAttribBidAsk
        )

        ticker.tickByTicks.append(tick)
        self.pendingTickers.add(ticker)

    def tickByTickMidPoint(self, reqId: ReqId, time: int, midPoint: float) -> None:
        ticker = self._get_ticker(reqId)
        if not ticker:
            # Stray tick after :meth:`IB.cancelTickByTickData`.
            self._logger.debug(f"tickByTickMidPoint: Unknown reqId: {reqId}")
            return

        tickTime = (
            datetime.fromtimestamp(time, self.defaultTimezone)
            if time
            else self.lastTime
        )
        tick = TickByTickMidPoint(tickTime, midPoint)
        ticker.tickByTicks.append(tick)
        self.pendingTickers.add(ticker)

    def tickString(self, reqId: ReqId, tickType: int, value: str) -> None:
        if not (ticker := self._get_ticker(reqId)):
            return

        try:
            # Simple string assignments (O(1) dict lookup)
            if tickType in STRING_TICK_MAP:
                setattr(ticker, STRING_TICK_MAP[tickType], value)
            elif tickType in TIMESTAMP_TICK_MAP:
                # Timestamp conversion (O(1) dict lookup)
                self._processTimestampTick(ticker, TIMESTAMP_TICK_MAP[tickType], value)
            elif tickType in RT_VOLUME_TICK_MAP:
                # RT Volume or RT Trade Volume (O(1) dict lookup + helper)
                result = self._processRtVolumeTick(ticker, tickType, value)
                if result:
                    price, size = result
                    ticker.prevLast = ticker.last
                    ticker.prevLastSize = ticker.lastSize
                    ticker.last = price
                    ticker.lastSize = size
                    tick: TickData[EmptyT] = TickData(
                        self.lastTime, tickType, price, size
                    )
                    ticker.ticks.append(tick)
            elif tickType == 59:
                # https://interactivebrokers.github.io/tws-api/tick_types.html#ib_dividends
                ticker.dividends = _parseDividends(value)
            else:
                self._logger.error(
                    f"tickString with tickType {tickType}: unhandled value: {value!r}"
                )

            self.pendingTickers.add(ticker)
        except ValueError:
            self._logger.error(
                f"tickString with tickType {tickType}: malformed value: {value!r}"
            )

    def tickGeneric(self, reqId: ReqId, tickType: int, value: float | None) -> None:
        ticker = self._get_ticker(reqId)
        if not ticker or value is None:
            # Without a value the tick has nothing to show; 0 would read as
            # a real value, and as "not halted" for the halted ticks.
            return

        try:
            number = float(value)
        except ValueError:
            self._logger.error(
                f"[tickType {tickType}] genericTick: malformed value: {value!r}"
            )
            return

        # The "empty size" clamp normalizes IBKR's "no quote" sentinel
        # (negative / zero values for sided book metrics) into the
        # user-configured empty value. But certain tick types carry
        # signed semantics or a -1 unset code that must survive — see
        # ``_GENERIC_TICK_NO_CLAMP`` for the rationale.
        shown: float | EmptyT = number
        if tickType not in _GENERIC_TICK_NO_CLAMP and not number > 0:
            shown = self.defaultEmptySize

        if tickType not in GENERIC_TICK_MAP:
            # a tick type IBKR added after this release: skip it
            self._logger.debug(
                "unmapped tickType %s (%r) for %s", tickType, value, ticker.contract
            )
            return

        # The halted ticks are never clamped, so ``number`` is what they show.
        if tickType in _HALTED_TICKS:
            with suppress(ValueError):
                shown = HaltedStatus(int(number))

        setattr(ticker, GENERIC_TICK_MAP[tickType], shown)

        tick = TickData(self.lastTime, tickType, shown, 0)
        ticker.ticks.append(tick)
        self.pendingTickers.add(ticker)

    def tickReqParams(
        self,
        reqId: ReqId,
        minTick: float | None,
        bboExchange: str,
        snapshotPermissions: int,
    ) -> None:
        ticker = self._get_ticker(reqId)
        if not ticker:
            return

        # None: IBKR sent no min tick, and the Ticker keeps the one it has.
        if minTick is not None:
            ticker.minTick = minTick
        ticker.bboExchange = bboExchange
        ticker.snapshotPermissions = snapshotPermissions

    def smartComponents(self, reqId: ReqId, components: list[SmartComponent]) -> None:
        self.requests.smartComponents.finish(ReqIdKey(reqId), components)

    def mktDepthExchanges(
        self, depthMktDataDescriptions: list[DepthMktDataDescription]
    ) -> None:
        self.requests.mktDepthExchanges.finish(
            SingletonKey("mktDepthExchanges"), depthMktDataDescriptions
        )

    def updateMktDepth(
        self,
        reqId: ReqId,
        position: int,
        operation: int,
        side: int,
        price: float,
        size: float,
    ) -> None:
        self.updateMktDepthL2(reqId, position, "", operation, side, price, size)

    def updateMktDepthL2(
        self,
        reqId: ReqId,
        position: int,
        marketMaker: str,
        operation: int,
        side: int,
        price: float,
        size: float,
        isSmartDepth: bool = False,
    ) -> None:
        # operation: 0 = insert, 1 = update, 2 = delete
        # side: 0 = ask, 1 = bid
        ticker = self._get_ticker(reqId)
        if ticker is None:
            return

        removed = ticker.dom.apply(side, operation, position, price, size, marketMaker)
        if operation == DepthOperation.DELETE:
            # A delete tick reports the removed row's price and no size.
            size = 0
            if removed is not None:
                price = removed.price

        tick = MktDepthData(
            self.lastTime, position, marketMaker, operation, side, price, size
        )
        ticker.domTicks.append(tick)
        self.pendingTickers.add(ticker)

    def tickOptionComputation(
        self,
        reqId: ReqId,
        tickType: int,
        tickAttrib: int,
        impliedVol: float | None,
        delta: float | None,
        optPrice: float | None,
        pvDividend: float | None,
        gamma: float | None,
        vega: float | None,
        theta: float | None,
        undPrice: float | None,
    ) -> None:
        comp = OptionComputation(
            tickAttrib,
            impliedVol if impliedVol != -1 else None,
            delta if delta != -2 else None,
            optPrice if optPrice != -1 else None,
            pvDividend if pvDividend != -1 else None,
            gamma if gamma != -2 else None,
            vega if vega != -2 else None,
            theta if theta != -2 else None,
            undPrice if undPrice != -1 else None,
        )
        ticker = self._get_ticker(reqId)
        if ticker:
            # reply from reqMktData
            # https://interactivebrokers.github.io/tws-api/tick_types.html

            if tickType not in GREEKS_TICK_MAP:
                # a tick type IBKR added after this release: skip it
                self._logger.debug(
                    "unmapped tickType %s (%r) for %s",
                    tickType,
                    tickAttrib,
                    ticker.contract,
                )
                return

            setattr(ticker, GREEKS_TICK_MAP[tickType], comp)
            self.pendingTickers.add(ticker)
        elif ReqIdKey(reqId) in self.requests.optionComputations:
            # reply from calculateImpliedVolatility or calculateOptionPrice
            self.requests.optionComputations.finish(ReqIdKey(reqId), comp)
        else:
            # Neither a live mktData ticker nor an in-flight calc request.
            # Most often a stray late tick after :meth:`IB.cancelMktData`;
            # debug-level keeps the cancel race quiet.
            self._logger.debug(f"tickOptionComputation: Unknown reqId: {reqId}")

    def scannerParameters(self, xml: str) -> None:
        self.requests.scannerParams.finish(SingletonKey("scannerParams"), xml)

    def scannerData(
        self,
        reqId: ReqId,
        rank: int,
        contractDetails: ContractDetails,
        distance: str,
        benchmark: str,
        projection: str,
        legsStr: str,
    ) -> None:
        data = ScanData(rank, contractDetails, distance, benchmark, projection, legsStr)
        # Live subscription wins over a one-shot reqScannerDataAsync;
        # both deliver the same dataList shape, so the rest of the
        # handler is shared.
        sub = self.subscriptions.get_sub(reqId)
        dataList: list[ScanData] | None = None
        if isinstance(sub, ScannerSub):
            dataList = sub.dataList
        else:
            req = self.requests.scannerData.get(ReqIdKey(reqId))
            if req is not None:
                dataList = req.container

        if dataList is not None:
            if rank == 0:
                dataList.clear()
            dataList.append(data)

    def scannerDataEnd(self, reqId: ReqId) -> None:
        # Resolve which dataList this end-of-stream applies to.
        # One-shot scanner reqs are tracked in :attr:`requests`; live
        # subscriptions in :attr:`subscriptions`. Only the one-shot path
        # settles a future.
        scans = self.requests.scannerData
        dataList: ScanDataList | None
        req = scans.get(ReqIdKey(reqId))
        if req is not None:
            # the ScanDataList the request answers, which holds its rows
            dataList = None if req.answered is None else req.answered(req.container)
            scans.finishRows(ReqIdKey(reqId))
        else:
            sub = self.subscriptions.get_sub(reqId)
            dataList = sub.dataList if isinstance(sub, ScannerSub) else None

        if dataList is not None:
            self.ib.scannerDataEvent.emit(dataList)
            dataList.updateEvent.emit(dataList)

    def histogramData(self, reqId: ReqId, items: list[HistogramData]) -> None:
        result = [HistogramData(item.price, item.size) for item in items]
        self.requests.histogramData.finish(ReqIdKey(reqId), result)

    def securityDefinitionOptionParameter(
        self,
        reqId: ReqId,
        exchange: str,
        underlyingConId: ConId,
        tradingClass: str,
        multiplier: str,
        expirations: list[str],
        strikes: list[float],
    ) -> None:
        chain = OptionChain(
            exchange, underlyingConId, tradingClass, multiplier, expirations, strikes
        )
        self.requests.secDefOptParams.append(ReqIdKey(reqId), chain)

    def securityDefinitionOptionParameterEnd(self, reqId: ReqId) -> None:
        self.requests.secDefOptParams.finishRows(ReqIdKey(reqId))

    def newsProviders(self, newsProviders: list[NewsProvider]) -> None:
        newsProviders = [NewsProvider(code=p.code, name=p.name) for p in newsProviders]
        self.requests.newsProviders.finish(SingletonKey("newsProviders"), newsProviders)

    def tickNews(
        self,
        reqId: ReqId,
        timeStamp: int,
        providerCode: str,
        articleId: str,
        headline: str,
        extraData: str,
    ) -> None:
        news = NewsTick(
            timeStamp,
            providerCode,
            articleId,
            headline,
            extraData,
            contract=self._snapshotContractForReqId(reqId),
        )
        self.newsTicks.append(news)
        # Per-Ticker bounded ring so a holder of the Ticker reference
        # can read recent news without subscribing to the global event.
        # ``deque(maxlen=_NEWS_MAXLEN)`` evicts the oldest entry on
        # overflow — O(1) append, bounded memory. Reqs that didn't go
        # through ``reqMktData`` (e.g. ``reqNewsBulletins``) won't have
        # a matching Ticker; the global ``newsTicks`` + tickNewsEvent
        # remain the catch-all for those.
        if ticker := self._get_ticker(reqId):
            ticker.news.append(news)
        self.ib.tickNewsEvent.emit(news)

    def newsArticle(self, reqId: ReqId, articleType: int, articleText: str) -> None:
        article = NewsArticle(articleType, articleText)
        self.requests.newsArticle.finish(ReqIdKey(reqId), article)

    def historicalNews(
        self, reqId: ReqId, time: str, providerCode: str, articleId: str, headline: str
    ) -> None:
        try:
            dt = parseIBDatetime(time)
        except ValueError:
            dt = None
        if not isinstance(dt, datetime):
            # Drop a row whose time cannot be parsed. The request still
            # completes with the other rows.
            self._logger.error(
                "historicalNews: unreadable time %r for article %s", time, articleId
            )
            return
        article = HistoricalNews(
            self._normalizeDatetime(dt), providerCode, articleId, headline
        )
        self.requests.historicalNews.append(ReqIdKey(reqId), article)

    def historicalNewsEnd(self, reqId: ReqId, _hasMore: bool) -> None:
        self.requests.historicalNews.finishRows(ReqIdKey(reqId))

    def updateNewsBulletin(
        self, msgId: int, msgType: int, message: str, origExchange: str
    ) -> None:
        bulletin = NewsBulletin(msgId, msgType, message, origExchange)
        self.msgId2NewsBulletin[msgId] = bulletin
        self.ib.newsBulletinEvent.emit(bulletin)

    def receiveFA(self, faDataType: int, faXmlData: str) -> None:
        self.requests.requestFA.finish(
            CompositeKey("requestFA", (faDataType,)), faXmlData
        )

    def replaceFAEnd(self, _reqId: ReqId, _text: str) -> None:
        # No client-side waiter today, so the call is accepted as a no-op
        # rather than raising. If a future feature wants the
        # replace-FA reqId back, hook the registry settle here.
        pass

    def currentTime(self, time: int) -> None:
        dt = datetime.fromtimestamp(time, self.defaultTimezone)
        self.requests.currentTime.finish(SingletonKey("currentTime"), dt)

    def currentTimeInMillis(self, timeInMillis: int) -> None:
        """v3.0 new capability: ms-precision server clock (proto msgId 109).

        Settles the ``"currentTimeInMillis"`` singleton so
        ``IB.reqCurrentTimeInMillisAsync`` resolves with the raw
        millisecond timestamp.
        """
        self.requests.currentTimeInMillis.finish(
            SingletonKey("currentTimeInMillis"), timeInMillis
        )

    def rerouteMktDataReq(self, reqId: ReqId, conId: ConId, exchange: str) -> None:
        if (stream := self._streamFor(reqId, "rerouteMktDataReq")) is not None:
            self.ib.rerouteMktDataReqEvent.emit(stream, conId, exchange)

    def rerouteMktDepthReq(self, reqId: ReqId, conId: ConId, exchange: str) -> None:
        if (stream := self._streamFor(reqId, "rerouteMktDepthReq")) is not None:
            self.ib.rerouteMktDepthReqEvent.emit(stream, conId, exchange)

    def _streamFor(self, reqId: ReqId, callback: str) -> Stream | None:
        """The live stream ``reqId`` names, or None (logged) for a stream
        that already ended."""
        sub = self.subscriptions.get_sub(reqId)
        if sub is None:
            self._logger.warning("%s: no live stream for reqId %s", callback, reqId)
            return None
        return sub.stream()

    def tickEFP(
        self,
        reqId: ReqId,
        tickType: int,
        basisPoints: float,
        formattedBasisPoints: str,
        totalDividends: float,
        holdDays: int,
        futureLastTradeDate: str,
        dividendImpact: float,
        dividendsToLastTradeDate: float,
    ) -> None:
        ticker = self._get_ticker(reqId)
        if not ticker:
            return

        # Create EFP data object with all available information
        # Note: totalDividends parameter is actually the implied future price per IBKR docs
        efpData = EfpData(
            basisPoints=basisPoints,
            formattedBasisPoints=formattedBasisPoints,
            impliedFuture=totalDividends,
            holdDays=holdDays,
            futureLastTradeDate=futureLastTradeDate,
            dividendImpact=dividendImpact,
            dividendsToLastTradeDate=dividendsToLastTradeDate,
        )

        # Store in appropriate field based on tick type (O(1) dict lookup)
        if tickType in EFP_TICK_MAP:
            setattr(ticker, EFP_TICK_MAP[tickType], efpData)
            self.pendingTickers.add(ticker)

    def historicalSchedule(
        self,
        reqId: ReqId,
        startDateTime: str,
        endDateTime: str,
        timeZone: str,
        sessions: list[HistoricalSession],
    ) -> None:
        schedule = HistoricalSchedule(startDateTime, endDateTime, timeZone, sessions)
        self.requests.historicalSchedule.finish(ReqIdKey(reqId), schedule)

    def wshMetaData(self, reqId: ReqId, dataJson: str) -> None:
        self.ib.wshMetaEvent.emit(dataJson)
        self.requests.wshData.finish(ReqIdKey(reqId), dataJson)

    def wshEventData(self, reqId: ReqId, dataJson: str) -> None:
        self.ib.wshEvent.emit(dataJson)
        self.requests.wshData.finish(ReqIdKey(reqId), dataJson)

    def userInfo(self, reqId: ReqId, whiteBrandingId: str) -> None:
        self.requests.userInfo.finish(ReqIdKey(reqId), whiteBrandingId)

    def softDollarTiers(self, reqId: ReqId, tiers: list[SoftDollarTier]) -> None:
        self.requests.softDollarTiers.finish(ReqIdKey(reqId), tiers)

    def familyCodes(self, familyCodes: list[FamilyCode]) -> None:
        self.requests.familyCodes.finish(SingletonKey("familyCodes"), familyCodes)

    def error(
        self,
        reqId: ReqId,
        errorCode: int,
        errorString: str,
        advancedOrderRejectJson: str,
        errorTime: int = 0,
    ) -> None:
        # ``errorTime`` is wall-clock millis since epoch, 0 when the
        # message has none. Default at the tail so callers that don't
        # carry it (older test code, kwarg-form invocations from before
        # v3.0) keep working.
        # https://interactivebrokers.github.io/tws-api/message_codes.html
        # https://ibkrcampus.com/campus/ibkr-api-page/twsapi-doc/#api-error-codes
        # reqId == -1 is the IBKR convention for a system-level error
        # with no associated request or order — short-circuit both
        # registry and trade lookups (skipping the two RequestKey
        # allocations ``find_by_reqid`` would do) for the common case.
        inflightRequest = None
        trade = None
        if reqId != -1:
            # The wire delivers a raw integer reqId; the registry may
            # have the request under either ReqIdKey or WhatIfKey, so
            # resolve via the numeric helper that checks both.
            inflightRequest = self.requests.find_by_reqid(reqId)
            trade = self.trades.get((self.clientId, reqId))
            # Trades are never evicted from ``self.trades``, so a late
            # or replayed error for an already-finished order would
            # otherwise corrupt its status (warning branch sets
            # ValidationError) or set ``advancedError`` (error branch)
            # on a completed trade. Treat done trades as absent here so
            # the rest of the function only acts on live orders.
            if trade and trade.isDone():
                trade = None
        # The stream this error is about, as it is now: an error below may
        # end it, and streamErrorEvent still names it.
        streamSub = self.subscriptions.get_sub(reqId) if reqId != -1 else None
        stream = None if streamSub is None else streamSub.stream()
        isRequest = inflightRequest is not None

        isWarning = errorCode in _WARNING_CODES or 2100 <= errorCode < 2200

        if errorCode in _REFUSED_REQUEST_CODES and (
            isRequest
            or self.requests.owedReqIdKey(reqId) is not None
            or (trade is not None and not _accepted(trade))
        ):
            # IBKR refused a request, or a new order it has not accepted
            isWarning = False

        if streamSub is not None and errorCode in STREAM_ENDING_CODES:
            # IBKR refused the stream, also with 321, a warning for an order
            isWarning = False

        if trade and _refusesOnlyAChange(trade, errorCode):
            isWarning = True
            trade.endHeld = True
            if advancedOrderRejectJson:
                trade.advancedError = advancedOrderRejectJson

        self.tally.counted(errorCode, isWarning)
        msg = f"{'Warning' if isWarning else 'Error'} {errorCode}, reqId {reqId}: {errorString}"

        contract = self.contractForReqId(reqId)
        if contract:
            msg += f", contract: {contract}"

        if isWarning:
            # Record warnings into the trade object, but unlike the _error_ case,
            # DO NOT delete the trade object because the order is STILL LIVE at the broker.
            if trade:
                status = trade.orderStatus.status = OrderStatus.ValidationError
                logEntry = TradeLogEntry(self.lastTime, status, msg, errorCode)
                trade.log.append(logEntry)
                self._logger.warning(f"IBKR API validation warning: {msg}")
                self.ib.orderStatusEvent.emit(trade)
                trade.statusEvent.emit(trade)
            else:
                # else, this is a non-trade-related warning message
                self._logger.info(msg)
        else:
            self._logger.error(msg)
            # Before the API starts, an error is the reason TWS refuses
            # the connection, such as 326 for a client id already in use.
            self.ib.client.startupError(errorCode, errorString)
            # A bust event's request is sent again below, not refused.
            resent = errorCode == 10225 and isinstance(
                self.subscriptions.get_sub(reqId), HistoricalBarsSub
            )
            if isRequest and not resent:
                # the request failed — settle the future via whichever
                # typed key it was actually registered under
                assert inflightRequest is not None  # noqa: S101 - narrows for the type checker
                if self.ib.RaiseRequestErrors:
                    error = RequestError(reqId, errorCode, errorString)
                    self.requests.set_error(inflightRequest.key, error)
                else:
                    self.requests.refuse(inflightRequest.key, errorCode, errorString)
            elif (owed := self.requests.owedReqIdKey(reqId)) is not None:
                # the end of an answer owed to a request already ended:
                # its refusal settles nothing
                self.requests.refuse(owed, errorCode, errorString)
            elif trade:
                # something is wrong with the order, cancel it
                if advancedOrderRejectJson:
                    trade.advancedError = advancedOrderRejectJson

                # A refused cancel leaves the order as it was. Any other error
                # here means a new order is REJECTED or an existing order is
                # server-canceled (DAY orders, margin problems). A refused
                # modification of a live order took the warning branch above.
                if errorCode in _REFUSED_CANCEL_CODES:
                    # The cancel failed. The status stays as it was, which is
                    # the local PendingCancel if TWS has not reported since
                    # the cancel. TWS's next status says where the order
                    # stands.
                    logEntry = TradeLogEntry(
                        self.lastTime, trade.orderStatus.status, msg, errorCode
                    )
                    trade.log.append(logEntry)
                    self.ib.orderStatusEvent.emit(trade)
                    trade.statusEvent.emit(trade)
                elif not trade.isDone():
                    status = trade.orderStatus.status = OrderStatus.Cancelled
                    logEntry = TradeLogEntry(self.lastTime, status, msg, errorCode)
                    trade.log.append(logEntry)
                    self._logger.warning(
                        f"Canceled order [{trade.order.orderId}]: {msg}"
                    )
                    self.ib.orderStatusEvent.emit(trade)
                    trade.statusEvent.emit(trade)
                    trade.cancelledEvent.emit(trade)

        if errorCode == 165:
            # For scan data subscription there are no longer matching results.
            sub = self.subscriptions.get_sub(reqId)
            if isinstance(sub, ScannerSub) and sub.dataList:
                sub.dataList.clear()
                sub.dataList.updateEvent.emit(sub.dataList)
        elif errorCode == 317:
            # Market depth data has been RESET
            ticker = self._get_ticker(reqId)
            if ticker:
                # clear all DOM levels, reporting each as a delete
                bids, asks = ticker.dom.clear()
                ticker.domTicks += [
                    MktDepthData(self.lastTime, 0, "", 2, 0, level.price, 0)
                    for level in asks
                ]
                ticker.domTicks += [
                    MktDepthData(self.lastTime, 0, "", 2, 1, level.price, 0)
                    for level in bids
                ]
                self.pendingTickers.add(ticker)
        elif errorCode == 10225:
            # Bust event: IBKR deactivated the bar subscription.
            # Resubscribe so bars keep flowing.
            sub = self.subscriptions.get_sub(reqId)
            if isinstance(sub, RealTimeBarsSub | HistoricalBarsSub):
                self.resubscribe(sub)
                self._logger.info(
                    "Bust event: reqId %s resubscribed as %s", reqId, sub.reqId
                )

        # A snapshot terminates on EITHER tickSnapshotEnd (success) or a
        # hard error (e.g. 200 / 354 / 10197): IB never sends
        # tickSnapshotEnd after rejecting a snapshot. ``reqMktData(snapshot
        # =True)`` opens no request future and has no ``finally``, so without
        # this its one-shot MktDataSub — and its private Ticker — would stay
        # pinned in the registry for the life of the connection, and is
        # uncancellable (snapshot subs are not in the market-data dedup
        # index). Warnings must NOT close it: 10167 ("displaying delayed
        # data") is a warning that still completes via tickSnapshotEnd. Close
        # is idempotent, so reqTickersAsync re-closing in its ``finally`` is a
        # no-op.
        # Likewise a keepUpToDate historical request refused before its
        # answer: its subscription will never stream, and its caller may
        # never get the bars to cancel it by. (A bust event's subscription
        # moved to its fresh reqId above.) The same holds for an account
        # summary request refused before its summary, such as with 322
        # when the account already has the two IBKR allows: left
        # registered, the next accountSummary() would not ask again.
        # And any stream refused with an error that ends it
        # (STREAM_ENDING_CODES): left registered, it would be deduplicated
        # onto by the next request for the contract, which would then get
        # a Ticker that never updates. Closing keeps the Ticker's data.
        if not isWarning:
            sub = self.subscriptions.get_sub(reqId)
            if sub is not None and (
                (isinstance(sub, MktDataSub) and sub.snapshot)
                or (
                    isinstance(sub, HistoricalBarsSub | AccountSummarySub) and isRequest
                )
                or errorCode in STREAM_ENDING_CODES
            ):
                self.tally.subscriptionsRefused += 1
                sub.close(send_cancel=False)

        # Read before errorEvent: a handler there may cancel the stream.
        ended = streamSub is not None and streamSub.closed
        self.ib.errorEvent.emit(reqId, errorCode, errorString, contract)
        if stream is not None:
            self.ib.streamErrorEvent.emit(stream, errorCode, errorString, ended)

    def resubscribe(self, sub: Subscription) -> None:
        """Resubscribe ``sub`` under a new reqId, after IBKR stopped serving
        it: cancel the old reqId, move the subscription and any request
        awaiting its answer to the new one, clear what IBKR's answer
        replaces, and request. Whatever IBKR still sends for the old reqId,
        such as its reply to the cancel, then answers nothing. The cancel
        comes first, so a request IBKR did still serve ends too."""
        client = self.ib.client
        oldKey = ReqIdKey(sub.reqId)
        sub._send_cancel(client)
        newReqId = client.getReqId()
        self.subscriptions.move(sub, newReqId)
        sub._beforeResubscribe()
        # The cleared bars are refilled under the new reqId.
        self._undated.pop(oldKey, None)
        moved = self.requests.move(oldKey, ReqIdKey(newReqId))
        if moved is None and isinstance(sub, HistoricalBarsSub):
            # The bars were answered: a request nobody awaits collects the
            # refill, and its end announces the bars as an update.
            bars = sub.bars
            refill = self.requests.refills.open(
                ReqIdKey(newReqId), container=bars
            ).future
            refill.add_done_callback(lambda future: self._refilled(bars, future))
        sub._send(client)
        self.tally.subscriptionsResubscribed += 1

    def restoreAfterDataLoss(self, userState: bool) -> None:
        """IBKR lost the session's subscriptions (notice 1101). Resubscribe
        to the account updates and positions the session keeps up, and with
        ``userState`` re-request the market data type and news bulletins the
        user set and resubscribe to every live subscription. Requests that
        were in flight are not re-requested: the client cannot know whether
        IBKR received them."""
        client = self.ib.client
        session = self.subscriptions.session
        session.resubscribeFramework(client)
        if not userState:
            self._logger.info(
                "1101: resubscribed to account updates and positions; "
                "the application's subscriptions stay as IBKR left them "
                "(resubscribeOnDataLoss is off)"
            )
            return
        session.resubscribeUser(client)
        subs = list(self.subscriptions)
        for sub in subs:
            self.resubscribe(sub)
        self._logger.info(
            "1101: resubscribed to account updates, positions and %d subscriptions",
            len(subs),
        )

    def _refilled(
        self, bars: BarDataList, refill: asyncio.Future[list[BarData] | None]
    ) -> None:
        """A resent subscription's refill of answered ``bars`` has ended: announce
        the bars, replaced, as an update (nobody awaits the refill), when
        it was answered; refused (None), cancelled or failed, there is
        nothing to announce."""
        # exception() also retrieves an error nobody else will, so it is not
        # logged as never retrieved
        answered = not refill.cancelled() and refill.exception() is None
        if answered and refill.result() is bars:
            self.ib.barUpdateEvent.emit(bars, True)
            bars.updateEvent.emit(bars, True)

    def tcpDataArrived(self) -> None:
        self.lastTime = datetime.now(self.defaultTimezone)
        self.time = time.time()
        for ticker in self.pendingTickers:
            ticker.ticks = []
            ticker.tickByTicks = []
            ticker.domTicks = []

        # In-place clear avoids allocating a fresh set per TCP packet.
        self.pendingTickers.clear()

    def tcpDataProcessed(self) -> None:
        self.ib.updateEvent.emit()
        if self.pendingTickers:
            for ticker in self.pendingTickers:
                ticker.time = self.lastTime
                ticker.timestamp = self.time
                ticker.updateEvent.emit(ticker)

            self.ib.pendingTickersEvent.emit(self.pendingTickers)

    def verifyMessageAPI(self, apiData: str) -> None:
        """3rd-party API authentication callback (TWS verify dialog)."""

    def verifyCompleted(self, isSuccessful: bool, errorText: str) -> None:
        """3rd-party API authentication completion callback."""

    def displayGroupList(self, reqId: ReqId, groups: str) -> None:
        """TWS display-group sync — initial list."""

    def displayGroupUpdated(self, reqId: ReqId, contractInfo: str) -> None:
        """TWS display-group sync — update notification."""

    def configResponseProtoBuf(self, configResponseProto: ConfigResponse) -> None:
        """Carries nested config sub-messages (LockAndExitConfig,
        ApiConfig, MessageConfig, OrdersConfig). Raw proto delivery —
        no domain dataclass equivalent exists. Settles the matching
        ReqIdKey if the proto carries a reqId so
        ``IB.reqConfigAsync`` resolves end-to-end."""
        if configResponseProto.HasField("reqId"):
            self.requests.config.finish(
                ReqIdKey(configResponseProto.reqId), configResponseProto
            )

    def updateConfigResponseProtoBuf(
        self, updateConfigResponseProto: UpdateConfigResponse
    ) -> None:
        """Carries config-update result + changed-fields list. Raw
        proto delivery — no domain dataclass equivalent exists.
        Settles the matching ReqIdKey if the proto carries a reqId so
        ``IB.updateConfigAsync`` resolves end-to-end."""
        if updateConfigResponseProto.HasField("reqId"):
            self.requests.updateConfig.finish(
                ReqIdKey(updateConfigResponseProto.reqId), updateConfigResponseProto
            )
