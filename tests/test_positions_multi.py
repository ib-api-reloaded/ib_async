"""IB.reqPositionsMulti: the positions of an account and/or model, once."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from unittest.mock import MagicMock

import pytest

import ib_async as ibi
from ib_async import Position, Stock


def _ib() -> tuple[ibi.IB[None], MagicMock]:
    """An IB on a mock client, and the mock to check its calls."""
    ib = ibi.IB()
    client = MagicMock()
    ib.client = client
    client.getReqId.return_value = 7
    client.isConnected.return_value = True
    return ib, client


def _stock(symbol: str, conId: int) -> Stock:
    s = Stock(symbol, "SMART", "USD")
    s.conId = conId
    return s


async def test_returns_the_rows_with_their_model_then_cancels() -> None:
    ib, client = _ib()
    request = asyncio.ensure_future(ib.reqPositionsMultiAsync("DU1", "Growth"))
    await asyncio.sleep(0)
    client.reqPositionsMulti.assert_called_once_with(7, "DU1", "Growth")

    ib.wrapper.positionMulti(
        7, "DU1", "Growth", _stock("SPY", 1), Decimal(10), Decimal("450.5")
    )
    ib.wrapper.positionMulti(7, "DU1", "Growth", _stock("QQQ", 2), Decimal(0), None)
    ib.wrapper.positionMultiEnd(7)

    rows = await request
    assert rows == [
        Position("DU1", _stock("SPY", 1), Decimal(10), Decimal("450.5"), "Growth")
    ]
    client.cancelPositionsMulti.assert_called_once_with(7)


async def test_model_rows_leave_the_account_positions_alone() -> None:
    """A model's share of a position is not the account's position."""
    ib, _ = _ib()
    ib.wrapper.position("DU1", _stock("SPY", 1), Decimal(100), Decimal(440))
    request = asyncio.ensure_future(ib.reqPositionsMultiAsync("DU1", "Growth"))
    await asyncio.sleep(0)
    ib.wrapper.positionMulti(
        7, "DU1", "Growth", _stock("SPY", 1), Decimal(10), Decimal("450.5")
    )
    ib.wrapper.positionMultiEnd(7)
    await request
    [position] = ib.positions()
    assert position.position == Decimal(100)


async def test_a_disconnect_surfaces_as_itself() -> None:
    """The cancel is not sent once the connection is gone, so it cannot
    replace the disconnect with its own error."""
    ib, client = _ib()
    request = asyncio.ensure_future(ib.reqPositionsMultiAsync("DU1", "Growth"))
    await asyncio.sleep(0)
    client.isConnected.return_value = False
    client.cancelPositionsMulti.side_effect = ConnectionError("Not connected")
    ib.wrapper.requests.fail_all(ConnectionError("Socket disconnect"))
    with pytest.raises(ConnectionError, match="Socket disconnect"):
        await request
    client.cancelPositionsMulti.assert_not_called()
