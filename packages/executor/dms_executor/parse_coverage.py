"""PARSE-COVERAGE-02 (dms#947): a figure over cast text is served only when the cast read
every filled cell the figure covers, and read it as the number written there.

``SUM(TRY_CAST(cost AS DOUBLE))`` over ``300``, ``1,200`` and ``RM 5000`` is 300: the two
cells that do not parse become NULL and vanish. ``REPLACE(cost, ',', '')`` turns
``1.200,50`` into 1.2005. Stripping the letters adds ``RM 5000`` to ``USD 200``. Each came
back as one plausible number with nothing beside it.

The check is data-driven (DR-0012: a check, it does not write the answer). It reads no
question text and knows no column, table or data set:

1. A target is an aggregate whose argument reads a cast of a text column, in any SELECT of
   the statement. The cast may sit in a CTE or a derived table: its raw cell is carried
   out through extra projections, so the outer joins and filters still decide the rows.
2. The probe is that SELECT's own FROM, JOIN and WHERE, grouped by the raw cell. A plain
   number is only counted. Every other cell comes back with the value the statement gave
   it. ``WHERE TRY_CAST(cost AS DOUBLE) IS NOT NULL`` cannot hide a cell: a condition on
   the cast is loosened for cells that are not plain numbers.
3. ``text_numbers.read_cell`` reads each of those cells a second way. A cell with no value
   was dropped, a cell with another value was misread, and two currencies in one figure
   cannot be added. A blank cell is not a dropped cell.

A column that is not text costs no query. Text where every cell is a plain number costs one.
A probe that cannot run falls back to the whole column; when that cannot run either, or
finds something, the figure is not served (fail closed).

On by default. ``DMS_PARSE_COVERAGE=0`` turns it off: no probe runs and no text changes.

Not covered: MAX or MIN over text with no cast (TEXT-FIGURE-01 class A), a cast in a JOIN
condition or a PIVOT, ``ORDER BY <cast> LIMIT n`` with no aggregate, dates written two ways
that both parse, and a column that writes ``1.200`` for 1200 with no other cell showing which
it is.
"""

from __future__ import annotations

import math
import os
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
#: Example cells a sentence names.
_EXAMPLES = 3
_DIGITS = "0123456789"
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
    #: "mixed": two currencies or units in one figure. "filter": only a condition on the
    #: cast reads the column, and it could not compare some cells.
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
        return showable(self.relation, self.column, self.cells)[:_EXAMPLES]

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
                "added into one figure"
            )
        shown = self.examples()
        such = f", for example {_quoted(shown)}" if shown else ""
        if self.kind == "filter":
            return f"{self.unread} cells there could not be compared as a number{such}"
        return (
            f"{self.unread} of the {self.filled} filled cells there could not be read "
            f"{self._how()}as {self._as()}{such}"
        )

    def _how(self) -> str:
        return "correctly " if self.misread else ""

    def hint(self) -> str:
        """What the writer model is told, once."""
        if self.kind == "mixed":
            return (
                f"{REASON_NO_PARSEABLE_VALUE}: {self.output} reads {self.source}, and "
                f"{self._what()}. Group by the currency or unit written in the cell and "
                "return one row for each, or call ask_person to ask which one is meant."
            )
        if self.kind == "filter":
            told = f"a condition on it could not compare {self.unread} cells as a number"
        elif self.unread == self.filled:
            told = f"none of its {self.filled} filled cells came out as {self._as()}"
        else:
            told = (
                f"{self.unread} of its {self.filled} filled cells did not come out as "
                f"{self._as()} or came out as a different one"
            )
        shown = self.examples()
        such = f": {_quoted(shown)}" if shown else ""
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
                "cannot be added together, so I did not give a figure. Ask for one of them, or "
                "for a separate figure for each."
            )
        shown = self.examples()
        such = f", for example {_quoted(shown)}" if shown else ""
        if self.kind == "filter":
            cells = "1 cell" if self.unread == 1 else f"{self.unread} cells"
            return (
                f"I did not give a figure, because the question compares {self.name}, and "
                f"{cells} there could not be read as a number{such}. Correct them in the "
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
        return self.kind in {"none", "unread"} and not self.stated and self.unread < self.filled

    def left_out_line(self) -> str:
        """Said beside a figure the person chose to take without the cells."""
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


def showable(relation: str, column: str, cells: Iterable[str]) -> tuple[str, ...]:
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

    @property
    def temporal(self) -> bool:
        return bool(self.to.is_type(*exp.DataType.TEMPORAL_TYPES))

    @property
    def key(self) -> str:
        return str(self.cell.sql(dialect=SERVING_DIALECT)).lower()

    @property
    def step(self) -> float:
        if self.to.is_type(*exp.DataType.INTEGER_TYPES):
            return 1.0
        if self.to.is_type(exp.DataType.Type.DECIMAL):
            sizes = [p.name for p in self.to.find_all(exp.DataTypeParam)]
            scale = int(sizes[1]) if len(sizes) > 1 else 0 if sizes else 3
            return float(10.0**-scale)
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
        self.root = roots[0] if len(roots) == 1 else None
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
        named = {c.name.lower(): c for c in _columns(inner[0])}
        if len(named) != 1 or _reads_number(inner[0]):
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
        if inner is None or depth >= 8 or _reads_number(inner[0]):
            return False
        return any(self._text(c, inner[1], depth + 1) for c in _columns(inner[0]))

    def _cast_atom(self, cast: exp.Expression, scope: Scope) -> _Atom | None:
        columns = _columns(cast.this)
        if not columns or cast.this.find(exp.AggFunc, exp.Window, exp.Query):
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
            if kept is not None:
                cell = exp.column(kept.cell, table=columns[0].table or None, quoted=True)
        value = exp.TryCast(this=cast.this.copy(), to=cast.args["to"].copy())
        return _Atom(cell, value, value, cast.args["to"].copy(), relation, column)

    def atoms(self, expr: exp.Expression, scope: Scope) -> list[tuple[exp.Expression, _Atom]]:
        """Each node of ``expr`` that reads a cast of text, with what it reads."""
        out: list[tuple[exp.Expression, _Atom]] = []

        def walk(node: Any) -> None:
            if not isinstance(node, exp.Expression) or isinstance(node, exp.Query):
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
            for col in list(agg.find_all(exp.Column)):
                if not col.find_ancestor(exp.Cast) and self._text(col, scope):
                    col.replace(exp.cast(col.copy(), "DOUBLE"))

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
        plain = not select.args.get("group") and not select.find(exp.AggFunc)
        extra: list[exp.Expression] = []
        for proj in list(select.expressions):
            name = proj.alias_or_name.lower()
            if proj.is_star or not name or proj.find(exp.AggFunc) or not plain:
                continue
            body = proj.this if isinstance(proj, exp.Alias) else proj
            for atom in self._by_cell(body, scope):
                names = [self._name(k) for k in ("cell", "value", "whole")]
                extra += [
                    exp.alias_(atom.cell.copy(), names[0], quoted=True),
                    exp.alias_(atom.value.copy(), names[1], quoted=True),
                    exp.alias_(atom.whole.copy(), names[2], quoted=True),
                ]
                carried.setdefault(name, []).append(
                    _Carried(names[0], names[1], names[2], atom.to, atom.relation, atom.column)
                )
            if name in carried or isinstance(body, exp.Literal):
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
                cell = (
                    col.copy()
                    if kept is None
                    else exp.column(kept.cell, table=col.table or None, quoted=True)
                )
                raws[name] = _Raw(self._name("raw"))
                extra.append(exp.alias_(cell, raws[name].cell, quoted=True))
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
                atoms = [] if body.find(exp.AggFunc) else self._by_cell(body, leaf)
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
                _Carried(names[0], names[1], names[2], first.to, first.relation, first.column)
            ]
        self._carried[id(scope.expression)] = carried

    def _by_cell(self, expr: exp.Expression, scope: Scope) -> list[_Atom]:
        """One atom per raw cell ``expr`` reads. Two casts of one cell are one reading
        (``COALESCE(TRY_CAST(c ..), TRY_CAST(REPLACE(c ..) ..))``)."""
        found = self.atoms(expr, scope)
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
                and not isinstance(top.parent, exp.AggFunc | exp.Alias | exp.Select)
                and {c.sql().lower() for c in _columns(top.parent)} <= names
            ):
                top = top.parent
            if isinstance(top, exp.If) and isinstance(top.parent, exp.Case):
                top = top.parent
            inside = all(any(n is m for m in top.walk()) for n, _ in members)
            whole = self.render(top, members, used=False) if inside else atom.value
            value = atom.value if len(members) == 1 else whole
            out.append(_Atom(atom.cell, value, whole, atom.to, atom.relation, atom.column))
        return out

    def render(
        self,
        expr: exp.Expression,
        found: list[tuple[exp.Expression, _Atom]],
        *,
        used: bool,
        strict: bool = False,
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
    if isinstance(node, exp.Paren):
        return _hands_text(node.this)
    if isinstance(node, exp.Predicate | exp.Connector | exp.Not | exp.Literal | exp.Boolean):
        return False
    if isinstance(node, exp.Case):
        branches = [i.args.get("true") for i in node.args.get("ifs") or []]
        return any(_hands_text(b) for b in (*branches, node.args.get("default")) if b)
    if isinstance(node, exp.If):
        return any(_hands_text(b) for b in (node.args.get("true"), node.args.get("false")) if b)
    if isinstance(node, exp.Coalesce):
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


def _targets(stmt: _Statement) -> list[_Target]:
    out: list[_Target] = []
    seen: set[tuple[int, str, str, str]] = set()
    for scope in stmt.scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        where = select.args.get("where")
        base = _conjuncts(where.this if where else None)
        aggs: list[tuple[str, exp.AggFunc]] = []
        places = [
            (proj.alias_or_name or f"column {i + 1}", proj)
            for i, proj in enumerate(select.expressions)
        ]
        for clause in ("having", "order", "qualify"):
            if select.args.get(clause) is not None:
                places.append(("this figure", select.args[clause]))
        for output, place in places:
            if output.startswith("__pc_"):
                continue
            for agg in place.find_all(exp.AggFunc):
                if agg.find_ancestor(exp.Select) is select:
                    aggs.append((output, agg))
        keys = [k for k in _group_keys(select) if not k.find(exp.AggFunc)]
        read: set[str] = set()
        for output, agg in aggs:
            if isinstance(agg, exp.Count) or agg.this is None:
                continue
            conds, at = list(base), agg.parent
            if isinstance(at, exp.Filter):
                conds += _conjuncts(at.expression.this)
                at = at.parent
            split = list(keys)
            if isinstance(at, exp.Window):
                split += list(at.args.get("partition_by") or [])
            arg = agg.this
            while isinstance(arg, exp.Distinct | exp.Order) and (arg.this or arg.expressions):
                arg = arg.this or arg.expressions[0]  # SUM(DISTINCT x), FIRST(x ORDER BY y)
            found = stmt.atoms(arg, scope)
            for atom in stmt._by_cell(arg, scope):
                read.add(atom.key)
                mark = (
                    id(select),
                    atom.key,
                    arg.sql(),
                    " AND ".join(c.sql() for c in conds) + "|" + str([k.sql() for k in split]),
                )
                if mark not in seen:
                    seen.add(mark)
                    out.append(_Target(scope, output, arg, found, atom, conds, split))
        if not aggs:
            continue
        for cond in base:
            for atom in stmt._by_cell(cond, scope):
                if atom.key in read or atom.temporal:
                    continue
                read.add(atom.key)
                out.append(_Target(scope, aggs[0][0], None, [], atom, base, []))
    return out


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
            exp.not_(_null(stmt.render(t.arg, t.found, used=True, strict=strict)))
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
    from_ = select.args.get("from_") or select.args.get("from")
    if from_ is None:
        raise Unchecked(t.output)
    if column_only:
        src = (
            stmt._from(t.atom.cell, t.scope) if isinstance(t.atom.cell, exp.Column) else None
        )
        if not isinstance(src, exp.Table):
            raise Unchecked(t.output)
        inner = inner.from_(src.copy())
    else:
        inner = inner.from_(from_.this.copy())
        inner.set("joins", [j.copy() for j in select.args.get("joins") or []])
        inner.set("laterals", [j.copy() for j in select.args.get("laterals") or []])
    inner = inner.where(exp.and_(*rows))
    outer = exp.Select()
    for name in names:
        outer.append("expressions", exp.column(name, table="__pc", quoted=True))
    outer.append("expressions", exp.alias_(exp.Count(this=exp.Star()), "__pc_n", quoted=True))
    outer = outer.from_(inner.subquery("__pc"))
    outer = outer.group_by(*[exp.column(name, table="__pc", quoted=True) for name in names])
    outer = outer.limit(_CELLS_READ + 1)
    ctes = [] if column_only else stmt.withs(select)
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
        if t.atom.temporal:
            filled += n
            tally[0] += n
            dropped += n
            # A date written another way is still a date: only a cell with no digit is not.
            stated += n if any(ch.isdigit() for ch in text) else 0
            bad[text] = bad.get(text, 0) + n
            continue
        reading = read_cell(text)
        if reading is not None and reading.decimal_comma:
            comma = True
        if dots:
            grouped = dot_thousands(text)
            if grouped is not None:
                reading = Reading((grouped,), decimal_comma=True)
        got, full = _float(value), _float(whole)
        right = reading is not None and (
            agrees(reading, got, step=t.atom.step)
            or (state == 0 and agrees(reading, full, step=t.atom.step))
        )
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
    }
    if t.arg is not None:
        for seen in marks.values():
            units = sorted(m for m in seen if m)
            if len(units) > 1 or (units == [PERCENT] and "" in seen):
                named = tuple(units) if len(units) > 1 else (PERCENT, "")
                return (
                    Finding(kind="mixed", filled=filled, dropped=dropped, misread=misread,
                            marks=named, **base),  # type: ignore[arg-type]
                    False,
                )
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
    if not any(_is_cast(n) for n in stmt.root.walk()) and not source.silent:
        return None
    try:
        stmt.prepare()
        targets = _targets(stmt)
    except Exception as exc:  # noqa: BLE001 - a statement we cannot walk is not vouched for
        raise Unchecked from exc
    if not targets:
        return None
    if source.prepare is not None:
        try:
            source.prepare(stmt.scopes)
        except Exception as exc:  # noqa: BLE001
            raise Unchecked(targets[0].output) from exc
    for t in targets:
        try:
            found = _run(stmt, t, told, column_only=False)
        except Exception:  # noqa: BLE001 - try the whole column before giving up
            try:
                found = _run(stmt, t, told, column_only=True)
            except Exception as exc:  # noqa: BLE001 - a probe that cannot finish proves nothing
                raise Unchecked(t.output) from exc
        if found is not None:
            return found
    return None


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
    if not any(_is_cast(n) for r in roots for n in r.walk()):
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
        shown = showable(relation, column, cells)[:_EXAMPLES]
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
    return None if found is None else found.reason()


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
