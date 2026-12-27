"""PERIOD-02: which dates the rows behind an answer carry, read from the database.

The statement is walked, not trusted: for every figure it returns, the date column of
the rows that fed it is read again under the same FROM, JOIN and WHERE. So a limit in a
JOIN, a sub-query, a CASE or a year number is seen, because the rows show it. The last
word is always the rows: a statement that cannot be read this way says so, and never
says "all dates".

Nothing here reads the question (DR-0012). A column is a date when its values are.
"""

from __future__ import annotations

import calendar
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from dms_core.pii import classify_column
from sqlglot import exp, parse_one

from dms_executor.demo_warehouse import SERVING_DIALECT

#: Runs a read-only probe where the data is and returns its rows as lists.
Run = Callable[[str], Sequence[Sequence[Any]]]
#: One stored date: its first and last day. A month is ``(1 July, 31 July)``.
Key = tuple[date, date]

MAX_PROBES = 60
MAX_KEYS = 20_000
SAMPLE_ROWS = 200
#: Date columns named for one table's rows.
MAX_NAMED = 3
_TAG = "dms_period_limit"
#: The stored date, carried beside a date that a sub-query parsed from it.
_RAW = "dms_stored_date_"
#: On a select: its tables that are only looked up, and what picks their rows.
_LOOKED_UP = "dms_looked_up"
_PICKS = "dms_picks_rows_of"
_COMPARE = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
_NOW = (exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentDatetime)
#: With no other date in the table, a number from 1 to 12 is a month only when the
#: column says so: a budget of 9 is not September.
_MONTH_WORDS = ("month", "bulan", "月")
_PARTS = (exp.Month, exp.Quarter, exp.Week, exp.Day, exp.DayOfMonth, exp.DayOfWeek, exp.WeekOfYear)

# ------------------------------------------------------------------ stored dates
_YMD = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T ].*)?$")
_YM = re.compile(r"^(\d{4})[-/.](\d{1,2})$")
_MY = re.compile(r"^(\d{1,2})[-/.](\d{4})$")
_ORDERED = re.compile(r"^(\d{1,2})[-/. ](\d{1,2})[-/. ](\d{4})(?: \d{1,2}:.*)?$")
_QUARTER = re.compile(r"^(?:(\d{4})[- ]?Q([1-4])|Q([1-4])[- /]?(\d{4}))$", re.IGNORECASE)
_DAY_NAME = re.compile(r"^(\d{1,2})[-/ ]([A-Za-z]{3,9})\.?[-/, ]+(\d{4})(?: \d{1,2}:.*)?$")
_NAME_DAY = re.compile(r"^([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})$")
_NAME = re.compile(r"^([A-Za-z]{3,9})\.?[-/ ](\d{4})$")
_NAME_LAST = re.compile(r"^(\d{4})[-/ ]([A-Za-z]{3,9})$")
_CJK = re.compile(r"^(\d{4})年(\d{1,2})月(?:(\d{1,2})[日号])?$")
_MONTHS = {
    **{calendar.month_abbr[n].casefold(): n for n in range(1, 13)},
    **{"mac": 3, "mei": 5, "ogo": 8, "okt": 10, "dis": 12},
}


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _day(year: int, month: int, day: int) -> Key | None:
    try:
        one = date(year, month, day)
    except ValueError:
        return None
    return one, one


def _month(year: int, month: int) -> Key | None:
    if not (1 <= month <= 12 and 1900 <= year <= 2100):
        return None
    return date(year, month, 1), month_end(year, month)


def _named(word: str) -> int:
    return _MONTHS.get(word[:3].casefold(), 0)


def key_of(value: Any, order: str = "", *, number: bool = False) -> Key | None:
    """The day, month, quarter or year a cell holds, or None. Never a guess.

    ``order`` is ``dmy`` or ``mdy`` for ``03/11/2026``. ``number`` allows 2026, 202611
    and 20261103, which are only dates in a column known to hold them.
    """
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value, value
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float, Decimal)):
        if not number or value != int(value):
            return None
        text = str(int(value))
    else:
        text = " ".join(str(value).split())
    if text.isdigit():
        if not number:
            return None
        if len(text) == 4:
            year = int(text)
            return (date(year, 1, 1), date(year, 12, 31)) if 1900 <= year <= 2100 else None
        if len(text) == 6:
            return _month(int(text[:4]), int(text[4:]))
        if len(text) == 8:
            return _day(int(text[:4]), int(text[4:6]), int(text[6:]))
        return None
    if hit := _YMD.match(text):
        return _day(int(hit[1]), int(hit[2]), int(hit[3]))
    if hit := _YM.match(text):
        return _month(int(hit[1]), int(hit[2]))
    if hit := _MY.match(text):
        return _month(int(hit[2]), int(hit[1]))
    if hit := _ORDERED.match(text):
        first, second, year = int(hit[1]), int(hit[2]), int(hit[3])
        if order == "dmy":
            return _day(year, second, first)
        return _day(year, first, second) if order == "mdy" else None
    if hit := _QUARTER.match(text):
        year, quarter = int(hit[1] or hit[4]), int(hit[2] or hit[3])
        return date(year, quarter * 3 - 2, 1), month_end(year, quarter * 3)
    if hit := _DAY_NAME.match(text):
        return _day(int(hit[3]), _named(hit[2]), int(hit[1]))
    if hit := _NAME_DAY.match(text):
        return _day(int(hit[3]), _named(hit[1]), int(hit[2]))
    if hit := _NAME.match(text):
        return _month(int(hit[2]), _named(hit[1]))
    if hit := _NAME_LAST.match(text):
        return _month(int(hit[1]), _named(hit[2]))
    if hit := _CJK.match(text):
        year, month = int(hit[1]), int(hit[2])
        return _day(year, month, int(hit[3])) if hit[3] else _month(year, month)
    return None


def day_order(values: Sequence[Any]) -> str:
    """``dmy`` or ``mdy`` when the column's own values prove it, else ''."""
    found = set()
    for value in values:
        hit = _ORDERED.match(" ".join(str(value).split())) if isinstance(value, str) else None
        if hit and int(hit[1]) > 12:
            found.add("dmy")
        elif hit and int(hit[2]) > 12:
            found.add("mdy")
    return found.pop() if len(found) == 1 else ""


# ------------------------------------------------------------------ what was found
@dataclass(frozen=True)
class Span:
    """One date column of the rows behind one figure."""

    table: str
    column: str
    #: the dates of the rows that were counted
    days: Counter[Key]
    #: every date the table holds
    full: Counter[Key]
    #: the statement limits a date here
    limited: bool
    #: the date columns it limits, as (table, column), without year and month numbers
    limits: frozenset[tuple[str, str]] = frozenset()
    #: False: a limit could not be told apart from another condition
    separable: bool = True
    #: the column holds only a year number: its first day is not known (fiscal years)
    year_only: bool = False
    #: joined to a sub-query of dates, which can repeat rows once its limit is taken away
    crossed: bool = False
    #: rows counted whose date is written but cannot be read ("TBC")
    undated: int = 0
    #: read through a date that a sub-query hands on
    handed: bool = False
    #: rows shown as they are, not added up or counted
    listed: bool = False
    #: the own date of a table that is only looked up, when nothing else holds a date
    looked_up: bool = False
    #: the statement uses none of the table's date columns, and there are several
    loose: bool = False
    #: rows counted that have no date at all, and all rows counted
    blank: int = 0
    counted: int = 0
    #: a missing date may also be a row that an outer join did not find
    unsure: bool = False
    #: only the rows with a value of a table that may be missing: they feed this figure
    narrowed: bool = False

    @property
    def label(self) -> str:
        return " ".join(self.column.replace("_", " ").split()).lower()


@dataclass
class Part:
    """One SELECT of a UNION: what it calls itself, what it reads and its dates."""

    #: position in the select list -> the fixed text there
    labels: dict[int, str]
    tables: frozenset[str]
    spans: list[Span]


@dataclass
class Found:
    #: result column -> the dates behind it. A label column has none.
    outputs: list[tuple[str, list[Span]]] = field(default_factory=list)
    #: a date is limited somewhere in the statement
    limited: bool = False
    #: '', 'order' (day or month first is not known) or 'statement'
    unread: str = ""
    #: the name a statement gave a date -> the column it comes from
    names: dict[str, str] = field(default_factory=dict)
    #: the parts of a UNION, when the statement is one
    parts: list[Part] = field(default_factory=list)
    #: date columns of these tables that ``private`` keeps out
    held: set[str] = field(default_factory=set)
    #: a date is limited or grouped by somewhere, or the rows are cut in the order of one
    dated: bool = False
    #: a limited date that no span names: it stands in a step that is not followed
    missed: bool = False
    #: more dates are limited than are named
    more: bool = False

    def spans(self, skip: str = "") -> list[Span]:
        return [
            span
            for name, spans in self.outputs
            if not skip or name.casefold() != skip.casefold()
            for span in spans
        ]


@dataclass
class _Table:
    node: exp.Table
    columns: dict[str, tuple[str, str]]
    dates: list[str] = field(default_factory=list)
    years: list[str] = field(default_factory=list)
    months: list[str] = field(default_factory=list)


@dataclass
class _Source:
    alias: str
    table: _Table | None = None
    child: exp.Expression | None = None


@dataclass(frozen=True)
class _Col:
    """A date column as one select sees it, and where it comes from."""

    alias: str
    name: str
    table: str
    column: str
    child: bool = False
    #: the sub-query's output that holds the date as stored, when this one is parsed
    raw: str = ""

    @property
    def origin(self) -> tuple[str, str]:
        return self.table, self.column


class _Unread(Exception):
    pass


def _arg(node: exp.Expression, key: str) -> Any:
    return node.args.get(key) or node.args.get(f"{key}_")


def _set_with(node: exp.Expression, value: Any) -> None:
    node.set("with_" if "with_" in node.arg_types else "with", value)


def _conjuncts(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.Paren) and isinstance(node.this, (exp.And, exp.Paren)):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return [*_conjuncts(node.this), *_conjuncts(node.expression)]
    return [node]


def _own(node: exp.Expression, kind: Any, select: exp.Expression) -> Iterator[Any]:
    for item in node.find_all(kind):
        if item.find_ancestor(exp.Select) is select:
            yield item


def _needs_value(part: exp.Expression) -> bool:
    """``t.id IS NOT NULL`` or ``t.depot = 'S'``: never true for a row without a match."""
    if isinstance(part, exp.Not) and isinstance(part.this, exp.Is):
        part = part.this
        return isinstance(part.this, exp.Column) and isinstance(part.expression, exp.Null)
    plain = (exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
    return (
        isinstance(part, plain)
        and isinstance(part.this, exp.Column)
        and not part.expression.find(exp.Column, exp.Query, exp.Null)
    )


def _one_date_per_case(node: exp.Expression) -> bool:
    """Every CASE only picks how to read the date: each result holds the date column.

    ``CASE WHEN d LIKE '__/__/____' THEN STRPTIME(d, '%d/%m/%Y') ... END`` is a date.
    ``CASE WHEN d > '2026-10-01' THEN 1 END`` is not. A missing ELSE, or ELSE NULL, is a
    date that was not read, and the stored text beside it shows that.
    """
    cases = list(node.find_all(exp.Case))
    if any(not isinstance(i.parent, exp.Case) for i in node.find_all(exp.If)):
        return False
    for case in cases:
        results = [branch.args.get("true") for branch in case.args.get("ifs") or []]
        other = case.args.get("default")
        if other is not None and not isinstance(other, exp.Null):
            results.append(other)
        if not results or any(got is None or got.find(exp.Column) is None for got in results):
            return False
        if any(
            got.find(exp.Predicate) or got.find(exp.Add, exp.Sub, exp.DateAdd, exp.DateSub)
            for got in results
        ):
            return False
    return True


def _star(item: exp.Expression) -> bool:
    """``*`` or ``o.*``, not ``COUNT(*)``."""
    return isinstance(item, exp.Star) or (isinstance(item, exp.Column) and item.is_star)


def _covers(coarse: Key, fine: Key) -> bool:
    return coarse[0] <= fine[0] and fine[1] <= coarse[1]


def inside(day: Key, window: Key) -> bool:
    return _covers(window, day)


class _Reader:
    def __init__(
        self,
        root: exp.Expression,
        tables: Mapping[str, Any],
        run: Run,
        read: str,
        declared: tuple[str, str],
        prefer: frozenset[tuple[str, str]] = frozenset(),
        handed: frozenset[tuple[str, str]] = frozenset(),
        cache: dict[str, Any] | None = None,
        private: Callable[[str, str], bool] | None = None,
    ) -> None:
        self.root = root
        self.run = run
        self.read = read
        self.declared = declared
        self.prefer = prefer
        self.handed = handed
        self.private = private
        self.held: set[str] = set()
        self._everywhere: list[dict[tuple[str, str], None]] | None = None
        self.cache: dict[str, Any] = {} if cache is None else cache
        self.why = ""
        self.known: dict[str, Mapping[str, Any]] = {}
        for key, info in tables.items():
            for name in (str(key), str(info.get("name") or key)):
                self.known[name.casefold()] = info
                self.known.setdefault(name.casefold().split(".")[-1], info)
        self.ctes = {
            cte.alias_or_name.casefold(): cte.this for cte in root.find_all(exp.CTE)
        }
        schemas: dict[str, set[str]] = {}
        for node in root.find_all(exp.Table):
            if node.db:
                schemas.setdefault(node.name.casefold(), set()).add(node.db.casefold())
        #: names that two schemas have in this statement: these keep their schema
        self.twice = {name for name, held in schemas.items() if len(held) > 1}
        self._sources: dict[int, list[_Source]] = {}
        self._evals: dict[int, list[tuple[str, list[Span]]]] = {}
        self._doing: set[int] = set()
        self._naming: set[int] = set()
        self.stamps: set[tuple[str, str]] = set()
        self._carried: set[int] = set()
        #: limited in the ON of an outer join only: it picks no row of the figure
        self._idle: set[tuple[str, str]] = set()
        #: limited here, and left out because enough dates are named
        self._capped: set[tuple[str, str]] = set()

    # -------------------------------------------------------------- database
    def rows(self, query: exp.Expression) -> list[list[Any]]:
        sql = query.sql(dialect=self.read)
        if sql not in self.cache:
            if len(self.cache) >= MAX_PROBES:
                raise _Unread("too many probes")
            try:
                self.cache[sql] = [list(row) for row in self.run(sql)]
            except Exception as exc:  # noqa: BLE001 - said to the person as not readable
                self.cache[sql] = _Unread(str(exc)[:200])
        got = self.cache[sql]
        if isinstance(got, _Unread):
            raise got
        return list(got)

    def called(self, node: exp.Table) -> str:
        name = node.name.casefold()
        return f"{node.db.casefold()}.{name}" if node.db and name in self.twice else name

    def table(self, node: exp.Table) -> _Table | None:
        name = f"{node.db}.{node.name}" if node.db else node.name
        info = self.known.get(name.casefold()) or self.known.get(node.name.casefold())
        if info is None:
            return None
        bare = exp.Table(
            this=node.this.copy(),
            db=node.args["db"].copy() if node.args.get("db") else None,
            catalog=node.args["catalog"].copy() if node.args.get("catalog") else None,
        )
        columns = {
            str(col["name"]).casefold(): (
                str(col["name"]),
                str(col.get("type") or col.get("dtype") or "").upper(),
            )
            for col in info.get("columns") or []
            if isinstance(col, Mapping)
            and not str(col["name"]).startswith("_")
            and not classify_column(str(col["name"]), [], table=node.name)
        }
        out = _Table(bare, columns)
        if not columns:
            return out
        picked = [exp.column(name, quoted=True) for name, _type in columns.values()]
        rows = self.rows(exp.select(*picked).from_(bare.copy()).limit(SAMPLE_ROWS))
        numbers: dict[str, list[int | None]] = {}
        dated: dict[str, list[Key | None]] = {}
        for at, (key, (_name, kind)) in enumerate(columns.items()):
            cells = [row[at] for row in rows]
            held = [cell for cell in cells if cell is not None and str(cell).strip()]
            if not held:
                if kind.startswith(("DATE", "TIMESTAMP")):
                    out.dates.append(key)
                continue
            if all(isinstance(c, (int, Decimal)) and c == int(c) for c in held):
                numbers[key] = [None if c is None else int(c) for c in cells]
                continue
            order = day_order(held) or "dmy"
            keys = [key_of(cell, order) for cell in cells]
            if sum(k is not None for k in keys) >= 0.9 * len(held):
                out.dates.append(key)
                dated[key] = keys
        if self.private is not None:
            full = str(info.get("name") or node.name)
            held_back = {key for key in out.dates if self.private(full, columns[key][0])}
            self.held |= held_back
            out.dates = [key for key in out.dates if key not in held_back]
            dated = {key: keys for key, keys in dated.items() if key not in held_back}
        for key, values in numbers.items():
            seen = {v for v in values if v is not None}
            pairs = [
                [(v, k) for v, k in zip(values, keys, strict=True) if v is not None and k]
                for keys in dated.values()
            ]
            if all(1900 <= v <= 2100 for v in seen):
                near = any(p and all(abs(v - k[0].year) <= 1 for v, k in p) for p in pairs)
                if near or not dated:
                    out.years.append(key)
            elif all(1 <= v <= 12 for v in seen):
                if any(p and all(v == k[0].month for v, k in p) for p in pairs):
                    out.months.append(key)
        if not dated and out.years:
            out.months += [
                key
                for key, values in numbers.items()
                if any(word in key for word in _MONTH_WORDS)
                and all(v is not None and 1 <= v <= 12 for v in values)
            ]
        return out

    # -------------------------------------------------------------- structure
    def sources(self, select: exp.Select) -> list[_Source]:
        if id(select) in self._sources:
            return self._sources[id(select)]
        parts = [_arg(select, "from")] if _arg(select, "from") is not None else []
        out: list[_Source] = []
        for part in [*parts, *(select.args.get("joins") or [])]:
            node = part.this
            alias = node.alias_or_name.casefold()
            if isinstance(node, exp.Table):
                child = None if node.db else self.ctes.get(node.name.casefold())
                if child is not None:
                    out.append(_Source(alias, child=child))
                else:
                    out.append(_Source(alias, table=self.table(node)))
            elif isinstance(node, exp.Subquery):
                out.append(_Source(alias, child=node.this))
            else:
                out.append(_Source(alias))
        self._sources[id(select)] = out
        return out

    # -------------------------------------------------------------- looked up
    def unique(self, source: _Source, names: frozenset[str]) -> int:
        """2: the schema's primary key. 1: no two rows share these values. 0: they can."""
        if source.child is not None:
            inner = source.child
            if (
                not isinstance(inner, exp.Select)
                or any(inner.args.get(k) for k in ("group", "distinct", "limit", "qualify"))
                or any(next(_own(i, exp.AggFunc, inner), None) for i in inner.expressions)
                or len(self.sources(inner)) != 1
                or self.limits(inner)[1]
            ):
                return 0
            base = self.sources(inner)[0]
            if any(_star(i) for i in inner.expressions):
                return self.unique(base, names)
            below = {
                item.alias_or_name.casefold(): item.unalias().name.casefold()
                for item in inner.expressions
                if isinstance(item.unalias(), exp.Column)
            }
            if not names <= set(below):
                return 0
            return self.unique(base, frozenset(below[n] for n in names))
        if source.table is None or not names <= set(source.table.columns):
            return 0
        node = source.table.node
        info = self.known.get(f"{node.db}.{node.name}".casefold()) or self.known[
            node.name.casefold()
        ]
        keys = {
            str(c["name"]).casefold()
            for c in info.get("columns") or []
            if isinstance(c, Mapping) and c.get("pk")
        }
        if keys and keys <= names:
            return 2
        columns = [exp.column(source.table.columns[n][0], quoted=True) for n in sorted(names)]
        twice = (
            exp.select(exp.Count(this=exp.Star()))
            .from_(node.copy())
            .where(exp.and_(*[c.copy().is_(exp.null()).not_() for c in columns]))
            .group_by(*columns)
            .order_by("1 DESC")
            .limit(1)
        )
        try:
            most = self.rows(twice)
        except _Unread:
            return 0
        return int(bool(most) and int(most[0][0]) == 1)

    def looked_up(self, select: exp.Select) -> dict[str, tuple[set[str], list[exp.Select]]]:
        """Tables here that only say more about rows picked elsewhere: a name for an id.

        Alias -> (the sources that pick its rows, the sub-queries that do). A table is
        looked up when it is joined on its own key and the other side can repeat it, or
        when its key is IN a sub-query. The schema or the rows show the key, never a
        column's name. A table whose own date is limited or declared speaks for itself.
        """
        if _LOOKED_UP in select.meta:  # decided on the statement as the model wrote it
            marked: dict[str, set[str]] = select.meta[_LOOKED_UP]
            nested = [s for s in select.find_all(exp.Select) if s.parent_select is select]
            return {
                a: (set(d), [] if d else [s for s in nested if s.meta.get(_PICKS) == a])
                for a, d in marked.items()
            }
        sources = self.sources(select)
        pairs: dict[tuple[str, str], tuple[set[str], set[str]]] = {}
        inside_: dict[str, list[exp.Select]] = {}
        for part in self.conditions(select):
            if isinstance(part, exp.In) and isinstance(part.this, exp.Column):
                query = part.args.get("query")
                inner = query.this if isinstance(query, exp.Subquery) else query
                source = self.owner(part.this, select)
                if (
                    source is not None
                    and isinstance(inner, exp.Select)
                    and self.date_col(part.this, select) is None
                    and not self.part_of(part.this, select)
                    and not self.only_dates(inner)
                    and all(self.owner(c, inner) for c in _own(inner, exp.Column, inner))
                    and self.unique(source, frozenset({part.this.name.casefold()}))
                ):
                    inside_.setdefault(source.alias, []).append(inner)
                    inner.meta[_PICKS] = source.alias
            if not isinstance(part, exp.EQ):
                continue
            left, right = part.this, part.expression
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            if self.date_col(left, select) or self.date_col(right, select):
                continue
            if self.part_of(left, select) or self.part_of(right, select):
                continue
            one, two = self.owner(left, select), self.owner(right, select)
            if one is None or two is None or one is two:
                continue
            for a, mine, b, theirs in ((one, left, two, right), (two, right, one, left)):
                keys = pairs.setdefault((a.alias, b.alias), (set(), set()))
                keys[0].add(mine.name.casefold())
                keys[1].add(theirs.name.casefold())
        for join in select.args.get("joins") or []:
            for name in join.args.get("using") or []:
                word = name.name.casefold()
                at = join.this.alias_or_name.casefold()
                held = [
                    s.alias
                    for s in sources
                    if s.alias != at
                    and (
                        (s.table is not None and word in s.table.columns)
                        or (s.child is not None and word in self.names(s.child))
                    )
                ]
                for other in held[:1]:
                    for pair in ((at, other), (other, at)):
                        keys = pairs.setdefault(pair, (set(), set()))
                        keys[0].add(word)
                        keys[1].add(word)
        kept = self._kept_whole(select)
        limited = {c.alias for c in self.limits(select)[0]}
        table, column = self.declared
        by: dict[str, set[str]] = {}
        named = {s.alias: s for s in sources}
        for (alias, other), (mine_, theirs_) in pairs.items():
            source = named[alias]
            if (alias, other) in kept or alias in limited:
                continue
            strong = self.unique(source, frozenset(mine_))
            if strong and strong > self.unique(named[other], frozenset(theirs_)):
                by.setdefault(alias, set()).add(other)
        out: dict[str, tuple[set[str], list[exp.Select]]] = {}
        for alias in {*by, *inside_}:
            own = self.date_cols(named[alias])
            if alias in limited or any(
                c.column == column and table in ("", c.table) for c in own
            ):
                continue
            drivers, seen, todo = set(), {alias}, [*by.get(alias, ())]
            while todo:
                at = todo.pop()
                if at in seen:
                    continue
                seen.add(at)
                if by.get(at):
                    todo += by[at]
                else:
                    drivers.add(at)
            queries = [] if drivers else inside_.get(alias, [])
            if drivers or queries:
                out[alias] = (drivers, queries)
        select.meta[_LOOKED_UP] = {a: set(d) for a, (d, _queries) in out.items()}
        return out

    def _kept_whole(self, select: exp.Select) -> set[tuple[str, str]]:
        """(a, b): every row of a stays, also with no row of b, so b does not pick them."""
        out: set[tuple[str, str]] = set()
        before = [s.alias for s in self.sources(select)][:1]
        for join in select.args.get("joins") or []:
            alias, side = join.this.alias_or_name.casefold(), str(join.side).upper()
            if side in ("LEFT", "FULL"):
                out |= {(b, alias) for b in before}
            if side in ("RIGHT", "FULL"):
                out |= {(alias, b) for b in before}
            before.append(alias)
        return out

    def _optional(self, select: exp.Select) -> set[_Col]:
        """Dates limited only in the ON of a LEFT JOIN, in the table that may be missing.

        "Billed since January", LEFT JOIN payments ON ... AND got_on >= April: every bill is
        still counted, so April says nothing of what was billed.

        A date limit in an ON beside an outer join is followed in three shapes only, each in
        ``tests/test_dates_line_01.py``. Every other one is not read:

        - only LEFT JOINs, each to the first table, that limit dates of the joined table and
          of which no later condition asks anything: the limits drop no row of the first table;
        - one LEFT JOIN, and WHERE needs a value of the joined table (``IS NOT NULL``, ``= 'S'``);
        - one LEFT JOIN, then an INNER JOIN on the joined table. In these two the limit counts.
        """
        joins = select.args.get("joins") or []
        if not any(j.side for j in joins):
            return set()
        limited = [
            (at, got[0])
            for at, join in enumerate(joins)
            for part in (_conjuncts(join.args["on"]) if join.args.get("on") else [])
            if (got := self.limit(part, select)) is not None
        ]
        if not limited:
            return set()
        names = [s.alias for s in self.sources(select)]
        if select is not self.root or len(names) != len(joins) + 1:
            raise _Unread("a limit in an outer join of a step")

        def of(node: exp.Expression) -> set[str]:
            held = [self.owner(c, select) for c in _own(node, exp.Column, select)]
            return {s.alias if s is not None else "" for s in held}

        def left(at: int) -> bool:
            join = joins[at]
            return (
                str(join.side).upper() == "LEFT"
                and join.args.get("on") is not None
                and of(join.args["on"]) <= {names[0], names[at + 1]}
                and all(
                    cols and {c.alias for c in cols} == {names[at + 1]}
                    for place, cols in limited
                    if place == at
                )
            )

        asked = [
            part
            for key in ("where", "having", "qualify")
            if (held := _arg(select, key)) is not None
            for part in _conjuncts(held.this)
        ]
        others = set(names[1:])
        if all(left(at) for at in range(len(joins))) and not any(of(p) & others for p in asked):
            return {c for _at, cols in limited for c in cols}
        if left(0) and all(at == 0 for at, _cols in limited):
            where = _arg(select, "where")
            needs = [p for p in _conjuncts(where.this) if _needs_value(p)] if where else []
            if len(joins) == 1 and any(of(p) == {names[1]} for p in needs):
                return set()
            on = joins[1].args.get("on") if len(joins) == 2 else None
            if (
                isinstance(on, exp.EQ)
                and not joins[1].side
                and str(joins[1].kind).upper() in ("", "INNER")
                and isinstance(on.this, exp.Column)
                and isinstance(on.expression, exp.Column)
                and of(on) == {names[1], names[2]}
            ):
                return set()
        raise _Unread("a limit in the ON of an outer join")

    def _there(self, item: exp.Expression, select: exp.Select) -> exp.Expression | None:
        """The condition under which a row feeds a total of a table that may be missing.

        ``SUM(p.eur)`` over bills LEFT JOIN payments is a figure of the bills with a payment.
        """
        loose = {b for _a, b in self._kept_whole(select)}
        aggs = [
            a for a in _own(item, exp.AggFunc, select) if a.find_ancestor(exp.AggFunc) is None
        ]
        needed = [
            c
            for agg in aggs
            for c in _own(agg, exp.Column, select)
            if (source := self.owner(c, select)) is not None and source.alias in loose
        ]
        if not needed:
            return None
        if len(aggs) > 1 or item.find(exp.Window, exp.Filter):
            raise _Unread("several totals over an outer join")
        if item.find(exp.Case, exp.If, exp.Coalesce):
            return None  # a row without a match may be counted as nought
        return exp.and_(*[
            exp.Not(this=exp.Is(this=c.copy(), expression=exp.Null())) for c in needed
        ])

    def _by_date(self, select: exp.Select) -> bool:
        """It limits a date, groups by one, or cuts its rows in the order of one."""
        if self.limits(select)[1] or any(self._case(i, select)[2] for i in select.expressions):
            return True
        nodes: list[exp.Expression] = []
        if (group := select.args.get("group")) is not None:
            nodes = [group, *(i for i in select.expressions if not i.find(exp.AggFunc))]
        order = _arg(select, "order")
        if order is not None and _arg(select, "limit") is not None:
            nodes.append(order)
        return any(
            self.date_col(c, select) is not None or self.part_of(c, select)
            for node in nodes
            for c in _own(node, exp.Column, select)
        )

    def unnamed(self, spans: Sequence[Span]) -> bool:
        """Is a date limited that ``spans`` do not name? In an IN, an EXISTS or a step."""
        named = {(s.table, s.column) for s in spans}
        tables = {s.table for s in spans}
        for select in self.root.find_all(exp.Select):
            if select is not self.root and self.only_dates(select):
                continue  # SELECT MAX(month): the limit it feeds is the one that is seen
            cols = set(self.limits(select)[0])
            for item in select.expressions:
                cols |= self._case(item, select)[1]
            if {c.origin for c in cols} - named - self._idle - self._capped:
                return True
            for part in self.conditions(select):
                written = any(
                    text.is_string and key_of(str(text.this), "dmy") is not None
                    for text in part.find_all(exp.Literal)
                )
                for column in _own(part, exp.Column, select):
                    source = self.owner(column, select)
                    if source is None or self.date_col(column, select) is not None:
                        continue
                    if self.part_of(column, select):
                        stored = source.table
                        if stored is not None and self.called(stored.node) not in tables:
                            return True
                    elif source.child is not None and written:
                        return True  # a date that an earlier step worked out from others
        return False

    def carry(self, query: exp.Expression) -> None:
        """Hand the stored date on beside one that a sub-query parses from it.

        ``TRY_STRPTIME`` turns a date it cannot read into NULL, and a limit on the
        parsed date then drops the row without a trace. The stored text shows it.
        """
        if id(query) in self._carried:
            return
        self._carried.add(id(query))
        if not isinstance(query, exp.Select):
            for part in query.find_all(exp.Select):
                self.carry(part)
            return
        for source in self.sources(query):
            if source.child is not None:
                self.carry(source.child)
        around = query.parent
        from_there = isinstance(around, exp.CTE) or (
            isinstance(around, exp.Subquery) and isinstance(around.parent, (exp.From, exp.Join))
        )
        if (
            not from_there
            or query.args.get("group")
            or query.args.get("distinct")
            or any(next(_own(i, exp.AggFunc, query), None) for i in query.expressions)
        ):
            return
        dates = self.exposed(query)
        for item in list(query.expressions):
            name = item.alias_or_name.casefold()
            if _star(item) or name not in dates:
                continue
            column = next(item.find_all(exp.Column))
            col = self.date_col(column, query)
            if col is None or (isinstance(item.unalias(), exp.Column) and not col.raw):
                continue
            stored = column.copy()
            if col.raw:
                stored.set("this", exp.to_identifier(col.raw))
            hidden = f"{_RAW}{len(self._carried)}_{name}"
            query.append("expressions", exp.alias_(stored, hidden, quoted=True))

    def stored(self, query: exp.Expression) -> dict[str, str]:
        """Output -> the hidden output that ``carry`` put beside it."""
        out: dict[str, str] = {}
        if not isinstance(query, exp.Select):
            return out
        for item in query.expressions:
            name = item.alias_or_name.casefold()
            if name.startswith(_RAW):
                out[name[len(_RAW) :].split("_", 1)[1]] = name
            elif _star(item):
                for source in self.sources(query):
                    if source.child is not None:
                        out.update(self.stored(source.child))
        return out

    def owner(self, column: exp.Column, select: exp.Select) -> _Source | None:
        name, alias = column.name.casefold(), column.table.casefold()
        for source in self.sources(select):
            if alias:
                if source.alias == alias:
                    return source
            elif source.table is not None and name in source.table.columns:
                return source
            elif source.child is not None and name in self.names(source.child):
                return source
        return None

    def names(self, query: exp.Expression) -> list[str]:
        while isinstance(query, (exp.Union, exp.Except, exp.Intersect, exp.Subquery)):
            query = query.this
        out: list[str] = []
        if not isinstance(query, exp.Select):
            return out
        for item in query.expressions:
            if _star(item):
                for source in self.sources(query):
                    out += list(source.table.columns) if source.table else []
                    out += self.names(source.child) if source.child is not None else []
            elif not item.alias_or_name.startswith(_RAW):
                out.append(item.alias_or_name.casefold())
        return out

    def exposed(self, query: exp.Expression) -> dict[str, tuple[str, str]]:
        """Output columns that are a row's own date (or its month), and their origin."""
        while isinstance(query, (exp.Union, exp.Except, exp.Intersect, exp.Subquery)):
            query = query.this
        out: dict[str, tuple[str, str]] = {}
        if not isinstance(query, exp.Select) or id(query) in self._naming:
            return out
        select = query
        self._naming.add(id(select))
        try:
            for item in select.expressions:
                if item.alias_or_name.startswith(_RAW):
                    continue
                if _star(item):
                    for source in self.sources(select):
                        for col in self.date_cols(source):
                            out[col.name] = col.origin
                    continue
                inner = item.unalias()
                columns = list(inner.find_all(exp.Column))
                if (
                    not columns
                    or inner.find(exp.AggFunc, exp.Window, exp.Select, *_PARTS)
                    or not _one_date_per_case(inner)
                    or len({c.sql().casefold() for c in columns}) != 1
                    or any(str(e.this).upper() != "YEAR" for e in inner.find_all(exp.Extract))
                ):
                    continue
                found = self.date_col(columns[0], select)
                if found is not None:
                    out[item.alias_or_name.casefold()] = found.origin
        finally:
            self._naming.discard(id(select))
        return out

    def date_cols(self, source: _Source) -> list[_Col]:
        if source.table is not None:
            name = self.called(source.table.node)
            return [_Col(source.alias, c, name, c) for c in source.table.dates]
        if source.child is not None:
            raw = self.stored(source.child)
            return [
                _Col(source.alias, out, table, column, child=True, raw=raw.get(out, ""))
                for out, (table, column) in self.exposed(source.child).items()
            ]
        return []

    def date_col(self, column: exp.Column, select: exp.Select) -> _Col | None:
        source = self.owner(column, select)
        if source is None:
            return None
        name = column.name.casefold()
        return next((c for c in self.date_cols(source) if c.name == name), None)

    def part_of(self, column: exp.Column, select: exp.Select) -> bool:
        """A year or month number, or a value of a sub-query that only holds dates."""
        source = self.owner(column, select)
        if source is None:
            return False
        name = column.name.casefold()
        if source.table is not None:
            return name in source.table.years or name in source.table.months
        return source.child is not None and self.only_dates(source.child)

    def only_dates(self, query: exp.Expression) -> bool:
        """``SELECT MAX(month) FROM gl``: it says which dates, and feeds no figure."""
        while isinstance(query, exp.Subquery):
            query = query.this
        if not isinstance(query, exp.Select):
            return False
        for item in query.expressions:
            if _star(item):
                return False
            if any(not isinstance(a, (exp.Min, exp.Max)) for a in _own(item, exp.AggFunc, query)):
                return False
            for column in _own(item, exp.Column, query):
                if not (self.date_col(column, query) or self.part_of(column, query)):
                    return False
            if any(not self.only_dates(s) for s in item.find_all(exp.Select)):
                return False
            if not item.find(exp.Column) and not self._says_date(item, query):
                return False
        return True

    def _says_date(self, node: exp.Expression, select: exp.Select) -> bool:
        if node.find(*_NOW, exp.Select, exp.Placeholder, exp.Parameter):
            return True
        for literal in node.find_all(exp.Literal):
            if key_of(str(literal.this), "dmy", number=not literal.is_string):
                return True
        return any(
            source.child is not None and self.only_dates(source.child)
            for column in _own(node, exp.Column, select)
            if (source := self.owner(column, select)) is not None
        )

    def limit(self, node: exp.Expression, select: exp.Select) -> tuple[set[_Col], bool] | None:
        """The dates one condition limits, and whether it holds only those. None: no limit."""
        bare = node
        while isinstance(bare, (exp.Paren, exp.Not)):
            bare = bare.this
        if isinstance(bare, exp.Is):
            return None
        columns = list(_own(node, exp.Column, select))
        dates = {c for column in columns if (c := self.date_col(column, select)) is not None}
        parts = [column for column in columns if self.part_of(column, select)]
        if not dates and not parts:
            return None
        if len(dates) + len({p.sql() for p in parts}) > 1 and not self._says_date(node, select):
            return None  # shipped after promised: two dates of one row, no period
        if not dates and not any(isinstance(n, exp.Literal) for n in node.walk()):
            if not self._says_date(node, select):
                return None
        whole = all(
            self.date_col(column, select) is not None or self.part_of(column, select)
            for column in columns
        )
        return dates, whole

    def conditions(self, select: exp.Select) -> list[exp.Expression]:
        nodes = [
            _arg(select, key).this
            for key in ("where", "having", "qualify")
            if _arg(select, key) is not None
        ]
        nodes += [j.args["on"] for j in select.args.get("joins") or [] if j.args.get("on")]
        return [part for node in nodes for part in _conjuncts(node)]

    def limits(self, select: exp.Select) -> tuple[set[_Col], bool, bool]:
        """(columns limited, any limit at all, all of them separable), and tag them."""
        cols: set[_Col] = set()
        found, clean = False, True
        same: list[set[_Col]] = []
        for part in self.conditions(select):
            if isinstance(part, exp.EQ):
                sides = [
                    self.date_col(s, select) if isinstance(s, exp.Column) else None
                    for s in (part.this, part.expression)
                ]
                if sides[0] is not None and sides[1] is not None:
                    same.append({sides[0], sides[1]})
            got = self.limit(part, select)
            if got is None:
                continue
            found = True
            cols |= got[0]
            if got[1] and part.find_ancestor(exp.Having, exp.Qualify) is None:
                part.meta[_TAG] = True
            else:
                clean = False
        for pair in [*same, *same]:
            if cols & pair:
                cols |= pair
        return cols, found, clean

    # -------------------------------------------------------------- figures
    def evaluate(self, query: exp.Expression) -> list[tuple[str, list[Span]]]:
        while isinstance(query, (exp.Subquery, exp.Paren)):
            query = query.this
        if isinstance(query, (exp.Union, exp.Except, exp.Intersect)):
            left, right = self.evaluate(query.this), self.evaluate(query.expression)
            return [
                (name, [*spans, *(right[at][1] if at < len(right) else [])])
                for at, (name, spans) in enumerate(left)
            ]
        if not isinstance(query, exp.Select):
            raise _Unread("not a select")
        if id(query) in self._evals:
            return self._evals[id(query)]
        if id(query) in self._doing:
            raise _Unread("recursive")
        self._doing.add(id(query))
        try:
            out = self._select(query)
        finally:
            self._doing.discard(id(query))
        self._evals[id(query)] = out
        return out

    def _select(self, select: exp.Select) -> list[tuple[str, list[Span]]]:
        cols, found, clean = self.limits(select)
        figures = any(
            next(_own(item, exp.AggFunc, select), None) is not None for item in select.expressions
        )
        grouped = bool(select.args.get("group")) or any(
            next(_own(item, exp.AggFunc, select), None) is not None
            and not item.find(exp.Window)
            for item in select.expressions
        )
        out: list[tuple[str, list[Span]]] = []
        for item in select.expressions:
            name = item.alias_or_name
            if name.startswith(_RAW):
                continue
            if _star(item):
                spans = self._item(select, item, cols, found, clean, grouped)
                out += [(n, spans) for n in self.names(select)] or [("*", spans)]
                continue
            aggs = list(_own(item, exp.AggFunc, select))
            nested = [s for s in item.find_all(exp.Select) if s.parent_select is select]
            if grouped and not aggs and not nested and figures:
                out.append((name, []))  # what the rows are grouped by, not a figure
                continue
            spans = []
            for inner in nested:
                spans += [s for _n, got in self.evaluate(inner) for s in got]
            if not nested or aggs or next(_own(item, exp.Column, select), None) is not None:
                spans += self._item(select, item, cols, found, clean, grouped)
            if aggs or nested:
                spans = [replace(s, listed=False) for s in spans]
            out.append((name, spans))
        return out

    def parts(self, root: exp.Expression) -> list[Part]:
        """The parts of a UNION list, also when an outer SELECT only passes them on."""
        query = root
        while isinstance(query, exp.Select):
            sources = self.sources(query)
            passed = (
                len(sources) == 1
                and sources[0].child is not None
                and not any(
                    _arg(query, k) for k in ("where", "group", "having", "distinct", "limit")
                )
                and [i.unalias().name.casefold() for i in query.expressions]
                == self.names(sources[0].child)
                and all(isinstance(i.unalias(), exp.Column) for i in query.expressions)
            )
            if not passed or sources[0].child is None:
                return []
            query = sources[0].child
        todo, selects = [query], []
        while todo:
            node = todo.pop(0)
            if isinstance(node, (exp.Subquery, exp.Paren)):
                todo.insert(0, node.this)
            elif isinstance(node, exp.Union) and type(node) is exp.Union:
                todo[:0] = [node.this, node.expression]
            elif isinstance(node, exp.Select):
                selects.append(node)
            else:
                return []
        if len(selects) < 2:
            return []
        out = []
        for select in selects:
            labels = {
                at: " ".join(str(item.unalias().this).split())
                for at, item in enumerate(select.expressions)
                if isinstance(item.unalias(), exp.Literal) and item.unalias().is_string
            }
            spans: list[Span] = []
            for _name, got in self.evaluate(select):
                spans += [s for s in got if s not in spans]
            out.append(Part(labels, frozenset(self.reads(select)), spans))
        return out

    def reads(self, query: exp.Expression) -> set[str]:
        """Every stored table a query reads, through its CTEs."""
        out: set[str] = set()
        seen: set[int] = set()
        todo = [query]
        while todo:
            node = todo.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            for table in node.find_all(exp.Table):
                child = None if table.db else self.ctes.get(table.name.casefold())
                if child is not None:
                    todo.append(child)
                else:
                    out.add(table.name.casefold())
        return out

    def _case(
        self, item: exp.Expression, select: exp.Select
    ) -> tuple[exp.Expression | None, set[_Col], bool, bool]:
        """The date condition every total in ``item`` counts under, if there is one."""
        wanted: list[exp.Expression] = []
        cols: set[_Col] = set()
        found, clean, every = False, True, True
        for agg in _own(item, exp.AggFunc, select):
            if agg.find_ancestor(exp.AggFunc) is not None:
                continue
            branches: list[exp.Expression] = []
            kept = agg.parent
            if isinstance(kept, exp.Filter):
                branches = [kept.expression.this]
            else:
                node = next(_own(agg, (exp.Case, exp.If), select), None)
                if node is not None:
                    other = node.args.get("default" if isinstance(node, exp.Case) else "false")
                    empty = other is None or isinstance(other, exp.Null) or other.sql() == "0"
                    ifs = node.args.get("ifs") if isinstance(node, exp.Case) else [node]
                    branches = [branch.this for branch in ifs or []] if empty else []
            dated: list[exp.Expression] = []
            for branch in branches:
                mine: list[exp.Expression] = []
                for part in _conjuncts(branch):
                    got = self.limit(part, select)
                    if got is None:
                        continue
                    found = True
                    cols |= got[0]
                    clean = clean and got[1]
                    if got[1]:
                        part.meta[_TAG] = True
                    mine.append(part)
                if mine:
                    dated.append(exp.and_(*[p.copy() for p in mine]))
            if dated and len(dated) == len(branches):
                wanted.append(exp.paren(exp.or_(*dated)))
            else:
                every = False
        condition = exp.paren(exp.or_(*wanted)) if wanted and every else None
        return condition, cols, found, clean

    def _item(
        self,
        select: exp.Select,
        item: exp.Expression,
        limited: set[_Col],
        found: bool,
        clean: bool,
        grouped: bool,
    ) -> list[Span]:
        looked = self.looked_up(select)
        spans = self._spans(select, item, limited, found, clean, grouped, looked)
        if spans or not looked:
            return spans
        # Only a customer's own "since" date is left. It says nothing about these rows.
        own = self._spans(select, item, limited, found, clean, grouped, {})
        return [replace(s, looked_up=True) for s in own]

    def _spans(
        self,
        select: exp.Select,
        item: exp.Expression,
        limited: set[_Col],
        found: bool,
        clean: bool,
        grouped: bool,
        looked: dict[str, tuple[set[str], list[exp.Select]]],
    ) -> list[Span]:
        condition, more, here, tidy = self._case(item, select)
        limited, found, clean = limited | more, found or here, clean and tidy
        sources = self.sources(select)
        feeding = [s for s in sources if s.child is None or not self.only_dates(s.child)]
        refs = [
            (source, column.name.casefold())
            for column in _own(item, exp.Column, select)
            if (source := self.owner(column, select)) is not None and source in feeding
        ]
        optional = self._optional(select)
        idle = {c.alias for c in optional}
        # COUNT(*) counts the rows of the table that is kept, not of the one that may be missing.
        counted = [s for s in feeding if s.alias not in idle] or feeding
        used = [s for s in feeding if any(s is r for r, _n in refs)] or counted
        speaking = {s.alias for s in used}
        dropped = {c for c in optional if c.alias not in speaking}
        self._idle |= {c.origin for c in dropped}
        limited = limited - dropped
        there = self._there(item, select)
        if there is not None:
            condition = there if condition is None else exp.and_(condition, there)
        spans: list[Span] = []
        if looked:
            # The rows that pick a looked-up row count, not that row's own date.
            picking = {a for s in used for a in looked.get(s.alias, (set(), []))[0]}
            queries = [q for s in used for q in looked.get(s.alias, (set(), []))[1]]
            feeding = [s for s in feeding if s.alias not in looked]
            used = [s for s in feeding if s in used or s.alias in picking]
            for query in queries:
                spans += [s for _n, got in self.evaluate(query) for s in got if s not in spans]
            if not used:
                return spans
        chosen: list[_Col] = []
        empty: list[Span] = []
        for chosen, loose in self._choose(select, used, feeding, limited):
            told = []
            for col in chosen:
                span = self._measure(select, col, condition, limited, found, clean, grouped)
                if span.days or span.undated:
                    told.append(replace(span, loose=loose, narrowed=there is not None))
                else:
                    empty = [span]  # empty in every counted row: it says nothing of them
                if loose and len(told) > MAX_NAMED:
                    raise _Unread("too many date columns, and none is used")
            if told:
                spans += told
                empty = []
                break
        spans += empty
        for source in used:
            if source.child is None or any(c.alias == source.alias for c in chosen):
                continue
            wanted = {name for owner, name in refs if owner is source}
            for name, got in self.evaluate(source.child):
                if not wanted or name.casefold() in wanted:
                    spans += [s for s in got if s not in spans]
        return spans

    def used(self, select: exp.Select) -> list[dict[tuple[str, str], None]]:
        """Origins of the dates it limits, groups by or shows, and sorts by.

        A date that is only tested for empty, or that a step only hands on, is not used.
        """
        limits = {c.origin: None for c in self.limits(select)[0]}
        for item in select.expressions:
            limits |= {c.origin: None for c in self._case(item, select)[1]}
        around = select.find_ancestor(exp.CTE, exp.Subquery)
        grouped = select.args.get("group")
        shown: dict[tuple[str, str], None] = {}
        for item in [*select.expressions, *([grouped] if grouped is not None else [])]:
            if around is not None and grouped is None and isinstance(item.unalias(), exp.Column):
                continue
            for column in _own(item, exp.Column, select):
                test = column.find_ancestor(exp.Is, exp.Select)
                if isinstance(test, exp.Is) or isinstance(column.parent, exp.Count):
                    continue
                if col := self.date_col(column, select):
                    shown[col.origin] = None
        order = _arg(select, "order")
        by = [self.date_col(c, select) for c in _own(order, exp.Column, select)] if order else []
        return [limits, shown, {c.origin: None for c in by[:1] if c is not None}]

    def everywhere(self) -> list[dict[tuple[str, str], None]]:
        """The same for the whole statement."""
        if self._everywhere is None:
            out: list[dict[tuple[str, str], None]] = [{}, {}, {}]
            for select in self.root.find_all(exp.Select):
                for all_, mine in zip(out, self.used(select), strict=True):
                    all_ |= mine
            self._everywhere = out
        return self._everywhere

    def _choose(
        self,
        select: exp.Select,
        used: list[_Source],
        feeding: list[_Source],
        limited: set[_Col],
    ) -> list[tuple[list[_Col], bool]]:
        """Which date columns speak for these rows, best first. True: none of them is used.

        The dates that are limited, else those grouped by or shown, else the one sorted by:
        here first, then anywhere in the statement. Else every date column of the rows.
        """
        usable = [
            col
            for source in [*used, *(s for s in feeding if s not in used)]
            for col in self.date_cols(source)
            if not col.child or col in limited or col.origin in self.handed
        ]
        table, column = self.declared
        if column:
            named = [c for c in usable if c.column == column and table in ("", c.table)]
            if named:
                return [(named[:1], False)]
        near = {s.alias for s in used}
        mine = [c for c in usable if c in limited]
        mine.sort(key=lambda c: c.alias not in near)  # every one is said, the figure's own first
        out: list[tuple[list[_Col], bool]] = []
        if mine:
            seen: dict[tuple[str, str], _Col] = {c.origin: c for c in reversed(mine)}
            every = list(seen.values())[::-1]
            self._capped |= {c.origin for c in every[MAX_NAMED:]}
            out.append((every[:MAX_NAMED], False))
        here = [c for c in usable if c.alias in near]
        preferred = [c for c in usable if c.origin in self.prefer]
        if preferred:
            out.append((preferred[:1], False))
        _limits, shown, by = self.used(select)
        limits_, shown_, by_ = self.everywhere()
        for wanted in (shown, limits_, shown_, by, by_):
            # In the order of the statement, one for each stored column.
            first = {o: next((c for c in here if c.origin == o), None) for o in wanted}
            cols = [c for c in first.values() if c is not None][:MAX_NAMED]
            if cols:
                out.append((cols, False))
        if here:
            out.append((here, len({c.origin for c in here}) > 1))
        if out:
            return out
        for source in used:
            if source.table is None or source.table.dates or not source.table.years:
                continue
            name = self.called(source.table.node)
            touched = any(
                self.part_of(c, select)
                for part in self.conditions(select)
                for c in _own(part, exp.Column, select)
            )
            year = source.table.years[0]
            if source.table.months or touched or column == year:
                return [([_Col(source.alias, year, name, year)], False)]
        return []

    def _measure(
        self,
        select: exp.Select,
        col: _Col,
        condition: exp.Expression | None,
        limited: set[_Col],
        found: bool,
        clean: bool,
        grouped: bool,
    ) -> Span:
        source = next(s for s in self.sources(select) if s.alias == col.alias)
        year_only = source.table is not None and col.name in source.table.years
        months = source.table.months[:1] if year_only and source.table is not None else []
        full = self._full(col) if not year_only else self._numbers(source.table, col, months)
        order = getattr(full, "order", "")  # only the values prove it, never the statement
        refs: list[exp.Expression] = [
            exp.column(n, table=col.alias, quoted=False) for n in [col.name, *months]
        ]
        for ref in refs:
            if source.table is not None:
                ref.set("this", exp.to_identifier(source.table.columns[ref.name][0], quoted=True))
        probe = select.copy()
        having = _arg(select, "having")
        cut = _arg(select, "limit") or _arg(select, "qualify") or _arg(select, "distinct")
        if grouped:
            for key in ("group", "having", "order", "limit", "offset", "distinct", "qualify"):
                probe.set(key, None)
        if not grouped:
            self._sorted(probe, select)
        if col.raw:
            refs.append(exp.column(col.raw, table=col.alias, quoted=True))
        plain = refs
        if not year_only and col.origin in self.stamps:
            refs = [exp.cast(refs[-1], "DATE")]
        probe.set("distinct", None)
        if condition is not None:
            probe = probe.where(condition.copy())
        self._with(probe, select)

        def counted(by: list[exp.Expression]) -> list[list[Any]]:
            each = probe.copy()
            each.set("expressions", [exp.alias_(r.copy(), f"k{n}") for n, r in enumerate(by)])
            if not any(_arg(each, part) for part in ("limit", "offset", "qualify", "group")):
                # Asked of the answer's own join: a connected database refuses a step over one.
                each.set("order", None)
                each.append("expressions", exp.Count(this=exp.Star()))
                return self.rows(each.group_by(*[r.copy() for r in by]).limit(MAX_KEYS + 1))
            names = [exp.column(f"k{at}") for at in range(len(by))]
            outer = (
                exp.select(*names, exp.Count(this=exp.Star()))
                .from_(exp.Subquery(this=each, alias=exp.TableAlias(this=exp.to_identifier("q"))))
                .group_by(*names)
                .limit(MAX_KEYS + 1)
            )
            self._lift(outer, each)
            return self.rows(outer)

        try:
            rows = counted(refs)
        except _Unread:
            if refs is plain or not col.child:
                raise
            refs = plain  # a sub-query made text of the time: 2026-10 is no DATE
            rows = counted(refs)
        if col.raw and len(refs) == 2:
            # The stored date decides. A parsed one speaks only where DMS cannot read it.
            rows = [
                [stored if _reads(stored, order) or parsed is None else parsed, count]
                for parsed, stored, count in rows
            ]
        read = self._keys(rows, order, year_only)
        undated = read.undated
        outer = any(self._kept_whole(s) for s in self.root.find_all(exp.Select))
        lost = outer if col.child else any(b == col.alias for _a, b in self._kept_whole(select))
        coarse = False
        days: Counter[Key] = read
        if col.child and source.child is not None:
            # The month a sub-query hands on is no finer than the days it was built from.
            below = [
                s
                for _n, got in self.evaluate(source.child)
                for s in got
                if (s.table, s.column) == col.origin
            ]
            if below and col.raw:
                clean = clean and all(s.separable for s in below)
                found = found or any(s.limited for s in below)
            elif below:
                fine: Counter[Key] = Counter()
                for span in below:
                    fine |= span.days
                coarse = not set(days) <= set(fine)
                if coarse:
                    days = Counter(
                        {k: n for k, n in fine.items() if any(_covers(d, k) for d in days)}
                    )
                clean = clean and all(s.separable for s in below)
                found = found or any(s.limited for s in below)
        if grouped and (having is not None or cut is not None):
            days, trimmed = self._returned(select, days, order)
            if trimmed:
                lost = True
                found, clean = True, False
        elif cut is not None and not isinstance(cut, exp.Distinct):
            found, clean = True, False
        return Span(
            table=col.table,
            column=col.column,
            days=days,
            full=full,
            limited=found,
            limits=frozenset(c.origin for c in limited),
            separable=clean,
            year_only=year_only and not months,
            crossed=coarse
            or any(
                s.child is not None and self.only_dates(s.child) for s in self.sources(select)
            ),
            undated=undated,
            blank=read.blank,
            counted=sum(read.values()) + read.blank + undated,
            unsure=lost and read.blank > 0,
            handed=col.child,
            listed=not grouped or not any(
                next(_own(i, exp.AggFunc, select), None) for i in select.expressions
            ),
        )

    def _sorted(self, probe: exp.Select, select: exp.Select) -> None:
        """``ORDER BY 1`` and ``ORDER BY role`` mean the select list that a probe replaces."""
        order = _arg(probe, "order")
        if order is None:
            return
        if _arg(select, "limit") is None and _arg(select, "offset") is None:
            probe.set("order", None)
            return
        items = [item.unalias() for item in select.expressions]
        named = {item.alias.casefold(): item.unalias() for item in select.expressions if item.alias}
        for term in order.expressions:
            by = term.this
            if isinstance(by, exp.Literal) and not by.is_string:
                at = int(str(by.this)) - 1
                if 0 <= at < len(items):
                    term.set("this", items[at].copy())
            elif isinstance(by, exp.Column) and not by.table and by.name.casefold() in named:
                term.set("this", named[by.name.casefold()].copy())

    def _returned(
        self, select: exp.Select, days: Counter[Key], order: str
    ) -> tuple[Counter[Key], bool]:
        """Rows grouped by date and then cut (the latest month): keep the dates returned."""
        outs = [
            name
            for item in select.expressions
            if (name := item.alias_or_name.casefold()) in self.exposed(select)
        ]
        ordered = _arg(select, "order")
        first = ordered.expressions[0].this if ordered is not None else None
        by_date = isinstance(first, exp.Literal) or (
            first is not None
            and any(
                c.name.casefold() in outs or self.date_col(c, select) is not None
                for c in first.find_all(exp.Column)
            )
            and first.find(exp.AggFunc) is None
        )
        if isinstance(first, exp.Literal) and not first.is_string:
            at = int(str(first.this)) - 1
            by_date = (
                0 <= at < len(select.expressions)
                and select.expressions[at].alias_or_name.casefold() in outs
            )
        having = _arg(select, "having")
        dated = having is not None and any(
            self.limit(part, select) is not None for part in _conjuncts(having.this)
        )
        if dated and not outs:
            raise _Unread("a date limit on groups")
        if not outs or not (dated or (by_date and _arg(select, "limit") is not None)):
            return days, False
        inner = select.copy()
        self._with(inner, select)
        name = exp.column(outs[0])
        outer = (
            exp.select(name)
            .from_(exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier("q"))))
            .group_by(name.copy())
        )
        self._lift(outer, inner)
        kept = self._keys([[row[0], 1] for row in self.rows(outer)], order, False)
        return Counter({k: n for k, n in days.items() if any(_covers(d, k) for d in kept)}), True

    def _with(self, probe: exp.Expression, select: exp.Expression) -> None:
        """Give a select taken out of the statement the CTEs that it can see."""
        ctes = _arg(self.root, "with")
        if ctes is None or select is self.root:
            return
        around = select.find_ancestor(exp.CTE)
        if _arg(probe, "with") is None:
            mine = ctes.copy()
            if around is not None:
                before = []
                for cte in ctes.expressions:
                    if cte is around:
                        break
                    before.append(cte.copy())
                if not before:
                    return
                mine.set("expressions", before)
            _set_with(probe, mine)

    @staticmethod
    def _lift(outer: exp.Expression, inner: exp.Expression) -> None:
        """Some engines take WITH only at the top."""
        ctes = _arg(inner, "with")
        if ctes is not None:
            _set_with(inner, None)
            inner.args.pop("with", None)
            _set_with(outer, ctes)

    def _full(self, col: _Col) -> Counter[Any]:
        info = self.known.get(col.table)
        node = next(
            (
                s.table.node
                for got in self._sources.values()
                for s in got
                if s.table is not None and self.called(s.table.node) == col.table
            ),
            None,
        )
        if info is None or node is None:
            raise _Unread("no table")
        real = next(
            str(c["name"]) for c in info["columns"] if str(c["name"]).casefold() == col.column
        )
        ref = exp.column(real, quoted=True)
        kind = next(
            str(c.get("type") or "").upper()
            for c in info["columns"]
            if str(c["name"]).casefold() == col.column
        )

        def held(by: exp.Expression) -> list[list[Any]]:
            query = exp.select(by, exp.Count(this=exp.Star())).from_(node.copy())
            return self.rows(query.group_by(by.copy()).limit(MAX_KEYS + 1))

        rows: list[list[Any]] = []
        if kind.startswith(("TIMESTAMP", "DATETIME")) and self.read == SERVING_DIALECT:
            # One entry a day, not one a second.
            try:
                rows = held(exp.cast(ref.copy(), "DATE"))
                self.stamps.add(col.origin)
            except _Unread:
                rows = []
        rows = rows or held(ref)
        order = day_order([row[0] for row in rows])
        return self._keys(rows, order, False, keep=True)

    def _numbers(self, table: _Table | None, col: _Col, months: list[str]) -> Counter[Key]:
        if table is None:
            raise _Unread("no table")
        refs = [exp.column(table.columns[n][0], quoted=True) for n in [col.name, *months]]
        rows = self.rows(
            exp.select(*refs, exp.Count(this=exp.Star()))
            .from_(table.node.copy())
            .group_by(*[r.copy() for r in refs])
            .limit(MAX_KEYS + 1)
        )
        return self._keys(rows, "", True)

    def _keys(
        self, rows: list[list[Any]], order: str, number: bool, *, keep: bool = False
    ) -> _Dates:
        if len(rows) > MAX_KEYS:
            raise _Unread("too many dates")
        out = _Dates(order if keep else "")
        for *cells, count in rows:
            if cells[0] is None or not str(cells[0]).strip():
                out.blank += int(count)
                continue
            if len(cells) == 2:
                key = _month(int(cells[0]), int(cells[1])) if cells[1] is not None else None
            else:
                key = key_of(cells[0], order, number=number or isinstance(cells[0], int))
            if key is None:
                if isinstance(cells[0], str) and _ORDERED.match(" ".join(cells[0].split())):
                    self.why = "order"
                    raise _Unread("day or month first is not known")
                out.undated += int(count)  # "TBC" in a date column: no date to read
                continue
            out[key] += int(count)
        if out.undated and not out:
            raise _Unread("no value is a date")
        return out


def _reads(value: Any, order: str) -> bool:
    """DMS reads this date, or it is one whose day and month order is not known."""
    if key_of(value, order) is not None:
        return True
    return isinstance(value, str) and bool(_ORDERED.match(" ".join(value.split())))


class _Dates(Counter[Key]):
    """Dates and their rows, with the order the values proved and the rows not read."""

    def __init__(self, order: str) -> None:
        super().__init__()
        self.order = order
        self.undated = 0
        self.blank = 0


# ------------------------------------------------------------------ the door
def split_column(name: str) -> tuple[str, str]:
    """``sales.orders.order_date`` -> (``orders``, ``order_date``)."""
    parts = [p.strip('"` ').casefold() for p in str(name or "").split(".")]
    return (parts[-2] if len(parts) > 1 else ""), parts[-1]


def find(
    sql: str,
    dialect: str | None,
    tables: Mapping[str, Any],
    run: Run,
    *,
    column: str = "",
    cache: dict[str, Any] | None = None,
    widen: bool = True,
    private: Callable[[str, str], bool] | None = None,
) -> tuple[Found, Found | None]:
    """The dates behind every figure, and the same with the date limits taken away.

    The second is what the statement would have counted over all dates. It is None when
    a limit cannot be taken away cleanly, or when ``widen`` is off: it reads the table again.
    ``private`` says which date column of which table may not be named.
    """
    read = dialect or SERVING_DIALECT
    declared = split_column(column)
    memo: dict[str, Any] = {} if cache is None else cache
    try:
        root = parse_one(sql, read=read)
    except Exception:  # noqa: BLE001 - other gates refuse what cannot be read
        return Found(unread="statement"), None
    for at, part in enumerate(root.find_all(exp.Subquery)):
        # A probe has to name the sub-query it reads from. Not every statement does.
        if isinstance(part.parent, (exp.From, exp.Join)) and not part.alias:
            part.set("alias", exp.TableAlias(this=exp.to_identifier(f"dms_part_{at}")))
    reader = _Reader(root, tables, run, read, declared, cache=memo, private=private)
    try:
        # A star in a UNION must keep its number of columns.
        if not any(
            _star(i) for u in root.find_all(exp.Union) for s in u.find_all(exp.Select)
            for i in s.expressions
        ):
            for select in list(root.find_all(exp.Select)):
                reader.carry(select)
        found = Found(outputs=reader.evaluate(root))
        for select in root.find_all(exp.Select):
            found.limited = found.limited or reader.limits(select)[1]
            for name, (_table, real) in reader.exposed(select).items():
                found.names.setdefault(name, real)
        found.parts = reader.parts(root)
        found.held = reader.held
        found.limited = found.limited or any(s.limited for s in found.spans())
        found.dated = any(reader._by_date(select) for select in root.find_all(exp.Select))
        found.missed = reader.unnamed(found.spans())
        found.more = bool(reader._capped - {(s.table, s.column) for s in found.spans()})
    except Exception:  # noqa: BLE001 - said to the person as not readable, never as all dates
        return Found(limited=True, unread=reader.why or "statement"), None
    if not widen or not all(span.separable for span in found.spans()):
        return found, None
    wide = root.copy()
    for node in list(wide.walk()):
        if node.meta.get(_TAG):
            node.replace(exp.true())
    prefer = frozenset((s.table, s.column) for s in found.spans())
    handed = frozenset((s.table, s.column) for s in found.spans() if s.handed)
    try:
        again = _Reader(wide, tables, run, read, declared, prefer, handed, memo)
        return found, Found(outputs=again.evaluate(wide))
    except Exception:  # noqa: BLE001 - the plain comparison with the rows still holds
        return found, None


# ------------------------------------------------------------------ words
def spoken(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def said(first: Key, last: Key) -> str:
    """``July 2025 to December 2026`` for months, days for everything else."""
    start, end = first[0], last[1]
    if first[0] == first[1] or last[0] == last[1]:
        return spoken(start) if start == end else f"{spoken(start)} to {spoken(end)}"
    if start.month == 1 and end.month == 12 and (first[1] - first[0]).days > 300:
        return str(start.year) if start.year == end.year else f"{start.year} to {end.year}"
    if (start.year, start.month) == (end.year, end.month):
        return f"{start:%B %Y}"
    return f"{start:%B %Y} to {end:%B %Y}"


def range_of(days: Counter[Key]) -> str:
    if not days:
        return ""
    return said(min(days), max(days, key=lambda k: (k[1], k[0])))
