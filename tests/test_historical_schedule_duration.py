"""``reqHistoricalSchedule`` duration and pass-through parameters.

The schedule request used to hard-code ``f"{numDays} D"``, which made the
day unit the only span expressible through the adapter. IBKR caps a
historical request at one year and rejects a day count past it, so a
caller who wanted ``'1 Y'`` -- or any of ``'W'`` / ``'M'`` -- had no way
to ask for it short of dropping down to ``IB.client``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from unittest.mock import MagicMock

import pytest

import ib_async as ibi
from ib_async._requests import ReqIdKey
from tests._clock import installClock
from tests._sim import ClientArg

# Positional layout of the outbound ``client.reqHistoricalData`` call.
REQ_ID, CONTRACT, END, DURATION, BAR_SIZE = 0, 1, 2, 3, 4
WHAT_TO_SHOW, USE_RTH, FORMAT_DATE, KEEP_UP_TO_DATE, CHART_OPTIONS = 5, 6, 7, 8, 9


def _wiredIB() -> tuple[ibi.IB[None], MagicMock]:
    ib = ibi.IB()
    client = MagicMock()
    ib.client = client
    client.getReqId.side_effect = iter(range(300, 1000))
    client.isConnected.return_value = True
    return ib, client


def _stock() -> ibi.Stock:
    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 1
    return contract


def _runSchedule(
    ib: ibi.IB[None], client: MagicMock, request: Awaitable[ibi.HistoricalSchedule]
) -> ibi.HistoricalSchedule:
    """Drive the request to the wire, answer it, and return the result."""
    loop = ibi.util.getLoop()
    task = asyncio.ensure_future(request, loop=loop)
    loop.run_until_complete(asyncio.sleep(0))

    reqId = client.reqHistoricalData.call_args[0][REQ_ID]
    ib.wrapper.historicalSchedule(reqId, "20250714", "20250715", "US/Eastern", [])
    return loop.run_until_complete(task)


def _sentArgs(client: MagicMock) -> tuple[ClientArg, ...]:
    return client.reqHistoricalData.call_args[0]


# -- duration -----------------------------------------------------------------


def test_int_numDays_keeps_the_day_shorthand() -> None:
    ib, client = _wiredIB()

    _runSchedule(ib, client, ib.reqHistoricalScheduleAsync(_stock(), 30))

    assert _sentArgs(client)[DURATION] == "30 D"


def test_str_numDays_reaches_the_wire_verbatim() -> None:
    """The whole point: a unit other than days is only reachable through
    the str form, and it must not be rewritten on the way out."""
    ib, client = _wiredIB()

    _runSchedule(ib, client, ib.reqHistoricalScheduleAsync(_stock(), "1 Y"))

    assert _sentArgs(client)[DURATION] == "1 Y"


def test_str_numDays_passes_every_ibkr_unit() -> None:
    for duration in ("60 S", "5 D", "2 W", "6 M", "1 Y"):
        ib, client = _wiredIB()
        _runSchedule(ib, client, ib.reqHistoricalScheduleAsync(_stock(), duration))
        assert _sentArgs(client)[DURATION] == duration


def test_str_numDays_is_not_reformatted_when_it_looks_like_days() -> None:
    """``'400 D'`` is out of IBKR's range, but the caller asked for it
    explicitly -- the adapter forwards rather than second-guesses."""
    ib, client = _wiredIB()

    _runSchedule(ib, client, ib.reqHistoricalScheduleAsync(_stock(), "400 D"))

    assert _sentArgs(client)[DURATION] == "400 D"


# -- unchanged defaults -------------------------------------------------------


def test_defaults_are_unchanged() -> None:
    ib, client = _wiredIB()
    contract = _stock()

    schedule = _runSchedule(ib, client, ib.reqHistoricalScheduleAsync(contract, 7))

    sent = _sentArgs(client)
    assert sent[CONTRACT] is contract
    assert sent[END] == ""
    assert sent[DURATION] == "7 D"
    assert sent[BAR_SIZE] == "1 day"
    assert sent[WHAT_TO_SHOW] == "SCHEDULE"
    assert sent[USE_RTH] is True
    assert sent[FORMAT_DATE] == 1
    assert sent[KEEP_UP_TO_DATE] is False
    assert sent[CHART_OPTIONS] is None
    assert schedule.timeZone == "US/Eastern"


def test_legacy_positional_call_still_works() -> None:
    """``(contract, numDays, endDateTime, useRTH)`` predates the added
    parameters and must keep landing in the same slots."""
    ib, client = _wiredIB()

    _runSchedule(
        ib,
        client,
        ib.reqHistoricalScheduleAsync(_stock(), 3, "20250714 08:00:00", False),
    )

    sent = _sentArgs(client)
    assert sent[DURATION] == "3 D"
    assert sent[END] == "20250714 08:00:00"
    assert sent[USE_RTH] is False


# -- newly exposed pass-throughs ----------------------------------------------


def test_barSizeSetting_formatDate_and_chartOptions_reach_the_wire() -> None:
    ib, client = _wiredIB()
    options = [ibi.TagValue("k", "v")]

    _runSchedule(
        ib,
        client,
        ib.reqHistoricalScheduleAsync(
            _stock(),
            "1 M",
            barSizeSetting="1 hour",
            formatDate=2,
            chartOptions=options,
        ),
    )

    sent = _sentArgs(client)
    assert sent[BAR_SIZE] == "1 hour"
    assert sent[FORMAT_DATE] == 2
    assert sent[CHART_OPTIONS] is options
    assert sent[WHAT_TO_SHOW] == "SCHEDULE"


# -- timeout ------------------------------------------------------------------


def test_unanswered_request_times_out_instead_of_hanging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A duration IBKR drops rather than answers left the await unbounded
    with no reqId in the caller's hands to cancel by."""
    ib, client = _wiredIB()
    loop = ibi.util.getLoop()
    clock = installClock(loop, monkeypatch)

    task = loop.create_task(ib.reqHistoricalScheduleAsync(_stock(), "400 D", timeout=6))
    loop.run_until_complete(asyncio.sleep(0))
    clock.advance(6.1)
    schedule = loop.run_until_complete(task)

    assert schedule == ibi.HistoricalSchedule()
    client.cancelHistoricalData.assert_called_once_with(300)
    assert ib.wrapper.requests.historicalSchedule.get(ReqIdKey(300)) is None


async def test_a_cancelled_historical_request_is_cancelled_with_ibkr() -> None:
    """A caller's own cancellation (or a sync call's RequestTimeout) ends
    the request with IBKR and closes its keepUpToDate subscription."""
    ib, client = _wiredIB()
    for reqId, start in (
        (
            300,
            lambda: ib.reqHistoricalDataAsync(
                _stock(), "", "1 D", "1 hour", "TRADES", True, keepUpToDate=True
            ),
        ),
        (301, lambda: ib.reqHistoricalScheduleAsync(_stock(), 5)),
    ):
        task = asyncio.ensure_future(start())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        client.cancelHistoricalData.assert_called_with(reqId)
        assert ib.wrapper.subscriptions.get_sub(reqId) is None
    assert len(ib.wrapper.requests) == 0
