"""The value-set enums: generated from one catalog, each member its plain
value, accepted where the plain value is, and sent to IBKR as it."""

from __future__ import annotations

from enum import IntEnum, StrEnum

import pytest

import ib_async as ibi
from ib_async import enums, ticker
from ib_async._proto.accounts import createFARequestProto
from ib_async._proto.contracts import createContractProto
from ib_async._proto.market_data import (
    createMarketDataTypeRequestProto,
    createTickByTickRequestProto,
)
from ib_async._proto.orders import createOrderProto
from ib_async._proto.rest import (
    createExerciseOptionsRequestProto,
    createSecDefOptParamsRequestProto,
    createSetServerLogLevelRequestProto,
)
from ib_async.enums import (
    Action,
    ExerciseAction,
    FaDataType,
    MarketDataType,
    Right,
    SecType,
    ServerLogLevel,
    TickByTickType,
    TimeInForce,
)
from ib_async.enums.catalog import FAMILIES, Family, Member
from ib_async.ordertypes import ACTIONS

STOCK = ibi.Stock("AAPL", "SMART", "USD")


def test_each_family_is_an_enum_of_its_values() -> None:
    for family in FAMILIES:
        enum = getattr(enums, family.name)
        assert [(m.name, m.value) for m in enum] == [
            (m.name, m.value) for m in family.members
        ]
        base = StrEnum if family.base == "StrEnum" else IntEnum
        assert issubclass(enum, base)


def test_a_member_is_its_plain_value() -> None:
    assert Action.BUY == "BUY" and str(Action.BUY) == "BUY"
    assert f"{TickByTickType.BID_ASK}" == "BidAsk"
    assert Right.CALL == "C"
    assert MarketDataType.DELAYED == 3 and int(MarketDataType.DELAYED) == 3
    assert hash(TimeInForce.GTC) == hash("GTC")


def test_a_family_refuses_a_value_given_twice() -> None:
    with pytest.raises(ValueError, match="given twice: BUY"):
        Family("Twice", "", (Member("BUY", "BUY"), Member("PURCHASE", "BUY")))


def test_a_family_refuses_strings_mixed_with_numbers() -> None:
    with pytest.raises(ValueError, match="mix strings and numbers"):
        Family("Mixed", "", (Member("ONE", 1), Member("TWO", "2")))


def test_the_package_exports_the_enums() -> None:
    for name in enums.__all__:
        assert getattr(ibi, name) is getattr(enums, name)
    # MarketDataType moved to the catalog; ticker still names the same one.
    assert ticker.MarketDataType is MarketDataType


def test_the_order_type_actions_are_the_action_values() -> None:
    assert ACTIONS == ("BUY", "SELL", "SSHORT", "SLONG")
    assert all([type(action) is str for action in ACTIONS])


def test_an_order_built_with_members_sends_plain_values() -> None:
    order = ibi.LimitOrder(Action.SELL, 100, 50, tif=TimeInForce.GTC)
    proto = type(createOrderProto(order)).FromString(
        createOrderProto(order).SerializeToString()
    )
    assert (proto.action, proto.tif) == ("SELL", "GTC")


def test_an_option_built_with_a_right_sends_its_letter() -> None:
    option = ibi.Option("SPY", "20261218", 600, Right.PUT, "SMART")
    assert createContractProto(option).right == "P"


def test_request_members_are_sent_as_their_values() -> None:
    assert createMarketDataTypeRequestProto(MarketDataType.DELAYED).marketDataType == 3
    assert createSetServerLogLevelRequestProto(ServerLogLevel.DETAIL).logLevel == 5
    assert createFARequestProto(FaDataType.ALIASES).faDataType == 3
    tickByTick = createTickByTickRequestProto(
        1, STOCK, TickByTickType.BID_ASK, 0, False
    )
    assert tickByTick.tickType == "BidAsk"
    exercise = createExerciseOptionsRequestProto(
        1, STOCK, ExerciseAction.LAPSE, 1, "DU1", False
    )
    assert exercise.exerciseAction == 2
    secDef = createSecDefOptParamsRequestProto(1, "SPY", "", SecType.STK, 756733)
    assert secDef.underlyingSecType == "STK"
