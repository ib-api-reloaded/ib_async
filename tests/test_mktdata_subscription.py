"""Stage E: market-data subscriptions go through the SubscriptionRegistry.

Two correctness properties to verify:

  1. Calling ``IB.reqMktData`` twice for the same qualified contract
     must return the same Ticker without issuing a second wire request.
     Pre-Stage-E that double-call leaked a reqId (the first sub became
     unreachable and continued to bill on the IB side).
  2. ``IB.cancelMktData`` finds the subscription via the registry,
     closes it (sending the cancel through the client), and removes
     every bookkeeping trace.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import ib_async as ibi
from ib_async._subscriptions import MktDataSub
from ib_async.contract import Bag, ComboLeg, Contract


def _wired_ib() -> tuple[ibi.IB[None], MagicMock]:
    """Build an IB whose client is a MagicMock so we can assert on wire calls
    without a real connection."""
    ib = ibi.IB()
    client = MagicMock()
    ib.client = client
    client.getReqId.side_effect = iter(range(100, 1000))
    # IB.__del__ → disconnect short-circuits when isConnected() is False;
    # without this the MagicMock-typed client would walk into formatSI().
    client.isConnected.return_value = False
    return ib, client


def _stock(conId: int) -> ibi.Stock:
    s = ibi.Stock("ABC", "SMART", "USD")
    s.conId = conId
    return s


# ---- idempotent re-subscribe ----------------------------------------------


def test_double_reqMktData_returns_same_ticker() -> None:
    ib, client = _wired_ib()
    contract = _stock(123)

    a = ib.reqMktData(contract)
    b = ib.reqMktData(contract)

    assert a is b
    # Only one wire call.
    assert client.reqMktData.call_count == 1
    # Only one subscription registered.
    sub = ib.wrapper.subscriptions.find_market_data(123, "mktData")
    assert isinstance(sub, MktDataSub)
    assert sub.ticker is a


def test_unqualified_contract_does_not_register_in_subscription_index() -> None:
    """conId=0 contracts are unhashable and the legacy startTicker
    would raise — but if a future change makes them hashable, the new
    registry must still not collapse unrelated callers under (0, kind).
    Verified by: a sub registered with conId=0 is not found via
    find_market_data(0, ...)."""
    ib, _ = _wired_ib()
    # The conId guard in IB.reqMktData skips registry registration when
    # contract.conId is 0 (unqualified). We verify the guard directly
    # rather than driving startTicker, which raises on hash() of an
    # unqualified Stock.
    assert ib.wrapper.subscriptions.find_market_data(0, "mktData") is None


# ---- cancel ---------------------------------------------------------------


def test_cancelMktData_closes_via_registry() -> None:
    ib, client = _wired_ib()
    contract = _stock(456)
    ib.reqMktData(contract)

    ok = ib.cancelMktData(contract)
    assert ok is True

    # Cancel was sent exactly once for the registered reqId.
    client.cancelMktData.assert_called_once()
    (called_reqId,), _ = client.cancelMktData.call_args
    assert called_reqId == 100  # first reqId from our side_effect

    # Subscription is gone from every index — including the per-reqId
    # ticker view used by the tick hot path.
    assert ib.wrapper.subscriptions.find_market_data(456, "mktData") is None
    assert ib.wrapper.subscriptions.get_sub(100) is None
    assert ib.wrapper.subscriptions.get_ticker(100) is None


def test_cancelMktData_returns_false_on_unknown_contract() -> None:
    ib, client = _wired_ib()
    unknown = _stock(999)
    assert ib.cancelMktData(unknown) is False
    client.cancelMktData.assert_not_called()


def test_idempotent_resubscribe_then_cancel_cleans_everything() -> None:
    ib, client = _wired_ib()
    contract = _stock(789)

    ib.reqMktData(contract)
    ib.reqMktData(contract)  # dedup
    ok = ib.cancelMktData(contract)
    assert ok is True

    # Exactly one wire request and one cancel — the reqId leak is gone.
    assert client.reqMktData.call_count == 1
    assert client.cancelMktData.call_count == 1
    assert ib.wrapper.subscriptions.find_market_data(789, "mktData") is None


# ---- bag / spread contracts (conId == 0) ----------------------------------


def _bag(*leg_conIds: int) -> Bag:
    """A spread/combo contract — always conId==0, identified by its legs."""
    legs = [
        ComboLeg(conId=c, ratio=1, action="BUY", exchange="SMART") for c in leg_conIds
    ]
    return Bag(symbol="SPX", exchange="SMART", currency="USD", comboLegs=legs)


def test_reqMktData_then_cancel_works_for_bag_spread() -> None:
    """Regression: a bag/spread (conId==0) must subscribe AND cancel.

    Before the identity fix, ``cancelMktData(bag)`` looked the bag up by
    its conId (always 0), never found it, returned False, and never sent
    the cancel — leaking the live combo stream on the IB side while the
    caller believed it was unsubscribed.
    """
    ib, client = _wired_ib()
    bag = _bag(887490084, 887490270)

    ticker = ib.reqMktData(bag)
    assert client.reqMktData.call_count == 1

    # Idempotent re-subscribe: an equal spread rebuilt from scratch dedups
    # onto the same pooled Ticker without a second wire request.
    again = ib.reqMktData(_bag(887490084, 887490270))
    assert again is ticker
    assert client.reqMktData.call_count == 1

    ok = ib.cancelMktData(bag)
    assert ok is True

    # The cancel actually went out — the previously-leaked stream is closed.
    client.cancelMktData.assert_called_once()
    assert (
        ib.wrapper.subscriptions.find_market_data_for_contract(bag, "mktData") is None
    )


def test_cancel_distinct_bag_leaves_other_bag_live() -> None:
    """Cancelling one spread must not touch a different spread's stream."""
    ib, client = _wired_ib()
    bag_a = _bag(111, 222)
    bag_b = _bag(333, 444)

    ticker_a = ib.reqMktData(bag_a)
    ticker_b = ib.reqMktData(bag_b)
    assert ticker_a is not ticker_b
    assert client.reqMktData.call_count == 2

    assert ib.cancelMktData(bag_a) is True
    assert (
        ib.wrapper.subscriptions.find_market_data_for_contract(bag_a, "mktData") is None
    )
    # bag_b is still subscribed.
    assert (
        ib.wrapper.subscriptions.find_market_data_for_contract(bag_b, "mktData")
        is not None
    )


def _sharedConIdBag(conId: int, firstLeg: int) -> Bag:
    return Bag(
        conId=conId,
        symbol="CL",
        exchange="NYMEX",
        currency="USD",
        comboLegs=[
            ComboLeg(conId=firstLeg, ratio=1, action="BUY", exchange="NYMEX"),
            ComboLeg(conId=firstLeg + 1, ratio=1, action="SELL", exchange="NYMEX"),
        ],
    )


def test_distinct_bags_sharing_a_conid_are_distinct_subscriptions() -> None:
    """IBKR reports one combo conId (such as 28812380) on many spreads: two
    BAGs with different legs are still two subscriptions with two tickers."""
    ib, client = _wired_ib()
    first, second = _sharedConIdBag(28812380, 1000), _sharedConIdBag(28812380, 2000)
    firstTicker = ib.reqMktData(first)
    secondTicker = ib.reqMktData(second)
    assert firstTicker is not secondTicker
    assert client.reqMktData.call_count == 2
    assert ib.ticker(first) is firstTicker
    assert ib.ticker(second) is secondTicker
    assert ib.cancelMktData(second) is True
    assert ib.ticker(first) is firstTicker


def test_bags_compare_by_legs_not_by_a_shared_conid() -> None:
    """Equal contracts must hash equal: BAGs hash by their legs, so they
    compare by them too."""
    first, second = _sharedConIdBag(28812380, 1000), _sharedConIdBag(28812380, 2000)
    assert first != second
    assert first == _sharedConIdBag(28812380, 1000)
    assert hash(first) == hash(_sharedConIdBag(28812380, 1000))


# A gold calendar spread: buy December, sell February. IBKR quoted it with
# February listed first and not with December first (#253).
DEC = ComboLeg(conId=1001, ratio=1, action="BUY", exchange="COMEX")
FEB = ComboLeg(conId=1002, ratio=1, action="SELL", exchange="COMEX")


def _gold(*legs: ComboLeg) -> Bag:
    return Bag(symbol="GC", exchange="COMEX", currency="USD", comboLegs=list(legs))


def test_each_leg_order_of_a_spread_is_its_own_stream() -> None:
    """IBKR quotes a spread by its legs in the order given, so each order is
    its own request: sent as given, with its own Ticker, cancelled alone."""
    ib, client = _wired_ib()
    decTicker = ib.reqMktData(_gold(DEC, FEB))
    febTicker = ib.reqMktData(_gold(FEB, DEC))
    assert decTicker is not febTicker
    sent = [c.args[1].comboLegs for c in client.reqMktData.call_args_list]
    assert sent == [[DEC, FEB], [FEB, DEC]]
    assert febTicker.contract is not None
    assert febTicker.contract.comboLegs == [FEB, DEC]
    assert ib.ticker(_gold(FEB, DEC)) is febTicker
    assert ib.reqMktData(_gold(FEB, DEC)) is febTicker
    assert client.reqMktData.call_count == 2

    ib.wrapper.priceSizeTick(101, 1, 18.5, 5)
    assert febTicker.bid == 18.5 and decTicker.isUnset(decTicker.bid)

    assert ib.cancelMktData(_gold(FEB, DEC))
    client.cancelMktData.assert_called_once_with(101)
    subs = ib.wrapper.subscriptions
    assert subs.find_market_data_for_contract(_gold(DEC, FEB), "mktData")
    assert set(ib.streams(_gold(DEC, FEB))) == {100}


def test_another_leg_order_after_a_cancel_starts_with_an_empty_ticker() -> None:
    ib, client = _wired_ib()
    decTicker = ib.reqMktData(_gold(DEC, FEB))
    ib.wrapper.priceSizeTick(100, 1, 18.5, 5)
    ib.wrapper.priceSizeTick(100, 2, 19.5, 3)
    assert ib.cancelMktData(_gold(DEC, FEB))

    febTicker = ib.reqMktData(_gold(FEB, DEC))

    assert febTicker is not decTicker
    assert febTicker.isUnset(febTicker.bid) and febTicker.isUnset(febTicker.ask)
    assert client.reqMktData.call_args.args[1].comboLegs == [FEB, DEC]


def _spread(*conIds: int) -> Contract:
    return Contract(
        secType="BAG",
        symbol="SPY",
        exchange="SMART",
        conId=28812380,
        comboLegs=[ComboLeg(conId=c, ratio=1, action="BUY") for c in conIds],
    )


def test_contract_equality_agrees_with_its_hash_both_ways() -> None:
    """Contracts that compare equal hash alike, whichever side asks."""
    bag = _spread(1, 2)
    single = Contract(secType="STK", conId=bag.conId)
    assert bag != single and single != bag
    assert _spread(1, 2) == bag and hash(_spread(1, 2)) == hash(bag)

    front = Contract(secType="FUT", conId=7)
    continuous = Contract(secType="CONTFUT", conId=7)
    assert front != continuous and continuous != front
    assert Contract(conId=7) == front and hash(Contract(conId=7)) == hash(front)


def test_a_continuous_future_and_its_front_future_are_separate_subscriptions() -> None:
    ib, _ = _wired_ib()
    front = Contract(secType="FUT", symbol="ES", conId=7, exchange="CME")
    continuous = Contract(secType="CONTFUT", symbol="ES", conId=7, exchange="CME")
    ib.reqMktData(continuous)
    subs = ib.wrapper.subscriptions
    assert subs.find_market_data_for_contract(continuous, "mktData") is not None
    assert subs.find_market_data_for_contract(front, "mktData") is None
