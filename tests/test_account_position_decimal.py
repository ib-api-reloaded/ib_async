"""Decimal-native account / position dataclass migrations.

Negative paths first (garbage Decimal strings, missing wire values,
non-monetary tags), then the happy paths. Covers the v3.0 shifts:

* ``AccountValue`` is now a slotted frozen dataclass with a typed
  ``decimalValue`` property gated by ``MONETARY_ACCOUNT_VALUE_TAGS``.
* ``Position`` / ``PortfolioItem`` / ``Fill`` are slotted frozen
  dataclasses; ``Position.position``, ``Position.avgCost`` and the
  six ``PortfolioItem`` numeric fields are ``Decimal | None``.
* ``OrderState.commission`` / ``minCommission`` / ``maxCommission``
  are ``Decimal | None`` with ``None`` as the unset sentinel.
* ``Wrapper.position`` and ``Wrapper.updatePortfolio`` accept
  ``Decimal | None`` and treat both ``None`` and ``Decimal('0')`` as
  "drop the cached entry".
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, is_dataclass
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

import ib_async as ibi
from ib_async.objects import (
    MONETARY_ACCOUNT_VALUE_TAGS,
    AccountValue,
    Execution,
    Fill,
    PortfolioItem,
    Position,
)
from ib_async.order import OrderState, OrderStateNumeric
from ib_async.util import UNSET_DOUBLE
from tests._property import examples

# The record classes the shape tests take.
AccountRecordType = (
    type[AccountValue] | type[Position] | type[PortfolioItem] | type[Fill]
)

# ---------------------------------------------------------------------------
# Slots / frozen / @dataclass shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cls", [AccountValue, Position, PortfolioItem, Fill])
def test_is_real_dataclass(cls: AccountRecordType) -> None:
    """v3.0: NamedTuples are gone; these are real dataclasses now."""
    assert is_dataclass(cls)


@pytest.mark.parametrize("cls", [AccountValue, Position, PortfolioItem, Fill])
def test_has_slots(cls: AccountRecordType) -> None:
    assert "__slots__" in cls.__dict__


def test_position_is_frozen() -> None:
    p = Position(account="DU1", contract=ibi.Stock("AAPL", "SMART", "USD"))
    with pytest.raises(FrozenInstanceError):
        p.account = "DU2"  # type: ignore[misc]


def test_portfolio_item_is_frozen() -> None:
    item = PortfolioItem(contract=ibi.Stock("AAPL", "SMART", "USD"))
    with pytest.raises(FrozenInstanceError):
        item.position = Decimal(100)  # type: ignore[misc]


# ---------------------------------------------------------------------------
# AccountValue: monetary-tag whitelist + decimalValue property
# ---------------------------------------------------------------------------


def test_account_value_defaults_to_string_value() -> None:
    """``value`` is the wire-shape string regardless of tag."""
    av = AccountValue("DU1", "AccountType", "FA", "USD", "")
    assert av.value == "FA"
    assert av.decimalValue is None


def test_account_value_non_monetary_tag_returns_none_even_for_numeric_string() -> None:
    """``Currency`` is a string tag — never coerce to Decimal."""
    av = AccountValue("DU1", "Currency", "USD", "", "")
    assert av.decimalValue is None


def test_account_value_ledger_prefixed_monetary_tag_is_still_monetary() -> None:
    """TWS 10.47+ installs default to prefixing per-currency rows with
    ``$LEDGER-``; the typed view must not vanish when that's on."""
    av = AccountValue("DU1", "$LEDGER-AccruedCash", "1000.50", "USD", "")
    assert av.tag == "$LEDGER-AccruedCash"
    assert av.decimalValue == Decimal("1000.50")


def test_account_value_ledger_prefixed_non_monetary_tag_stays_none() -> None:
    av = AccountValue("DU1", "$LEDGER-Currency", "USD", "USD", "")
    assert av.decimalValue is None


def test_ledger_and_account_level_rows_do_not_collide() -> None:
    """The prefix exists so the per-currency row stops overwriting the
    account-level row of the same tag and currency."""
    ib = ibi.IB()
    ib.wrapper.updateAccountValue("AccruedCash", "1500", "USD", "DU1")
    ib.wrapper.updateAccountValue("$LEDGER-AccruedCash", "1000", "USD", "DU1")

    values = {av.tag: av.decimalValue for av in ib.accountValues("DU1")}
    assert values == {
        "AccruedCash": Decimal(1500),
        "$LEDGER-AccruedCash": Decimal(1000),
    }


def test_account_value_monetary_tag_garbage_returns_none() -> None:
    """A monetary tag with a malformed value returns None, not raises."""
    av = AccountValue("DU1", "NetLiquidation", "abc", "USD", "")
    assert av.decimalValue is None


def test_account_value_monetary_tag_empty_returns_none() -> None:
    av = AccountValue("DU1", "NetLiquidation", "", "USD", "")
    assert av.decimalValue is None


def test_account_value_monetary_tag_nan_returns_none() -> None:
    """Decimal('NaN') is silently truthy — must be normalized to None."""
    av = AccountValue("DU1", "NetLiquidation", "nan", "USD", "")
    assert av.decimalValue is None


def test_account_value_monetary_tag_infinity_returns_none() -> None:
    av = AccountValue("DU1", "NetLiquidation", "Infinity", "USD", "")
    assert av.decimalValue is None


def test_account_value_monetary_tag_valid_returns_decimal() -> None:
    av = AccountValue("DU1", "NetLiquidation", "12345.67", "USD", "")
    assert av.decimalValue == Decimal("12345.67")


def test_account_value_negative_monetary_value() -> None:
    av = AccountValue("DU1", "RealizedPnL", "-1234.56", "USD", "")
    assert av.decimalValue == Decimal("-1234.56")


def test_monetary_tag_whitelist_covers_known_aliases() -> None:
    """Sanity: catch the case where the whitelist is silently emptied."""
    for tag in (
        "NetLiquidation",
        "AvailableFunds",
        "TotalCashValue",
        "BuyingPower",
        "GrossPositionValue",
        "MaintMarginReq",
        "InitMarginReq",
        "RegTEquity",
    ):
        assert tag in MONETARY_ACCOUNT_VALUE_TAGS, tag


# ---------------------------------------------------------------------------
# Position / PortfolioItem: Decimal | None semantics
# ---------------------------------------------------------------------------


def test_position_defaults_are_none() -> None:
    p = Position(account="DU1", contract=ibi.Stock("AAPL", "SMART", "USD"))
    assert p.position is None
    assert p.avgCost is None


def test_position_constructed_with_decimals() -> None:
    p = Position(
        "DU1",
        ibi.Stock("AAPL", "SMART", "USD"),
        Decimal(100),
        Decimal("150.25"),
    )
    assert p.position == Decimal(100)
    assert p.avgCost == Decimal("150.25")


def test_portfolio_item_defaults_are_none() -> None:
    item = PortfolioItem(contract=ibi.Stock("AAPL", "SMART", "USD"))
    assert item.position is None
    assert item.marketPrice is None
    assert item.marketValue is None
    assert item.averageCost is None
    assert item.unrealizedPNL is None
    assert item.realizedPNL is None
    assert item.account == ""


def test_portfolio_item_full_construction() -> None:
    item = PortfolioItem(
        ibi.Stock("AAPL", "SMART", "USD"),
        Decimal(100),
        Decimal("150.25"),
        Decimal("15025.00"),
        Decimal("145.00"),
        Decimal("125.00"),
        Decimal("-50.00"),
        "DU1",
    )
    assert item.position == Decimal(100)
    assert item.unrealizedPNL == Decimal("125.00")
    assert item.realizedPNL == Decimal("-50.00")


# ---------------------------------------------------------------------------
# OrderState commission family: Decimal | None
# ---------------------------------------------------------------------------


def test_order_state_commission_defaults_are_none() -> None:
    s = OrderState()
    assert s.commissionAndFees is None
    assert s.minCommission is None
    assert s.maxCommission is None


def test_order_state_unset_commission_is_falsy() -> None:
    """The Decimal('NaN') trap fix: ``if state.commissionAndFees:`` must be
    False when commission is unset, not silently True the way NaN was.
    """
    s = OrderState()
    assert not s.commissionAndFees
    assert not s.minCommission
    assert not s.maxCommission


def test_order_state_commission_explicit_zero_is_falsy_too() -> None:
    s = OrderState(commissionAndFees=Decimal(0))
    assert not s.commissionAndFees


def test_order_state_commission_nonzero_is_truthy() -> None:
    s = OrderState(commissionAndFees=Decimal("1.50"))
    assert s.commissionAndFees


def test_order_state_numeric_round_trip_with_decimal_input() -> None:
    """``.numeric(2)`` must accept ``Decimal | None`` input from a
    Decimal-native ``OrderState`` and return float | None on the
    commissionAndFees family.
    """
    s = OrderState(commissionAndFees=Decimal("1.567"), minCommission=None)
    n: OrderStateNumeric = s.numeric(2)
    assert n.commissionAndFees == 1.57
    assert n.minCommission is None


def test_order_state_views_give_four_decimals_unless_told() -> None:
    state = OrderState(
        commissionAndFees=Decimal("0.0035"),
        initMarginAfter="300000.21",
        maintMarginChange="0.0",
        equityWithLoanChange="431.342000000001",
    )
    numeric = state.numeric()
    shown = state.formatted()

    assert numeric.commissionAndFees == 0.0035
    assert numeric.initMarginAfter == 300000.21
    assert numeric.maintMarginChange == 0.0
    assert numeric.equityWithLoanChange == 431.342
    assert shown.commissionAndFees == "0.0035"
    assert shown.initMarginAfter == "300,000.2100"
    assert shown.maintMarginChange == "0.0000"
    assert shown.equityWithLoanChange == "431.3420"

    assert state.numeric(digits=12).equityWithLoanChange == 431.342000000001
    assert state.formatted(digits=12).equityWithLoanChange == "431.342000000001"


@pytest.mark.parametrize(
    ("fee", "digits", "shown"),
    [
        ("1.234999999", 2, "1.23"),
        ("0.175", 2, "0.18"),
        ("2.675", 2, "2.68"),
        ("-2.675", 2, "-2.68"),
        ("0.000000009", 9, "0.000000009"),
    ],
)
def test_order_state_rounds_once_from_the_decimal_value(
    fee: str, digits: int, shown: str
) -> None:
    state = OrderState(commissionAndFees=Decimal(fee), initMarginChange=fee)

    for value in (
        state.formatted(digits).commissionAndFees,
        state.formatted(digits).initMarginChange,
    ):
        assert value == shown
    assert state.numeric(digits).commissionAndFees == float(shown)
    assert state.numeric(digits).initMarginChange == float(shown)
    assert state.commissionAndFees == Decimal(fee)


@examples()
@given(
    value=st.floats(-1e9, 1e9, allow_nan=False),
    digits=st.integers(0, 8),
)
def test_order_state_views_agree(value: float, digits: int) -> None:
    """At the same digits, numeric() and formatted() are the same number."""
    state = OrderState(equityWithLoanAfter=str(value))

    shown = str(state.formatted(digits).equityWithLoanAfter)
    assert float(shown.replace(",", "")) == state.numeric(digits).equityWithLoanAfter


@pytest.mark.parametrize("unset", ["", "nan", "inf", str(UNSET_DOUBLE)])
def test_order_state_views_show_an_unset_value_as_none(unset: str) -> None:
    state = OrderState(initMarginAfter=unset)

    assert state.numeric().initMarginAfter is None
    assert state.formatted().initMarginAfter is None


def test_order_state_formatted_handles_decimal_and_none() -> None:
    s = OrderState(commissionAndFees=Decimal("1234.567"))
    out = s.formatted(2)
    assert out.commissionAndFees == "1,234.57"
    assert out.minCommission is None


# ---------------------------------------------------------------------------
# Wrapper.position drop-on-zero / drop-on-None semantics
# ---------------------------------------------------------------------------


def _ib() -> ibi.IB[None]:
    """Bare wrapper — no connection — exercising position bookkeeping."""
    return ibi.IB()


def test_wrapper_position_stores_nonzero_position() -> None:
    ib = _ib()
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 7
    ib.wrapper.position("DU1", contract, Decimal(100), Decimal("150.25"))
    assert ib.wrapper.positions["DU1"][7].position == Decimal(100)


def test_wrapper_position_zero_drops_cached_entry() -> None:
    """A real wire ``Decimal('0')`` means closed position — drop entry."""
    ib = _ib()
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 7
    ib.wrapper.position("DU1", contract, Decimal(100), Decimal("150.25"))
    assert 7 in ib.wrapper.positions["DU1"]
    ib.wrapper.position("DU1", contract, Decimal(0), Decimal(0))
    assert 7 not in ib.wrapper.positions["DU1"]


def test_wrapper_position_none_drops_cached_entry() -> None:
    """A wire-empty position string (``safe_decimal("") == None``) drops too."""
    ib = _ib()
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 7
    ib.wrapper.position("DU1", contract, Decimal(100), Decimal("150.25"))
    assert 7 in ib.wrapper.positions["DU1"]
    ib.wrapper.position("DU1", contract, None, None)
    assert 7 not in ib.wrapper.positions["DU1"]


def test_wrapper_update_portfolio_zero_drops_cached_entry() -> None:
    ib = _ib()
    contract = ibi.Stock("AAPL", "SMART", "USD")
    contract.conId = 7
    ib.wrapper.updatePortfolio(
        contract,
        Decimal(100),
        Decimal("150.25"),
        Decimal("15025.00"),
        Decimal("145.00"),
        Decimal("125.00"),
        Decimal("-50.00"),
        "DU1",
    )
    assert 7 in ib.wrapper.portfolio["DU1"]
    ib.wrapper.updatePortfolio(
        contract,
        Decimal(0),
        None,
        None,
        None,
        None,
        None,
        "DU1",
    )
    assert 7 not in ib.wrapper.portfolio["DU1"]


# ---------------------------------------------------------------------------
# Fill construction (slots/frozen sanity)
# ---------------------------------------------------------------------------


def test_fill_construction_round_trip() -> None:

    fill = Fill(
        ibi.Stock("AAPL", "SMART", "USD"),
        Execution(execId="abc", shares=Decimal(10), price=Decimal(150)),
        ibi.CommissionReport(execId="abc", commissionAndFees=Decimal("1.0")),
        datetime(2026, 5, 9, tzinfo=UTC),
    )
    assert fill.execution.shares == Decimal(10)
    assert fill.commissionReport.commissionAndFees == Decimal("1.0")
