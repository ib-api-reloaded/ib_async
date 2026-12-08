"""Property tests for contract equality, hashing and market data identity.

- Equal contracts have equal hashes.
- A contract equals itself and its recreation.
- A continuous future never equals the front month that shares its conId.
- Spreads are distinguished by their legs, not by IBKR's shared combo
  conId.
- A contract has a market data identity exactly when it is hashable.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence

from hypothesis import given
from hypothesis import strategies as st

import ib_async as ibi
from ib_async._subscriptions import SubscriptionRegistry
from ib_async.enums import SecType
from tests._property import examples

symbols = st.sampled_from(["A", "B", "ES", "SPY"])
exchanges = st.sampled_from(["", "SMART", "CME", "ISLAND"])
legs = st.lists(
    st.builds(
        ibi.ComboLeg,
        conId=st.sampled_from([10, 11, 20, 21]),
        ratio=st.integers(1, 3),
        action=st.sampled_from(["BUY", "SELL"]),
        exchange=exchanges,
    ),
    min_size=1,
    max_size=4,
)


@st.composite
def contracts(
    draw: st.DrawFn, secTypes: Sequence[str] = tuple([s.value for s in SecType])
) -> ibi.Contract:
    """A contract of one of ``secTypes``, every secType by default."""
    secType = draw(st.sampled_from(secTypes))
    conId = draw(st.sampled_from([0, 10, 11, 20, 28812380]))
    return ibi.Contract(
        secType=secType,
        conId=conId,
        symbol=draw(symbols),
        exchange=draw(exchanges),
        currency=draw(st.sampled_from(["USD", "EUR"])),
        lastTradeDateOrContractMonth=draw(st.sampled_from(["", "202612"])),
        comboLegs=draw(legs) if secType == "BAG" else [],
    )


def test_create_keeps_every_sec_type() -> None:
    """A contract made for a secType has that secType, whether a class
    has it (WAR is a Warrant) or not (IOPT, a Dutch warrant or structured
    product, stays a Contract)."""
    for secType in SecType:
        assert ibi.Contract.create(secType=secType).secType == secType
    assert type(ibi.Contract.create(secType="WAR")) is ibi.Warrant
    assert type(ibi.Contract.create(secType="IOPT")) is ibi.Contract


def test_a_received_iopt_contract_keeps_its_sec_type() -> None:
    received = ibi.Contract(
        secType="IOPT", conId=123456, localSymbol="B881G", exchange="SBF"
    )
    again = ibi.Contract.recreate(received)
    assert again == received and again.secType == "IOPT"


def identity(contract: ibi.Contract) -> int | None:
    return SubscriptionRegistry._market_data_identity(contract)


@given(contract=contracts())
@examples()
def test_contract_equals_itself_and_recreation(contract: ibi.Contract) -> None:
    assert contract == dataclasses.replace(contract)
    again = ibi.Contract.recreate(contract)
    assert again == contract and contract == again
    assert type(again) is type(ibi.Contract.create(secType=contract.secType))
    if contract.isHashable():
        assert hash(again) == hash(contract)


@given(a=contracts(), b=contracts())
@examples()
def test_equal_contracts_have_equal_hash_and_identity(
    a: ibi.Contract, b: ibi.Contract
) -> None:
    if a == b:
        assert b == a
        assert a.isHashable() == b.isHashable()
        if a.isHashable():
            assert hash(a) == hash(b)
            assert identity(a) == identity(b)


@given(contract=contracts(), other=symbols, conId=st.sampled_from([0, 10, 99]))
@examples()
def test_contract_identity_by_sec_type(
    contract: ibi.Contract, other: str, conId: int
) -> None:
    """Check which fields identify each kind of contract.

    A qualified contract is identified by its conId, so a different symbol
    with the same conId is the same contract. A spread compares on every
    field, but its market data identity comes from its legs. A spread with
    the same legs and another conId, such as a user's bag and IBKR's copy
    of it, has the same hash and shares the stream. A continuous future
    never equals the front month with the same conId."""
    renamed = dataclasses.replace(contract, symbol=other)
    renumbered = dataclasses.replace(contract, conId=conId)
    if contract.secType == "BAG":
        assert (renamed == contract) == (other == contract.symbol)
        assert (renumbered == contract) == (conId == contract.conId)
        assert hash(renumbered) == hash(contract)
        assert identity(renumbered) == identity(contract)
    elif contract.isHashable():
        assert renamed == contract
        assert hash(renamed) == hash(contract)
        assert (renumbered == contract) == (conId == contract.conId)
    else:
        assert (renamed == contract) == (other == contract.symbol)
    if contract.secType in ("FUT", "CONTFUT") and contract.conId:
        twin = dataclasses.replace(
            contract, secType="CONTFUT" if contract.secType == "FUT" else "FUT"
        )
        assert twin != contract
        assert hash(twin) == -hash(contract)


@given(data=st.data())
@examples()
def test_a_bag_is_its_legs_in_the_order_given(data: st.DataObject) -> None:
    """IBKR quotes a spread by its legs as listed, and pairs an order's leg
    prices with them by position, so a bag with its legs in another order
    is another contract, with its own market data."""
    bag = data.draw(contracts(["BAG"]))
    reordered = dataclasses.replace(
        bag, comboLegs=list(data.draw(st.permutations(bag.comboLegs)))
    )
    if reordered.comboLegs == bag.comboLegs:
        assert reordered == bag
        assert identity(reordered) == identity(bag)
    else:
        assert reordered != bag
        assert identity(reordered) != identity(bag)


@given(contract=contracts())
@examples()
def test_market_data_identity_exists_only_for_hashable_contracts(
    contract: ibi.Contract,
) -> None:
    key = identity(contract)
    assert (key is None) == (not contract.isHashable())
    if key is not None:
        assert key == hash(contract)
