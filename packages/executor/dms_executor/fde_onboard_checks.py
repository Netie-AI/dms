"""The checks an onboarding proposal passes before it is stored (dms#541).

A proposed question is model SQL: ``question_reason`` runs every check and then the
statement, and any check that cannot finish drops it. A value mapping is grouped here
from the data, and ``outgoing`` is what of a group may leave: masks, shapes and counts.
Nothing in this module calls a model.
"""

from __future__ import annotations

import json
import re
import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from itertools import groupby
from pathlib import Path
from typing import Any

from dms_core import pii
from dms_core.control_plane import onto_data
from dms_core.pii import fail_closed_mask_payload
from sqlglot import exp, parse, parse_one

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.generative_ask import validate_compiled_sql
from dms_executor.lake_registry import SERVING_ERRORS
from dms_executor.onto_propose import _ident, _relation
from dms_executor.personal_output import SAMPLE, UNKNOWN, Judge, _bare_main
from dms_executor.plain_path import clear_kept_sql
from dms_executor.space_ontology import PROVENANCE_COLUMNS
from dms_executor.sql_currency import served_column_sources
from dms_executor.stated_values import fold_key
from dms_executor.verified_queries import _json_rows, replay_join_reason

CHECK_TIMEOUT_S = 10.0
MAX_ROWS = 50
_MIN_DISTINCT, _MAX_DISTINCT = 2, 200

# Rule 12: the model saw no value. A constant passes only as a number that shapes the
# output (an allowlist), and never anywhere that picks rows.
_CONSTANTS = (
    exp.Literal,
    exp.Boolean,
    exp.RawString,
    exp.National,
    exp.HexString,
    exp.BitString,
    exp.ByteString,
    exp.UnicodeString,
    exp.Heredoc,
)
_NUMBER_PARENTS = (
    exp.Limit,
    exp.Round,
    exp.Mul,
    exp.Div,
    exp.Nullif,
    exp.Coalesce,
    exp.DataTypeParam,
    exp.Ordered,
    exp.Group,
    exp.Count,
)
_SCALES = (exp.Mul, exp.Div, exp.Coalesce, exp.Round)
_ROW_PICKERS = (
    exp.Predicate,
    exp.Where,
    exp.Having,
    exp.Qualify,
    exp.Filter,
    exp.Join,
    exp.Case,
    exp.If,
)

_DATE_PARTS = (
    exp.Extract,
    exp.Year,
    exp.Quarter,
    exp.Month,
    exp.Monthname,
    exp.Week,
    exp.WeekOfYear,
    exp.Day,
    exp.DayOfMonth,
    exp.DayOfWeek,
    exp.DayOfWeekIso,
    exp.DayOfYear,
    exp.Hour,
    exp.TimestampTrunc,
    exp.DateTrunc,
    exp.LastDay,
    exp.Date,
)
# The functions a draft may call. Each does bounded work per row and reads the row: a call
# that builds long text cannot be interrupted, a clock changes the answer by the day, and
# FIRST_VALUE or ARG_MAX names one winner of a tie.
_FUNCTIONS = (
    *_DATE_PARTS,
    exp.DateDiff,
    exp.Count,
    exp.CountIf,
    exp.ApproxDistinct,
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
    exp.Median,
    exp.Stddev,
    exp.StddevSamp,
    exp.StddevPop,
    exp.Variance,
    exp.VariancePop,
    exp.LogicalAnd,
    exp.LogicalOr,
    exp.Rank,
    exp.DenseRank,
    exp.PercentRank,
    exp.CumeDist,
    exp.Lag,
    exp.Lead,
    exp.Round,
    exp.Floor,
    exp.Ceil,
    exp.Abs,
    exp.Greatest,
    exp.Least,
    exp.Coalesce,
    exp.Nullif,
    exp.Cast,
    exp.Case,
    exp.If,
    exp.Connector,
    exp.Exists,
    exp.Lower,
    exp.Upper,
    exp.Trim,
    exp.Length,
    exp.MD5,
)
# What one side of a comparison may be built from: the row's own cells. Arithmetic there can
# make a constant (qty / qty). An aggregate or a subquery is not looked into.
_OPERANDS = (
    *_DATE_PARTS,
    exp.Column,
    exp.Identifier,
    exp.Paren,
    exp.Null,
    exp.Cast,
    exp.DataType,
    exp.DataTypeParam,
    exp.Var,
    exp.Lower,
    exp.Upper,
    exp.Trim,
)

_CODE = re.compile(r"([a-z_]+)(?::([A-Za-z_]+)(?=$|\s))?")
_DETAILED = frozenset({"unverified_join", "repeated_input", "hostile_sql", "explain"})


def _code(why: str) -> str:
    """The refusal code alone. A reason's sentence can name tables, columns or values."""
    match = _CODE.match(why)
    if not match:
        return "refused"
    head, tail = match.groups()
    return f"{head}:{tail}" if tail and head in _DETAILED else head


def _unit(parent: exp.Expression, number: str) -> bool:
    """A number that changes how a value is written, not what it says: 0 for a missing
    value, else a power of ten. 1.06 is a rate, and no rate is in the data."""
    if isinstance(parent, exp.Coalesce):
        return Decimal(number) == 0
    _sign, digits, exponent = Decimal(number).normalize().as_tuple()
    return digits == (1,) and int(exponent) >= 0


def _divides(node: exp.Expression) -> bool:
    """``node`` is what a division divides by."""
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    return isinstance(node.parent, exp.Div) and node.arg_key == "expression"


def _literal(root: exp.Expression) -> bool:
    carried: set[str] = set()
    groups = bool(root.args.get("group") or root.args.get("distinct"))
    for node in root.find_all(*_CONSTANTS):
        parent = node.parent
        if (
            not isinstance(node, exp.Literal)
            or node.is_string
            or not isinstance(parent, _NUMBER_PARENTS)
            or node.find_ancestor(*_ROW_PICKERS)
        ):
            return True
        if isinstance(parent, exp.Nullif) and not (
            # NULLIF is a comparison. Only the zero divide guard passes, and not in a COUNT.
            node.this == "0" and _divides(parent) and not node.find_ancestor(exp.Count)
        ):
            return True
        if isinstance(parent, _SCALES) and node.arg_key != "decimals":
            # The number is part of a value: only an output of the outermost SELECT may hold it.
            top: exp.Expression = node
            while top.parent is not None and not isinstance(top.parent, exp.Query):
                top = top.parent
            if (
                top.parent is not root
                or not _unit(parent, node.this)
                or node.find_ancestor(exp.Count)
                # A group key holds no aggregate. There the number picks the group.
                or (groups and not top.find(exp.AggFunc))
            ):
                return True
            carried.add(top.alias.casefold())
    # DuckDB lets a filter read an output by its alias, bare or as ``alias.v``, so only
    # ORDER BY may. A name that belongs to a table of the statement is that table's.
    sources = {s.alias_or_name.casefold() for s in root.find_all(exp.Table, exp.Subquery, exp.CTE)}
    return any(
        col.name.casefold() in carried
        and col.table.casefold() not in sources - {"alias"}
        and not isinstance(col.parent, exp.Ordered)
        for col in root.find_all(exp.Column)
    )


def _computed(root: exp.Expression) -> bool:
    """A comparison with a side that is not the row's own cell, an aggregate or a subquery."""

    def plain(side: exp.Expression) -> bool:
        if isinstance(side, (exp.Query, exp.AggFunc, exp.Window)):
            return True
        return isinstance(side, _OPERANDS) and all(map(plain, side.iter_expressions()))

    return any(
        not plain(side) for node in root.find_all(exp.Predicate) for side in node.iter_expressions()
    )


def _unlisted(root: exp.Expression) -> bool:
    return any(
        not isinstance(node, _FUNCTIONS)
        and not (isinstance(node, exp.Anonymous) and node.name.casefold() == "dayname")
        for node in root.find_all(exp.Func, exp.DPipe)
    )


def _marks(space_id: str, tables: Iterable[str]) -> set[tuple[str, str]] | None:
    """The (table, column) pairs a steward marked personal, or None when they cannot be read.

    A mark may name ``table.column`` in one string, and a column name may itself hold a dot,
    so the split is found against ``tables``. A mark with its own table and column that fits
    none of them is about another table. Any other mark that fits none is for any table.
    """
    known = [_bare_main(table) for table in tables]
    out: set[tuple[str, str]] = set()
    try:
        for row in onto_data.approved_items(space_id):
            if row.get("kind") != "pii":
                continue
            payload = row["payload"]
            column = str(payload.get("column") or "").strip().casefold()
            name = column or str(payload.get("name") or "").strip().casefold()
            table = str(payload.get("table") or payload.get("relation") or "").casefold()
            table = ".".join(part.strip(' "') for part in table.split("."))
            if not name:
                continue
            plain = ".".join(part.strip(' "') for part in name.split("."))
            named = {f"{table}.{name}"} if table else set()
            if not table or "." in name:
                named |= {name, plain}
            found = {
                (held, full.removeprefix(head))
                for held in known
                for parts in (held.split("."),)
                for head in (".".join(parts[i:]) + "." for i in range(len(parts)))
                for full in map(_bare_main, named)
                if full.startswith(head)
            }
            if not found and table and column:
                # another spelling of the table: its last part decides
                last = table.rsplit(".", 1)[-1]
                found = {(held, column) for held in known if held.rsplit(".", 1)[-1] == last}
            elif not found:
                tails = plain.split(".")
                found = {("", ".".join(tails[i:])) for i in range(len(tails))}
            out |= found
    except Exception:  # noqa: BLE001 - the caller treats every column as personal
        return None
    return out


# ``dms_core.pii`` reads names in lower snake case, and a sheet header lands as written:
# ``Full Name``, ``D.O.B.``, ``InvoiceDate``. The first pattern is birth, spelled as it is found.
_BIRTH = re.compile(
    r"birth(?!s)|lahir|(?:^|_)(?:dob|born|bday|b_day)(?:_|$)|(?:dob|born|b)(?:date|dt)$"
    r"|(?:^|_)(?:b|bd|dob|born)_(?:date|dt)$"
)
_DATE = re.compile(r"date$|(?:^|_)dt$")
_TIME_OF_DAY = re.compile(r"[ T]\d{1,2}:\d{2}.*$")
_WORD_DATES = ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%d %b %y")
_NUMBER_DATES = ("%d %m %Y", "%m %d %Y", "%Y %m %d")
_SLASH_DATES = ("%d/%m/%y", "%m/%d/%y")


def _name(column: str) -> str:
    """The column name as the PII classifier reads it: ``dob``, ``event_date`` or snake case."""
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", column.strip())
    name = re.sub(r"[\W_]+", "_", name).strip("_").lower()
    name = re.sub(r"(?:^|(?<=_))([a-z])_([a-z])_([a-z])(?=_|$)", r"\1\2\3", name)  # D.O.B.
    if _BIRTH.search(name):
        return "dob"
    return "event_date" if _DATE.search(name) else name


def _is_date(value: object) -> bool:
    """A whole value that is one calendar date, typed or written. A code such as a tariff
    number (``8471.30.90``) has no such month or year."""
    if not isinstance(value, str) or pii._cell_is_date(value):
        return pii._cell_is_date(value)
    text = _TIME_OF_DAY.sub("", value.strip())
    words = " ".join(re.split(r"[-/., ]+", text))
    for given, forms in ((words, _WORD_DATES + _NUMBER_DATES), (text, _SLASH_DATES)):
        for form in forms:
            try:
                return 1900 <= datetime.strptime(given, form).year <= 2100
            except ValueError:
                continue
    return False


def _mask_sources(statement: str) -> dict[str, frozenset[str]]:
    """The mask's lineage, with a column whose name says date spelled as the mask reads it."""

    def spelled(source: str) -> str:
        table, _, column = source.rpartition(".")
        return f"{table}.event_date" if _name(column.strip('"`')) == "event_date" else source

    return {
        name: frozenset(map(spelled, found))
        for name, found in served_column_sources(statement).items()
    }


class _Strict(Judge):
    """The ask path's judge, for any spelling of a name and for dates in any table.

    The judge calls whole dates birth dates only in a table it knows to be about people, by
    an English name, and only when every value is a date. Here half of them is enough, in
    any table, unless the column's name says date.
    """

    def kind(self, table: str, column: str, *, read: bool) -> str | None:
        # The judge leaves pay to a rule of the ask path (``pay_totals``) that does not run
        # here, so pay is personal like the rest.
        found = super().kind(table, column, read=read)
        if found is None and not self.cleared(table, column):
            # a word such as "package" is pay only beside an employee column
            names = [_name(c) for c in self.columns.get(table, ())]
            if _name(column) in pii.pay_columns(table.rsplit(".", 1)[-1], names):
                return UNKNOWN
        return UNKNOWN if found == "pay" else found

    def _kind_from_data(self, table: str, column: str) -> str | None:
        name = _name(column)
        named = pii.classify_column(name, (), table=table)
        if named == "account" and not re.search(r"bank|iban", name):
            named = None  # ``G/L Account No.`` is a ledger account
        found = named or super()._kind_from_data(table, column)
        if found not in (None, "dob") or named:
            return found
        if pii._typed_date_column(name):
            return None
        col = _ident(column)
        try:
            got = self.run(
                f"SELECT DISTINCT {col} FROM {_relation(table)} "
                f"WHERE {col} IS NOT NULL LIMIT {SAMPLE}"
            )
        except Exception:  # noqa: BLE001 - an unread column is not known to be clear
            return UNKNOWN
        # the judge lets a passport shape through in a code column, as an airway bill is one
        if re.search(r"passport|travel_doc|document", name) and (
            pii.classify_column("value", [row[0] for row in got]) == "passport"
        ):
            return "passport"
        dates = sum(_is_date(value) for (value,) in got)
        return "dob" if dates and dates * 2 >= len(got) else found


def _judge(con: Any, tables: Sequence[str], space_id: str) -> Judge:
    """The ask path's own judge of personal data, over every column of ``tables``."""
    columns: dict[str, Any] = {}
    for table in tables:
        try:
            found = con.execute(f"DESCRIBE SELECT * FROM {_relation(table)}").fetchall()
        except SERVING_ERRORS:
            raise
        except Exception:  # noqa: BLE001 - an unread table is unknown, and so personal
            continue
        columns[table] = {"name": table, "columns": [{"name": str(row[0])} for row in found]}
    judge = _Strict(
        columns,
        run=lambda sql: con.execute(sql).fetchall(),
        dialect=SERVING_DIALECT,
        space_id=space_id,
    )
    judge.granted = set()  # rows go to the pack, not to one person with a column grant
    marks = _marks(space_id, tables)
    judge.marks_read = judge.marks_read and marks is not None
    judge.marked = marks or set()
    return judge


def _whole_row(root: exp.Expression, columns: Mapping[str, Sequence[str]]) -> bool:
    """A table named where a column goes (``SELECT o FROM orders o``) is every column at once."""
    outputs = {
        q.alias_or_name.casefold(): {n.casefold() for n in q.this.named_selects}
        for q in root.find_all(exp.Subquery, exp.CTE)
        if isinstance(q.this, exp.Query)
    }
    stored = {_bare_main(name): {c.casefold() for c in cols} for name, cols in columns.items()}
    for col in root.find_all(exp.Column):
        query = col.find_ancestor(exp.Select)
        if col.table or query is None:
            continue
        start = query.args.get("from") or query.args.get("from_")
        joined = [start, *(query.args.get("joins") or [])]
        sources = {
            s.this.alias_or_name.casefold(): s.this
            for s in joined
            if s is not None and isinstance(s.this, exp.Expression)
        }
        has: set[str] = set()
        for name, source in sources.items():
            table = (
                _bare_main(f"{source.db}.{source.name}".strip("."))
                if isinstance(source, exp.Table)
                else ""
            )
            bare = source.name.casefold() if table else name
            has |= stored.get(table, outputs.get(bare, set()))
        if col.name.casefold() in sources and col.name.casefold() not in has:
            return True
    return False


def _personal(statement: str, *, space_id: str, warehouse: Path, grantable: set[str]) -> bool:
    """True when an output or a use tells something personal, or that cannot be settled."""
    if len({table.rsplit(".", 1)[-1].casefold() for table in grantable}) != len(grantable):
        return True
    con = connect_serving(warehouse)
    try:
        judge = _judge(con, sorted(grantable), space_id)
        found = judge.judge(statement)
    finally:
        con.close()
    if _whole_row(parse_one(statement, read=SERVING_DIALECT), judge.columns):
        return True
    if not found.known_tables or found.untraced or found.refused is not None:
        return True
    return found.withheld is None or any(found.withheld)


def _run(warehouse: Path, statement: str) -> tuple[str | None, list[dict[str, Any]]]:
    """(code, rows) of one bounded run."""
    con = connect_serving(warehouse)
    fired = threading.Event()

    def stop() -> None:
        fired.set()
        con.interrupt()

    timer = threading.Timer(CHECK_TIMEOUT_S, stop)
    timer.daemon = True
    timer.start()
    try:
        cur = con.execute(statement)
        columns = [str(c[0]) for c in (cur.description or [])]
        got = cur.fetchmany(MAX_ROWS + 1)
    except Exception as exc:  # noqa: BLE001
        # Our interrupt surfaces as ServingDeadlineExceeded, so ask the timer first.
        if fired.is_set():
            return "execution_timeout", []
        if isinstance(exc, SERVING_ERRORS):
            raise
        return "execution_error", []
    finally:
        timer.cancel()
        timer.join()
        con.close()
    if fired.is_set():
        return "execution_timeout", []
    return None, [dict(zip(columns, row, strict=True)) for row in got]


def _digits(rows: list[dict[str, Any]], keep: int) -> list[dict[str, Any]]:
    """Each float to ``keep`` digits: a parallel sum differs in the last ones on every run."""
    return [
        {k: float(f"{v:.{keep}g}") if isinstance(v, float) else v for k, v in row.items()}
        for row in rows
    ]


def _bag(rows: list[dict[str, Any]]) -> Counter[str]:
    return Counter(map(repr, _digits(rows, 12)))


def _tie_orders(statement: str, width: int) -> list[str] | None:
    """The statement with each LIMIT's ties broken upward, then downward, by its outputs.

    Different rows mean the LIMIT cut through a tie. An empty list has no LIMIT, and None
    could not be told: a ``*`` under an inner LIMIT.
    """
    out = []
    for desc in (False, True):
        root = parse_one(statement, read=SERVING_DIALECT)
        for query in list(root.find_all(exp.Query)):
            if query.args.get("limit") is None:
                continue
            count = width if query is root else len(query.selects)
            if query is not root and query.is_star:
                return None
            for at in range(1, count + 1):
                key = exp.Ordered(this=exp.Literal.number(at), desc=desc)
                query.args["order"].append("expressions", key)
        out.append(root.sql(dialect=SERVING_DIALECT))
    return out if out[0] != out[1] else []


def question_reason(
    sql: str, *, space_id: str, warehouse: Path, grantable: set[str]
) -> tuple[str | None, str, list[dict[str, Any]]]:
    """(drop code or None, statement that ran, its rows). First failure wins."""
    statement = sql
    try:
        try:
            roots = [root for root in parse(sql, read=SERVING_DIALECT) if root is not None]
        except Exception:  # noqa: BLE001 - unparsed is not one SELECT
            roots = []
        if len(roots) != 1 or not isinstance(roots[0], exp.Query):
            return "not_one_select", statement, []
        if _literal(roots[0]):
            return "literal_value", statement, []
        if roots[0].find(exp.Rand):
            return "unstable_result", statement, []
        if _unlisted(roots[0]):
            return "unsupported_function", statement, []
        if _computed(roots[0]):
            return "computed_comparison", statement, []
        if any(col.name.casefold() in PROVENANCE_COLUMNS for col in roots[0].find_all(exp.Column)):
            return "provenance_column", statement, []
        if any(
            q.args.get("limit") is not None and q.args.get("order") is None
            for q in roots[0].find_all(exp.Query)
        ):
            return "unordered_limit", statement, []
        if any(d.args.get("on") is not None for d in roots[0].find_all(exp.Distinct)):
            return "tie_at_limit", statement, []  # DISTINCT ON keeps one row of a tie
        why = validate_compiled_sql(
            sql, grantable=grantable, warehouse=warehouse, dialect=SERVING_DIALECT
        )
        if why:
            return _code(why), statement, []
        statement, why = clear_kept_sql(
            sql,
            warehouse=warehouse,
            grantable=grantable,
            dialect=SERVING_DIALECT,
            space_id=space_id,
            lookup_names=False,
        )
        # Rule 16 on the statement that runs: clear_kept_sql also accepts inferred keys.
        # Its reason is named first, so a parent-side total reads unverified_join:fan_trap.
        why = (
            replay_join_reason(
                statement, space_id=space_id, warehouse=warehouse, grantable=grantable
            )
            or why
        )
        if why:
            return _code(why), statement, []
        if _personal(statement, space_id=space_id, warehouse=warehouse, grantable=grantable):
            return "personal_output", statement, []
        code, rows = _run(warehouse, statement)
        if code:
            return code, statement, []
        if not rows:
            return "no_rows", statement, []
        if len(rows) > MAX_ROWS:
            return "too_many_rows", statement, []
        if any(name.casefold() in PROVENANCE_COLUMNS for name in rows[0]):
            return "provenance_column", statement, []  # read through a star
        if all(value is None for row in rows for value in row.values()):
            return "no_value", statement, []
        orders = _tie_orders(statement, len(rows[0]))
        if orders is None:
            return "tie_at_limit", statement, []
        bags = []
        for sql_again in orders or [statement]:
            code, again = _run(warehouse, sql_again)
            if code:
                return code, statement, []
            bags.append(_bag(again))
        if bags[0] != bags[-1]:
            return "tie_at_limit", statement, []
        if _bag(rows) != bags[0]:
            return "unstable_result", statement, []
        rows = _json_rows(_digits(rows, 15))
        masked = fail_closed_mask_payload(
            text="",
            rows=rows,
            values=[],
            sources=[],
            column_sources=_mask_sources(statement),
        )
        if "DMSMASK_" in json.dumps(masked["rows"], default=str):
            return "personal_output", statement, []
    except SERVING_ERRORS:
        raise
    except Exception:  # noqa: BLE001 - a check that cannot finish drops the question
        return "execution_error", statement, []
    return None, statement, rows


# --- value mappings ----------------------------------------------------------


def _shape(value: str) -> str:
    """Run-length character classes: ``Kuala Lumpur`` is ``U1L4S1U1L5``."""

    def kind(c: str) -> str:
        if c.isdigit():
            return "D"
        if c.isspace():
            return "S"
        return "U" if c.isupper() else "L" if c.isalpha() else "P"

    return "".join(f"{k}{len(list(run))}" for k, run in groupby(value, kind))[:60]


def _group(values: list[str]) -> list[tuple[list[str], list[str]]]:
    """(spellings, folds) for each set of stored values that may name one thing.

    ``spelling`` is one ``fold_key``. ``initials`` is the first letters of a longer
    value. ``affix`` is a longer value without a first or last word others share.
    """
    home: dict[str, set[str]] = {}
    for v in values:
        home.setdefault(fold_key(v), set()).add(v)
    words = {v: [w for w in re.split(r"[\s\-_/.]+", v.strip().lower()) if w] for v in values}
    heads = Counter(w[0] for w in words.values() if len(w) > 1)
    tails = Counter(w[-1] for w in words.values() if len(w) > 1)
    folds = {k: ({"spelling"} if len(m) > 1 else set()) for k, m in home.items()}
    for v, w in words.items():
        if len(w) < 2:
            continue
        short = [("initials", "".join(x[0] for x in w))]
        if heads[w[0]] > 1:
            short.append(("affix", "".join(w[1:])))
        if tails[w[-1]] > 1:
            short.append(("affix", "".join(w[:-1])))
        for name, key in short:
            a = fold_key(v)
            if len(key) < 2 or key not in home or home[key] is home[a]:
                continue
            joined = home[a] | home[key]
            why = folds[a] | folds[key] | {name}
            for k in [k for k, m in home.items() if m is home[a] or m is home[key]]:
                home[k] = joined
                folds[k] = why
    out: list[tuple[list[str], list[str]]] = []
    done: set[int] = set()
    for k, members in home.items():
        if len(members) > 1 and id(members) not in done:
            done.add(id(members))
            out.append((sorted(members), sorted(folds[k])))
    return sorted(out)


def value_groups(con: Any, context: Mapping[str, Any], *, space_id: str) -> list[dict[str, Any]]:
    """Raw groups with their stored values. They stay in process memory.

    Only ``initials`` and ``affix`` groups: spelling-only variants are handled at ask
    time already. A column that is personal, or cannot be read, gives none.
    """
    tables = context.get("tables") or []
    judge = _judge(con, [str(t["table"]) for t in tables], space_id)
    out: list[dict[str, Any]] = []
    for table in tables:
        name = str(table["table"])
        for column in table["columns"]:
            col = str(column["name"])
            if (
                column["type"] != "VARCHAR"
                or not _MIN_DISTINCT <= column["distinct"] <= _MAX_DISTINCT
                or col in PROVENANCE_COLUMNS
                or judge.kind(name, col, read=True) is not None
            ):
                continue
            q = _ident(col)
            try:
                counts = {
                    str(value): int(n)
                    for value, n in con.execute(
                        f"SELECT {q}, COUNT(*) FROM {_relation(name)} "
                        f"WHERE {q} IS NOT NULL GROUP BY 1 ORDER BY 1"
                    ).fetchall()
                }
            except SERVING_ERRORS:
                raise
            except Exception:  # noqa: BLE001 - unread is personal
                continue
            for spellings, folds in _group(list(counts)):
                if not {"initials", "affix"} & set(folds):
                    continue
                ordered = sorted(spellings, key=lambda v: (-counts[v], v))
                out.append(
                    {
                        "group_id": f"g{len(out) + 1:03d}",
                        "table": name,
                        "column": col,
                        "folds": folds,
                        "members": [
                            {
                                "mask": f"V{i:02d}",
                                "shape": _shape(v),
                                "rows": counts[v],
                                "value": v,
                            }
                            for i, v in enumerate(ordered, 1)
                        ],
                    }
                )
    return out


def outgoing(group: Mapping[str, Any]) -> dict[str, Any]:
    """The group as the model sees it: masks, shapes and counts, never a value."""
    members = [{k: v for k, v in m.items() if k != "value"} for m in group["members"]]
    return {**group, "members": members}


def note_body(group: Mapping[str, Any], target_mask: str) -> tuple[str | None, str]:
    """(drop code or None, the knowledge note that maps a group onto ``target_mask``)."""
    stored = {m["mask"]: m["value"] for m in group["members"]}
    if target_mask not in stored:
        return "unknown_target", ""
    target = json.dumps(stored.pop(target_mask), ensure_ascii=False)
    others = ", ".join(json.dumps(v, ensure_ascii=False) for v in stored.values())
    body = (
        f"Column {group['table']}.{group['column']}: {others} are stored spellings of {target}."
        " A filter or a group for one covers all of them."
    )
    # The note store collapses whitespace, which would change a stored value.
    if " ".join(body.split()) != body:
        return "spacing_only_variant", ""
    return None, body
