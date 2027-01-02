"""Shared deterministic checks on one finished answer.

These are checks only. Nothing here writes an answer, picks a route or reads the
question. Every input is structured: the answer text, the returned rows, part labels,
the SQL that ran, the verified join edges and the dates the caller already holds.

Pure functions: no IO, no clock, no database. SQL is read with sqlglot's default
dialect, so no engine is assumed.

Where a check cannot tell, it reports a finding rather than staying silent. The known
limits are written on each function.
"""

from __future__ import annotations

import calendar
import re
import unicodedata
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import product
from numbers import Integral, Real
from typing import Literal

from sqlglot import exp, parse
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

Severity = Literal["block", "warn"]


@dataclass(frozen=True)
class CheckFinding:
    """One problem. ``block`` stops the answer, ``warn`` is only reported."""

    code: str
    severity: Severity
    detail: str


@dataclass(frozen=True)
class CheckReport:
    passed: bool
    findings: list[CheckFinding]


# 1. Numbers backed by rows

_CURRENCY_CODES = (
    "RM|MYR|USD|SGD|EUR|GBP|JPY|CNY|RMB|HKD|TWD|KRW|INR|IDR|Rp|THB|VND|PHP|AUD|NZD|CAD|CHF"
    "|AED|SAR|BRL|MXN|ZAR|SEK|NOK|DKK|PLN|TRY"
)
_HYPHEN = "-\N{NON-BREAKING HYPHEN}"
_MINUS = _HYPHEN + "\N{MINUS SIGN}"
_PERCENT = "%\N{FULLWIDTH PERCENT SIGN}"
_SPACES = " \N{NO-BREAK SPACE}\N{NARROW NO-BREAK SPACE}"

_NUMBER = re.compile(
    r"(?:(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|(?<!\d)\.\d+)"
    r"(?:[eE][+-]?\d{1,3}(?![A-Za-z0-9_]))?"
)
_IDENTIFIER = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z_]|\d+[A-Za-z_]+\d)[A-Za-z0-9_]*"
    rf"(?:[{_HYPHEN}][A-Za-z0-9_]+)*"
)
_NOT_A_CODE = re.compile(rf",\d{{3}}(?!\d)|\s?[{_PERCENT}]")
_GLUED_DIGIT = re.compile(r"[A-Za-z_]\d")
_SCIENTIFIC = re.compile(r"\d+[eE]\d{1,3}")
_ISO_DATE = re.compile(
    r"(?<![\w.,])(?:19|20)\d{2}-(?:0[1-9]|1[0-2])"
    r"(?:-(?:0[1-9]|[12]\d|3[01])(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?)?"
    r"(?![\w%]|-\d|[.,]\d)"
)
_YEAR = re.compile(r"(?:19|20)\d{2}")
_CODE_BEFORE = re.compile(rf"(?<![A-Za-z])(?:{_CURRENCY_CODES})$")
_CODE_MINUS = re.compile(rf"(?<![A-Za-z0-9])(?:{_CURRENCY_CODES})[{_MINUS}]$")
_MONEY = re.compile(rf"(?:^|[{_HYPHEN}])(?:{_CURRENCY_CODES})[{_HYPHEN}]?\d")
_CODE_AFTER = re.compile(rf"[{_SPACES}]?(?:{_CURRENCY_CODES})(?![A-Za-z0-9])")
_PERCENT_AFTER = re.compile(
    rf"[{_SPACES}-]?(?:[{_PERCENT}]|(?:percent|per cent|pct|percentage points?)(?![A-Za-z]))",
    re.IGNORECASE,
)
_SCALE_AFTER = re.compile(
    rf"[{_SPACES}-]?(?P<word>(?i:thousand|million|billion|trillion)|mn|bn|tn|[KMB])(?![A-Za-z0-9])"
    r"|(?P<letter>[kmb])(?![A-Za-z0-9])"
)
_SCALES = {
    "k": 10**3,
    "thousand": 10**3,
    "m": 10**6,
    "mn": 10**6,
    "million": 10**6,
    "b": 10**9,
    "bn": 10**9,
    "billion": 10**9,
    "tn": 10**12,
    "trillion": 10**12,
}
_UNIT_LETTER = re.compile(r"(?!s(?![A-Za-z0-9]))[A-Za-z]")  # "2024kg", but not "2020s"
_NUMERIC_CELL = re.compile(r"[+-]?(?:\d{1,3}(?:,\d{3})+|0|[1-9]\d*)(?:\.\d+)?%?")


@dataclass(frozen=True)
class _Figure:
    text: str
    value: Decimal
    slack: Decimal
    percent: bool


def check_numbers_backed_by_rows(
    answer_text: str, rows: list[dict[str, object]]
) -> list[CheckFinding]:
    """Block every written figure that no returned cell backs.

    A figure is backed when a cell rounds to it at the precision it was written with.
    "1.2 million" is read as 1,200,000 give or take 50,000. A percentage may also match
    a ratio cell times 100. The sign must match: "fell 5" does not trace to -5.

    Not figures: bare years 1900 to 2099, ISO dates, identifiers such as SKU-01 or Q1,
    and a name copied whole from a text cell ("Shop 24"). A currency code before the
    digits always makes a figure, and a hyphen between them is a minus: RM-999 is -999.

    Limits: list markers, the 5 in "top 5" and the day in "31 March" are treated as
    figures. So is a code such as RM-01 that no text cell holds, and "10 USD-20 USD"
    reads as 10 and -20. An all-caps label joined to a number by a hyphen (TOTAL-5000)
    looks the same as SKU-01, so it is skipped and not checked. Currency codes are read
    in capitals (and Rp), so "rm999" is skipped as an identifier too. A figure that
    matches the wrong cell still passes: this proves that a value was returned, not that
    the sentence around it is right.
    """
    cells = [found for row in rows for cell in row.values() if (found := _number(cell))]
    values = [value for value, _ in cells]
    # A whole number above 1 is a count or an amount: 12 orders do not back "1200%".
    ratios = [value * 100 for value, whole in cells if not whole or abs(value) <= 1]
    findings: list[CheckFinding] = []
    seen: set[str] = set()
    for figure in _figures(answer_text, rows):
        backing = values + ratios if figure.percent else values
        if figure.text in seen or _backed(figure.value, figure.slack, backing):
            continue
        seen.add(figure.text)
        detail = f"the figure {figure.text} does not trace to any returned value"
        if _backed(-figure.value, figure.slack, backing):
            detail += "; a returned value matches only with the opposite sign"
        findings.append(CheckFinding("unbacked_figure", "block", detail))
    return findings


def _backed(value: Decimal, slack: Decimal, backing: list[Decimal]) -> bool:
    return any(abs(cell - value) <= slack for cell in backing)


def _number(cell: object) -> tuple[Decimal, bool] | None:
    """The cell as (value, came from a whole-number type), or None."""
    if isinstance(cell, bool):
        return None
    if isinstance(cell, Integral):
        return Decimal(int(cell)), True
    if isinstance(cell, str):
        # Decimals often arrive as JSON strings. A leading zero marks a code, not a value.
        text = cell.strip()
        if not _NUMERIC_CELL.fullmatch(text):
            return None
        return Decimal(text.rstrip("%").replace(",", "")), "." not in text
    if isinstance(cell, Decimal):
        value = cell
    elif isinstance(cell, Real):
        value = Decimal(repr(float(cell)))
    else:
        return None
    return (value, False) if value.is_finite() else None


def _figures(text: str, rows: list[dict[str, object]]) -> Iterator[_Figure]:
    skipped = [*_identifier_spans(text), *_row_name_spans(text, rows)]
    skipped += [match.span() for match in _ISO_DATE.finditer(text)]
    for match in _NUMBER.finditer(text):
        start, end = match.span()
        if any(low <= start < high for low, high in skipped):
            continue
        before, after = text[max(0, start - 12) : start], text[end : end + 24]
        currency_at = _currency_start(before)
        minus_after_code = "-" if _CODE_MINUS.search(before) else ""
        sign = minus_after_code or _sign(before) or _sign(before[:currency_at])
        percent = _PERCENT_AFTER.match(after)
        scale = None if percent else _SCALE_AFTER.match(after)
        marked = sign or percent or scale or currency_at is not None or _currency_follows(after)
        if _YEAR.fullmatch(match.group()) and not marked and not _UNIT_LETTER.match(after):
            continue
        value = Decimal(match.group().replace(",", ""))
        slack = Decimal(5).scaleb(int(value.as_tuple().exponent) - 1)
        if scale:
            factor = _SCALES[(scale["word"] or scale["letter"]).lower()]
            value, slack = value * factor, slack * factor
        suffix = percent or scale
        yield _Figure(
            text=sign + match.group() + (suffix.group() if suffix else ""),
            value=-value if sign else value,
            slack=slack,
            percent=percent is not None,
        )


def _currency_start(before: str) -> int | None:
    """Where the currency mark that ends ``before`` starts, if there is one."""
    marked = before.rstrip(_SPACES + _MINUS)
    if marked and unicodedata.category(marked[-1]) == "Sc":
        prefix = re.search(r"(?<![A-Za-z])[A-Z]{1,2}$", marked[:-1])  # US$, S$
        return prefix.start() if prefix else len(marked) - 1
    code = _CODE_BEFORE.search(marked)
    return code.start() if code else None


def _currency_follows(after: str) -> bool:
    """A mark that belongs to this number, not to the next one as in "in 2026 $500"."""
    rest = after.lstrip(_SPACES)
    symbol = bool(rest) and unicodedata.category(rest[0]) == "Sc" and not rest[1:2].isdigit()
    return symbol or _CODE_AFTER.match(after) is not None


def _sign(before: str) -> str:
    """ "-" when a minus sits right here. The hyphen in "10-20" or "Total-5" is not one."""
    if not before or before[-1] not in _MINUS:
        return ""
    previous = before[-2:-1]
    return "" if previous.isalnum() or previous in {"%", ")", "_"} else "-"


def _identifier_spans(text: str) -> Iterator[tuple[int, int]]:
    for match in _IDENTIFIER.finditer(text):
        name, end = match.group(), match.end()
        if not any(char.isdigit() for char in name):
            continue
        if _MONEY.search(name) or _SCIENTIFIC.fullmatch(name):
            continue  # RM500, RM-500 and NET-RM500 are money, 1e6 is a number
        glued = _GLUED_DIGIT.search(name) is not None
        if not glued and name != name.upper():
            continue  # SKU-01 is a code, "Revenue-5000" is a figure
        if version := re.match(r"(?:\.\d+)+", text[end:]):
            if not glued:
                continue
            end += version.end()  # v1.2
        if _NOT_A_CODE.match(text[end:]):
            continue
        yield match.start(), end


def _row_name_spans(text: str, rows: list[dict[str, object]]) -> Iterator[tuple[int, int]]:
    names = {
        cell.strip()
        for row in rows
        for cell in row.values()
        if isinstance(cell, str) and re.search(r"[^\W\d_]", cell) and re.search(r"\d", cell)
    }
    for name in names:
        if name in text:
            pattern = rf"(?<!\w){re.escape(name)}(?!\w|[.,]\d|\s?[{_PERCENT}])"
            yield from (match.span() for match in re.finditer(pattern, text))


# 2. All parts answered


def check_all_parts_answered(
    required_parts: list[str],
    answered_parts: list[str],
    disclosed_omissions: list[str] | None = None,
) -> list[CheckFinding]:
    """Every required part is answered, or its omission is said out loud.

    Labels are compared whole, ignoring case and outer spaces. A disclosed omission is
    a warning, so callers can count complete answers apart from disclosed gaps.
    """
    answered = {_label(part) for part in answered_parts}
    disclosed = {_label(part) for part in disclosed_omissions or []}
    findings: list[CheckFinding] = []
    for key, part in {_label(part): part for part in required_parts}.items():
        if key in answered:
            continue
        if key in disclosed:
            detail = f"the part {part!r} is not answered, and the answer says so"
            findings.append(CheckFinding("disclosed_omission", "warn", detail))
        else:
            detail = f"the part {part!r} is not answered and not disclosed"
            findings.append(CheckFinding("missing_part", "block", detail))
    return findings


def _label(part: str) -> str:
    return part.strip().casefold()


# Shared SQL reading


class _UnreadableSql(Exception):
    """The SQL is not one query that the default dialect can read."""


def _parse_query(sql: str) -> exp.Expression:
    try:
        statements = [
            item for item in parse(sql) if item is not None and not isinstance(item, exp.Semicolon)
        ]
    except (SqlglotError, RecursionError) as exc:
        raise _UnreadableSql from exc
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise _UnreadableSql
    return statements[0]


def _unreadable(severity: Severity) -> CheckFinding:
    return CheckFinding(
        "unparseable_sql", severity, "the SQL cannot be read as one query, so it was not checked"
    )


# 3. No unverified joins

_Table = tuple[str, ...]
_Owner = tuple[Scope, str]


def check_no_unverified_joins(
    sql: str, verified_edges: set[tuple[str, str]], verified_badge: bool
) -> list[CheckFinding]:
    """Every pair of tables the SQL joins is a verified edge.

    Joins are read from ON, USING, NATURAL, WHERE equality, IN, EXISTS and correlated
    subqueries. A join through a CTE or a derived table is traced to the base tables
    its columns come from. Two sources with no condition between them are reported even
    when the pair is verified, because the verified link is not used. A one-row total
    may be cross joined. UNION is not a join.

    An edge may name a table bare or with its schema. A bare name does not match when
    the query reads two tables that share it.

    Limits: edges are table pairs, so the key columns are not checked, and a table
    joined to itself is not an edge. When an unqualified column could come from more
    than one table, every candidate pair must be verified.
    """
    severity: Severity = "block" if verified_badge else "warn"
    try:
        joins = _Joins(_parse_query(sql))
    except (_UnreadableSql, SqlglotError, RecursionError):
        return [_unreadable(severity)]
    if len(joins.tables) < 2:
        return []
    verified = {frozenset((_table_name(a), _table_name(b))) for a, b in verified_edges}
    problems = [
        f"the join between {'.'.join(left)} and {'.'.join(right)} is not a verified edge"
        for left, right in sorted(joins.edges)
        if not any(
            frozenset(pair) in verified
            for pair in product(joins.names_of(left), joins.names_of(right))
        )
    ]
    problems += [f"{name} is joined with no join condition" for name in joins.unconnected]
    code = "unverified_join_unverified_answer"
    if verified_badge:
        code = "unverified_join_in_verified_answer"
    return [CheckFinding(code, severity, text) for text in problems]


def _table_name(name: str) -> _Table:
    return tuple(part.strip().lower() for part in name.split("."))


def _table_of(node: exp.Table) -> _Table:
    if not isinstance(node.this, exp.Identifier):  # a table function such as read_csv(...)
        return (node.this.sql().lower(),)
    return tuple(part.name.lower() for part in node.parts)


@dataclass(frozen=True)
class _Link:
    """Two sources tied by one condition, with the base tables behind each side."""

    left: _Owner
    left_tables: frozenset[_Table]
    right: _Owner
    right_tables: frozenset[_Table]


class _Joins:
    """The table pairs one query joins, and the sources it joins on nothing."""

    def __init__(self, tree: exp.Expression) -> None:
        scopes: list[Scope] = traverse_scope(tree)
        placed = {id(table) for scope in scopes for table in scope.tables}
        if any(id(table) not in placed for table in tree.find_all(exp.Table)):
            raise _UnreadableSql
        self.edges: set[tuple[_Table, _Table]] = set()
        self.unconnected: list[str] = []
        self._cache: dict[Scope, dict[str, exp.Table | Scope]] = {}
        self._parents: dict[_Owner, _Owner] = {}
        self._weak: list[list[_Link]] = []
        self.tables = {
            _table_of(source)
            for scope in scopes
            for source in self._sources(scope).values()
            if isinstance(source, exp.Table)
        }
        for scope in scopes:
            self._read_conditions(scope)
            self._read_memberships(scope)
            self._read_correlation(scope)
        # A weak condition (an inequality in WHERE, say) is usually a filter. It is the
        # join only when nothing stronger ties its two sides.
        for links in self._weak:
            if any(self._root(link.left) != self._root(link.right) for link in links):
                self._add(links)
        for scope in scopes:
            self._find_unconnected(scope)

    def names_of(self, table: _Table) -> list[_Table]:
        """The full name, and each shorter name that no other table in the query shares."""
        names = [table]
        for start in range(1, len(table)):
            short = table[start:]
            if sum(other[-len(short) :] == short for other in self.tables) == 1:
                names.append(short)
        return names

    def _sources(self, scope: Scope) -> dict[str, exp.Table | Scope]:
        """The sources of one SELECT that read at least one table."""
        if scope not in self._cache:
            self._cache[scope] = {
                name: source
                for name, (_, source) in scope.selected_sources.items()
                if _base_tables(source)
            }
        return self._cache[scope]

    def _visible(self, scope: Scope) -> Iterator[Scope]:
        """This scope, then the outer scopes a correlated column may point to."""
        yield scope
        while scope.parent is not None and not (scope.is_cte or scope.is_derived_table):
            scope = scope.parent
            yield scope

    def _owners(self, scope: Scope, column: exp.Column) -> list[_Owner]:
        """The sources this column may come from. More than one means it is ambiguous."""
        visible = list(self._visible(scope))
        wanted = column.table.lower()
        for outer in visible if wanted else []:
            for name in outer.selected_sources:
                if name.lower() == wanted:
                    # An UNNEST or VALUES list is a source but not a table.
                    return [(outer, name)] if name in self._sources(outer) else []
        return [(outer, name) for outer in visible for name in self._sources(outer)]

    def _tables_behind(self, owner: _Owner, column: str) -> frozenset[_Table]:
        scope, name = owner
        return frozenset(self._trace(self._sources(scope)[name], column.lower(), frozenset()))

    def _trace(
        self, source: exp.Table | Scope, column: str, seen: frozenset[tuple[int, str]]
    ) -> set[_Table]:
        """Base tables one output column of a source comes from, or all of them if unsure."""
        everything = _base_tables(source)
        if isinstance(source, exp.Table) or (id(source), column) in seen:
            return everything
        seen |= {(id(source), column)}
        branches = list(_branches(source))
        if not all(isinstance(branch.expression, exp.Select) for branch in branches):
            return everything
        first = branches[0].expression.selects
        outputs = source.outer_columns or [item.alias_or_name for item in first]
        names = [name.lower() for name in outputs]
        if names.count(column) != 1:
            return everything
        found: set[_Table] = set()
        for branch in branches:
            items = branch.expression.selects
            if len(items) != len(names) or any(item.is_star for item in items):
                return everything
            item = items[names.index(column)]
            if item.find(exp.Query):
                return everything
            for inner in _own_columns(item):
                for scope, name in self._owners(branch, inner):
                    found |= self._trace(self._sources(scope)[name], inner.name.lower(), seen)
        return found or everything

    def _links(self, scope: Scope, condition: exp.Expression) -> tuple[list[_Link], bool]:
        """Links between the sources one condition names, and whether any was ambiguous."""
        sides = [(column.name, self._owners(scope, column)) for column in _own_columns(condition)]
        links = [
            _Link(a, self._tables_behind(a, left), b, self._tables_behind(b, right))
            for index, (left, left_owners) in enumerate(sides)
            for right, right_owners in sides[index + 1 :]
            for a, b in product(left_owners, right_owners)
            if a != b
        ]
        return links, any(len(owners) > 1 for _, owners in sides)

    def _read_conditions(self, scope: Scope) -> None:
        names = list(self._sources(scope))
        for join in scope.find_all(exp.Join):
            for condition in _conditions(join.args.get("on")):
                self._add(self._links(scope, condition)[0])
            using = [item.name for item in join.args.get("using") or []]
            if not using and str(join.args.get("method") or "").upper() != "NATURAL":
                continue
            # The shared column may sit in any source to the left of the join.
            right = join.this.alias_or_name
            rights = [right] if right in names else names
            lefts = (names[: names.index(right)] if right in names else names) or names
            for column in using or ["*"]:
                for a, b in product(lefts, rights):
                    if a != b:
                        left_owner, right_owner = (scope, a), (scope, b)
                        left_tables = self._tables_behind(left_owner, column)
                        right_tables = self._tables_behind(right_owner, column)
                        self._add([_Link(left_owner, left_tables, right_owner, right_tables)])
        where = scope.expression.args.get("where")
        for condition in _conditions(where.this if where else None):
            links, ambiguous = self._links(scope, condition)
            if isinstance(condition, (exp.EQ, exp.NullSafeEQ)) and not ambiguous:
                self._add(links)
            else:
                self._weak.append(links)

    def _read_memberships(self, scope: Scope) -> None:
        """``x IN (SELECT y ...)`` and ``x = (SELECT y ...)`` join x to y."""
        for node in scope.walk():
            if isinstance(node, exp.In) and node.args.get("query"):
                outside, query = node.this, node.args["query"]
            elif isinstance(node, (exp.Any, exp.All)) and isinstance(node.parent, exp.Binary):
                binary = node.parent
                outside = binary.left if binary.right is node else binary.right
                query = node.this
            elif isinstance(node, (exp.EQ, exp.NullSafeEQ)):
                outside, query = node.left, node.right
                if isinstance(outside.unnest(), exp.Query):
                    outside, query = query, outside
            else:
                continue
            body = query.unnest()
            if not isinstance(body, exp.Query):
                continue
            inner = [s for s in scope.subquery_scopes if s.expression.unnest() is body]
            if not inner:
                raise _UnreadableSql
            if isinstance(node, exp.EQ) and _is_one_row(inner[0]):
                continue  # compared with one total, not joined to a table
            tables = frozenset(
                table
                for item in body.selects
                for table in self._trace(inner[0], item.alias_or_name.lower(), frozenset())
            )
            for column in _own_columns(outside):
                for owner in self._owners(scope, column):
                    behind = self._tables_behind(owner, column.name)
                    self._add([_Link(owner, behind, (inner[0], ""), tables)])

    def _read_correlation(self, scope: Scope) -> None:
        """A column of an outer query used in here ties the two, however it is used."""
        for column in scope.find_all(exp.Column):
            owners = self._owners(scope, column)
            if len(owners) != 1 or owners[0][0] is scope:
                continue
            behind = self._tables_behind(owners[0], column.name)
            self._weak.append(
                [
                    _Link(owners[0], behind, (scope, name), frozenset(_base_tables(source)))
                    for name, source in self._sources(scope).items()
                ]
            )

    def _add(self, links: Iterable[_Link]) -> None:
        for link in links:
            for left, right in product(link.left_tables, link.right_tables):
                if left != right:
                    self.edges.add((min(left, right), max(left, right)))
            self._merge(link.left, link.right)
            self._lift(link.left, link.right)
            self._lift(link.right, link.left)

    def _lift(self, inner: _Owner, outer: _Owner) -> None:
        """A LATERAL subquery tied to an outer source ties its own alias to it too."""
        scope = inner[0]
        if scope is outer[0] or outer[0] not in list(self._visible(scope)):
            return
        while scope is not outer[0] and scope.parent is not None:
            for name, source in self._sources(scope.parent).items():
                if source is scope:
                    self._merge((scope.parent, name), outer)
            scope = scope.parent

    def _root(self, owner: _Owner) -> _Owner:
        while owner in self._parents:
            owner = self._parents[owner]
        return owner

    def _merge(self, left: _Owner, right: _Owner) -> None:
        a, b = self._root(left), self._root(right)
        if a != b:
            self._parents[a] = b

    def _find_unconnected(self, scope: Scope) -> None:
        groups: set[_Owner] = set()
        for name, source in self._sources(scope).items():
            if isinstance(source, Scope) and _is_one_row(source):
                continue
            root = self._root((scope, name))
            if groups and root not in groups:
                self.unconnected.append(name)
            groups.add(root)
        for child in scope.subquery_scopes:
            holder = child.expression.parent
            while isinstance(holder, (exp.Subquery, exp.Paren)):
                holder = holder.parent
            if not isinstance(holder, exp.Exists):
                continue
            inside = {self._root((s, name)) for s in child.traverse() for name in self._sources(s)}
            outside = {
                self._root((s, name)) for s in self._visible(scope) for name in self._sources(s)
            }
            if inside and outside and not inside & outside:
                self.unconnected.append("an EXISTS subquery")


def _base_tables(source: exp.Table | Scope, seen: set[int] | None = None) -> set[_Table]:
    """Every table a source reads, at any depth."""
    if isinstance(source, exp.Table):
        return {_table_of(source)}
    seen = set() if seen is None else seen
    if id(source) in seen:
        return set()
    seen.add(id(source))
    return {
        table
        for scope in source.traverse()
        for _, inner in scope.selected_sources.values()
        for table in _base_tables(inner, seen)
    }


def _branches(scope: Scope) -> Iterator[Scope]:
    """The SELECTs of a UNION, or the scope itself."""
    # sqlglot 27 and 30 name this list differently.
    parts = getattr(scope, "union_scopes", None) or getattr(scope, "set_operation_scopes", None)
    if not parts:
        yield scope
    for part in parts or []:
        yield from _branches(part)


def _conditions(node: exp.Expression | None) -> Iterator[exp.Expression]:
    """The single comparisons inside AND, OR, NOT and parentheses."""
    if node is None:
        return
    if isinstance(node, (exp.Connector, exp.Not, exp.Paren)):
        for child in node.iter_expressions():
            yield from _conditions(child)
    else:
        yield node


def _own_columns(node: exp.Expression) -> list[exp.Column]:
    """Columns written in this expression, leaving out nested queries."""
    walked = node.walk(prune=lambda item: isinstance(item, exp.Query))
    return [item for item in walked if isinstance(item, exp.Column)]


def _is_one_row(scope: Scope) -> bool:
    """A SELECT of totals with no GROUP BY returns one row, so it cannot multiply rows."""
    select = scope.expression.unnest()
    if not isinstance(select, exp.Select) or select.args.get("group"):
        return False
    return any(
        isinstance(node, exp.AggFunc) and node.find_ancestor(exp.Window, exp.Query) is select
        for item in select.selects
        for node in item.walk(prune=lambda part: isinstance(part, exp.Query))
    )


# 4. Dates

_TICK = timedelta(microseconds=1)
_NEGATED = {"<": ">=", "<=": ">", ">": "<=", ">=": "<"}
_MIRRORED = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "=": "="}
_OPERATORS: dict[type[exp.Expression], str] = {
    exp.LT: "<",
    exp.LTE: "<=",
    exp.GT: ">",
    exp.GTE: ">=",
    exp.EQ: "=",
    exp.NullSafeEQ: "=",
    exp.Like: "=",
}
_DATE_PART_NAMES = {"date_part", "datepart"}
_YEAR_PARTS = {"year", "years", "isoyear", "y", "yr", "yrs", "yy", "yyyy"}
_DATE_TEXT = re.compile(
    r"(\d{4})(?:-?(0[1-9]|1[0-2])(?:-?(0[1-9]|[12]\d|3[01])"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?)?)?"
)


@dataclass(frozen=True)
class _Span:
    """The time one date literal covers: a whole year, a month, a day or an instant."""

    start: datetime
    unit: Literal["year", "month", "day", "instant"]

    @property
    def last(self) -> datetime:
        if self.unit == "instant":
            return self.start
        month = 12 if self.unit == "year" else self.start.month
        day = self.start.day
        if self.unit != "day":
            day = calendar.monthrange(self.start.year, month)[1]
        return datetime(self.start.year, month, day, 23, 59, 59, 999999)


@dataclass(frozen=True)
class _Bound:
    """One row filter, read as ``tested operator span``."""

    operator: str
    span: _Span
    tested: exp.Expression


def check_as_of_date_handling(
    sql: str, as_of_date: str | None = None, period_year: int | None = None
) -> list[CheckFinding]:
    """The SQL respects the period or the snapshot date the caller holds.

    With only ``period_year``, a row filter must name that year and let its rows in:
    ``d < '2026-01-01'`` names 2026 but shuts it out. With ``as_of_date`` the year bound
    is not required, and no upper cutoff may fall after that day. ``d < '2026-04-01'``
    ends on 31 March, so it is fine for an as-of date of 2026-03-31.

    Raises ValueError when ``as_of_date`` is not an ISO date.

    Limits: only literal dates are read, in place, with simple interval arithmetic. A
    cutoff from CURRENT_DATE or a parameter cannot be judged and is not reported. A year
    kept in a CTE of parameters counts as missing. A plain year such as 2026 counts for
    any compared column in the year check, and only for a year extract (YEAR, EXTRACT,
    DATE_PART or DATEPART) in the cutoff check, so ``quantity <= 2050`` is not taken for
    a date. A year made with a text format, such as STRFTIME, is not seen as an extract.
    """
    if as_of_date is None and period_year is None:
        return []
    as_of = datetime.fromisoformat(as_of_date).date() if as_of_date is not None else None
    try:
        bounds = list(_bounds(_parse_query(sql)))
    except (_UnreadableSql, RecursionError):
        return [_unreadable("block")]
    if as_of is not None:
        late = {day for bound in bounds if (day := _cutoff_day(bound)) and day > as_of}
        return [
            CheckFinding(
                "cutoff_after_as_of_date",
                "block",
                f"the SQL reads up to {day}, after the as-of date {as_of}",
            )
            for day in sorted(late)
        ]
    if period_year is None or any(_bounds_year(bound, period_year) for bound in bounds):
        return []
    detail = f"no row filter in the SQL is bound to the year {period_year}"
    return [CheckFinding("missing_period_year_bound", "block", detail)]


def _bounds_year(bound: _Bound, year: int) -> bool:
    whole = _Span(datetime(year, 1, 1), "year")
    if bound.operator == ">" and whole.start - bound.span.last == _TICK:
        return True  # d > '2025-12-31' starts 2026
    if bound.span.start.year != year:
        return False
    if bound.operator == "<":
        return bound.span.start > whole.start
    return bound.operator != ">" or bound.span.last < whole.last


def _cutoff_day(bound: _Bound) -> date | None:
    """The last day an upper bound lets in, or None when this is not a date cutoff.

    For a whole month or year this is its first day: a March period does not overshoot
    an as-of date in the middle of March.
    """
    span = bound.span
    if bound.operator not in {"<", "<=", "="}:
        return None
    if span.unit == "year" and not _has_year_extract(bound.tested):
        return None
    if bound.operator != "<":
        return span.start.date()
    if span.start == datetime.min:
        return None
    before = (span.start - _TICK).date()
    if span.unit == "year":
        return before.replace(month=1, day=1)
    return before.replace(day=1) if span.unit == "month" else before


def _has_year_extract(tested: exp.Expression) -> bool:
    if tested.find(exp.Year, exp.Extract):
        return True
    # The default dialect leaves DATE_PART('year', d) and DATEPART(year, d) as plain calls.
    return any(
        call.name.lower() in _DATE_PART_NAMES
        and bool(call.expressions)
        and call.expressions[0].name.lower() in _YEAR_PARTS
        for call in tested.find_all(exp.Anonymous)
    )


def _bounds(tree: exp.Expression) -> Iterator[_Bound]:
    for node in tree.find_all(exp.Predicate):
        if not _filters_rows(node):
            continue
        for operator, tested, value in _comparisons(node):
            if not tested.find(exp.Column) or value.find(exp.Column):
                continue
            actual = _NEGATED.get(operator) if _is_negated(node) else operator
            span = _span(value)
            if actual and span:
                yield _Bound(actual, span, tested)


def _comparisons(
    node: exp.Expression,
) -> Iterator[tuple[str, exp.Expression, exp.Expression]]:
    """Each test as (operator, column side, value side)."""
    if isinstance(node, exp.Between):
        if not _is_negated(node):
            yield ">=", node.this, node.args["low"]
            yield "<=", node.this, node.args["high"]
    elif isinstance(node, exp.In):
        for item in node.expressions:
            yield "=", node.this, item
    elif operator := _OPERATORS.get(type(node)):
        if node.this.find(exp.Column):
            yield operator, node.this, node.expression
        else:
            yield _MIRRORED[operator], node.expression, node.this


def _filters_rows(node: exp.Expression) -> bool:
    """In WHERE, HAVING, QUALIFY or ON, or inside an aggregate. Not a plain output column."""
    found = node.find_ancestor(exp.Where, exp.Having, exp.Qualify, exp.Join, exp.AggFunc, exp.Query)
    return found is not None and not isinstance(found, exp.Query)


def _is_negated(node: exp.Expression) -> bool:
    negated = False
    parent = node.parent
    while isinstance(parent, (exp.Connector, exp.Not, exp.Paren)):
        negated ^= isinstance(parent, exp.Not)
        parent = parent.parent
    return negated


def _span(value: exp.Expression) -> _Span | None:
    """The date a value without columns stands for."""
    value = value.unnest()
    try:
        if isinstance(value, (exp.Add, exp.Sub, exp.DateAdd, exp.DateSub)):
            base = _span(value.this)
            sign = 1 if isinstance(value, (exp.Add, exp.DateAdd)) else -1
            return _shift(base, value, sign) if base else None
        literals = list(value.find_all(exp.Literal))
        if len(literals) == 3 and all(item.is_int for item in literals):
            year, month, day = (int(item.name) for item in literals)  # MAKE_DATE(2026, 3, 31)
            return _Span(datetime(year, month, day), "day")
        spans = (_literal_span(item) for item in literals)
        return next((span for span in spans if span), None)
    except (ValueError, OverflowError):
        return None


def _literal_span(literal: exp.Literal) -> _Span | None:
    match = _DATE_TEXT.fullmatch(literal.name.strip().rstrip("%").rstrip("-"))
    if not match or (not literal.is_string and not 1900 <= int(match[1]) <= 2099):
        return None
    month, day = match[2], match[3]
    start = datetime(int(match[1]), int(month or 1), int(day or 1))
    if match[4]:
        clock = timedelta(hours=int(match[4]), minutes=int(match[5]), seconds=int(match[6] or 0))
        return _Span(start + clock, "instant")
    return _Span(start, "day" if day else "month" if month else "year")


def _shift(base: _Span, value: exp.Expression, sign: int) -> _Span | None:
    amount, unit = value.expression, value.args.get("unit")
    if isinstance(amount, exp.Interval):
        amount, unit = amount.this, amount.args.get("unit")
    if amount is None or unit is None or not re.fullmatch(r"-?\d+", amount.name):
        return None
    count = sign * int(amount.name)
    name = unit.name.upper().rstrip("S")
    if days := {"DAY": 1, "WEEK": 7}.get(name):
        return _Span(base.start + timedelta(days=days * count), base.unit)
    if not (months := {"MONTH": 1, "QUARTER": 3, "YEAR": 12}.get(name)):
        return None
    index = base.start.year * 12 + base.start.month - 1 + months * count
    year, month = index // 12, index % 12 + 1
    day = min(base.start.day, calendar.monthrange(year, month)[1])
    return _Span(base.start.replace(year=year, month=month, day=day), base.unit)


# 5. All checks together


def run_answer_checks(
    answer_text: str,
    rows: list[dict[str, object]],
    sql: str | None,
    *,
    required_parts: Sequence[str] = (),
    answered_parts: Sequence[str] = (),
    disclosed_omissions: Sequence[str] | None = None,
    verified_edges: Collection[tuple[str, str]] = (),
    verified_badge: bool = False,
    as_of_date: str | None = None,
    period_year: int | None = None,
) -> CheckReport:
    """Run the four checks. ``passed`` is True when no finding blocks.

    ``sql`` has no default: pass None on purpose when no query ran, and the two SQL
    checks are skipped. No verified edges means no join is verified.
    """
    findings = check_numbers_backed_by_rows(answer_text, rows)
    findings += check_all_parts_answered(
        list(required_parts), list(answered_parts), list(disclosed_omissions or [])
    )
    if sql is not None:
        findings += check_no_unverified_joins(sql, set(verified_edges), verified_badge)
        findings += check_as_of_date_handling(sql, as_of_date, period_year)
    return CheckReport(all(item.severity != "block" for item in findings), findings)
