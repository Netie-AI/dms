"""PARSE-COVERAGE-02 (dms#947): a figure over cast text is served only when the cast read
every filled cell the figure covers, and read it as the number written there.

``SUM(TRY_CAST(cost AS DOUBLE))`` over ``300``, ``1,200`` and ``RM 5000`` is 300: the two
cells that do not parse become NULL and vanish. ``REPLACE(cost, ',', '')`` turns
``1.200,50`` into 1.2005. Stripping the letters adds ``RM 5000`` to ``USD 200``. Each came
back as one plausible number with nothing beside it.

The check is data-driven (DR-0012: a check, it does not write the answer). It reads no
question text and knows no column, table or data set:

1. A value is a cast of text that an aggregate, a LIMITed ORDER BY or a window's order reads.
   Every filled cell counts. The cast may sit in a CTE or a derived table: its raw cell is
   carried out through extra projections, so the outer joins and filters decide the rows.
2. A test is a cast that a WHERE, a FILTER or a CASE condition compares, or that a list
   shows. A cell that states a number or a date the SQL missed is unread whatever the branch
   does. A cell that states none (``TBC``) is in no comparison and is fairly left out.
3. The probe is that SELECT's own FROM, JOIN and WHERE, grouped by the raw cell. A plain
   number is only counted. Every other cell comes back with the value the statement gave
   it. A condition on the cast is loosened for cells that are not plain numbers.
4. ``text_numbers.read_cell`` reads each of those cells a second way. A cell with no value
   was dropped, a cell with another value was misread (67.10 cast to 67 is one), and two
   currencies, or debits and credits, cannot be added. A blank cell is not a dropped cell.
5. ``cost > '1000'`` on a column of numbers compares text, and ``MAX(cost)`` or ``ORDER BY
   cost LIMIT 1`` ranks it. Refused when a cell falls on the other side, or another cell comes
   first, than the numbers say. ``=`` and ``<>`` are left alone.
6. ``1.2M`` with no currency and no other size in the column is 1.2 or 1.2 million. The writer
   is told once, and the figure says which was taken.

A column that is not text costs no query. Text where every cell is a plain number costs one
for each distinct thing read. A probe that cannot run falls back to the whole column; when
that cannot run either, or finds something, the figure is not served (fail closed).

On by default. ``DMS_PARSE_COVERAGE=0`` turns it off: no probe runs and no text changes.

Not covered: a second ORDER BY key that is raw text, a sorted list with no LIMIT, ``LIKE
'2024%'`` on dates written two ways, a cast in a JOIN condition or a PIVOT, dates that parse
two ways (03/04/2024), and a column that writes ``1.200`` for 1200 with no other cell showing
which it is.
"""

from __future__ import annotations

import math
import operator
import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.scope import Scope, traverse_scope

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.stated_values import (
    _STRING_TYPES,
    _granted,
    _lake_relations,
    _resolve,
    quote_ident,
)
from dms_executor.text_numbers import PERCENT, Reading, agrees, dot_thousands, read_cell
from dms_executor.value_variants import _group_keys, _resolved_tables

FLAG = "DMS_PARSE_COVERAGE"
REASON_NO_PARSEABLE_VALUE = "no_parseable_value"

#: Distinct odd cells one probe reads. More: not checked, so not served.
_CELLS_READ = 200_000
#: Cells read first to see that a ranked or compared column holds names, not numbers.
_SAMPLE = 200
#: Example cells a sentence names.
_EXAMPLES = 3
_DIGITS = "0123456789"
#: A date written in digits, the only text beside an amount that a sentence quotes.
_DATED = re.compile(r"\d{1,4}([/.-])\d{1,2}\1\d{1,4}")
#: What a plain number leaves once its digits are gone.
_PLAIN_REST = ("", ".", "-", "-.", "+", "+.")


def enabled() -> bool:
    """On unless the raw value is ``0``."""
    return os.environ.get(FLAG, "").strip() != "0"


class Unchecked(Exception):
    """The probe could not run. ``output``: the figure that could not be checked."""

    def __init__(self, output: str | None = None) -> None:
        super().__init__(output or "")
        self.output = output


@dataclass(frozen=True)
class Source:
    """Where the statement runs: a lake, a file or a connected database."""

    #: Runs one read-only statement and returns every row.
    run: Callable[[str], Sequence[Sequence[Any]]]
    #: ``(label, {column lower: declared type})`` of a table reference, None: unknown.
    table: Callable[[exp.Table], tuple[str, dict[str, str]] | None]
    dialect: str = SERVING_DIALECT
    #: The engine has DuckDB's regular expressions, so ``1,200`` need not leave it.
    regex: bool = False
    #: The engine turns text into a number without saying so (SQLite, MySQL).
    silent: bool = False
    #: Points the tables of the probe at the relations it reads.
    prepare: Callable[[list[Scope]], None] | None = None


@dataclass(frozen=True)
class Finding:
    """Why a figure over cast text is not served."""

    #: "none": a group with no readable cell. "unread": some cells were not read.
    #: "mixed": two currencies or units in one figure. "filter": a condition on the cast (or
    #: a list that shows it) met cells it could not read. "text": numbers compared as text.
    #: "rank": numbers ranked as text, ``cells`` is (what came first, what should have).
    #: "twice": the statement adds each cell to itself (``n + n``), so it is counted twice.
    #: "undecided": every cell was read, and ``1.2M`` may be 1.2 or 1.2 million. Not a
    #: refusal: the figure is served and says which was taken (``note``).
    kind: str
    output: str
    #: ``relation.column``, or a phrase when it is not one column.
    source: str
    relation: str | None
    column: str | None
    temporal: bool
    filled: int
    #: Cells that came out as nothing, and cells that came out as another number.
    dropped: int
    misread: int
    #: Unread cells that do state a number (``1,200``): the SQL failed them, not the sheet.
    stated: int = 0
    grouped: bool = False
    marks: tuple[str, ...] = ()
    #: The raw cells, most frequent first. Never shown unmasked (``examples``).
    cells: tuple[str, ...] = field(default=(), repr=False)
    #: The WHERE conditions of the SELECT that was checked, as text.
    conditions: frozenset[str] = field(default=frozenset(), repr=False)
    #: "undecided" only: the SQL read the suffix as a size.
    as_size: bool = False
    #: "mixed" only: the cells were ranked, not added.
    ranked: bool = False
    #: A plain CAST: the database itself stops on such a cell, so the statement cannot run
    #: without it either.
    loud: bool = False

    @property
    def unread(self) -> int:
        return self.dropped + self.misread

    @property
    def name(self) -> str:
        return self.column or "the column"

    def examples(self) -> tuple[str, ...]:
        """Up to three cells a person may see: none from a personal or pay column."""
        if not self.relation or not self.column:
            return ()
        numbers = self.filled - self.unread + self.stated
        words = self.unread < self.filled and 2 * numbers >= self.filled
        return showable(self.relation, self.column, self.cells, words=words)[:_EXAMPLES]

    def _as(self) -> str:
        return "a date" if self.temporal else "a number"

    def reason(self) -> str:
        """``no_parseable_value:<sentence>``, for the doors that render clause 1."""
        if self.kind == "none":
            where = " in at least one of its groups" if self.grouped else ""
            read = "a date or time" if self.temporal else "a number"
            body = (
                f"The figure {self.output} reads {self.source}, and no selected row{where} "
                f"holds a value there that reads as {read}, so the figure would state "
                "an amount the data does not hold. No figure was returned."
            )
        else:
            body = (
                f"The figure {self.output} reads {self.source}, and {self._what()}. "
                "No figure was returned."
            )
        return f"{REASON_NO_PARSEABLE_VALUE}:{body}"

    def _what(self) -> str:
        if self.kind == "mixed":
            return (
                f"that column holds amounts written in {_and(self.marks)}, which cannot be "
                f"{'ranked together' if self.ranked else 'added into one figure'}"
            )
        if self.kind == "twice":
            return "each cell there is added to itself, so it would be counted twice"
        shown = self.examples()
        such = f", for example {_quoted(shown)}" if shown else ""
        if self.kind == "filter":
            cells = "1 cell" if self.unread == 1 else f"{self.unread} cells"
            return f"{cells} there could not be compared as {self._as()}{such}"
        if self.kind == "rank":
            return f"its cells are ranked as text, not as numbers{self._swapped()}"
        if self.kind == "text":
            return f"{self.unread} of its cells compare as text, not as a number{such}"
        return (
            f"{self.unread} of the {self.filled} filled cells there could not be read "
            f"{self._how()}as {self._as()}{such}"
        )

    def _swapped(self) -> str:
        shown = self.examples()
        if len(self.cells) != 2 or len(shown) != 2:
            return ""
        return f", so '{self.cells[0]}' came where '{self.cells[1]}' should be"

    def _how(self) -> str:
        return "correctly " if self.misread else ""

    def hint(self) -> str:
        """What the writer model is told, once."""
        if self.kind == "undecided":
            return (
                f"{REASON_NO_PARSEABLE_VALUE}: {self.output} reads {self.source}, which writes "
                f"{_quoted(self.marks)} after numbers, and the SQL read them as if the letter "
                "were not there. Nothing in the column says whether it means millions or "
                "billions, or a unit. If a definition or the column name says it is a size, "
                "multiply. If not, send the same SQL again: DMS says beside the figure how "
                "the letter was read."
            )
        if self.kind == "mixed":
            return (
                f"{REASON_NO_PARSEABLE_VALUE}: {self.output} reads {self.source}, and "
                f"{self._what()}. Group by the currency or unit written in the cell and "
                "return one row for each, or call ask_person to ask which one is meant."
            )
        if self.kind == "twice":
            return (
                f"{REASON_NO_PARSEABLE_VALUE}: {self.output} reads {self.source}, and "
                f"{self._what()}. Read the column once."
            )
        if self.kind == "filter":
            told = f"{self.unread} of the cells it reads there did not come out as {self._as()}"
        elif self.kind == "rank":
            told = f"its cells are ranked as text{self._swapped()}: rank the number each states"
        elif self.kind == "text":
            told = (
                f"{self.unread} of its cells compare as text, where '900' is more than '1000'"
            )
        elif self.unread == self.filled:
            told = f"none of its {self.filled} filled cells came out as {self._as()}"
        else:
            told = (
                f"{self.unread} of its {self.filled} filled cells did not come out as "
                f"{self._as()} or came out as a different one"
            )
        shown = self.examples()
        such = f": {_quoted(shown)}" if shown and self.kind != "rank" else ""
        return (
            f"{REASON_NO_PARSEABLE_VALUE}: {self.output} reads {self.source}, and {told}{such}. "
            "The figure would be wrong, so it was not used. Write SQL that reads every way "
            "this column writes a value: thousands separators, a decimal comma, a currency "
            "or percent mark, brackets or a minus for a negative. Keep TRY_CAST. Do not "
            "filter these cells out: leaving one out is the person's choice, and DMS asks them."
        )

    def text(self) -> str:
        """What the person reads."""
        if self.kind == "mixed":
            return (
                f"The column {self.name} holds amounts written in {_and(self.marks)}, which "
                f"cannot be {'ranked' if self.ranked else 'added'} together, so I did not give a "
                "figure. Ask for one of them, or for a separate figure for each."
            )
        if self.kind == "twice":
            return (
                f"I did not give a figure, because the query added each value of {self.name} to "
                "itself, which counts it twice. Ask again, and say which figure you want."
            )
        shown = self.examples()
        such = f", for example {_quoted(shown)}" if shown else ""
        cells = "1 cell" if self.unread == 1 else f"{self.unread} cells"
        if self.kind == "rank":
            return (
                f"I did not give a figure, because {self.name} was ranked as text, not as a "
                f"number{self._swapped()}. Ask again, and say that {self.name} holds numbers."
            )
        if self.kind == "text":
            return (
                f"I did not give a figure, because {self.name} was compared as text, not as a "
                f"number, which puts {cells} on the wrong side{such}. Ask again, and say that "
                f"{self.name} holds numbers."
            )
        if self.kind == "filter":
            return (
                f"I did not give a figure, because the answer depends on {self.name}, and "
                f"{cells} there could not be read as {self._as()}{such}. Correct them in the "
                "source, then ask again."
            )
        if self.unread == self.filled:
            none = (
                f"the only filled cell in {self.name} for this question could not"
                if self.filled == 1
                else f"none of the {self.filled} filled cells in {self.name} for this question "
                "could"
            )
            return (
                f"I did not give a figure, because {none} be read {self._how()}as "
                f"{self._as()}{such}. "
                "Correct the source, then ask again."
            )
        choose = (
            "You can take the figure without them, look at them first, or correct them in the "
            "source and ask again."
            if self.can_leave_out
            else "Correct them in the source, then ask again."
        )
        return (
            f"I did not give a figure, because {self.unread} of the {self.filled} filled cells "
            f"in {self.name} could not be read {self._how()}as {self._as()}{such}. The figure "
            f"would be wrong without them. {choose}"
        )

    @property
    def can_leave_out(self) -> bool:
        """A person may choose the figure without these cells: none of them states a
        number, and other cells remain. A figure without ``1,200`` is not a choice, it is
        the wrong figure."""
        return (
            self.kind in {"none", "unread"}
            and not self.stated
            and not self.loud
            and self.unread < self.filled
        )

    def left_out_line(self) -> str:
        """Said beside a figure the person chose to take without the cells, or one that
        rests on how a letter was read."""
        if self.kind == "undecided":
            taken = "as a size, millions or billions" if self.as_size else "as a unit, not a size"
            return (
                f"{_and(self.marks)} after a number in {self.name} was read {taken}. The data "
                "does not say which it is."
            )
        shown = self.examples()
        such = f" ({_quoted(shown)})" if shown else ""
        cells = "cell" if self.unread == 1 else "cells"
        return (
            f"Left out: {self.unread} of the {self.filled} filled cells in {self.name}, "
            f"because the {cells} could not be read as {self._as()}{such}."
        )


def _quoted(values: Iterable[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _and(names: Sequence[str]) -> str:
    said = ["percent" if n == PERCENT else "no unit" if n == "" else n for n in names]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def _quotable(cell: str, *, words: bool) -> bool:
    """A cell that is an amount, a date or an empty mark (``-``). A stock code, a name or
    free text is the data itself: a sentence about how it reads has no need of it.

    ``words``: the column is mostly numbers, so a word in it (``TBC``) stands for one."""
    text = cell.strip()
    if not any(ch.isdigit() for ch in text):
        return words or not any(ch.isalpha() for ch in text)
    if _DATED.fullmatch(text):
        return True
    reading = read_cell(text)
    return reading is not None and reading.known_mark


def showable(
    relation: str, column: str, cells: Iterable[str], *, words: bool
) -> tuple[str, ...]:
    """The cells a sentence may quote. A personal or pay column quotes none."""
    listed = list(cells)
    try:
        from dms_core.pii import classify_column, pay_columns

        from dms_executor.stated_values import column_classed_personal

        table = relation.rsplit(".", 1)[-1]
        if pay_columns(table, [column]) or column_classed_personal(table, column, listed):
            return ()
        return tuple(
            v
            for v in listed
            if len(v) <= 40
            and _quotable(v, words=words)
            and classify_column(column, [v], table=table) is None
            and "'" not in v
        )
    except Exception:  # noqa: BLE001 - doubt: quote nothing
        return ()


# ------------------------------------------------------------------ the statement


@dataclass(frozen=True)
class _Atom:
    """One place an expression reads a cast of text."""

    cell: exp.Expression
    #: The cast's own value, and the value of the whole one-column expression around it.
    value: exp.Expression
    whole: exp.Expression
    to: exp.DataType
    relation: str | None
    column: str | None
    #: The SQL takes a part of the cell on purpose (``SPLIT_PART(rating, '/', 1)``).
    part: bool = False
    #: A plain CAST, which stops the statement on a cell it cannot read.
    loud: bool = False
    #: The expression adds the value to itself (``n + n``).
    twice: bool = False

    @property
    def temporal(self) -> bool:
        return bool(self.to.is_type(*exp.DataType.TEMPORAL_TYPES))

    @property
    def key(self) -> str:
        return str(self.cell.sql(dialect=SERVING_DIALECT)).lower()

    @property
    def step(self) -> float:
        """How far the cast may round. An integer may not drop a fraction (67.10 as 67)."""
        if self.to.is_type(*exp.DataType.INTEGER_TYPES):
            return 0.1
        if self.to.is_type(exp.DataType.Type.DECIMAL):
            sizes = [p.name for p in self.to.find_all(exp.DataTypeParam)]
            scale = int(sizes[1]) if len(sizes) > 1 else 0 if sizes else 3
            return min(0.1, float(10.0**-scale))
        return 0.0


@dataclass(frozen=True)
class _Carried:
    """A cast in a derived table, as the names of the projections that carry it out."""

    cell: str
    value: str
    whole: str
    to: exp.DataType
    relation: str | None
    column: str | None
    #: The SQL takes a part of the cell on purpose (``SPLIT_PART(rating, '/', 1)``).
    part: bool = False
    #: A plain CAST, which stops the statement on a cell it cannot read.
    loud: bool = False
    #: The expression adds the value to itself (``n + n``).
    twice: bool = False


@dataclass(frozen=True)
class _Raw:
    """A text column rewritten in a derived table: the projection holding the raw cell."""

    cell: str


_MARK = "__pc_atom"


class _Statement:
    """The parsed statement, with every cast of text carried to where it is aggregated."""

    def __init__(self, sql: str, source: Source) -> None:
        self.source = source
        roots = [r for r in sqlglot.parse(sql, read=source.dialect) if r is not None]
        self.root = _spell_dates(roots[0]) if len(roots) == 1 else None
        self.scopes: list[Scope] = []
        self._carried: dict[int, dict[str, list[_Carried]]] = {}
        self._raw: dict[int, dict[str, _Raw]] = {}
        self._types: dict[int, tuple[str, dict[str, str]] | None] = {}
        self._n = 0

    # -- reading -------------------------------------------------------------

    def _table(self, table: exp.Table) -> tuple[str, dict[str, str]] | None:
        if id(table) not in self._types:
            self._types[id(table)] = self.source.table(table)
        return self._types[id(table)]

    def _from(self, col: exp.Column, scope: Scope) -> Any:
        """The source of a column: a Table, a Scope, or None."""
        if col.table:
            for alias, src in scope.sources.items():
                if alias.lower() == col.table.lower():
                    return src
            return None
        found = list(scope.sources.values())
        if len(found) == 1:
            return found[0]
        for src in found:
            if isinstance(src, exp.Table):
                known = self._table(src)
                if known is not None and col.name.lower() in known[1]:
                    return src
            elif self._projection(src, col.name) is not None:
                return src
        return None

    def _leaves(self, scope: Scope) -> list[Scope]:
        if scope.union_scopes:
            return [leaf for part in scope.union_scopes for leaf in self._leaves(part)]
        return [scope] if isinstance(scope.expression, exp.Select) else []

    def _projection(self, src: Any, name: str) -> tuple[exp.Expression, Scope] | None:
        if not isinstance(src, Scope):
            return None
        for leaf in self._leaves(src)[:1]:
            for proj in leaf.expression.expressions:
                if proj.alias_or_name.lower() == name.lower() and not proj.is_star:
                    return (proj.this if isinstance(proj, exp.Alias) else proj), leaf
            if any(p.is_star for p in leaf.expression.expressions) and len(leaf.sources) == 1:
                return exp.column(name), leaf
        return None

    def base(self, col: exp.Column, scope: Scope, depth: int = 0) -> tuple[str, str, str] | None:
        """(relation, column, type) one column reads, through rewriting projections."""
        src = self._from(col, scope)
        if isinstance(src, exp.Table):
            known = self._table(src)
            if known is None:
                return None
            kind = known[1].get(col.name.lower())
            return None if kind is None else (known[0], col.name, kind)
        inner = self._projection(src, col.name)
        if inner is None or depth >= 8:
            return None
        body = _picked(inner[0])
        named = {c.name.lower(): c for c in _columns(body)}
        if len(named) != 1 or _reads_number(body):
            return None
        return self.base(next(iter(named.values())), inner[1], depth + 1)

    def _text(self, col: exp.Column, scope: Scope, depth: int = 0) -> bool:
        """The column holds text. Unknown counts as text: the probe then decides."""
        src = self._from(col, scope)
        if isinstance(src, exp.Table):
            known = self._table(src)
            if known is None:
                return False
            kind = known[1].get(col.name.lower())
            return kind is not None and _text_type(kind, silent=self.source.silent)
        inner = self._projection(src, col.name)
        if inner is None or depth >= 8:
            return False
        body = _picked(inner[0])
        if _reads_number(body):
            return False
        return any(self._text(c, inner[1], depth + 1) for c in _columns(body))

    def _cast_atom(self, cast: exp.Expression, scope: Scope) -> _Atom | None:
        columns = _columns(cast.this)
        if not columns or cast.this.find(exp.Window, exp.Query):
            return None
        picks = list(cast.this.find_all(exp.AggFunc))
        if any(not isinstance(a, _PICKS) for a in picks):
            return None
        if not _hands_text(cast.this):
            return None
        if not any(self._text(c, scope) for c in columns):
            return None
        names = {c.sql().lower() for c in columns}
        cell: exp.Expression = cast.this.copy()
        relation = column = None
        if len(names) == 1:
            cell = columns[0].copy()
            based = self.base(columns[0], scope)
            if based is not None:
                relation, column = based[0], based[1]
            src = self._from(columns[0], scope)
            raw = self._raw.get(id(src.expression), {}) if isinstance(src, Scope) else {}
            kept = raw.get(columns[0].name.lower())
            if picks:
                cell = picks[0].copy()  # ``TRY_CAST(MAX(cost) AS DOUBLE)``: one cell a group
            elif kept is not None:
                cell = exp.column(kept.cell, table=columns[0].table or None, quoted=True)
        value = exp.TryCast(this=cast.this.copy(), to=cast.args["to"].copy())
        part = cast.this.find(*_PARTS) is not None
        loud = (
            not isinstance(cast, exp.TryCast)
            and not self.source.silent
            and cast.find_ancestor(exp.Try) is None
        )
        return _Atom(cell, value, value, cast.args["to"].copy(), relation, column, part, loud)

    def atoms(
        self, expr: exp.Expression, scope: Scope, *, values: bool = False
    ) -> list[tuple[exp.Expression, _Atom]]:
        """Each node of ``expr`` that reads a cast of text, with what it reads.

        ``values``: only where the cast's own value goes into the result, not where a
        condition compares it (``_tests``)."""
        out: list[tuple[exp.Expression, _Atom]] = []

        def walk(node: Any) -> None:
            if not isinstance(node, exp.Expression) or isinstance(node, exp.Query):
                return
            if values and isinstance(node, _TESTS):
                return
            if values and isinstance(node, exp.Case | exp.If):
                for arm in _arms(node):
                    walk(arm)
                return
            if _is_cast(node):
                atom = None
                if not any(_is_cast(n) for n in node.this.walk()):
                    atom = self._cast_atom(node, scope)
                if atom is not None:
                    out.append((node, atom))
                    return
            if isinstance(node, exp.Column):
                src = self._from(node, scope)
                carried = (
                    self._carried.get(id(src.expression), {}) if isinstance(src, Scope) else {}
                )
                for c in carried.get(node.name.lower(), []):
                    at = node.table or None
                    out.append(
                        (
                            node,
                            _Atom(
                                exp.column(c.cell, table=at, quoted=True),
                                exp.column(c.value, table=at, quoted=True),
                                exp.column(c.whole, table=at, quoted=True),
                                c.to,
                                c.relation,
                                c.column,
                                c.part,
                                c.loud,
                                c.twice,
                            ),
                        )
                    )
                return
            for child in node.iter_expressions():
                walk(child)

        walk(expr)
        return out

    # -- carrying casts out of derived tables ----------------------------------

    def prepare(self) -> None:
        if self.root is None:
            return
        if self.source.silent:
            self.scopes = list(traverse_scope(self.root))
            for scope in self.scopes:
                self._spell_out(scope)
        self.scopes = list(traverse_scope(self.root))
        in_union = {
            id(leaf.expression)
            for s in self.scopes
            if s.union_scopes
            for leaf in self._leaves(s)
        }
        for scope in self.scopes:
            if scope.union_scopes:
                if isinstance(scope.expression, exp.Union) and _is_relation(scope.expression):
                    self._carry_union(scope)
            elif id(scope.expression) not in in_union and _is_relation(scope.expression):
                self._carry_select(scope)

    def _spell_out(self, scope: Scope) -> None:
        """``SUM(cost)`` over text, on an engine that casts it silently, is a cast."""
        if not isinstance(scope.expression, exp.Select):
            return
        for agg in list(scope.expression.find_all(exp.Sum, exp.Avg)):
            if agg.find_ancestor(exp.Select) is not scope.expression:
                continue
            for node in _summed(agg.this):
                if any(self._text(c, scope) for c in _columns(node)):
                    node.replace(exp.cast(node.copy(), "DOUBLE"))

    def _name(self, what: str) -> str:
        self._n += 1
        return f"__pc_{what}{self._n}"

    def _carry_select(self, scope: Scope) -> None:
        select = scope.expression
        if not isinstance(select, exp.Select):
            return
        carried: dict[str, list[_Carried]] = {}
        raws: dict[str, _Raw] = {}
        for src in scope.sources.values():
            if isinstance(src, Scope) and any(p.is_star for p in select.expressions):
                carried.update(self._carried.get(id(src.expression), {}))
                raws.update(self._raw.get(id(src.expression), {}))
        group = select.args.get("group")
        plain = group is not None or not any(
            f.find_ancestor(exp.Window) is None and f.find_ancestor(exp.Select) is select
            for f in select.find_all(exp.AggFunc)
        )
        #: A cell read by a grouped SELECT is grouped on too, or it could not be carried.
        cells: list[exp.Expression] = []
        extra: list[exp.Expression] = []
        for proj in list(select.expressions):
            name = proj.alias_or_name.lower()
            if proj.is_star or not name or not plain:
                continue
            body = proj.this if isinstance(proj, exp.Alias) else proj
            for atom in self._by_cell(body, scope, values=True):
                names = [self._name(k) for k in ("cell", "value", "whole")]
                if not atom.cell.find(exp.AggFunc):
                    cells.append(atom.cell)
                extra += [
                    exp.alias_(atom.cell.copy(), names[0], quoted=True),
                    exp.alias_(atom.value.copy(), names[1], quoted=True),
                    exp.alias_(atom.whole.copy(), names[2], quoted=True),
                ]
                carried.setdefault(name, []).append(
                    _Carried(
                        names[0], names[1], names[2], atom.to, atom.relation, atom.column,
                        atom.part, atom.loud, atom.twice,
                    )
                )
            if name in carried or isinstance(body, exp.Literal) or _aggregated(body):
                continue
            cols = {c.sql().lower(): c for c in _columns(body)}
            if len(cols) == 1 and self._text(next(iter(cols.values())), scope):
                col = next(iter(cols.values()))
                src = self._from(col, scope)
                kept = (
                    self._raw.get(id(src.expression), {}).get(col.name.lower())
                    if isinstance(src, Scope)
                    else None
                )
                if kept is None and isinstance(body, exp.Column):
                    continue
                cell: exp.Expression = (
                    col.copy()
                    if kept is None
                    else exp.column(kept.cell, table=col.table or None, quoted=True)
                )
                raws[name] = _Raw(self._name("raw"))
                cells.append(cell)
                extra.append(exp.alias_(cell, raws[name].cell, quoted=True))
        if group is not None and not group.args.get("all"):
            by = {g.sql().lower() for g in group.expressions}
            for cell in cells:
                if cell.sql().lower() not in by:
                    by.add(cell.sql().lower())
                    group.append("expressions", cell.copy())
        for item in extra:
            select.append("expressions", item)
        self._carried[id(select)] = carried
        self._raw[id(select)] = raws

    def _carry_union(self, scope: Scope) -> None:
        leaves = self._leaves(scope)
        if not leaves or any(
            p.is_star for leaf in leaves for p in leaf.expression.expressions
        ):
            return
        width = min(len(leaf.expression.expressions) for leaf in leaves)
        carried: dict[str, list[_Carried]] = {}
        for i in range(width):
            found: list[_Atom | None] = []
            for leaf in leaves:
                proj = leaf.expression.expressions[i]
                body = proj.this if isinstance(proj, exp.Alias) else proj
                atoms = [] if body.find(exp.AggFunc) else self._by_cell(body, leaf, values=True)
                found.append(atoms[0] if atoms else None)
            first = next((a for a in found if a is not None), None)
            if first is None:
                continue
            names = [self._name(k) for k in ("cell", "value", "whole")]
            for leaf, atom in zip(leaves, found, strict=True):
                parts: list[exp.Expression] = [
                    exp.cast(exp.null(), "VARCHAR"),
                    exp.Cast(this=exp.null(), to=first.to.copy()),
                    exp.Cast(this=exp.null(), to=first.to.copy()),
                ]
                if atom is not None:
                    parts = [atom.cell.copy(), atom.value.copy(), atom.whole.copy()]
                for name, part in zip(names, parts, strict=True):
                    leaf.expression.append("expressions", exp.alias_(part, name, quoted=True))
            label = leaves[0].expression.expressions[i].alias_or_name.lower()
            carried[label] = [
                _Carried(
                    names[0], names[1], names[2], first.to, first.relation, first.column,
                    first.part, any(a.loud for a in found if a is not None),
                    any(a.twice for a in found if a is not None),
                )
            ]
        self._carried[id(scope.expression)] = carried

    def _by_cell(
        self, expr: exp.Expression, scope: Scope, *, values: bool = False
    ) -> list[_Atom]:
        """One atom per raw cell ``expr`` reads. Two casts of one cell are one reading
        (``COALESCE(TRY_CAST(c ..), TRY_CAST(REPLACE(c ..) ..))``)."""
        found = self.atoms(expr, scope, values=values)
        groups: dict[str, list[tuple[exp.Expression, _Atom]]] = {}
        for node, atom in found:
            groups.setdefault(atom.key, []).append((node, atom))
        out: list[_Atom] = []
        for members in groups.values():
            node, atom = members[0]
            names = {c.sql().lower() for n, _ in members for c in _columns(n)}
            top = node
            while (
                top is not expr
                and isinstance(top.parent, exp.Expression)
                and not isinstance(top.parent, _TOPS)
                and not (isinstance(top.parent, exp.If) and top.parent.this is top)
                and {c.sql().lower() for c in _columns(top.parent)} <= names
            ):
                top = top.parent
            if isinstance(top, exp.If) and isinstance(top.parent, exp.Case):
                top = top.parent
            inside = all(any(n is m for m in top.walk()) for n, _ in members)
            whole = self.render(top, members, used=False) if inside else atom.value
            # ``n * n`` and ``n + n * 0.06`` compute with one reading of the cell. ``n + n``
            # counts the cell twice.
            same = len({a.value.sql() for _n, a in members}) == 1
            twice = any(a.twice for _n, a in members) or (
                len(members) > 1
                and any(add.left.unnest() == add.right.unnest() for add in whole.find_all(exp.Add))
            )
            value = atom.value if same else whole
            part = any(a.part for _n, a in members)
            loud = any(a.loud for _n, a in members)
            out.append(
                _Atom(
                    atom.cell, value, whole, atom.to, atom.relation, atom.column, part, loud, twice
                )
            )
        return out

    def render(
        self,
        expr: exp.Expression,
        found: list[tuple[exp.Expression, _Atom]],
        *,
        used: bool,
        strict: bool = False,
        scope: Scope | None = None,
    ) -> exp.Expression:
        """``expr`` with each atom as its value, and a constant that stands in for a missing
        value taken out. ``used``: each atom as 1 when its cell is filled, so the result is
        NULL exactly on the rows this expression does not read a cell for."""
        for i, (node, _atom) in enumerate(found):
            node.meta[_MARK] = i
        tree = expr.copy()
        for node, _atom in found:
            node.meta.pop(_MARK, None)
        def reads(node: exp.Expression) -> bool:
            return any(_MARK in n.meta for n in node.walk())

        cells = {a.key for _n, a in found} | {
            c.sql().lower() for n, _ in found for c in _columns(n)
        }

        def swap(node: exp.Expression) -> exp.Expression:
            at = node.meta.get(_MARK)
            if at is None:
                return node
            atom = found[at][1]
            if not used:
                return atom.value.copy()
            one: exp.Expression = exp.Cast(
                this=exp.Literal.string("2000-01-01") if atom.temporal else exp.Literal.number(1),
                to=atom.to.copy(),
            )
            return exp.Case().when(_filled(atom.cell), one)

        def named(cond: exp.Expression | None) -> bool:
            return cond is not None and any(c.sql().lower() in cells for c in _columns(cond))

        holder = exp.Paren(this=tree)
        keys = {a.key for _n, a in found}
        tested = list(holder.find_all(exp.Case, exp.If)) if used else []
        for case in tested:
            # ``CASE WHEN <cast> > 250 THEN <cast> END``: a cell the condition cannot read
            # could belong to the figure, so that condition does not take its row away.
            branches = _tested_arms(case)
            if scope is None or not branches or not reads(case):
                continue
            free: list[exp.Expression] = []
            loosened = False
            for test, arm in branches:
                rest = [
                    c
                    for c in _conjuncts(test)
                    if not any(a.key in keys for _n, a in self.atoms(c, scope))
                ]
                loosened = loosened or len(rest) < len(_conjuncts(test))
                if arm is not None and reads(arm):
                    free.append(_all(rest))
            if loosened and free:
                case.replace(
                    exp.Case().when(exp.or_(*[exp.paren(f) for f in free]), exp.Literal.number(1))
                )
        for node in list(holder.find_all(exp.Coalesce, exp.Greatest, exp.Least)):
            if not reads(node):
                continue
            parts = [node.this, *node.expressions]
            kept = [p for p in parts if p.find(exp.Column)]
            if kept and len(kept) < len(parts):
                node.set("this", kept[0])
                node.set("expressions", kept[1:])
        for node in list(holder.find_all(exp.If)):
            # ``CASE WHEN cost LIKE '(%' THEN -1 ELSE 1 END * <cast>`` is a sign, not a
            # stand-in: only a CASE with the cast in one of its arms can hide a cell.
            whole = node.parent if isinstance(node.parent, exp.Case) else node
            arms = [
                arm
                for i in (whole.args.get("ifs") or [node])
                for arm in (i.args.get("true"), i.args.get("false"))
                if arm is not None
            ]
            if whole.args.get("default") is not None:
                arms.append(whole.args["default"])
            if not any(reads(arm) for arm in arms):
                continue
            for arm in ("true", "false"):
                side = node.args.get(arm)
                if side is None or side.find(exp.Column):
                    continue
                # ``WHEN cost = 'TBC' THEN 0`` gives a cell a value it does not hold.
                invents = (
                    used
                    and arm == "true"
                    and not isinstance(side, exp.Null)
                    and named(node.this)
                )
                node.set(arm, exp.Literal.number(1) if invents else exp.null())
        for case in list(holder.find_all(exp.Case)):
            default = case.args.get("default")
            if not reads(case):
                continue
            if default is not None and not default.find(exp.Column):
                case.set("default", None)
            if strict and used and any(named(i.this) for i in case.args.get("ifs") or []):
                # A repair may not leave a cell out by a condition on that cell.
                case.replace(exp.Literal.number(1))
        return holder.this.transform(swap)

    # -- the probe --------------------------------------------------------------

    def withs(self, select: exp.Expression) -> list[exp.CTE]:
        """Every CTE ``select`` can see, outermost first."""
        layers: list[list[exp.CTE]] = []
        node: Any = select
        child: Any = None
        while node is not None:
            if isinstance(node, exp.With):
                before = []
                for cte in node.expressions:
                    if cte is child:
                        break
                    before.append(cte.copy())
                layers.append(before)
            else:
                with_ = node.args.get("with_") or node.args.get("with")
                if isinstance(with_, exp.With) and with_ is not child:
                    layers.append([c.copy() for c in with_.expressions])
            child, node = node, node.parent
        return [cte for layer in reversed(layers) for cte in layer]


def _columns(node: Any) -> list[exp.Column]:
    if not isinstance(node, exp.Expression):
        return []
    return [node] if isinstance(node, exp.Column) else list(node.find_all(exp.Column))


#: Where a value is compared, not used: the result is a yes or no.
_TESTS = (exp.Predicate, exp.Connector, exp.Not)
#: Where the expression around a cast ends. A function sqlglot does not know may aggregate.
_TOPS = (exp.AggFunc, exp.Anonymous, exp.Alias, exp.Select, *_TESTS)
#: Text functions that take a part of a cell. The part is not the number the cell states.
_PARTS = (
    exp.Substring, exp.Left, exp.Right, exp.SplitPart, exp.RegexpExtract, exp.Bracket,
    exp.TimeToStr, exp.Extract,
)  # fmt: skip
#: Aggregates that hand on one of the values they read.
_PICKS = (exp.Max, exp.Min, exp.AnyValue, exp.First, exp.Last, exp.ArgMax, exp.ArgMin)
#: Numeric functions of one value: over raw text they still read the text.
_WRAPS = (exp.Paren, exp.Neg, exp.Round, exp.Abs, exp.Ceil, exp.Floor, exp.Sign)
_ORDERED = (exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between)


def _all(conds: Sequence[exp.Expression]) -> exp.Expression:
    return exp.and_(*[exp.paren(c.copy()) for c in conds]) if conds else exp.true()


def _arms(node: exp.Expression) -> list[exp.Expression]:
    """The values a CASE or IF can give."""
    parts = [node] if isinstance(node, exp.If) else node.args.get("ifs") or []
    arms = [i.args.get(side) for i in parts for side in ("true", "false")]
    return [a for a in (*arms, node.args.get("default")) if a is not None]


def _tested_arms(node: exp.Expression) -> list[tuple[exp.Expression | None, Any]]:
    """(condition, value) of each branch of a CASE or IF. The ELSE has no condition."""
    if isinstance(node, exp.If):
        if isinstance(node.parent, exp.Case):
            return []
        return [(node.this, node.args.get("true")), (None, node.args.get("false"))]
    out: list[tuple[exp.Expression | None, Any]] = []
    for i in node.args.get("ifs") or []:
        test = i.this
        if node.this is not None:
            test = exp.EQ(this=node.this.copy(), expression=test.copy())
        out.append((test, i.args.get("true")))
    return [*out, (None, node.args.get("default"))]


def _aggregated(node: Any) -> bool:
    """``node`` holds an aggregate or a window of its own SELECT."""
    if not isinstance(node, exp.Expression) or isinstance(node, exp.Query):
        return False
    if isinstance(node, exp.AggFunc | exp.Window):
        return True
    return any(_aggregated(c) for c in node.iter_expressions())


def _picked(node: exp.Expression) -> exp.Expression:
    """``MAX(cost)`` over text is still a cell: the expression it picks from."""
    while isinstance(node, (exp.Paren, exp.IgnoreNulls, exp.Order, *_PICKS)):
        node = node.this
    return node


def _spell_dates(root: exp.Expression) -> exp.Expression:
    """``TRY_STRPTIME(x, f)`` is a cast to a date that gives NULL, as ``TRY_CAST`` is."""

    def spell(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Anonymous) and node.name.upper() == "TRY_STRPTIME":
            this = exp.Anonymous(
                this=node.this, expressions=[e.copy() for e in node.expressions]
            )
            return exp.TryCast(this=this, to=exp.DataType.build("TIMESTAMP"))
        return node

    return root.transform(spell)


def _summed(node: Any) -> list[exp.Expression]:
    """The text an engine has to turn into a number to add ``node`` up."""
    if isinstance(node, exp.Column):
        return [node]
    if isinstance(node, _WRAPS):
        return _summed(node.this)
    if isinstance(node, exp.Case | exp.If):
        return [n for arm in _arms(node) for n in _summed(arm)]
    if isinstance(node, exp.Add | exp.Sub | exp.Mul | exp.Div | exp.Mod):
        return [*_summed(node.left), *_summed(node.right)]
    if isinstance(node, exp.Coalesce | exp.Greatest | exp.Least):
        return [n for a in (node.this, *node.expressions) for n in _summed(a)]
    if isinstance(node, exp.Distinct):
        return [n for a in node.expressions for n in _summed(a)]
    if isinstance(node, exp.Nullif | exp.Trim | exp.Substring | exp.Replace | exp.DPipe):
        return [node]
    return []


def _numeric_literal(node: Any, *, silent: bool) -> float | None:
    """The number a quoted literal writes. Unquoted too where the engine compares as text."""
    if isinstance(node, exp.Neg):
        inner = _numeric_literal(node.this, silent=silent)
        return None if inner is None else -inner
    if not isinstance(node, exp.Literal) or not (node.is_string or silent):
        return None
    try:
        return float(str(node.this).strip())
    except ValueError:
        return None


def _may_read(root: Any, *, silent: bool) -> bool:
    """The statement has something to check. Costs no query and opens no file."""
    for node in root.walk():
        if _is_cast(node):
            return True
        if isinstance(node, exp.Anonymous) and node.name.upper() == "TRY_STRPTIME":
            return True
        if isinstance(node, _ORDERED) and (
            all(_columns(side) for side in (node.this, node.args.get("expression")))
            or any(
                _numeric_literal(side, silent=silent) is not None
                for side in (node.this, *(node.args.get(k) for k in ("expression", "low", "high")))
            )
        ):
            return True
        if isinstance(node, exp.Max | exp.Min | exp.ArgMax | exp.ArgMin | exp.Order):
            return True
    return silent


def _is_cast(node: Any) -> bool:
    if not isinstance(node, exp.Cast):
        return False
    to = node.args.get("to")
    return isinstance(to, exp.DataType) and to.is_type(
        *exp.DataType.NUMERIC_TYPES, *exp.DataType.TEMPORAL_TYPES
    )


def _hands_text(node: Any) -> bool:
    """The value of ``node`` can be the text of a cell, so a cast of it reads that text.

    A comparison, a length or a number of days made from a text column is not its text:
    ``SUM((status = 'paid')::INT)`` counts rows and reads no number out of ``status``.
    """
    if isinstance(node, _WRAPS):
        return _hands_text(node.this)
    if isinstance(node, exp.Predicate | exp.Connector | exp.Not | exp.Literal | exp.Boolean):
        return False
    if isinstance(node, exp.Case):
        branches = [i.args.get("true") for i in node.args.get("ifs") or []]
        return any(_hands_text(b) for b in (*branches, node.args.get("default")) if b)
    if isinstance(node, exp.If):
        return any(_hands_text(b) for b in (node.args.get("true"), node.args.get("false")) if b)
    if isinstance(node, exp.Coalesce | exp.Greatest | exp.Least):
        return any(_hands_text(a) for a in (node.this, *node.expressions))
    if isinstance(node, exp.Func) and not isinstance(node, exp.Cast | exp.Nullif):
        kind = annotate_types(node.copy(), dialect=SERVING_DIALECT).type
        if kind is not None and kind.is_type(
            exp.DataType.Type.BOOLEAN, *exp.DataType.INTEGER_TYPES
        ):
            return False
    return bool(_columns(node))


def _reads_number(node: exp.Expression) -> bool:
    return any(_is_cast(n) for n in node.walk()) or node.find(exp.AggFunc) is not None


def _text_type(kind: str, *, silent: bool) -> bool:
    up = kind.upper()
    return any(t in up for t in (*_STRING_TYPES, "CLOB")) or (silent and up == "")


def _is_relation(node: exp.Expression) -> bool:
    """``node`` is a CTE body or a FROM/JOIN subquery, so an extra column is harmless."""
    parent = node.parent
    if isinstance(parent, exp.CTE):
        return True
    return isinstance(parent, exp.Subquery) and isinstance(parent.parent, exp.From | exp.Join)


def _varchar(cell: exp.Expression) -> exp.Expression:
    return exp.cast(cell.copy(), "VARCHAR")


def _filled(cell: exp.Expression) -> exp.Expression:
    return exp.NEQ(this=exp.Trim(this=_varchar(cell)), expression=exp.Literal.string(""))


def _null(node: exp.Expression) -> exp.Expression:
    return exp.Is(this=exp.paren(node.copy()), expression=exp.null())


def _odd(atom: _Atom, *, regex: bool) -> exp.Expression:
    """True for a filled cell that is not simply a plain number."""
    if atom.temporal:
        return exp.and_(_filled(atom.cell), _null(atom.value))
    trimmed: exp.Expression = exp.Trim(this=_varchar(atom.cell))
    rest = trimmed.copy()
    for digit in _DIGITS:
        rest = exp.func("REPLACE", rest, exp.Literal.string(digit), exp.Literal.string(""))
    odd = exp.or_(
        exp.not_(exp.In(this=rest, expressions=[exp.Literal.string(p) for p in _PLAIN_REST])),
        exp.Like(this=trimmed.copy(), expression=exp.Literal.string("%-")),
        _null(atom.value),
    )
    if atom.step >= 0.1 and not atom.part:
        # ``TRY_CAST('67.10' AS INTEGER)`` is 67: read, and not the number in the cell.
        exact = exp.TryCast(this=trimmed.copy(), to=exp.DataType.build("DOUBLE"))
        odd = exp.or_(odd, exp.NEQ(this=exact, expression=exp.paren(atom.value.copy())))
    if regex and not atom.step:
        grouped = sqlglot.parse_one(
            f"regexp_full_match({trimmed.sql(dialect=SERVING_DIALECT)}, "
            "'-?[0-9]{1,3}(,[0-9]{3})+([.][0-9]+)?') AND "
            f"TRY_CAST(REPLACE({trimmed.sql(dialect=SERVING_DIALECT)}, ',', '') AS DOUBLE) = "
            f"({atom.value.sql(dialect=SERVING_DIALECT)})",
            read=SERVING_DIALECT,
        )
        odd = exp.and_(odd, exp.not_(exp.func("COALESCE", exp.paren(grouped), exp.false())))
    return exp.and_(_filled(atom.cell), odd)


def _conjuncts(cond: exp.Expression | None) -> list[exp.Expression]:
    if cond is None:
        return []
    if isinstance(cond, exp.Paren):
        return _conjuncts(cond.this)
    if isinstance(cond, exp.And):
        return [*_conjuncts(cond.left), *_conjuncts(cond.right)]
    return [cond]


@dataclass(frozen=True)
class _Target:
    """One figure and one cell it reads, in one SELECT."""

    scope: Scope
    output: str
    #: The aggregate argument, None when only the WHERE reads the cell.
    arg: exp.Expression | None
    found: list[tuple[exp.Expression, _Atom]]
    atom: _Atom
    conds: list[exp.Expression]
    keys: list[exp.Expression]


def _arguments(agg: exp.AggFunc) -> list[exp.Expression]:
    """Every expression an aggregate reads: ``ARG_MAX(item, cost)`` and
    ``FIRST(item ORDER BY cost)`` read ``cost`` too."""
    out: list[exp.Expression] = []
    todo = [agg.this, agg.args.get("expression"), *agg.expressions]
    while todo:
        node = todo.pop(0)
        if isinstance(node, exp.Distinct):
            todo += node.expressions
        elif isinstance(node, exp.Order):
            todo += [node.this, *(o.this for o in node.expressions)]
        elif isinstance(node, exp.Expression):
            out.append(node)
    return out


def _conditions(
    stmt: _Statement, expr: Any, scope: Scope, inside: list[exp.Expression]
) -> list[tuple[exp.Expression, list[exp.Expression]]]:
    """Each condition ``expr`` tests, with the other conditions a row has met to reach it."""
    out: list[tuple[exp.Expression, list[exp.Expression]]] = []

    def walk(node: Any, inside: list[exp.Expression]) -> None:
        if not isinstance(node, exp.Expression):
            return
        if isinstance(node, exp.Query | exp.AggFunc | exp.Window):
            return
        if isinstance(node, _TESTS):
            out.append((node, inside))
            return
        if isinstance(node, exp.Case | exp.If):
            for test, arm in _tested_arms(node):
                met = inside
                if test is not None:
                    out.append((test, inside))
                    met = inside + [c for c in _conjuncts(test) if not stmt.atoms(c, scope)]
                walk(arm, met)
            return
        for child in node.iter_expressions():
            walk(child, inside)

    walk(expr, inside)
    return [(c, met) for c, met in out if not _aggregated(c)]


def _order_keys(select: exp.Select) -> list[exp.Expression]:
    """The ORDER BY expressions, a position or an output name read as what it names."""
    order = select.args.get("order")
    named = {p.alias.lower(): p.this for p in select.expressions if isinstance(p, exp.Alias)}
    out: list[exp.Expression] = []
    for item in order.expressions if order is not None else []:
        key = item.this
        if isinstance(key, exp.Literal) and not key.is_string:
            at = int(key.this) - 1 if str(key.this).isdigit() else -1
            if 0 <= at < len(select.expressions):
                key = select.expressions[at].unalias()
        elif isinstance(key, exp.Column) and not key.table:
            key = named.get(key.name.lower(), key)
        out.append(key)
    return out


def _targets(stmt: _Statement) -> list[_Target]:
    """What the probe has to look at, in every SELECT of the statement.

    A value: a cast an aggregate, a LIMITed ORDER BY or a window's order reads. Every filled
    cell counts. A test: a cast some condition compares, or a list shows. There a cell that
    states no number is fairly left out, and one that states a number the SQL missed is not.
    """
    out: list[_Target] = []
    seen: set[tuple[Any, ...]] = set()

    def add(
        scope: Scope,
        output: str,
        arg: exp.Expression | None,
        atom: _Atom,
        conds: list[exp.Expression],
        keys: list[exp.Expression],
    ) -> None:
        mark = (
            id(scope.expression),
            atom.key,
            arg.sql() if arg is not None else atom.value.sql(),
            arg is None,
            tuple(sorted({c.sql() for c in conds})),
            tuple(k.sql() for k in keys) if arg is not None else (),
        )
        if mark not in seen:
            seen.add(mark)
            found = stmt.atoms(arg, scope, values=True) if arg is not None else []
            out.append(_Target(scope, output, arg, found, atom, conds, keys))

    for scope in stmt.scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        where = select.args.get("where")
        base = _conjuncts(where.this if where else None)
        places = [
            (proj.alias_or_name or f"column {i + 1}", proj)
            for i, proj in enumerate(select.expressions)
            if not proj.alias_or_name.startswith("__pc_")
        ]
        first = places[0][0] if places else "this figure"
        for clause in ("having", "qualify"):
            if select.args.get(clause) is not None:
                places.append(("this figure", select.args[clause].this))
        ordered = _order_keys(select)
        places += [("this figure", key) for key in ordered]
        keys = [k for k in _group_keys(select) if not _aggregated(k)]
        read: set[str] = set()
        tests: list[tuple[str, exp.Expression, list[exp.Expression]]] = []
        for output, place in places:
            tests += [(output, c, met) for c, met in _conditions(stmt, place, scope, base)]
            for agg in place.find_all(exp.AggFunc):
                if agg.find_ancestor(exp.Select) is not select:
                    continue
                conds, at = list(base), agg.parent
                while isinstance(at, exp.IgnoreNulls | exp.RespectNulls):
                    at = at.parent
                if isinstance(at, exp.Filter):
                    test = at.expression.this
                    tests.append((output, test, base))
                    conds += _conjuncts(test)
                    at = at.parent
                split = list(keys)
                if isinstance(at, exp.Window):
                    split += list(at.args.get("partition_by") or [])
                for arg in _arguments(agg):
                    tests += [(output, c, met) for c, met in _conditions(stmt, arg, scope, conds)]
                    for atom in stmt._by_cell(arg, scope, values=True):
                        if isinstance(agg, exp.Count | exp.CountIf):
                            add(scope, output, None, atom, conds, [])
                            continue
                        read.add(atom.key)
                        add(scope, output, arg, atom, conds, split)
            for window in place.find_all(exp.Window):
                order = window.args.get("order")
                if order is None or window.find_ancestor(exp.Select) is not select:
                    continue
                for item in order.expressions:
                    for atom in stmt._by_cell(item.this, scope, values=True):
                        add(scope, output, item.this, atom, base,
                            list(window.args.get("partition_by") or []))
        cut = select.args.get("limit") is not None
        for key in ordered:
            if not _aggregated(key):
                for atom in stmt._by_cell(key, scope, values=True):
                    add(scope, first, key if cut else None, atom, base, [])
        if not _is_relation(select):
            for output, place in places[: len(select.expressions)]:
                if not _aggregated(place) and place in select.expressions:
                    for atom in stmt._by_cell(place, scope, values=True):
                        add(scope, output, None, atom, base, [])
        for output, test, met in tests:
            if not _aggregated(test):
                for atom in stmt._by_cell(test, scope):
                    add(scope, output, None, atom, [*met, *_conjuncts(test)], [])
        for cond in base:
            for atom in stmt._by_cell(cond, scope):
                if atom.key not in read:
                    add(scope, first, None, atom, base, [])
    return out


@dataclass(frozen=True)
class _Compared:
    """Text compared with a quoted number (``cost > '1000'``) or with other text
    (``cost > budget``)."""

    scope: Scope
    output: str
    test: exp.Expression
    side: exp.Expression
    #: The other column, when it is not a literal.
    other: exp.Expression | None
    #: What the numbers would answer. The second one is unused beside a literal.
    truth: Callable[[float, float], bool]
    conds: list[exp.Expression]
    relation: str | None
    column: str | None


def _compared(stmt: _Statement) -> list[_Compared]:
    out: list[_Compared] = []
    silent = stmt.source.silent
    for scope in stmt.scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        where = select.args.get("where")
        base = _conjuncts(where.this if where else None)
        for test in select.find_all(*_ORDERED):
            if test.find_ancestor(exp.Select) is not select or _aggregated(test):
                continue
            side, truth = _truth(test, silent=silent)
            other: exp.Expression | None = None
            if side is None and type(test) in _OPS and _columns(test.expression):
                side, other, truth = test.this, test.expression, _OPS[type(test)]
            if side is None or truth is None:
                continue
            col = _text_column(stmt, side, scope)
            if col is None or (other is not None and _text_column(stmt, other, scope) is None):
                continue
            based = stmt.base(col, scope)
            kept = [c for c in base if not any(n is test for n in c.walk())]
            name = select.expressions[0].alias_or_name if select.expressions else ""
            out.append(
                _Compared(
                    scope, name or "this figure", test, side, other, truth, kept,
                    based[0] if based else None, based[1] if based else None,
                )
            )
    return out


_OPS: dict[type, Callable[[float, float], bool]] = {
    exp.GT: operator.gt, exp.GTE: operator.ge, exp.LT: operator.lt, exp.LTE: operator.le,
}  # fmt: skip


def _text_column(stmt: _Statement, side: Any, scope: Scope) -> exp.Column | None:
    """The one text column whose own text ``side`` hands on, uncast. None: not that."""
    if not isinstance(side, exp.Expression) or _aggregated(side) or side.find(exp.Query):
        return None
    if not _hands_text(side) or any(_is_cast(n) for n in side.walk()):
        return None
    leaves = _arms(side) if isinstance(side, exp.Case | exp.If) else [side]
    cols = {c.sql().lower(): c for leaf in leaves for c in _columns(leaf)}
    if len(cols) != 1:
        return None
    col = next(iter(cols.values()))
    return col if stmt._text(col, scope) else None


def _truth(
    test: exp.Expression, *, silent: bool
) -> tuple[exp.Expression | None, Callable[[float, float], bool] | None]:
    """(the text side, the comparison read as numbers)."""
    if isinstance(test, exp.Between):
        low = _numeric_literal(test.args.get("low"), silent=silent)
        high = _numeric_literal(test.args.get("high"), silent=silent)
        if low is None or high is None:
            return None, None
        return test.this, lambda v, _: low <= v <= high
    op = _OPS[type(test)]
    right = _numeric_literal(test.expression, silent=silent)
    if right is not None:
        return test.this, lambda v, _: op(v, right)
    left = _numeric_literal(test.this, silent=silent)
    if left is not None:
        return test.expression, lambda v, _: op(left, v)
    return None, None


def _states(cell: Any, *, money: bool) -> Reading | None:
    """The number a cell states, a code or a word with a number in it stating none."""
    reading = read_cell(str(cell), money=money)
    return reading if reading is not None and reading.known_mark else None


def _names_only(
    stmt: _Statement, select: exp.Select, side: exp.Expression, conds: list[exp.Expression]
) -> bool:
    """A first look at a few cells: none states a number, so text order is the right order.

    It keeps ``ORDER BY name LIMIT 10`` over a long table to one short read."""
    inner = exp.Select().select(exp.alias_(_varchar(side), "__pc_c", quoted=True))
    built = _select_from(select, inner).where(_all([*conds, _filled(side)])).limit(_SAMPLE)
    ctes = stmt.withs(select)
    if ctes:
        built.set("with_" if "with_" in built.arg_types else "with", exp.With(expressions=ctes))
    rows = stmt.source.run(str(built.sql(dialect=stmt.source.dialect)))
    return all(_states(r[0], money=False) is None for r in rows)


def _judge_text(stmt: _Statement, c: _Compared) -> Finding | None:
    """Cells the text comparison puts on the other side than their numbers.

    ``'300' > '1000'`` is true and ``'1,200' > '1000'`` is false. A column that mostly holds
    something else (codes, names) is compared as text on purpose.
    """
    select = c.scope.expression
    sides = [c.side] if c.other is None else [c.side, c.other]
    if any(_names_only(stmt, select, side, c.conds) for side in sides):
        return None
    names = [f"__pc_c{i}" for i in range(len(sides))]
    inner = exp.Select()
    for name, side in zip(names, sides, strict=True):
        inner.append("expressions", exp.alias_(_varchar(side), name, quoted=True))
    said_true = exp.Case().when(exp.paren(c.test.copy()), exp.Literal.number(1))
    inner.append(
        "expressions", exp.alias_(said_true.else_(exp.Literal.number(0)), "__pc_t", quoted=True)
    )
    filled_in = [_filled(side) for side in sides]
    rows = stmt.source.run(
        _grouped_sql(stmt, select, inner, [*c.conds, *filled_in], [*names, "__pc_t"])
    )
    filled = stated = 0
    numbers = [0] * len(sides)
    bad: dict[str, int] = {}
    marks: set[str] = set()
    money = [_money(str(r[i]) for r in rows) for i in range(len(sides))]
    for *cells, said, n in rows:
        readings = [_states(v, money=m) for v, m in zip(cells, money, strict=True)]
        filled += n
        for i, reading in enumerate(readings):
            numbers[i] += n if reading is not None else 0
        left, right = readings[0], readings[-1]
        if left is None or right is None:
            wrong = bool(said)
        else:
            if c.other is not None and left.money and right.money and left.mark != right.mark:
                marks |= {str(left.mark), str(right.mark)}
            wrong = not any(
                c.truth(v, w) == bool(said) for v in left.values for w in right.values
            )
        if wrong:
            text = str(cells[0]).strip()
            bad[text] = bad.get(text, 0) + n
            stated += n if left is not None else 0
    if any(2 * k < filled for k in numbers) or not (bad or marks):
        return None
    if len(rows) > _CELLS_READ:
        raise Unchecked(c.output)
    return Finding(
        kind="mixed" if marks else "text",
        output=c.output,
        source=f"{c.relation}.{c.column}" if c.column else "the column it reads",
        relation=c.relation,
        column=c.column,
        temporal=False,
        filled=filled,
        dropped=0,
        misread=sum(bad.values()),
        stated=stated,
        marks=tuple(sorted(marks)),
        cells=tuple(sorted(bad, key=lambda k: (-bad[k], k))),
        conditions=frozenset(k.sql() for k in c.conds),
        ranked=bool(marks),
    )


@dataclass(frozen=True)
class _Rank:
    """Rows picked by the order of raw text: ``MAX(cost)``, ``ORDER BY cost LIMIT 3``."""

    scope: Scope
    output: str
    side: exp.Expression
    descending: bool
    #: The places of the order that are used. None: every place (a window's rank).
    start: int
    stop: int | None
    conds: list[exp.Expression]
    #: Each group is ranked on its own.
    keys: list[exp.Expression]
    #: ``ORDER BY MAX(cost)``: the ranked cells are one a group of this SELECT.
    grouped: bool
    relation: str | None
    column: str | None


def _whole(node: Any) -> int | None:
    value = node.expression if isinstance(node, exp.Limit | exp.Offset) else None
    return int(value.name) if isinstance(value, exp.Literal) and value.name.isdigit() else None


def _ranked(stmt: _Statement) -> list[_Rank]:
    out: list[_Rank] = []
    seen: set[tuple[Any, ...]] = set()

    def add(
        scope: Scope,
        output: str,
        side: Any,
        descending: bool,
        places: tuple[int, int | None],
        conds: list[exp.Expression],
        keys: list[exp.Expression],
    ) -> None:
        grouped = isinstance(side, exp.Expression) and _aggregated(side)
        raw = _picked(side) if grouped else side
        if grouped and not isinstance(side, (exp.Max, exp.Min, exp.AnyValue, exp.IgnoreNulls)):
            return
        col = _text_column(stmt, raw, scope)
        if col is None:
            return
        mark = (id(scope.expression), side.sql(), descending, places,
                tuple(c.sql() for c in conds), tuple(k.sql() for k in keys))
        if mark in seen:
            return
        seen.add(mark)
        based = stmt.base(col, scope)
        out.append(
            _Rank(scope, output, side, descending, places[0], places[1], conds, keys, grouped,
                  based[0] if based else None, based[1] if based else None)
        )

    for scope in stmt.scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        where = select.args.get("where")
        base = _conjuncts(where.this if where else None)
        keys = [k for k in _group_keys(select) if not _aggregated(k)]
        first = select.expressions[0].alias_or_name if select.expressions else ""
        first = first or "this figure"
        for agg in select.find_all(exp.Max, exp.Min, exp.ArgMax, exp.ArgMin, exp.First, exp.Last):
            if agg.find_ancestor(exp.Select) is not select:
                continue
            home = agg.find_ancestor(exp.Alias)
            output = home.alias if home is not None else first
            conds, at = list(base), agg.parent
            while isinstance(at, exp.IgnoreNulls | exp.RespectNulls):
                at = at.parent
            if isinstance(at, exp.Filter):
                conds += _conjuncts(at.expression.this)
                at = at.parent
            split = list(keys)
            if isinstance(at, exp.Window):
                split += list(at.args.get("partition_by") or [])
            top = (0, 1)
            if isinstance(agg, exp.ArgMax | exp.ArgMin):
                add(scope, output, agg.expression, isinstance(agg, exp.ArgMax), top, conds, split)
            elif isinstance(agg, exp.Max | exp.Min):
                side = agg.this
                if isinstance(side, exp.Distinct) and side.expressions:
                    side = side.expressions[0]
                add(scope, output, side, isinstance(agg, exp.Max), top, conds, split)
            elif isinstance(agg.this, exp.Order) and agg.this.expressions:
                by = agg.this.expressions[0]
                last = isinstance(agg, exp.Last)
                add(scope, output, by.this, bool(by.args.get("desc")) != last, top, conds, split)
        for window in select.find_all(exp.Window):
            order = window.args.get("order")
            if order is None or window.find_ancestor(exp.Select) is not select:
                continue
            by = order.expressions[0]
            add(scope, first, by.this, bool(by.args.get("desc")), (0, None), base,
                list(window.args.get("partition_by") or []))
        order, limit = select.args.get("order"), _whole(select.args.get("limit"))
        if order is not None and limit is not None:
            skip = _whole(select.args.get("offset")) or 0
            add(scope, first, _order_keys(select)[0], bool(order.expressions[0].args.get("desc")),
                (skip, skip + limit), base, [])
    return out


def _judge_rank(stmt: _Statement, r: _Rank) -> Finding | None:
    """The text order puts another number in a place than the numbers do.

    ``'90'`` is the last of 300, 1200 and 90 as text. Judged on the places that are used, so
    years and padded codes, which sort alike both ways, are served.
    """
    select = r.scope.expression
    raw = _picked(r.side) if r.grouped else r.side
    if _names_only(stmt, select, raw, r.conds):
        return None
    names = [f"__pc_g{i}" for i in range(len(r.keys))]
    inner = exp.Select()
    for name, key in zip(names, r.keys, strict=True):
        inner.append("expressions", exp.alias_(key.copy(), name, quoted=True))
    cell = exp.cast(r.side.copy(), "VARCHAR")
    inner.append("expressions", exp.alias_(cell, "__pc_c", quoted=True))
    if r.grouped:
        by = _group_keys(select)
        if by:
            inner.set("group", exp.Group(expressions=[k.copy() for k in by]))
        if select.args.get("having") is not None:
            inner.set("having", select.args["having"].copy())
    kept = [*r.conds, exp.not_(_null(raw))]
    rows = stmt.source.run(_grouped_sql(stmt, select, inner, kept, [*names, "__pc_c"]))
    money = _money(str(row[-2]) for row in rows if row[-2] is not None)
    groups: dict[tuple[str, ...], list[tuple[str, Reading | None, int]]] = {}
    filled = numbers = 0
    for *group, text, n in rows:
        if text is None:
            continue
        reading = _states(text, money=money)
        groups.setdefault(tuple(str(k) for k in group), []).append((str(text), reading, n))
        if str(text).strip():
            filled += n
            numbers += n if reading is not None else 0
    if 2 * numbers < filled or not numbers:
        return None
    base = {
        "output": r.output,
        "source": f"{r.relation}.{r.column}" if r.column else "the column it reads",
        "relation": r.relation,
        "column": r.column,
        "temporal": False,
        "filled": filled,
        "dropped": 0,
        "misread": 0,
        "conditions": frozenset(c.sql() for c in r.conds),
    }
    if len(rows) > _CELLS_READ:
        # Too many to rank a second way. That the SQL ranks numbers as text is certain.
        return Finding(kind="rank", stated=1, **base)  # type: ignore[arg-type]
    for cells in groups.values():
        units = {g.mark or "" for _t, g, _n in cells if g is not None}
        if len(units - {""}) > 1 or units == {PERCENT, ""}:
            marks = tuple(sorted(units - {""})) if len(units - {""}) > 1 else (PERCENT, "")
            return Finding(kind="mixed", marks=marks, ranked=True, **base)  # type: ignore[arg-type]
        swaps = [_swap(cells, r, at) for at in (0, -1)]
        if all(s is not None for s in swaps):
            return Finding(kind="rank", stated=1, cells=swaps[0] or (), **base)  # type: ignore[arg-type]
    return None


def _swap(
    cells: list[tuple[str, Reading | None, int]], r: _Rank, at: int
) -> tuple[str, ...] | None:
    """(the cell in a used place, the one its number belongs to), or None: no difference.

    ``at``: which reading of an undecided cell to take, the same one for every cell."""

    def places(ranked: list[tuple[str, float | None, int]]) -> list[tuple[str, float | None]]:
        out: list[tuple[str, float | None]] = []
        for text, value, n in ranked:
            room = n if r.stop is None else min(n, r.stop - len(out))
            out += [(text, value)] * (1 if r.stop is None else room)
            if r.stop is not None and len(out) >= r.stop:
                break
        return out[r.start :]

    read = [(t, g.values[at] if g is not None else None, n) for t, g, n in cells]
    by_text = places(sorted(read, key=lambda c: c[0], reverse=r.descending))
    known = [c for c in read if c[1] is not None]
    by_number = places(sorted(known, key=lambda c: c[1] or 0.0, reverse=r.descending))
    for i, (text, value) in enumerate(by_text):
        right = by_number[i] if i < len(by_number) else None
        if right is None:
            continue  # fewer numbers than places: the rest of the list is the rest
        if value is None or value != right[1]:
            return text.strip(), right[0].strip()
    return None


def _money(cells: Iterable[str]) -> bool:
    """Some cell carries a currency mark or a plain size, so an M after a number is a size."""
    return any((r := read_cell(c)) is not None and (r.money or r.sized) for c in cells)


def _probe_sql(
    stmt: _Statement, t: _Target, told: Finding | None, *, dots: bool, column_only: bool
) -> str:
    """Rows of ``(key.., state, cell, value, whole, n)``. A plain number has a NULL cell.

    state 0: the row counts. 1: a condition on the cast dropped it. 2: a condition on the
    raw cell, new since the figure was refused, dropped it."""
    select = t.scope.expression
    cell = t.atom.key
    odd = _odd(t.atom, regex=stmt.source.regex)
    if dots:
        odd = exp.or_(
            odd,
            exp.Like(
                this=exp.Trim(this=_varchar(t.atom.cell)),
                expression=exp.Literal.string("%.___"),
            ),
        )
    kept: list[exp.Expression] = []
    casts: list[exp.Expression] = []
    raws: list[exp.Expression] = []
    where_value: exp.Expression | None = None
    for cond in [] if column_only else t.conds:
        mine = [a for a in stmt._by_cell(cond, t.scope) if a.key == cell]
        if mine:
            casts.append(cond)
            where_value = where_value or mine[0].value
        elif (
            told is not None
            and told.column is not None
            and cond.sql() not in told.conditions
            and any(
                (b := stmt.base(c, t.scope)) is not None
                and (b[0], b[1].lower()) == (told.relation, told.column.lower())
                for c in _columns(cond)
            )
        ):
            raws.append(cond)
        else:
            kept.append(cond)
    loose = [
        exp.or_(exp.paren(c.copy()), exp.paren(odd.copy()))
        for c in casts
    ] + [
        exp.or_(exp.paren(c.copy()), exp.paren(_filled(t.atom.cell)))
        for c in raws
    ]
    rows = [exp.paren(c.copy()) for c in kept] + loose + [exp.paren(_filled(t.atom.cell))]
    if t.arg is not None and not column_only:
        strict = told is not None and told.column == t.atom.column
        rows.append(
            exp.not_(
                _null(stmt.render(t.arg, t.found, used=True, strict=strict, scope=t.scope))
            )
        )
    zero, one, two = (exp.Literal.number(n) for n in (0, 1, 2))
    state: exp.Expression = zero
    if casts:
        state = exp.Case().when(exp.and_(*[exp.paren(c.copy()) for c in casts]), zero).else_(one)
    if raws:
        state = exp.Case().when(exp.and_(*[exp.paren(c.copy()) for c in raws]), state).else_(two)
    value = t.atom.value
    if t.arg is not None and not column_only and len(t.found) > 0:
        # What the figure adds for the cell: NULL when the whole argument is.
        value = t.atom.value
    if where_value is not None and t.arg is not None:
        value = exp.Case().when(
            exp.EQ(this=exp.paren(state.copy()), expression=one.copy()), where_value.copy()
        ).else_(value.copy())

    def when_odd(item: exp.Expression, name: str) -> exp.Expression:
        return exp.alias_(exp.Case().when(odd.copy(), item.copy()), name, quoted=True)

    inner = exp.Select()
    names: list[str] = []
    for i, key in enumerate([] if column_only else t.keys):
        names.append(f"__pc_g{i}")
        inner.append("expressions", exp.alias_(key.copy(), names[-1], quoted=True))
    inner.append("expressions", exp.alias_(state, "__pc_state", quoted=True))
    inner.append("expressions", when_odd(_varchar(t.atom.cell), "__pc_c"))
    inner.append("expressions", when_odd(value, "__pc_v"))
    inner.append("expressions", when_odd(t.atom.whole, "__pc_w"))
    names += ["__pc_state", "__pc_c", "__pc_v", "__pc_w"]
    if not column_only:
        return _grouped_sql(stmt, select, inner, rows, names)
    src = stmt._from(t.atom.cell, t.scope) if isinstance(t.atom.cell, exp.Column) else None
    if not isinstance(src, exp.Table):
        raise Unchecked(t.output)
    return _counted_sql(stmt, inner.from_(src.copy()).where(exp.and_(*rows)), names, [])


def _grouped_sql(
    stmt: _Statement,
    select: exp.Select,
    inner: exp.Select,
    rows: Sequence[exp.Expression],
    names: list[str],
) -> str:
    """``inner``'s columns over the rows ``select`` reads, each distinct row with its count."""
    return _counted_sql(
        stmt, _select_from(select, inner).where(_all(rows)), names, stmt.withs(select)
    )


def _select_from(select: exp.Select, inner: exp.Select) -> exp.Select:
    """``inner`` over the FROM and JOINs of ``select``."""
    from_ = select.args.get("from_") or select.args.get("from")
    if from_ is None:
        raise Unchecked
    inner = inner.from_(from_.this.copy())
    inner.set("joins", [j.copy() for j in select.args.get("joins") or []])
    inner.set("laterals", [j.copy() for j in select.args.get("laterals") or []])
    return inner


def _counted_sql(
    stmt: _Statement, inner: exp.Select, names: list[str], ctes: list[exp.CTE]
) -> str:
    outer = exp.Select()
    for name in names:
        outer.append("expressions", exp.column(name, table="__pc", quoted=True))
    outer.append("expressions", exp.alias_(exp.Count(this=exp.Star()), "__pc_n", quoted=True))
    outer = outer.from_(inner.subquery("__pc"))
    outer = outer.group_by(*[exp.column(name, table="__pc", quoted=True) for name in names])
    outer = outer.limit(_CELLS_READ + 1)
    if ctes:
        key_name = "with_" if "with_" in outer.arg_types else "with"
        recursive = any(w.args.get("recursive") for w in stmt.root.find_all(exp.With))  # type: ignore[union-attr]
        outer.set(key_name, exp.With(expressions=ctes, recursive=recursive))
    return str(outer.sql(dialect=stmt.source.dialect))


def _float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        got = float(value)
    except (TypeError, ValueError):
        return None
    return got if math.isfinite(got) else None


def _judge(
    t: _Target, rows: Sequence[Sequence[Any]], *, dots: bool
) -> tuple[Finding | None, bool]:
    """(the finding, whether ``1.200`` has to be read again as 1200)."""
    filled = dropped = misread = stated = 0
    bad: dict[str, int] = {}
    marks: dict[tuple[Any, ...], dict[str, int]] = {}
    group_seen: dict[tuple[Any, ...], list[int]] = {}
    comma = False
    money = _money(str(row[-4]) for row in rows if row[-4] is not None)
    #: group -> which side of the account -> the signs the SQL gave it
    sides: dict[tuple[Any, ...], dict[str, set[bool]]] = {}
    letters: dict[str, bool] = {}  # an undecided letter -> read as a size
    for row in rows:
        *key, state, cell, value, whole, n = row
        group = tuple(str(k) for k in key)
        tally = group_seen.setdefault(group, [0, 0])
        if cell is None:
            filled += n
            tally[0] += n
            tally[1] += n
            marks.setdefault(group, {}).setdefault("", 0)
            continue
        text = str(cell).strip()
        if t.arg is None and t.atom.loud and value is None:
            continue  # the database stops on this cell and names the column itself
        if t.atom.temporal:
            if t.arg is None and not any(ch.isdigit() for ch in text):
                continue  # ``TBC`` is in no year
            filled += n
            tally[0] += n
            dropped += n
            # A date written another way is still a date: only a cell with no digit is not.
            stated += n if any(ch.isdigit() for ch in text) else 0
            bad[text] = bad.get(text, 0) + n
            continue
        reading = read_cell(text, money=money)
        if reading is not None and reading.decimal_comma:
            comma = True
        if dots:
            grouped = dot_thousands(text)
            if grouped is not None:
                reading = Reading((grouped,), decimal_comma=True)
        got, full = _float(value), _float(whole)
        taken = t.atom.part and got is not None and any(ch.isdigit() for ch in text)
        if taken and got is not None and (reading is None or not reading.known_mark):
            reading = Reading((got,))  # a part taken on purpose: ``4`` of ``4/5``
        right = reading is not None and (
            agrees(reading, got, step=t.atom.step)
            or (state == 0 and agrees(reading, full, step=t.atom.step))
        )
        if right and reading is not None and reading.undecided:
            used = full if state == 0 and full is not None else got
            letters[text[-1]] = used is not None and abs(used) > 10 * abs(reading.values[0])
        if t.arg is None and (right or reading is None or not reading.known_mark):
            # Only the filter reads this cell. A cell that states no number is not one
            # the filter should have kept.
            continue
        if state == 1 and right:
            continue  # read, and then left out by the comparison the question asks for
        filled += n
        tally[0] += n
        if right and state == 0:
            assert reading is not None
            tally[1] += n
            marks.setdefault(group, {}).setdefault(reading.mark or "", 0)
            marks[group][reading.mark or ""] += n
            if reading.side is not None and got:
                signs = sides.setdefault(group, {}).setdefault(reading.side, set())
                signs.add((got if full is None else full) > 0)
            continue
        bad[text] = bad.get(text, 0) + n
        if reading is not None and reading.known_mark:
            stated += n
        if got is None or reading is None or state == 2:
            dropped += n
        else:
            misread += n
    label = f"{t.atom.relation}.{t.atom.column}" if t.atom.column else "the column it reads"
    base = {
        "output": t.output,
        "source": label,
        "relation": t.atom.relation,
        "column": t.atom.column,
        "temporal": t.atom.temporal,
        "conditions": frozenset(c.sql() for c in t.conds),
        "loud": t.atom.loud,
    }
    if t.arg is not None:
        if any(len(two) > 1 and two["cr"] & two["dr"] for two in sides.values()):
            return (
                Finding(kind="mixed", filled=filled, dropped=dropped, misread=misread,
                        marks=("CR", "DR"), **base),  # type: ignore[arg-type]
                False,
            )
        for seen in marks.values():
            units = sorted(m for m in seen if m)
            if len(units) > 1 or (units == [PERCENT] and "" in seen):
                named = tuple(units) if len(units) > 1 else (PERCENT, "")
                return (
                    Finding(kind="mixed", filled=filled, dropped=dropped, misread=misread,
                            marks=named, **base),  # type: ignore[arg-type]
                    False,
                )
    if not bad and t.atom.twice and any(row[-1] for row in rows):
        return Finding(kind="twice", filled=filled, dropped=0, misread=0, **base), False  # type: ignore[arg-type]
    if not bad and letters and not (comma and not dots):
        note = Finding(kind="undecided", filled=filled, dropped=0, misread=0,
                       marks=tuple(sorted(letters)), as_size=all(letters.values()), **base)  # type: ignore[arg-type]
        return note, False
    if not bad:
        return None, comma and not dots
    cells = tuple(sorted(bad, key=lambda c: (-bad[c], c)))
    empty = [g for g, (total, ok) in group_seen.items() if total and not ok]
    none = bool(empty) and not misread
    kind = "filter" if t.arg is None else "none" if none else "unread"
    return (
        Finding(kind=kind, filled=filled, dropped=dropped,
                misread=misread, stated=stated, grouped=bool(t.keys), cells=cells, **base),  # type: ignore[arg-type]
        False,
    )


def check(sql: str, source: Source, *, told: Finding | None = None) -> Finding | None:
    """The first figure of ``sql`` that would leave a filled cell out, or read it wrong.

    ``told``: the finding an earlier statement of this question was refused with. A
    condition added since then on that column counts as leaving its cells out.
    Raises ``Unchecked`` when nothing could be proved.
    """
    try:
        stmt = _Statement(sql, source)
    except Exception:  # noqa: BLE001 - the parse gates refuse SQL that does not parse
        return None
    if stmt.root is None or not isinstance(stmt.root, exp.Query):
        return None
    if not _may_read(stmt.root, silent=source.silent):
        return None
    try:
        stmt.prepare()
        targets = _targets(stmt)
        compared = _compared(stmt)
        ranked = _ranked(stmt)
    except Exception as exc:  # noqa: BLE001 - a statement we cannot walk is not vouched for
        raise Unchecked from exc
    if not targets and not compared and not ranked:
        return None
    if source.prepare is not None:
        try:
            source.prepare(stmt.scopes)
        except Exception as exc:  # noqa: BLE001
            raise Unchecked((targets or compared or ranked)[0].output) from exc
    note: Finding | None = None
    for t in targets:
        try:
            found = _run(stmt, t, told, column_only=False)
        except Exception:  # noqa: BLE001 - try the whole column before giving up
            try:
                found = _run(stmt, t, told, column_only=True)
            except Exception as exc:  # noqa: BLE001 - a probe that cannot finish proves nothing
                raise Unchecked(t.output) from exc
        if found is not None and found.kind == "undecided":
            note = note or found
        elif found is not None:
            return found
    checks: list[_Compared | _Rank] = [*compared, *ranked]
    for item in checks:
        try:
            found = (
                _judge_text(stmt, item) if isinstance(item, _Compared) else _judge_rank(stmt, item)
            )
        except Exception as exc:  # noqa: BLE001 - see above
            raise Unchecked(item.output) from exc
        if found is not None:
            return found
    return note


def _run(
    stmt: _Statement, t: _Target, told: Finding | None, *, column_only: bool
) -> Finding | None:
    for dots in (False, True):
        rows = stmt.source.run(_probe_sql(stmt, t, told, dots=dots, column_only=column_only))
        if len(rows) > _CELLS_READ:
            raise Unchecked(t.output)
        found, again = _judge(t, rows, dots=dots)
        if found is not None or not again:
            return found
    return None


# ------------------------------------------------------------------ the lake


def unchecked_reason(output: str | None) -> str:
    what = f"the figure {output}" if output else "this figure"
    return (
        f"{REASON_NO_PARSEABLE_VALUE}:I could not check that {what} reads values that "
        "parse in the data, so no figure was returned."
    )


def lake_finding(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
    told: Finding | None = None,
) -> Finding | None:
    """``check`` on a lake or database file. Raises ``Unchecked``.

    No cast: the file is not opened. No file, or a relation the grant does not cover:
    None (the other gates refuse those by name).
    """
    if warehouse is None or not Path(warehouse).is_file():
        return None
    read = dialect or SERVING_DIALECT
    if read != SERVING_DIALECT:
        return _file_finding(sql, Path(warehouse), read, told)
    try:
        roots = [r for r in sqlglot.parse(sql, read=read) if r is not None]
    except Exception:  # noqa: BLE001 - see ``check``
        return None
    if not any(_may_read(r, silent=False) for r in roots):
        return None
    try:
        con = connect_serving(Path(warehouse))
    except Exception as exc:  # noqa: BLE001 - a lake we cannot open cannot vouch for a figure
        raise Unchecked(_first_output(roots)) from exc
    try:
        lake = _lake_relations(con)
        known: dict[tuple[str, str], dict[str, str]] = {}

        def table(ref: exp.Table) -> tuple[str, dict[str, str]] | None:
            resolved = _resolve(ref, lake)
            if resolved is None:
                return None
            if not _granted(*resolved, grantable):
                raise PermissionError
            if resolved not in known:
                rel = f"{quote_ident(resolved[0])}.{quote_ident(resolved[1])}"
                known[resolved] = {
                    str(r[0]).lower(): str(r[1])
                    for r in con.execute(f"DESCRIBE {rel}").fetchall()
                }
            schema, name = resolved
            return (name if schema == "main" else f"{schema}.{name}"), known[resolved]

        for root in roots:
            try:
                scopes = list(traverse_scope(root))
            except Exception as exc:  # noqa: BLE001
                raise Unchecked(_first_output(roots)) from exc
            for scope in scopes:
                for src in scope.sources.values():
                    if isinstance(src, exp.Table):
                        try:
                            table(src)
                        except PermissionError:
                            return None
        return check(
            sql,
            Source(
                run=lambda q: con.execute(q).fetchall(),
                table=table,
                regex=True,
                prepare=lambda scopes: _resolved_tables(scopes, lake),
            ),
            told=told,
        )
    finally:
        con.close()


def _first_output(roots: list[Any]) -> str | None:
    for root in roots:
        if isinstance(root, exp.Select) and root.expressions:
            return str(root.expressions[0].alias_or_name) or None
    return None


def _file_finding(sql: str, path: Path, dialect: str, told: Finding | None) -> Finding | None:
    """A database file the plain path opens itself (``ai_floor_direct.Db``)."""
    from dms_executor.ai_floor_direct import Db

    with Db(path, dialect) as db:
        names = {t.lower(): t for t in db.tables()}

        def table(ref: exp.Table) -> tuple[str, dict[str, str]] | None:
            name = names.get(ref.name.lower())
            if name is None:
                return None
            return name, {str(c).lower(): str(k) for c, k, _pk in db.columns(name)}

        return check(
            sql,
            Source(
                run=lambda q: db.con.execute(q).fetchall(),
                table=table,
                dialect=dialect,
                silent=True,
            ),
            told=told,
        )


def written_note(
    run: Callable[[str], Sequence[Sequence[Any]]],
    ref: str,
    *,
    relation: str,
    column: str,
    seen: Iterable[str],
    dialect: str,
) -> str:
    """How a text column writes its numbers, and how many cells do so. ``""``: every filled
    cell is a plain number, or the column does not mostly hold numbers.

    ``seen``: values already read from the column. None of them states a number: no query.
    """
    if not any(read_cell(str(v)) is not None for v in seen):
        return ""
    cell = exp.column(column, quoted=True)
    atom = _Atom(
        cell,
        exp.TryCast(this=_varchar(cell), to=exp.DataType.build("DOUBLE")),
        cell,
        exp.DataType.build("DOUBLE"),
        relation,
        column,
    )
    odd = _odd(atom, regex=False)
    inner = exp.alias_(exp.Case().when(odd, _varchar(cell)), "__pc_c", quoted=True)
    try:
        rows = run(
            f"SELECT __pc_c, COUNT(*) AS n FROM (SELECT {inner.sql(dialect=dialect)} FROM {ref} "
            f"WHERE {_filled(cell).sql(dialect=dialect)}) AS __pc GROUP BY __pc_c "
            f"ORDER BY n DESC, __pc_c LIMIT {_CELLS_READ}"
        )
    except Exception:  # noqa: BLE001 - context only: a figure is checked when it is asked for
        return ""
    plain = numbers = nothing = 0
    ways: list[str] = []
    none: list[str] = []
    marks: set[str] = set()
    for raw, n in rows:
        if raw is None:
            plain += n
            continue
        text = str(raw).strip()
        reading = read_cell(text)
        if reading is None or not reading.known_mark:
            nothing += n
            none.append(text)
        else:
            numbers += n
            ways.append(text)
            if reading.mark:
                marks.add(reading.mark)
    filled = plain + numbers + nothing
    if not (numbers or nothing) or 2 * (plain + numbers) < filled:
        return ""

    def such(cells: list[str]) -> str:
        shown = showable(relation, column, cells, words=True)[:_EXAMPLES]
        return f" ({_quoted(shown)})" if shown else ""

    parts = [f"text that holds numbers: {plain} of {filled} filled cells are plain numbers"]
    if numbers:
        parts.append(f"{numbers} are numbers written another way{such(ways)}")
    if nothing:
        parts.append(f"{nothing} hold no number{such(none)}")
    note = ", ".join(parts) + ". TRY_CAST makes every cell it cannot read NULL"
    if len(marks) > 1:
        note += f". Written in {_and(sorted(marks))}: never add those together"
    return note + "."


def no_parseable_value_reason(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
) -> str | None:
    """``no_parseable_value:<sentence>`` when a figure over cast text is not whole."""
    try:
        found = lake_finding(sql, warehouse, grantable=grantable, dialect=dialect)
    except Unchecked as exc:
        return unchecked_reason(exc.output)
    # ``undecided`` is a note beside the figure. These doors have no place for one.
    return None if found is None or found.kind == "undecided" else found.reason()


__all__ = [
    "FLAG",
    "REASON_NO_PARSEABLE_VALUE",
    "Finding",
    "Source",
    "Unchecked",
    "check",
    "enabled",
    "lake_finding",
    "no_parseable_value_reason",
    "showable",
    "unchecked_reason",
    "written_note",
]
