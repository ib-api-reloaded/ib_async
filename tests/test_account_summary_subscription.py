"""The account summary is one subscription per connection.

IBKR keeps sending an account summary until it is cancelled and allows two
at a time (https://interactivebrokers.github.io/tws-api/account_summary.html).
ib_async holds at most one: a new request replaces the live one, the
connection restored notice 1101 sends again only the one it holds, and 1102
(requests kept) sends nothing.
"""

from __future__ import annotations

import ib_async as ibi
from ib_async.streams import AccountSummaryStream
from ib_async.util import getLoop
from tests._sim import Ask, SimulatedTws

SUMMARY = "reqAccountSummary"


def _tws() -> SimulatedTws[None]:
    return SimulatedTws(getLoop())


def _held(tws: SimulatedTws[None], refused: list[Ask] | None = None) -> list[Ask]:
    """The account summary subscriptions the server holds for the client:
    sent, not cancelled and not refused."""
    return [
        a
        for a in tws.asks
        if a.kind == SUMMARY and not a.cancelled and a not in (refused or [])
    ]


def _notice(tws: SimulatedTws[None], code: int) -> None:
    tws.wrapper.error(-1, code, "Connectivity between IB and TWS has been restored", "")
    tws.run()


def _subscribed(tws: SimulatedTws[None]) -> Ask:
    """An answered account summary subscription."""
    request = tws.start(tws.ib.reqAccountSummaryAsync())
    [ask] = tws.openAsks(SUMMARY)
    tws.answer(ask)
    assert request.result() is None
    return ask


def test_1102_sends_nothing_without_a_subscription() -> None:
    tws = _tws()

    _notice(tws, 1102)

    assert _held(tws) == []


def test_1102_keeps_the_subscription_it_holds() -> None:
    tws = _tws()
    ask = _subscribed(tws)

    _notice(tws, 1102)

    assert _held(tws) == [ask]


def test_1101_sends_nothing_without_a_subscription() -> None:
    tws = _tws()

    _notice(tws, 1101)

    assert _held(tws) == []


def test_1101_replaces_the_subscription_it_holds() -> None:
    tws = _tws()
    old = _subscribed(tws)

    _notice(tws, 1101)

    assert old.cancelled
    [new] = _held(tws)
    assert new.reqId != old.reqId
    sub = tws.ib.wrapper.subscriptions.account_summary()
    assert sub is not None and sub.reqId == new.reqId


def test_repeated_notices_never_hold_more_than_one() -> None:
    tws = _tws()
    _subscribed(tws)

    for code in (1102, 1101, 1102, 1101, 1101):
        _notice(tws, code)
        for ask in tws.openAsks(SUMMARY):
            tws.answer(ask)

    assert len(_held(tws)) == 1


def test_account_summary_subscribes_once() -> None:
    tws = _tws()
    first = tws.start(tws.ib.accountSummaryAsync())
    [ask] = tws.openAsks(SUMMARY)
    tws.answer(ask, rows=2)

    second = tws.start(tws.ib.accountSummaryAsync())

    assert len(first.result()) == len(second.result()) == 2
    assert _held(tws) == [ask]


def test_a_new_request_replaces_the_live_subscription() -> None:
    tws = _tws()
    old = _subscribed(tws)

    request = tws.start(tws.ib.reqAccountSummaryAsync())
    [new] = tws.openAsks(SUMMARY)
    tws.answer(new)

    assert request.result() is None
    assert old.cancelled
    assert _held(tws) == [new]


def test_requests_before_the_first_summary_share_it() -> None:
    tws = _tws()
    first = tws.start(tws.ib.reqAccountSummaryAsync())
    second = tws.start(tws.ib.accountSummaryAsync())

    [ask] = tws.openAsks(SUMMARY)
    tws.answer(ask, rows=3)

    assert first.result() is None
    assert len(second.result()) == 3
    assert _held(tws) == [ask]


def test_a_refused_request_leaves_no_subscription() -> None:
    tws = _tws()
    first = tws.start(tws.ib.accountSummaryAsync())
    [refused] = tws.openAsks(SUMMARY)
    tws.refuse(refused, 322)

    assert first.result() == []
    assert tws.ib.wrapper.subscriptions.account_summary() is None

    second = tws.start(tws.ib.accountSummaryAsync())
    [ask] = tws.openAsks(SUMMARY)
    tws.answer(ask)

    assert len(second.result()) == 1
    assert _held(tws, refused=[refused]) == [ask]


def test_cancel_account_summary_cancels_the_subscription() -> None:
    tws = _tws()
    ask = _subscribed(tws)

    tws.ib.cancelAccountSummary()
    tws.ib.cancelAccountSummary()

    assert ask.cancelled
    assert _held(tws) == []
    assert tws.ib.wrapper.subscriptions.account_summary() is None


def test_a_disconnect_ends_the_subscription_without_a_cancel() -> None:
    tws = _tws()
    _subscribed(tws)
    cancels = tws.client.cancelAccountSummary.call_count

    tws.disconnect()

    assert tws.ib.wrapper.subscriptions.account_summary() is None
    assert tws.client.cancelAccountSummary.call_count == cancels


def test_the_subscription_is_a_stream() -> None:
    tws = _tws()
    ask = _subscribed(tws)

    assert ask.reqId is not None
    assert tws.ib.streams() == {ask.reqId: AccountSummaryStream(ask.reqId)}
    assert isinstance(tws.ib.streams()[ask.reqId], ibi.Stream)
