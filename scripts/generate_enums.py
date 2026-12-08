"""Generate the value-set enums from the catalog.

``ib_async/enums/catalog.py`` is the single source of truth for the fixed
value sets IBKR documents for request and order parameters. This writes,
from it, ``ib_async/enums/generated.py``: one ``StrEnum`` or ``IntEnum``
per family, each member preceded by what it means.

``--check`` writes nothing and exits 1 if the file is out of date.

Usage::

    uv run python scripts/generate_enums.py [--check]
"""

from __future__ import annotations

import sys

import generating

from ib_async.enums.catalog import FAMILIES, Family, Member

MODULE = generating.ROOT / "ib_async" / "enums" / "generated.py"


def memberSource(member: Member) -> str:
    doc = f"    #: {member.doc}\n" if member.doc else ""
    return f"{doc}    {member.name} = {member.value!r}\n"


def enumSource(family: Family) -> str:
    members = "".join([memberSource(m) for m in family.members])
    return (
        f'\n\nclass {family.name}({family.base}):\n    """{family.doc}"""\n\n{members}'
    )


def module() -> str:
    bases = sorted({f.base for f in FAMILIES})
    header = (
        '"""The value-set enums, generated from ``catalog.py`` by\n'
        "``scripts/generate_enums.py``. Do not edit: change the catalog and "
        'regenerate."""\n\n'
        f"from __future__ import annotations\n\nfrom enum import {', '.join(bases)}\n\n"
        "__all__ = ["
        + ", ".join([repr(f.name) for f in sorted(FAMILIES, key=lambda f: f.name)])
        + "]\n"
    )
    return generating.formatted(
        header + "".join([enumSource(f) for f in FAMILIES]), MODULE
    )


def main(argv: list[str] | None = None) -> int:
    return generating.main(
        __doc__.split("\n\n")[0],
        "generate_enums.py",
        lambda: {MODULE: module()},
        argv,
    )


if __name__ == "__main__":
    sys.exit(main())
