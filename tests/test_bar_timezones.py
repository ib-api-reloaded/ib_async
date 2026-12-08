from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import ib_async as ibi
from ib_async._pb import RealTimeBarTick_pb2
from ib_async._requests import ReqIdKey
from ib_async._subscriptions import RealTimeBarsSub
from tests._helpers import wireBar


def test_realtime_bars_use_configured_default_timezone() -> None:

    eastern = ZoneInfo("America/New_York")
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=eastern))
    bars = ibi.RealTimeBarList()
    contract = ibi.Stock("ABC", "SMART", "USD", conId=1)
    bars.contract = contract
    ib.wrapper.subscriptions.add(RealTimeBarsSub(reqId=1, contract=contract, bars=bars))

    timestamp = int(datetime(2025, 10, 20, 15, 0, 5, tzinfo=UTC).timestamp())
    proto = RealTimeBarTick_pb2.RealTimeBarTick(reqId=1, time=timestamp, open=1.0)
    ib.client.decoder.processProtoBuf(50, proto.SerializeToString())

    assert bars[-1].time == datetime(2025, 10, 20, 11, 0, 5, tzinfo=eastern)
    assert bars[-1].time.tzinfo is eastern


def test_historical_data_with_explicit_timezone_uses_default_timezone() -> None:
    eastern = ZoneInfo("America/New_York")
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=eastern))
    req = ib.wrapper.requests.historicalData.open(ReqIdKey(1))
    future = req.future

    bar = wireBar("20251020 15:00:00 UTC")
    ib.wrapper.historicalData(1, bar)
    ib.wrapper.historicalDataEnd(1, "", "")

    assert future.result()[-1].date == datetime(2025, 10, 20, 11, 0, 0, tzinfo=eastern)


def test_historical_data_without_timezone_uses_default_timezone() -> None:
    eastern = ZoneInfo("America/New_York")
    ib = ibi.IB(defaults=ibi.IBDefaults(timezone=eastern))
    req = ib.wrapper.requests.historicalData.open(ReqIdKey(1))
    future = req.future

    bar = wireBar("20251020  15:00:00")
    ib.wrapper.historicalData(1, bar)
    ib.wrapper.historicalDataEnd(1, "", "")

    assert future.result()[-1].date == datetime(2025, 10, 20, 15, 0, 0, tzinfo=eastern)
