"""The Python examples in the documentation are working code.

The upgrade guide (docs/migration/v3.md) and the README describe what to do
and show only how to write it now, so every Python example in them must be
valid against the current code:

- each block parses;
- every ``ib.<name>`` exists on ``IB``, and every call to an ``IB`` method
  binds to its signature;
- every name imported from ``ib_async`` exists, and every call to a class
  or function ``ib_async`` exports binds to its signature;
- an attribute of a variable bound to an ``IB`` method's result or to an
  exported class (``pnl = ib.reqPnL(...)``, then ``pnl.updateEvent``)
  exists on that type;
- no comment names a 2.x version: examples show no old code.

An example that calls ``IB.cancelOrder(orderId=...)`` fails here instead of
in a reader's program.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import inspect
import re
import types
import typing
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

import ib_async as ibi

ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS = (ROOT / "docs" / "migration" / "v3.md", ROOT / "README.md")
_BLOCK = re.compile(r"^```python\n(.*?)^```", re.DOTALL | re.MULTILINE)
# A comment naming a 2.x version: old-version code or a before/after pair.
_OLD_VERSION = re.compile(r"#.*\bv?2\.x\b|#.*\bv2\b")


@dataclass(frozen=True, slots=True)
class Block:
    document: str
    line: int  # the document line of the block's first code line
    source: str

    def at(self, blockLine: int) -> str:
        return f"{self.document}:{self.line + blockLine - 1}"

    def __str__(self) -> str:
        return self.at(1)


def _blocks() -> list[Block]:
    found = []
    for path in DOCUMENTS:
        text = path.read_text(encoding="utf-8")
        found += [
            Block(path.name, text.count("\n", 0, m.start(1)) + 1, m.group(1))
            for m in _BLOCK.finditer(text)
        ]
    return found


def _bind(target: Callable[..., object], call: ast.Call) -> str:
    """Why ``call``'s arguments do not bind to ``target``, or ""."""
    if any(isinstance(a, ast.Starred) for a in call.args) or any(
        k.arg is None for k in call.keywords
    ):
        return ""
    try:
        signature = inspect.signature(target)
    except (TypeError, ValueError):
        return ""
    args = [None for _ in call.args]
    kwargs = {k.arg: None for k in call.keywords if k.arg is not None}
    try:
        signature.bind(*args, **kwargs)
    except TypeError as error:
        return str(error)
    return ""


def _resultType(call: ast.Call) -> type | None:
    """The class a call returns, when the call is to an ``IB`` method with a
    plain or generic class as its return type, or to an exported class."""
    func = call.func
    if isinstance(func, ast.Name) and isinstance(getattr(ibi, func.id, None), type):
        return getattr(ibi, func.id)
    if not (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "ib"
        and callable(method := getattr(ibi.IB, func.attr, None))
    ):
        return None
    try:
        returned = typing.get_type_hints(method).get("return")
    except (NameError, TypeError):
        return None
    if typing.get_origin(returned) in (typing.Union, types.UnionType):
        return None  # such as Stream | None: no single class
    cls = typing.get_origin(returned) or returned
    if not isinstance(cls, type) or cls in (list, dict, tuple, set):
        return None
    return cls


def _hasAttribute(cls: type, name: str) -> bool:
    """Whether instances of ``cls`` have attribute ``name``: a class
    attribute, a dataclass field, an annotated attribute or an event."""
    if hasattr(cls, name) or name in getattr(cls, "events", ()):
        return True
    if dataclasses.is_dataclass(cls) and name in {
        f.name for f in dataclasses.fields(cls)
    }:
        return True
    return any(name in getattr(base, "__annotations__", {}) for base in cls.__mro__)


def _problems(block: Block) -> list[str]:
    try:
        tree = ast.parse(block.source)
    except SyntaxError as error:
        return [f"{block}: does not parse: {error.msg} (block line {error.lineno})"]
    ib = ibi.IB()
    found = [
        f"{block.at(number)}: an example shows only current code, "
        f"not v2: {line.strip()}"
        for number, line in enumerate(block.source.splitlines(), 1)
        if _OLD_VERSION.search(line)
    ]
    types: dict[str, type] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id != "ib"  # checked against an IB instance
            and isinstance(node.value, ast.Call)
            and (cls := _resultType(node.value)) is not None
        ):
            types[node.targets[0].id] = cls
    for node in ast.walk(tree):
        where = block.at(getattr(node, "lineno", 1))
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "ib_async"
        ):
            module = importlib.import_module(node.module or "ib_async")
            found += [
                f"{where}: {node.module} has no {alias.name}"
                for alias in node.names
                if alias.name != "*" and not hasattr(module, alias.name)
            ]
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner = node.value.id
            if owner == "ib" and not hasattr(ib, node.attr):
                found.append(f"{where}: IB has no {node.attr}")
            elif owner in types and not _hasAttribute(types[owner], node.attr):
                found.append(
                    f"{where}: {owner} is a {types[owner].__name__}, "
                    f"which has no {node.attr}"
                )
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        target: Callable[..., object] | None = None
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "ib"
        ):
            target = getattr(ib, func.attr, None)
            name = f"ib.{func.attr}"
        elif isinstance(func, ast.Name) and func.id in ibi.__all__:
            target = getattr(ibi, func.id)
            name = func.id
        if target is not None and callable(target) and (why := _bind(target, node)):
            found.append(f"{where}: {name}(...): {why}")
    return found


@pytest.mark.parametrize("block", _blocks(), ids=str)
def test_example_matches_the_code(block: Block) -> None:
    problems = _problems(block)
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("document", [path.name for path in DOCUMENTS])
def test_each_document_has_examples(document: str) -> None:
    assert [b for b in _blocks() if b.document == document]
