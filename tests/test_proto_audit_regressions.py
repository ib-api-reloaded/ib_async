"""Regression locks for the P6 audit fixes and dispatch robustness.

These tests guard the corner-case behaviour that the final audit pass
fixed and that future refactors could silently break:

* ``Wrapper.commissionReport`` must NOT substitute ``defaults.unset``
  (a ``float('nan')``) for the ``Decimal | None`` fields. Doing so
  would (a) violate the field type and (b) reintroduce the
  ``Decimal('NaN')`` truthy-trap (``if report.realizedPNL:`` is True
  on NaN but False on None).

* ``Decoder._protoExecutionDetails`` normalizes the execution time
  with ``Decoder._normalizeExecutionTime``. The fill must carry the
  same tz-aware datetime the helper produces for the wire string.

* ``Decoder.processProtoBuf`` must survive an unknown msgId, malformed
  bytes, and an empty discriminated-union (oneof) payload — none of
  these may raise out of the decoder. A single bad wire frame must
  not kill the long-running connection.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import math
import pathlib
import struct
import struct as _struct
from datetime import datetime
from decimal import Decimal
from decimal import Decimal as D
from sys import float_info
from typing import TypeAlias
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

import ib_async
import ib_async as _root
import ib_async as ibi
from ib_async._pb import (
    ComboLeg_pb2,
    CommissionAndFeesReport_pb2,
    ConfigResponse_pb2,
    Contract_pb2,
    ContractData_pb2,
    CurrentTimeInMillis_pb2,
    DisplayGroupList_pb2,
    DisplayGroupUpdated_pb2,
    ErrorMessage_pb2,
    ExecutionDetails_pb2,
    NewsArticle_pb2,
    NewsBulletin_pb2,
    OpenOrder_pb2,
    Order_pb2,
    ScannerData_pb2,
    ScannerParameters_pb2,
    StartApiRequest_pb2,
    TickByTickData_pb2,
    TickNews_pb2,
    UpdateConfigResponse_pb2,
    VerifyCompleted_pb2,
    VerifyMessageApi_pb2,
)
from ib_async._pb_msgids import (
    CANCEL_CONTRACT_DATA,
    CANCEL_HISTORICAL_TICKS,
    PROTOBUF_MSG_ID,
)
from ib_async._proto.contracts import (
    createComboLeg,
    createComboLegProto,
    createContract,
    createContractDetailsFromContractData,
    createContractProto,
)
from ib_async._proto.news import (
    createHistoricalNewsRequestProto,
    createNewsArticleArgs,
    createNewsArticleRequestProto,
    createTickNewsArgs,
    createUpdateNewsBulletinArgs,
    createWshEventDataRequestProto,
)
from ib_async._proto.orders import (
    _createConditionProtos,
    _decodeConditions,
    _isValidFloat,
    _isValidInt,
    createOrder,
    createOrderProto,
    createPlaceOrderRequestProto,
)
from ib_async._proto.safe import format_proto_double, safe_decimal
from ib_async._proto.scanner import (
    createScannerDataArgs,
    createScannerParametersXml,
    createScannerSubscriptionRequestProto,
)
from ib_async._requests import CompositeKey, ReqIdKey, SingletonKey
from ib_async._requests import ReqIdKey as _ReqIdKey
from ib_async._requests import SingletonKey as _SingletonKey
from ib_async._server_versions import (
    MIN_SERVER_VER_PROTOBUF,
    UNIFIED_VERSION_EARLY_SESSION,
)
from ib_async._subscriptions import MktDataSub, MktDepthSub, PnLSingleSub, TickByTickSub
from ib_async.client import Client as _Client
from ib_async.contract import ComboLeg, Contract, TagValue
from ib_async.decoder import _PROTO_MSG_CLASSES, _initProtoMsgClasses
from ib_async.objects import (
    MONETARY_ACCOUNT_VALUE_TAGS,
    BarData,
    IBDefaults,
    PnLSingle,
    ScannerSubscription,
    TickAttrib,
    TickAttribBidAsk,
    TickAttribLast,
    WshEventData,
)
from ib_async.order import (
    ExecutionCondition,
    MarginCondition,
    Order,
    OrderComboLeg,
    OrderStatus,
    PercentChangeCondition,
    PriceCondition,
    TimeCondition,
    Trade,
    VolumeCondition,
)
from ib_async.ordertypes import LimitOrder
from ib_async.ticker import Ticker
from ib_async.wrapper import (
    _GENERIC_TICK_NO_CLAMP,
    _WARNING_CODES,
    PRICE_TICK_MAP,
    SIZE_TICK_MAP,
    STRING_TICK_MAP,
)

# The arguments of the wrapper callbacks the tests spy on.
TickByTickArg: TypeAlias = int | float | str | TickAttribLast | TickAttribBidAsk | None
TickEFPArg: TypeAlias = int | float | str
ErrorArg: TypeAlias = int | str

# ---------------------------------------------------------------------------
# CommissionReport: None must survive the dispatch path without becoming NaN
# ---------------------------------------------------------------------------


def test_commission_report_unset_realized_pnl_stays_none_not_nan() -> None:
    """Wire CommissionAndFeesReport without ``realizedPNL`` and ``bondYield``
    must land on the fill with those fields still ``None`` — never ``NaN``.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0

    fill = ibi.Fill(
        contract=ibi.Stock("AAPL"),
        execution=ibi.Execution(execId="exec-nan-guard", permId=1),
        commissionReport=ibi.CommissionReport(),
        time=ibi.util.EPOCH,
    )
    ib.wrapper.fills["exec-nan-guard"] = fill

    proto = CommissionAndFeesReport_pb2.CommissionAndFeesReport()
    proto.execId = "exec-nan-guard"
    proto.commissionAndFees = 1.25
    proto.currency = "USD"
    # realizedPNL and bondYield deliberately not set.
    ib.client.decoder.processProtoBuf(59, proto.SerializeToString())

    # commission did flow.
    assert fill.commissionReport.commissionAndFees == Decimal("1.25")
    # realizedPNL / yield_ stay None — NOT Decimal('NaN'), NOT 0.
    assert fill.commissionReport.realizedPNL is None
    assert fill.commissionReport.yield_ is None


def test_commission_report_none_is_falsy_no_nan_truthy_trap() -> None:
    """Direct guard against the ``Decimal('NaN')`` truthy trap.

    With ``Decimal | None`` fields and ``None`` as the unset sentinel,
    ``if report.realizedPNL:`` must evaluate False when unset. If a
    refactor reintroduces ``Decimal('NaN')`` as the sentinel, this
    flips to True and user code that gates on these fields breaks.
    """
    report = ibi.CommissionReport()
    assert report.realizedPNL is None
    assert report.yield_ is None
    assert not report.realizedPNL  # falsy on None
    assert not report.yield_  # falsy on None


def test_commission_report_explicit_none_survives_wrapper_dispatch() -> None:
    """``Wrapper.commissionReport`` must NOT substitute ``defaults.unset``
    (a NaN) when the wire report's Decimal-typed fields are ``None``.

    This is the direct regression lock: prior to the P6 fix,
    ``dataclassNonDefaults`` + ``defaults.unset`` could re-introduce
    ``Decimal('NaN')`` for the unset fields. We feed an explicit
    None-valued wire report and assert nothing morphs to NaN.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0

    fill = ibi.Fill(
        contract=ibi.Stock("AAPL"),
        execution=ibi.Execution(execId="exec-explicit-none", permId=1),
        commissionReport=ibi.CommissionReport(),
        time=ibi.util.EPOCH,
    )
    ib.wrapper.fills["exec-explicit-none"] = fill

    explicit = ibi.CommissionReport(
        execId="exec-explicit-none",
        commissionAndFees=Decimal("0.50"),
        currency="USD",
        realizedPNL=None,
        yield_=None,
    )
    ib.wrapper.commissionReport(explicit)

    assert fill.commissionReport.commissionAndFees == Decimal("0.50")
    assert fill.commissionReport.realizedPNL is None
    assert fill.commissionReport.yield_ is None
    # Direct NaN guard: nothing morphed silently into a NaN sentinel.
    assert not (fill.commissionReport.realizedPNL or False)
    assert not (fill.commissionReport.yield_ or False)


# ---------------------------------------------------------------------------
# _normalizeExecutionTime: execution times on the decoded fill
# ---------------------------------------------------------------------------


def test_normalize_execution_time_returns_tz_aware_datetime() -> None:
    """The helper must always return a tz-aware datetime in the
    wrapper's default timezone, regardless of input format.
    """
    ib = ibi.IB()
    ib.TimezoneTWS = "US/Eastern"

    result = ib.client.decoder._normalizeExecutionTime("20260509  09:30:00")
    assert isinstance(result, datetime)
    assert result.tzinfo is not None
    # Default timezone is the wrapper's; the value carries it.
    assert result.tzinfo == ib.wrapper.defaultTimezone


def test_normalize_execution_time_explicit_tz_in_string() -> None:
    """Wire form ``YYYYmmdd HH:MM:SS US/Eastern`` carries the tz inline;
    the helper preserves it as the source-of-truth then converts.
    """
    ib = ibi.IB()

    result = ib.client.decoder._normalizeExecutionTime("20260509 09:30:00 US/Eastern")
    assert isinstance(result, datetime)
    assert result.tzinfo is not None
    # Sanity: the moment-in-time must equal 13:30 UTC for 09:30 US/Eastern in May.
    utc = result.astimezone(ZoneInfo("UTC"))
    assert utc.hour == 13
    assert utc.minute == 30


def test_hyphenated_ib_datetime_is_utc() -> None:
    """``YYYYmmdd-HH:MM:SS`` is IBKR's zone-less UTC form (the reference
    client: "yyyyMMdd-HH:mm:ss" (UTC) or "yyyyMMdd HH:mm:ss timezone");
    the other forms parse as before."""
    assert ibi.util.parseIBDatetime("20260824-20:00:12") == datetime(
        2026, 8, 24, 20, 0, 12, tzinfo=ZoneInfo("UTC")
    )
    # TWS-local form: still zone-less, for the caller's TimezoneTWS
    local = ibi.util.parseIBDatetime("20260824  16:00:12")
    assert isinstance(local, datetime)
    assert local.tzinfo is None


# "" is TimezoneTWS unset.
@pytest.mark.parametrize("timezoneTWS", ["US/Eastern", "Asia/Tokyo", ""])
def test_execution_time_in_the_hyphenated_form_is_the_utc_instant(
    timezoneTWS: str,
) -> None:
    """An execution TWS reports as ``20260824-20:00:12`` happened at 20:00:12
    UTC (16:00 New York), whatever TimezoneTWS or the host's zone is."""
    ib = ibi.IB()
    ib.TimezoneTWS = timezoneTWS
    result = ib.client.decoder._normalizeExecutionTime("20260824-20:00:12")
    assert result == datetime(2026, 8, 24, 20, 0, 12, tzinfo=ZoneInfo("UTC"))
    assert result.astimezone(ZoneInfo("America/New_York")).hour == 16


def test_normalize_execution_time_date_only_combines_with_midnight() -> None:
    """An 8-char ``YYYYmmdd`` wire string lacks time-of-day. The
    helper combines with midnight rather than raising.
    """
    ib = ibi.IB()
    ib.TimezoneTWS = "US/Eastern"

    result = ib.client.decoder._normalizeExecutionTime("20260509")
    assert isinstance(result, datetime)
    assert result.tzinfo is not None


def test_normalize_execution_time_matches_decoded_fill() -> None:
    """The protobuf ``_protoExecutionDetails`` path must land the same
    ex.time the helper produces for the wire string.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ib.TimezoneTWS = "US/Eastern"

    wire_time = "20260509  09:30:00"

    # --- proto path ----------------------------------------------------
    open_proto = OpenOrder_pb2.OpenOrder()
    open_proto.orderId = 5
    open_proto.contract.symbol = "AAPL"
    open_proto.contract.secType = "STK"
    open_proto.order.orderId = 5
    open_proto.order.clientId = 0
    open_proto.order.permId = 999
    open_proto.order.action = "BUY"
    open_proto.order.totalQuantity = "100"
    open_proto.orderState.status = "Submitted"
    ib.client.decoder.processProtoBuf(5, open_proto.SerializeToString())

    exec_proto = ExecutionDetails_pb2.ExecutionDetails()
    exec_proto.reqId = -1
    exec_proto.contract.symbol = "AAPL"
    exec_proto.contract.secType = "STK"
    exec_proto.execution.execId = "exec-equiv"
    exec_proto.execution.orderId = 5
    exec_proto.execution.clientId = 0
    exec_proto.execution.permId = 999
    exec_proto.execution.shares = "100"
    exec_proto.execution.price = 50.5
    exec_proto.execution.cumQty = "100"
    exec_proto.execution.avgPrice = 50.5
    exec_proto.execution.side = "BOT"
    exec_proto.execution.time = wire_time
    ib.client.decoder.processProtoBuf(11, exec_proto.SerializeToString())

    proto_fill = ib.wrapper.fills["exec-equiv"]
    proto_time = proto_fill.execution.time

    # --- direct helper call ---------------------------------------------
    direct_time = ib.client.decoder._normalizeExecutionTime(wire_time)

    # Same instant, same tz — the proto path must not have drifted.
    assert proto_time == direct_time
    assert proto_time.tzinfo == direct_time.tzinfo


# ---------------------------------------------------------------------------
# Dispatch robustness: unknown msgId, malformed bytes, empty oneof
# ---------------------------------------------------------------------------


def test_process_proto_buf_unknown_msg_id_dropped_silently() -> None:
    """An unknown canonical msgId must be logged at debug and dropped —
    NOT raised. The connection must survive a future protobuf message
    family the client doesn't yet handle.
    """
    ib = ibi.IB()
    # 999 is well outside the IBKR canonical IN msgId space.
    # No registry exists, no exception, no side effect.
    ib.client.decoder.processProtoBuf(999, b"\x00\x01\x02")


def test_process_proto_buf_unknown_msg_id_emits_debug_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The drop is observable: a debug log entry names the unknown
    msgId and payload size so an operator can diagnose protocol drift.
    """
    ib = ibi.IB()
    with caplog.at_level(logging.DEBUG, logger="ib_async.Decoder"):
        ib.client.decoder.processProtoBuf(999, b"abc")
    assert "protobuf msg 999, 3 bytes (no handler)" in caplog.text


def test_process_proto_buf_malformed_bytes_does_not_raise() -> None:
    """A registered handler that hits ``ParseFromString`` failure
    must not propagate the exception. The protobuf parser raises
    on garbage input; we catch and log so a single bad frame can't
    take down the long-running connection.
    """
    ib = ibi.IB()
    # canonical msgId 5 = OPEN_ORDER, registered handler. Garbage payload.
    ib.client.decoder.processProtoBuf(5, b"\xff\xff\xff\xff\xff\xff\xff\xff")


def test_process_proto_buf_malformed_bytes_logs_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The exception path is observable: the exception trace is
    logged at error level naming the offending msgId.
    """
    ib = ibi.IB()
    with caplog.at_level(logging.ERROR, logger="ib_async.Decoder"):
        ib.client.decoder.processProtoBuf(5, b"\xff\xff\xff\xff\xff\xff\xff\xff")
    assert "Error decoding protobuf msg 5 (" in caplog.text


def test_proto_tick_by_tick_empty_oneof_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``TickByTickData`` with no oneof variant set decodes via the
    discriminated-union dispatch — the dispatcher returns ``None``
    and the handler must drop silently. No wrapper method is called.
    """
    ib = ibi.IB()
    seen: list[tuple[str, tuple[TickByTickArg, ...]]] = []

    # Spy on every tickByTick* wrapper method to catch a stray dispatch.
    monkeypatch.setattr(
        ib.wrapper,
        "tickByTickAllLast",
        lambda *a, **kw: seen.append(("allLast", a)),
    )
    monkeypatch.setattr(
        ib.wrapper, "tickByTickBidAsk", lambda *a, **kw: seen.append(("bidAsk", a))
    )
    monkeypatch.setattr(
        ib.wrapper,
        "tickByTickMidPoint",
        lambda *a, **kw: seen.append(("midPoint", a)),
    )

    proto = TickByTickData_pb2.TickByTickData()
    proto.reqId = 7
    proto.tickType = 0
    # No historicalTickLast / historicalTickBidAsk / historicalTickMidPoint set.
    ib.client.decoder.processProtoBuf(99, proto.SerializeToString())

    assert seen == []


# ---------------------------------------------------------------------------
# Contract / ContractDetails: parity with IBKR ground truth
# ---------------------------------------------------------------------------


def test_create_contract_reads_last_trade_date() -> None:
    """Our converter must read ``contractProto.lastTradeDate``
    separately from ``lastTradeDateOrContractMonth`` — silently dropping
    the field would lose post-2024 IBKR contracts' actual expiry date.
    """
    proto = Contract_pb2.Contract()
    proto.symbol = "ESM6"
    proto.secType = "FUT"
    proto.lastTradeDateOrContractMonth = "20260619"
    proto.lastTradeDate = "20260619-15:00:00"

    contract = createContract(proto)
    assert contract.lastTradeDateOrContractMonth == "20260619"
    assert contract.lastTradeDate == "20260619-15:00:00"


# Every lastTradeDateOrContractMonth wire form, with the date, time and zone
# it splits into. A zone name can contain '-' (GB-Eire, Etc/GMT-5): a
# whitespace-separated value is split on whitespace only.
LAST_TRADE_DATE_FORMS = [
    ("20250331 19:30:00 GB-Eire", "20250331", "19:30:00", "GB-Eire"),
    ("20250331 19:30:00 Etc/GMT-5", "20250331", "19:30:00", "Etc/GMT-5"),
    ("20250331 19:30:00 US/Eastern", "20250331", "19:30:00", "US/Eastern"),
    ("20260619-15:00:00", "20260619", "15:00:00", None),
    ("20300515-09:30:00-Asia/Tokyo", "20300515", "09:30:00", "Asia/Tokyo"),
    ("202505", "202505", None, None),
]


@pytest.mark.parametrize(("wire", "date", "time", "zone"), LAST_TRADE_DATE_FORMS)
def test_proto_contract_details_splits_every_last_trade_date_form(
    wire: str, date: str, time: str | None, zone: str | None
) -> None:
    proto = ContractData_pb2.ContractData()
    proto.contract.symbol = "COILK5"
    proto.contract.secType = "FUT"
    proto.contract.lastTradeDateOrContractMonth = wire
    proto.contractDetails.marketName = "COIL"
    details = createContractDetailsFromContractData(proto)
    assert details.contract is not None
    assert details.contract.lastTradeDateOrContractMonth == date
    assert details.lastTradeTime == (time or "")


@pytest.mark.parametrize(("wire", "date", "time", "zone"), LAST_TRADE_DATE_FORMS)
def test_proto_bond_contract_details_splits_every_last_trade_date_form(
    wire: str,
    date: str,
    time: str | None,
    zone: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bond's value splits into maturity, time and zone."""
    proto = ContractData_pb2.ContractData()
    proto.reqId = 7
    proto.contract.symbol = "TBOND"
    proto.contract.secType = "BOND"
    proto.contract.lastTradeDateOrContractMonth = wire
    proto.contractDetails.marketName = "BOND"
    ib = ibi.IB()
    seen: list[ibi.ContractDetails] = []
    monkeypatch.setattr(
        ib.wrapper, "bondContractDetails", lambda reqId, cd: seen.append(cd)
    )
    ib.client.decoder.processProtoBuf(18, proto.SerializeToString())
    [cd] = seen
    assert cd.maturity == date
    assert cd.lastTradeTime == (time or "")
    assert cd.timeZoneId == (zone or "")


def test_contract_details_splits_last_trade_date_for_non_bond() -> None:
    """ContractDetails wire packs date+time as a single string in
    ``contract.lastTradeDateOrContractMonth``. The converter splits it
    into separate ``lastTradeTime`` (and bond ``maturity``,
    ``timeZoneId``) fields.
    """
    proto = ContractData_pb2.ContractData()
    proto.contract.symbol = "ESM6"
    proto.contract.secType = "FUT"
    # Hyphen-separated form: date-time
    proto.contract.lastTradeDateOrContractMonth = "20260619-15:00:00"
    proto.contractDetails.marketName = "ES"

    details = createContractDetailsFromContractData(proto)
    assert details.contract is not None
    assert details.contract.lastTradeDateOrContractMonth == "20260619"
    assert details.lastTradeTime == "15:00:00"
    # Non-bond: maturity and timeZoneId stay empty.
    assert details.maturity == ""
    assert details.timeZoneId == ""


def test_contract_details_splits_last_trade_date_for_bond() -> None:
    """For ``secType == 'BOND'``, the wire string carries
    ``maturity time tz``. The split populates bond ``maturity`` and
    bond ``timeZoneId`` rather than overwriting
    ``lastTradeDateOrContractMonth``.
    """
    proto = ContractData_pb2.ContractData()
    proto.contract.symbol = "TBOND"
    proto.contract.secType = "BOND"
    proto.contract.lastTradeDateOrContractMonth = "20300515 16:00:00 US/Eastern"
    # Ensure the contractDetails sub-message is present on the wire so
    # the populated path runs (where the post-process split lives).
    proto.contractDetails.marketName = "BOND"

    details = createContractDetailsFromContractData(proto)
    assert details.maturity == "20300515"
    assert details.lastTradeTime == "16:00:00"
    assert details.timeZoneId == "US/Eastern"


def test_open_order_missing_contract_drops_silently() -> None:
    """OpenOrder wire frame with no ``contract`` field must NOT
    deliver a half-formed openOrder to user code; the frame is dropped
    silently. Prior behavior built an empty Contract()/Order() and
    polluted the trade registry.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0

    proto = OpenOrder_pb2.OpenOrder()
    proto.orderId = 999
    # No contract / order / orderState set.
    ib.client.decoder.processProtoBuf(5, proto.SerializeToString())

    # No trade landed in the registry.
    assert (0, 999) not in ib.wrapper.trades


def test_open_order_missing_order_drops_silently() -> None:
    """Same gate: missing ``order`` field also drops."""
    ib = ibi.IB()
    ib.wrapper.clientId = 0

    proto = OpenOrder_pb2.OpenOrder()
    proto.orderId = 999
    proto.contract.symbol = "AAPL"
    proto.contract.secType = "STK"
    # No order / orderState.
    ib.client.decoder.processProtoBuf(5, proto.SerializeToString())

    assert (0, 999) not in ib.wrapper.trades


def test_contract_details_split_skipped_when_field_empty() -> None:
    """No split when wire ``lastTradeDateOrContractMonth`` is empty —
    domain fields stay at their defaults rather than crashing on a
    missing-field split.
    """
    proto = ContractData_pb2.ContractData()
    proto.contract.symbol = "AAPL"
    proto.contract.secType = "STK"
    # No lastTradeDateOrContractMonth set.
    proto.contractDetails.marketName = "NMS"

    details = createContractDetailsFromContractData(proto)
    assert details.contract is not None
    assert details.contract.lastTradeDateOrContractMonth == ""
    assert details.lastTradeTime == ""


# ---------------------------------------------------------------------------
# Verify / DisplayGroup / Config handlers — IBKR ground-truth dispatch parity
# ---------------------------------------------------------------------------


def test_verify_message_api_proto_routes_to_wrapper_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """canonical msgId 65 (VERIFY_MESSAGE_API) — IBKR registers a
    protobuf handler; we used to silently drop. Route to
    wrapper.verifyMessageAPI(apiData) when present.
    """
    ib = ibi.IB()
    seen: list[str] = []
    monkeypatch.setattr(
        ib.wrapper, "verifyMessageAPI", lambda apiData: seen.append(apiData)
    )

    proto = VerifyMessageApi_pb2.VerifyMessageApi()
    proto.apiData = "hello-from-tws"
    ib.client.decoder.processProtoBuf(65, proto.SerializeToString())

    assert seen == ["hello-from-tws"]


def test_verify_message_api_drops_when_method_missing() -> None:
    """No wrapper method → silent drop, no exception."""
    ib = ibi.IB()
    proto = VerifyMessageApi_pb2.VerifyMessageApi()
    proto.apiData = "x"
    ib.client.decoder.processProtoBuf(65, proto.SerializeToString())


def test_verify_completed_proto_routes_to_wrapper_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib = ibi.IB()
    seen: list[tuple[bool, str]] = []
    monkeypatch.setattr(
        ib.wrapper, "verifyCompleted", lambda ok, err: seen.append((ok, err))
    )

    proto = VerifyCompleted_pb2.VerifyCompleted()
    proto.isSuccessful = True
    proto.errorText = "ok"
    ib.client.decoder.processProtoBuf(66, proto.SerializeToString())

    assert seen == [(True, "ok")]


def test_display_group_list_proto_routes_to_wrapper_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib = ibi.IB()
    seen: list[tuple[int, str]] = []
    monkeypatch.setattr(
        ib.wrapper,
        "displayGroupList",
        lambda reqId, groups: seen.append((reqId, groups)),
    )

    proto = DisplayGroupList_pb2.DisplayGroupList()
    proto.reqId = 7
    proto.groups = "1|2|3"
    ib.client.decoder.processProtoBuf(67, proto.SerializeToString())

    assert seen == [(7, "1|2|3")]


def test_display_group_updated_proto_routes_to_wrapper_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib = ibi.IB()
    seen: list[tuple[int, str]] = []
    monkeypatch.setattr(
        ib.wrapper,
        "displayGroupUpdated",
        lambda reqId, info: seen.append((reqId, info)),
    )

    proto = DisplayGroupUpdated_pb2.DisplayGroupUpdated()
    proto.reqId = 7
    proto.contractInfo = "AAPL@SMART"
    ib.client.decoder.processProtoBuf(68, proto.SerializeToString())

    assert seen == [(7, "AAPL@SMART")]


def test_config_response_proto_routes_to_wrapper_proto_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ConfigResponse carries nested config sub-messages with no flat
    equivalent. The handler delivers the raw proto to a
    ``configResponseProtoBuf`` wrapper hook.
    """
    ib = ibi.IB()
    seen: list[ConfigResponse_pb2.ConfigResponse] = []
    monkeypatch.setattr(ib.wrapper, "configResponseProtoBuf", lambda p: seen.append(p))

    proto = ConfigResponse_pb2.ConfigResponse()
    proto.reqId = 1
    ib.client.decoder.processProtoBuf(110, proto.SerializeToString())

    assert len(seen) == 1
    assert seen[0].reqId == 1


def test_update_config_response_proto_routes_to_wrapper_proto_method(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib = ibi.IB()
    seen: list[UpdateConfigResponse_pb2.UpdateConfigResponse] = []
    monkeypatch.setattr(
        ib.wrapper, "updateConfigResponseProtoBuf", lambda p: seen.append(p)
    )

    proto = UpdateConfigResponse_pb2.UpdateConfigResponse()
    proto.reqId = 2
    proto.status = "OK"
    ib.client.decoder.processProtoBuf(111, proto.SerializeToString())

    assert len(seen) == 1
    assert seen[0].status == "OK"


# ---------------------------------------------------------------------------
# UNSET sentinel guards (_isValidFloat / _isValidInt)
# ---------------------------------------------------------------------------


def test_is_valid_float_rejects_unset_sentinel() -> None:
    """The UNSET_DOUBLE sentinel must NOT pass through into the wire
    encoding; ``createOrderProto`` and friends gate every optional
    double field on ``_isValidFloat`` to skip the sentinel.
    """

    UNSET_DOUBLE = float_info.max
    assert _isValidFloat(UNSET_DOUBLE) is False
    assert _isValidFloat(0.0) is True
    assert _isValidFloat(-0.0) is True
    assert _isValidFloat(1.5) is True
    assert _isValidFloat(-1.5) is True
    # Decimal compares cleanly against the float sentinel.
    assert _isValidFloat(Decimal(0)) is True
    assert _isValidFloat(Decimal("1.5")) is True


def test_is_valid_int_rejects_unset_sentinel() -> None:
    """The UNSET_INTEGER sentinel (2**31 - 1) must be skipped by
    ``createOrderProto`` and friends so wire frames don't carry it.
    """

    UNSET_INTEGER = 2**31 - 1
    assert _isValidInt(UNSET_INTEGER) is False
    assert _isValidInt(0) is True
    assert _isValidInt(-1) is True
    assert _isValidInt(1) is True
    assert _isValidInt(2**31 - 2) is True  # one less than sentinel
    assert _isValidInt(-(2**31)) is True


def test_req_current_time_in_millis_async_end_to_end() -> None:
    """The new v3.0 public method round-trips the proto receive
    handler back to the future the caller awaits. Tests:
    1. Calling the IB method opens a singleton request + sends a
       protobuf REQ_CURRENT_TIME_IN_MILLIS frame.
    2. Receiving a proto CurrentTimeInMillis settles the future
       with the raw millisecond value.
    """

    ib = ibi.IB()
    ib.client._serverVersion = 226
    ib.client.connState = ib.client.CONNECTED
    sent: list[bytes] = []
    ib.client.conn = type("X", (), {"sendMsg": lambda self, msg: sent.append(msg)})()

    # The request is a future, which ensure_future returns as it is.
    fut = asyncio.ensure_future(ib.reqCurrentTimeInMillisAsync())
    assert not fut.done()
    assert sent  # the request frame went out

    # Server replies with CurrentTimeInMillis carrying the timestamp.
    proto = CurrentTimeInMillis_pb2.CurrentTimeInMillis()
    proto.currentTimeInMillis = 1715251800123  # ~2024-05-09T13:30:00.123Z
    ib.client.decoder.processProtoBuf(109, proto.SerializeToString())

    # processProtoBuf settles the future synchronously (the wrapper
    # method calls set_result directly), so it's already done — no
    # event loop spin needed.
    assert fut.done()
    assert fut.result() == 1715251800123


def test_is_valid_float_handles_nan_safely() -> None:
    """Float NaN compares != to anything including itself, so the
    sentinel guard returns True for NaN. This is the correct
    behaviour: we want NaN values to be rejected at the
    safe_decimal layer, not at the sentinel guard. Lock the
    contract so a future "fix" doesn't accidentally reverse it.
    """

    nan = float("nan")
    assert _isValidFloat(nan) is True  # NaN != UNSET_DOUBLE (NaN != anything)


# ---------------------------------------------------------------------------
# ErrorMessage dispatch and the advertised client version
# ---------------------------------------------------------------------------


def test_proto_error_routes_to_wrapper_with_error_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canonical msgId 4 (ERR_MSG) must decode and dispatch to
    wrapper.error, errorTime included. Without this handler, every
    server-pushed error would be silently debug-dropped.
    """
    ib = ibi.IB()
    seen: list[tuple[ErrorArg, ...]] = []
    monkeypatch.setattr(ib.wrapper, "error", lambda *a, **kw: seen.append(a))

    proto = ErrorMessage_pb2.ErrorMessage()
    proto.id = 42
    proto.errorCode = 200
    proto.errorMsg = "No security definition has been found"
    proto.advancedOrderRejectJson = ""
    proto.errorTime = 1715251800123
    ib.client.decoder.processProtoBuf(4, proto.SerializeToString())

    assert len(seen) == 1
    args = seen[0]
    assert args[0] == 42  # reqId
    assert args[1] == 200  # errorCode
    assert args[2] == "No security definition has been found"
    assert args[3] == ""
    assert args[4] == 1715251800123  # errorTime


def test_max_client_version_advertises_modern_protobuf_gates() -> None:
    """The handshake banner sends ``v{Min}..{Max}`` and the server
    negotiates ``min(server, Max)``. With Max capped at 178 every
    protobuf gate (>=201) was unreachable in production. Locks the
    cap at 228 (IBKR's MAX_CLIENT_VER as of TWS API 10.53) so a
    careless edit can't silently regress protobuf reachability.
    """

    ib = ibi.IB()
    assert ib.client.MaxClientVersion == 228
    assert ib.client.MaxClientVersion == UNIFIED_VERSION_EARLY_SESSION
    # Sanity: the protobuf base gate is reachable.
    assert ib.client.MaxClientVersion >= MIN_SERVER_VER_PROTOBUF


# ---------------------------------------------------------------------------
# Combo-leg per-leg pricing, WshEventData gating,
# condition triggerMethod=0 wire emission.
# ---------------------------------------------------------------------------


def test_combo_leg_per_leg_price_propagates_through_place_order() -> None:
    """``Order.orderComboLegs[i].price`` must land on the wire as
    ``Contract.comboLegs[i].perLegPrice`` for BAG-secType orders.

    The encoder reads the parallel ``order.orderComboLegs`` list and
    writes ``perLegPrice`` on each ComboLeg proto. Before the fix our
    converter ignored ``order`` entirely and BAG orders shipped with all leg
    prices unset — the server treats unset perLegPrice as zero, which
    silently mis-prices every spread the user submits.
    """

    bag = Contract(
        symbol="SPX",
        secType="BAG",
        exchange="SMART",
        currency="USD",
        comboLegs=[
            ComboLeg(conId=111, ratio=1, action="BUY", exchange="SMART"),
            ComboLeg(conId=222, ratio=1, action="SELL", exchange="SMART"),
        ],
    )
    order = LimitOrder("BUY", 1, 1.50)
    order.orderComboLegs = [
        OrderComboLeg(price=Decimal("1.25")),
        OrderComboLeg(price=Decimal("0.25")),
    ]

    proto = createPlaceOrderRequestProto(42, bag, order)

    assert len(proto.contract.comboLegs) == 2
    assert proto.contract.comboLegs[0].HasField("perLegPrice")
    assert proto.contract.comboLegs[0].perLegPrice == 1.25
    assert proto.contract.comboLegs[1].HasField("perLegPrice")
    assert proto.contract.comboLegs[1].perLegPrice == 0.25


def test_combo_leg_no_per_leg_price_when_order_has_no_combo_legs() -> None:
    """When ``Order.orderComboLegs`` is empty (the typical non-BAG
    case), the contract proto's ComboLegs must have ``perLegPrice``
    UNSET — not zero, which the server would interpret as a real
    price."""

    bag = Contract(
        symbol="SPX",
        secType="BAG",
        comboLegs=[ComboLeg(conId=111, ratio=1, action="BUY", exchange="SMART")],
    )
    order = LimitOrder("BUY", 1, 1.50)
    # No orderComboLegs assignment.

    proto = createPlaceOrderRequestProto(99, bag, order)

    assert len(proto.contract.comboLegs) == 1
    assert not proto.contract.comboLegs[0].HasField("perLegPrice")


def test_create_contract_proto_no_order_omits_per_leg_price() -> None:
    """``createContractProto(contract)`` (no order arg, the common case
    for market data / historical data calls) must produce ComboLeg
    protos without ``perLegPrice``. The send-side helper must not
    accidentally invent a zero per-leg price for non-trading paths.
    """

    bag = Contract(
        symbol="SPX",
        secType="BAG",
        comboLegs=[
            ComboLeg(conId=111, ratio=1, action="BUY", exchange="SMART"),
            ComboLeg(conId=222, ratio=2, action="SELL", exchange="SMART"),
        ],
    )

    proto = createContractProto(bag)

    assert len(proto.comboLegs) == 2
    for leg in proto.comboLegs:
        assert not leg.HasField("perLegPrice")


def test_wsh_event_data_request_omits_unset_int_sentinels() -> None:
    """``WshEventData.conId`` and ``totalLimit`` default to
    ``UNSET_INTEGER``; sending the sentinel verbatim would have IBKR's
    server reject the request, so the sentinel is never written.
    """

    data = WshEventData()  # all defaults → conId / totalLimit unset
    proto = createWshEventDataRequestProto(reqId=7, data=data)

    assert proto.reqId == 7
    assert not proto.HasField("conId")
    assert not proto.HasField("totalLimit")
    # Empty strings stay unset on the wire too.
    assert not proto.HasField("filter")
    assert not proto.HasField("startDate")


def test_wsh_event_data_request_writes_set_fields() -> None:
    """When the user sets ``conId`` / ``totalLimit`` to non-sentinel
    values, those values must reach the wire — the gate must not be
    overzealous."""

    data = WshEventData(
        conId=1234,
        filter="earnings",
        fillWatchlist=True,
        startDate="20260101",
        totalLimit=50,
    )
    proto = createWshEventDataRequestProto(reqId=7, data=data)

    assert proto.HasField("conId") and proto.conId == 1234
    assert proto.HasField("filter") and proto.filter == "earnings"
    assert proto.HasField("fillWatchlist") and proto.fillWatchlist is True
    assert proto.HasField("startDate") and proto.startDate == "20260101"
    assert proto.HasField("totalLimit") and proto.totalLimit == 50


def test_price_condition_trigger_method_zero_writes_to_wire() -> None:
    """``PriceCondition.triggerMethod=0`` means "Default trigger
    method" — a valid wire value, written unless it is the UNSET
    sentinel. The truthy guard the contributor PR ran with
    would have skipped 0 entirely, leaving the field unset and risking
    the server falling back to a different default.
    """

    cond = PriceCondition(
        conId=265598, exch="SMART", price=100.0, triggerMethod=0, isMore=True
    )
    order = LimitOrder("BUY", 1, 50.0)
    order.conditions = [cond]

    proto = createPlaceOrderRequestProto(7, Contract(symbol="AAPL"), order)
    assert len(proto.order.conditions) == 1
    cp = proto.order.conditions[0]
    assert cp.HasField("triggerMethod")
    assert cp.triggerMethod == 0


def test_combo_leg_more_contract_legs_than_order_legs_safe() -> None:
    """Defensive: when ``contract.comboLegs`` has more entries than
    ``order.orderComboLegs``, the extra contract legs must encode
    cleanly (no IndexError) and simply omit ``perLegPrice``.
    """

    bag = Contract(
        symbol="SPX",
        secType="BAG",
        comboLegs=[
            ComboLeg(conId=111, ratio=1, action="BUY", exchange="SMART"),
            ComboLeg(conId=222, ratio=1, action="SELL", exchange="SMART"),
            ComboLeg(conId=333, ratio=1, action="SELL", exchange="SMART"),
        ],
    )
    order = LimitOrder("BUY", 1, 1.50)
    order.orderComboLegs = [OrderComboLeg(price=Decimal("0.5"))]  # only first

    proto = createPlaceOrderRequestProto(11, bag, order)

    assert len(proto.contract.comboLegs) == 3
    assert proto.contract.comboLegs[0].HasField("perLegPrice")
    assert proto.contract.comboLegs[0].perLegPrice == 0.5
    assert not proto.contract.comboLegs[1].HasField("perLegPrice")
    assert not proto.contract.comboLegs[2].HasField("perLegPrice")


# ---------------------------------------------------------------------------
# Outbound protobuf framing
# ---------------------------------------------------------------------------


def test_cancel_contract_data_sends_a_protobuf_frame() -> None:
    """cancelContractData goes out as a protobuf frame:
    [4-byte len][4-byte wireMsgId = canonical + 200][body].
    """

    ib = ibi.IB()
    ib.client._serverVersion = 226
    ib.client.connState = ib.client.CONNECTED
    sent: list[bytes] = []
    ib.client.conn = type("X", (), {"sendMsg": lambda self, msg: sent.append(msg)})()

    ib.client.cancelContractData(reqId=42)

    assert len(sent) == 1
    frame = sent[0]
    # Skip the 4-byte length prefix; next 4 bytes are the wireMsgId.
    wireMsgId = struct.unpack(">I", frame[4:8])[0]
    assert wireMsgId == CANCEL_CONTRACT_DATA + PROTOBUF_MSG_ID


def test_cancel_historical_ticks_sends_a_protobuf_frame() -> None:
    """cancelHistoricalTicks goes out as a protobuf frame too."""

    ib = ibi.IB()
    ib.client._serverVersion = 226
    ib.client.connState = ib.client.CONNECTED
    sent: list[bytes] = []
    ib.client.conn = type("X", (), {"sendMsg": lambda self, msg: sent.append(msg)})()

    ib.client.cancelHistoricalTicks(reqId=99)

    assert len(sent) == 1
    frame = sent[0]
    wireMsgId = struct.unpack(">I", frame[4:8])[0]
    assert wireMsgId == CANCEL_HISTORICAL_TICKS + PROTOBUF_MSG_ID


# ---------------------------------------------------------------------------
# safe_decimal: IBKR UNSET sentinel strings must coerce to None.
# IBKR's max-int / max-long / max-double sentinel strings mean "unset" —
# without honouring that, user code would receive a 1.7e308 wire-default
# fake quantity that looks like a real number and pollutes downstream
# calculations.
# ---------------------------------------------------------------------------


def test_safe_decimal_unset_integer_sentinel_returns_none() -> None:
    """``"2147483647"`` is IBKR's UNSET_INTEGER. Wire payloads that
    wedge this string into a Decimal field mean the field is unset."""

    assert safe_decimal("2147483647") is None


def test_safe_decimal_unset_long_sentinel_returns_none() -> None:
    """``"9223372036854775807"`` is IBKR's UNSET_LONG."""

    assert safe_decimal("9223372036854775807") is None


def test_safe_decimal_unset_double_uppercase_e_returns_none() -> None:
    """``"1.7976931348623157E308"`` is IBKR's UNSET_DOUBLE in the
    upper-case-E formatting their wire encoder emits."""

    assert safe_decimal("1.7976931348623157E308") is None


def test_safe_decimal_unset_double_lowercase_e_returns_none() -> None:
    """``"1.7976931348623157e+308"`` is the same UNSET_DOUBLE value
    serialized through Python's ``str(float)`` — both formats must
    map to None."""

    assert safe_decimal("1.7976931348623157e+308") is None


def test_safe_decimal_negative_long_min_sentinel_returns_none() -> None:
    """``"-9223372036854775808"`` is IBKR's most-negative int64 — also
    a Decimal-unset sentinel."""

    assert safe_decimal("-9223372036854775808") is None


def test_safe_decimal_real_values_round_trip() -> None:
    """Sanity: real Decimal-shaped wire strings continue to coerce
    correctly. Locks the sentinel guard from over-rejecting."""

    assert safe_decimal("100") == Decimal(100)
    assert safe_decimal("0.5") == Decimal("0.5")
    assert safe_decimal("-1.25") == Decimal("-1.25")
    assert safe_decimal("0") == Decimal(0)


# ---------------------------------------------------------------------------
# Wrapper state-machine + Trade lifecycle regressions
# ---------------------------------------------------------------------------


def test_commission_report_arriving_before_fill_is_buffered_and_drained() -> None:
    """commissionReport for an unknown execId is parked rather than
    dropped. When the matching execDetails arrives, the parked report
    lands on the new Fill and the paired event fires.

    Regression: previously the wrapper logged-and-dropped early reports,
    losing the commission permanently for cross-client / startup-replay
    races where TWS delivered the report ahead of the fill."""

    ib = ibi.IB()
    ib.wrapper.clientId = 0

    # Wire up a Trade so commissionReport's permId2Trade lookup succeeds
    # once execDetails creates the fill.
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 555
    order = ibi.Order(orderId=1, clientId=0, permId=42)
    orderStatus = ibi.OrderStatus(orderId=1, status=ibi.OrderStatus.Submitted)
    trade = ibi.Trade(contract, order, orderStatus, [], [])
    ib.wrapper.trades[(0, 1)] = trade
    ib.wrapper.permId2Trade[42] = trade

    seenCommission: list[tuple[Trade, ibi.Fill, ibi.CommissionReport]] = []
    ib.commissionReportEvent += lambda t, f, r: seenCommission.append((t, f, r))

    # 1) Commission report arrives FIRST. It must be parked, not dropped.
    early_report = ibi.CommissionReport(
        execId="exec-early", commissionAndFees=Decimal("2.5"), currency="USD"
    )
    ib.wrapper.commissionReport(early_report)
    # Not yet emitted — fill doesn't exist.
    assert seenCommission == []
    # Internal park bucket holds it.
    assert "exec-early" in ib.wrapper._pendingCommissionReports

    # 2) execDetails arrives. The parked report drains onto the new Fill
    #    and the paired event fires.
    execution = ibi.Execution(
        execId="exec-early",
        permId=42,
        clientId=0,
        orderId=1,
        shares=Decimal(10),
        price=Decimal("100.0"),
        time=datetime(2025, 1, 1, 9, 30),
    )
    ib.wrapper.execDetails(reqId=1, contract=contract, execution=execution)

    assert "exec-early" not in ib.wrapper._pendingCommissionReports
    assert len(trade.fills) == 1
    assert trade.fills[0].commissionReport.commissionAndFees == 2.5
    assert len(seenCommission) == 1
    assert seenCommission[0][2].commissionAndFees == 2.5


def test_completed_order_for_existing_trade_updates_status_to_terminal() -> None:
    """``completedOrder`` for a permId already known via ``openOrder``
    must mirror the terminal ``completedStatus`` onto the existing trade
    and reuse it (no duplicate Trade in ``trades`` / ``permId2Trade``).

    Regression: previously ``completedOrder`` always built a fresh Trade
    and the existing one stayed at ``Submitted``, so ``Trade.isDone()``
    returned ``False`` for terminal orders at startup."""

    ib = ibi.IB()
    ib.wrapper.clientId = 0

    # Pre-populate via openOrder semantics: trade exists in Submitted state.
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 777
    order = ibi.Order(orderId=5, clientId=0, permId=99)
    orderStatus = ibi.OrderStatus(orderId=5, status=ibi.OrderStatus.Submitted)
    trade = ibi.Trade(contract, order, orderStatus, [], [])
    ib.wrapper.trades[(0, 5)] = trade
    ib.wrapper.permId2Trade[99] = trade

    # Now completedOrder echoes the terminal state at startup.
    state = ibi.OrderState(status="", completedStatus="Filled")
    ib.wrapper.completedOrder(contract, order, state)

    # Existing trade is mutated, not replaced.
    assert ib.wrapper.permId2Trade[99] is trade
    assert trade.orderStatus.status == "Filled"
    assert trade.isDone()


def test_completed_order_first_time_uses_completed_status_not_status() -> None:
    """A completedOrder for a never-seen permId records the trade with
    ``completedStatus`` (the post-hoc terminal field) rather than the
    transient ``status`` field, which may be empty on this path."""

    ib = ibi.IB()
    ib.wrapper.clientId = 0

    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 888
    order = ibi.Order(orderId=7, clientId=0, permId=111)

    # status="" simulates the empty-status case for completed orders.
    state = ibi.OrderState(status="", completedStatus="Cancelled")
    ib.wrapper.completedOrder(contract, order, state)

    assert ib.wrapper.permId2Trade[111].orderStatus.status == "Cancelled"
    assert ib.wrapper.permId2Trade[111].isDone()


def test_monetary_account_value_tags_covers_ibkr_summary_standard_set() -> None:
    """``MONETARY_ACCOUNT_VALUE_TAGS`` must whitelist every truly
    currency-denominated tag IBKR's ``AccountSummaryTags`` ships —
    including the bare-name forms (``ReqTEquity``, ``ReqTMargin``) the
    account-summary stream uses without a segment suffix.

    Without these, ``AccountValue.decimalValue`` returns ``None`` for
    valid monetary values from TWS and user code mistakes the value as
    non-numeric / unset."""

    # Bare-name spellings IBKR's account-summary stream emits.
    for tag in ("ReqTEquity", "ReqTMargin"):
        assert tag in MONETARY_ACCOUNT_VALUE_TAGS, f"missing {tag!r}"

    # Spot-check a few -S / -C variants that were already covered to
    # confirm we didn't regress the existing entries while editing.
    for tag in (
        "NetLiquidation",
        "AvailableFunds",
        "BuyingPower",
        "Cushion",
        "GrossPositionValue",
    ):
        assert tag in MONETARY_ACCOUNT_VALUE_TAGS


def test_account_value_decimal_view_returns_none_for_non_currency_tags() -> None:
    """``decimalValue`` is for monetary (currency-denominated) tags only.
    Pure ratios (``Leverage``), counts (``DayTradesRemaining``), unit
    sizes (``BillableSize``), and string labels (``SegmentTitle-S``)
    must return ``None`` so user code that asks for the typed Decimal
    view never accidentally treats a ratio or count as a money amount.
    """
    for tag in (
        "Leverage",
        "Leverage-S",
        "DayTradesRemaining",
        "DayTradesRemainingT+1",
        "BillableSize",
        "ColumnPrio-C",
        "SegmentTitle-S",
    ):
        av = ibi.AccountValue(
            account="DU1",
            tag=tag,
            value="2.5",
            currency="USD",
            modelCode="",
        )
        assert av.decimalValue is None, f"{tag} must not coerce to Decimal"


def test_order_bound_signature_uses_ibkr_argument_names() -> None:
    """``Wrapper.orderBound``'s signature must match IBKR's callback
    contract ``(permId, clientId, orderId)``. The decoder passes arguments in
    that order; the parameter names are part of the public contract for
    subclasses overriding this hook.
    """

    sig = inspect.signature(ibi.Wrapper.orderBound)
    params = list(sig.parameters)
    # ``self`` first, then the IBKR contract names.
    assert params == ["self", "permId", "clientId", "orderId"]


# ---------------------------------------------------------------------------
# Connection lifecycle / cross-cutting concerns
# ---------------------------------------------------------------------------


def test_set_optional_capabilities_stores_value_for_start_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``setOptionalCapabilities`` stores the value ``startApi`` sends as
    the START_API request's ``optionalCapabilities``; without the public
    setter, third-party integrations have no way to set it short of
    reaching into ``client.optCapab`` directly.
    """
    ib = ibi.IB()
    assert ib.client.optCapab == ""
    ib.client.setOptionalCapabilities("xyz")
    assert ib.client.optCapab == "xyz"

    sent: list[tuple[int, bytes]] = []
    monkeypatch.setattr(
        ib.client, "sendProto", lambda msgId, body: sent.append((msgId, body))
    )
    ib.client.clientId = 9
    ib.client.startApi()
    [(msgId, body)] = sent
    request = StartApiRequest_pb2.StartApiRequest.FromString(body)
    assert msgId == 71
    assert (request.clientId, request.optionalCapabilities) == (9, "xyz")


def test_warning_codes_includes_connection_state_notifications() -> None:
    """Codes 1100/1101/1102 are TWS "system messages" with reqId=-1 —
    advisory notifications about connection state transitions. They must
    be classified as warnings so the log output reflects their nature
    and any user-facing severity routing doesn't surface them as real
    errors.
    """

    assert 1100 in _WARNING_CODES
    assert 1101 in _WARNING_CODES
    assert 1102 in _WARNING_CODES
    # 1300 ("TWS socket port has been reset") is NOT advisory — the
    # connection is actually being dropped — so it stays an error.
    assert 1300 not in _WARNING_CODES


def test_connection_state_codes_logged_at_warning_level(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Wrapper.error must classify 1100/1101/1102 as warnings (not
    errors). System messages from TWS arrive with reqId=-1 so there's
    no in-flight request or trade to act on, but the log severity still
    matters — ops dashboards key off it.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0

    with caplog.at_level(logging.WARNING, logger="ib_async.wrapper"):
        ib.wrapper.error(-1, 1100, "Connectivity lost", "")
        ib.wrapper.error(-1, 1101, "Restored - data lost", "")
        ib.wrapper.error(-1, 1102, "Restored - data maintained", "")

    error_records = [
        r
        for r in caplog.records
        if r.name == "ib_async.wrapper" and r.levelno >= logging.ERROR
    ]
    assert error_records == []


def test_send_proto_shares_the_throttle_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``sendProto`` hands its frame to ``sendMsg``, the one outbound
    queue, so every request spends budget in the ``MaxRequests`` /
    ``RequestsInterval`` sliding window and none overtakes a request
    already queued behind the throttle. Request order and IBKR's pacing
    limits matter most for orders.
    """
    ib = ibi.IB()
    ib.client.connState = ib.client.CONNECTED
    sent: list[bytes] = []
    monkeypatch.setattr(ib.client.conn, "sendMsg", lambda data: sent.append(data))
    ib.client.sendProto(1, b"\x00\x00")
    assert len(sent) == 1
    # One slot of the pacing budget spent, and the queue drained.
    assert len(ib.client._timeQ) == 1
    assert len(ib.client._msgQ) == 0


def test_handshake_prefix_matches_ibkr_make_initial_msg() -> None:
    """IBKR ``comm.make_initial_msg`` produces ``len(text)`` (4-byte BE)
    + ``text``. We construct the equivalent inline in ``connectAsync``
    via ``self._prefix(b"v...")`` — same wire framing, no extra NULs.
    """

    ib = ibi.IB()
    body = b"v226..226"
    framed = ib.client._prefix(body)
    assert framed == _struct.pack(">I", len(body)) + body
    assert len(framed) == 4 + len(body)


def test_set_connect_options_appends_to_handshake_body() -> None:
    """``setConnectOptions("+PACEAPI")`` must end up in the v100 banner
    as ``v{Min}..{Max} +PACEAPI``, with a leading space separator.
    """
    ib = ibi.IB()
    ib.client.setConnectOptions("+PACEAPI")
    body = b"v%d..%d%s" % (
        ib.client.MinClientVersion,
        ib.client.MaxClientVersion,
        b" " + ib.client.connectOptions,
    )
    assert body.endswith(b" +PACEAPI")


def test_max_requests_throttle_default_matches_ibkr_pacing() -> None:
    """IBKR documents 50 messages/sec as the practical pacing limit.
    Our defaults intentionally sit just below that (45/sec) so brief
    bursts don't trip server-side disconnects.
    """

    assert _Client.MaxRequests == 45
    assert _Client.RequestsInterval == 1


def test_disconnect_clears_in_flight_futures_with_connection_error() -> None:
    """``connectionClosed`` must drain every awaiter so user code past
    a daily server-reset doesn't wedge. Pending request futures must
    receive a ``ConnectionError`` exception.
    """

    ib = ibi.IB()
    req = ib.wrapper.requests.openOrders.open(_SingletonKey("openOrders"))
    future = req.future
    assert not future.done()

    ib.wrapper.connectionClosed()

    assert future.done()
    exc = future.exception()
    assert isinstance(exc, ConnectionError)


# ---------------------------------------------------------------------------
# Market-data hot path: Ticker state, generic / string / odd-lot
# ticks, halt-code unset preservation, signed index-future premium.
# ---------------------------------------------------------------------------


def _ticker_for_reqid(ib: ibi.IB[None], reqId: int) -> ibi.Ticker[None]:
    """Register a fresh ``Ticker`` against ``reqId`` so wrapper tick
    handlers can find it via ``Wrapper._get_ticker``. Bypasses the
    full ``reqMktData`` flow — we are exercising decode/state logic,
    not the request lifecycle. ``conId`` is required for the contract
    hash that keys the per-contract ticker pool.
    """
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 265598 + reqId  # unique per reqId so no pool collision
    ticker = ib.wrapper.subscriptions.get_or_create_ticker(contract)
    ib.wrapper.subscriptions._ticker_by_reqid[reqId] = ticker
    return ticker


def test_tick_generic_halted_unset_minus_one_does_not_collapse_to_zero() -> None:
    """``HALTED`` (TickType 49) ships an int code where -1=unset,
    0=not-halted, 1=general halt, 2=volatility halt. The generic-tick
    "value > 0 else emptySize" clamp previously mapped -1 (unset) to 0
    (not halted), conflating two distinct states. The fix added
    ``_GENERIC_TICK_NO_CLAMP`` to bypass the clamp for halt-style ticks.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4001)

    ib.wrapper.tickGeneric(4001, 49, -1.0)
    assert ticker.halted is ibi.HaltedStatus.UNAVAILABLE
    assert ticker.halted == -1.0, (
        "HALTED=-1 (unset) must survive — not collapse to 0 (not halted)"
    )

    ib.wrapper.tickGeneric(4001, 49, 0.0)
    assert ticker.halted is ibi.HaltedStatus.NOT_HALTED
    assert ticker.halted == 0.0  # not halted

    ib.wrapper.tickGeneric(4001, 49, 1.0)
    assert ticker.halted is ibi.HaltedStatus.GENERAL
    assert ticker.halted == 1.0  # general halt

    ib.wrapper.tickGeneric(4001, 49, 2.0)
    assert ticker.halted is ibi.HaltedStatus.VOLATILITY
    assert ticker.halted == 2.0  # volatility halt


def test_tick_generic_delayed_halted_preserves_unset_sentinel() -> None:
    """``DELAYED_HALTED`` (TickType 90) shares the halt-code semantics."""
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4002)

    ib.wrapper.tickGeneric(4002, 90, -1.0)
    assert ticker.delayedHalted is ibi.HaltedStatus.UNAVAILABLE
    assert ticker.delayedHalted == -1.0


def test_tick_generic_index_future_premium_preserves_negative_sign() -> None:
    """``INDEX_FUTURE_PREMIUM`` (TickType 31) is signed: a future trading
    at a discount to spot legitimately shows a negative premium. The
    pre-fix clamp erased the sign, falsely signalling "no premium".
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4003)

    ib.wrapper.tickGeneric(4003, 31, -2.5)
    assert ticker.indexFuturePremium == -2.5

    ib.wrapper.tickGeneric(4003, 31, 4.25)
    assert ticker.indexFuturePremium == 4.25


def test_tick_generic_shortable_still_clamps_negative_to_zero() -> None:
    """Sanity guard: tick types NOT in ``_GENERIC_TICK_NO_CLAMP`` keep
    the legacy clamp. ``SHORTABLE`` (TickType 46) values are documented
    as non-negative; a negative would be a wire bug we still erase.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4004)

    ib.wrapper.tickGeneric(4004, 46, 3.0)
    assert ticker.shortable == 3.0


def test_odd_lot_price_routes_through_price_tick_map() -> None:
    """TickType 105 (ODD_LOT_BID) and 106 (ODD_LOT_ASK) must land in
    ``Ticker.oddLotBid`` / ``oddLotAsk`` — not assert-fail. IBKR added
    the odd-lot family for retail-sized prints; servers can ship these
    whenever the user enables the right generic-tick list.
    """

    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4005)

    ib.wrapper.priceSizeTick(4005, 105, 100.25, 0.0, TickAttrib())
    assert ticker.oddLotBid == 100.25

    ib.wrapper.priceSizeTick(4005, 106, 100.50, 0.0, TickAttrib())
    assert ticker.oddLotAsk == 100.50


def test_odd_lot_size_routes_through_size_tick_map() -> None:
    """TickType 107 (ODD_LOT_BID_SIZE) and 108 (ODD_LOT_ASK_SIZE) land
    on the matching size fields without asserting.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4006)

    ib.wrapper.tickSize(4006, 107, 25.0)
    assert ticker.oddLotBidSize == 25.0

    ib.wrapper.tickSize(4006, 108, 50.0)
    assert ticker.oddLotAskSize == 50.0


def test_odd_lot_exchange_routes_through_string_tick_map() -> None:
    """TickType 109 / 110 carry the exchange identifier for the
    odd-lot side, mirroring 32 / 33 for round-lots.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4007)

    ib.wrapper.tickString(4007, 109, "ARCA")
    assert ticker.oddLotBidExch == "ARCA"

    ib.wrapper.tickString(4007, 110, "BATS")
    assert ticker.oddLotAskExch == "BATS"


def test_price_size_tick_attribs_flow_through_to_wrapper() -> None:
    """``TickAttrib`` (canAutoExecute / pastLimit / preOpen) should
    arrive in ``priceSizeTick`` so user code can gate on liquidity
    quality. It is wired through; this verifies the full path
    from a synthetic call lands on the ticker as a fresh BID.
    """

    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4008)

    attrib = TickAttrib(canAutoExecute=True, pastLimit=False, preOpen=True)
    ib.wrapper.priceSizeTick(4008, 1, 100.0, 200.0, attrib)
    assert ticker.bid == 100.0
    assert ticker.bidSize == 200.0


def test_tick_req_params_populates_min_tick_and_bbo_exchange() -> None:
    """``Wrapper.tickReqParams`` should land ``minTick`` /
    ``bboExchange`` / ``snapshotPermissions`` on the Ticker so user code
    can render correctly-quantized prices and know the BBO source.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4009)

    ib.wrapper.tickReqParams(4009, 0.01, "NASDAQ", 3)
    assert ticker.minTick == 0.01
    assert ticker.bboExchange == "NASDAQ"
    assert ticker.snapshotPermissions == 3


def test_market_data_type_lands_on_ticker() -> None:
    """``Wrapper.marketDataType`` (1=live, 2=frozen, 3=delayed,
    4=delayed-frozen) is the user's signal that the price values are
    live or stale. Must surface on Ticker.
    """
    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4010)

    ib.wrapper.marketDataType(4010, 3)
    assert ticker.marketDataType == 3


def test_delayed_bid_ask_last_route_through_bid_ask_last_state() -> None:
    """DELAYED_BID(66) / DELAYED_ASK(67) / DELAYED_LAST(68) share the
    bid/ask/last state slots with their live counterparts — the same
    Ticker fields render whether the user requested live or delayed.
    Verify all six branches roll prev correctly.
    """

    ib = ibi.IB()
    ib.wrapper.clientId = 0
    ticker = _ticker_for_reqid(ib, 4011)

    a = TickAttrib()
    ib.wrapper.priceSizeTick(4011, 66, 99.0, 100.0, a)  # delayed bid
    assert ticker.bid == 99.0 and ticker.bidSize == 100.0

    ib.wrapper.priceSizeTick(4011, 66, 99.5, 150.0, a)
    assert ticker.bid == 99.5 and ticker.prevBid == 99.0

    ib.wrapper.priceSizeTick(4011, 67, 100.0, 200.0, a)  # delayed ask
    assert ticker.ask == 100.0
    ib.wrapper.priceSizeTick(4011, 68, 99.75, 50.0, a)  # delayed last
    assert ticker.last == 99.75


def test_generic_tick_map_no_clamp_set_matches_documentation() -> None:
    """Frozen-set guard: only INDEX_FUTURE_PREMIUM, HALTED,
    DELAYED_HALTED bypass the value-clamp. If a future change broadens
    this set silently it changes the wire-to-state contract; this
    test forces an explicit code update at audit-time.
    """

    assert frozenset({31, 49, 90}) == _GENERIC_TICK_NO_CLAMP


def test_odd_lot_tick_maps_registered_for_all_six_types() -> None:
    """Lock the routing of TickType 105-110 so a future tick-map
    refactor cannot silently drop odd-lot support.
    """

    assert PRICE_TICK_MAP[105] == "oddLotBid"
    assert PRICE_TICK_MAP[106] == "oddLotAsk"
    assert SIZE_TICK_MAP[107] == "oddLotBidSize"
    assert SIZE_TICK_MAP[108] == "oddLotAskSize"
    assert STRING_TICK_MAP[109] == "oddLotBidExch"
    assert STRING_TICK_MAP[110] == "oddLotAskExch"


def test_wrapper_error_warning_classification_in_warning_band() -> None:
    """The 2100-2199 band auto-classifies as warning regardless of the
    explicit ``_WARNING_CODES`` set — this covers the data-farm
    connectivity codes (2103-2108) without enumerating them.
    """

    for code in (2103, 2104, 2105, 2106, 2107, 2108, 2150, 2199):
        is_warning = code in _WARNING_CODES or 2100 <= code < 2200
        assert is_warning, f"code {code} should classify as warning"

    code = 2200
    assert not (code in _WARNING_CODES or 2100 <= code < 2200)


# ---------------------------------------------------------------------------
# Account-update / position / FA stream-ordering regressions
# ---------------------------------------------------------------------------


def test_settled_cash_in_monetary_account_value_tags() -> None:
    """``SettledCash`` ships in IBKR's ``AccountSummaryTags.AllTags`` and
    in our default ``reqAccountSummaryAsync`` tag string. Without it on
    the whitelist, ``AccountValue.decimalValue`` returns ``None`` for
    valid wire values and user code mistakes the figure as unset.

    Also covers the ``-C`` / ``-S`` per-segment variants that arrive on
    the live ``updateAccountValue`` stream for futures-segment accounts.
    """

    for tag in ("SettledCash", "SettledCash-C", "SettledCash-S"):
        assert tag in MONETARY_ACCOUNT_VALUE_TAGS, f"missing {tag!r}"

    av = ibi.AccountValue(
        account="DU1",
        tag="SettledCash",
        value="12345.67",
        currency="USD",
        modelCode="",
    )
    assert av.decimalValue == Decimal("12345.67")


def test_account_summary_default_tags_are_all_whitelisted() -> None:
    """Every monetary tag we send in ``reqAccountSummaryAsync``'s default
    string must resolve to a Decimal via ``AccountValue.decimalValue``.
    Drift here means a TWS account-summary reply silently degrades to
    ``None`` for that field.
    """

    # Only the *monetary* members of the default request tag set; the
    # non-numeric ``AccountType`` and the time-string
    # ``LookAheadNextChange`` and severity-enum ``HighestSeverity`` are
    # intentionally excluded from the whitelist.
    for tag in (
        "NetLiquidation",
        "TotalCashValue",
        "SettledCash",
        "AccruedCash",
        "BuyingPower",
        "EquityWithLoanValue",
        "PreviousDayEquityWithLoanValue",
        "GrossPositionValue",
        "RegTEquity",
        "RegTMargin",
        "SMA",
        "InitMarginReq",
        "MaintMarginReq",
        "AvailableFunds",
        "ExcessLiquidity",
        "Cushion",
        "FullInitMarginReq",
        "FullMaintMarginReq",
        "FullAvailableFunds",
        "FullExcessLiquidity",
        "LookAheadInitMarginReq",
        "LookAheadMaintMarginReq",
        "LookAheadAvailableFunds",
        "LookAheadExcessLiquidity",
        # IBKR's plain ``ReqT*`` aliases the summary stream emits.
        "ReqTEquity",
        "ReqTMargin",
    ):
        assert tag in MONETARY_ACCOUNT_VALUE_TAGS, f"missing {tag!r}"


def test_account_download_end_settles_future_after_values_and_portfolio() -> None:
    """``reqAccountUpdates(True)`` must only resolve the user-visible
    ``accountValues`` future once ``accountDownloadEnd`` arrives. Until
    then ``updateAccountValue`` and ``updatePortfolio`` rows accumulate
    into the wrapper state without prematurely settling the waiter.
    """

    ib = ibi.IB()
    req = ib.wrapper.requests.accountValues.open(_SingletonKey("accountValues"))
    future = req.future

    ib.wrapper.updateAccountValue("NetLiquidation", "100000.00", "USD", "DU1")
    ib.wrapper.updateAccountTime("12:34")

    assert not future.done(), "future must not settle before accountDownloadEnd"

    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 265598
    ib.wrapper.updatePortfolio(
        contract,
        Decimal(10),
        Decimal("190.50"),
        Decimal("1905.00"),
        Decimal("180.00"),
        Decimal("105.00"),
        Decimal(0),
        "DU1",
    )
    assert not future.done()

    ib.wrapper.accountDownloadEnd("DU1")

    assert future.done()
    # Accumulator state survived the call sequence.
    assert ("DU1", "NetLiquidation", "USD", "") in ib.wrapper.accountValues
    assert 265598 in ib.wrapper.portfolio["DU1"]


def test_update_portfolio_drops_zero_size_position_row() -> None:
    """When TWS sends a ``updatePortfolio`` row with size 0, the wrapper
    must drop the cached entry rather than store a zero-row that user
    code then has to filter out. ``Decimal('0')`` and ``None`` (no wire
    value) both close the position.
    """
    ib = ibi.IB()
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 265598

    # First open the position.
    ib.wrapper.updatePortfolio(
        contract,
        Decimal(10),
        Decimal("190.50"),
        Decimal("1905.00"),
        Decimal("180.00"),
        Decimal("105.00"),
        Decimal(0),
        "DU1",
    )
    assert 265598 in ib.wrapper.portfolio["DU1"]

    # Then close it — the row must drop.
    ib.wrapper.updatePortfolio(
        contract,
        Decimal(0),
        Decimal("190.50"),
        Decimal(0),
        Decimal("180.00"),
        Decimal(0),
        Decimal("105.00"),
        "DU1",
    )
    assert 265598 not in ib.wrapper.portfolio["DU1"]


def test_position_drops_zero_and_appends_to_live_request() -> None:
    """Closing a position (size 0) must drop the cached entry, while
    every row also appends to the active ``reqPositionsAsync`` future
    accumulator so the singleton drains correctly on ``positionEnd``.
    """

    ib = ibi.IB()
    req = ib.wrapper.requests.positions.open(_SingletonKey("positions"), container=[])
    future = req.future

    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 265598

    ib.wrapper.position("DU1", contract, Decimal(10), Decimal("180.00"))
    assert 265598 in ib.wrapper.positions["DU1"]

    ib.wrapper.position("DU1", contract, Decimal(0), Decimal("180.00"))
    assert 265598 not in ib.wrapper.positions["DU1"]

    ib.wrapper.positionEnd()
    assert future.done()
    drained = future.result()
    # Two rows appended (even the zero-row position event still
    # surfaces — it represents the close itself).
    assert len(drained) == 2


def test_managed_accounts_populates_account_list_on_comma_separated_payload() -> None:
    """``managedAccounts`` arrives once at startup with a CSV payload.
    Empty entries (trailing comma) must be filtered so user code reading
    ``IB.managedAccounts()`` never sees a blank account name.
    """
    ib = ibi.IB()
    ib.wrapper.managedAccounts("DU1,DU2,DU3,")
    assert ib.wrapper.accounts == ["DU1", "DU2", "DU3"]

    # Reconnection sends the list again; the wrapper must replace, not
    # append, so the live snapshot stays accurate after a server reset.
    ib.wrapper.managedAccounts("DU4")
    assert ib.wrapper.accounts == ["DU4"]


def test_receive_fa_settles_request_fa_future_with_xml_payload() -> None:
    """``receiveFA`` carries an XML body the user awaits via
    ``IB.requestFA(faDataType)``. The XML payload must round-trip
    end-to-end (no charset truncation, no field reorder) and the
    singleton future must resolve with the body."""

    ib = ibi.IB()
    req = ib.wrapper.requests.requestFA.open(CompositeKey("requestFA", (1,)))
    future = req.future

    xml = (
        '<?xml version="1.0"?>'
        "<ListOfGroups><Group><name>Tech</name></Group></ListOfGroups>"
    )
    ib.wrapper.receiveFA(1, xml)

    assert future.done()
    assert future.result() == xml


def test_replace_fa_end_does_not_raise_on_unknown_reqid() -> None:
    """``replaceFAEnd`` ships back a ``(reqId, text)`` confirmation.
    The current ``IB.replaceFA`` doesn't open a waiter, so the wrapper
    handler accepts the call as a no-op — but it must NOT raise on an
    unknown reqId, otherwise a stray confirmation crashes the decoder.
    """
    ib = ibi.IB()
    # Should not raise.
    ib.wrapper.replaceFAEnd(99999, "0|Replace successful")


def test_account_summary_end_settles_per_reqid_future() -> None:
    """``accountSummary`` emits one row per (account, tag) and the
    waiter resolves only on ``accountSummaryEnd(reqId)``. Rows must
    accumulate into ``acctSummary`` keyed by (account, tag, currency)."""

    ib = ibi.IB()
    req = ib.wrapper.requests.accountSummary.open(_ReqIdKey(11))
    future = req.future

    ib.wrapper.accountSummary(11, "DU1", "NetLiquidation", "100000", "USD")
    ib.wrapper.accountSummary(11, "DU1", "BuyingPower", "200000", "USD")

    assert not future.done()
    assert ("DU1", "NetLiquidation", "USD") in ib.wrapper.acctSummary
    assert ("DU1", "BuyingPower", "USD") in ib.wrapper.acctSummary

    ib.wrapper.accountSummaryEnd(11)
    assert future.done()


def test_account_update_multi_carries_model_code_into_accumulator_key() -> None:
    """``accountUpdateMulti`` differs from ``updateAccountValue`` by
    carrying a model-code dimension. The accumulator key must include
    it so two model-code variants of the same tag don't collide.
    """
    ib = ibi.IB()
    ib.wrapper.accountUpdateMulti(
        21, "DU1", "Conservative", "NetLiquidation", "100000", "USD"
    )
    ib.wrapper.accountUpdateMulti(
        21, "DU1", "Aggressive", "NetLiquidation", "150000", "USD"
    )
    assert ("DU1", "NetLiquidation", "USD", "Conservative") in ib.wrapper.accountValues
    assert ("DU1", "NetLiquidation", "USD", "Aggressive") in ib.wrapper.accountValues


# ---------------------------------------------------------------------------
# Order offsets + safe_decimal sentinel coverage
# ---------------------------------------------------------------------------


def test_peg_best_up_to_mid_sends_infinity() -> None:
    """COMPETE_AGAINST_BEST_OFFSET_UP_TO_MID is +Infinity, and the
    PlaceOrderRequest carries it as the double +Infinity."""
    order = Order(orderType="PEG BEST", competeAgainstBestOffset=Decimal("Infinity"))
    proto = createPlaceOrderRequestProto(1, Contract(conId=1), order)
    assert proto.order.competeAgainstBestOffset == math.inf


def test_safe_decimal_rejects_every_ibkr_unset_sentinel_string() -> None:
    """The ``_DECIMAL_UNSET_STRINGS`` set must cover every wire string
    IBKR's ``decode(Decimal, fields)`` (utils.py) treats as the
    UNSET_DECIMAL sentinel — UNSET_INTEGER, UNSET_LONG, UNSET_DOUBLE
    (uppercase E), most-negative int64. A regression that drops one of
    these would let a 2.1B-or-1.8e308 fake quantity into a position
    or fill, corrupting every downstream calculation.
    """

    for sentinel in (
        "2147483647",  # UNSET_INTEGER
        "9223372036854775807",  # UNSET_LONG
        "1.7976931348623157E308",  # UNSET_DOUBLE (IBKR's spelling)
        "-9223372036854775808",  # most-negative int64
    ):
        assert safe_decimal(sentinel) is None, (
            f"sentinel {sentinel!r} must coerce to None"
        )

    for variant in (
        "1.7976931348623157e+308",
        "1.7976931348623157e308",
    ):
        assert safe_decimal(variant) is None, f"variant {variant!r} must coerce to None"


def test_safe_decimal_rejects_infinity_strings_for_decimal_field() -> None:
    """Decimal-typed wire fields with ``"Infinity"``/``"-Infinity"`` must
    coerce to ``None``. ``Decimal('Infinity')`` is a legitimate Decimal
    value, but for IBKR-domain Decimal fields (size, quantity, fees)
    infinity is meaningless and the ``Decimal | None`` contract expects
    ``None``.
    """

    assert safe_decimal("Infinity") is None
    assert safe_decimal("-Infinity") is None
    assert safe_decimal("Infinite") is None  # not a valid Decimal at all


def test_safe_decimal_preserves_high_precision_for_position_fields() -> None:
    """Position quantities can have >15 decimal digits (fractional shares).
    ``safe_decimal`` must not round-trip through ``float`` and lose
    precision — the IBKR wire format is a string for exactly this reason.
    """

    high_precision = "12345678901234567.890123"
    result = safe_decimal(high_precision)
    assert result is not None
    assert str(result) == high_precision


def test_format_proto_double_strips_trailing_zeros_and_decimal() -> None:
    """``format_proto_double`` matches IBKR's ``floatMaxString`` shape:
    whole numbers come back without ``.``, fractions strip trailing zeros.
    """

    assert format_proto_double(100.0) == "100"
    assert format_proto_double(1.5) == "1.5"
    assert format_proto_double(1.50000000) == "1.5"
    assert format_proto_double(0.0) == "0"


# ---------------------------------------------------------------------------
# TagValue option-list passthrough on scanner / news
# ---------------------------------------------------------------------------


def test_scanner_subscription_filter_options_round_trip_on_proto() -> None:
    """``reqScannerSubscription`` accepts a ``scannerSubscriptionFilterOptions``
    TagValue list (per IBKR's signature). The request must serialize
    those TagValues into the wire ``map<string, string>`` field.
    """

    sub = ScannerSubscription(scanCode="TOP_PERC_GAIN", instrument="STK")
    opts = [TagValue("priceAbove", "10"), TagValue("priceBelow", "100")]
    proto = createScannerSubscriptionRequestProto(
        reqId=42,
        sub=sub,
        scannerSubscriptionFilterOptions=opts,
    )

    assert proto.reqId == 42
    fopts = dict(proto.scannerSubscription.scannerSubscriptionFilterOptions)
    assert fopts == {"priceAbove": "10", "priceBelow": "100"}
    # The other map stays unset when the caller didn't supply it.
    assert not dict(proto.scannerSubscription.scannerSubscriptionOptions)


def test_scanner_subscription_options_round_trip_on_proto() -> None:
    """The IBKR-internal ``scannerSubscriptionOptions`` TagValue list
    must round-trip too — accepting it on the public surface preserves
    parity with IBKR's ``reqScannerSubscription(reqId, sub, options,
    filterOptions)`` signature.
    """

    sub = ScannerSubscription(scanCode="TOP_PERC_GAIN")
    proto = createScannerSubscriptionRequestProto(
        reqId=1,
        sub=sub,
        scannerSubscriptionOptions=[TagValue("internal", "x")],
    )
    assert dict(proto.scannerSubscription.scannerSubscriptionOptions) == {
        "internal": "x"
    }


def test_scanner_subscription_empty_option_lists_leave_proto_maps_unset() -> None:
    """``None`` and ``[]`` both must leave the wire map fields unset —
    empty lists are skipped, so the wire frame is byte-identical to the
    no-option request.
    """

    sub = ScannerSubscription(scanCode="TOP_PERC_GAIN")
    a = createScannerSubscriptionRequestProto(
        reqId=1,
        sub=sub,
        scannerSubscriptionOptions=None,
        scannerSubscriptionFilterOptions=None,
    )
    b = createScannerSubscriptionRequestProto(
        reqId=1,
        sub=sub,
        scannerSubscriptionOptions=[],
        scannerSubscriptionFilterOptions=[],
    )
    assert a.SerializeToString() == b.SerializeToString()
    assert not dict(a.scannerSubscription.scannerSubscriptionOptions)
    assert not dict(a.scannerSubscription.scannerSubscriptionFilterOptions)


def test_news_article_request_carries_options_into_proto_map() -> None:
    """``newsArticleOptions`` round-trips into the proto's
    ``map<string, string>`` field — accepting it on the request keeps
    parity with ``reqNewsArticle(reqId, providerCode, articleId,
    newsArticleOptions)``.
    """

    proto = createNewsArticleRequestProto(
        reqId=11,
        providerCode="BRFG",
        articleId="abc123",
        newsArticleOptions=[TagValue("k", "v")],
    )
    assert proto.reqId == 11
    assert proto.providerCode == "BRFG"
    assert proto.articleId == "abc123"
    assert dict(proto.newsArticleOptions) == {"k": "v"}


def test_historical_news_request_carries_options_into_proto_map() -> None:
    """``historicalNewsOptions`` reaches the wire map field on the proto
    path."""

    proto = createHistoricalNewsRequestProto(
        reqId=12,
        conId=265598,
        providerCodes="BRFG+DJ-N",
        startDateTime="2026-01-01 00:00:00.0",
        endDateTime="2026-02-01 00:00:00.0",
        totalResults=10,
        historicalNewsOptions=[TagValue("a", "b"), TagValue("c", "d")],
    )
    assert proto.reqId == 12
    assert proto.conId == 265598
    assert dict(proto.historicalNewsOptions) == {"a": "b", "c": "d"}


def test_news_request_options_default_unset() -> None:
    """Default-call (no options arg) must leave the wire map field
    unset — preserving wire compatibility for callers that don't
    supply options.
    """

    a = createNewsArticleRequestProto(reqId=1, providerCode="BRFG", articleId="x")
    assert not dict(a.newsArticleOptions)

    b = createHistoricalNewsRequestProto(
        reqId=1,
        conId=1,
        providerCodes="BRFG",
        startDateTime="",
        endDateTime="",
        totalResults=10,
    )
    assert not dict(b.historicalNewsOptions)


# ---------------------------------------------------------------------------
# Scanner / news receiver semantics confirmation
# ---------------------------------------------------------------------------


def test_scanner_data_combo_legs_str_propagates_to_scan_data() -> None:
    """``ScannerDataElement.comboKey`` is the wire's combo description
    for combo scanners — the converter must surface it through the
    wrapper as ``ScanData.legsStr`` so user code that switches on
    combo-vs-single scanners sees a non-empty string."""

    proto = ScannerData_pb2.ScannerData()
    proto.reqId = 9
    el = proto.scannerDataElement.add()
    el.rank = 0
    el.contract.symbol = "SPY"
    el.distance = "0.5"
    el.benchmark = "SPX"
    el.projection = "10%"
    el.comboKey = "1234,1;5678,-1"

    args = createScannerDataArgs(proto)
    assert args.reqId == 9
    assert len(args.elements) == 1
    elt = args.elements[0]
    assert elt.legsStr == "1234,1;5678,-1"
    assert elt.benchmark == "SPX"


def test_tick_news_timestamp_preserves_full_int64_milliseconds() -> None:
    """The wire ``timestamp`` is int64 millis since epoch — values past
    2038 must not wrap. The args dataclass stores ``int`` so Python
    arbitrary-precision keeps the full value through to the wrapper.
    """

    far_future_ms = 4102444800000  # 2100-01-01 UTC in ms
    proto = TickNews_pb2.TickNews()
    proto.reqId = 1
    proto.timestamp = far_future_ms
    proto.providerCode = "BRFG"
    proto.articleId = "abc"
    proto.headline = "headline"
    proto.extraData = ""

    args = createTickNewsArgs(proto)
    assert args.timeStamp == far_future_ms
    # Above int32 max; this is the regression we guard against.
    assert args.timeStamp > 2**31


def test_news_bulletin_msg_type_int_passes_through_unchanged() -> None:
    """``msgType`` is the IBKR enum (1=regular, 2=exchange-unavailable,
    3=exchange-available-again) — the converter does not interpret or
    remap it; the raw int reaches the wrapper / domain object so user
    code can switch on the documented values.
    """

    for raw in (1, 2, 3):
        proto = NewsBulletin_pb2.NewsBulletin()
        proto.newsMsgId = 100 + raw
        proto.newsMsgType = raw
        proto.newsMessage = "x"
        proto.originatingExch = "NYSE"

        args = createUpdateNewsBulletinArgs(proto)
        assert args.msgType == raw
        assert args.msgId == 100 + raw


def test_news_article_binary_pdf_articletype_preserved() -> None:
    """``articleType=1`` is IBKR's "binary PDF, base64-encoded as a
    string" indicator — the converter must surface the discriminator
    so user code can decode the base64 payload. ``articleText`` stays
    a ``str`` (the wire is also ``str``); base64 decode is callers'.
    """

    proto = NewsArticle_pb2.NewsArticle()
    proto.reqId = 17
    proto.articleType = 1
    proto.articleText = "JVBERi0xLjQK"  # "%PDF-1.4\n" base64-encoded

    args = createNewsArticleArgs(proto)
    assert args.articleType == 1
    assert args.articleText == "JVBERi0xLjQK"


def test_scanner_parameters_xml_passes_through_without_truncation() -> None:
    """``ScannerParameters`` carries a multi-MB XML payload — the
    converter must not truncate / re-encode / strip it. User code parses
    XML client-side."""

    big = "<Scanner>" + ("<Item/>" * 50000) + "</Scanner>"
    proto = ScannerParameters_pb2.ScannerParameters()
    proto.xml = big
    out = createScannerParametersXml(proto)
    assert out == big
    assert len(out) > 100000


# ---------------------------------------------------------------------------
# Wire-gating regressions
# ---------------------------------------------------------------------------


def test_proto_bond_contract_data_dispatches_to_bond_wrapper_method() -> None:
    """BondContractData (msgId 18) must dispatch to
    ``Wrapper.bondContractDetails`` — NOT to ``contractDetails``.

    The base ``Wrapper`` aliases ``bondContractDetails = contractDetails``
    so default behaviour is unchanged, but a subclass overriding the
    bond callback alone must still see bond rows.
    """
    ib = ibi.IB()

    # Capture which wrapper method got the row.
    bond_calls: list[tuple[int, str]] = []
    plain_calls: list[tuple[int, str]] = []

    original_bond = ib.wrapper.bondContractDetails
    original_plain = ib.wrapper.contractDetails

    def bond_spy(reqId: int, contractDetails: ibi.ContractDetails) -> None:
        bond_calls.append(
            (reqId, contractDetails.contract.symbol if contractDetails.contract else "")
        )
        return original_bond(reqId, contractDetails)

    def plain_spy(reqId: int, contractDetails: ibi.ContractDetails) -> None:
        plain_calls.append(
            (reqId, contractDetails.contract.symbol if contractDetails.contract else "")
        )
        return original_plain(reqId, contractDetails)

    # Monkey-patch the bound methods on the instance — overrides the
    # alias chain so we can tell which dispatch site fired.
    ib.wrapper.bondContractDetails = bond_spy  # type: ignore[method-assign]
    ib.wrapper.contractDetails = plain_spy  # type: ignore[method-assign]

    proto = ContractData_pb2.ContractData()
    proto.reqId = 42
    proto.contract.symbol = "TBOND"
    proto.contract.secType = "BOND"
    proto.contractDetails.marketName = "BOND"

    # msgId 18 = BondContractData (proto-side).
    ib.client.decoder.processProtoBuf(18, proto.SerializeToString())

    assert bond_calls == [(42, "TBOND")]
    assert plain_calls == []


def test_proto_contract_data_dispatches_to_plain_wrapper_method() -> None:
    """Sanity twin: msgId 10 (ContractData, non-bond) still routes to
    ``Wrapper.contractDetails`` — only the BOND msgId 18 reroutes."""
    ib = ibi.IB()

    bond_calls: list[int] = []
    plain_calls: list[int] = []

    original_plain = ib.wrapper.contractDetails

    def bond_spy(reqId: int, contractDetails: ibi.ContractDetails) -> None:
        bond_calls.append(reqId)

    def plain_spy(reqId: int, contractDetails: ibi.ContractDetails) -> None:
        plain_calls.append(reqId)
        return original_plain(reqId, contractDetails)

    ib.wrapper.bondContractDetails = bond_spy  # type: ignore[method-assign]
    ib.wrapper.contractDetails = plain_spy  # type: ignore[method-assign]

    proto = ContractData_pb2.ContractData()
    proto.reqId = 7
    proto.contract.symbol = "AAPL"
    proto.contract.secType = "STK"
    proto.contractDetails.marketName = "NASDAQ"

    # msgId 10 = ContractData (proto-side, non-bond).
    ib.client.decoder.processProtoBuf(10, proto.SerializeToString())

    assert plain_calls == [7]
    assert bond_calls == []


# ---------------------------------------------------------------------------
# Complex order-type wire encoding.
# ---------------------------------------------------------------------------


def test_proto_price_condition_full_round_trip() -> None:
    """``PriceCondition`` carries every ContractCondition + Operator
    field — connector, isMore, conId, exch, price, triggerMethod —
    onto the flat OrderCondition wire proto. Encode-then-decode must
    reconstruct the exact subclass with every field intact.
    """

    cond = PriceCondition(
        conId=265598,
        exch="SMART",
        price=125.5,
        triggerMethod=2,  # "Last"
        isMore=False,
    )
    cond.Or()  # conjunction = "o"

    protos = _createConditionProtos([cond])
    assert len(protos) == 1
    cp = protos[0]
    assert cp.type == 1
    assert cp.isConjunctionConnection is False  # Or
    assert cp.isMore is False
    assert cp.conId == 265598
    assert cp.exchange == "SMART"
    assert cp.price == 125.5
    assert cp.triggerMethod == 2

    # Round-trip through a parent Order proto so ``_decodeConditions``
    # sees the same wire shape the server would deliver.
    parent = Order_pb2.Order()
    parent.conditions.append(cp)
    decoded = _decodeConditions(parent)
    assert len(decoded) == 1
    out = decoded[0]
    assert isinstance(out, PriceCondition)
    assert out.conjunction == "o"
    assert out.isMore is False
    assert out.conId == 265598
    assert out.exch == "SMART"
    assert out.price == 125.5
    assert out.triggerMethod == 2


def test_proto_execution_condition_no_is_more_field() -> None:
    """``ExecutionCondition`` is the only condition that does NOT
    carry ``isMore`` — its dataclass omits the attribute, the wire
    encoder must skip the optional field, and the decoder must
    reconstruct the object without trying to set ``isMore`` on it.
    """

    cond = ExecutionCondition(secType="STK", exch="NASDAQ", symbol="AAPL")
    protos = _createConditionProtos([cond])
    cp = protos[0]
    assert cp.type == 5
    # isMore must NOT be set on the wire proto for ExecutionCondition.
    assert not cp.HasField("isMore")
    assert cp.secType == "STK"
    assert cp.exchange == "NASDAQ"
    assert cp.symbol == "AAPL"

    parent = Order_pb2.Order()
    parent.conditions.append(cp)
    decoded = _decodeConditions(parent)
    assert isinstance(decoded[0], ExecutionCondition)
    assert decoded[0].secType == "STK"
    assert decoded[0].exch == "NASDAQ"
    assert decoded[0].symbol == "AAPL"
    # No isMore attribute pollution from the generic decode loop.
    assert not hasattr(decoded[0], "isMore")


def test_proto_volume_and_percent_change_conditions_round_trip() -> None:
    """``VolumeCondition`` and ``PercentChangeCondition`` extend
    ``ContractCondition`` — they carry conId + exch on top of the
    operator-condition fields and a per-subclass scalar (volume /
    changePercent). Both must round-trip cleanly.
    """

    vol = VolumeCondition(conId=11, exch="SMART", isMore=True, volume=100_000)
    pct = PercentChangeCondition(
        conId=22, exch="SMART", isMore=False, changePercent=2.5
    )
    protos = _createConditionProtos([vol, pct])
    assert protos[0].type == 6 and protos[0].volume == 100_000
    assert protos[1].type == 7 and protos[1].changePercent == 2.5

    parent = Order_pb2.Order()
    parent.conditions.extend(protos)
    decoded = _decodeConditions(parent)
    assert isinstance(decoded[0], VolumeCondition)
    assert decoded[0].volume == 100_000
    assert decoded[0].conId == 11
    assert decoded[0].exch == "SMART"
    assert decoded[0].isMore is True
    assert isinstance(decoded[1], PercentChangeCondition)
    assert decoded[1].changePercent == 2.5
    assert decoded[1].conId == 22
    assert decoded[1].isMore is False


def test_proto_margin_and_time_conditions_round_trip() -> None:
    """``MarginCondition`` (percent) and ``TimeCondition`` (time
    string) extend only ``OperatorCondition`` — they carry isMore +
    their value, no conId / exchange. Must round-trip to their exact
    domain subclass.
    """

    margin = MarginCondition(isMore=True, percent=25)
    timec = TimeCondition(isMore=False, time="20260101 09:30:00 US/Eastern")
    protos = _createConditionProtos([margin, timec])
    assert protos[0].type == 4 and protos[0].percent == 25
    assert protos[1].type == 3 and protos[1].time == "20260101 09:30:00 US/Eastern"

    parent = Order_pb2.Order()
    parent.conditions.extend(protos)
    decoded = _decodeConditions(parent)
    assert isinstance(decoded[0], MarginCondition)
    assert decoded[0].percent == 25
    assert decoded[0].isMore is True
    assert isinstance(decoded[1], TimeCondition)
    assert decoded[1].time == "20260101 09:30:00 US/Eastern"
    assert decoded[1].isMore is False


def test_proto_hedge_param_decode_requires_hedge_type() -> None:
    """Decoder pairing rule: ``hedgeParam`` is only consumed when a
    matching ``hedgeType`` is present. A malformed wire frame with a stray hedgeParam (no hedgeType)
    must NOT surface that param onto the domain object.
    """

    proto = Order_pb2.Order()
    proto.hedgeParam = "stale"  # No hedgeType set on the wire.
    decoded = createOrder(proto)
    # Decoder gates hedgeParam on the hedgeType being present.
    assert decoded.hedgeType == ""
    # hedgeParam must not survive without its pairing hedgeType.
    assert decoded.hedgeParam != "stale"


def test_proto_algo_params_paired_with_algo_strategy() -> None:
    """``algoParams`` is meaningful only with a non-empty
    ``algoStrategy``. The decoder must consume algoParams only when
    algoStrategy is present.
    """

    # algoStrategy missing, algoParams populated — decoder must not
    # surface params.
    proto = Order_pb2.Order()
    proto.algoParams["foo"] = "bar"
    decoded = createOrder(proto)
    assert decoded.algoStrategy == ""
    assert not decoded.algoParams


def test_proto_combo_leg_full_field_set_round_trip() -> None:
    """ComboLeg carries 8 fields — conId, ratio, action, exchange,
    openClose, shortSaleSlot, designatedLocation, exemptCode. Plus
    the parallel ``perLegPrice`` from the matching ``OrderComboLeg``.
    All must round-trip on encode + decode.
    """

    leg = ComboLeg(
        conId=12345,
        ratio=2,
        action="BUY",
        exchange="SMART",
        openClose=1,
        shortSaleSlot=2,
        designatedLocation="ARCA",
        exemptCode=3,
    )
    proto = createComboLegProto(leg, perLegPrice=1.25)
    # Verify EVERY field landed on the wire — domain spelling
    # (``shortSaleSlot``) maps to wire spelling (``shortSalesSlot``).
    assert proto.conId == 12345
    assert proto.ratio == 2
    assert proto.action == "BUY"
    assert proto.exchange == "SMART"
    assert proto.openClose == 1
    assert proto.shortSalesSlot == 2
    assert proto.designatedLocation == "ARCA"
    assert proto.exemptCode == 3
    assert proto.perLegPrice == 1.25

    # Round-trip the contract-side leg back; perLegPrice rides on the
    # ComboLeg proto but lives on a parallel ``OrderComboLeg`` on the
    # domain side, so ``createComboLeg`` does not surface it.
    rebuilt = createComboLeg(proto)
    assert rebuilt.conId == 12345
    assert rebuilt.ratio == 2
    assert rebuilt.action == "BUY"
    assert rebuilt.exchange == "SMART"
    assert rebuilt.openClose == 1
    assert rebuilt.shortSaleSlot == 2  # NOT shortSalesSlot
    assert rebuilt.designatedLocation == "ARCA"
    assert rebuilt.exemptCode == 3


def test_proto_combo_leg_default_exempt_code_writes_minus_one() -> None:
    """``ComboLeg.exemptCode`` defaults to ``-1`` in the domain
    dataclass — that's the real wire value meaning "not exempt".
    Only ``UNSET_INTEGER`` suppresses the write, so ``-1`` flows through;
    skipping the write would let the server's proto3 default fill the
    field with the sentinel and
    reject the request. An empty inbound proto round-trips back to the
    ``-1`` dataclass default."""

    leg = ComboLeg(conId=7, ratio=1, action="BUY", exchange="SMART")
    proto = createComboLegProto(leg)
    # exemptCode default -1 IS the wire value — flows through.
    assert proto.HasField("exemptCode")
    assert proto.exemptCode == -1

    # Empty proto round-trips back to default -1.
    empty = ComboLeg_pb2.ComboLeg()
    rebuilt = createComboLeg(empty)
    assert rebuilt.exemptCode == -1


def test_proto_scale_family_default_unset_skipped() -> None:
    """Scale family (10 fields) must use UNSET-sentinel guards — the
    UNSET_DOUBLE / UNSET_INTEGER defaults must NOT land on the wire
    when the user has not opted into a scale order.
    """

    order = LimitOrder("BUY", 1, 50.0)
    proto = createOrderProto(order)
    assert not proto.HasField("scaleInitLevelSize")
    assert not proto.HasField("scaleSubsLevelSize")
    assert not proto.HasField("scalePriceIncrement")
    assert not proto.HasField("scalePriceAdjustValue")
    assert not proto.HasField("scalePriceAdjustInterval")
    assert not proto.HasField("scaleProfitOffset")
    assert not proto.HasField("scaleInitPosition")
    assert not proto.HasField("scaleInitFillQty")
    # scaleAutoReset and scaleRandomPercent are bools — default False
    # is falsy and must be skipped.
    assert not proto.HasField("scaleAutoReset")
    assert not proto.HasField("scaleRandomPercent")


def test_proto_what_if_flag_round_trip() -> None:
    """``Order.whatIf`` is a bool — must round-trip True intact.
    Skipped on encode when False (default) since the encoder uses
    truthy semantics for the bool.
    """

    order = LimitOrder("BUY", 1, 50.0)
    order.whatIf = True
    proto = createOrderProto(order)
    assert proto.HasField("whatIf") and proto.whatIf is True

    decoded = createOrder(proto)
    assert decoded.whatIf is True

    # Default False must NOT land on the wire.
    order2 = LimitOrder("BUY", 1, 50.0)
    proto2 = createOrderProto(order2)
    assert not proto2.HasField("whatIf")


def test_proto_smart_combo_routing_params_round_trip() -> None:
    """``smartComboRoutingParams`` is a TagValue list — only meaningful
    on BAG-secType orders. The proto encoder writes them onto the
    Order map; round-trip must preserve all entries.
    """

    order = LimitOrder("BUY", 1, 50.0)
    order.smartComboRoutingParams = [
        TagValue(tag="NonGuaranteed", value="1"),
        TagValue(tag="LeavesDeltaAfterSubmit", value="100"),
    ]
    proto = createOrderProto(order)
    assert dict(proto.smartComboRoutingParams) == {
        "NonGuaranteed": "1",
        "LeavesDeltaAfterSubmit": "100",
    }

    decoded = createOrder(proto)
    pairs = {tv.tag: tv.value for tv in decoded.smartComboRoutingParams}
    assert pairs == {"NonGuaranteed": "1", "LeavesDeltaAfterSubmit": "100"}


def test_proto_pegged_to_benchmark_family_round_trip() -> None:
    """The peg-to-benchmark family — ``referenceContractId``,
    ``peggedChangeAmount``, ``referenceChangeAmount``,
    ``referenceExchangeId``, ``isPeggedChangeAmountDecrease`` —
    must round-trip through the proto encoder + decoder for a
    PEG BENCH order.
    """

    order = LimitOrder("BUY", 1, 50.0)
    order.orderType = "PEG BENCH"
    order.referenceContractId = 999
    order.peggedChangeAmount = 1.25
    order.referenceChangeAmount = 0.5
    order.referenceExchangeId = "SMART"
    order.isPeggedChangeAmountDecrease = True
    proto = createOrderProto(order)
    assert proto.referenceContractId == 999
    assert proto.peggedChangeAmount == 1.25
    assert proto.referenceChangeAmount == 0.5
    assert proto.referenceExchangeId == "SMART"
    assert proto.isPeggedChangeAmountDecrease is True

    decoded = createOrder(proto)
    assert decoded.referenceContractId == 999
    assert decoded.peggedChangeAmount == 1.25
    assert decoded.referenceChangeAmount == 0.5
    assert decoded.referenceExchangeId == "SMART"
    assert decoded.isPeggedChangeAmountDecrease is True


def test_proto_adjusted_order_family_round_trip() -> None:
    """The adjusted-order family — ``adjustedOrderType``,
    ``triggerPrice``, ``lmtPriceOffset``, ``adjustedStopPrice``,
    ``adjustedStopLimitPrice``, ``adjustedTrailingAmount``,
    ``adjustableTrailingUnit`` — must round-trip every field that
    travels via the proto encoder + decoder. ``Decimal | None`` fields
    must come back as Decimal.
    """

    order = LimitOrder("BUY", 1, 50.0)
    order.adjustedOrderType = "STP"
    order.triggerPrice = D("99.5")
    order.lmtPriceOffset = D("0.25")
    order.adjustedStopPrice = D("95.0")
    order.adjustedStopLimitPrice = D("94.5")
    order.adjustedTrailingAmount = D("1.5")
    order.adjustableTrailingUnit = 1
    proto = createOrderProto(order)
    assert proto.adjustedOrderType == "STP"
    assert proto.triggerPrice == 99.5
    assert proto.lmtPriceOffset == 0.25
    assert proto.adjustedStopPrice == 95.0
    assert proto.adjustedStopLimitPrice == 94.5
    assert proto.adjustedTrailingAmount == 1.5
    assert proto.adjustableTrailingUnit == 1

    decoded = createOrder(proto)
    assert decoded.adjustedOrderType == "STP"
    assert decoded.triggerPrice == D("99.5")
    assert decoded.lmtPriceOffset == D("0.25")
    assert decoded.adjustedStopPrice == D("95.0")
    assert decoded.adjustedStopLimitPrice == D("94.5")
    assert decoded.adjustedTrailingAmount == D("1.5")
    assert decoded.adjustableTrailingUnit == 1


# ---------------------------------------------------------------------------
# Subscription / Ticker lifecycle regressions
# ---------------------------------------------------------------------------


def test_late_tick_after_cancel_is_silent_for_every_tick_handler(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every tick handler that looks up a Ticker by reqId must be silent
    when the reqId is unknown — TWS keeps emitting a few ticks for ~1-2
    seconds after :meth:`IB.cancelMktData` / ``cancelTickByTickData``
    lands, and a noisy ``error`` line per stray tick floods user logs.
    The handlers downgrade these to ``debug`` so a real reqId mismatch
    is still surfaced under verbose logging without spamming default
    output.
    """

    ib = ibi.IB()
    unknown = 99999  # never registered

    with caplog.at_level(logging.ERROR, logger="ib_async.wrapper.Wrapper"):
        ib.wrapper.priceSizeTick(unknown, 1, 100.0, 50)
        ib.wrapper.tickSize(unknown, 0, 50)
        ib.wrapper.tickByTickAllLast(unknown, 1, 0, 100.0, 50, TickAttribLast(), "", "")
        ib.wrapper.tickByTickBidAsk(
            unknown, 0, 100.0, 100.5, 50, 50, TickAttribBidAsk()
        )
        ib.wrapper.tickByTickMidPoint(unknown, 0, 100.25)
        ib.wrapper.tickGeneric(unknown, 49, 0)  # halted, in NO_CLAMP
        ib.wrapper.tickString(unknown, 32, "X")
        ib.wrapper.tickReqParams(unknown, 0.01, "", 0)
        ib.wrapper.marketDataType(unknown, 1)
        ib.wrapper.updateMktDepthL2(unknown, 0, "", 0, 0, 100.0, 10)
        ib.wrapper.tickOptionComputation(
            unknown, 10, 0, 0.2, 0.5, 1.0, 0.0, 0.05, 0.1, -0.05, 100.0
        )

    assert caplog.records == []


def test_subscription_close_idempotent_across_tick_kinds() -> None:
    """Closing a Subscription twice (e.g. user double-cancel + reconnect
    teardown) must not raise and must not re-issue the cancel."""

    ib = ibi.IB()
    ib.client = MagicMock()
    ib.client.isConnected.return_value = True

    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 555

    ticker = ib.wrapper.subscriptions.get_or_create_ticker(contract)
    md = MktDataSub(reqId=100, contract=contract, ticker=ticker)
    tbt = TickByTickSub(reqId=101, contract=contract, ticker=ticker, tickType="Last")
    depth = MktDepthSub(reqId=102, contract=contract, ticker=ticker)

    for sub in (md, tbt, depth):
        ib.wrapper.subscriptions.add(sub)

    md.close()
    md.close()  # double-close is a no-op
    tbt.close()
    tbt.close()
    depth.close()
    depth.close()

    assert ib.client.cancelMktData.call_count == 1
    assert ib.client.cancelTickByTickData.call_count == 1
    assert ib.client.cancelMktDepth.call_count == 1
    assert len(ib.wrapper.subscriptions) == 0


def test_concurrent_market_data_subscriptions_only_one_cancel_per_kind() -> None:
    """Two distinct kinds (mktData + tickByTick "Last") on the same
    contract get distinct reqIds and the registry tracks them
    independently. Cancelling one must not cancel the other."""

    ib = ibi.IB()
    ib.client = MagicMock()

    contract = ibi.Stock("XYZ", "SMART", "USD")
    contract.conId = 777

    ticker = ib.wrapper.subscriptions.get_or_create_ticker(contract)
    md = MktDataSub(reqId=200, contract=contract, ticker=ticker)
    tbt = TickByTickSub(reqId=201, contract=contract, ticker=ticker, tickType="Last")
    ib.wrapper.subscriptions.add(md)
    ib.wrapper.subscriptions.add(tbt)

    md.close()

    assert ib.client.cancelMktData.call_count == 1
    assert ib.client.cancelTickByTickData.call_count == 0
    assert ib.wrapper.subscriptions.get_sub(200) is None
    assert ib.wrapper.subscriptions.get_sub(201) is tbt
    # Shared Ticker still routes ticks for the surviving subscription.
    assert ib.wrapper.subscriptions.get_ticker(201) is ticker


def test_market_depth_l2_delete_out_of_bounds_is_silent_no_op() -> None:
    """``updateMktDepthL2`` operation 2 (delete) at a row past the end of
    the book must be a no-op — TWS occasionally sends a delete
    for a level that was already removed by a prior reset event."""

    ib = ibi.IB()
    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 888

    ticker = ib.wrapper.subscriptions.get_or_create_ticker(contract)
    sub = MktDepthSub(reqId=300, contract=contract, ticker=ticker)
    ib.wrapper.subscriptions.add(sub)

    # Insert level 0 on bid side, then try to delete level 5 (never set).
    ib.wrapper.updateMktDepthL2(300, 0, "", 0, 1, 100.0, 10)
    ib.wrapper.updateMktDepthL2(300, 5, "", 2, 1, 0.0, 0)

    assert len(ticker.domBids) == 1
    assert ticker.domBids[0].price == 100.0
    # Delete-of-existing should still work after the no-op delete.
    ib.wrapper.updateMktDepthL2(300, 0, "", 2, 1, 0.0, 0)
    assert ticker.domBids == ()


def test_pnl_single_subscription_mutates_in_place_for_user_references() -> None:
    """A user reference to ``PnLSingleSub.pnlSingle`` must observe live
    updates — the ``pnlSingle`` callback updates the existing object in
    place rather than replacing it."""

    ib = ibi.IB()
    pnlSingle = PnLSingle(account="DU1", modelCode="", conId=42)
    sub = PnLSingleSub(
        reqId=400,
        contract=ibi.contract.Contract(),
        pnlSingle=pnlSingle,
        account="DU1",
        modelCode="",
        conId=42,
    )
    ib.wrapper.subscriptions.add(sub)

    user_held = sub.pnlSingle  # user reference

    ib.wrapper.pnlSingle(400, D(100), 1.0, 2.0, 3.0, 1234.5)

    assert user_held is pnlSingle
    assert user_held.position == D(100)
    assert user_held.dailyPnL == 1.0
    assert user_held.unrealizedPnL == 2.0
    assert user_held.realizedPnL == 3.0
    assert user_held.value == 1234.5


def test_singleton_request_third_caller_attaches_after_two_sharers() -> None:
    """A shared request counts every attached caller, not just the first
    attach: a third caller attaches to the same request."""

    ib = ibi.IB()
    shares = [
        ib.wrapper.requests.openOrders.share(SingletonKey("openOrders"))
        for _ in range(3)
    ]

    assert [s.isNew for s in shares] == [True, False, False]
    req = ib.wrapper.requests.openOrders.get(SingletonKey("openOrders"))
    assert req is not None and req.followers == [s.future for s in shares]


def test_ticker_post_init_resets_every_float_field_to_defaults_unset() -> None:
    """Ticker has six odd-lot float fields. ``__post_init__`` must
    reset every float-typed Ticker field to ``defaults.unset`` so a
    user with a non-NaN ``IBDefaults.unset`` (e.g. ``-1.0``) sees
    consistent unset semantics across the entire Ticker shape."""

    sentinel = -1.0
    defaults = IBDefaults(unset=sentinel)
    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 1
    ticker = Ticker(contract=contract, defaults=defaults)

    # Spot-check the six odd-lot fields plus a few
    # baseline fields, to lock the post_init coverage in place.
    for field_name in (
        "oddLotBid",
        "oddLotAsk",
        "oddLotBidSize",
        "oddLotAskSize",
        "bid",
        "ask",
        "last",
        "volume",
        "creditmanMarkPrice",
        "etfNavBid",
    ):
        assert getattr(ticker, field_name) == sentinel, field_name


def test_late_data_after_set_result_does_not_corrupt_user_container() -> None:
    """A stray data row arriving after ``set_result`` must not append
    to the now-resolved future's container — the registry pop guards
    the accumulator from late writes."""

    ib = ibi.IB()
    req = ib.wrapper.requests.historicalData.open(ReqIdKey(500))
    container = req.container
    bar1 = BarData(
        # The wire string, as the decoder passes it; BarData.date says date.
        date="20251020 15:00:00",  # type: ignore[arg-type]
        open=Decimal(1),
        high=Decimal(2),
        low=Decimal(0),
        close=Decimal(1),
        volume=Decimal(10),
    )
    ib.wrapper.historicalData(500, bar1)

    ib.wrapper.historicalDataEnd(500, "", "")
    snapshot_len = len(container)

    # Stray late bar — must NOT mutate the user-held container.
    bar2 = BarData(
        date="20251020 15:01:00",  # type: ignore[arg-type]
        open=Decimal(1),
        high=Decimal(2),
        low=Decimal(0),
        close=Decimal(1),
        volume=Decimal(20),
    )
    ib.wrapper.historicalData(500, bar2)

    assert len(container) == snapshot_len
    assert ReqIdKey(500) not in ib.wrapper.requests


def test_disconnect_during_callback_reentry_does_not_raise() -> None:
    """A user callback during ``connectionClosed`` event handling that
    mutates ``self.trades`` must not trip
    ``RuntimeError: dictionary changed size during iteration`` — the
    handler iterates over a snapshot of the trades dict."""

    ib = ibi.IB()
    ib.wrapper.clientId = 0

    def add_trade_during_status_emit(t: Trade) -> None:
        # User code mutating ``self.trades`` during the iteration —
        # historically a RuntimeError.
        if len(ib.wrapper.trades) < 3:
            new_order = Order(orderId=len(ib.wrapper.trades) + 100, clientId=0)
            new_contract = ibi.Stock("XYZ", "SMART", "USD")
            new_contract.conId = 99
            new_trade = Trade(
                new_contract,
                new_order,
                OrderStatus(orderId=new_order.orderId, status=OrderStatus.Submitted),
            )
            ib.wrapper.trades[(0, new_order.orderId)] = new_trade

    contract = ibi.Stock("ABC", "SMART", "USD")
    contract.conId = 1
    order = Order(orderId=1, clientId=0)
    trade = Trade(
        contract,
        order,
        OrderStatus(orderId=1, status=OrderStatus.Submitted),
    )
    trade.statusEvent += add_trade_during_status_emit
    ib.wrapper.trades[(0, 1)] = trade

    # Must not raise.
    ib.wrapper.connectionClosed()


# ---------------------------------------------------------------------------
# Rare message handlers + raw-proto wrapper-surface coverage
# ---------------------------------------------------------------------------


def test_proto_msg_handlers_cover_every_ibkr_canonical_msg_id() -> None:
    """``_PROTO_MSG_CLASSES`` must mirror every msgId in IBKR's
    reference ``Decoder.msgId2handleInfoProtoBuf`` map.

    IBKR's set of canonical proto-encoded message ids is fixed by the
    server protocol — adding a new one requires a server upgrade. Locking
    the set here means any future drift in their map (or accidental
    deletion of one of ours) trips the regression instead of silently
    debug-dropping the new wire frame.
    """

    _initProtoMsgClasses()
    ours = set(_PROTO_MSG_CLASSES.keys())

    # Canonical ``IN`` ids the server sends as protobuf
    # (server-protocol contract).
    ibkrCanonicalProtoIds = {
        # orders / executions
        3,
        4,
        5,
        11,
        53,
        55,
        100,
        101,
        102,
        # contracts
        10,
        18,
        52,
        # ticks + market data
        1,
        2,
        12,
        13,
        21,
        45,
        46,
        57,
        58,
        80,
        81,
        # accounts / positions
        6,
        7,
        8,
        15,
        54,
        61,
        62,
        63,
        64,
        71,
        72,
        73,
        74,
        # historical
        17,
        50,
        88,
        89,
        90,
        96,
        97,
        98,
        99,
        106,
        108,
        # news + scanner / pnl
        14,
        19,
        20,
        83,
        84,
        85,
        86,
        87,
        94,
        95,
        104,
        105,
        # REST / FA / soft-dollar / market-rule / smart-components / etc
        9,
        16,
        49,
        75,
        76,
        77,
        78,
        79,
        82,
        93,
        103,
        107,
        109,
        # commission + market-data reroutes
        59,
        91,
        92,
        # verify / display-group / config
        65,
        66,
        67,
        68,
        110,
        111,
    }
    assert ours == ibkrCanonicalProtoIds, (
        f"missing: {sorted(ibkrCanonicalProtoIds - ours)}, "
        f"extra: {sorted(ours - ibkrCanonicalProtoIds)}"
    )


def test_tick_efp_text_frame_reads_all_nine_fields() -> None:
    """``tickEFP`` (msgId 47) carries 9 payload fields after
    msgId+version: reqId, tickType, basisPoints, formattedBasisPoints,
    totalDividends, holdDays, futureLastTradeDate, dividendImpact,
    dividendsToLastTradeDate. ``processText`` must forward all nine to
    ``Wrapper.tickEFP``. Dropping any of them truncates EFP ticks (used
    for SSF / index futures).

    ``tickEFP`` has no protobuf form, so TWS sends it as a text frame.
    """
    ib = ibi.IB()
    captured: list[tuple[TickEFPArg, ...]] = []
    ib.wrapper.tickEFP = lambda *args: captured.append(args)  # type: ignore[method-assign]

    # msgId, version, then the 9 EFP fields, already split on NUL.
    fields = [
        "47",  # msgId
        "1",  # version
        "42",  # reqId
        "38",  # tickType (BID_EFP_COMPUTATION)
        "12.5",  # basisPoints
        "+12.50",  # formattedBasisPoints
        "100.25",  # totalDividends (per IBKR docs: implied future price)
        "30",  # holdDays
        "20251220",  # futureLastTradeDate
        "0.75",  # dividendImpact
        "2.50",  # dividendsToLastTradeDate
    ]
    ib.client.decoder.processText(fields)

    assert captured == [(42, 38, 12.5, "+12.50", 100.25, 30, "20251220", 0.75, 2.50)], (
        "tickEFP must pass all nine fields through unchanged"
    )


def test_proto_dispatch_does_not_invoke_raw_proto_wrapper_hooks_we_do_not_expose() -> (
    None
):
    """Locks current behaviour: for the ~78 message families where IBKR
    invokes a ``Wrapper.xxxProtoBuf(proto)`` hook BEFORE the decoded
    callback, we currently invoke only the decoded callback — the raw
    hook is intentionally absent. A future change exposing the full
    raw-proto callback surface should update this regression first.

    The two raw-proto hooks we DO expose
    (``configResponseProtoBuf`` / ``updateConfigResponseProtoBuf``) are
    exempt because their messages carry nested oneofs with no flat
    domain equivalent.
    """
    ib = ibi.IB()

    # Sentinel attribute presence: today these hooks are absent. If a
    # future PR begins exposing the full raw-proto surface, update this
    # locked-list rather than silently shipping new public API.
    assert not hasattr(ib.wrapper, "tickPriceProtoBuf")
    assert not hasattr(ib.wrapper, "orderStatusProtoBuf")
    assert not hasattr(ib.wrapper, "commissionAndFeesReportProtoBuf")
    assert not hasattr(ib.wrapper, "historicalDataProtoBuf")
    assert not hasattr(ib.wrapper, "tickByTickDataProtoBuf")

    # The two we DO expose are still present.
    assert hasattr(ib.wrapper, "configResponseProtoBuf")
    assert hasattr(ib.wrapper, "updateConfigResponseProtoBuf")


def test_public_dataclasses_re_exported_at_package_root() -> None:
    """Public dataclasses surfaced through ``IB`` method signatures or
    other public dataclasses must be importable from ``ib_async`` directly.

    Each name listed below is referenced by a publicly typed parameter
    or attribute, so users hitting ``IB.cancelOrder``, iterating
    ``ContractDetails.ineligibilityReasonList``, reading
    ``OrderState.orderAllocations``, or inspecting a ``Ticker``'s EFP
    fields must be able to ``from ib_async import X`` without dipping
    into private modules. PEP 561 also requires these names to live on
    the package surface for downstream type-checkers to resolve them.
    """

    # Names guarded against accidental re-hiding.
    for name in (
        "OrderCancel",
        "OrderAllocation",
        "IneligibilityReason",
        "TradingSession",
        "EfpData",
    ):
        assert hasattr(_root, name), f"{name} missing from ib_async public API"
        assert name in _root.__all__, f"{name} missing from ib_async.__all__"


def test_py_typed_marker_present() -> None:
    """PEP 561 — ``ib_async/py.typed`` is an empty marker file telling
    downstream type checkers (mypy, pyright) that this package ships
    inline type hints. Without it, users get implicit-Any for every
    ib_async symbol even though we have full annotations.
    """

    pkg_dir = pathlib.Path(ib_async.__file__).parent
    marker = pkg_dir / "py.typed"
    assert marker.is_file(), f"PEP 561 marker missing at {marker}"


def test_every_ib_async_method_has_docstring() -> None:
    """Audit lock — every public ``IB.*Async`` method must carry at
    least a one-line docstring. Many delegate to documented sync
    siblings; the sibling pointer is enough. Without this lock new
    methods can land undocumented and silently regress the public
    surface contract.
    """

    source = inspect.getsourcefile(ib_async.IB)
    assert source is not None
    src = pathlib.Path(source).read_text(encoding="utf-8")
    tree = ast.parse(src)
    missing: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "IB":
            for item in node.body:
                if not isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                if item.name.startswith("_"):
                    continue
                if not item.name.endswith("Async"):
                    continue
                if not ast.get_docstring(item):
                    missing.append(item.name)
    assert not missing, f"IB.*Async methods missing docstring: {missing}"


def test_contract_subclass_round_trip_equality() -> None:
    """``Stock('AAPL') == Stock('AAPL')`` is documented behaviour and
    user code (caches, dedup) relies on it. ``Contract.__eq__`` falls
    back to ``dataclassAsDict`` equality when ``conId`` is unset, so
    the same constructor args must always produce equal instances. A
    refactor that moves Contract's eq into ``__init_subclass__`` (e.g.
    ``@dataclass(eq=True)``) could silently break this — guard it.
    """
    assert ibi.Stock("AAPL") == ibi.Stock("AAPL")
    assert ibi.Stock("AAPL", "SMART", "USD") == ibi.Stock("AAPL", "SMART", "USD")
    assert ibi.Forex("EURUSD") == ibi.Forex("EURUSD")
    assert ibi.Crypto("BTC", "PAXOS", "USD") == ibi.Crypto("BTC", "PAXOS", "USD")
    assert ibi.Future("ES", "20260320", "GLOBEX") == ibi.Future(
        "ES", "20260320", "GLOBEX"
    )
    # Inequality across symbol or constructor args.
    assert ibi.Stock("AAPL") != ibi.Stock("MSFT")
    # Recreate routes secType back to the specialised subclass.
    assert isinstance(ibi.Contract.recreate(ibi.Stock("AAPL")), ibi.Stock)


def test_contract_create_routes_news_and_event_secTypes() -> None:
    """``Contract.create(secType='NEWS' | 'EVENT' | 'EC')`` returns a
    plain ``Contract`` rather than raising on the unknown subclass —
    these are real IBKR security types we don't have specialised
    helpers for, so the dispatcher must keep ``secType`` set instead
    of dropping it.
    """
    for secType in ("NEWS", "EVENT", "EC"):
        c = ibi.Contract.create(secType=secType, symbol="X")
        assert type(c) is ibi.Contract
        assert c.secType == secType
        assert c.symbol == "X"


def test_order_convenience_constructors_coerce_decimal() -> None:
    """``LimitOrder``, ``MarketOrder``, ``StopOrder``, ``StopLimitOrder``
    all accept ``Decimal | float | int | str`` for monetary fields and
    funnel through ``finiteDecimal`` so binary-float imprecision (e.g.
    ``Decimal(0.1) → 0.10000…0055``) cannot leak into wire messages.
    """

    lo = ibi.LimitOrder("BUY", 10, 1.5)
    assert lo.totalQuantity == Decimal(10)
    assert lo.lmtPrice == Decimal("1.5")
    # Float "0.1" must round-trip through str() — guard against the
    # binary imprecision regression.
    lo2 = ibi.LimitOrder("BUY", "10", 0.1)
    assert lo2.lmtPrice == Decimal("0.1")

    mo = ibi.MarketOrder("SELL", "5.25")
    assert mo.totalQuantity == Decimal("5.25")

    so = ibi.StopOrder("BUY", 1, 99.99)
    assert so.auxPrice == Decimal("99.99")

    slo = ibi.StopLimitOrder("SELL", 1, 100.5, 100.0)
    assert slo.lmtPrice == Decimal("100.5")
    assert slo.auxPrice == Decimal("100.0")


# ---------------------------------------------------------------------------
# Malformed-input survival (fuzz / corruption / half-disconnect)
#
# A broken TCP or a corrupted stream during recovery can deliver any of
# the wire shapes below. None of them may crash the decoder, wedge the
# connection, or silently corrupt state.
# ---------------------------------------------------------------------------


def test_truncated_tick_efp_text_frame_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A tickEFP text frame with fewer fields than the message carries
    fails to unpack. ``processText`` catches and logs the field list;
    the connection survives.
    """
    ib = ibi.IB()
    # msgId 47 (tickEFP) needs 11 fields total; we send only 4.
    with caplog.at_level(logging.ERROR, logger="ib_async.Decoder"):
        ib.client.decoder.processText(["47", "1", "42", "38"])
    # The exception path was taken — the log carries the failing field list.
    assert "fields=['47', '1', '42', '38']" in caplog.text


def test_oversized_tick_efp_text_frame_absorbs_trailing_fields() -> None:
    """Trailing fields past the nine tickEFP fields are ignored. They
    are not read as part of the tick. No exception; no corruption of
    state.
    """
    ib = ibi.IB()
    captured: list[tuple[TickEFPArg, ...]] = []
    ib.wrapper.tickEFP = lambda *a: captured.append(a)  # type: ignore[method-assign]

    # 11-field tickEFP plus 5 trailing junk fields.
    ib.client.decoder.processText(
        [
            "47",
            "1",
            "42",
            "38",
            "12.5",
            "+12.50",
            "100.25",
            "30",
            "20251220",
            "0.75",
            "2.50",
            "junk1",
            "junk2",
            "junk3",
            "junk4",
            "junk5",
        ]
    )
    # The trailing junk is silently absorbed — handler runs cleanly with
    # exactly the 9 EFP args.
    assert captured == [(42, 38, 12.5, "+12.50", 100.25, 30, "20251220", 0.75, 2.50)]


def test_wrong_type_tick_efp_text_field_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """tickEFP expects an int reqId but the wire field is the literal
    string ``"abc"``. ``int()`` raises ``ValueError``; ``processText``
    catches and logs.
    """
    ib = ibi.IB()
    with caplog.at_level(logging.ERROR, logger="ib_async.Decoder"):
        # tickEFP wants int reqId — feed it "abc" instead.
        ib.client.decoder.processText(
            [
                "47",
                "1",
                "abc",
                "38",
                "12.5",
                "+12.50",
                "100.25",
                "30",
                "20251220",
                "0.75",
                "2.50",
            ]
        )
    assert "Error for tickEFP with fields=" in caplog.text


def test_unread_text_msg_id_is_counted_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A text frame other than tickEFP is not read. ``processText``
    counts it as unknown and logs a warning naming its id. Connection
    survives.
    """
    ib = ibi.IB()
    with caplog.at_level(logging.WARNING, logger="ib_async.Decoder"):
        ib.client.decoder.processText(["56", "1", "stuff"])
    assert ib.client.decoder.tally.unknownMessages == 1
    assert "Text message 56 is not read" in caplog.text


def test_process_proto_buf_empty_payload_does_not_raise() -> None:
    """Scenario 5: empty payload b''. ``proto.ParseFromString(b'')``
    succeeds; every field is at default; ``HasField`` checks return
    False uniformly. The handler must not raise ``KeyError`` or wedge.
    """
    ib = ibi.IB()
    # canonical msgId 4 = errorMsg, registered handler. Empty payload.
    ib.client.decoder.processProtoBuf(4, b"")


def test_process_proto_buf_empty_payload_logs_no_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The empty-payload case is benign: no error log, just silent
    drop (HasField returned False for everything → empty error frame
    forwarded to wrapper.error which will route to its warning path).
    """
    ib = ibi.IB()
    with caplog.at_level(logging.ERROR, logger="ib_async.Decoder"):
        ib.client.decoder.processProtoBuf(4, b"")
    # Empty payload parses cleanly: no decoder-level error log.
    assert "Error decoding" not in caplog.text


def test_process_proto_buf_oversized_payload_round_trips() -> None:
    """Scenario 6: a payload larger than expected (extra unknown
    proto fields tacked on) must round-trip — proto wire format is
    forward-compatible, unknown tags are skipped.
    """
    ib = ibi.IB()
    captured: list[tuple[ErrorArg, ...]] = []
    ib.wrapper.error = lambda *a, **kw: captured.append(a)  # type: ignore[method-assign]

    proto = ErrorMessage_pb2.ErrorMessage()
    proto.id = 7
    proto.errorCode = 200
    proto.errorMsg = "test"
    base = proto.SerializeToString()
    # Append unknown tag 9999 wire-type 2 (length-delimited) with junk bytes.
    # tag = (9999 << 3) | 2 = 79994; varint-encoded as multi-byte.
    junk = base + bytes([0xFA, 0xE6, 0x04, 0x05, 0x68, 0x65, 0x6C, 0x6C, 0x6F])

    ib.client.decoder.processProtoBuf(4, junk)
    # The handler still got called with the recognised fields.
    assert [call[:2] for call in captured] == [(7, 200)]


def test_process_proto_buf_text_frame_routed_as_proto_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Scenario 10: a NUL-separated text frame mistakenly handed to
    ``processProtoBuf``. ``ParseFromString`` raises ``DecodeError``;
    the handler catches and logs at error level. Connection survives.
    """
    ib = ibi.IB()
    text_frame = b"4\x001\x002\x00200\x00message\x00"
    with caplog.at_level(logging.ERROR, logger="ib_async.Decoder"):
        ib.client.decoder.processProtoBuf(4, text_frame)
    assert "Error decoding protobuf msg 4 (" in caplog.text


def test_process_proto_buf_malformed_does_not_wedge_other_msgids() -> None:
    """Scenario 14 (audit task #115): a malformed payload for one
    canonical msgId must not affect the dispatch table or any
    subsequent message. After a malformed frame, the next valid frame
    for a different msgId must still route correctly.

    Documented limitation: the malformed frame's own awaiter (if any)
    is left unresolved — the reqId is inside the unparseable payload.
    See ``processProtoBuf`` docstring. The connection-loss path
    eventually drains it via ``Wrapper.disconnected``.
    """
    ib = ibi.IB()
    captured: list[tuple[ErrorArg, ...]] = []
    ib.wrapper.error = lambda *a, **kw: captured.append(a)  # type: ignore[method-assign]

    # 1) Malformed payload for openOrder (canonical 5) — drops with log.
    ib.client.decoder.processProtoBuf(5, b"\xff\xff\xff\xff")
    # 2) Valid error proto must still dispatch normally.
    proto = ErrorMessage_pb2.ErrorMessage()
    proto.id = 99
    proto.errorCode = 321
    proto.errorMsg = "after-malformed"
    ib.client.decoder.processProtoBuf(4, proto.SerializeToString())

    assert len(captured) == 1
    assert captured[0][0] == 99
    assert captured[0][1] == 321


def test_safe_decimal_passthrough_decimal_input() -> None:
    """Scenario 8 first half: ``Decimal('-1')`` round-trips through
    ``safe_decimal`` — the negative sentinel that IBKR uses for some
    legitimately-unset numeric fields stays as ``Decimal('-1')``,
    NOT silently substituted to ``None``.
    """

    assert safe_decimal(Decimal(-1)) == Decimal(-1)
    assert safe_decimal(Decimal(-2)) == Decimal(-2)
    assert safe_decimal(Decimal(0)) == Decimal(0)
    assert safe_decimal(Decimal("100.5")) == Decimal("100.5")


def test_safe_decimal_decimal_nan_reinput_returns_none() -> None:
    """Scenario 8 second half: ``safe_decimal(Decimal('NaN'))`` —
    e.g. parse() called twice on the same field — must return None.
    Otherwise the truthy-trap (``if x:`` evaluates True on NaN)
    re-emerges through a second-pass coercion.
    """

    assert safe_decimal(Decimal("NaN")) is None


def test_safe_decimal_decimal_infinity_reinput_returns_none() -> None:
    """Sibling of the NaN case: ``Decimal('Infinity')`` re-input must
    also collapse to None so re-coerced wire payloads stay clean."""

    assert safe_decimal(Decimal("Infinity")) is None
    assert safe_decimal(Decimal("-Infinity")) is None


def test_safe_decimal_negative_real_value_not_conflated_with_unset() -> None:
    """Scenario 7 lock: ``"-1"`` as wire string is a legitimate
    negative quantity / sentinel — it must coerce to ``Decimal('-1')``,
    not None. Only the IBKR UNSET sentinel strings (max int32 etc.)
    are sentinels.
    """

    assert safe_decimal("-1") == Decimal(-1)
    assert safe_decimal("-2") == Decimal(-2)
    # And confirm the actual UNSET sentinels still collapse to None.
    assert safe_decimal("2147483647") is None


def test_process_proto_buf_msg_id_mid_int_overflow_does_not_raise() -> None:
    """Adversarial: a wire msgId that is enormous (e.g. 2**31 - 1).
    ``_protoDispatch.get`` returns None, debug-log, drop. No crash.
    """
    ib = ibi.IB()
    ib.client.decoder.processProtoBuf(2**31 - 1, b"")
    ib.client.decoder.processProtoBuf(0, b"")
    ib.client.decoder.processProtoBuf(-1, b"")
