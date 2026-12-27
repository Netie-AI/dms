"""DuckDB SQL written again for the database that holds the rows, with the same meaning.

The model writes DuckDB SQL. A statement over one connected database is run by that
database. A library translation of it *runs* and can mean something else:
``date_diff('hour', a, b)`` became ``DATEDIFF(b, a)``, which is days, and ``a - b`` on
two MySQL dates subtracts their digits. SQL Server's ``AVG`` of whole numbers is a whole
number. So nothing here is translated by a library.

``translate`` walks the statement and writes each node itself. It is an allowlist: a
function, an operator, a cast or a clause this module does not name raises ``NotSame``,
and so does a known one over types it is not named for. The caller then fetches the
columns and lets DuckDB compute, which is the meaning by definition. The types come from
the catalog, because ``a - b`` is a number, a count of days or a duration by type alone.

What each form is written as was settled by running it in both engines on the same rows
(``tests/test_same_meaning_live.py``), not by reading manuals. The differences that
matter, beyond dates:

* MySQL compares text without case, accents or trailing blanks. Text is compared,
  grouped, sorted and counted under a binary no-pad collation. The plain comparison is
  kept beside it when it can use an index.
* ``x / y`` in MySQL keeps four digits, so it is done in double, as DuckDB does.
* A zero divisor gives infinity in DuckDB and NULL in MySQL. Neither is a figure:
  the statement is stopped (``DIVIDES_BY_ZERO``) and the model is told to say what it
  means with ``NULLIF``.
* NULLs sort last in DuckDB, first in MySQL. ``ROUND`` of a double ties away from zero
  in DuckDB, to even in the servers.

Nothing here reads the question, a table name or a column name.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlglot import exp

MYSQL = "mysql"
POSTGRES = "postgres"
TSQL = "tsql"
DIALECTS = frozenset({MYSQL, POSTGRES, TSQL})

INT, DEC, DBL, REAL, BOOL = "int", "decimal", "double", "real", "bool"
TEXT, DATE, TS, TSTZ, UUID_T = "text", "date", "timestamp", "timestamptz", "uuid"
SPAN, NULL, OTHER = "interval", "null", "other"
_EXACT = frozenset({INT, DEC})
_NUMBER = frozenset({INT, DEC, DBL, REAL})
_MOMENT = frozenset({DATE, TS, TSTZ})

_MYSQL_TYPES: Mapping[str, str] = {
    **dict.fromkeys(("tinyint", "smallint", "mediumint", "int", "integer", "bigint", "year"), INT),
    **dict.fromkeys(("decimal", "numeric"), DEC),
    "double": DBL,
    "float": REAL,
    "date": DATE,
    **dict.fromkeys(("datetime", "timestamp"), TS),
    **dict.fromkeys(
        ("char", "varchar", "tinytext", "text", "mediumtext", "longtext", "enum", "set"), TEXT
    ),
}
_PG_TYPES: Mapping[str, str] = {
    **dict.fromkeys(("smallint", "integer", "bigint"), INT),
    "numeric": DEC,
    "double precision": DBL,
    "real": REAL,
    "boolean": BOOL,
    "date": DATE,
    "timestamp without time zone": TS,
    "timestamp with time zone": TSTZ,
    "uuid": UUID_T,
    **dict.fromkeys(
        ("text", "character varying", "character", "name", "user-defined", '"char"'), TEXT
    ),
}
#: Read as text through a cast: a blank-padded ``character`` loses its padding, which is
#: not data, and an enum label is its text.
_PG_CAST_TO_TEXT = frozenset({"character", "name", "user-defined", '"char"'})

_TSQL_TYPES: Mapping[str, str] = {
    **dict.fromkeys(("tinyint", "smallint", "int", "bigint"), INT),
    **dict.fromkeys(("decimal", "numeric", "money", "smallmoney"), DEC),
    "float": DBL,
    "real": REAL,
    "bit": BOOL,
    "date": DATE,
    **dict.fromkeys(("datetime", "datetime2", "smalldatetime"), TS),
    **dict.fromkeys(
        ("char", "varchar", "nchar", "nvarchar", "text", "ntext", "uniqueidentifier"), TEXT
    ),
}
#: Read through a cast: ``char`` is blank-padded, ``money`` rounds its own products.
_TSQL_WRAPS: Mapping[str, str] = {
    "char": "RTRIM({})",
    "nchar": "RTRIM({})",
    "text": "CAST({} AS nvarchar(max))",
    "ntext": "CAST({} AS nvarchar(max))",
    "uniqueidentifier": "CAST({} AS nvarchar(36))",
    "money": "CAST({} AS decimal(19, 4))",
    "smallmoney": "CAST({} AS decimal(10, 4))",
}

#: The DuckDB column type of each kind, for the dry run and for a column with no value.
DUCK_TYPES: Mapping[str, str] = {
    INT: "BIGINT",
    DEC: "DECIMAL(38,6)",
    DBL: "DOUBLE",
    REAL: "DOUBLE",
    BOOL: "BOOLEAN",
    DATE: "DATE",
    TS: "TIMESTAMP",
    TSTZ: "TIMESTAMPTZ",
}

_UNITS: Mapping[str, str] = {
    name: unit
    for unit, names in {
        "millennium": ("millennium", "millennia", "mil", "mils", "millenniums"),
        "century": ("century", "centuries", "cent", "c"),
        "decade": ("decade", "decades", "dec", "decs"),
        "year": ("year", "years", "yr", "yrs", "y"),
        "quarter": ("quarter", "quarters"),
        "month": ("month", "months", "mon", "mons"),
        "week": ("week", "weeks", "w", "weekofyear"),
        "day": ("day", "days", "d", "dayofmonth"),
        "hour": ("hour", "hours", "hr", "hrs", "h"),
        "minute": ("minute", "minutes", "min", "mins", "m"),
        "second": ("second", "seconds", "sec", "secs", "s"),
        "millisecond": ("millisecond", "milliseconds", "ms", "msec", "msecs"),
        "microsecond": ("microsecond", "microseconds", "us", "usec", "usecs"),
        "dow": ("dow", "dayofweek", "weekday"),
        "isodow": ("isodow",),
        "doy": ("doy", "dayofyear"),
        "isoyear": ("isoyear",),
        "yearweek": ("yearweek",),
        "epoch": ("epoch",),
    }.items()
    for name in names
}
_CLOCK = ("hour", "minute", "second", "millisecond", "microsecond")
_PER_DAY = {
    "hour": 24,
    "minute": 1440,
    "second": 86_400,
    "millisecond": 86_400_000,
    "microsecond": 86_400_000_000,
}
_MICROS = {
    "week": 604_800_000_000,
    "day": 86_400_000_000,
    "hour": 3_600_000_000,
    "minute": 60_000_000,
    "second": 1_000_000,
}
_YEARS = {"year": 1, "decade": 10, "century": 100, "millennium": 1000}
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
#: The blanks DuckDB's one-argument TRIM removes (Unicode class Zs).
_BLANKS = " \u00a0\u1680" + "".join(chr(c) for c in range(0x2000, 0x200B)) + "\u202f\u205f\u3000"

_ISO = re.compile(r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?)?")

DIVIDES_BY_ZERO = (
    "A row or a group divides by zero, which is no figure. "
    "Write x / NULLIF(y, 0) so that it counts as no value."
)


class NotSame(Exception):  # noqa: N818 - a verdict, not a fault
    """No translation is proven for this statement. ``why`` names the form."""

    def __init__(self, why: str) -> None:
        self.why = why
        super().__init__(why)


@dataclass(frozen=True)
class Server:
    """What a source said about itself. The defaults are the cautious ones."""

    dialect: str
    #: MySQL and MariaDB: a collation that compares bytes and does not pad. None on a
    #: server too old to have one, or CTEs and window functions.
    binary_collation: str | None = None
    #: PostgreSQL: ``lower('É')`` is ``é``. Not so in a database with the C locale.
    folds_case: bool = False
    utf8: bool = True
    #: SQL Server: 2017 or later, or Azure SQL.
    recent: bool = True


def mysql_server(version: str) -> Server:
    text = str(version or "")
    if "mariadb" in text.lower():
        found = re.search(r"(\d+)\.(\d+)\.(\d+)-mariadb", text.lower())
        new = bool(found) and tuple(int(g) for g in found.groups()) >= (10, 2, 2)  # type: ignore[union-attr]
        return Server(MYSQL, "utf8mb4_nopad_bin" if new else None, folds_case=True)
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", text)
    new = bool(found) and tuple(int(g) for g in found.groups()) >= (8, 0, 17)  # type: ignore[union-attr]
    return Server(MYSQL, "utf8mb4_0900_bin" if new else None, folds_case=True)


def sqlserver_server(major: Any, edition: Any) -> Server:
    """``edition`` 5 and 8 are Azure SQL, which reports version 12 and is always new."""
    try:
        recent = int(major) >= 14 or int(edition) in {5, 8}
    except (TypeError, ValueError):
        recent = False
    return Server(TSQL, folds_case=True, recent=recent)


def kind_of(dialect: str, raw_type: str) -> str:
    """The kind of a catalog column type. ``other`` may be shown and counted, no more."""
    low = str(raw_type or "").strip().lower()
    if dialect == POSTGRES:
        return _PG_TYPES.get(low, OTHER)
    if dialect == TSQL:
        return _TSQL_TYPES.get(low, OTHER)
    return _MYSQL_TYPES.get(low.split("(", 1)[0].split(" ", 1)[0], OTHER)


@dataclass(frozen=True)
class Out:
    """One column of a translated statement."""

    name: str | None
    kind: str


@dataclass(frozen=True)
class Translated:
    sql: str
    columns: tuple[Out, ...]


@dataclass(frozen=True)
class _X:
    """An expression as the source will read it."""

    sql: str
    t: str
    #: Digits after the point, and in all, when known.
    scale: int | None = None
    prec: int | None = None
    #: A column as stored: its collation, or "" when that is not known.
    stored: str | None = None
    #: LOWER or UPPER was applied: only a comparison with plain letters is the same.
    folded: bool = False
    #: Already under the binary collation.
    keyed: bool = False
    lit: Any = None
    #: A duration: ("gap", later, earlier) or ("step", count, unit).
    span: tuple[str, _X, _X] | tuple[str, str, str] | None = None
    #: True or false as a condition. SQL Server has no such value.
    cond: bool = False


@dataclass(frozen=True)
class _Col:
    name: str | None
    sql_name: str
    t: str
    scale: int | None = None
    stored: str | None = None
    folded: bool = False
    keyed: bool = False
    wrap: str = "{}"
    prec: int | None = None


@dataclass
class _Source:
    alias: str
    cols: list[_Col]
    hidden: set[str] = field(default_factory=set)


@dataclass
class _Rel:
    sql: str
    cols: list[_Col]


@dataclass
class _Scope:
    sources: list[_Source]
    parent: _Scope | None
    #: Select aliases, for the places DuckDB lets one be used by name.
    outputs: dict[str, exp.Expression] = field(default_factory=dict)
    opening: set[str] = field(default_factory=set)


#: ``(the table's place in the source, its columns)`` for a table node, or None.
Lookup = Callable[[exp.Table], "tuple[str, Sequence[Mapping[str, Any]]] | None"]


def translate(tree: exp.Expression, lookup: Lookup, server: Server) -> Translated:
    """``tree`` (read as DuckDB) for ``server``, or ``NotSame``."""
    if server.dialect not in DIALECTS:
        raise NotSame(f"dialect {server.dialect}")
    kinds: dict[str, type[_Writer]] = {MYSQL: _MySQL, POSTGRES: _Postgres, TSQL: _TSQL}
    writer = kinds[server.dialect](lookup, server)
    try:
        rel = writer.query(tree, {}, None)
    except RecursionError:
        raise NotSame("nesting") from None
    return Translated(rel.sql, tuple(Out(c.name, c.t) for c in rel.cols))


def _named(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return f"{node.name.lower()}()"
    return node.sql_name().lower() + "()" if isinstance(node, exp.Func) else node.key


def _only(node: exp.Expression, *known: str) -> None:
    """Refuse a node that carries a part this module does not read."""
    for key, value in node.args.items():
        if key not in known and value not in (None, False, []):
            raise NotSame(f"{_named(node)} with {key}")


def _bare(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _whole(node: Any) -> int | None:
    sign = 1
    node = _bare(node) if isinstance(node, exp.Expression) else node
    if isinstance(node, exp.Neg):
        sign, node = -1, _bare(node.this)
    if isinstance(node, exp.Literal) and str(node.this).isdigit():
        return sign * int(node.this)
    return None


def _has_aggregate(node: exp.Expression) -> bool:
    if isinstance(node, (exp.Subquery, exp.Select, exp.Window)):
        return isinstance(node, exp.Window) and any(
            _has_aggregate(part)
            for part in node.walk()
            if part is not node and part is not node.this and isinstance(part.parent, exp.Window)
        )
    if isinstance(node, exp.AggFunc):
        return True
    return any(_has_aggregate(child) for child in node.iter_expressions())


def _constant(node: exp.Expression) -> bool:
    """The same for every row: it sorts nothing and parts nothing."""
    return node.find(exp.Column, exp.Query, exp.Window, exp.AggFunc) is None


def _plain_letters(text: str) -> bool:
    """Letters every engine folds the same way: ASCII, Latin-1, Latin A, Greek, Cyrillic."""
    return all(
        ord(c) < 128
        or c.lower() == c.upper()
        or (c not in "ßŸſİıŉ" and 0xC0 <= ord(c) < 0x180)
        or 0x391 <= ord(c) <= 0x3CE
        or 0x400 <= ord(c) <= 0x45F
        for c in text
    )


class _Writer:
    """The parts that do not depend on the server. A subclass writes the rest."""

    dialect = ""

    def __init__(self, lookup: Lookup, server: Server) -> None:
        self.lookup = lookup
        self.server = server
        self._made = 0
        self._depth = 0

    # ------------------------------------------------------------ what a server writes
    def ident(self, name: str) -> str:
        raise NotImplementedError

    def text(self, value: str) -> str:
        raise NotImplementedError

    def key(self, x: _X, *, force: bool = False) -> _X:
        """Text whose equality is the equality of its bytes."""
        raise NotImplementedError

    def order_key(self, x: _X) -> _X:
        """Text whose order is the order of its bytes."""
        raise NotImplementedError

    #: The key carries a mark that is not part of the value (see ``unmarked``).
    marks: bool = False
    now = _X("CURRENT_TIMESTAMP", TSTZ)
    today = _X("CURRENT_DATE", DATE)
    count_name = "COUNT"

    def joinable(self, x: _X) -> _X:
        """Text that may stand beside another column's text in one function."""
        return self.key(x)

    def unmarked(self, sql: str) -> str:
        return sql

    def valued(self, x: _X) -> _X:
        """A condition as a value."""
        return x

    def as_test(self, x: _X) -> str:
        """A true-or-false value as a condition."""
        return x.sql

    def total(self, x: _X) -> str:
        return x.sql

    def multiply(self, a: _X, b: _X) -> str:
        return f"({a.sql} * {b.sql})"

    def plus(self, a: _X, b: _X, op: str) -> str:
        return f"({a.sql} {op} {b.sql})"

    def like(self, x: _X, pattern: str) -> str:
        return f"({self.key(x, force=True).sql} LIKE {self.text(pattern)})"

    def fold(self, x: _X, name: str) -> str:
        return f"{name}({x.sql})"

    def length(self, x: _X) -> str:
        return f"CHAR_LENGTH({x.sql})"

    def cut(self, x: _X, name: str, *bounds: int) -> str:
        return f"{name}({', '.join([x.sql, *map(str, bounds)])})"

    def replaced(self, x: _X, old: str, new: str) -> str:
        return f"REPLACE({self.key(x, force=True).sql}, {old}, {new})"

    def spread(self, name: str) -> str:
        return name

    def last_day(self, x: _X) -> str:
        raise NotImplementedError

    def truth(self, x: _X, wanted: bool) -> str:
        """``x IS TRUE``."""
        return f"({x.sql} IS {'TRUE' if wanted else 'FALSE'})"

    def boolean(self, value: bool) -> _X:
        return _X("TRUE" if value else "FALSE", BOOL)

    def limited(self, count: int | None, offset: int | None, *, sorted_: bool) -> str:
        out = f" LIMIT {count}" if count is not None else ""
        return out + (f" OFFSET {offset}" if offset is not None else "")

    #: A sort in an inner query that is not cut has no effect, and SQL Server refuses it.
    sorts_inside = True
    #: A ranking needs a sort in its window.
    ranks_need_order = False

    def double(self, x: _X) -> str:
        raise NotImplementedError

    def to_int(self, x: _X) -> str:
        raise NotImplementedError

    def to_decimal(self, x: str, scale: int) -> str:
        raise NotImplementedError

    def to_text(self, x: _X) -> str:
        raise NotImplementedError

    def to_ts(self, x: _X) -> str:
        raise NotImplementedError

    def to_date(self, x: _X) -> str:
        raise NotImplementedError

    def days(self, later: _X, earlier: _X) -> str:
        """Midnights between two moments."""
        raise NotImplementedError

    def part(self, unit: str, x: _X) -> str:
        raise NotImplementedError

    def trunc(self, unit: str, x: _X) -> _X:
        raise NotImplementedError

    def micros(self, later: _X, earlier: _X) -> str:
        raise NotImplementedError

    def seconds(self, later: _X, earlier: _X) -> str:
        raise NotImplementedError

    def step(self, x: str, count: str, unit: str, sign: str) -> str:
        raise NotImplementedError

    def stamp(self, x: _X, code: str) -> str | None:
        """One strftime code, or None when it has no equal."""
        raise NotImplementedError

    def concat(self, parts: Sequence[str]) -> str:
        raise NotImplementedError

    def divide(self, x: _X, y: _X, *, safe: bool) -> str:
        raise NotImplementedError

    def int_divide(self, x: _X, y: _X) -> str:
        raise NotImplementedError

    def modulo(self, x: _X, y: _X) -> str:
        raise NotImplementedError

    def ordered(self, x: str, desc: bool, nulls_first: bool) -> str:
        raise NotImplementedError

    def not_distinct(self, a: str, b: str) -> str:
        raise NotImplementedError

    def trim(self, x: _X, position: str) -> str:
        raise NotImplementedError

    def find(self, needle: str, x: _X) -> str:
        raise NotImplementedError

    def extreme(self, name: str, items: Sequence[str]) -> str:
        raise NotImplementedError

    def column_of(self, raw: Mapping[str, Any]) -> _Col:
        raise NotImplementedError

    #: Joins and set operations only some servers have.
    joins: frozenset[str] = frozenset({"", "LEFT", "RIGHT"})
    set_ops: tuple[type[exp.Expression], ...] = (exp.Union,)

    # ------------------------------------------------------------ queries
    def query(
        self,
        node: exp.Expression,
        ctes: Mapping[str, _Rel],
        parent: _Scope | None,
        *,
        texts: str = "",
    ) -> _Rel:
        """``texts``: how text comes out. ``key`` to be compared, ``beside`` to share a
        column with other text, "" as it is."""
        with_ = node.args.get("with") or node.args.get("with_")
        head = ""
        if isinstance(with_, exp.With):
            self.need_new("WITH")
            if self._depth and self.dialect == TSQL:
                raise NotSame("WITH inside a query on this server")
            _only(with_, "expressions")
            known = dict(ctes)
            parts = []
            for cte in with_.expressions:
                _only(cte, "this", "alias")
                alias = cte.args.get("alias")
                if not isinstance(alias, exp.TableAlias) or alias.args.get("columns"):
                    raise NotSame("a CTE with a column list")
                body = self.query(cte.this, known, None)
                name = str(alias.name)
                known[name.casefold()] = _Rel(self.ident(name), body.cols)
                parts.append(f"{self.ident(name)} AS ({body.sql})")
            head, ctes = "WITH " + ", ".join(parts) + " ", known
        self._depth += 1
        try:
            rel = self._body(node, ctes, parent, texts=texts)
        finally:
            self._depth -= 1
        return _Rel(head + rel.sql, rel.cols)

    def _body(
        self, node: exp.Expression, ctes: Mapping[str, _Rel], parent: _Scope | None, *, texts: str
    ) -> _Rel:
        if isinstance(node, exp.Subquery):
            _only(node, "this", "with", "with_", "order", "limit", "offset")
            if any(node.args.get(k) for k in ("order", "limit", "offset")):
                raise NotSame("a clause on a bracketed query")
            self._depth -= 1
            try:
                return self.query(node.this, ctes, parent, texts=texts)
            finally:
                self._depth += 1
        if isinstance(node, exp.Select):
            return self.select(node, ctes, parent, texts=texts)
        if isinstance(node, exp.SetOperation):
            return self.set_operation(node, ctes, parent, texts=texts)
        raise NotSame(node.key)

    def need_new(self, what: str) -> None:
        """Refuse on a server too old for ``what``."""

    def set_operation(
        self, node: exp.SetOperation, ctes: Mapping[str, _Rel], parent: _Scope | None, *, texts: str
    ) -> _Rel:
        _only(node, "this", "expression", "distinct", "with", "with_", "order", "limit", "offset")
        if not isinstance(node, self.set_ops):
            raise NotSame(node.key)
        distinct = bool(node.args.get("distinct"))
        if not isinstance(node, exp.Union) and not distinct:
            raise NotSame(f"{node.key} all")
        within = "key" if distinct or texts == "key" else "beside"
        left = self.query(self._unbracket(node.this), ctes, parent, texts=within)
        right = self.query(self._unbracket(node.expression), ctes, parent, texts=within)
        if len(left.cols) != len(right.cols):
            raise NotSame("a union of different widths")
        cols: list[_Col] = []
        for a, b in zip(left.cols, right.cols, strict=True):
            t = self._common([a.t, b.t])
            if t in {OTHER, SPAN} or (t in _MOMENT and NULL not in (a.t, b.t) and a.t != b.t):
                raise NotSame("a union of different types")
            if distinct and t == REAL:
                raise NotSame("distinct single-precision numbers")
            scale = None if a.scale is None or b.scale is None else max(a.scale, b.scale)
            folded = a.folded or b.folded
            keyed = t in {TEXT, DBL} and all(c.keyed or c.t == NULL for c in (a, b))
            cols.append(_Col(a.name, a.sql_name, t, scale, folded=folded, keyed=keyed))
            if distinct and cols[-1].folded:
                raise NotSame("lower() or upper() as a value")
        word = {exp.Union: "UNION", exp.Except: "EXCEPT", exp.Intersect: "INTERSECT"}[type(node)]
        if not distinct:
            word += " ALL"
        sides = []
        for i, (rel, child) in enumerate(((left, node.this), (right, node.expression))):
            child = self._unbracket(child)
            plain = isinstance(child, exp.Select) or (i == 0 and type(child) is type(node))
            if not plain or any(
                child.args.get(k) for k in ("order", "limit", "offset", "with", "with_", "qualify")
            ):
                sides.append(f"SELECT * FROM ({rel.sql}) AS {self.ident(self.fresh())}")
            else:
                sides.append(rel.sql)
        rel = _Rel(f"{sides[0]} {word} {sides[1]}", cols)
        strip = self.marks and within == "key" and texts != "key"
        if strip or any(node.args.get(k) for k in ("order", "limit", "offset")):
            terms = self._outer_terms(node, rel.cols, {})
            rel = self._wrapped(rel, terms, node, condition="", strip=strip)
        return rel

    @staticmethod
    def _unbracket(node: exp.Expression) -> exp.Expression:
        while (
            isinstance(node, exp.Subquery)
            and not node.alias
            and not any(node.args.get(k) for k in ("order", "limit", "offset", "with", "with_"))
        ):
            node = node.this
        return node

    def fresh(self) -> str:
        self._made += 1
        return f"_q{self._made}"

    def _source(self, node: exp.Expression, ctes: Mapping[str, _Rel]) -> tuple[str, _Source]:
        if isinstance(node, exp.Table):
            _only(node, "this", "db", "alias")
            alias_node = node.args.get("alias")
            if isinstance(alias_node, exp.TableAlias) and alias_node.args.get("columns"):
                raise NotSame("a table alias with a column list")
            alias = node.alias or node.name
            if not node.db and node.name.casefold() in ctes:
                rel = ctes[node.name.casefold()]
                return f"{rel.sql} AS {self.ident(alias)}", _Source(alias, rel.cols)
            found = self.lookup(node)
            if found is None:
                raise NotSame("a table that is not in this source")
            place, columns = found
            return (
                f"{place} AS {self.ident(alias)}",
                _Source(alias, [self.column_of(c) for c in columns]),
            )
        if isinstance(node, exp.Subquery):
            _only(node, "this", "alias")
            alias_node = node.args.get("alias")
            if isinstance(alias_node, exp.TableAlias) and alias_node.args.get("columns"):
                raise NotSame("a table alias with a column list")
            rel = self.query(node.this, ctes, None)
            alias = node.alias or self.fresh()
            return f"({rel.sql}) AS {self.ident(alias)}", _Source(alias, rel.cols)
        raise NotSame(f"FROM {_named(node)}")

    def _from(self, node: exp.Select, ctes: Mapping[str, _Rel], scope: _Scope) -> str:
        start = node.args.get("from") or node.args.get("from_")
        if not isinstance(start, exp.From):
            if node.args.get("joins"):
                raise NotSame("a join without FROM")
            return ""
        _only(start, "this")
        text, source = self._source(start.this, ctes)
        scope.sources.append(source)
        out = [text]
        for join in node.args.get("joins") or []:
            _only(join, "this", "side", "kind", "on", "using")
            side = str(join.args.get("side") or "").upper()
            kind = str(join.args.get("kind") or "").upper()
            if side not in self.joins or kind not in {"", "INNER", "OUTER", "CROSS"}:
                raise NotSame(f"{side or kind} join".strip().lower())
            text, source = self._source(join.this, ctes)
            on = join.args.get("on")
            using = join.args.get("using") or []
            earlier = list(scope.sources)
            scope.sources.append(source)
            if using:
                if side not in {"", "LEFT"}:
                    raise NotSame("USING on this join")
                tests = []
                for name in using:
                    low = str(name.name).casefold()
                    mine = self._find(_Scope(earlier, None), low)
                    theirs = self._find(_Scope([source], None), low)
                    if mine is None or theirs is None:
                        raise NotSame("USING a column that is not on both sides")
                    tests.append(self.equal(mine, theirs))
                    source.hidden.add(low)
                out.append(f"{side + ' ' if side else ''}JOIN {text} ON {' AND '.join(tests)}")
            elif on is not None:
                out.append(
                    f"{side + ' ' if side else ''}JOIN {text} ON {self.test(on, scope, ctes)}"
                )
            elif side:
                raise NotSame("an outer join without a condition")
            else:
                out.append(f"CROSS JOIN {text}")
        return " FROM " + " ".join(out)

    def _items(self, node: exp.Select, scope: _Scope) -> list[tuple[str | None, exp.Expression]]:
        items: list[tuple[str | None, exp.Expression]] = []
        for item in node.expressions:
            star = item if isinstance(item, exp.Star) else None
            table = ""
            if isinstance(item, exp.Column) and isinstance(item.this, exp.Star):
                star, table = item.this, item.table.casefold()
            if star is None:
                if isinstance(item, exp.Alias):
                    items.append((str(item.alias), item.this))
                elif isinstance(item, exp.Column):
                    items.append((str(item.name), item))
                else:
                    items.append((None, item))
                continue
            _only(star)
            for source in scope.sources:
                if table and source.alias.casefold() != table:
                    continue
                for col in source.cols:
                    if col.name is None:
                        raise NotSame("* over a column with no name")
                    if col.name.casefold() in source.hidden and not table:
                        continue
                    items.append((col.name, exp.column(col.name, table=source.alias, quoted=True)))
        if not items:
            raise NotSame("an empty select list")
        return items

    def select(
        self, node: exp.Select, ctes: Mapping[str, _Rel], parent: _Scope | None, *, texts: str
    ) -> _Rel:
        _only(
            node,
            *("expressions", "from", "from_", "joins", "where", "group", "having", "qualify"),
            *("order", "limit", "offset", "distinct", "with", "with_"),
        )
        distinct = node.args.get("distinct")
        if isinstance(distinct, exp.Distinct):
            _only(distinct)
        scope = _Scope([], parent)
        text = self._from(node, ctes, scope)
        items = self._items(node, scope)
        for item in node.expressions:
            if isinstance(item, exp.Alias):
                scope.outputs.setdefault(str(item.alias).casefold(), item.this)

        where = node.args.get("where")
        if isinstance(where, exp.Where):
            text += f" WHERE {self.test(where.this, scope, ctes)}"
        text += self._group(node, items, scope, ctes)
        having = node.args.get("having")
        if isinstance(having, exp.Having):
            text += f" HAVING {self.test(having.this, scope, ctes, clause='HAVING')}"

        shown = [self.value(item, scope, ctes) for _name, item in items]
        cols: list[_Col] = []
        listed: list[str] = []
        taken: set[str] = set()
        for i, ((name, _item), x) in enumerate(zip(items, shown, strict=True)):
            if x.t == SPAN:
                raise NotSame("a duration as a value")
            if x.folded:
                raise NotSame("lower() or upper() as a value")
            if x.t in {TEXT, DBL} and (distinct or texts == "key"):
                x = self.key(x, force=True)
            elif x.t == TEXT and texts == "beside":
                x = self.joinable(x)
            if distinct and x.t in {REAL, OTHER}:
                raise NotSame("distinct values of this type")
            sql_name = name or ""
            if (
                not sql_name
                or sql_name != sql_name.strip()
                or len(sql_name.encode()) > 60
                or sql_name.casefold() in taken
                or sql_name.startswith("_")
            ):
                sql_name = f"_c{i}"
            taken.add(sql_name.casefold())
            cols.append(_Col(name, sql_name, x.t, x.scale, None, x.folded, x.keyed, prec=x.prec))
            shown_as = self.ident(sql_name)
            listed.append(shown_as if x.sql == shown_as else f"{x.sql} AS {shown_as}")

        qualify = node.args.get("qualify")
        order = node.args.get("order")
        strip = self.marks and bool(distinct) and texts != "key"
        limited = node.args.get("limit") is not None
        if not limited and self._depth > 1 and not self.sorts_inside:
            order = None
        outside = (
            isinstance(qualify, exp.Qualify)
            or strip
            or (
                isinstance(order, exp.Order)
                and (
                    bool(distinct)
                    or any(
                        self._order_item(term.this, items, scope).find(
                            exp.Window, exp.Subquery, exp.Exists
                        )
                        for term in order.expressions
                        if isinstance(term, exp.Ordered) and not self._is_all(term.this)
                    )
                )
            )
        )
        word = "SELECT DISTINCT " if distinct else "SELECT "
        if not outside:
            text = word + ", ".join(listed) + text
            terms: list[str] = []
            sorted_by: set[str] = set()  # SQL Server refuses the same term twice
            if isinstance(order, exp.Order):
                _only(order, "expressions")
                for term in order.expressions:
                    x, desc, first = self._term(term, items, scope, ctes)
                    if x.sql not in sorted_by and not _constant(
                        self._order_item(term.this, items, scope)
                    ):
                        sorted_by.add(x.sql)
                        terms.append(self.ordered(self.order_key(x).sql, desc, first))
                if terms:
                    text += " ORDER BY " + ", ".join(terms)
            return _Rel(text + self._limit(node, sorted_=bool(terms)), cols)

        # The statement is sorted or cut by something the servers do not take in that
        # place, so it becomes the inner query and the sorting is done around it.
        hidden: list[str] = []
        condition = ""
        if isinstance(qualify, exp.Qualify):
            if distinct:
                raise NotSame("DISTINCT with QUALIFY")
            keep = self.valued(_X(self.test(qualify.this, scope, ctes), BOOL, cond=True))
            hidden.append(f"{keep.sql} AS {self.ident('_keep')}")
            condition = self.as_test(_X(self.ident("_keep"), BOOL))
        terms_out: list[tuple[_X, bool, bool]] = []
        sorted_by = set()
        if isinstance(order, exp.Order):
            _only(order, "expressions")
            for n, term in enumerate(order.expressions):
                x, desc, first = self._term(term, items, scope, ctes)
                if _constant(self._order_item(term.this, items, scope)) or x.sql in sorted_by:
                    continue
                sorted_by.add(x.sql)
                same = [i for i, s in enumerate(shown) if s.sql == x.sql]
                if same:
                    name = cols[same[0]].sql_name
                    keyed_col = cols[same[0]].keyed
                elif distinct:
                    raise NotSame("DISTINCT sorted by something not selected")
                else:
                    name, keyed_col = f"_o{n}", x.keyed
                    hidden.append(f"{x.sql} AS {self.ident(name)}")
                terms_out.append(
                    (replace(x, sql=self.ident(name), stored=None, keyed=keyed_col), desc, first)
                )
        inner = _Rel(word + ", ".join([*listed, *hidden]) + text, cols)
        return self._wrapped(inner, terms_out, node, condition=condition, strip=strip)

    def _wrapped(
        self,
        inner: _Rel,
        terms: Sequence[tuple[_X, bool, bool]],
        node: exp.Expression,
        *,
        condition: str,
        strip: bool = False,
    ) -> _Rel:
        names = []
        cols = []
        for col in inner.cols:
            name = self.ident(col.sql_name)
            if strip and col.keyed:
                names.append(f"{self.unmarked(name)} AS {name}")
                cols.append(replace(col, keyed=False))
            else:
                names.append(name)
                cols.append(col)
        alias = self.ident(self.fresh())
        text = f"SELECT {', '.join(names)} FROM ({inner.sql}) AS {alias}"
        if condition:
            text += f" WHERE {condition}"
        if terms:
            # By the inner column: the bare name would be the output, which lost its mark.
            text += " ORDER BY " + ", ".join(
                self.ordered(self.order_key(replace(x, sql=f"{alias}.{x.sql}")).sql, desc, first)
                for x, desc, first in terms
            )
        return _Rel(text + self._limit(node, sorted_=bool(terms)), cols)

    def _outer_terms(
        self, node: exp.Expression, cols: Sequence[_Col], ctes: Mapping[str, _Rel]
    ) -> list[tuple[_X, bool, bool]]:
        """ORDER BY of a set operation: a position or an output name."""
        order = node.args.get("order")
        out: list[tuple[_X, bool, bool]] = []
        if not isinstance(order, exp.Order):
            return out
        _only(order, "expressions")
        for term in order.expressions:
            _only(term, "this", "desc", "nulls_first")
            what = _bare(term.this)
            place = _whole(what)
            col: _Col | None = None
            if place is not None and 1 <= place <= len(cols):
                col = cols[place - 1]
            elif isinstance(what, exp.Column) and not what.table:
                named = [c for c in cols if (c.name or "").casefold() == what.name.casefold()]
                col = named[0] if len(named) == 1 else None
            if col is None:
                raise NotSame("a union sorted by an expression")
            x = _X(self.ident(col.sql_name), col.t, col.scale, keyed=col.keyed)
            out.append((x, bool(term.args.get("desc")), bool(term.args.get("nulls_first"))))
        return out

    def _limit(self, node: exp.Expression, *, sorted_: bool) -> str:
        limit, offset = node.args.get("limit"), node.args.get("offset")
        if limit is None and offset is None:
            return ""
        if not isinstance(limit, exp.Limit):
            raise NotSame("this LIMIT")
        _only(limit, "expression")
        count = _whole(limit.expression)
        skip = None
        if offset is not None:
            _only(offset, "expression")
            skip = _whole(offset.expression)
            if skip is None or skip < 0:
                raise NotSame("this OFFSET")
        if count is None or count < 0:
            raise NotSame("this LIMIT")
        return self.limited(count, skip, sorted_=sorted_)

    @staticmethod
    def _is_all(node: exp.Expression) -> bool:
        return isinstance(node, exp.Var)

    def _group(
        self,
        node: exp.Select,
        items: Sequence[tuple[str | None, exp.Expression]],
        scope: _Scope,
        ctes: Mapping[str, _Rel],
    ) -> str:
        group = node.args.get("group")
        if not isinstance(group, exp.Group):
            return ""
        _only(group, "expressions", "all")
        wanted: list[exp.Expression] = []
        if group.args.get("all"):
            wanted = [item for _name, item in items if not _has_aggregate(item)]
            if not wanted:
                return ""
        for part in group.expressions:
            place = _whole(part)
            if place is not None:
                if not 1 <= place <= len(items):
                    raise NotSame("GROUP BY position")
                wanted.append(items[place - 1][1])
            else:
                self._clear_name(part, scope, "GROUP BY")
                wanted.append(part)
        keys: list[str] = []
        for part in wanted:
            x = self.value(part, scope, ctes)
            if x.t in {OTHER, SPAN, REAL}:
                raise NotSame("GROUP BY a value of this type")
            if x.folded:
                raise NotSame("lower() or upper() as a value")
            if part.find(exp.Column) is None:
                continue
            if x.t == TEXT and (x.stored is not None or self.marks):
                # The value itself too: it is then a key, and any use of it is allowed.
                keys.append(x.sql)
            k = self.key(x).sql
            if k not in keys:
                keys.append(k)
        if not keys:
            raise NotSame("GROUP BY a constant")
        return " GROUP BY " + ", ".join(dict.fromkeys(keys))

    def _clear_name(self, node: exp.Expression, scope: _Scope, clause: str) -> None:
        """Refuse a name that is a column of a table and an alias of something else."""
        for col in node.find_all(exp.Column):
            if col.table:
                continue
            low = col.name.casefold()
            what = scope.outputs.get(low)
            if what is None or self._find(_Scope(scope.sources, None), low) is None:
                continue
            what = _bare(what)
            if not (isinstance(what, exp.Column) and what.name.casefold() == low):
                raise NotSame(f"{clause} a name that is a column and an alias")

    def _order_item(
        self,
        node: exp.Expression,
        items: Sequence[tuple[str | None, exp.Expression]],
        scope: _Scope,
    ) -> exp.Expression:
        what = _bare(node)
        place = _whole(what)
        if place is not None:
            if not 1 <= place <= len(items):
                raise NotSame("ORDER BY position")
            return items[place - 1][1]
        if isinstance(what, exp.Column) and not what.table:
            low = what.name.casefold()
            if low in scope.outputs:
                return scope.outputs[low]
            return what
        return what

    def _term(
        self,
        term: exp.Expression,
        items: Sequence[tuple[str | None, exp.Expression]],
        scope: _Scope,
        ctes: Mapping[str, _Rel],
    ) -> tuple[_X, bool, bool]:
        if not isinstance(term, exp.Ordered):
            raise NotSame("this ORDER BY")
        _only(term, "this", "desc", "nulls_first")
        if self._is_all(term.this):
            raise NotSame("ORDER BY ALL")
        what = self._order_item(term.this, items, scope)
        if what is _bare(term.this) and not isinstance(what, exp.Column):
            self._clear_name(what, scope, "ORDER BY")
        x = self.value(what, scope, ctes)
        if x.t in {OTHER, SPAN}:
            raise NotSame("ORDER BY a value of this type")
        if x.folded:
            raise NotSame("lower() or upper() as a value")
        return x, bool(term.args.get("desc")), bool(term.args.get("nulls_first"))

    # ------------------------------------------------------------ names
    def _find(self, scope: _Scope, low: str, table: str = "") -> _X | None:
        depth = 0
        at: _Scope | None = scope
        while at is not None:
            for source in at.sources:
                if table and source.alias.casefold() != table:
                    continue
                for col in source.cols:
                    if (col.name or "").casefold() != low:
                        continue
                    if low in source.hidden and not table:
                        continue
                    name = self.ident(col.sql_name)
                    alone = depth == 0 and len(at.sources) == 1 and low not in at.outputs
                    if not alone or at.parent is not None:
                        name = f"{self.ident(source.alias)}.{name}"
                    return _X(
                        col.wrap.format(name),
                        col.t,
                        col.scale,
                        col.prec,
                        col.stored,
                        col.folded,
                        col.keyed,
                    )
            at, depth = at.parent, depth + 1
        return None

    def _column(self, node: exp.Column, scope: _Scope, ctes: Mapping[str, _Rel]) -> _X:
        _only(node, "this", "table", "db")
        low = node.name.casefold()
        found = self._find(scope, low, node.table.casefold())
        if found is not None:
            return found
        if not node.table and low in scope.outputs and low not in scope.opening:
            scope.opening.add(low)
            try:
                return self.value(scope.outputs[low], scope, ctes)
            finally:
                scope.opening.discard(low)
        raise NotSame("a name that is no column of these tables")

    # ------------------------------------------------------------ comparisons
    def number(self, x: _X) -> str:
        """A boolean compared with a number is 0 or 1."""
        if x.t != BOOL:
            return x.sql
        test = self.as_test(x)
        return f"CASE WHEN {test} THEN 1 WHEN NOT {test} THEN 0 END"

    def moment(self, text: str, t: str) -> _X:
        """A text literal where a date belongs."""
        if not _ISO.fullmatch(text):
            raise NotSame("a text that is not a plain date")
        try:
            at = datetime.fromisoformat(text)
        except ValueError:
            raise NotSame("a text that is not a plain date") from None
        if at.year < 1000:
            raise NotSame("a date before the year 1000")
        if t == DATE:
            if at.time() != datetime.min.time():
                raise NotSame("a time compared with a date")
            return _X(f"DATE '{at.date().isoformat()}'", DATE, lit=at.date())
        return self.instant(at, t)

    def instant(self, at: datetime, t: str) -> _X:
        return _X(f"TIMESTAMP '{at.isoformat(sep=' ')}'", TS, lit=at)

    def _paired(self, a: _X, b: _X) -> tuple[_X, _X]:
        """Both sides as one type, or refuse. A literal takes the type of the other side."""
        for x, y, turned in ((a, b, False), (b, a, True)):
            if isinstance(x.lit, str) and x.t == TEXT and y.t != TEXT:
                if y.t in _MOMENT:
                    x = self.moment(x.lit, y.t)
                elif y.t == INT and re.fullmatch(r"-?\d{1,18}", x.lit):
                    x = _X(str(int(x.lit)), INT, 0, lit=int(x.lit))
                elif y.t == UUID_T:
                    x = self.uuid(x.lit)
                elif y.t != NULL:
                    raise NotSame("a text compared with another type")
                return (y, x) if turned else (x, y)
        return a, b

    def uuid(self, text: str) -> _X:
        try:
            same = str(UUID(text)) == text
        except ValueError:
            same = False
        if not same:
            raise NotSame("a text that is not a plain uuid")
        return _X(f"CAST('{text}' AS uuid)", UUID_T, lit=text)

    def _comparable(self, a: _X, b: _X, *, order: bool) -> str:
        """The shared family of two sides, or refuse."""
        if NULL in (a.t, b.t):
            return NULL
        if a.t in _NUMBER | {BOOL} and b.t in _NUMBER | {BOOL}:
            if not order and REAL in (a.t, b.t):
                raise NotSame("equality of single-precision numbers")
            return "number"
        if a.t in _MOMENT and b.t in _MOMENT:
            return "moment"
        if a.t == b.t == TEXT:
            for x, y in ((a, b), (b, a)):
                if x.folded and not (
                    not order and isinstance(y.lit, str) and self.folds_like_duckdb(y.lit)
                ):
                    raise NotSame("lower() or upper() compared with a column")
            return TEXT
        if a.t == b.t == UUID_T and not order:
            return UUID_T
        raise NotSame("a comparison of different types")

    def folds_like_duckdb(self, text: str) -> bool:
        if text.isascii() or all(c.lower() == c.upper() for c in text if ord(c) > 127):
            return True
        return self.server.folds_case and _plain_letters(text)

    def equal(self, a: _X, b: _X, op: str = "=") -> str:
        a, b = self._paired(a, b)
        if a.span or b.span:
            return self.compare(a, b, op)
        family = self._comparable(a, b, order=False)
        if family == "number" and BOOL in (a.t, b.t) and a.t != b.t:
            return f"({self.number(a)} {op} {self.number(b)})"
        if family != TEXT:
            return f"({a.sql} {op} {b.sql})"
        exact = f"{self.key(a, force=True).sql} {op} {self.key(b).sql}"
        if op == "=" and self.helps(a, b):
            return f"({a.sql} = {b.sql} AND {exact})"
        return f"({exact})"

    def helps(self, a: _X, b: _X) -> bool:
        """The plain comparison is implied, and an index can answer it."""
        return False

    def compare(self, a: _X, b: _X, op: str) -> str:
        a, b = self._paired(a, b)
        if a.span or b.span:
            return f"({self.span_micros(a)} {op} {self.span_micros(b)})"
        if op in {"=", "<>"}:
            return self.equal(a, b, op)
        family = self._comparable(a, b, order=True)
        if family == "number":
            if BOOL in (a.t, b.t):
                raise NotSame("an order of true and false")
            return f"({a.sql} {op} {b.sql})"
        if family == TEXT:
            left = self.order_key(self.key(a, force=True))
            return f"({left.sql} {op} {self.order_key(b).sql})"
        if family == UUID_T:
            raise NotSame("an order of uuids")
        return f"({a.sql} {op} {b.sql})"

    def span_micros(self, x: _X) -> str:
        if x.span is None:
            raise NotSame("a duration compared with another type")
        if x.span[0] == "gap":
            return self.micros(x.span[1], x.span[2])  # type: ignore[arg-type]
        _kind, count, unit = x.span
        if unit not in _MICROS:
            raise NotSame("a duration in months compared with another")
        return f"({count} * {_MICROS[str(unit)]})"

    def test(
        self,
        node: exp.Expression,
        scope: _Scope,
        ctes: Mapping[str, _Rel],
        *,
        clause: str = "",
    ) -> str:
        """An expression used as a condition."""
        if clause:
            self._clear_name(node, scope, clause)
        x = self.form(node, scope, ctes)
        if x.t in {BOOL, NULL}:
            return x.sql if x.cond else self.as_test(x)
        if x.t in {INT, DEC}:
            return f"({x.sql} <> 0)"
        raise NotSame("a condition of this type")

    # ------------------------------------------------------------ expressions
    def value(self, node: exp.Expression, scope: _Scope, ctes: Mapping[str, _Rel]) -> _X:
        x = self.form(node, scope, ctes)
        return self.valued(x) if x.cond else x

    def form(self, node: exp.Expression, scope: _Scope, ctes: Mapping[str, _Rel]) -> _X:
        for cls in type(node).__mro__:
            made = _FORMS.get(cls)
            if made is not None:
                return made(self, node, scope, ctes)
        raise NotSame(_named(node))

    def values(
        self, nodes: Iterable[exp.Expression], scope: _Scope, ctes: Mapping[str, _Rel]
    ) -> list[_X]:
        return [self.value(n, scope, ctes) for n in nodes]

    @staticmethod
    def _common(kinds: Iterable[str]) -> str:
        seen = {k for k in kinds if k != NULL}
        if not seen:
            return NULL
        if len(seen) == 1:
            return seen.pop()
        if seen <= _NUMBER:
            return next(t for t in (DBL, REAL, DEC) if t in seen)
        if seen <= {DATE, TS}:
            return TS
        raise NotSame("values of different types together")

    def merged(self, items: Sequence[_X]) -> tuple[list[str], _X]:
        """Values that become one column (CASE, COALESCE): their texts, and that column."""
        t = self._common(x.t for x in items)
        if t in {SPAN, OTHER}:
            raise NotSame("values of this type together")
        texts = []
        for x in items:
            if t == TEXT and x.t == TEXT and x.lit is None:
                x = self.joinable(x)
            elif t == TS and x.t == DATE:
                x = _X(self.to_ts(x), TS)
            texts.append(x.sql)
        real = [x for x in items if x.t != NULL]
        scales = [x.scale for x in real]
        scale = None if None in scales or not scales else max(s for s in scales if s is not None)
        return texts, _X("", t, scale, folded=any(x.folded for x in items))

    def literal(self, node: exp.Literal) -> _X:
        raw = str(node.this)
        if node.is_string:
            if "\x00" in raw:
                raise NotSame("a zero byte in a text")
            return _X(self.text(raw), TEXT, lit=raw)
        if re.fullmatch(r"\d+", raw):
            return _X(raw, INT, 0, len(raw), lit=int(raw))
        if re.fullmatch(r"\d*\.\d*", raw) and raw != ".":
            return _X(raw, DEC, len(raw.split(".")[1]), len(raw) - 1, lit=raw)
        if re.fullmatch(r"\d*\.?\d+[eE][+-]?\d+", raw):
            return _X(self.double(_X(raw, DEC)), DBL, lit=raw)
        raise NotSame("this number")

    # -- arithmetic
    def add(self, a: _X, b: _X, op: str) -> _X:
        if a.t in _NUMBER and b.t in _NUMBER:
            t = self._common((a.t, b.t))
            scale = None if a.scale is None or b.scale is None else max(a.scale, b.scale)
            return _X(self.plus(a, b, op), t, scale if t in _EXACT else None)
        if op == "+" and a.t not in _MOMENT and b.t in _MOMENT:
            a, b = b, a
        if a.t == DATE and b.t == INT:
            return _X(self.step(a.sql, b.sql, "day", op), DATE)
        if a.t in _MOMENT and b.span is not None and b.span[0] == "step":
            _k, count, unit = b.span
            base = self.to_ts(a) if a.t == DATE else a.sql
            return _X(self.step(base, str(count), str(unit), op), TS if a.t == DATE else a.t)
        if op == "-" and a.t == b.t == DATE:
            return _X(self.days(a, b), INT, 0)
        if op == "-" and a.t in _MOMENT and b.t in _MOMENT:
            return _X("", SPAN, span=("gap", a, b))
        if NULL in (a.t, b.t) and (a.t in _NUMBER or b.t in _NUMBER):
            return _X("NULL", a.t if b.t == NULL else b.t)
        raise NotSame(f"{op} between these types")

    def times(self, a: _X, b: _X) -> _X:
        if a.t not in _NUMBER or b.t not in _NUMBER:
            raise NotSame("* between these types")
        t = self._common((a.t, b.t))
        scale = None if a.scale is None or b.scale is None else a.scale + b.scale
        prec = None if a.prec is None or b.prec is None else a.prec + b.prec + 1
        return _X(self.multiply(a, b), t, scale if t in _EXACT else None, prec)

    def over_(self, node: exp.Expression, a: _X, b: _X) -> _X:
        if a.t not in _NUMBER or b.t not in _NUMBER:
            raise NotSame("/ between these types")
        divisor = _bare(node.expression)
        safe = (isinstance(b.lit, (int, str)) and float(b.lit) != 0) or (
            isinstance(divisor, exp.Nullif) and _whole(divisor.expression) == 0
        )
        return _X(self.divide(a, b, safe=safe), DBL)

    def round_double(self, x: str, places: int) -> str:
        """Ties go away from zero, as DuckDB's do. The servers' own tie to even."""
        power = f"1e{abs(places)}"
        scaled = x if places == 0 else f"({x} {'*' if places > 0 else '/'} {self.e(power)})"
        # + 0e0 turns -0 into 0, which MySQL would count as another value, and gives back
        # the digits after the point that MySQL takes from what is worked out of a FLOOR.
        whole = f"(SIGN({scaled}) * FLOOR(ABS({scaled}) + 0.5) + 0e0)"
        if places == 0:
            return whole
        return f"({whole} {'/' if places > 0 else '*'} {self.e(power)})"

    def e(self, text: str) -> str:
        return text

    # -- dates
    def local(self, x: _X) -> _X:
        """A moment on the wall clock of the session."""
        return x

    def moment_arg(self, x: _X, like: _X | None = None) -> _X:
        if isinstance(x.lit, str) and x.t == TEXT and like is not None and like.t in _MOMENT:
            x = self.moment(x.lit, TS if like.t == TSTZ else like.t)
        if x.t not in _MOMENT:
            raise NotSame("a date function over another type")
        return x

    def between_units(self, unit: str, a: _X, b: _X) -> _X:
        """``date_diff(unit, a, b)``: how many starts of ``unit`` lie between."""
        a, b = self.moment_arg(a, b), self.moment_arg(b, a)
        if unit in _CLOCK and TSTZ in (a.t, b.t):
            return _X(self.zoned_clock_diff(unit, a, b), INT, 0)
        a, b = self.local(a), self.local(b)
        days = self.days(b, a)
        if unit in {"day", "dow", "isodow", "doy"}:
            return _X(days, INT, 0)
        if unit == "week":
            # Whole runs of seven days, not Mondays: DuckDB's week differs from its month.
            return _X(self.exact_int_div(days, 7), INT, 0)
        if unit in _CLOCK:
            out = f"{days} * {_PER_DAY[unit]}"
            late, early = self.clock(unit, b), self.clock(unit, a)
            return _X(f"({out} + {late} - {early})", INT, 0)
        if unit in {"month", "quarter"}:
            per = 12 if unit == "month" else 4
            year = f"({self.part('year', b)} - {self.part('year', a)}) * {per}"
            return _X(f"({year} + {self.part(unit, b)} - {self.part(unit, a)})", INT, 0)
        if unit == "isoyear" or unit in _YEARS:
            name = "isoyear" if unit == "isoyear" else "year"
            per = _YEARS.get(unit, 1)
            sides = [self.part(name, x) for x in (b, a)]
            if per > 1:
                # The century that ends in 2000 starts in 1901; the decade starts in 1990.
                less = 0 if unit == "decade" else 1
                sides = [self.exact_int_div(f"({s} - {less})", per) for s in sides]
            return _X(f"({sides[0]} - {sides[1]})", INT, 0)
        raise NotSame(f"date_diff in {unit}")

    def zoned_clock_diff(self, unit: str, a: _X, b: _X) -> str:
        raise NotSame("a time zone")

    def exact_int_div(self, x: str, by: int) -> str:
        raise NotImplementedError

    def weekday(self, x: _X) -> str:
        """Monday is 0."""
        raise NotImplementedError

    def clock(self, unit: str, x: _X) -> str:
        """Whole ``unit``s since midnight."""
        if x.t == DATE:
            return "0"
        hour, minute, second = (self.part(u, x) for u in ("hour", "minute", "second"))
        if unit == "hour":
            return hour
        if unit == "minute":
            return f"({hour} * 60 + {minute})"
        seconds = f"({hour} * 3600 + {minute} * 60 + {second})"
        if unit == "second":
            return seconds
        micro = self.part("microsecond", x)
        if unit == "microsecond":
            return f"({seconds} * 1000000 + {micro})"
        return f"({seconds} * 1000 + {self.exact_int_div(micro, 1000)})"

    def field_of(self, unit: str, x: _X) -> _X:
        """``extract(unit FROM x)`` and its many other spellings."""
        if x.span is not None:
            return self.field_of_span(unit, x)
        x = self.moment_arg(x)
        if unit == "epoch":
            return _X(self.since_1970(x), DBL)
        if unit not in {
            *("year", "quarter", "month", "week", "day", "hour", "minute", "second"),
            *("dow", "isodow", "doy", "isoyear", "yearweek"),
        }:
            raise NotSame(f"extract {unit}")
        x = self.local(x)
        if unit in _CLOCK and x.t == DATE:
            return _X("(0 * " + self.part("day", x) + ")", INT, 0)
        return _X(self.part(unit, x), INT, 0)

    def since_1970(self, x: _X) -> str:
        return self.seconds(x, _X("TIMESTAMP '1970-01-01 00:00:00'", TS))

    def field_of_span(self, unit: str, x: _X) -> _X:
        assert x.span is not None
        if x.span[0] != "gap":
            raise NotSame("a part of a fixed duration")
        _k, late, early = x.span
        if unit == "epoch":
            return _X(self.seconds(late, early), DBL)  # type: ignore[arg-type]
        if unit not in {"day", "hour", "minute", "second"}:
            raise NotSame(f"{unit} of a duration")
        whole = self.exact_int_div(self.micros(late, early), _MICROS[unit])  # type: ignore[arg-type]
        cut = {"hour": 24, "minute": 60, "second": 60}.get(unit)
        return _X(f"({whole} % {cut})" if cut else whole, INT, 0)

    def written(self, x: _X, fmt: str) -> _X:
        """``strftime``. Each code is written on its own; an unknown one refuses."""
        x = self.local(self.moment_arg(x))
        parts: list[str] = []
        plain = ""
        i = 0
        while i < len(fmt):
            if fmt[i] != "%":
                plain += fmt[i]
                i += 1
                continue
            code = fmt[i + 1 : i + 3] if fmt[i + 1 : i + 2] == "-" else fmt[i + 1 : i + 2]
            i += 1 + len(code)
            if code == "%":
                plain += "%"
                continue
            made = self.stamp(x, code)
            if made is None:
                raise NotSame(f"strftime %{code}")
            if plain:
                parts.append(self.text(plain))
                plain = ""
            parts.append(made)
        if not parts:
            raise NotSame("strftime without a date part")
        if plain:
            parts.append(self.text(plain))
        return _X(parts[0] if len(parts) == 1 else self.concat(parts), TEXT)

    def day_name(self, x: _X, names: Sequence[str]) -> str:
        whens = " ".join(f"WHEN {i} THEN {self.text(n)}" for i, n in enumerate(names))
        return f"CASE {self.weekday(x)} {whens} END"

    def month_name(self, x: _X, names: Sequence[str]) -> str:
        whens = " ".join(f"WHEN {i} THEN {self.text(n)}" for i, n in enumerate(names, 1))
        return f"CASE {self.part('month', x)} {whens} END"

    # -- casts
    def cast(self, node: exp.Cast, x: _X) -> _X:
        """``CAST``. A text column to a number or a date is DuckDB's to read or refuse."""
        _only(node, "this", "to", "safe")
        to = node.args["to"]
        kind = to.this if isinstance(to, exp.DataType) else None
        T = exp.DataType.Type  # noqa: N806
        safe = isinstance(node, exp.TryCast)
        if x.span is not None or x.t == OTHER:
            raise NotSame("a cast of this type")
        if x.t == NULL:
            raise NotSame("a cast of NULL")
        if kind in {T.TEXT, T.VARCHAR, T.CHAR, T.NVARCHAR, T.BPCHAR}:
            return self.as_text(x)
        if kind in {T.INT, T.BIGINT, T.INT128, T.SMALLINT, T.TINYINT}:
            if safe and (kind not in {T.BIGINT, T.INT128} or x.t not in _EXACT):
                raise NotSame("try_cast to this type")
            if x.t == INT:
                return replace(x, stored=None)
            if x.t == BOOL:
                return _X(self.number(x), INT, 0)
            if x.t in {DEC, DBL}:
                return _X(self.to_int(x), INT, 0)
        if kind in {T.DOUBLE}:
            if x.t in _EXACT | {DBL}:
                return _X(self.double(x), DBL)
        if kind == T.DECIMAL:
            sizes = [_whole(p.this) for p in to.expressions if isinstance(p, exp.DataTypeParam)]
            if None in sizes or len(sizes) not in {0, 1, 2} or safe:
                raise NotSame("this decimal")
            places = 3 if not sizes else int(sizes[1] or 0) if len(sizes) == 2 else 0
            if places > 18:
                raise NotSame("this decimal")
            if x.t in _EXACT:
                return _X(self.to_decimal(x.sql, places), DEC, places)
            if x.t == DBL:
                nudged = f"({x.sql} * {self.e(f'1e{places}')})"
                whole = f"(SIGN({x.sql}) * FLOOR(ABS({nudged}) + {self.e('1e-9')} + 0.5))"
                return _X(
                    self.to_decimal(f"({whole} / {self.e(f'1e{places}')})", places), DEC, places
                )
        if kind == T.DATE:
            if isinstance(x.lit, str) and x.t == TEXT:
                return self.moment(x.lit, DATE)
            if x.t in _MOMENT:
                return x if x.t == DATE else _X(self.to_date(x), DATE)
        if kind in {T.TIMESTAMP, T.TIMESTAMPNTZ, T.DATETIME}:
            if isinstance(x.lit, str) and x.t == TEXT:
                return self.moment(x.lit, TS)
            if x.t in _MOMENT:
                return x if x.t == TS else _X(self.to_ts(x), TS)
        if kind == T.BOOLEAN and x.t in {BOOL, INT}:
            return x if x.t == BOOL else _X(f"({x.sql} <> 0)", BOOL, cond=True)
        raise NotSame(f"cast {x.t} to {to.sql()}".lower())

    def as_text(self, x: _X) -> _X:
        if x.t == TEXT:
            return x
        if x.t == BOOL:
            test = self.as_test(x)
            return _X(f"CASE WHEN {test} THEN 'true' WHEN NOT {test} THEN 'false' END", TEXT)
        if x.t == DATE:
            return self.written(x, "%Y-%m-%d")
        if x.t == INT or (x.t == DEC and self.shows_decimal(x)) or x.t == UUID_T:
            return _X(self.to_text(x), TEXT)
        raise NotSame(f"{x.t} as text")

    def shows_decimal(self, x: _X) -> bool:
        return x.scale is not None and (x.stored is not None or x.lit is not None)

    # -- aggregates
    def aggregate(
        self,
        node: exp.Expression,
        scope: _Scope,
        ctes: Mapping[str, _Rel],
        *,
        where: exp.Expression | None = None,
        over: str = "",
    ) -> _X:
        """One aggregate. ``FILTER`` is a CASE inside it, ``OVER`` a window after it."""
        only = self.test(where, scope, ctes) if where is not None else ""
        if isinstance(node, _MIDDLE):
            if over:
                raise NotSame(f"{_middle_name(node)} as a window")
            return self.middle(node, scope, ctes, only)

        def kept(sql: str) -> str:
            return f"CASE WHEN {only} THEN {sql} END" if only else sql

        def argument(what: exp.Expression) -> tuple[_X, str]:
            if isinstance(what, exp.Distinct):
                _only(what, "expressions")
                if len(what.expressions) != 1 or over:
                    raise NotSame("this DISTINCT aggregate")
                x = self.value(what.expressions[0], scope, ctes)
                if x.folded or x.t in {OTHER, SPAN, REAL}:
                    raise NotSame("a DISTINCT of this type")
                return self.key(x), "DISTINCT "
            return self.value(what, scope, ctes), ""

        name = type(node)
        if name is exp.Count:
            _only(node, "this", "big_int")
            if isinstance(node.this, exp.Star) or node.this is None:
                inner = kept("1") if only else "*"
                return _X(f"{self.count_name}({inner}){over}", INT, 0)
            x, distinct = argument(node.this)
            if x.span is not None:
                raise NotSame("a count of durations")
            return _X(f"{self.count_name}({distinct}{kept(x.sql)}){over}", INT, 0)
        if name is exp.CountIf:
            _only(node, "this")
            test = self.test(node.this, scope, ctes)
            test = f"({only}) AND ({test})" if only else test
            return _X(f"{self.count_name}(CASE WHEN {test} THEN 1 END){over}", INT, 0)
        _only(node, "this")
        x, distinct = argument(node.this)
        if name in {exp.Min, exp.Max}:
            if x.t in {OTHER, SPAN, BOOL, UUID_T, NULL} or x.folded:
                raise NotSame(f"{node.key} of this type")
            if x.t == TEXT:
                x = self.order_key(self.key(x))
            sql = f"{node.key.upper()}({kept(x.sql)}){over}"
            if x.t == TEXT and self.marks:
                return _X(self.unmarked(sql), TEXT)
            return _X(sql, x.t, x.scale, x.prec, keyed=x.keyed)
        if x.t == BOOL and name is exp.Sum:
            x = _X(self.number(x), INT, 0)
        if x.t not in _NUMBER:
            raise NotSame(f"{node.key} of {x.t}")
        if name is exp.Sum:
            t = DBL if x.t == REAL else x.t
            return _X(f"SUM({distinct}{kept(self.total(x))}){over}", t, x.scale)
        if name is exp.Avg:
            if x.t not in _EXACT:
                return _X(f"AVG({distinct}{kept(self.double(x))}){over}", DBL)
            # DuckDB adds the exact amounts and divides once, in double. So does this.
            total = f"SUM({distinct}{kept(self.total(x))}){over}"
            count = f"{self.count_name}({distinct}{kept(x.sql)}){over}"
            if x.scale:
                total, count = f"({total} * {10**x.scale})", f"({count} * {10**x.scale})"
            return _X(f"({self.double(_X(total, DEC))} / {count})", DBL)
        made = _SPREAD.get(name)
        if made is None or distinct:
            raise NotSame(_named(node))
        return _X(f"{self.spread(made)}({kept(self.double(x))}){over}", DBL)

    def middle(
        self, node: exp.Expression, scope: _Scope, ctes: Mapping[str, _Rel], only: str
    ) -> _X:
        """MEDIAN and the continuous percentile. Only a server with a proven one writes it."""
        raise NotSame(_middle_name(node))

    def window(self, node: exp.Window, scope: _Scope, ctes: Mapping[str, _Rel]) -> _X:
        self.need_new("a window function")
        _only(node, "this", "partition_by", "order", "spec", "over")
        parts = []
        keys = []
        for part in node.args.get("partition_by") or []:
            x = self.value(part, scope, ctes)
            if x.t in {OTHER, SPAN, REAL} or x.folded:
                raise NotSame("PARTITION BY a value of this type")
            if not _constant(part):
                keys.append(self.key(x).sql)
        if keys:
            parts.append("PARTITION BY " + ", ".join(keys))
        order = node.args.get("order")
        terms: list[str] = []
        kinds: set[str] = set()
        sorted_by: set[str] = set()
        if isinstance(order, exp.Order):
            _only(order, "expressions")
            for term in order.expressions:
                _only(term, "this", "desc", "nulls_first")
                x = self.value(term.this, scope, ctes)
                if x.t in {OTHER, SPAN} or x.folded:
                    raise NotSame("a window sorted by this")
                if _constant(term.this) or x.sql in sorted_by:
                    continue
                sorted_by.add(x.sql)
                kinds.add(x.t)
                terms.append(
                    self.ordered(
                        self.order_key(x).sql,
                        bool(term.args.get("desc")),
                        bool(term.args.get("nulls_first")),
                    )
                )
            if terms:
                parts.append("ORDER BY " + ", ".join(terms))
        spec = node.args.get("spec")
        if isinstance(spec, exp.WindowSpec):
            parts.append(self._frame(spec))
        func = node.this
        where = None
        if isinstance(func, exp.Filter):
            where, func = func.expression.this, func.this
        ranks = (exp.RowNumber, exp.Rank, exp.DenseRank, exp.Ntile, exp.Lag, exp.Lead)
        if (
            self.ranks_need_order
            and not terms
            and isinstance(func, (*ranks, exp.FirstValue, exp.LastValue))
        ):
            parts.append("ORDER BY (SELECT NULL)")
        if self.marks and TEXT in kinds and spec is None and not isinstance(func, ranks):
            raise NotSame("a running total sorted by text on this server")
        over = f" OVER ({' '.join(parts)})"
        if isinstance(func, (exp.RowNumber, exp.Rank, exp.DenseRank)):
            _only(func)
            name = {exp.RowNumber: "ROW_NUMBER", exp.Rank: "RANK"}.get(type(func), "DENSE_RANK")
            return _X(f"{name}(){over}", INT, 0)
        if isinstance(func, exp.Ntile):
            count = _whole(func.this)
            if not count or count < 0:
                raise NotSame("ntile")
            return _X(f"NTILE({count}){over}", INT, 0)
        if isinstance(func, (exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue)):
            _only(func, "this", "offset")
            x = self.value(func.this, scope, ctes)
            if x.t == SPAN or x.folded:
                raise NotSame("a window over this type")
            step = func.args.get("offset")
            count = _whole(step) if step is not None else None
            if step is not None and (count is None or count < 0):
                raise NotSame("this window offset")
            name = {
                exp.Lag: "LAG",
                exp.Lead: "LEAD",
                exp.FirstValue: "FIRST_VALUE",
                exp.LastValue: "LAST_VALUE",
            }[type(func)]
            more = f", {count}" if count is not None else ""
            return _X(f"{name}({x.sql}{more}){over}", x.t, x.scale)
        if isinstance(func, exp.AggFunc) and type(func) in _AGGREGATES:
            return self.aggregate(func, scope, ctes, where=where, over=over)
        raise NotSame(f"{_named(func)} as a window")

    @staticmethod
    def _frame(spec: exp.WindowSpec) -> str:
        _only(spec, "kind", "start", "start_side", "end", "end_side")
        ends = []
        for side in ("start", "end"):
            at = spec.args.get(side)
            word = str(spec.args.get(f"{side}_side") or "").upper()
            if isinstance(at, exp.Expression):
                count = _whole(at)
                if count is None or count < 0:
                    raise NotSame("this window frame")
                ends.append(f"{count} {word}")
            elif at is None and side == "end":
                ends.append("CURRENT ROW")
            else:
                text = str(at or "").upper()
                if text not in {"UNBOUNDED", "CURRENT ROW"}:
                    raise NotSame("this window frame")
                ends.append(f"{text} {word}".strip())
        kind = str(spec.args.get("kind") or "").upper()
        if kind != "ROWS" and any(e[0].isdigit() for e in ends):
            raise NotSame("this window frame")
        if kind not in {"ROWS", "RANGE"}:
            raise NotSame("this window frame")
        return f"{kind} BETWEEN {ends[0]} AND {ends[1]}"


# ---------------------------------------------------------------- MySQL and MariaDB
class _MySQL(_Writer):
    dialect = MYSQL
    now = _X("CURRENT_TIMESTAMP(6)", TS)

    def ident(self, name: str) -> str:
        return "`" + name.replace("`", "``") + "`"

    def text(self, value: str) -> str:
        # ``open_session`` settles the mode in which a backslash escapes.
        return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"

    def need_new(self, what: str) -> None:
        if self.server.binary_collation is None:
            raise NotSame(f"{what} on this server version")

    def column_of(self, raw: Mapping[str, Any]) -> _Col:
        name, low = str(raw["name"]), str(raw.get("type") or "").strip().lower()
        t = kind_of(MYSQL, low)
        scale = 0 if t == INT else raw.get("scale") if t == DEC else None
        wrap = "({} + 0)" if low.startswith("year") else "{}"  # 26 = 2026 on a YEAR column
        collation = str(raw.get("collation") or "")
        return _Col(name, name, t, scale, collation, wrap=wrap, prec=raw.get("precision"))

    def key(self, x: _X, *, force: bool = False) -> _X:
        if x.t == DBL and not x.keyed and x.lit is None:
            return replace(x, sql=f"({x.sql} + 0e0)", keyed=True)  # -0 and 0 are one value
        if x.t != TEXT or x.keyed or (x.lit is not None and not force):
            return x
        self.need_new("text")
        made = f"CONVERT({x.sql} USING utf8mb4) COLLATE {self.server.binary_collation}"
        return replace(x, sql=made, keyed=True, stored=None)

    def order_key(self, x: _X) -> _X:
        return self.key(x)

    def helps(self, a: _X, b: _X) -> bool:
        if a.stored is None and b.stored is None:
            return False
        if a.lit is not None or b.lit is not None:
            return True
        return bool(a.stored) and a.stored == b.stored

    def double(self, x: _X) -> str:
        # A stored DOUBLE(10,2) hands its two digits on to what is worked out of it.
        return x.sql if x.t == DBL and x.stored is None else f"({x.sql} + 0e0)"

    def to_int(self, x: _X) -> str:
        return f"CAST({x.sql} AS SIGNED)"

    def to_decimal(self, x: str, scale: int) -> str:
        return f"CAST({x} AS DECIMAL(65, {scale}))"

    def to_text(self, x: _X) -> str:
        return f"CAST({x.sql} AS CHAR)"

    def to_ts(self, x: _X) -> str:
        return f"CAST({x.sql} AS DATETIME(6))"

    def to_date(self, x: _X) -> str:
        return f"DATE({x.sql})"

    def days(self, later: _X, earlier: _X) -> str:
        return f"DATEDIFF({later.sql}, {earlier.sql})"

    def weekday(self, x: _X) -> str:
        return f"WEEKDAY({x.sql})"

    def last_day(self, x: _X) -> str:
        return f"LAST_DAY({x.sql})"

    def exact_int_div(self, x: str, by: int) -> str:
        return f"({x} DIV {by})"

    def part(self, unit: str, x: _X) -> str:
        if unit == "week":
            return f"WEEK({x.sql}, 3)"
        if unit == "yearweek":
            return f"YEARWEEK({x.sql}, 3)"
        if unit == "isoyear":
            return f"(YEARWEEK({x.sql}, 3) DIV 100)"
        if unit == "dow":
            return f"(DAYOFWEEK({x.sql}) - 1)"
        if unit == "isodow":
            return f"(WEEKDAY({x.sql}) + 1)"
        if unit == "doy":
            return f"DAYOFYEAR({x.sql})"
        return f"{unit.upper()}({x.sql})"

    def trunc(self, unit: str, x: _X) -> _X:
        day = x.sql if x.t == DATE else f"DATE({x.sql})"
        if unit in {"hour", "minute", "second"}:
            start = f"CAST({day} AS DATETIME)"
            if x.t == DATE:
                return _X(start, TS)
            return _X(f"({start} + INTERVAL {self.clock(unit, x)} {unit.upper()})", TS)
        back = {
            "day": day,
            "week": f"({day} - INTERVAL WEEKDAY({x.sql}) DAY)",
            "month": f"({day} - INTERVAL (DAYOFMONTH({x.sql}) - 1) DAY)",
            "quarter": f"({day} - INTERVAL (DAYOFMONTH({x.sql}) - 1) DAY"
            f" - INTERVAL ((MONTH({x.sql}) - 1) % 3) MONTH)",
            "year": f"({day} - INTERVAL (DAYOFYEAR({x.sql}) - 1) DAY)",
        }.get(unit)
        if back is None:
            raise NotSame(f"date_trunc {unit}")
        return _X(f"CAST({back} AS DATETIME)", TS)

    def micros(self, later: _X, earlier: _X) -> str:
        return f"TIMESTAMPDIFF(MICROSECOND, {earlier.sql}, {later.sql})"

    def seconds(self, later: _X, earlier: _X) -> str:
        return f"({self.micros(later, earlier)} / 1e6)"

    def step(self, x: str, count: str, unit: str, sign: str) -> str:
        return f"({x} {sign} INTERVAL {count} {unit.upper()})"

    def stamp(self, x: _X, code: str) -> str | None:
        same = {
            **{"Y": "%Y", "m": "%m", "d": "%d", "H": "%H", "M": "%i", "S": "%s", "y": "%y"},
            **{"j": "%j", "I": "%h", "p": "%p", "-d": "%e", "-m": "%c", "-H": "%k", "-I": "%l"},
            **{"V": "%v", "G": "%x", "w": "%w", "f": "%f", "F": "%Y-%m-%d", "T": "%H:%i:%s"},
        }
        if code in same:
            return f"DATE_FORMAT({x.sql}, '{same[code]}')"
        if code == "u":
            return self.to_text(_X(self.part("isodow", x), INT))
        # The server's own names follow its language setting.
        if code in {"A", "a"}:
            return self.day_name(x, _DAYS if code == "A" else [d[:3] for d in _DAYS])
        if code in {"B", "b", "h"}:
            return self.month_name(x, _MONTHS if code == "B" else [m[:3] for m in _MONTHS])
        return None

    def concat(self, parts: Sequence[str]) -> str:
        return f"CONCAT({', '.join(parts)})"

    def divide(self, x: _X, y: _X, *, safe: bool) -> str:
        if safe:
            return f"({self.double(x)} / {y.sql})"
        # EXP(999) is past the largest double, which MySQL reports as an error (1690).
        stop = f"CASE WHEN {y.sql} = 0 AND {x.sql} IS NOT NULL THEN EXP(999 + {y.sql})"
        return f"({self.double(x)} / {stop} ELSE {y.sql} END)"

    def int_divide(self, x: _X, y: _X) -> str:
        return f"({x.sql} DIV {y.sql})"

    def modulo(self, x: _X, y: _X) -> str:
        return f"({x.sql} % {y.sql})"

    def ordered(self, x: str, desc: bool, nulls_first: bool) -> str:
        if desc:
            return f"{x} IS NULL DESC, {x} DESC" if nulls_first else f"{x} DESC"
        return x if nulls_first else f"{x} IS NULL, {x}"

    def not_distinct(self, a: str, b: str) -> str:
        return f"({a} <=> {b})"

    def trim(self, x: _X, position: str) -> str:
        ends = {
            "": "^[\\p{Zs}]+|[\\p{Zs}]+$",
            "LEADING": "^[\\p{Zs}]+",
            "TRAILING": "[\\p{Zs}]+$",
        }
        return f"REGEXP_REPLACE({self.key(x, force=True).sql}, {self.text(ends[position])}, '')"

    def find(self, needle: str, x: _X) -> str:
        return f"LOCATE({needle}, {self.key(x, force=True).sql})"

    def extreme(self, name: str, items: Sequence[str]) -> str:
        # MySQL's own answers NULL when any one is NULL.
        turns = [
            f"COALESCE({', '.join([item, *items[:i], *items[i + 1 :]])})"
            for i, item in enumerate(items)
        ]
        return f"{name}({', '.join(turns)})"


# ---------------------------------------------------------------- PostgreSQL
class _Postgres(_Writer):
    dialect = POSTGRES
    joins = frozenset({"", "LEFT", "RIGHT", "FULL"})
    set_ops = (exp.Union, exp.Except, exp.Intersect)

    def ident(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def text(self, value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def column_of(self, raw: Mapping[str, Any]) -> _Col:
        name, low = str(raw["name"]), str(raw.get("type") or "").strip().lower()
        t = kind_of(POSTGRES, low)
        scale = 0 if t == INT else raw.get("scale") if t == DEC else None
        wrap = "CAST({} AS text)" if low in _PG_CAST_TO_TEXT else "{}"
        return _Col(name, name, t, scale, "" if wrap == "{}" else None, wrap=wrap)

    def key(self, x: _X, *, force: bool = False) -> _X:
        return x  # PostgreSQL compares text for equality by its bytes

    def order_key(self, x: _X) -> _X:
        if x.t != TEXT or x.keyed or x.lit is not None:
            return x
        if not self.server.utf8:
            raise NotSame("an order of text in this encoding")
        return replace(x, sql=f'({x.sql} COLLATE "C")', keyed=True, stored=None)

    def e(self, text: str) -> str:
        return f"CAST({text} AS double precision)"

    def double(self, x: _X) -> str:
        return x.sql if x.t == DBL else f"CAST({x.sql} AS double precision)"

    def middle(
        self, node: exp.Expression, scope: _Scope, ctes: Mapping[str, _Rel], only: str
    ) -> _X:
        what, part, desc = _middle_parts(node)
        x = self.value(what, scope, ctes)
        if x.t not in {INT, DEC, DBL} or x.folded:
            raise NotSame(f"{_middle_name(node)} of {x.t}")

        def ordered(sql: str, down: bool) -> str:
            sql = f"CASE WHEN {only} THEN {sql} END" if only else sql
            return f"WITHIN GROUP (ORDER BY {sql}{' DESC' if down else ''})"

        if x.t != DEC:
            return _X(f"percentile_cont({part}) {ordered(self.double(x), desc)}", DBL)
        # DuckDB keeps a DECIMAL's scale and cuts the half way figure toward zero.
        # percentile_cont here is in double, so the two middle values are read exactly.
        if part != 0.5 or x.scale is None:
            raise NotSame(f"{_middle_name(node)} of exact figures")
        low, high = (f"percentile_disc(0.5) {ordered(x.sql, down)}" for down in (False, True))
        made = f"trunc(({low} + {high}) * 0.5, {x.scale})"
        return _X(self.to_decimal(made, x.scale), DEC, x.scale)

    def to_int(self, x: _X) -> str:
        return f"CAST({x.sql} AS bigint)"

    def to_decimal(self, x: str, scale: int) -> str:
        return f"CAST({x} AS numeric(200, {scale}))"

    def to_text(self, x: _X) -> str:
        return f"CAST({x.sql} AS text)"

    def shows_decimal(self, x: _X) -> bool:
        return x.lit is not None or (x.stored is not None and x.scale is not None)

    def to_ts(self, x: _X) -> str:
        return f"CAST({x.sql} AS timestamp)"

    def to_date(self, x: _X) -> str:
        return f"CAST({x.sql} AS date)"

    def local(self, x: _X) -> _X:
        return _X(self.to_ts(x), TS) if x.t == TSTZ else x

    def instant(self, at: datetime, t: str) -> _X:
        name = "TIMESTAMPTZ" if t == TSTZ else "TIMESTAMP"
        return _X(f"{name} '{at.isoformat(sep=' ')}'", t, lit=at)

    def days(self, later: _X, earlier: _X) -> str:
        a, b = (x.sql if x.t == DATE else self.to_date(x) for x in (later, earlier))
        return f"CAST({a} - {b} AS bigint)"

    def multiply(self, a: _X, b: _X) -> str:
        left = f"CAST({a.sql} AS bigint)" if a.t == b.t == INT else a.sql
        return f"({left} * {b.sql})"

    def weekday(self, x: _X) -> str:
        return f"(CAST(EXTRACT(ISODOW FROM {x.sql}) AS bigint) - 1)"

    def last_day(self, x: _X) -> str:
        start = f"DATE_TRUNC('month', {self.to_ts(x)})"
        return f"CAST({start} + INTERVAL '1 month' - INTERVAL '1 day' AS date)"

    def exact_int_div(self, x: str, by: int) -> str:
        return f"({x} / {by})"

    def part(self, unit: str, x: _X) -> str:
        if unit == "second":
            return f"CAST(FLOOR(EXTRACT(SECOND FROM {x.sql})) AS bigint)"
        if unit == "microsecond":
            return f"(CAST(EXTRACT(MICROSECONDS FROM {x.sql}) AS bigint) % 1000000)"
        if unit == "yearweek":
            return (
                f"CAST(EXTRACT(ISOYEAR FROM {x.sql}) * 100 + EXTRACT(WEEK FROM {x.sql}) AS bigint)"
            )
        return f"CAST(EXTRACT({unit.upper()} FROM {x.sql}) AS bigint)"

    def trunc(self, unit: str, x: _X) -> _X:
        if unit not in {"year", "quarter", "month", "week", "day", "hour", "minute", "second"}:
            raise NotSame(f"date_trunc {unit}")
        # date_trunc of a date is a zoned time in PostgreSQL.
        base = self.to_ts(x) if x.t == DATE else x.sql
        return _X(f"DATE_TRUNC('{unit}', {base})", TS if x.t == DATE else x.t)

    def micros(self, later: _X, earlier: _X) -> str:
        gap = f"EXTRACT(EPOCH FROM ({later.sql} - {earlier.sql}))"
        return f"CAST({gap} * 1000000 AS bigint)"

    def seconds(self, later: _X, earlier: _X) -> str:
        return f"CAST(EXTRACT(EPOCH FROM ({later.sql} - {earlier.sql})) AS double precision)"

    def since_1970(self, x: _X) -> str:
        return f"CAST(EXTRACT(EPOCH FROM {x.sql}) AS double precision)"

    def zoned_clock_diff(self, unit: str, a: _X, b: _X) -> str:
        """Counted on the clock of the session's zone, as DuckDB counts it."""
        starts = [
            f"DATE_TRUNC('{unit}', CAST({x.sql} AS timestamp with time zone))" for x in (b, a)
        ]
        gap = f"CAST(EXTRACT(EPOCH FROM ({starts[0]} - {starts[1]})) * 1000000 AS bigint)"
        per = {**_MICROS, "millisecond": 1000, "microsecond": 1}[unit]
        return f"({gap} / {per})"

    def step(self, x: str, count: str, unit: str, sign: str) -> str:
        if re.fullmatch(r"\d+", count):
            made = f"INTERVAL '{count} {unit}'"
        else:
            made = f"({count} * INTERVAL '1 {unit}')"
        if unit == "day" and x.startswith("DATE ") and re.fullmatch(r"\d+", count):
            return f"({x} {sign} {count})"
        return f"({x} {sign} {made})"

    def add(self, a: _X, b: _X, op: str) -> _X:
        if op == "+" and a.t == INT and b.t == DATE:
            a, b = b, a
        if a.t == DATE and b.t == INT:  # a date plus an interval is a timestamp here
            return _X(f"({a.sql} {op} CAST({b.sql} AS integer))", DATE)
        return super().add(a, b, op)

    def stamp(self, x: _X, code: str) -> str | None:
        same = {
            **{"Y": "YYYY", "m": "MM", "d": "DD", "H": "HH24", "M": "MI", "S": "SS", "y": "YY"},
            **{"j": "DDD", "I": "HH12", "p": "AM", "-d": "FMDD", "-m": "FMMM", "-H": "FMHH24"},
            **{"-I": "FMHH12", "V": "IW", "G": "IYYY", "f": "US", "F": "YYYY-MM-DD"},
            **{"T": "HH24:MI:SS", "u": "ID", "A": "FMDay", "a": "Dy", "B": "FMMonth"},
            **{"b": "Mon", "h": "Mon"},
        }
        if code in same:
            return f"TO_CHAR({x.sql}, '{same[code]}')"
        if code == "w":
            return f"CAST({self.part('dow', x)} AS text)"
        return None

    def concat(self, parts: Sequence[str]) -> str:
        return "(" + " || ".join(parts) + ")"

    def divide(self, x: _X, y: _X, *, safe: bool) -> str:
        # A zero divisor is an error in PostgreSQL already.
        return f"({self.double(x)} / {self.double(y)})"

    def int_divide(self, x: _X, y: _X) -> str:
        return f"(CAST({x.sql} AS bigint) / NULLIF(CAST({y.sql} AS bigint), 0))"

    def modulo(self, x: _X, y: _X) -> str:
        return f"({x.sql} % NULLIF({y.sql}, 0))"

    def ordered(self, x: str, desc: bool, nulls_first: bool) -> str:
        return f"{x}{' DESC' if desc else ''} NULLS {'FIRST' if nulls_first else 'LAST'}"

    def not_distinct(self, a: str, b: str) -> str:
        return f"({a} IS NOT DISTINCT FROM {b})"

    def trim(self, x: _X, position: str) -> str:
        name = {"": "BTRIM", "LEADING": "LTRIM", "TRAILING": "RTRIM"}[position]
        return f"{name}({x.sql}, {self.text(_BLANKS)})"

    def find(self, needle: str, x: _X) -> str:
        return f"STRPOS({x.sql}, {needle})"

    def extreme(self, name: str, items: Sequence[str]) -> str:
        return f"{name}({', '.join(items)})"


# ---------------------------------------------------------------- SQL Server
class _TSQL(_Writer):
    """SQL Server 2017 and later.

    It has no true or false in a column list, ignores trailing blanks even under a
    binary collation (so a compared text carries a mark after its last letter), cuts a
    decimal made whole instead of rounding it, and divides whole numbers as whole numbers.
    """

    dialect = TSQL
    marks = True
    sorts_inside = False
    ranks_need_order = True
    now = _X("SYSDATETIME()", TS)
    today = _X("CAST(SYSDATETIME() AS date)", DATE)
    count_name = "COUNT_BIG"
    joins = frozenset({"", "LEFT", "RIGHT", "FULL"})
    set_ops = (exp.Union, exp.Except, exp.Intersect)
    _BINARY = "Latin1_General_100_BIN2"
    #: Counts and cuts by whole characters, and folds letters without a Turkish i.
    _LETTERS = "Latin1_General_100_CI_AS_SC"

    def __init__(self, lookup: Lookup, server: Server) -> None:
        super().__init__(lookup, server)
        if not server.recent:
            raise NotSame("this server version")

    def ident(self, name: str) -> str:
        return "[" + name.replace("]", "]]") + "]"

    def text(self, value: str) -> str:
        if "\\\n" in value or "\\\r" in value:
            raise NotSame("a backslash at the end of a line")
        return "N'" + value.replace("'", "''") + "'"

    def column_of(self, raw: Mapping[str, Any]) -> _Col:
        name, low = str(raw["name"]), str(raw.get("type") or "").strip().lower()
        t = kind_of(TSQL, low)
        scale, prec = raw.get("scale"), raw.get("precision")
        if "money" in low:
            scale, prec = 4, 19
        if t == INT:
            scale, prec = 0, 19
        wrap = _TSQL_WRAPS.get(low, "{}")
        stored = str(raw.get("collation") or "") if wrap == "{}" else None
        if t not in _EXACT:
            scale = prec = None
        return _Col(name, name, t, scale, stored, wrap=wrap, prec=prec)

    # -- text
    def joinable(self, x: _X) -> _X:
        if x.t != TEXT or x.lit is not None:
            return x
        made = f"CAST({x.sql} AS nvarchar(max)) COLLATE {self._BINARY}"
        return replace(x, sql=made, stored=None)

    def key(self, x: _X, *, force: bool = False) -> _X:
        if x.t != TEXT or x.keyed:
            return x
        made = f"(CAST({x.sql} AS nvarchar(max)) + NCHAR(1)) COLLATE {self._BINARY}"
        return replace(x, sql=made, keyed=True, stored=None)

    def order_key(self, x: _X) -> _X:
        return self.key(x)

    def unmarked(self, sql: str) -> str:
        return f"LEFT({sql}, LEN({sql}) - 1)"

    def helps(self, a: _X, b: _X) -> bool:
        if a.stored is None and b.stored is None:
            return False
        if a.lit is not None or b.lit is not None:
            return True
        return bool(a.stored) and a.stored == b.stored

    def like(self, x: _X, pattern: str) -> str:
        shown = self.text(pattern.replace("[", "[[]"))
        return f"({self.key(x).sql} LIKE {shown} + NCHAR(1))"

    def _lettered(self, x: _X) -> str:
        return f"CAST({x.sql} AS nvarchar(max)) COLLATE {self._LETTERS}"

    def fold(self, x: _X, name: str) -> str:
        return f"{name}({self._lettered(x)})"

    def length(self, x: _X) -> str:
        return f"(LEN((CAST({x.sql} AS nvarchar(max)) + N'.') COLLATE {self._LETTERS}) - 1)"

    def cut(self, x: _X, name: str, *bounds: int) -> str:
        if name == "SUBSTRING" and len(bounds) == 1:
            bounds = (bounds[0], 2_000_000_000)
        return f"{name}({self._lettered(x)}, {', '.join(map(str, bounds))})"

    def replaced(self, x: _X, old: str, new: str) -> str:
        return f"REPLACE({self.joinable(x).sql}, {old}, {new})"

    def find(self, needle: str, x: _X) -> str:
        return f"CHARINDEX({needle}, {self.joinable(x).sql})"

    def trim(self, x: _X, position: str) -> str:
        if position:
            raise NotSame("trim of one side on this server")
        return f"TRIM({self.text(_BLANKS)} FROM {self.joinable(x).sql})"

    def concat(self, parts: Sequence[str]) -> str:
        return "(" + " + ".join(parts) + ")"

    def to_text(self, x: _X) -> str:
        return f"CAST({x.sql} AS nvarchar(60))"

    # -- true and false
    def boolean(self, value: bool) -> _X:
        return _X("(1 = 1)" if value else "(1 = 0)", BOOL, cond=True)

    def valued(self, x: _X) -> _X:
        made = f"CAST(CASE WHEN {x.sql} THEN 1 WHEN NOT {x.sql} THEN 0 END AS bit)"
        return replace(x, sql=made, cond=False)

    def as_test(self, x: _X) -> str:
        return "(NULL = 1)" if x.t == NULL else f"({x.sql} = 1)"

    def truth(self, x: _X, wanted: bool) -> str:
        state = f"CASE WHEN {self.as_test(x)} THEN 1 WHEN {x.sql} = 0 THEN 0 ELSE 2 END"
        return f"({state} = {int(wanted)})"

    def not_distinct(self, a: str, b: str) -> str:
        same = f"{a} = {b} OR ({a} IS NULL AND {b} IS NULL)"
        return f"(CASE WHEN {same} THEN 1 ELSE 0 END = 1)"

    # -- numbers
    def _exact(self, x: _X, scale: int) -> str:
        return f"CAST({x.sql} AS decimal(38, {scale}))"

    def plus(self, a: _X, b: _X, op: str) -> str:
        if a.t in _EXACT and b.t in _EXACT and DEC in (a.t, b.t) and a.scale != b.scale:
            # Two decimals of 38 digits lose places when their scales differ.
            if a.scale is None or b.scale is None:
                raise NotSame("a decimal whose places are not known")
            scale = max(a.scale, b.scale)
            return f"({self._exact(a, scale)} {op} {self._exact(b, scale)})"
        if a.t == b.t == INT:
            return f"(CAST({a.sql} AS bigint) {op} {b.sql})"
        return f"({a.sql} {op} {b.sql})"

    def multiply(self, a: _X, b: _X) -> str:
        if a.t == b.t == INT:
            return f"(CAST({a.sql} AS bigint) * {b.sql})"
        if a.t in _EXACT and b.t in _EXACT:
            fits = a.prec is not None and b.prec is not None and a.prec + b.prec + 1 <= 38
            if not fits and (a.scale is None or b.scale is None or a.scale + b.scale > 6):
                raise NotSame("a product with more places than this server keeps")
        return f"({a.sql} * {b.sql})"

    def total(self, x: _X) -> str:
        return f"CAST({x.sql} AS bigint)" if x.t == INT else x.sql

    def double(self, x: _X) -> str:
        return x.sql if x.t == DBL else f"CAST({x.sql} AS float)"

    def to_int(self, x: _X) -> str:
        if x.t == DEC:
            return f"CAST(ROUND({x.sql}, 0) AS bigint)"
        floor = f"FLOOR({x.sql})"
        tie = f"WHEN {x.sql} - {floor} = 0.5 THEN 2 * FLOOR({floor} / 2 + 0.5)"
        return f"CAST(CASE {tie} ELSE FLOOR({x.sql} + 0.5) END AS bigint)"

    def to_decimal(self, x: str, scale: int) -> str:
        return f"CAST({x} AS decimal(38, {scale}))"

    def divide(self, x: _X, y: _X, *, safe: bool) -> str:
        return f"({self.double(x)} / {self.double(y)})"  # a zero divisor is an error here

    def int_divide(self, x: _X, y: _X) -> str:
        return f"(CAST({x.sql} AS bigint) / NULLIF(CAST({y.sql} AS bigint), 0))"

    def modulo(self, x: _X, y: _X) -> str:
        if x.t != y.t or x.scale != y.scale:
            raise NotSame("% of two kinds of number on this server")
        return f"({x.sql} % NULLIF({y.sql}, 0))"

    def exact_int_div(self, x: str, by: int) -> str:
        return f"({x} / CAST({by} AS bigint))"  # a long number is a decimal here

    def clock(self, unit: str, x: _X) -> str:
        if x.t == DATE or unit not in {"millisecond", "microsecond"}:
            return super().clock(unit, x)
        seconds = f"CAST({super().clock('second', x)} AS bigint)"
        micro = self.part("microsecond", x)
        if unit == "microsecond":
            return f"({seconds} * 1000000 + {micro})"
        return f"({seconds} * 1000 + {micro} / 1000)"

    def spread(self, name: str) -> str:
        names = {"STDDEV_SAMP": "STDEV", "STDDEV_POP": "STDEVP", "VAR_SAMP": "VAR"}
        return names.get(name, "VARP")

    def extreme(self, name: str, items: Sequence[str]) -> str:
        # GREATEST is new in 2022, and there it is as here: a NULL is left out.
        if len(items) > 3:
            raise NotSame(f"{name.lower()} of more than three on this server")
        best, sign = items[0], ">=" if name == "GREATEST" else "<="
        for item in items[1:]:
            best = (
                f"CASE WHEN {best} IS NULL THEN {item} WHEN {item} IS NULL OR {best} {sign} {item} "
                f"THEN {best} ELSE {item} END"
            )
        return best

    # -- dates
    def moment(self, text: str, t: str) -> _X:
        x = super().moment(text, t)
        if x.t == DATE:
            return replace(x, sql=f"CAST('{x.lit.isoformat()}' AS date)")
        return x

    def instant(self, at: datetime, t: str) -> _X:
        return _X(f"CAST('{at.isoformat()}' AS datetime2)", TS, lit=at)

    def to_ts(self, x: _X) -> str:
        return f"CAST({x.sql} AS datetime2)"

    def to_date(self, x: _X) -> str:
        return f"CAST({x.sql} AS date)"

    def days(self, later: _X, earlier: _X) -> str:
        return f"DATEDIFF_BIG(day, {earlier.sql}, {later.sql})"

    def weekday(self, x: _X) -> str:
        # 1 January 1900 was a Monday. DATEPART(weekday) follows a server setting.
        return f"((DATEDIFF_BIG(day, '19000101', {x.sql}) % 7 + 7) % 7)"

    def between_units(self, unit: str, a: _X, b: _X) -> _X:
        if unit in {"year", "quarter", "month", "hour", "minute", "second"}:
            a, b = self.moment_arg(a, b), self.moment_arg(b, a)
            return _X(f"DATEDIFF_BIG({unit}, {a.sql}, {b.sql})", INT, 0)
        return super().between_units(unit, a, b)

    def _shown(self, x: _X) -> str:
        """``datetime`` holds thirds of a hundredth. This is the time its reader sees."""
        return x.sql if x.t == DATE else f"CAST(CONVERT(varchar(27), {x.sql}, 121) AS datetime2)"

    def part(self, unit: str, x: _X) -> str:
        if unit == "week":
            return f"DATEPART(iso_week, {x.sql})"
        if unit == "isoyear":
            return f"YEAR(DATEADD(day, 3 - {self.weekday(x)}, {x.sql}))"
        if unit == "yearweek":
            return f"({self.part('isoyear', x)} * 100 + {self.part('week', x)})"
        if unit == "dow":
            return f"(({self.weekday(x)} + 1) % 7)"
        if unit == "isodow":
            return f"({self.weekday(x)} + 1)"
        if unit == "microsecond":
            return f"DATEPART(microsecond, {self._shown(x)})"
        return f"DATEPART({'dayofyear' if unit == 'doy' else unit}, {x.sql})"

    def trunc(self, unit: str, x: _X) -> _X:
        day = x.sql if x.t == DATE else f"CAST({x.sql} AS date)"
        if unit in {"hour", "minute", "second"}:
            start = f"CAST({day} AS datetime2)"
            if x.t != DATE:
                start = f"DATEADD({unit}, {self.clock(unit, x)}, {start})"
            return _X(start, TS)
        year = f"YEAR({x.sql})"
        back = {
            "day": day,
            "week": f"DATEADD(day, -{self.weekday(x)}, {day})",
            "month": f"DATEFROMPARTS({year}, MONTH({x.sql}), 1)",
            "quarter": f"DATEFROMPARTS({year}, DATEPART(quarter, {x.sql}) * 3 - 2, 1)",
            "year": f"DATEFROMPARTS({year}, 1, 1)",
        }.get(unit)
        if back is None:
            raise NotSame(f"date_trunc {unit}")
        return _X(f"CAST({back} AS datetime2)", TS)

    def last_day(self, x: _X) -> str:
        return f"EOMONTH({x.sql})"

    def micros(self, later: _X, earlier: _X) -> str:
        return f"DATEDIFF_BIG(microsecond, {self._shown(earlier)}, {self._shown(later)})"

    def seconds(self, later: _X, earlier: _X) -> str:
        return f"({self.micros(later, earlier)} / 1e6)"

    def since_1970(self, x: _X) -> str:
        return self.seconds(x, _X("'19700101'", DATE))

    def step(self, x: str, count: str, unit: str, sign: str) -> str:
        return f"DATEADD({unit}, {'-' if sign == '-' else ''}({count}), {x})"

    def stamp(self, x: _X, code: str) -> str | None:
        def padded(value: str, size: int) -> str:
            return f"RIGHT(CONCAT('{'0' * (size - 1)}', {value}), {size})"

        def spoken(unit: str) -> str:
            return self.part(unit, x) if x.t != DATE else "0"

        half = f"(({spoken('hour')} + 11) % 12 + 1)"
        made = {
            **{"Y": padded(self.part("year", x), 4), "m": padded(self.part("month", x), 2)},
            **{"d": padded(self.part("day", x), 2), "j": padded(self.part("doy", x), 3)},
            **{"H": padded(spoken("hour"), 2), "M": padded(spoken("minute"), 2)},
            **{"S": padded(spoken("second"), 2), "I": padded(half, 2)},
            **{"y": padded(f"{self.part('year', x)} % 100", 2)},
            **{"-d": self.part("day", x), "-m": self.part("month", x), "-H": spoken("hour")},
            **{"-I": half, "V": padded(self.part("week", x), 2)},
            **{"G": padded(self.part("isoyear", x), 4), "u": self.part("isodow", x)},
            "w": self.part("dow", x),
            "F": f"CONVERT(char(10), {x.sql}, 126)",
            "p": f"CASE WHEN {spoken('hour')} < 12 THEN 'AM' ELSE 'PM' END",
        }.get(code)
        if made is not None:
            # CONCAT reads NULL as "", so the date is asked first.
            if code == "F":
                return made
            return f"CASE WHEN {x.sql} IS NOT NULL THEN CAST({made} AS nvarchar(12)) END"
        if code in {"A", "a"}:
            return self.day_name(x, _DAYS if code == "A" else [d[:3] for d in _DAYS])
        if code in {"B", "b", "h"}:
            return self.month_name(x, _MONTHS if code == "B" else [m[:3] for m in _MONTHS])
        return None

    # -- order and cut
    def ordered(self, x: str, desc: bool, nulls_first: bool) -> str:
        if desc:
            if nulls_first:
                return f"CASE WHEN {x} IS NULL THEN 0 ELSE 1 END, {x} DESC"
            return f"{x} DESC"
        return x if nulls_first else f"CASE WHEN {x} IS NULL THEN 1 ELSE 0 END, {x}"

    def limited(self, count: int | None, offset: int | None, *, sorted_: bool) -> str:
        if not count:
            raise NotSame("LIMIT 0 on this server")
        head = "" if sorted_ else " ORDER BY (SELECT NULL)"
        return f"{head} OFFSET {offset or 0} ROWS FETCH NEXT {count} ROWS ONLY"


# ---------------------------------------------------------------- one entry per form
_Form = Callable[[_Writer, Any, _Scope, Mapping[str, _Rel]], _X]
_FORMS: dict[type, _Form] = {}
_ANONYMOUS: dict[str, Callable[[_Writer, list[_X]], _X]] = {}
_AGGREGATES: tuple[type, ...] = (
    *(exp.Count, exp.CountIf, exp.Sum, exp.Avg, exp.Min, exp.Max),
    *(exp.Stddev, exp.StddevSamp, exp.StddevPop, exp.Variance, exp.VariancePop),
)
#: One figure from the middle of a sorted column. ``_Writer.middle``.
_MIDDLE: tuple[type, ...] = (exp.Median, exp.PercentileCont, exp.WithinGroup)


def _middle_name(node: exp.Expression) -> str:
    return _named(node.this if isinstance(node, exp.WithinGroup) else node)


def _middle_parts(node: exp.Expression) -> tuple[exp.Expression, float, bool]:
    """(what is sorted, which part of the way through, largest first)."""
    name = _middle_name(node)
    desc = False
    if isinstance(node, exp.Median):
        _only(node, "this")
        what, at = node.this, exp.Literal.number("0.5")
    elif isinstance(node, exp.PercentileCont):
        _only(node, "this", "expression")
        what, at = node.this, node.expression
    else:
        _only(node, "this", "expression")
        order = node.expression
        if not isinstance(node.this, exp.PercentileCont) or not isinstance(order, exp.Order):
            raise NotSame(name)
        _only(node.this, "this")
        _only(order, "expressions")
        if len(order.expressions) != 1:
            raise NotSame(f"{name} sorted by two things")
        _only(order.expressions[0], "this", "desc", "nulls_first")
        what, at = order.expressions[0].this, node.this.this
        desc = bool(order.expressions[0].args.get("desc"))
    if what is None or isinstance(what, exp.Distinct):
        raise NotSame(f"this {name}")
    if not isinstance(at, exp.Literal) or at.is_string or not 0 <= float(at.this) <= 1:
        raise NotSame(f"{name} at this point")
    return what, float(at.this), desc


_SPREAD: Mapping[type, str] = {
    exp.Stddev: "STDDEV_SAMP",
    exp.StddevSamp: "STDDEV_SAMP",
    exp.StddevPop: "STDDEV_POP",
    exp.Variance: "VAR_SAMP",
    exp.VariancePop: "VAR_POP",
}


def _form(*kinds: type) -> Callable[[_Form], _Form]:
    def keep(made: _Form) -> _Form:
        for kind in kinds:
            _FORMS[kind] = made
        return made

    return keep


@_form(exp.Column)
def _f_column(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w._column(n, s, c)


@_form(exp.Literal)
def _f_literal(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.literal(n)


@_form(exp.Null)
def _f_null(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return _X("NULL", NULL, 0)


@_form(exp.Boolean)
def _f_boolean(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.boolean(bool(n.this))


@_form(exp.Paren)
def _f_paren(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.form(n.this, s, c)


@_form(exp.And, exp.Or)
def _f_logic(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expression")
    word = "AND" if isinstance(n, exp.And) else "OR"
    return _X(f"({w.test(n.this, s, c)} {word} {w.test(n.expression, s, c)})", BOOL, cond=True)


@_form(exp.Not)
def _f_not(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    inner = _bare(n.this)
    if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
        x = w.value(inner.this, s, c)
        if x.span is None:
            return _X(f"({x.sql} IS NOT NULL)", BOOL, cond=True)
    return _X(f"(NOT {w.test(n.this, s, c)})", BOOL, cond=True)


@_form(exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
def _f_compare(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expression")
    signs: dict[type, str] = {
        **{exp.EQ: "=", exp.NEQ: "<>", exp.GT: ">", exp.GTE: ">=", exp.LT: "<", exp.LTE: "<="}
    }
    a, b = w.values((n.this, n.expression), s, c)
    return _X(w.compare(a, b, signs[type(n)]), BOOL, cond=True)


@_form(exp.NullSafeEQ, exp.NullSafeNEQ)
def _f_null_safe(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    a, b = w._paired(*w.values((n.this, n.expression), s, c))
    if a.span or b.span or OTHER in (a.t, b.t):
        raise NotSame("IS DISTINCT FROM over this type")
    w._comparable(a, b, order=False)
    if (a.t == BOOL) != (b.t == BOOL) and NULL not in (a.t, b.t):
        raise NotSame("IS DISTINCT FROM over this type")
    same = w.not_distinct(w.key(a, force=True).sql, w.key(b).sql)
    return _X(same if isinstance(n, exp.NullSafeEQ) else f"(NOT {same})", BOOL, cond=True)


@_form(exp.Is)
def _f_is(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    x = w.value(n.this, s, c)
    if isinstance(n.expression, exp.Null) and x.span is None:
        return _X(f"({x.sql} IS NULL)", BOOL, cond=True)
    if isinstance(n.expression, exp.Boolean) and x.t == BOOL:
        return _X(w.truth(x, bool(n.expression.this)), BOOL, cond=True)
    raise NotSame("this IS")


@_form(exp.Between)
def _f_between(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "low", "high")
    x, low, high = w.values((n.this, n.args["low"], n.args["high"]), s, c)
    return _X(f"({w.compare(x, low, '>=')} AND {w.compare(x, high, '<=')})", BOOL, cond=True)


@_form(exp.In)
def _f_in(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expressions", "query")
    x = w.value(n.this, s, c)
    query = n.args.get("query")
    if query is not None:
        inner = w._unbracket(query)
        rel = w.query(inner, c, s, texts="key")
        if len(rel.cols) != 1:
            raise NotSame("IN a query of several columns")
        col = rel.cols[0]
        family = w._comparable(x, _X("", col.t, col.scale, folded=col.folded), order=False)
        if family == "number" and (x.t == BOOL) != (col.t == BOOL):
            raise NotSame("IN over true and false")
        sql = rel.sql
        if inner.args.get("limit"):
            sql = f"SELECT * FROM ({sql}) AS {w.ident(w.fresh())}"
        return _X(f"({w.key(x, force=True).sql} IN ({sql}))", BOOL, cond=True)
    items = w.values(n.expressions, s, c)
    if not items:
        raise NotSame("an empty IN")
    if x.t == TEXT and all(i.t == NULL or isinstance(i.lit, str) for i in items):
        for i in items:
            w._comparable(x, i, order=False)
        listed = ", ".join(i.sql for i in items)
        marked = ", ".join(w.key(i).sql for i in items)
        exact = f"{w.key(x, force=True).sql} IN ({marked})"
        if w.helps(x, items[0]):
            return _X(f"({x.sql} IN ({listed}) AND {exact})", BOOL, cond=True)
        return _X(f"({exact})", BOOL, cond=True)
    pairs = [w._paired(x, i) for i in items]
    for a, b in pairs:
        w._comparable(a, b, order=False)
        if a.span or b.span or (a.t == BOOL) != (b.t == BOOL) or a.t == TEXT:
            return _X("(" + " OR ".join(w.equal(a, b) for a, b in pairs) + ")", BOOL, cond=True)
    return _X(f"({x.sql} IN ({', '.join(b.sql for _a, b in pairs)}))", BOOL, cond=True)


@_form(exp.Exists)
def _f_exists(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this")
    return _X(f"EXISTS ({w.query(w._unbracket(n.this), c, s).sql})", BOOL, cond=True)


@_form(exp.Subquery)
def _f_scalar(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this")
    rel = w.query(n.this, c, s)
    if len(rel.cols) != 1:
        raise NotSame("a query of several columns as a value")
    col = rel.cols[0]
    return _X(f"({rel.sql})", col.t, col.scale)


@_form(exp.Like, exp.ILike)
def _f_like(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expression")
    x, pattern = w.values((n.this, n.expression), s, c)
    text = pattern.lit
    if x.t != TEXT or not isinstance(text, str) or "\\" in text:
        raise NotSame("this LIKE")
    if isinstance(n, exp.ILike):
        if x.folded or not w.folds_like_duckdb(text):
            raise NotSame("ILIKE over these letters")
        x = replace(x, sql=w.fold(x, "LOWER"), stored=None, keyed=False)
        text = text.lower()
    elif x.folded and not w.folds_like_duckdb(text):
        raise NotSame("lower() or upper() compared with these letters")
    return _X(w.like(x, text), BOOL, cond=True)


@_form(exp.Add)
def _f_add(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    a, b = w.values((n.this, n.expression), s, c)
    return w.add(a, b, "+")


@_form(exp.Sub)
def _f_sub(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    a, b = w.values((n.this, n.expression), s, c)
    return w.add(a, b, "-")


@_form(exp.DateAdd)
def _f_date_add(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expression")
    a, b = w.values((n.this, n.expression), s, c)
    return w.add(a, b, "+")


@_form(exp.Mul)
def _f_mul(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.times(*w.values((n.this, n.expression), s, c))


@_form(exp.Div)
def _f_div(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.over_(n, *w.values((n.this, n.expression), s, c))


@_form(exp.IntDiv)
def _f_int_div(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    a, b = w.values((n.this, n.expression), s, c)
    if a.t == b.t == INT:
        return _X(w.int_divide(a, b), INT, 0)
    return w.over_(n, a, b)  # DuckDB's // cuts only whole numbers


@_form(exp.Mod)
def _f_mod(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    a, b = w.values((n.this, n.expression), s, c)
    if a.t not in _EXACT or b.t not in _EXACT:
        raise NotSame("% over this type")
    scale = None if a.scale is None or b.scale is None else max(a.scale, b.scale)
    return _X(w.modulo(a, b), w._common((a.t, b.t)), scale)


@_form(exp.Neg)
def _f_neg(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    x = w.value(n.this, s, c)
    if x.t not in _NUMBER:
        raise NotSame("- over this type")
    lit = f"-{x.lit}" if x.lit is not None else None
    return _X(f"(-{x.sql})", x.t, x.scale, lit=lit if lit is None or x.t != INT else int(lit))


@_form(exp.Pow)
def _f_pow(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    x, y = w.values((n.this, n.expression), s, c)
    power = _whole(n.expression)
    if x.t not in _NUMBER or power is None or power < 0:
        raise NotSame("this power")
    return _X(f"POWER({w.double(x)}, {power})", DBL)


@_form(exp.Abs, exp.Sign)
def _f_abs(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    x = w.value(n.this, s, c)
    if x.t not in _NUMBER:
        raise NotSame(f"{n.key} of this type")
    if isinstance(n, exp.Abs):
        return _X(f"ABS({x.sql})", x.t, x.scale)
    made = f"SIGN({x.sql})"  # MySQL's is a whole number, the others' has the type of x
    return _X(made if w.dialect == MYSQL else f"CAST({made} AS bigint)", INT, 0)


@_form(exp.Ceil, exp.Floor)
def _f_floor(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this")
    x = w.value(n.this, s, c)
    if x.t not in _NUMBER:
        raise NotSame(f"{n.key} of this type")
    word = "CEILING" if isinstance(n, exp.Ceil) else "FLOOR"
    if x.t == INT:
        return x
    if x.t == DEC:
        return _X(f"{word}({x.sql})", DEC, 0)
    return _X(f"({word}({x.sql}) + 0e0)", DBL)  # as in round_double


@_form(exp.Round)
def _f_round(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "decimals")
    x = w.value(n.this, s, c)
    places = _whole(n.args["decimals"]) if n.args.get("decimals") is not None else 0
    if places is None or abs(places) > 15:
        raise NotSame("this ROUND")
    if x.t in _EXACT:
        if x.t == INT and places >= 0:
            return x
        scale = max(places, 0)
        if x.scale is not None:
            scale = min(scale, x.scale)
        return _X(f"ROUND({x.sql}, {places})", x.t, scale)
    if x.t == DBL:
        return _X(w.round_double(x.sql, places), DBL)
    raise NotSame("ROUND of this type")


@_form(exp.Coalesce)
def _f_coalesce(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expressions", "is_nvl")
    texts, one = w.merged(w.values((n.this, *n.expressions), s, c))
    return replace(one, sql=f"COALESCE({', '.join(texts)})")


@_form(exp.Nullif)
def _f_nullif(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    a, b = w.values((n.this, n.expression), s, c)
    if a.span or b.span or a.t in {OTHER, NULL}:
        raise NotSame("NULLIF of this type")
    test = w.equal(a, b)
    if a.t in _NUMBER and b.t in _NUMBER:
        return _X(f"NULLIF({a.sql}, {b.sql})", a.t, a.scale)
    return _X(f"CASE WHEN {test} THEN NULL ELSE {a.sql} END", a.t, a.scale, folded=a.folded)


@_form(exp.Greatest, exp.Least)
def _f_extreme(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    items = w.values((n.this, *n.expressions), s, c)
    texts, one = w.merged(items)
    if one.t not in _NUMBER | {DATE, TS} or one.t == REAL:
        raise NotSame(f"{n.key} of this type")
    return replace(one, sql=w.extreme(n.key.upper(), texts))


@_form(exp.Case)
def _f_case(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "ifs", "default")
    subject = w.value(n.this, s, c) if n.this is not None else None
    tests = []
    for branch in n.args.get("ifs") or []:
        if subject is None:
            tests.append(w.test(branch.this, s, c))
        else:
            tests.append(w.equal(subject, w.value(branch.this, s, c)))
    results = [w.value(b.args["true"], s, c) for b in n.args.get("ifs") or []]
    default = n.args.get("default")
    if default is not None:
        results.append(w.value(default, s, c))
    texts, one = w.merged(results)
    body = " ".join(f"WHEN {t} THEN {v}" for t, v in zip(tests, texts, strict=False))
    tail = f" ELSE {texts[-1]}" if default is not None else ""
    return replace(one, sql=f"CASE {body}{tail} END")


@_form(exp.If)
def _f_if(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "true", "false")
    picked = [n.args["true"], *([n.args["false"]] if n.args.get("false") is not None else [])]
    texts, one = w.merged(w.values(picked, s, c))
    tail = f" ELSE {texts[1]}" if len(texts) > 1 else ""
    return replace(one, sql=f"CASE WHEN {w.test(n.this, s, c)} THEN {texts[0]}{tail} END")


@_form(exp.Cast, exp.TryCast)
def _f_cast(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.cast(n, w.value(n.this, s, c))


@_form(exp.Date)
def _f_date(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this")
    return w.cast(exp.cast(n.this.copy(), "date"), w.value(n.this, s, c))


# -- dates
def _unit(node: Any) -> str:
    name = str(getattr(node, "name", "") or getattr(node, "this", "") or node or "")
    unit = _UNITS.get(name.casefold())
    if unit is None:
        raise NotSame("this date unit")
    return unit


@_form(exp.DateDiff)
def _f_date_diff(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expression", "unit")
    if n.args.get("unit") is None:
        raise NotSame("date_diff without a unit")
    late, early = w.values((n.this, n.expression), s, c)
    return w.between_units(_unit(n.args["unit"]), early, late)


@_form(exp.TimestampTrunc, exp.DateTrunc)
def _f_trunc(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "unit")
    return w.trunc(_unit(n.args["unit"]), w.moment_arg(w.value(n.this, s, c)))


@_form(exp.Extract)
def _f_extract(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expression")
    return w.field_of(_unit(n.this), w.value(n.expression, s, c))


@_form(exp.TimeToUnix)
def _f_epoch(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this")
    return w.field_of("epoch", w.value(n.this, s, c))


def _part_form(kind: type, unit: str) -> None:
    def made(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
        _only(n, "this")
        return w.field_of(unit, w.value(n.this, s, c))

    _FORMS[kind] = made


for _kind, _name in (
    *((exp.Year, "year"), (exp.Quarter, "quarter"), (exp.Month, "month"), (exp.Day, "day")),
    *((exp.DayOfMonth, "day"), (exp.DayOfWeek, "dow"), (exp.DayOfWeekIso, "isodow")),
    *((exp.DayOfYear, "doy"), (exp.Week, "week"), (exp.WeekOfYear, "week")),
    *((exp.Hour, "hour"), (exp.Minute, "minute"), (exp.Second, "second")),
):
    _part_form(_kind, _name)


@_form(exp.TimeToStr)
def _f_strftime(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "format")
    x, fmt = w.values((n.this, n.args["format"]), s, c)
    if isinstance(x.lit, str) and x.t == TEXT and fmt.t in _MOMENT:
        x, fmt = fmt, x  # DuckDB takes the two in either order
    if not isinstance(fmt.lit, str) or fmt.t != TEXT:
        raise NotSame("a format that is not a plain text")
    return w.written(x, fmt.lit)


@_form(exp.LastDay)
def _f_last_day(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this")
    x = w.local(w.moment_arg(w.value(n.this, s, c)))
    return _X(w.last_day(x), DATE)


@_form(exp.Monthname)
def _f_month_name(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.written(w.value(n.this, s, c), "%B")


@_form(exp.CurrentDate)
def _f_today(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n)
    return w.today


@_form(exp.CurrentTimestamp)
def _f_now(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n)
    return w.now


@_form(exp.Interval)
def _f_interval(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "unit")
    if n.args.get("unit") is None:
        raise NotSame("this interval")
    return _steps(w, n.this, _unit(n.args["unit"]), s, c)


def _steps(w: _Writer, count: Any, unit: str, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    if unit not in {"year", "quarter", "month", "week", "day", "hour", "minute", "second"}:
        raise NotSame(f"an interval in {unit}")
    node = _bare(count)
    if isinstance(node, exp.Literal) and re.fullmatch(r"-?\d{1,9}", str(node.this)):
        number = int(str(node.this))
        many = {"quarter": 3, "week": 7}.get(unit, 1)
        text = str(number * many) if number >= 0 else f"({number * many})"
    else:
        x = w.value(node, s, c)
        if x.t != INT:
            raise NotSame("an interval of this type")
        many = {"quarter": 3, "week": 7}.get(unit, 1)
        text = f"({x.sql} * {many})"
    unit = {"quarter": "month", "week": "day"}.get(unit, unit)
    return _X("", SPAN, span=("step", text, unit))


@_form(exp.ToDays)
def _f_to_days(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return _steps(w, n.this, "day", s, c)


# -- text
@_form(exp.Lower, exp.Upper)
def _f_fold(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    x = w.value(n.this, s, c)
    if x.t != TEXT:
        raise NotSame(f"{n.key} of this type")
    if isinstance(x.lit, str):
        if not _plain_letters(x.lit):
            raise NotSame("lower() or upper() of these letters")
        done = x.lit.lower() if isinstance(n, exp.Lower) else x.lit.upper()
        return _X(w.text(done), TEXT, lit=done)
    return _X(w.fold(x, n.key.upper()), TEXT, folded=True)


@_form(exp.Trim)
def _f_trim(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "position")
    x = w.value(n.this, s, c)
    if x.t != TEXT:
        raise NotSame("trim of this type")
    made = w.trim(x, str(n.args.get("position") or "").upper())
    return _X(made, TEXT, folded=x.folded)


@_form(exp.Length)
def _f_length(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "encoding")
    x = w.value(n.this, s, c)
    if x.t != TEXT or x.folded:
        raise NotSame("length of this")
    return _X(w.length(x), INT, 0)


@_form(exp.Substring)
def _f_substring(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "start", "length")
    x = w.value(n.this, s, c)
    start = _whole(n.args.get("start"))
    size = n.args.get("length")
    count = _whole(size) if size is not None else None
    if x.t != TEXT or start is None or start < 1 or (size is not None and (count or -1) < 0):
        raise NotSame("this substring")
    bounds = (start,) if count is None else (start, count)
    return _X(w.cut(x, "SUBSTRING", *bounds), TEXT, folded=x.folded)


@_form(exp.Left, exp.Right)
def _f_left(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    x = w.value(n.this, s, c)
    count = _whole(n.expression)
    if x.t != TEXT or count is None or count < 0:
        raise NotSame(f"this {n.key}")
    return _X(w.cut(x, n.key.upper(), count), TEXT, folded=x.folded)


@_form(exp.Concat, exp.DPipe)
def _f_concat(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    joined = isinstance(n, exp.DPipe)  # || is NULL when a part is, concat() skips it
    nodes = (n.this, n.expression) if joined else tuple(n.expressions)
    items = [w.as_text(x) if x.t != NULL else x for x in w.values(nodes, s, c)]
    if any(x.t == NULL for x in items):
        raise NotSame("NULL joined to a text")
    parts = []
    for x in items:
        made = x.sql if x.lit is not None and x.t == TEXT else w.joinable(x).sql
        parts.append(made if joined or x.lit is not None else f"COALESCE({made}, '')")
    return _X(w.concat(parts), TEXT, folded=any(x.folded for x in items))


@_form(exp.StartsWith, exp.EndsWith, exp.Contains)
def _f_holds(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    x, part = w.values((n.this, n.expression), s, c)
    if x.t != TEXT or not isinstance(part.lit, str) or not part.lit or part.t != TEXT:
        raise NotSame(f"this {n.key}")
    if x.folded and not w.folds_like_duckdb(part.lit):
        raise NotSame("lower() or upper() compared with these letters")
    if isinstance(n, exp.Contains):
        return _X(f"({w.find(part.sql, x)} > 0)", BOOL, cond=True)
    side = "LEFT" if isinstance(n, exp.StartsWith) else "RIGHT"
    cut = _X(w.cut(x, side, len(part.lit)), TEXT)
    return _X(w.equal(cut, part), BOOL, cond=True)


@_form(exp.Replace)
def _f_replace(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    _only(n, "this", "expression", "replacement")
    x, old, new = w.values((n.this, n.expression, n.args.get("replacement")), s, c)
    if x.t != TEXT or x.folded or not isinstance(old.lit, str) or not isinstance(new.lit, str):
        raise NotSame("this replace")
    if not old.lit or old.t != TEXT or new.t != TEXT:
        raise NotSame("this replace")
    return _X(w.replaced(x, old.sql, new.sql), TEXT)


# -- aggregates and windows
@_form(*_AGGREGATES)
def _f_aggregate(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.aggregate(n, s, c)


@_form(*_MIDDLE)
def _f_middle(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.aggregate(n, s, c)


@_form(exp.Filter)
def _f_filter(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    if type(n.this) not in _AGGREGATES + _MIDDLE or not isinstance(n.expression, exp.Where):
        raise NotSame("this FILTER")
    return w.aggregate(n.this, s, c, where=n.expression.this)


@_form(exp.Window)
def _f_window(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    return w.window(n, s, c)


# -- names sqlglot does not know
@_form(exp.Anonymous)
def _f_anonymous(w: _Writer, n: Any, s: _Scope, c: Mapping[str, _Rel]) -> _X:
    name = str(n.name).lower()
    args = list(n.expressions)
    if name in {"now", "get_current_timestamp", "transaction_timestamp"} and not args:
        return _f_now(w, exp.CurrentTimestamp(), s, c)
    if name == "today" and not args:
        return _f_today(w, exp.CurrentDate(), s, c)
    if name in {"date_part", "datepart"} and len(args) == 2 and isinstance(args[0], exp.Literal):
        return w.field_of(_unit(args[0]), w.value(args[1], s, c))
    if name in {"isoyear", "yearweek"} and len(args) == 1:
        return w.field_of(name, w.value(args[0], s, c))
    if name == "dayname" and len(args) == 1:
        return w.written(w.value(args[0], s, c), "%A")
    if name in {"date_sub", "datesub"} and len(args) == 3 and isinstance(args[0], exp.Literal):
        unit = _unit(args[0])
        if unit not in _MICROS:
            raise NotSame(f"date_sub in {unit}")
        early, late = w.values(args[1:], s, c)
        early, late = w.moment_arg(early, late), w.moment_arg(late, early)
        if early.t == late.t == DATE:
            early = _X(w.to_ts(early), TS)
        return _X(w.exact_int_div(w.micros(late, early), _MICROS[unit]), INT, 0)
    if name in {"to_hours", "to_minutes", "to_seconds", "to_months", "to_years"}:
        if len(args) == 1:
            return _steps(w, args[0], name[3:-1], s, c)
    raise NotSame(f"{name}()")


def python_value(value: Any, kind: str) -> Any:
    """A server's cell as DuckDB would hand it over: true is not 1, 5 is not 5.0."""
    if value is None:
        return None
    if kind == BOOL and isinstance(value, int):
        return bool(value)
    if kind == INT and not isinstance(value, (int, str)):
        whole = int(value)
        return whole if whole == value else value
    if kind == DATE and isinstance(value, datetime):
        return value.date()
    if kind == TS and type(value) is date:
        return datetime(value.year, value.month, value.day)
    return value
