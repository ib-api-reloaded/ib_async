"""The ids IBKR's API passes around, named.

Each is the plain type it names, so annotations say which id a value
holds at no cost: ``reqMktData`` returns a Ticker whose stream has a
``ReqId``, and ``Order.orderId`` is an ``OrderId``. They are aliases, not
distinct types, because IBKR hands out request ids and order ids from one
number space: an error's ``reqId`` may be an order id.
"""

from __future__ import annotations

from typing import TypeAlias

#: A request or stream id (``reqId``, ``tickerId``).
ReqId: TypeAlias = int
#: An API order id (``orderId``, ``parentId``), unique per client id.
OrderId: TypeAlias = int
#: IBKR's permanent id for an order, unique across clients and sessions.
PermId: TypeAlias = int
#: A contract id (``conId``).
ConId: TypeAlias = int
#: An API client id.
ClientId: TypeAlias = int
#: An execution id (``execId``).
ExecId: TypeAlias = str

__all__ = ["ClientId", "ConId", "ExecId", "OrderId", "PermId", "ReqId"]
