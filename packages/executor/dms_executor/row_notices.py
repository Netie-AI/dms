"""ROW-NOTICE-01: what the rows behind a sum or a date limit hold, told before it is served.

Two mistakes a model makes with correct SQL, which no check of the figure can see because
the figure is what the statement returned:

- a sum over rows in several currencies: 1200 MYR + 300 SGD + 90000 USD served as 91500;
- ``d <= '1998-12-31'`` on a column that also stores a time: everything after midnight of
  the last day is left out.

Both are read from the stored rows the statement reaches, never from the question. The data
cannot say whether a summed column is money, so nothing is refused here. As for a
look-alike value, the writer is told once and decides, and what stays is said beside the
answer (DR-0012: a check, it writes no answer).

Reads a currency column by its name (``sql_currency``) and the kind of a column from the
catalog. A statement with no such column costs no query. A probe that cannot run says
nothing and is logged.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.parse_coverage import Source
from dms_executor.sql_currency import _iso_from_value, _suffix_iso, is_currency_column

log = logging.getLogger(__name__)
#: More distinct writings than this in a currency column: it does not hold currencies.
_MOST = 40


@dataclass(frozen=True)
class MixedCurrency:
    """A sum or average over rows stored in more than one currency."""

    output: str
    column: str
    codes: tuple[str, ...]
    name: ClassVar[str] = "mixed_currency"

    def hint(self) -> str:
        return (
            f"mixed_currency: {self.output} adds rows stored in {_and(self.codes)} "
            f"({self.column}) without converting them. Amounts in different currencies "
            "cannot be added: return one row per currency, with the currency as a column, "
            "and say each currency's figure in the answer. If what you add is not an amount "
            "of money, or it already is in one currency, send the same SQL again."
        )

    def line(self) -> str:
        return (
            f"The rows behind this figure are in {_and(self.codes)}, and were added "
            "without converting them."
        )


@dataclass(frozen=True)
class ClosedDay:
    """A last day compared as midnight, on a column that stores a time of day."""

    column: str
    day: str
    rows: int
    name: ClassVar[str] = "last_day_cut"

    def hint(self) -> str:
        return (
            f"last_day_cut: {self.column} stores a time of day, so the limit {self.day} means "
            f"midnight and leaves out {self.rows} row(s) later on that day. If the question "
            f"includes that day, use {self.column} < the next day. If it does not, send the "
            "same SQL again."
        )

    def line(self) -> str:
        return f"Rows later on {self.day} than midnight are not counted."


Notice = MixedCurrency | ClosedDay


class Behind(NamedTuple):
    """What the rows behind a statement hold."""

    notices: list[Notice]
    #: Every currency stored behind a sum or average that is not converted.
    codes: frozenset[str]


_NOTHING = Behind([], frozenset())


def _and(names: tuple[str, ...]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def lake_notices(
    sql: str, warehouse: Path | None, *, grantable: Iterable[str] | None, dialect: str | None
) -> Behind:
    """``notices`` for a statement that runs on the lake or on a database file."""
    if warehouse is None or not Path(warehouse).is_file():
        return _NOTHING
    read = dialect or SERVING_DIALECT
    if read != SERVING_DIALECT:
        from dms_executor.ai_floor_direct import Db

        with Db(Path(warehouse), read) as db:
            names = {t.lower(): t for t in db.tables()}

            def of_file(ref: exp.Table) -> tuple[str, dict[str, str]] | None:
                name = names.get(ref.name.lower())
                if name is None:
                    return None
                return name, {str(c).lower(): str(k) for c, k, _pk in db.columns(name)}

            return notices(
                sql, Source(run=lambda q: db.con.execute(q).fetchall(), table=of_file, dialect=read)
            )
    from dms_executor.stated_values import _granted, _lake_relations, _resolve, quote_ident
    from dms_executor.value_variants import _resolved_tables

    try:
        con = connect_serving(Path(warehouse))
    except Exception:  # noqa: BLE001 - the statement itself then fails by name
        return _NOTHING
    try:
        lake = _lake_relations(con)

        def of_lake(ref: exp.Table) -> tuple[str, dict[str, str]] | None:
            found = _resolve(ref, lake)
            if found is None or not _granted(*found, grantable):
                return None
            rel = f"{quote_ident(found[0])}.{quote_ident(found[1])}"
            kinds = con.execute(f"DESCRIBE {rel}").fetchall()
            return found[1], {str(r[0]).lower(): str(r[1]) for r in kinds}

        return notices(
            sql,
            Source(
                run=lambda q: con.execute(q).fetchall(),
                table=of_lake,
                prepare=lambda scopes: _resolved_tables(scopes, lake),
            ),
        )
    finally:
        con.close()


def notices(sql: str, source: Source) -> Behind:
    """What to tell the writer about ``sql``. Empty when there is nothing, or no reading."""
    try:
        reader = _Reader(sql, source)
        found = reader.read()
        return Behind(found, frozenset(reader.codes))
    except Exception as exc:  # noqa: BLE001 - tells nothing; it never decides to serve
        log.warning("row_notice_unread %s", type(exc).__name__)
        return _NOTHING


#: A currency written against a figure: ``RM 1,200``, ``$500``, ``500 USD``.
_WRITTEN = re.compile(
    r"(?<![A-Za-z])([A-Za-z]{1,3}\$|[A-Z]{2,3}|[$\u20ac\u00a3])\s?(?=-?\d)|(?<=\d)\s?([A-Z]{3})(?![A-Za-z])"
)


def unstored_currency(text: str, codes: frozenset[str]) -> str:
    """The sentence that refuses ``text`` when it states figures in a currency the rows
    behind them are not stored in. Empty: nothing to say."""
    from dms_executor.text_numbers import _MARKS

    if not codes:
        return ""
    said: set[str] = set()
    for before, after in _WRITTEN.findall(text):
        mark = (before or after).upper()
        code = _MARKS.get(mark) or _iso_from_value(mark)
        if mark == "$" and any(c.endswith("D") for c in codes):
            continue  # a bare dollar beside dollars of some country
        if code:
            said.add(code)
    wrong = tuple(sorted(said - codes))
    if not wrong:
        return ""
    return (
        f"The amounts are stored in {_and(tuple(sorted(codes)))}, and no conversion to "
        f"{_and(wrong)} is set up here, so I did not give that figure. "
        f"Ask for it in {_and(tuple(sorted(codes)))}."
    )


class _Reader:
    def __init__(self, sql: str, source: Source) -> None:
        self.source = source
        roots = [r for r in sqlglot.parse(sql, read=source.dialect) if r is not None]
        self.root = roots[0] if len(roots) == 1 else None
        self.scopes = list(traverse_scope(self.root)) if self.root is not None else []
        self.codes: set[str] = set()
        self._known: dict[int, tuple[str, dict[str, str]] | None] = {}
        for scope in self.scopes:
            for src in scope.sources.values():
                if isinstance(src, exp.Table):
                    self._known[id(src)] = source.table(src)
        if source.prepare is not None:
            source.prepare(self.scopes)

    def read(self) -> list[Notice]:
        out: list[Notice] = []
        for scope in self.scopes:
            select = scope.expression
            if isinstance(select, exp.Select):
                out += self._currencies(select, scope)
                out += self._last_days(select, scope)
        return list(dict.fromkeys(out))

    # -- sums over several currencies ------------------------------------------

    def _currencies(self, select: exp.Select, scope: Scope) -> Iterator[Notice]:
        for i, proj in enumerate(select.expressions):
            for agg in proj.find_all(exp.Sum, exp.Avg):
                if agg.find_ancestor(exp.Select) is not select:
                    continue
                extra: list[exp.Expression] = []
                if isinstance(agg.parent, exp.Filter):
                    extra = [agg.parent.expression.this]
                found = self._mixed(agg.this, select, scope, extra)
                if found:
                    name = proj.alias_or_name or f"column {i + 1}"
                    yield MixedCurrency(name, *found)
                    return

    def _mixed(
        self, arg: Any, select: exp.Select, scope: Scope, extra: list[exp.Expression]
    ) -> tuple[str, tuple[str, ...]] | None:
        """(the currency column, the codes) when one group of ``arg`` spans several."""
        columns = list(arg.find_all(exp.Column))
        if not columns or any(_suffix_iso(c.name) for c in columns):
            return None  # amount_myr says its own currency
        ours = {self._alias(c, scope) for c in columns}
        spots: dict[str, str | None] = {
            str(a): self._currency_of(s) for a, s in scope.sources.items()
        }
        near = {a: c for a, c in spots.items() if c and a in ours}
        found = near or {a: c for a, c in spots.items() if c}
        for alias, column in found.items():
            if column is None:
                continue
            ref = exp.column(column, table=alias)
            used = {c.name.lower() for c in columns if self._alias(c, scope) == alias}
            if column.lower() in used or self._converts(ref, select, ours):
                continue
            codes = self._codes(ref, arg, select, extra)
            if codes:
                return f"{alias}.{column}", codes
        for part in ours:
            src = scope.sources.get(part or "")
            inner = src.expression if isinstance(src, Scope) else None
            if spots.get(part or "") or not isinstance(src, Scope):
                continue
            if not isinstance(inner, exp.Select):
                continue
            if inner.args.get("group") or inner.find(exp.AggFunc):
                continue
            # The derived table dropped the currency, so nothing outside can group by it.
            shown = {p.alias_or_name.lower(): p.unalias() for p in inner.expressions}
            for col in columns:
                if self._alias(col, scope) == part and col.name.lower() in shown:
                    held = self._mixed(shown[col.name.lower()], inner, src, [])
                    if held:
                        return held
        return None

    @staticmethod
    def _alias(col: exp.Column, scope: Scope) -> str | None:
        for alias in scope.sources:
            if str(alias).lower() == col.table.lower():
                return str(alias)
        return str(next(iter(scope.sources))) if len(scope.sources) == 1 else None

    def _currency_of(self, src: Any) -> str | None:
        if isinstance(src, exp.Table):
            known = self._known.get(id(src))
            names = [c for c, k in (known[1] if known else {}).items() if _is_text(k)]
        elif isinstance(src, Scope) and isinstance(src.expression, exp.Select):
            names = [p.alias_or_name for p in src.expression.expressions]
        else:
            return None
        return next((n for n in names if is_currency_column(n)), None)

    @staticmethod
    def _converts(ref: exp.Column, select: exp.Select, ours: set[str | None]) -> bool:
        """The currency joins a table that the sum multiplies by: a rate."""
        for join in select.args.get("joins") or []:
            on = join.args.get("on")
            if on is None or not any(
                c.name.lower() == ref.name.lower() for c in on.find_all(exp.Column)
            ):
                continue
            if len(ours) > 1 and join.alias_or_name in ours:
                return True
        return False

    def _codes(
        self, ref: exp.Column, arg: Any, select: exp.Select, extra: list[exp.Expression]
    ) -> tuple[str, ...]:
        cell = exp.func("UPPER", exp.Trim(this=exp.cast(ref.copy(), "VARCHAR")))
        filled = exp.Not(this=exp.Is(this=exp.paren(arg.copy()), expression=exp.null()))
        only = [filled, *extra]
        stored = [r[0] for r in self._probe(select, [cell], only, limit=_MOST + 1)]
        read = {str(v): _iso_from_value(v) for v in stored if v not in (None, "")}
        codes = {iso for iso in read.values() if iso}
        if len(stored) > _MOST or not all(read.values()):
            return ()
        self.codes |= codes
        if len(codes) < 2:
            return ()
        keys = _group_keys(select)
        if keys:
            one = exp.Case()
            for raw, iso in read.items():
                one = one.when(
                    exp.EQ(this=cell.copy(), expression=exp.Literal.string(raw)),
                    exp.Literal.string(str(iso)),
                )
            count = exp.Count(this=exp.Distinct(expressions=[one]))
            over = exp.GT(this=count.copy(), expression=exp.Literal.number(1))
            if not self._probe(select, [count], only, group=keys, having=over, limit=1):
                return ()
        return tuple(sorted(codes))

    # -- the last day ------------------------------------------------------------

    def _last_days(self, select: exp.Select, scope: Scope) -> Iterator[Notice]:
        where = select.args.get("where")
        if where is None:
            return
        body = where.this.unnest()
        parts = list(body.flatten()) if isinstance(body, exp.And) else [body]
        for part in parts:
            node = part.unnest()
            if isinstance(node, exp.Between):
                column, limit = node.this, node.args["high"]
            elif isinstance(node, exp.LTE):
                column, limit = node.this, node.expression
            else:
                continue
            day = _midnight(limit)
            if day is None or not isinstance(column, exp.Column):
                continue
            src = scope.sources.get(self._alias(column, scope) or "")
            known = self._known.get(id(src)) if isinstance(src, exp.Table) else None
            kind = (known[1].get(column.name.lower()) or "").upper() if known else ""
            if "TIMESTAMP" not in kind and "DATETIME" not in kind:
                continue
            late: list[Any] = [
                exp.GT(this=column.copy(), expression=limit.copy()),
                exp.LT(this=column.copy(), expression=_like(limit, day + timedelta(days=1))),
            ]
            late += [p for p in parts if p is not part]
            if isinstance(node, exp.Between):
                late.append(exp.GTE(this=column.copy(), expression=node.args["low"].copy()))
            rows = self._probe(select, [exp.Count(this=exp.Star())], late, replace_where=True)
            missed = int(rows[0][0]) if rows else 0
            if missed:
                yield ClosedDay(column.name, f"{day:%Y-%m-%d}", missed)

    # -- the probe -----------------------------------------------------------------

    def _probe(
        self,
        select: exp.Select,
        what: list[Any],
        only: list[Any],
        *,
        group: list[exp.Expression] | None = None,
        having: exp.Expression | None = None,
        limit: int | None = None,
        replace_where: bool = False,
    ) -> list[Any]:
        """``what`` over the same FROM, JOIN and WHERE the statement reads."""
        ask = exp.Select(expressions=[w.copy() for w in what])
        for part in ("from", "from_", "joins", "laterals"):
            kept = select.args.get(part)
            if kept:
                ask.set(part, [k.copy() for k in kept] if isinstance(kept, list) else kept.copy())
        where = select.args.get("where")
        conds = [] if replace_where or where is None else [exp.paren(where.this.copy())]
        ask = ask.where(*conds, *[exp.paren(c.copy()) for c in only])
        if group:
            ask.set("group", exp.Group(expressions=[g.copy() for g in group]))
        else:
            ask.set("distinct", exp.Distinct())
        if having is not None:
            ask.set("having", exp.Having(this=having))
        if limit:
            ask = ask.limit(limit)
        for name in ("with", "with_"):
            ctes = self.root.args.get(name) if self.root is not None else None
            if ctes is not None:
                ask.set(name, ctes.copy())
        return list(self.source.run(ask.sql(dialect=self.source.dialect)))


def _is_text(kind: str) -> bool:
    return any(t in kind.upper() for t in ("CHAR", "TEXT", "STRING", "ENUM"))


def _group_keys(select: exp.Select) -> list[exp.Expression]:
    """The GROUP BY expressions, with positions and output names written out."""
    group = select.args.get("group")
    if group is None:
        return []
    if group.args.get("all"):
        return [p.unalias() for p in select.expressions if not p.find(exp.AggFunc)]
    named = {p.alias.lower(): p.unalias() for p in select.expressions if p.alias}
    out: list[exp.Expression] = []
    for key in group.expressions:
        if isinstance(key, exp.Literal) and key.is_int:
            key = select.expressions[int(key.this) - 1].unalias()
        elif isinstance(key, exp.Column) and not key.table and key.name.lower() in named:
            key = named[key.name.lower()]
        out.append(key)
    return out


def _midnight(node: exp.Expression) -> datetime | None:
    while isinstance(node, exp.Cast | exp.Paren):
        node = node.this
    if not isinstance(node, exp.Literal) or not node.is_string:
        return None
    try:
        at = datetime.fromisoformat(str(node.this))
    except ValueError:
        return None
    return at if at.time() == time.min else None


def _like(limit: exp.Expression, at: datetime) -> exp.Expression:
    """``limit`` with another day in it, in the same type."""
    out = limit.copy()
    inner = out
    while isinstance(inner, exp.Cast | exp.Paren):
        inner = inner.this
    written = f"{at:%Y-%m-%d}" if len(str(inner.this)) <= 10 else f"{at:%Y-%m-%d %H:%M:%S}"
    fresh = exp.Literal.string(written)
    if inner is out:
        return fresh
    inner.replace(fresh)
    return out


__all__ = [
    "Behind",
    "ClosedDay",
    "MixedCurrency",
    "Notice",
    "lake_notices",
    "notices",
    "unstored_currency",
]
