"""VALUE-LOOKALIKE-01: a text filter that leaves out another writing of the value it picks.

``stated_values`` proves a value exists and that case and separator variants travel
together (``value_split``). It cannot know that ``S'gor`` style short forms, typos and
initials name the same thing: ``state IN ('P. Pinang')`` beside a stored ``Pulau Pinang``
passed, and the count was served short. Data alone does not prove two such values are one,
so nothing is refused here. The writer is told once and decides; what it leaves out is
then said beside the answer.

A value is named only when the plain path's own schema block would show it raw: the
column is not personal and ``classify_column`` clears the value. ``_listable`` is stricter
(any two capitalised words may be a person), which hid ``Pulau Pinang`` from the same
model that already had it as a schema sample. Doubt says nothing.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.stated_values import (
    _STRING_TYPES,
    _base_column,
    _conditions,
    _granted,
    _lake_relations,
    _on_base,
    _resolve,
    _sql_dialect,
    _string_conjunct,
    column_classed_personal,
    fold_key,
    quote_ident,
)

#: A column with more stored values than this is names or free text, not a category.
MAX_VALUES = 200
#: An apostrophe inside a word belongs to it: ``S'gor`` is one word, cut in the middle.
_WORD = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)*\.?")
_CUT = re.compile(r"['\u2019]")


@dataclass(frozen=True)
class Lookalike:
    """A filter's selected values and the stored look-alikes it leaves out."""

    column: str
    selected: tuple[str, ...]
    left_out: tuple[str, ...]
    #: True for ``<>`` and ``NOT IN``: the look-alikes are still counted.
    excluded: bool = False

    def hint(self) -> str:
        verb = "still counts" if self.excluded else "leaves out"
        return (
            f"value_lookalike: the filter on {self.column} matches {_quoted(self.selected)} "
            f"and {verb} {_quoted(self.left_out)}. If those are other writings of the same "
            "thing, or a definitions table says so, include them. If they are different "
            "things, send the same SQL again."
        )

    def line(self) -> str:
        verb = "Still counted" if self.excluded else "Not counted"
        return f"{verb}, though written alike in {self.column}: {_quoted(self.left_out)}."


def _quoted(values: Iterable[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _word_pair(a: str, b: str) -> bool:
    """Two words that can be one word: equal, a short form, or a typo."""
    marked = a.endswith(".") or b.endswith(".")
    a, b = a.rstrip("."), b.rstrip(".")
    if a == b:
        return True
    for cut, whole in ((a, b), (b, a)):
        head, *rest = _CUT.split(cut)
        # The apostrophe stands for letters left out: same start, same end, nothing missing.
        if len(rest) == 1 and len(rest[0]) >= 3 and whole.isalpha():
            tail = rest[0]
            if len(whole) >= len(head + tail) and whole.startswith(head) and whole.endswith(tail):
                return True
    if not (a.isalpha() and b.isalpha()):
        return False
    short, long = sorted((a, b), key=len)
    if long.startswith(short) and (marked or len(short) >= 3) and len(long) - len(short) >= 2:
        return True
    # One first letter: "Active" and "Inactive", "Paid" and "Unpaid" are opposites.
    return len(short) >= 5 and a[0] == b[0] and difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def alike(a: str, b: str) -> bool:
    """``a`` and ``b`` may be two writings of one value. Data only, no word list."""
    if fold_key(a) == fold_key(b):
        return True
    x, y = _WORD.findall(a.strip().lower()), _WORD.findall(b.strip().lower())
    if not x or not y:
        return False
    if len(x) == len(y):
        return all(_word_pair(p, q) for p, q in zip(x, y, strict=True))
    one, many = (x, y) if len(x) < len(y) else (y, x)
    letters = one[0].rstrip(".")
    return len(one) == 1 and len(many) >= 2 and letters == "".join(w[0] for w in many)


def _reach(selected: set[str], stored: list[str]) -> list[str]:
    """Stored values reachable from ``selected`` through look-alike steps."""
    found: list[str] = []
    edge = sorted(selected)
    while edge:
        at = edge.pop()
        for value in stored:
            if value not in selected and value not in found and alike(at, value):
                found.append(value)
                edge.append(value)
    return sorted(found)


def left_out(
    sql: str, warehouse: Path | None, *, grantable: Iterable[str] | None, dialect: str | None
) -> list[Lookalike]:
    """Each text filter in ``sql`` that takes some look-alike values and not others.

    A read error returns nothing: this adds a sentence and never decides whether to serve.
    """
    import sqlglot
    from sqlglot import exp
    from sqlglot.optimizer.scope import traverse_scope

    if warehouse is None or not Path(warehouse).is_file():
        return []
    if (dialect or SERVING_DIALECT) != SERVING_DIALECT:
        return []
    #: column -> (relation, positive filters, negative filters)
    seen: dict[tuple[str, str, str], tuple[list[str], list[str]]] = {}
    out: list[Lookalike] = []
    con: Any = None
    try:
        con = connect_serving(Path(warehouse))
        lake = _lake_relations(con)
        for root in sqlglot.parse(sql, read=SERVING_DIALECT):
            for scope in traverse_scope(root) if root is not None else []:
                if not isinstance(scope.expression, exp.Select):
                    continue
                for leaf, _nested, _origin in _conditions(scope):
                    shaped = _string_conjunct(leaf)
                    based = _base_column(shaped[1], scope) if shaped else None
                    found = _resolve(based[0], lake) if based else None
                    if not shaped or not based or not found or not _granted(*found, grantable):
                        continue
                    # Filters on one column of one SELECT are read together: an OR over
                    # three spellings is one choice, not three partial ones.
                    slot = seen.setdefault((*found, based[1]), ([], []))
                    slot[shaped[2] == "neg"].append(
                        _on_base(shaped[0], based[1], dialect=_sql_dialect(con))
                    )
        for (schema, table, column), picks in seen.items():
            rel, ident = f"{quote_ident(schema)}.{quote_ident(table)}", quote_ident(column)
            kinds = {str(r[0]).lower(): str(r[1]).upper() for r in _describe(con, rel)}
            if not any(t in kinds.get(column.lower(), "") for t in _STRING_TYPES):
                continue
            stored = _distinct(con, rel, ident, None)
            if len(stored) > MAX_VALUES:
                continue
            shown = _shown(table, column, stored)
            for conds, negative in ((picks[0], False), (picks[1], True)):
                if not conds:
                    continue
                chosen = set(_distinct(con, rel, ident, " OR ".join(f"({c})" for c in conds)))
                missed = [v for v in _reach(chosen, stored) if v in shown]
                if chosen and chosen <= shown and missed:
                    named = Lookalike(column, tuple(sorted(chosen)), tuple(missed), negative)
                    out.append(named)
    except Exception:  # noqa: BLE001 - see the docstring
        return []
    finally:
        if con is not None:
            con.close()
    return out


def _shown(table: str, column: str, stored: list[str]) -> set[str]:
    from dms_core.pii import classify_column

    if column_classed_personal(table, column, stored):
        return set()
    return {v for v in stored if classify_column(column, [v], table=table) is None}


def _describe(con: Any, rel: str) -> list[tuple[Any, ...]]:
    return con.execute(f"DESCRIBE {rel}").fetchall()


def _distinct(con: Any, rel: str, ident: str, cond: str | None) -> list[str]:
    where = f"{ident} IS NOT NULL" + (f" AND ({cond})" if cond else "")
    rows = con.execute(
        f"SELECT DISTINCT CAST({ident} AS VARCHAR) AS v FROM {rel} WHERE {where} "
        f"ORDER BY v LIMIT {MAX_VALUES + 1}"
    ).fetchall()
    return [str(r[0]) for r in rows]
