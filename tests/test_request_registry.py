"""Unit tests for ib_async._requests.RequestRegistry and RequestTable.

The registry is the source of truth for in-flight request correlation.
These tests exercise it in isolation: no Wrapper, no IB client, no
network. Each test opens its requests in small test tables of its own.
They cover the documented invariants:

  * discriminated keys do not collide
  * share dedupes; open raises on a duplicate
  * append/finish/finishRows/set_error/cancel are idempotent
  * fail_all wakes every awaiter and empties the registry
  * each caller of a shared request has a future of its own;
    the last caller to leave ends the request
"""

from __future__ import annotations

import asyncio
import gc
import logging
from typing import Never

import pytest

from ib_async._requests import (
    OWED_FOR,
    CompositeKey,
    ReqIdKey,
    Request,
    RequestRegistry,
    RequestTable,
    SingletonKey,
    WhatIfKey,
    asRows,
)

# (asyncio_mode="auto" in pyproject.toml takes care of marking async tests)


def _rows(reg: RequestRegistry) -> RequestTable[list[str], str]:
    """A test table of requests that answer the rows they collect."""
    return RequestTable(reg, answered=asRows)


def _values(reg: RequestRegistry) -> RequestTable[int, Never]:
    """A test table of requests answered with a value."""
    return RequestTable(reg)


# --- key types --------------------------------------------------------------


def test_keys_are_disjoint_by_type() -> None:
    """Same numeric / string identity does not collide across key types."""
    assert ReqIdKey(5) != WhatIfKey(5)
    assert ReqIdKey(5) != SingletonKey("5")
    assert SingletonKey("openOrders") != CompositeKey("openOrders")
    assert hash(ReqIdKey(5)) != hash(WhatIfKey(5)) or ReqIdKey(5) != WhatIfKey(5)


def test_keys_are_hashable_and_equal_by_value() -> None:
    assert ReqIdKey(7) == ReqIdKey(7)
    assert SingletonKey("x") == SingletonKey("x")
    assert CompositeKey("marketRule", (10,)) == CompositeKey("marketRule", (10,))
    s = {ReqIdKey(7), ReqIdKey(7), ReqIdKey(8)}
    assert len(s) == 2


# --- open / share -----------------------------------------------------------


async def test_open_creates_fresh_request() -> None:
    reg = RequestRegistry()
    req = _rows(reg).open(ReqIdKey(1))
    assert isinstance(req, Request)
    assert isinstance(req.future, asyncio.Future)
    assert req.container == []
    assert req.followers == []
    assert ReqIdKey(1) in reg


async def test_open_duplicate_raises() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    rows.open(ReqIdKey(2))
    with pytest.raises(RuntimeError):
        rows.open(ReqIdKey(2))


async def test_sharing_attaches_to_the_request_in_flight() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    first = rows.share(SingletonKey("openOrders"))
    second = rows.share(SingletonKey("openOrders"))
    assert (first.isNew, second.isNew) == (True, False)
    assert first.future is not second.future
    req = rows.get(SingletonKey("openOrders"))
    assert req is not None and req.followers == [first.future, second.future]


async def test_sharing_refuses_a_request_with_other_arguments() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    rows.share(SingletonKey("completedOrders"), args=(True,))
    with pytest.raises(ValueError, match="must wait for its answer"):
        rows.share(SingletonKey("completedOrders"), args=(False,))


async def test_open_after_settle_creates_fresh_request() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    first = rows.open(SingletonKey("positions"))
    rows.finish(SingletonKey("positions"), [])
    second = rows.open(SingletonKey("positions"))
    assert second is not first and not second.future.done()


# --- opening for a send -----------------------------------------------------


async def test_a_request_whose_send_raises_is_cancelled_and_owes_nothing() -> None:
    """The encoder refused the request, so nothing was sent and no answer
    comes: the request is gone, its future is cancelled, and no answer is
    expected for its key."""
    reg = RequestRegistry()
    rows = _rows(reg)
    with pytest.raises(TypeError, match="rejected"), rows.sending(ReqIdKey(3)) as req:
        raise TypeError("rejected")
    assert req.future.cancelled()
    assert ReqIdKey(3) not in reg and len(reg) == 0
    # Let the future's done callbacks run.
    await asyncio.sleep(0)
    assert not reg.answering(ReqIdKey(3))


async def test_a_request_whose_send_returns_stays_open() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    container = ["kept"]
    with rows.sending(ReqIdKey(4), container=container) as req:
        pass
    assert rows.get(ReqIdKey(4)) is req
    assert not req.future.done() and req.container is container


async def test_a_request_already_in_flight_is_never_sent_twice() -> None:
    """A duplicate is refused before the block runs, and the live request
    it duplicates is left alone."""
    reg = RequestRegistry()
    rows = _rows(reg)
    live = rows.open(ReqIdKey(5))
    sent: list[int] = []
    with pytest.raises(RuntimeError), rows.sending(ReqIdKey(5)):
        sent.append(5)
    assert sent == []
    assert rows.get(ReqIdKey(5)) is live and not live.future.done()


# --- append -----------------------------------------------------------------


async def test_append_accumulates() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    rows.open(ReqIdKey(3))
    rows.append(ReqIdKey(3), "a")
    rows.append(ReqIdKey(3), "b")
    req = rows.get(ReqIdKey(3))
    assert req is not None
    assert req.container == ["a", "b"]


async def test_append_after_settle_is_noop() -> None:
    """The original 'completedOrder after end' KeyError class of bug."""
    reg = RequestRegistry()
    rows = _rows(reg)
    req = rows.open(SingletonKey("completedOrders"))
    rows.finishRows(SingletonKey("completedOrders"))  # uses container
    # second wave of events arrives after end-of-stream callback:
    rows.append(SingletonKey("completedOrders"), "stray")
    # silent no-op, no exception
    assert req.future.result() == []


async def test_append_on_missing_key_is_noop() -> None:
    reg = RequestRegistry()
    _rows(reg).append(ReqIdKey(99), "x")  # never opened — must not raise


# --- finish / set_error / cancel --------------------------------------------


async def test_finish_rows_answers_the_container() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    req = rows.open(ReqIdKey(4))
    rows.append(ReqIdKey(4), "a")
    rows.append(ReqIdKey(4), "b")
    rows.finishRows(ReqIdKey(4))
    assert req.future.result() == ["a", "b"]
    assert req.settled is True
    assert ReqIdKey(4) not in reg


async def test_finish_with_explicit_value() -> None:
    reg = RequestRegistry()
    values = _values(reg)
    req = values.open(SingletonKey("currentTime"))
    values.finish(SingletonKey("currentTime"), 42)
    assert req.future.result() == 42


async def test_finish_idempotent() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    req = rows.open(ReqIdKey(5))
    rows.finish(ReqIdKey(5), ["ok"])
    rows.finish(ReqIdKey(5), ["stomp"])  # must not raise, must not re-settle
    assert req.future.result() == ["ok"]


async def test_set_error_settles_with_exception() -> None:
    reg = RequestRegistry()
    req = _rows(reg).open(ReqIdKey(6))
    err = ValueError("nope")
    reg.set_error(ReqIdKey(6), err)
    with pytest.raises(ValueError, match="nope"):
        req.future.result()
    assert req.settled is True


async def test_cancel_settles_with_cancellederror() -> None:
    reg = RequestRegistry()
    req = _rows(reg).open(ReqIdKey(7))
    reg.cancel(ReqIdKey(7))
    with pytest.raises(asyncio.CancelledError):
        req.future.result()


# --- fail_all (disconnect) --------------------------------------------------


async def test_fail_all_wakes_everyone() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    a = rows.open(ReqIdKey(10))
    b = rows.open(SingletonKey("positions"))
    c = rows.open(CompositeKey("marketRule", (3,)))

    err = ConnectionError("disconnect")
    reg.fail_all(err)

    for req in (a, b, c):
        with pytest.raises(ConnectionError, match="disconnect"):
            req.future.result()
    assert len(reg) == 0


async def test_fail_all_reports_no_dropped_future_to_the_loop() -> None:
    """A caller that dropped its future (plain or shared) before the
    disconnect gets no "Future exception was never retrieved" report. A
    caller still awaiting gets the error."""
    reg = RequestRegistry()
    rows = _rows(reg)
    loop = asyncio.get_running_loop()
    reported: list[dict[str, object]] = []
    loop.set_exception_handler(lambda loop, context: reported.append(context))
    try:
        rows.open(ReqIdKey(12))
        rows.share(SingletonKey("positions"))

        async def wait(future: asyncio.Future[list[str]]) -> None:
            await future

        awaiter = asyncio.create_task(wait(rows.open(ReqIdKey(13)).future))
        await asyncio.sleep(0)

        reg.fail_all(ConnectionError("disconnect"))
        with pytest.raises(ConnectionError, match="disconnect"):
            await awaiter
        del awaiter
        for _ in range(3):
            await asyncio.sleep(0)
        gc.collect()
    finally:
        loop.set_exception_handler(None)
    assert reported == []


async def test_fail_all_skips_already_done_futures() -> None:
    reg = RequestRegistry()
    req = _rows(reg).open(ReqIdKey(11))
    req.future.set_result(["preset"])
    # fail_all must not crash trying to set_exception on a done future
    reg.fail_all(ConnectionError("late"))
    assert req.future.result() == ["preset"]


# --- iteration / len / contains --------------------------------------------


async def test_contains_treats_settled_as_absent() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    rows.open(ReqIdKey(20))
    assert ReqIdKey(20) in reg and ReqIdKey(20) in rows
    rows.finishRows(ReqIdKey(20))
    assert ReqIdKey(20) not in reg and ReqIdKey(20) not in rows


async def test_len_and_iter_reflect_live_state() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    rows.open(ReqIdKey(30))
    rows.open(SingletonKey("x"))
    assert len(reg) == 2
    keys = {r.key for r in reg}
    assert keys == {ReqIdKey(30), SingletonKey("x")}


async def test_a_request_its_awaiter_abandons_is_forgotten() -> None:
    """A timeout or a cancelled task ends the request as an answer does:
    it does not stay registered, and late data for it is dropped."""
    reg = RequestRegistry()
    rows = _rows(reg)
    req = rows.open(ReqIdKey(1))
    # The awaiter stops waiting, as its timeout does; then the future's
    # done callbacks run.
    req.future.cancel()
    await asyncio.sleep(0)
    assert len(reg) == 0
    rows.append(ReqIdKey(1), "late")  # no-op: nothing to append to
    assert req.container == []
    # the id can be opened again
    again = rows.open(ReqIdKey(1))
    assert again is not req


async def test_forgetting_leaves_a_newer_request_for_the_same_key() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    rows.open(ReqIdKey(1))
    rows.finish(ReqIdKey(1), ["done"])
    second = rows.open(ReqIdKey(1))
    await asyncio.sleep(0)  # the first future's done callbacks run
    assert rows.get(ReqIdKey(1)) is second


# --- shared requests ---------------------------------------------------------


async def test_one_callers_timeout_leaves_the_others_waiting() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    key = CompositeKey("marketRule", (26,))
    impatient = rows.share(key).future
    patientShare = rows.share(key)
    assert not patientShare.isNew
    patient = patientShare.future

    # One caller stops waiting, as its timeout does; then its future's done
    # callbacks run.
    impatient.cancel()
    await asyncio.sleep(0)
    req = rows.get(key)
    assert req is not None and req.followers == [patient]

    rows.finish(key, ["rule"])
    assert await patient == ["rule"]


async def test_followers_settle_with_the_request_at_once() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    a = rows.share(SingletonKey("positions")).future
    b = rows.share(SingletonKey("positions")).future
    reg.set_error(SingletonKey("positions"), ConnectionError("gone"))
    for future in (a, b):
        assert isinstance(future.exception(), ConnectionError)


async def test_the_last_caller_to_leave_ends_the_request() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    key = SingletonKey("openOrders")
    first = rows.share(key).future
    second = rows.share(key).future
    req = rows.get(key)
    first.cancel()
    await asyncio.sleep(0)
    assert key in reg
    second.cancel()
    await asyncio.sleep(0)
    assert req is not None and req.future.cancelled()
    assert key not in reg and len(reg) == 0


# --- answers owed to ended requests -----------------------------------------


async def test_an_ended_request_is_answering_at_once() -> None:
    """Rows that arrive right after a caller gives up, before its entry
    is dropped, are its answer's, not live updates."""
    reg = RequestRegistry()
    rows = _rows(reg)
    key = ReqIdKey(7)
    req = rows.open(key)
    req.future.cancel()
    assert key not in reg and reg.answering(key)
    await asyncio.sleep(0)
    assert reg.answering(key)
    rows.finishRows(key)
    assert not reg.answering(key)


async def test_an_answer_owed_to_an_ended_request_comes_before_a_new_ones() -> None:
    """A caller gives up mid-answer and asks again: the rest of the first
    answer, and its end, are the ended request's; the second answer is
    the new request's, whole."""
    reg = RequestRegistry()
    rows = _rows(reg)
    key = SingletonKey("openOrders")
    first = rows.share(key).future
    rows.append(key, "first-1")
    first.cancel()
    await asyncio.sleep(0)
    secondShare = rows.share(key)
    assert secondShare.isNew
    second = secondShare.future
    rows.append(key, "first-2")
    rows.finishRows(key)  # the first answer's end
    assert not second.done() and reg.answering(key)
    rows.append(key, "second-1")
    rows.append(key, "second-2")
    rows.finishRows(key)
    assert second.result() == ["second-1", "second-2"]
    assert not reg.answering(key)


async def test_a_withdrawn_request_is_owed_nothing() -> None:
    """A request cancelled with IBKR, or never sent, gets no answer:
    later messages for its key are live updates."""
    reg = RequestRegistry()
    future = _rows(reg).share(SingletonKey("openOrders")).future
    reg.cancel(SingletonKey("openOrders"), "not sent")
    await asyncio.sleep(0)
    assert future.cancelled()
    assert not reg.answering(SingletonKey("openOrders"))


async def test_owed_answers_no_longer_waited_for_are_dropped() -> None:
    """A reqId is never asked again, so its owed answer is never looked up
    once IBKR stops owing it: the next abandoned request drops every entry
    past its time, and a disconnect drops them all."""
    now = [0.0]
    reg = RequestRegistry(clock=lambda: now[0])
    rows = _rows(reg)
    for reqId in range(3):
        rows.open(ReqIdKey(reqId)).future.cancel()
    await asyncio.sleep(0)
    assert all([reg.answering(ReqIdKey(reqId)) for reqId in range(3)])
    now[0] = OWED_FOR + 1
    rows.open(ReqIdKey(3)).future.cancel()
    await asyncio.sleep(0)
    assert list(reg._owed) == [ReqIdKey(3)]
    assert not reg.answering(ReqIdKey(0)) and reg.answering(ReqIdKey(3))
    reg.fail_all(ConnectionError("gone"))
    assert not reg.answering(ReqIdKey(3))


async def test_an_owed_answer_that_never_comes_is_not_waited_for_long() -> None:
    """IBKR may never answer a request it refused without saying which:
    after a while the key's messages are live again, and its next
    request gets its own answer."""
    now = [0.0]
    reg = RequestRegistry(clock=lambda: now[0])
    rows = _rows(reg)
    key = SingletonKey("openOrders")
    rows.open(key).future.cancel()
    await asyncio.sleep(0)
    assert reg.answering(key)
    now[0] = 61.0
    assert not reg.answering(key)
    fresh = rows.share(key).future
    rows.append(key, "row")
    rows.finishRows(key)
    assert fresh.result() == ["row"]


async def test_a_withdrawn_request_owes_nothing_even_after_its_caller_left() -> None:
    reg = RequestRegistry()
    _rows(reg).open(ReqIdKey(9)).future.cancel()
    await asyncio.sleep(0)
    assert reg.answering(ReqIdKey(9))
    reg.withdraw(ReqIdKey(9))
    assert not reg.answering(ReqIdKey(9))


async def test_a_moved_request_is_forgotten_under_its_new_key() -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    req = rows.open(ReqIdKey(1))
    assert reg.move(ReqIdKey(1), ReqIdKey(2)) is req
    assert rows.get(ReqIdKey(2)) is req and ReqIdKey(1) not in reg
    req.future.cancel()
    await asyncio.sleep(0)
    assert reg.answering(ReqIdKey(2)) and not reg.answering(ReqIdKey(1))
    assert reg.move(ReqIdKey(3), ReqIdKey(4)) is None


async def test_owed_answers_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    reg = RequestRegistry()
    rows = _rows(reg)
    with caplog.at_level(logging.DEBUG, logger="ib_async.requests"):
        rows.open(ReqIdKey(1)).future.cancel()
        await asyncio.sleep(0)
        rows.finishRows(ReqIdKey(1))
    assert "ended before its answer" in caplog.text
    assert "an owed answer ended" in caplog.text
