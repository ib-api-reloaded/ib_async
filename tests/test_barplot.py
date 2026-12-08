"""util.barplot draws one candle per bar: a body from open to close in the
up or down color, and wicks to the high and the low.

matplotlib is optional, so these tests run only where it is installed.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from ib_async import RealTimeBar, util

pytest.importorskip("matplotlib")

# Imported once the skip above has found matplotlib.
from matplotlib.patches import Rectangle


def _bar(prices: tuple[str, str, str, str]) -> RealTimeBar:
    opening, high, low, closing = [Decimal(p) for p in prices]
    return RealTimeBar(
        time=dt.datetime(2026, 12, 7, tzinfo=dt.UTC),
        open=opening,
        high=high,
        low=low,
        close=closing,
        volume=Decimal(1),
        wap=None,
        count=1,
    )


def test_each_bar_is_a_candle_from_open_to_close() -> None:
    # (open, high, low, close): one bar up, one bar down
    rising = _bar(("10", "13", "9", "12"))
    falling = _bar(("12", "12.5", "7", "8"))

    figure = util.barplot([rising, falling], upColor="blue", downColor="red")

    [axes] = figure.axes
    up, down = axes.patches
    assert isinstance(up, Rectangle) and isinstance(down, Rectangle)
    assert (up.get_y(), up.get_height()) == (10.0, 2.0)
    assert (down.get_y(), down.get_height()) == (8.0, 4.0)
    assert up.get_facecolor()[:3] == (0.0, 0.0, 1.0)
    assert down.get_facecolor()[:3] == (1.0, 0.0, 0.0)
    # barplot gives each wick its ydata as a tuple, which get_ydata returns.
    wicks = [line.get_ydata() for line in axes.lines]
    assert wicks == [(9.0, 10.0), (13.0, 12.0), (7.0, 8.0), (12.5, 12.0)]
