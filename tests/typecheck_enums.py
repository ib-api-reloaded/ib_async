"""Static pins for the value-set enums' parameters.

``make typecheck`` runs mypy on this file; nothing here runs. It pins that
a parameter typed with a value-set enum takes a member, an inline value,
and a plain ``str`` or ``int`` held in a variable or a parameter, so the
enums add names without refusing a value that worked before.
"""

from __future__ import annotations

import ib_async as ibi
from ib_async.enums import (
    Action,
    ExerciseAction,
    FaDataType,
    MarketDataType,
    OcaType,
    Right,
    SecType,
    ServerLogLevel,
    TickByTickType,
)

STOCK = ibi.Stock("AAPL", "SMART", "USD")


def members(ib: ibi.IB) -> None:
    ibi.LimitOrder(Action.BUY, 100, 50)
    ib.bracketOrder(Action.SELL, 100, 50, 55, 45)
    ib.reqMarketDataType(MarketDataType.DELAYED)
    ib.reqTickByTickData(STOCK, TickByTickType.BID_ASK)
    ib.cancelTickByTickData(STOCK, TickByTickType.BID_ASK)
    ib.reqSecDefOptParams("SPY", "", SecType.STK, 756733)
    ib.exerciseOptions(STOCK, ExerciseAction.LAPSE, 1, "DU1", 0)
    ib.requestFA(FaDataType.ALIASES)
    ib.setServerLogLevel(ServerLogLevel.DETAIL)
    ibi.IB.oneCancelsAll([], "group", OcaType.CANCEL_WITH_BLOCK)
    ibi.Option("SPY", "20261218", 600, Right.PUT, "SMART")


def plainValues(ib: ibi.IB, action: str, tickType: str, level: int) -> None:
    side = "BUY" if action else "SELL"
    ibi.LimitOrder(side, 100, 50)
    ibi.LimitOrder(action, 100, 50)
    ib.reqMarketDataType(3)
    ib.reqTickByTickData(STOCK, tickType)
    ib.setServerLogLevel(level)
    right = "C"
    ibi.Option("SPY", "20261218", 600, right, "SMART")
