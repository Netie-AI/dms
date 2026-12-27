"""DATES-LINE-01 on random joins: a date that DMS names is one of the rows behind the figure.

300 statements with a fixed seed: inner and outer joins of three tables, with date limits in ON
and in WHERE. The truth is read from the rows that feed the figure: a row with nothing in the
summed column feeds nothing. Three things are wrong:

- a named range that is not the first and last date of those rows;
- a limit that does pick those rows, left out while other dates are named;
- a date named only because of a limit in an ON that picks none of them.

To say nothing is allowed. How often that happens is counted and printed.
"""

from __future__ import annotations

import datetime as dt
import random
import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor import dates_line, plain_path
from dms_executor.ai_floor_direct import Db

#: alias -> table, its date column, the name DMS gives it, its number
TABLES = {
    "b": ("bronze.bills", "bill_date", "bill date in bills", "eur"),
    "t": ("bronze.trips", "shipped", "shipped in trips", "km"),
    "p": ("bronze.pay", "got_on", "got on in pay", "paid"),
}
KEYS = {"t": "t.trip = b.trip", "p": "p.no = b.no"}
SAID = re.compile(r"Dates counted \(([^)]*)\): (.*?)(?:, all dates in the data)?\.")
START = dt.date(2026, 1, 1)


def _day(draw: random.Random) -> dt.date | None:
    return None if draw.random() < 0.1 else START + dt.timedelta(days=draw.randrange(300))


def _fill(db: Path, draw: random.Random) -> None:
    """Some bills have no trip, some trips no bill, and some bills are paid twice."""
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    con.execute("CREATE TABLE bronze.bills (no INTEGER, trip INTEGER, bill_date DATE, eur INTEGER)")
    con.execute("CREATE TABLE bronze.trips (trip INTEGER, depot VARCHAR, shipped DATE, km INTEGER)")
    con.execute("CREATE TABLE bronze.pay (no INTEGER, got_on DATE, paid INTEGER)")
    for no in range(14):
        con.execute("INSERT INTO bronze.bills VALUES (?, ?, ?, ?)",
                    [no, draw.randrange(9), _day(draw), no + 1])
    for trip in range(7):
        con.execute("INSERT INTO bronze.trips VALUES (?, ?, ?, ?)",
                    [trip, draw.choice("NS"), _day(draw), trip + 1])
    for n in range(12):
        con.execute("INSERT INTO bronze.pay VALUES (?, ?, ?)",
                    [draw.randrange(17), _day(draw), n + 1])
    con.close()


def _statement(draw: random.Random) -> tuple[str, str, dict[str, bool]]:
    """What is totalled, FROM to WHERE with a mark round each limit, and whose dates are limited.

    The value says whether a date is limited in an ON only.
    """
    limited: dict[str, bool] = {}

    def limit(alias: str, in_on: bool) -> str:
        limited[alias] = limited.get(alias, True) and in_on
        day = START + dt.timedelta(days=draw.randrange(60, 240))
        sign = draw.choice([">=", "<"])
        return f"/*{alias}*/{alias}.{TABLES[alias][1]} {sign} DATE '{day}'/*end*/"

    others = draw.sample(["t", "p"], draw.choice([1, 1, 2]))
    text = "FROM bronze.bills b"
    for at, other in enumerate(others):
        side = draw.choice(["", "LEFT", "LEFT", "LEFT", "RIGHT", "FULL"])
        on = [KEYS[other]]
        if draw.random() < 0.6:
            earlier = draw.random() >= 0.75
            on.append(limit(draw.choice(["b", *others[:at]]) if earlier else other, True))
        text += f" {side} JOIN {TABLES[other][0]} {other} ON {' AND '.join(on)}"
    where = []
    if draw.random() < 0.5:
        where.append(limit(draw.choice(["b", "b", *others]), False))
    if draw.random() < 0.4:
        other = others[0]
        key = "t.trip" if other == "t" else "p.no"
        where.append(draw.choice([f"{key} IS NOT NULL", f"{key} IS NULL",
                                  "t.depot = 'S'" if other == "t" else "p.paid > 3", "b.eur > 2"]))
    text += f" WHERE {' AND '.join(where)}" if where else ""
    totalled = draw.choice(["*", *(f"{a}.{TABLES[a][3]}" for a in ["b", "b", *others])])
    return totalled, text, limited


def _behind(con: Any, totalled: str, text: str, aliases: list[str]) -> list[tuple[Any, ...]]:
    """The rows that feed the figure: each table's row number, then each table's date."""
    shown = [f"{a}.rowid" for a in aliases] + [f"{a}.{TABLES[a][1]}" for a in aliases]
    rows = con.execute(f"SELECT {', '.join([totalled if totalled != '*' else '1', *shown])} {text}")
    return sorted((r[1:] for r in rows.fetchall() if r[0] is not None), key=repr)


def _said(days: list[dt.date]) -> str:
    """As DMS writes a range."""
    first, last = (f"{d.day} {d:%B %Y}" for d in (min(days), max(days)))
    return first if first == last else f"{first} to {last}"


def test_no_named_date_is_wrong(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_DATES_LINE", "1")
    monkeypatch.setattr(dates_line, "BUDGET_S", 60.0)
    draw = random.Random(1228)
    stores = []
    for at in range(5):
        db = tmp_path / f"{at}.duckdb"
        _fill(db, draw)
        grants = {t[0] for t in TABLES.values()}
        stores.append((db, plain_path._build_map(
            db, grants, dialect="duckdb", space_id=None, ontology_items=None
        )))
    cons = [Db(db, "duckdb").con for db, _map in stores]
    seen: Counter[str] = Counter()
    wrong = []
    for n in range(300):
        totalled, marked, limited = _statement(draw)
        text = re.sub(r"/\*\w+\*/", "", marked)
        aliases = [a for a in TABLES if f" {a} " in f"{text} "]
        db, mapped = stores[n % len(stores)]
        figure = "COUNT(*)" if totalled == "*" else f"SUM({totalled})"
        state = SimpleNamespace(mapped=mapped, space_id=None, unmask_columns=frozenset())
        sql = f"SELECT {figure} AS total {text}"
        line = dates_line.line(
            state, sql, "duckdb", [{"total": 1}], dates_line.stored(db, "duckdb")
        )
        named = dict(SAID.findall(line))
        seen["named" if named else line or "no line"] += 1
        if not named:
            continue
        rows = _behind(cons[n % len(stores)], totalled, text, aliases)
        why = []
        for at, alias in enumerate(aliases):
            _table, _column, label, number = TABLES[alias]
            days = [r[len(aliases) + at] for r in rows if r[len(aliases) + at] is not None]
            if label in named and (not days or named[label] != _said(days)):
                why.append(f"{label} is {_said(days) if days else 'empty'}")
            if alias not in limited:
                continue
            without = re.sub(r"/\*\w+\*/", "", re.sub(
                rf"/\*{alias}\*/.*?/\*end\*/", "TRUE", marked))
            # Which payment stands beside a bill says nothing of which bills are counted.
            of = [i for i, a in enumerate(aliases) if a != alias or totalled.startswith(f"{a}.")]
            picks = any(
                {tuple(r[i] for i in of) for r in _behind(con, totalled, text, aliases)}
                != {tuple(r[i] for i in of) for r in _behind(con, totalled, without, aliases)}
                for con in cons
            )
            if picks and label not in named:
                why.append(f"{label} is limited and not named")
            if not picks and limited[alias] and label in named and totalled != f"{alias}.{number}":
                why.append(f"{label} picks no row")
        if why:
            wrong.append(f"{sql}\n   {line}\n   {'; '.join(why)}")
    for con in cons:
        con.close()
    print(dict(seen))
    assert not wrong, f"{len(wrong)} wrong of {seen}\n" + "\n".join(wrong[:12])
    assert seen["named"] > 120, seen  # it is not right by saying nothing
