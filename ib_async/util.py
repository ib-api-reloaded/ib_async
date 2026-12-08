"""Utilities."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import math
import os
import re
import signal
import sys
import time
from collections import Counter
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from collections.abc import (
    Set as AbstractSet,
)
from dataclasses import Field, dataclass, fields, is_dataclass
from decimal import Decimal
from enum import Enum
from importlib import import_module
from types import ModuleType, TracebackType
from typing import (
    TYPE_CHECKING,
    ClassVar,
    Final,
    Protocol,
    TypeAlias,
    TypeVar,
    TypeVarTuple,
    overload,
    runtime_checkable,
)
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import nest_asyncio
from eventkit import Event
from eventkit.util import get_event_loop as _threadEventLoop


class Dataclass(Protocol):
    """Any dataclass instance."""

    __dataclass_fields__: ClassVar[dict[str, Field[FieldValue]]]


class _HasDict(Protocol):
    """An object that stores its values as attributes, such as a FlexReport
    row."""

    __dict__: dict[str, FieldValue]


# An open, high, low or close value of a bar.
Ohlc: TypeAlias = Decimal | float | None

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl
    from matplotlib.figure import Figure

    from ib_async.depth import DepthBook
    from ib_async.objects import BarData, RealTimeBar

    # A value that a field of an ib_async dataclass can hold. The alias
    # refers to itself and to imports made only for type checking. For
    # that reason it is defined only for the type checker. Annotations are
    # strings and never evaluate it.
    FieldValue: TypeAlias = (
        str
        | bytes
        | int
        | float
        | bool
        | Decimal
        | dt.date
        | dt.datetime
        | dt.time
        | dt.timedelta
        | Enum
        | Event
        | Dataclass
        | DepthBook
        | Sequence["FieldValue"]
        | Mapping[str, "FieldValue"]
        | None
    )
    # One row for :func:`df`. A row is a dataclass, a tuple, a mapping or
    # an object that stores its values as attributes.
    Record: TypeAlias = (
        Dataclass | tuple[FieldValue, ...] | Mapping[str, FieldValue] | _HasDict
    )

globalErrorEvent: Event = Event()
"""
Event to emit global exceptions.
"""


def checkUnique(what: str, names: Iterable[str]) -> None:
    """Refuse a name given twice among ``names`` (``what`` they are)."""
    twice = sorted([name for name, count in Counter(names).items() if count > 1])
    if twice:
        raise ValueError(f"{what} given twice: {', '.join(twice)}")


def _optional(module: str, needed: str) -> ModuleType:
    """The optional dependency ``module``, imported when first used;
    refused with ``needed``, which says what needs it and how to install
    it."""
    try:
        return import_module(module)
    except ImportError as e:
        raise ImportError(needed) from e


EPOCH: Final = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
UNSET_INTEGER: Final = 2**31 - 1
UNSET_DOUBLE: Final = sys.float_info.max
# ``UNSET_LONG`` is IBKR's unset sentinel for ``optional int64`` proto
# fields (e.g. ``Order.permId``) and ``UNSET_DECIMAL`` for stringly-encoded
# Decimal wire fields (e.g. ``Order.totalQuantity``). Defining the
# constants here lets the proto send-side reject these sentinels,
# avoiding the server-side default-fill that turns proto3-absent fields
# back into the magic sentinel value.
UNSET_LONG: Final = 2**63 - 1
UNSET_DECIMAL: Final = Decimal(2**127 - 1)

Time_t: TypeAlias = dt.time | dt.datetime


def df(objs: Iterable[Record], labels: Sequence[str] | None = None) -> pl.DataFrame:
    """
    Create a polars DataFrame with one row per object. The objects are of
    one kind: dataclasses (such as ``BarData``), namedtuples, dicts,
    attribute records (``FlexReport`` rows) or plain tuples (columns
    ``column_0``, ``column_1``, ...).

    Values keep their types: ``Decimal`` and ``datetime`` (with its time
    zone; a fixed offset, as from ``datetime.astimezone()``, as UTC, the
    same instant) become polars ``Decimal`` and ``Datetime`` columns, ``None``
    becomes null, and an ib_async object such as a ``Contract`` (or an
    enum member) is stored as itself. A column of ints and floats both
    becomes ``Float64`` when every int is exact as a float; any other
    column polars cannot hold value for value is stored as objects. With
    no objects the result has no rows.

    Requires polars: ``pip install "ib_async[polars]"``. polars runs on
    CPython only; on PyPy, :func:`pandasDf` builds a pandas DataFrame.

    Args:
      labels: If supplied, keep only these columns, in this order.
    """
    pl = _optional(
        "polars",
        'util.df() requires polars: pip install "ib_async[polars]". '
        "polars runs on CPython only; on PyPy use util.pandasDf().",
    )

    columns, data = _table(objs)
    if not data:
        return pl.DataFrame(schema=list(labels or ()))
    frame = pl.DataFrame(
        [
            _series(pl, name, values)
            for name, values in zip(
                columns,
                [list(column) for column in zip(*data, strict=True)],
                strict=True,
            )
        ]
    )
    return frame.select(labels) if labels else frame


# pandas is not a dependency, not even for the docs. The return type
# resolves only when pandas is installed where the types are checked.
def pandasDf(
    objs: Iterable[Record], labels: Sequence[str] | None = None
) -> pd.DataFrame:
    """
    Same as :func:`df`, but returns a ``pandas.DataFrame``, for where polars
    is not available (PyPy). pandas infers each column's type itself:
    ``Decimal`` values stay ``Decimal`` (an object column), but a numeric
    column with a ``None`` becomes float (``NaN`` for the ``None``) and an
    aware ``datetime`` a pandas ``Timestamp``. pandas is not a dependency
    of ib_async: install it yourself.

    Args:
      labels: If supplied, keep only these columns, in this order.
    """
    pd = _optional(
        "pandas",
        "util.pandasDf() requires pandas, which ib_async does not install: "
        "pip install pandas",
    )

    columns, data = _table(objs)
    if not data:
        return pd.DataFrame(columns=list(labels or ()))
    frame = pd.DataFrame.from_records(data, columns=columns)
    return frame[list(labels)] if labels else frame


def _table(objs: Iterable[Record]) -> tuple[list[str], list[tuple[FieldValue, ...]]]:
    """Return the column names and one tuple of values per object, for
    :func:`df`. All objects are treated as the same kind as the first."""
    rows = list(objs)
    if not rows:
        return [], []
    first = rows[0]
    if is_dataclass(first):
        return [field.name for field in fields(first)], [
            dataclassAsTuple(o)
            for o in rows
            if is_dataclass(o) and not isinstance(o, type)
        ]
    if isinstance(first, tuple):
        columns = list(getattr(first, "_fields", ())) or [
            f"column_{i}" for i in range(len(first))
        ]
        return columns, [row for row in rows if isinstance(row, tuple)]
    records: list[Mapping[str, FieldValue]]
    if isinstance(first, Mapping):
        records = [row for row in rows if isinstance(row, Mapping)]
    else:
        records = [vars(o) for o in rows]
    # every key of every record, in first-seen order; a missing one is null
    columns = list(dict.fromkeys([key for record in records for key in record]))
    return columns, [tuple([record.get(c) for c in columns]) for record in records]


# Values polars stores in a column of their own type; anything else
# (a Contract, a list of TagValues) is kept as the Python object.
# The exact types polars holds as they are (a subclass, such as an enum
# member, it would convert to its base type).
_POLARS_SCALARS: Final = frozenset(
    {bool, int, float, str, bytes, Decimal, dt.date, dt.datetime, dt.time, dt.timedelta}
)


# The kind of a column of ints and floats both (FlexReport numbers),
# which polars holds as Float64: only when every int is one a float holds
# exactly.
_NUMBER = "number"
_FLOAT_EXACT_INT = 2**53
# The most digits a polars Decimal column holds, whole and fractional
# together: a value needing more is stored as null.
_POLARS_DECIMAL_DIGITS = 38


def _columnKind(values: list[FieldValue]) -> type | str | None:
    """The one kind of the column's values polars holds as a typed column
    without changing any: a scalar type of its own (ints and floats
    together are numbers, while every int is exact as a float), with no
    non-finite Decimal (polars has none) and datetimes in one time zone at
    most (a column has one). None for any other column, which is kept as
    objects, values as they are."""
    kinds: set[type | str] = set()
    zones = set()
    largestInt = 0
    # The most whole and fractional digits of the column's Decimals, which
    # its one precision and scale must hold together.
    whole = fraction = 0
    for value in values:
        if value is None:
            continue
        if type(value) not in _POLARS_SCALARS:
            return None
        if isinstance(value, dt.time) and value.tzinfo is not None:
            return None  # a polars Time has no zone
        if isinstance(value, Decimal):
            if not value.is_finite():
                return None
            _, digits, exponent = value.as_tuple()
            assert isinstance(exponent, int)  # noqa: S101 - finite, so an int
            whole = max(whole, len(digits) + exponent)
            fraction = max(fraction, -exponent)
        if isinstance(value, dt.datetime):
            # polars stores every fixed offset (datetime.timezone) as UTC
            fixed = isinstance(value.tzinfo, dt.timezone)
            zones.add("UTC" if fixed else str(value.tzinfo))
        if isinstance(value, int) and not isinstance(value, bool):
            largestInt = max(largestInt, abs(value))
        kinds.add(type(value))
    if kinds == {int, float}:
        return _NUMBER if largestInt <= _FLOAT_EXACT_INT else None
    if len(kinds) > 1 or len(zones) > 1 or whole + fraction > _POLARS_DECIMAL_DIGITS:
        return None
    if not kinds:
        return _NUMBER
    [kind] = kinds
    return kind


def _series(polars: ModuleType, name: str, values: list[FieldValue]) -> pl.Series:
    """The polars Series of a df column: typed when polars holds every
    value as it is (see :func:`_columnKind`), else objects."""
    kind = _columnKind(values)
    if kind is not None:
        try:
            # Only ints beside floats convert, to Float64 (exactly); any
            # other value polars cannot hold as it is (an int past its
            # widest integer type) fails, and the column is objects.
            return polars.Series(name, values, strict=kind != _NUMBER)
        except (polars.exceptions.PolarsError, TypeError, ValueError, OverflowError):
            pass
    # polars converts an enum member it meets first to its value even in an
    # object column; a plain object ahead of the values, dropped after,
    # keeps every value as it is.
    return polars.Series(name, [object(), *values], dtype=polars.Object).slice(1)


def dataclassAsDict(obj: Dataclass) -> dict[str, FieldValue]:
    """
    Return dataclass values as ``dict``.
    This is a non-recursive variant of ``dataclasses.asdict``.
    """
    if not is_dataclass(obj):
        raise TypeError(f"Object {obj} is not a dataclass")

    return {field.name: getattr(obj, field.name) for field in fields(obj)}


def dataclassAsTuple(obj: Dataclass) -> tuple[FieldValue, ...]:
    """
    Return dataclass values as ``tuple``.
    This is a non-recursive variant of ``dataclasses.astuple``.
    """
    if not is_dataclass(obj):
        raise TypeError(f"Object {obj} is not a dataclass")

    return tuple([getattr(obj, field.name) for field in fields(obj)])


def dataclassNonDefaults(obj: Dataclass) -> dict[str, FieldValue]:
    """
    For a ``dataclass`` instance get the fields that are different from the
    default values and return as ``dict``.
    """
    if not is_dataclass(obj):
        raise TypeError(f"Object {obj} is not a dataclass")

    values = [getattr(obj, field.name) for field in fields(obj)]

    return {
        field.name: value
        for field, value in zip(fields(obj), values, strict=True)
        if value is not None
        and value != field.default
        and not isNan(value)
        and not (
            (isinstance(value, list) and value == [])
            or (isinstance(value, dict) and value == {})
        )
    }


# ONE display-repr policy for every order-plane object lives below:
# ``DISPLAY_KEEP_ZERO_FIELDS`` + ``DISPLAY_BOILERPLATE_STRINGS`` +
# ``dataclassDisplayFields`` + ``dataclassDisplayValue`` +
# ``dataclassDisplayPairs``, consumed by ``dataclassRepr`` and by the
# hand-written ``__repr__`` of ``Order`` / ``Contract`` / ``Forex``. It is
# a DISPLAY policy only: ``dataclassAsDict`` / ``dataclassAsTuple`` /
# ``dataclassNonDefaults`` keep their own semantics for the callers that
# round-trip data rather than show it.

# Fields where a ZERO value is information, not absence, so display keeps
# it. Two families:
#   * identity — ``orderId`` 0 is TWS's own manual-order id, and a 0
#     ``permId`` / ``parentId`` / ``clientId`` / ``conId`` / ``reqId`` is a
#     real record key the reader needs in order to match a log line
#     against a broker callback;
#   * quantity — a 0 ``filled`` / ``remaining`` / ``totalQuantity`` /
#     ``shares`` / ``cumQty`` is a definite answer ("nothing filled"), not
#     an unset field.
# Every OTHER numeric field that is zero says nothing a reader can use, so
# it is dropped (a 0 price, a 0 offset, a 0 percentage, a 0 count).
DISPLAY_KEEP_ZERO_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "orderId",
        "permId",
        "parentId",
        "clientId",
        "conId",
        "reqId",
        "filled",
        "remaining",
        "totalQuantity",
        "shares",
        "cumQty",
    }
)

# String values IBKR sends to mean "not applicable". They are not empty, so
# the empty-string rule cannot catch them, and they are not the dataclass
# default, so the default rule cannot either — yet every one of them is
# boilerplate that carries no information about the order.
#   * ``'None'`` — ``Order.adjustedOrderType`` on an ``openOrder`` decode
#     (``decoder.py`` ``o.adjustedOrderType``): IBKR writes the literal
#     four-character string ``None`` when the order has no adjusted-stop
#     companion.
#   * ``'Not an insider or substantial shareholder'`` —
#     ``Order.shareholder`` (``decoder.py`` ``o.shareholder``): the
#     regulatory disclosure IBKR stamps on every non-insider order, i.e.
#     on effectively every order.
#   * ``'?'`` — TWS's unknown-string placeholder on an ``openOrder``
#     snapshot. ``Wrapper.openOrder`` already strips it when building
#     ``Trade.serverOrder``; display drops it wherever else it survives.
DISPLAY_BOILERPLATE_STRINGS: Final[frozenset[str]] = frozenset(
    {
        "None",
        "Not an insider or substantial shareholder",
        "?",
    }
)


def _carriesDisplayInformation(
    name: str, value: FieldValue, default: FieldValue
) -> bool:
    """Whether one field's value tells a reader something.

    The single predicate behind :func:`dataclassDisplayFields`; see the
    constants above for the two named exception sets.
    """

    # Unset, at its declared default, or NaN: nothing was said.
    # (A field declared with ``default_factory`` has ``default`` set to the
    # ``MISSING`` sentinel, which never equals a value, so such fields fall
    # through to the emptiness rules below.)
    if value is None or value == default or isNan(value):
        return False

    # Empty container / empty string: something was said, but it is blank.
    if isinstance(value, list | dict | str) and not value:
        return False

    if isinstance(value, str):
        return value not in DISPLAY_BOILERPLATE_STRINGS

    # Numeric zero is absence for everything but the identity and quantity
    # fields named above. ``bool`` is an ``int`` subclass, and ``False == 0``,
    # so flags are excluded here — a flag that differs from its default is
    # always information.
    if isinstance(value, Decimal | float | int) and not isinstance(value, bool):
        return bool(value) or name in DISPLAY_KEEP_ZERO_FIELDS

    return True


def dataclassDisplayFields(obj: Dataclass) -> dict[str, FieldValue]:
    """
    For a ``dataclass`` instance get the fields worth SHOWING a human, in
    declaration order, and return as ``dict``.

    A field is kept only when it carries information: unset (``None``),
    at its declared default, ``NaN``, an empty list / dict / string, an
    IBKR "not applicable" string sentinel
    (:data:`DISPLAY_BOILERPLATE_STRINGS`) and numeric zero outside the
    identity / quantity fields (:data:`DISPLAY_KEEP_ZERO_FIELDS`) are all
    dropped.

    This is the one policy every order-plane repr uses, so a log line of a
    ``Trade``, an ``Order``, an ``OrderStatus``, an ``Execution``, a
    ``Fill``, a ``CommissionReport`` or a ``Contract`` shows the same
    shape: only what the broker actually said.
    """
    if not is_dataclass(obj):
        raise TypeError(f"Object {obj} is not a dataclass")

    values = [(field, getattr(obj, field.name)) for field in fields(obj)]
    return {
        field.name: value
        for field, value in values
        if _carriesDisplayInformation(field.name, value, field.default)
    }


def dataclassDisplayValue(value: FieldValue) -> str:
    """Render one field value for display.

    ``Decimal`` prints as its plain numeric string (``29403.25``, ``1``)
    rather than ``Decimal('29403.25')`` — the wrapper is noise in a log
    line, and every quantity and price on the order plane is a
    ``Decimal``. A date or datetime prints as ISO 8601
    (``2026-12-03T10:19:25.602748-05:00``) rather than its constructor
    call: the same instant to the microsecond, with its UTC offset, in a
    third of the width. Everything else prints through ``repr``, so a
    nested dataclass renders through its OWN culled repr.
    """

    if isinstance(value, Decimal):
        return str(value)

    if isinstance(value, dt.date):
        return value.isoformat()

    return repr(value)


def dataclassDisplayPairs(attrs: dict[str, FieldValue]) -> str:
    """Render display fields as the ``name=value, name=value`` repr body."""

    return ", ".join([f"{k}={dataclassDisplayValue(v)}" for k, v in attrs.items()])


def dataclassRepr(obj: Dataclass) -> str:
    """
    Provide a culled representation of the given ``dataclass`` instance,
    showing only the fields that carry information under
    :func:`dataclassDisplayFields`.
    """
    clsName = obj.__class__.__qualname__
    return f"{clsName}({dataclassDisplayPairs(dataclassDisplayFields(obj))})"


def dataclassDelta(before: Dataclass, after: Dataclass) -> str:
    """
    Render what changed between two states of one ``dataclass`` record,
    under the display policy of :func:`dataclassRepr`: only fields that
    carry information (:func:`dataclassDisplayFields`) are compared, and
    values print through :func:`dataclassDisplayValue`.

    * a changed field reads ``name=old→new``;
    * a nested dataclass of the same type reports its own changes, as
      ``name.field=old→new``;
    * a list that only grew reports what it gained, ``name+=[...]``;
    * a field that came to carry information reads ``name=new``, and one
      that stopped, ``name=old→unset``.

    Parts are joined with ``", "`` in declaration order. An empty string
    means nothing the repr shows changed.

    Raises:
        TypeError: ``before`` and ``after`` are not the same type.
    """
    if type(before) is not type(after):
        raise TypeError(
            f"cannot compare a {type(before).__qualname__} "
            f"with a {type(after).__qualname__}"
        )
    return ", ".join(_dataclassDeltaParts(before, after, ""))


def _dataclassDeltaParts(before: Dataclass, after: Dataclass, prefix: str) -> list[str]:
    old = dataclassDisplayFields(before)
    new = dataclassDisplayFields(after)
    parts: list[str] = []
    for field in fields(after):
        name = field.name
        label = prefix + name
        if name not in old:
            if name in new:
                parts.append(f"{label}={dataclassDisplayValue(new[name])}")
            continue
        was = old[name]
        if name not in new:
            parts.append(f"{label}={dataclassDisplayValue(was)}→unset")
            continue
        now = new[name]
        if was == now:
            continue
        if (
            type(was) is type(now)
            and is_dataclass(was)
            and not isinstance(was, type)
            and is_dataclass(now)
            and not isinstance(now, type)
        ):
            parts.extend(_dataclassDeltaParts(was, now, f"{label}."))
            continue
        if (
            isinstance(was, list)
            and isinstance(now, list)
            and len(now) > len(was)
            and now[: len(was)] == was
        ):
            gained = ", ".join(
                [dataclassDisplayValue(item) for item in now[len(was) :]]
            )
            parts.append(f"{label}+=[{gained}]")
            continue
        parts.append(
            f"{label}={dataclassDisplayValue(was)}→{dataclassDisplayValue(now)}"
        )
    return parts


def isnamedtupleinstance(x: FieldValue | AbstractSet[FieldValue]) -> bool:
    """From https://stackoverflow.com/a/2166841/6067848"""
    t = type(x)
    b = t.__bases__
    if len(b) != 1 or not isinstance(x, tuple):
        return False

    f = getattr(t, "_fields", None)
    if not isinstance(f, tuple):
        return False

    return all([isinstance(n, str) for n in f])


# The values that :func:`tree` returns. JSON can hold all of them.
TreeValue: TypeAlias = (
    bool | int | float | str | bytes | list["TreeValue"] | dict[str, "TreeValue"]
)


def tree(obj: FieldValue | AbstractSet[FieldValue]) -> TreeValue:
    """
    Convert object to a tree of lists, dicts and simple values.
    The result can be serialized to JSON.
    """
    if isinstance(obj, bool | int | float | str | bytes):
        return obj

    if isinstance(obj, dt.date | dt.time):
        return obj.isoformat()

    if isinstance(obj, Mapping):
        return {k: tree(v) for k, v in obj.items()}

    if isnamedtupleinstance(obj):
        names: tuple[str, ...] = getattr(obj, "_fields")
        return {f: tree(getattr(obj, f)) for f in names}

    if isinstance(obj, list | tuple | set | frozenset):
        return [tree(i) for i in obj]

    if is_dataclass(obj) and not isinstance(obj, type):
        return {obj.__class__.__qualname__: tree(dataclassNonDefaults(obj))}

    return str(obj)


OhlcRow: TypeAlias = tuple[Ohlc, Ohlc, Ohlc, Ohlc]


@runtime_checkable
class _PandasBars(Protocol):
    """The methods of a pandas DataFrame of bars that :func:`barplot`
    uses."""

    def __getitem__(self, columns: list[str]) -> _PandasBars: ...
    def itertuples(self, index: bool, name: None) -> Iterable[OhlcRow]: ...


@runtime_checkable
class _PolarsBars(Protocol):
    """The methods of a polars DataFrame of bars that :func:`barplot`
    uses."""

    def select(self, *columns: str) -> _PolarsBars: ...
    def rows(self) -> list[OhlcRow]: ...


if TYPE_CHECKING:
    # Bars to plot. These are a pandas or polars DataFrame of bars, or bar
    # objects.
    Bars: TypeAlias = _PandasBars | _PolarsBars | Iterable[BarData | RealTimeBar]


@dataclass(frozen=True, slots=True)
class _Candle:
    """One bar's prices as :func:`barplot` draws them."""

    open: float
    high: float
    low: float
    close: float


def _plottedPrice(value: Ohlc, bar: int) -> float:
    """Return a bar's price as a float for plotting. Raise ``ValueError``
    if the bar has no price, because such a bar cannot be drawn."""
    if value is None:
        raise ValueError(f"bar {bar} has no price to plot")
    return float(value)


def _ohlcRows(bars: Bars) -> list[OhlcRow]:
    """
    ``(open, high, low, close)`` per bar, from a polars DataFrame (from
    :func:`df`), a pandas DataFrame (from :func:`pandasDf`) or bar objects
    (``BarData``, ``RealTimeBar``).
    """
    # pandas first: a polars DataFrame has no itertuples, but a pandas one
    # may have a select
    if isinstance(bars, _PandasBars):
        ohlc = bars[["open", "high", "low", "close"]]
        return list(ohlc.itertuples(index=False, name=None))
    if isinstance(bars, _PolarsBars):
        return bars.select("open", "high", "low", "close").rows()
    return [(b.open, b.high, b.low, b.close) for b in bars]


def barplot(
    bars: Bars, title: str = "", upColor: str = "blue", downColor: str = "red"
) -> Figure:
    """
    Create candlestick plot for the given bars. The bars can be given as
    a DataFrame (from :func:`df` or :func:`pandasDf`) or as a list of bar
    objects.
    """
    needed = (
        "util.barplot() requires matplotlib, which ib_async does not install: "
        "pip install matplotlib"
    )
    plt = _optional("matplotlib.pyplot", needed)
    Line2D = _optional("matplotlib.lines", needed).Line2D
    Rectangle = _optional("matplotlib.patches", needed).Rectangle

    ohlcTups = _ohlcRows(bars)

    fig, ax = plt.subplots()
    ax.set_title(title)
    ax.grid(True)
    fig.set_size_inches(10, 6)
    for n, row in enumerate(ohlcTups):
        candle = _Candle(*[_plottedPrice(v, n) for v in row])
        if candle.close >= candle.open:
            color = upColor
            bodyHi, bodyLo = candle.close, candle.open
        else:
            color = downColor
            bodyHi, bodyLo = candle.open, candle.close
        line = Line2D(
            xdata=(n, n), ydata=(candle.low, bodyLo), color=color, linewidth=1
        )
        ax.add_line(line)
        line = Line2D(
            xdata=(n, n), ydata=(candle.high, bodyHi), color=color, linewidth=1
        )
        ax.add_line(line)
        rect = Rectangle(
            xy=(n - 0.3, bodyLo),
            width=0.6,
            height=bodyHi - bodyLo,
            edgecolor=color,
            facecolor=color,
            alpha=0.4,
            antialiased=True,
        )
        ax.add_patch(rect)

    ax.autoscale_view()
    return fig


def allowCtrlC() -> None:
    """Allow Control-C to end program."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)


# Every ib_async module logs under this namespace (``ib_async.client``,
# ``ib_async.wrapper``, ...). Attaching handlers here — never to the root
# logger — keeps the library from capturing an application's unrelated log
# records while still catching all of ib_async's own output.
_LOGGER_NAME = "ib_async"

# Default line format shared by :func:`logToFile` and :func:`logToConsole`.
_LOG_FORMAT = "%(asctime)s %(name)s %(levelname)s %(message)s"


def _existingHandler(match: Callable[[logging.Handler], bool]) -> bool:
    """True if a handler satisfying ``match`` is already attached to the
    ib_async logger or to the root logger.

    Root is included because ib_async records propagate up to it: a handler
    on either logger already covers our output, so adding another would
    double-write. This is what makes repeat :func:`logToFile` /
    :func:`logToConsole` calls idempotent.
    """
    ibLogger = logging.getLogger(_LOGGER_NAME)
    rootLogger = logging.getLogger()
    return any(match(h) for h in (*ibLogger.handlers, *rootLogger.handlers))


def _attachHandler(handler: logging.Handler, level: int | str, fmt: str | None) -> None:
    """Attach ``handler`` to the ib_async logger at ``level``.

    Handlers land on the ``ib_async`` logger rather than the root logger so
    only the library's own records are captured. Propagation is left
    enabled, so an application that configures the root logger still
    receives ib_async records too.
    """
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(level)
    handler.setFormatter(logging.Formatter(fmt or _LOG_FORMAT))
    logger.addHandler(handler)


def logToFile(
    path: str | os.PathLike[str],
    level: int | str = logging.INFO,
    fmt: str | None = None,
) -> None:
    """Log ib_async records to ``path``.

    The file handler is attached to the ``ib_async`` logger, not the root
    logger, so only the library's own records are written — an
    application's other logs are not teed into the file. Idempotent: a
    repeat call for the same path does not stack a second handler.

    Args:
        path: Destination log file.
        level: Level for the ``ib_async`` logger (default ``INFO``).
        fmt: Optional ``logging`` format string; defaults to the shared
            ib_async format.
    """
    # Normalized exactly as logging.FileHandler normalizes baseFilename
    # (Path.resolve() would also follow symlinks and never match).
    target = os.path.abspath(path)  # noqa: PTH100
    if _existingHandler(
        lambda h: type(h) is logging.FileHandler and h.baseFilename == target
    ):
        logging.getLogger(_LOGGER_NAME).setLevel(level)
        return
    _attachHandler(logging.FileHandler(path), level, fmt)


def logToConsole(level: int | str = logging.INFO, fmt: str | None = None) -> None:
    """Log ib_async records to the console (stderr).

    The stream handler is attached to the ``ib_async`` logger, not the root
    logger, so only the library's own records are printed. Idempotent, and
    a no-op (handler-wise) when a stderr handler already exists on the
    ``ib_async`` logger or on root — records propagate up, so a second one
    would double-print.

    Args:
        level: Level for the ``ib_async`` logger (default ``INFO``).
        fmt: Optional ``logging`` format string; defaults to the shared
            ib_async format.
    """
    if _existingHandler(
        lambda h: type(h) is logging.StreamHandler and h.stream is sys.stderr
    ):
        logging.getLogger(_LOGGER_NAME).setLevel(level)
        return
    _attachHandler(logging.StreamHandler(), level, fmt)


def isNan(x: FieldValue) -> bool:
    """Not-a-number test for any value: True for float and Decimal NaN,
    False for everything else (never raises, unlike ``math.isnan``)."""
    return x != x  # noqa: PLR0124 - NaN is the only value unequal to itself


def formatSI(n: float) -> str:
    """Format the integer or float n to 3 significant digits + SI prefix."""
    s = ""
    if n < 0:
        n = -n
        s += "-"

    if isinstance(n, int) and n < 1000:
        s = str(n) + " "
    elif n < 1e-22:
        s = "0.00 "
    else:
        if n >= 9.99e26:
            raise ValueError(f"{n} is too large for an SI prefix")
        log = math.floor(math.log10(n))
        i, j = divmod(log, 3)
        for _try in range(2):
            templ = f"%.{2 - j}f"
            val = templ % (n * 10 ** (-3 * i))
            if val != "1000":
                break
            i += 1
            j = 0
        s += val + " "
        if i != 0:
            s += "yzafpnum kMGTPEZY"[i + 8]

    return s


class timeit:
    """Context manager for timing."""

    def __init__(self, title: str = "Run") -> None:
        self.title = title

    def __enter__(self) -> None:
        self.t0 = time.time()

    def __exit__(
        self, *_args: type[BaseException] | BaseException | TracebackType | None
    ) -> None:
        print(self.title + " took " + formatSI(time.time() - self.t0) + "s")


# The result of an awaitable that run() waits for.
_T = TypeVar("_T")
# The arguments a scheduled callback is called with, and its result.
_Ts = TypeVarTuple("_Ts")
_R = TypeVar("_R")


@overload
def run(*, timeout: float | None = None) -> None: ...
@overload
def run(awaitable: Awaitable[_T], /, *, timeout: float | None = None) -> _T: ...
@overload
def run(
    first: Awaitable[_T],
    second: Awaitable[_T],
    /,
    *awaitables: Awaitable[_T],
    timeout: float | None = None,
) -> list[_T]: ...
def run(
    *awaitables: Awaitable[_T], timeout: float | None = None
) -> _T | list[_T] | None:
    """
    By default run the event loop forever.

    When awaitables (like Tasks, Futures or coroutines) are given then
    run the event loop until each has completed and return their results.

    An optional timeout (in seconds) can be given that will raise
    asyncio.TimeoutError if the awaitables are not ready within the
    timeout period.
    """
    loop = getLoop()
    if not awaitables:
        if loop.is_running():
            return None

        loop.run_forever()
        result: _T | list[_T] | None = None
        all_tasks = asyncio.all_tasks(loop)

        if all_tasks:
            # cancel pending tasks
            f = asyncio.gather(*all_tasks)
            f.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                loop.run_until_complete(f)
    else:
        future: Awaitable[_T | list[_T]] = (
            awaitables[0] if len(awaitables) == 1 else asyncio.gather(*awaitables)
        )

        if timeout:
            future = asyncio.wait_for(future, timeout)
        # Pass loop explicitly to avoid deprecation warnings in Python 3.10+
        task = asyncio.ensure_future(future, loop=loop)

        # The global error raised while *this* run was active, if any; the
        # event's last value may be from an earlier, unrelated run.
        raised: list[BaseException] = []

        def onError(error: BaseException) -> None:
            raised.append(error)
            task.cancel()

        globalErrorEvent.connect(onError)
        try:
            result = loop.run_until_complete(task)
        except asyncio.CancelledError as e:
            if not raised:
                raise
            raise raised[0] from e
        finally:
            globalErrorEvent.disconnect(onError)

    return result


def _fillDate(time: Time_t) -> dt.datetime:
    # use today if date is absent
    if isinstance(time, dt.time):
        t = dt.datetime.combine(dt.date.today(), time)
    else:
        t = time
    return t


def schedule(
    time: Time_t, callback: Callable[[*_Ts], _R], *args: *_Ts
) -> asyncio.TimerHandle:
    """
    Schedule the callback to be run at the given time with
    the given arguments.
    This will return the Event Handle.

    Args:
        time: Time to run callback. If given as :py:class:`datetime.time`
            then use today as date.
        callback: Callable scheduled to run.
        args: Arguments for to call callback with.
    """
    t = _fillDate(time)
    now = dt.datetime.now(t.tzinfo)
    delay = (t - now).total_seconds()
    loop = getLoop()
    return loop.call_later(delay, callback, *args)


def sleep(secs: float = 0.02) -> bool:
    """
    Wait for the given amount of seconds while everything still keeps
    processing in the background. Never use time.sleep().

    Args:
        secs (float): Time in seconds to wait.
    """
    run(asyncio.sleep(secs))
    return True


def timeRange(start: Time_t, end: Time_t, step: float) -> Iterator[dt.datetime]:
    """
    Iterator that waits periodically until certain time points are
    reached while yielding those time points.

    Args:
        start: Start time, can be specified as datetime.datetime,
            or as datetime.time in which case today is used as the date
        end: End time, can be specified as datetime.datetime,
            or as datetime.time in which case today is used as the date
        step (float): The number of seconds of each period
    """
    if step <= 0:
        raise ValueError(f"step must be positive, got {step}")
    delta = dt.timedelta(seconds=step)
    t = _fillDate(start)
    tz = dt.UTC if t.tzinfo else None
    now = dt.datetime.now(tz)
    while t < now:
        t += delta

    while t <= _fillDate(end):
        waitUntil(t)
        yield t
        t += delta


def waitUntil(t: Time_t) -> bool:
    """
    Wait until the given time t is reached.

    Args:
        t: The time t can be specified as datetime.datetime,
            or as datetime.time in which case today is used as the date.
    """
    now = dt.datetime.now(t.tzinfo)
    secs = (_fillDate(t) - now).total_seconds()
    run(asyncio.sleep(secs))
    return True


async def timeRangeAsync(
    start: Time_t, end: Time_t, step: float
) -> AsyncIterator[dt.datetime]:
    """Async version of :meth:`timeRange`."""
    if step <= 0:
        raise ValueError(f"step must be positive, got {step}")

    delta = dt.timedelta(seconds=step)
    t = _fillDate(start)
    tz = dt.UTC if t.tzinfo else None
    now = dt.datetime.now(tz)
    while t < now:
        t += delta

    while t <= _fillDate(end):
        await waitUntilAsync(t)
        yield t
        t += delta


async def waitUntilAsync(t: Time_t) -> bool:
    """Async version of :meth:`waitUntil`."""
    now = dt.datetime.now(t.tzinfo)
    secs = (_fillDate(t) - now).total_seconds()
    await asyncio.sleep(secs)

    return True


def patchAsyncio() -> None:
    """Patch asyncio to allow nested event loops."""
    nest_asyncio.apply()


def getLoop() -> asyncio.AbstractEventLoop:
    """
    Get the event loop for the calling thread.

    In order of preference:

    1. the running loop;
    2. the loop set for this thread with ``asyncio.set_event_loop``, so an
       application's own loop is always the one used;
    3. otherwise a new loop, which is set for this thread.

    A closed loop is replaced the same way as a missing one, and the loop
    is never cached across calls. No deprecated asyncio API is used and no
    DeprecationWarning is emitted on any supported Python version.

    This is eventkit's rule for the loop of a thread, shared so ib_async
    and eventkit always agree on it. In a coroutine,
    ``asyncio.get_running_loop()`` returns the same loop more cheaply.
    """
    return _threadEventLoop()


def startLoop() -> None:
    """Use nested asyncio event loop for Jupyter notebooks."""
    patchAsyncio()


class _QtSignal(Protocol):
    def connect(self, slot: Callable[[], None]) -> None: ...


class _QtTimer(Protocol):
    """The members of a Qt timer that :func:`useQt` uses."""

    timeout: _QtSignal

    def start(self, msec: int) -> None: ...
    def stop(self) -> None: ...


class _QtEventLoop(Protocol):
    """The methods of a Qt event loop that :func:`useQt` uses."""

    def quit(self) -> None: ...
    def exec(self) -> int: ...
    def exec_(self) -> int: ...


def useQt(qtLib: str = "PyQt5", period: float = 0.01) -> None:
    """
    Run combined Qt5/asyncio event loop.

    Args:
        qtLib: Name of Qt library to use:

          * PyQt5
          * PyQt6
          * PySide2
          * PySide6
        period: Period in seconds to poll Qt.
    """

    def qt_step() -> None:
        loop.call_later(period, qt_step)
        if not stack:
            qloop = qc.QEventLoop()
            timer = qc.QTimer()
            timer.timeout.connect(qloop.quit)
            stack.append((qloop, timer))
        qloop, timer = stack.pop()
        timer.start(0)
        # Qt 6 names it exec(); exec_() is the Qt 5 name, deprecated in PySide6
        qloop.exec() if qtLib in ("PyQt6", "PySide6") else qloop.exec_()
        timer.stop()
        stack.append((qloop, timer))
        qApp.processEvents()  # type: ignore[name-defined]

    if qtLib not in {"PyQt5", "PyQt6", "PySide2", "PySide6"}:
        raise RuntimeError(f"Unknown Qt library: {qtLib}")
    needed = (
        f"util.useQt() with {qtLib} requires {qtLib}, which ib_async does not "
        f"install: pip install {qtLib}"
    )
    qc = _optional(qtLib + ".QtCore", needed)
    qw = _optional(qtLib + ".QtWidgets", needed)
    global qApp
    qApp = (  # type: ignore[name-defined]
        qw.QApplication.instance() or qw.QApplication(sys.argv)
    )
    loop = getLoop()
    stack: list[tuple[_QtEventLoop, _QtTimer]] = []
    qt_step()


def formatIBDatetime(t: dt.date | dt.datetime | str | None) -> str:
    """Format date or datetime to string that IB uses."""
    if not t:
        s = ""
    elif isinstance(t, dt.datetime):
        # convert to UTC timezone
        t = t.astimezone(tz=dt.UTC)
        s = t.strftime("%Y%m%d %H:%M:%S UTC")
    elif isinstance(t, dt.date):
        t = dt.datetime(t.year, t.month, t.day, 23, 59, 59).astimezone(tz=dt.UTC)
        s = t.strftime("%Y%m%d %H:%M:%S UTC")
    else:
        s = t

    return s


# ``formatDate=3`` values carry no year, so the month/day/time half is
# parsed against a leap year and re-stamped once the year is known; 2000
# keeps 02/29 parseable.
_SHORT_DATETIME_YEAR: Final = 2000


def isIBShortDatetime(s: str) -> bool:
    """Return True when ``s`` is an IB ``formatDate=3`` timestamp.

    ``reqHistoricalData(formatDate=3)`` ships bar timestamps as
    ``MMdd HH:MM:SS <tz>`` -- the year is simply absent from the wire, so
    such a value cannot become a ``datetime`` on its own. Callers detect
    it with this predicate and resolve a whole ascending run at once with
    :func:`parseIBShortDatetimes`, or hand the year to
    :func:`parseIBDatetime`.
    """
    return (
        len(s) != 8
        and not s.isdigit()
        and s.count(" ") >= 2
        and "  " not in s
        and len(s.split(" ", 1)[0]) == 4
    )


def _ibZone(name: str, s: str) -> ZoneInfo:
    """Return the time zone named in an IB datetime.

    Raises ValueError if this host does not know the zone, as for any
    other unparseable part of the string."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"unknown time zone {name!r} in IB datetime {s!r}") from e


def _splitIBShortDatetime(s: str) -> tuple[dt.datetime, ZoneInfo]:
    """Split ``MMdd HH:MM:SS <tz>`` into a year-less stamp and its zone."""
    s0, s1, s2 = s.split(" ", 2)
    naive = dt.datetime.strptime(f"{_SHORT_DATETIME_YEAR}{s0}{s1}", "%Y%m%d%H:%M:%S")
    return naive, _ibZone(s2, s)


def _stampIBYear(naive: dt.datetime, tz: ZoneInfo, year: int) -> dt.datetime | None:
    """Move ``naive`` to ``year`` in ``tz``, or None when that date does
    not exist (02/29 outside a leap year)."""
    try:
        return naive.replace(year=year, tzinfo=tz)
    except ValueError:
        return None


def _nearestIBYear(
    part: tuple[dt.datetime, ZoneInfo], anchor: dt.datetime
) -> dt.datetime:
    """Stamp ``part`` with the year that lands it closest to ``anchor``."""
    naive, tz = part
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=tz)

    best: dt.datetime | None = None
    for year in range(anchor.year - 2, anchor.year + 3):
        candidate = _stampIBYear(naive, tz, year)
        if candidate is None:
            continue
        if best is None or abs(candidate - anchor) < abs(best - anchor):
            best = candidate

    if best is None:
        raise ValueError(f"Cannot place IB short datetime near {anchor!r}")

    return best


def _stepIBYear(
    part: tuple[dt.datetime, ZoneInfo], neighbour: dt.datetime, ascending: bool
) -> dt.datetime:
    """Stamp ``part`` with the nearest year that keeps the run monotonic:
    at or after ``neighbour`` when ascending, at or before it otherwise."""
    naive, tz = part
    step = 1 if ascending else -1
    for offset in range(8):
        candidate = _stampIBYear(naive, tz, neighbour.year + step * offset)
        if candidate is None:
            continue
        if (candidate >= neighbour) if ascending else (candidate <= neighbour):
            return candidate

    raise ValueError(f"Cannot order IB short datetime against {neighbour!r}")


def parseIBShortDatetimes(
    values: list[str],
    *,
    start: dt.datetime | None = None,
    end: dt.datetime | None = None,
) -> list[dt.datetime]:
    """Resolve an ascending run of IB ``formatDate=3`` timestamps.

    A lone ``formatDate=3`` value is ambiguous because the year never
    reaches the wire, but a *run* is not: IB emits historical bars in
    ascending order, so anchoring one edge fixes every element. ``start``
    anchors the first value and the run is walked forwards, rolling the
    year over whenever ``MMdd`` wraps past new year; otherwise ``end``
    (defaulting to now) anchors the last value and the run is walked
    backwards.

    An anchor only has to sit within six months of the edge it anchors,
    which the response bounds IB reports for a historical request always
    do.
    """
    parts = [_splitIBShortDatetime(v) for v in values]
    if not parts:
        return []

    if start is not None:
        out = [_nearestIBYear(parts[0], start)]
        for part in parts[1:]:
            out.append(_stepIBYear(part, out[-1], ascending=True))
        return out

    if end is None:
        end = dt.datetime.now(parts[-1][1])

    out = [_nearestIBYear(parts[-1], end)]
    for part in reversed(parts[:-1]):
        out.append(_stepIBYear(part, out[-1], ascending=False))
    out.reverse()
    return out


_WHITESPACE = re.compile(r"\s")


def splitIBLastTradeDate(value: str) -> list[str]:
    """A contract's ``lastTradeDateOrContractMonth`` wire value as
    ``[date, time, zone]``, as many as it has.

    A whitespace-separated value (``20250331 19:30:00 GB-Eire``) splits on
    whitespace only, since a zone name can contain ``-``; otherwise the
    hyphenated form (``20260619-15:00:00``, optionally ``-zone``) splits on
    ``-``.
    """
    if _WHITESPACE.search(value):
        return value.split(None, 2)
    return value.split("-", 2)


# A time ending in Z, the UTC marker, with or without a space before it. The
# digit before it keeps a zone name such as NZ out.
_UTC_SUFFIX = re.compile(r"(.*\d) ?Z")


def parseIBDatetime(s: str, *, year: int | None = None) -> dt.date | dt.datetime:
    """Parse string in IB date or datetime format to datetime.

    ``year`` supplies the year for an IB ``formatDate=3`` value
    (``MMdd HH:MM:SS <tz>``), which carries none of its own; such a value
    raises without it. :func:`parseIBShortDatetimes` recovers the year
    from a whole response instead.

    A trailing ``Z`` after the time, with or without a space before it,
    marks UTC: ``20260824-20:00:12Z``.
    """
    if (utc := _UTC_SUFFIX.fullmatch(s)) is not None:
        t = parseIBDatetime(utc.group(1), year=year)
        if isinstance(t, dt.datetime) and t.tzinfo is None:
            t = t.replace(tzinfo=dt.UTC)
    elif len(s) == 8:
        # YYYYmmdd
        y = int(s[0:4])
        m = int(s[4:6])
        d = int(s[6:8])
        t = dt.date(y, m, d)
    elif s.isdigit():
        try:
            t = dt.datetime.fromtimestamp(int(s), dt.UTC)
        except (OverflowError, OSError) as e:  # outside datetime's range
            raise ValueError(f"IB timestamp {s!r} is out of range") from e
    elif len(s) == 17 and s[8] == "-":
        # 20260824-20:00:12: IBKR's zone-less form is UTC.
        t = dt.datetime.strptime(s, "%Y%m%d-%H:%M:%S").replace(tzinfo=dt.UTC)
    elif s.count(" ") >= 2 and "  " not in s:
        # 20221125 10:00:00 Europe/Amsterdam
        s0, s1, s2 = s.split(" ", 2)
        if len(s0) == 4:
            # 1125 10:00:00 Europe/Amsterdam -- formatDate=3, no year.
            if year is None:
                raise ValueError(
                    f"IB formatDate=3 timestamp {s!r} carries no year; pass"
                    " year=... or resolve the response with"
                    " parseIBShortDatetimes()"
                )
            naive, tz = _splitIBShortDatetime(s)
            stamped = _stampIBYear(naive, tz, year)
            if stamped is None:
                raise ValueError(f"IB datetime {s!r} does not exist in {year}")
            t = stamped
        else:
            t = dt.datetime.strptime(s0 + s1, "%Y%m%d%H:%M:%S")
            t = t.replace(tzinfo=_ibZone(s2, s))
    else:
        # YYYYmmdd  HH:MM:SS
        # or
        # YYYY-mm-dd HH:MM:SS.0
        ss = s.replace(" ", "").replace("-", "")[:16]
        t = dt.datetime.strptime(ss, "%Y%m%d%H:%M:%S")

    return t
