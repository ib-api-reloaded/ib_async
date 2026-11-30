"""IB.reqSecDefOptParamsAsync answers None when IBKR refuses the request,
and [] when the answer lists no chains; the two are not the same."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import ib_async as ibi


def _ib() -> ibi.IB:
    ib = ibi.IB()
    ib.client = MagicMock()
    ib.client.isConnected.return_value = True
    ib.client.getReqId.side_effect = iter(range(500, 1000))
    return ib


async def test_a_refused_secdef_ask_answers_none_and_an_empty_answer_stays_empty() -> (
    None
):
    ib = _ib()

    refused = asyncio.ensure_future(ib.reqSecDefOptParamsAsync("X", "", "STK", 1))
    await asyncio.sleep(0)
    ib.wrapper.error(500, 322, "Error processing request", "")
    assert await refused is None

    empty = asyncio.ensure_future(ib.reqSecDefOptParamsAsync("X", "", "STK", 1))
    await asyncio.sleep(0)
    ib.wrapper.securityDefinitionOptionParameterEnd(501)
    assert await empty == []
