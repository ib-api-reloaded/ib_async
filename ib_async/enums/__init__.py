"""Enums for the fixed value sets IBKR documents for request and order
parameters, such as an order's action or a tick-by-tick request's type.

A member is its value, a ``str`` or an ``int``, and is sent as it. A
parameter that takes a set is annotated with its enum or the plain type,
so both spellings are accepted and a plain value still reaches IBKR,
which has the final word::

    ib.reqMarketDataType(MarketDataType.DELAYED)
    ib.reqMarketDataType(3)
    LimitOrder(Action.BUY, 100, 50.0, tif=TimeInForce.GTC)
    LimitOrder("BUY", 100, 50.0, tif="GTC")

A type checker catches a misspelled member (``Action.BYU``). The enums
are generated from ``catalog.py``; see there to add one.
"""

from __future__ import annotations

from .generated import *  # noqa: F403  (the enums)
from .generated import __all__ as _generated

__all__ = [*_generated]
