"""``formatDate=3`` historical bars.

TWS answers ``reqHistoricalData(formatDate=3)`` with ``MMdd HH:MM:SS <tz>``
bar timestamps -- the year never reaches the wire. The response bounds IB
reports for the dataset stay full-width, so they anchor the run. The bars
themselves are dated only once the whole series has arrived, because the
bounds arrive in a separate message after the bars.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import ib_async as ibi
from ib_async._pb import (
    HistoricalData_pb2,
    HistoricalDataBar_pb2,
    HistoricalDataEnd_pb2,
)
from ib_async._requests import ReqIdKey
from ib_async._subscriptions import HistoricalBarsSub
from ib_async.util import (
    EPOCH,
    getLoop,
    isIBShortDatetime,
    parseIBDatetime,
    parseIBShortDatetimes,
)
from ib_async.wrapper import _ShortDated

EASTERN = ZoneInfo("US/Eastern")
HISTORICAL_DATA, HISTORICAL_DATA_END = 17, 108


def _openBarRequest(
    ib: ibi.IB[None], reqId: int = 1
) -> asyncio.Future[list[ibi.BarData]]:
    req = ib.wrapper.requests.historicalData.open(ReqIdKey(reqId))
    return req.future


# -- util layer ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "0714 09:30:00 US/Eastern",
        "1231 23:30:00 Europe/Amsterdam",
    ],
)
def test_short_datetimes_are_recognised(value: str) -> None:
    assert isIBShortDatetime(value)


@pytest.mark.parametrize(
    "value",
    [
        "20250714",
        "1752501600",
        "20250714 09:30:00 US/Eastern",
        "20250714  09:30:00",
        "2025-07-14 09:30:00.0",
    ],
)
def test_full_datetimes_are_not_mistaken_for_short_ones(value: str) -> None:
    assert not isIBShortDatetime(value)


def test_existing_datetime_formats_are_unchanged() -> None:
    assert parseIBDatetime("20250714") == datetime(2025, 7, 14).date()
    assert parseIBDatetime("1752501600") == datetime.fromtimestamp(
        1752501600, ZoneInfo("UTC")
    )
    assert parseIBDatetime("20250714 09:30:00 US/Eastern") == datetime(
        2025, 7, 14, 9, 30, tzinfo=EASTERN
    )
    assert parseIBDatetime("20250714  09:30:00") == datetime(2025, 7, 14, 9, 30)


def test_short_datetime_without_a_year_is_rejected() -> None:
    with pytest.raises(ValueError, match="carries no year"):
        parseIBDatetime("0714 09:30:00 US/Eastern")


def test_short_datetime_accepts_an_explicit_year() -> None:
    assert parseIBDatetime("0714 09:30:00 US/Eastern", year=2025) == datetime(
        2025, 7, 14, 9, 30, tzinfo=EASTERN
    )


def test_short_datetime_run_is_dated_from_the_start_bound() -> None:
    start = datetime(2025, 7, 14, 8, 59, 54, tzinfo=EASTERN)

    assert parseIBShortDatetimes(
        ["0714 09:30:00 US/Eastern", "0714 10:00:00 US/Eastern"], start=start
    ) == [
        datetime(2025, 7, 14, 9, 30, tzinfo=EASTERN),
        datetime(2025, 7, 14, 10, 0, tzinfo=EASTERN),
    ]


def test_short_datetime_run_rolls_the_year_over() -> None:
    start = datetime(2024, 12, 31, 0, 0, tzinfo=EASTERN)

    assert parseIBShortDatetimes(
        ["1231 23:30:00 US/Eastern", "0101 00:30:00 US/Eastern"], start=start
    ) == [
        datetime(2024, 12, 31, 23, 30, tzinfo=EASTERN),
        datetime(2025, 1, 1, 0, 30, tzinfo=EASTERN),
    ]


def test_short_datetime_run_spans_more_than_a_year() -> None:
    """A multi-year span is not ambiguous once the run is walked in order,
    so a long ``durationStr`` must not be rejected."""
    start = datetime(2023, 6, 1, 0, 0, tzinfo=EASTERN)
    values = [
        "0601 10:00:00 US/Eastern",
        "1201 10:00:00 US/Eastern",
        "0601 10:00:00 US/Eastern",
        "1201 10:00:00 US/Eastern",
        "0601 10:00:00 US/Eastern",
    ]

    assert parseIBShortDatetimes(values, start=start) == [
        datetime(2023, 6, 1, 10, 0, tzinfo=EASTERN),
        datetime(2023, 12, 1, 10, 0, tzinfo=EASTERN),
        datetime(2024, 6, 1, 10, 0, tzinfo=EASTERN),
        datetime(2024, 12, 1, 10, 0, tzinfo=EASTERN),
        datetime(2025, 6, 1, 10, 0, tzinfo=EASTERN),
    ]


def test_short_datetime_run_is_dated_backwards_from_the_end_bound() -> None:
    end = datetime(2025, 1, 1, 12, 0, tzinfo=EASTERN)

    assert parseIBShortDatetimes(
        ["1231 23:30:00 US/Eastern", "0101 00:30:00 US/Eastern"], end=end
    ) == [
        datetime(2024, 12, 31, 23, 30, tzinfo=EASTERN),
        datetime(2025, 1, 1, 0, 30, tzinfo=EASTERN),
    ]


def test_short_datetime_leap_day_survives() -> None:
    start = datetime(2024, 2, 28, 0, 0, tzinfo=EASTERN)

    assert parseIBShortDatetimes(
        ["0228 10:00:00 US/Eastern", "0229 10:00:00 US/Eastern"], start=start
    ) == [
        datetime(2024, 2, 28, 10, 0, tzinfo=EASTERN),
        datetime(2024, 2, 29, 10, 0, tzinfo=EASTERN),
    ]


def test_short_datetime_anchor_before_the_first_bar_does_not_shift_a_year() -> None:
    """The start bound can sit a session ahead of the first bar; that must
    not push the run into the following year."""
    start = datetime(2025, 7, 14, 10, 0, tzinfo=EASTERN)

    assert parseIBShortDatetimes(["0714 09:30:00 US/Eastern"], start=start) == [
        datetime(2025, 7, 14, 9, 30, tzinfo=EASTERN)
    ]


def test_no_short_datetimes_yields_nothing() -> None:
    assert parseIBShortDatetimes([]) == []


# -- wrapper layer ------------------------------------------------------------


def test_short_bars_are_dated_at_end_of_dataset() -> None:
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    future = _openBarRequest(ib)

    for date in ("0714 09:30:00 US/Eastern", "0714 10:00:00 US/Eastern"):
        ib.wrapper.historicalData(1, date, ibi.BarData())

    ib.wrapper.historicalDataEnd(
        1, "20250714 08:59:54 US/Eastern", "20250715 08:59:54 US/Eastern"
    )

    assert [bar.date for bar in future.result()] == [
        datetime(2025, 7, 14, 9, 30, tzinfo=EASTERN),
        datetime(2025, 7, 14, 10, 0, tzinfo=EASTERN),
    ]


def test_short_bars_without_response_bounds_fall_back_to_now() -> None:
    """IB always reports bounds, but a dataset must never be lost when it
    doesn't -- the run is anchored on the current time instead."""
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    future = _openBarRequest(ib)

    now = datetime.now(EASTERN)
    ib.wrapper.historicalData(1, now.strftime("%m%d 10:00:00 UTC"), ibi.BarData())
    ib.wrapper.historicalDataEnd(1, "", "")

    (bar,) = future.result()
    assert isinstance(bar.date, datetime)
    assert abs((bar.date - now).days) <= 1


def test_full_bars_still_date_on_arrival() -> None:
    """Only ``formatDate=3`` defers; every other format must keep dating
    each bar as it lands so nothing downstream sees a raw wire string."""
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    _openBarRequest(ib)

    ib.wrapper.historicalData(1, "20250714 09:30:00 US/Eastern", ibi.BarData())

    req = ib.wrapper.requests.historicalData.get(ReqIdKey(1))
    assert req is not None
    assert req.container[0].date == datetime(2025, 7, 14, 9, 30, tzinfo=EASTERN)


def test_short_bar_update_is_dated_against_the_previous_bar() -> None:
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    bars = ibi.BarDataList()
    contract = ibi.Stock("AAPL", "SMART", "USD", conId=265598)
    bars.contract = contract
    ib.wrapper.subscriptions.add(
        HistoricalBarsSub(reqId=1, contract=contract, bars=bars)
    )
    bars.append(ibi.BarData(date=datetime(2024, 12, 31, 23, 30, tzinfo=EASTERN)))

    ib.wrapper.historicalDataUpdate(1, "0101 00:30:00 US/Eastern", ibi.BarData())

    assert bars[-1].date == datetime(2025, 1, 1, 0, 30, tzinfo=EASTERN)


def test_short_bar_update_before_the_dataset_is_dated_is_dropped() -> None:
    """An update that races ``historicalDataEnd`` has nothing to order
    itself against and must be skipped rather than crash the callback."""
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    bars = ibi.BarDataList()
    contract = ibi.Stock("AAPL", "SMART", "USD", conId=265598)
    bars.contract = contract
    ib.wrapper.subscriptions.add(
        HistoricalBarsSub(reqId=1, contract=contract, bars=bars)
    )
    ib.wrapper.requests.historicalData.open(ReqIdKey(1), container=bars)
    ib.wrapper.historicalData(1, "0714 09:30:00 US/Eastern", ibi.BarData())

    ib.wrapper.historicalDataUpdate(1, "0714 10:00:00 US/Eastern", ibi.BarData())

    assert len(bars) == 1


def test_short_bars_hold_a_date_until_the_end_dates_them() -> None:
    """A short bar's date is never its wire string: it keeps the default
    until the end message dates the run."""
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    future = _openBarRequest(ib)
    first, second = ibi.BarData(), ibi.BarData()

    ib.wrapper.historicalData(1, "0714 09:30:00 US/Eastern", first)
    ib.wrapper.historicalData(1, "0714 10:00:00 US/Eastern", second)

    assert first.date == second.date == EPOCH
    assert ib.wrapper._undated[ReqIdKey(1)] == [
        _ShortDated("0714 09:30:00 US/Eastern", first),
        _ShortDated("0714 10:00:00 US/Eastern", second),
    ]

    ib.wrapper.historicalDataEnd(
        1, "20250714 08:59:54 US/Eastern", "20250715 08:59:54 US/Eastern"
    )

    assert future.result() == [first, second]
    assert first.date == datetime(2025, 7, 14, 9, 30, tzinfo=EASTERN)
    assert second.date == datetime(2025, 7, 14, 10, 0, tzinfo=EASTERN)
    assert ib.wrapper._undated == {}


def test_short_bars_of_a_finished_request_are_not_held() -> None:
    """A short bar for no live request is not held for dating."""
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))

    ib.wrapper.historicalData(1, "0714 09:30:00 US/Eastern", ibi.BarData())

    assert ib.wrapper._undated == {}


def test_refused_short_bar_request_drops_its_undated_bars() -> None:
    """A request refused before its end leaves no bars held for dating."""
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    future = _openBarRequest(ib)
    ib.wrapper.historicalData(1, "0714 09:30:00 US/Eastern", ibi.BarData())

    ib.wrapper.error(1, 162, "Historical Market Data Service error message", "")
    getLoop().run_until_complete(asyncio.sleep(0))

    assert future.done()
    assert ib.wrapper._undated == {}


# -- decoder layer ------------------------------------------------------------


def _bar(
    date: str, opening: float, closing: float
) -> HistoricalDataBar_pb2.HistoricalDataBar:
    return HistoricalDataBar_pb2.HistoricalDataBar(
        date=date,
        open=opening,
        high=opening + 1,
        low=closing - 1,
        close=closing,
        volume="5583527",
        WAP="208.961",
        barCount=28611,
    )


def test_short_bars_survive_the_split_end_frame() -> None:
    """The bounds arrive in their own message after the bars, so nothing
    in the bar message can date them."""
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=EASTERN))
    ib.wrapper.clientId = 0
    future = _openBarRequest(ib, reqId=6)

    decoder = ib.client.decoder
    bars = HistoricalData_pb2.HistoricalData(
        reqId=6,
        historicalDataBars=[
            _bar("0714 09:30:00 US/Eastern", 209.93, 207.89),
            _bar("0714 10:00:00 US/Eastern", 207.90, 208.03),
        ],
    )
    decoder.processProtoBuf(HISTORICAL_DATA, bars.SerializeToString())
    end = HistoricalDataEnd_pb2.HistoricalDataEnd(
        reqId=6,
        startDateStr="20250714 08:59:54 US/Eastern",
        endDateStr="20250715 08:59:54 US/Eastern",
    )
    decoder.processProtoBuf(HISTORICAL_DATA_END, end.SerializeToString())

    assert [bar.date for bar in future.result()] == [
        datetime(2025, 7, 14, 9, 30, tzinfo=EASTERN),
        datetime(2025, 7, 14, 10, 0, tzinfo=EASTERN),
    ]
