"""A single-flight request whose send fails is withdrawn, never left open."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

import ib_async as ibi
from ib_async._requests import SingletonKey


def _connectedIB(serverVersion: int) -> ibi.IB:
    ib = ibi.IB()
    ib.client._serverVersion = serverVersion
    ib.client.connState = ib.client.CONNECTED
    ib.client.conn = MagicMock()
    return ib


def test_failed_send_is_withdrawn_and_a_later_call_sends_again() -> None:
    ib = _connectedIB(226)
    reqPositions = MagicMock(side_effect=[ConnectionError("down"), None])
    # setattr: an instance attribute replaces the method on this client only.
    setattr(ib.client, "reqPositions", reqPositions)

    with pytest.raises(ConnectionError):
        ib.reqPositionsAsync()
    assert SingletonKey("positions") not in ib.wrapper.requests

    future = ib.reqPositionsAsync()
    assert isinstance(future, asyncio.Future)
    assert not future.done()
    assert reqPositions.call_count == 2
    assert SingletonKey("positions") in ib.wrapper.requests


def test_concurrent_callers_share_one_send() -> None:
    ib = _connectedIB(226)
    reqPositions = MagicMock()
    setattr(ib.client, "reqPositions", reqPositions)

    first = ib.reqPositionsAsync()
    second = ib.reqPositionsAsync()

    reqPositions.assert_called_once()
    # Each caller has a future of its own; one answer settles both.
    assert first is not second
    assert isinstance(first, asyncio.Future) and isinstance(second, asyncio.Future)
    answer = [ibi.Position("DU1", ibi.Contract())]
    ib.wrapper.requests.positions.finish(SingletonKey("positions"), answer)
    assert first.result() == second.result() == answer
