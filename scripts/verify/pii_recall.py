"""TRIAL-01: PII recall and over-flagging on invented companies only.

    python scripts/verify/pii_recall.py [--lab DIR] [--old PII_PY]

``--lab`` is a folder holding ``companies.py`` and ``blind.py`` from the ontology
lab (claude/onto-build). ``--old`` is an earlier ``pii.py`` to compare against.
Every column is classified from its name, its table and its first 50 values.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "scripts" / "fde" / "trial")]

Column = tuple[str, str, str, list[Any], bool]  # company, table, column, values, listed


def _datasets(company: str, tables: dict[str, tuple[list[str], list[Any]]],
              truth: set[tuple[str, str]]) -> Iterator[Column]:
    for table, (columns, rows) in tables.items():
        for i, column in enumerate(columns):
            values = [row[i] for row in rows if row[i] is not None][:50]
            yield company, table, column, values, (table, column) in truth


def columns(lab: Path | None) -> Iterator[Column]:
    import company as kelopak
    from fde_scenarios import scenarios

    for name in scenarios.COMPANIES:
        data = getattr(scenarios, f"build_{name}")()
        # The scenarios carry no PII list; it is written by hand below.
        yield from _datasets(
            name,
            {t.name: ([c for c, _ in t.columns], t.rows) for t in data.tables},
            HAND.get(name, set()),
        )
    rows = kelopak.build()
    yield from _datasets(
        "kelopak",
        {t: ([c for c, _ in kelopak.SCHEMA[t][0]], r) for t, r in rows.items()},
        set(kelopak.TRUE_PII),
    )
    if lab is None:
        return
    sys.path.insert(0, str(lab))
    import blind
    import companies

    built = [companies.build(n) for n in companies.BUILDERS]
    built += [getattr(blind, n)() for n in blind.BLIND]
    for c in built:
        yield from _datasets(
            c.company,
            {t.name: ([n for n, *_ in t.columns], t.rows) for t in c.tables},
            set(c.pii),
        )


#: Columns that are personal data but absent from a company's own list.
HAND: dict[str, set[tuple[str, str]]] = {
    "hr": {
        ("employees", "full_name"),
        ("employees", "email"),
        ("salary_history", "base_salary_annual"),
    },
    "saas": {("accounts", "sales_owner")},
}


def classifier(path: Path | None) -> Callable[..., Any]:
    if path is None:
        from dms_core.pii import classify_column

        return classify_column
    spec = importlib.util.spec_from_file_location("old_pii", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["old_pii"] = module
    spec.loader.exec_module(module)
    return module.classify_column


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--lab", type=Path)
    args.add_argument("--old", type=Path)
    args.add_argument("--dump", action="store_true", help="list every column and value sample")
    ns = args.parse_args()
    new = classifier(None)
    old = classifier(ns.old) if ns.old else None
    tally: dict[str, list[int]] = {}
    for company, table, column, values, listed in columns(ns.lab):
        kind = new(column, values, table=table)
        before = old(column, values, table=table) if old else None
        row = tally.setdefault(company, [0, 0, 0, 0, 0])
        row[0] += listed
        row[1] += bool(listed and before)
        row[2] += bool(listed and kind)
        row[3] += bool(not listed and before)
        row[4] += bool(not listed and kind)
        if ns.dump:
            print(company, table, column, values[:2])
        elif listed and not kind:
            print(f"MISSED {company} {table}.{column} {values[:2]}")
        elif kind and not listed:
            print(f"EXTRA  {company} {table}.{column} {kind} (before: {before}) {values[:2]}")
    print("company | listed | caught before | caught now | extra before | extra now")
    for company, row in tally.items():
        print(company, *row, sep=" | ")


if __name__ == "__main__":
    main()
