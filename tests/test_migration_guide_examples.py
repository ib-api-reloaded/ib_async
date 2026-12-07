"""The Python examples in docs/migration/v3.md are working code.

The guide describes what changed in prose and shows only how to write it
now, so every example must be valid against the current code: each block
parses, every ``ib.<name>`` exists on ``IB``, every call to an ``IB``
method binds to its signature, every name imported from ``ib_async``
exists, and every call to a class or function ``ib_async`` exports binds
to its signature. An example that calls ``IB.cancelOrder(orderId=...)``
fails here instead of in a reader's program.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

import ib_async as ibi

GUIDE = Path(__file__).resolve().parent.parent / "docs" / "migration" / "v3.md"
_BLOCK = re.compile(r"^```python\n(.*?)^```", re.DOTALL | re.MULTILINE)
# A comment naming a 2.x version: old-version code or a before/after pair.
_OLD_VERSION = re.compile(r"#.*\bv?2\.x\b|#.*\bv2\b")


@dataclass(frozen=True, slots=True)
class Block:
    line: int  # the guide line of the block's first code line
    source: str

    def __str__(self) -> str:
        return f"v3.md:{self.line}"


def _blocks() -> list[Block]:
    text = GUIDE.read_text(encoding="utf-8")
    return [
        Block(text.count("\n", 0, m.start(1)) + 1, m.group(1))
        for m in _BLOCK.finditer(text)
    ]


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


def _problems(block: Block) -> list[str]:
    try:
        tree = ast.parse(block.source)
    except SyntaxError as error:
        return [f"{block}: does not parse: {error.msg} (block line {error.lineno})"]
    ib = ibi.IB()
    found = [
        f"v3.md:{block.line + number - 1}: an example shows only current code, "
        f"not v2: {line.strip()}"
        for number, line in enumerate(block.source.splitlines(), 1)
        if _OLD_VERSION.search(line)
    ]
    for node in ast.walk(tree):
        where = f"v3.md:{block.line + getattr(node, 'lineno', 1) - 1}"
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "ib_async"
        ):
            module = importlib.import_module(node.module or "ib_async")
            found += [
                f"{where}: {node.module} has no {alias.name}"
                for alias in node.names
                if not hasattr(module, alias.name)
            ]
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "ib"
            and not hasattr(ib, node.attr)
        ):
            found.append(f"{where}: IB has no {node.attr}")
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


def test_the_guide_has_examples() -> None:
    assert len(_blocks()) > 10
