"""DMS_MYSQL_DIALECT. Default off. The digit 1 only.

MySQL and MariaDB sources run SQL that DMS did not write. The model writes it,
sqlglot translates it, and MySQL runs it. Three kinds of failure hide there,
and this module closes each one when the flag is on.

Prompt: when every in-place source a Space can query is MySQL or MariaDB, the
model is told so, with MySQL forms for dates, quoting, grouping, and limits,
and its SQL is read as MySQL. A mixed Space keeps DuckDB SQL and is told
which forms do not translate.

Execution: DuckDB or Postgres syntax headed for MySQL is repaired when the
meaning is mechanical (``::`` casts, ``ILIKE``, ``strftime(date, fmt)``) and
refused with a named reason when it is not. A double-quoted name is the
dangerous one: MySQL reads ``"amount"`` as the text ``'amount'``, so
``SUM("amount")`` runs, returns 0, and looks like an answer. ``QUALIFY``,
``FILTER (WHERE ...)``, ``date_trunc``, and ``strftime(fmt, date)`` are
refused. Every refusal names a MySQL form, and the model gets it back.

Guard: the session is read-only and the setting is read back, or the
connection is refused. MySQL executable comments (``/*! ... */``), session
and user variables, and server functions with side effects (file reads,
sleeps, locks, replication waits) are refused. A translation that adds,
drops, or changes a ``LIMIT`` is refused. DMS adds no row cap.

Nothing here names a table, a column, or a dataset. Off, no caller imports a
path that changes: the flag-off SQL, prompt, and envelope are unchanged.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, UnsupportedError

from dms_executor.demo_warehouse import SERVING_DIALECT

FLAG_ENV = "DMS_MYSQL_DIALECT"
MYSQL_KINDS = frozenset({"mysql", "mariadb"})
#: The sqlglot name for both MySQL and MariaDB.
MYSQL = "mysql"
#: The model writes this when the Space is not MySQL only (DuckDB federation).
DUCKDB = SERVING_DIALECT

#: Server functions that read files, sleep, take locks, or wait on replication.
#: A read-only transaction does not stop any of them.
SIDE_EFFECT_FUNCTIONS = frozenset(
    {
        "benchmark",
        "get_lock",
        "is_free_lock",
        "is_used_lock",
        "load_file",
        "master_pos_wait",
        "release_all_locks",
        "release_lock",
        "sleep",
        "source_pos_wait",
        "sys_eval",
        "sys_exec",
        "wait_for_executed_gtid_set",
        "wait_until_sql_thread_after_gtids",
    }
)

READ_ONLY_SQL = "SET SESSION TRANSACTION READ ONLY"
START_READ_ONLY_SQL = "START TRANSACTION READ ONLY"
#: MySQL 5.7.20+ and 8.x name it transaction_read_only; MariaDB and older
#: MySQL name it tx_read_only. The first that answers is used.
READ_ONLY_PROBES = (
    "SELECT @@SESSION.transaction_read_only",
    "SELECT @@SESSION.tx_read_only",
)

#: Shown to the model when it writes SQL that MySQL runs. Generic names only.
PROMPT_MYSQL = "\n".join(
    [
        "Every connected database in this Space is MySQL. run_sql executes your "
        "SELECT inside MySQL, so write MySQL SQL:",
        "- Names: quote an identifier with backticks, `order date`. Double quotes "
        'are a text value in MySQL, never a column name: SUM("amount") sums the '
        "text 'amount' and returns 0.",
        "- Text: single quotes, 'like this'. A case-insensitive match is "
        "LOWER(col) LIKE LOWER('%term%'). There is no ILIKE.",
        "- Dates: DATE_FORMAT(date_col, '%Y-%m') for a month label, YEAR(date_col), "
        "MONTH(date_col), QUARTER(date_col), DATE(ts_col), "
        "DATE_SUB(CURDATE(), INTERVAL 30 DAY), and a range "
        "date_col >= '2024-01-01' AND date_col < '2024-02-01'. There is no "
        "strftime and no date_trunc.",
        "- Casts: CAST(x AS DECIMAL(18,2)), CAST(x AS SIGNED), CAST(x AS CHAR). "
        "There is no :: operator.",
        "- Grouping: every selected column that is not aggregated is in GROUP BY. "
        "GROUP BY and ORDER BY may name a select alias. A conditional total is "
        "SUM(CASE WHEN cond THEN x ELSE 0 END); there is no FILTER (WHERE ...).",
        "- Top N: ORDER BY total DESC LIMIT 10. There is no QUALIFY: compute the "
        "window in a subquery and filter it in the outer WHERE.",
        "Example: SELECT DATE_FORMAT(t.`date_col`, '%Y-%m') AS month, "
        "SUM(t.`amount_col`) AS total FROM `some_table` t "
        "WHERE t.`date_col` >= '2024-01-01' GROUP BY month ORDER BY month",
    ]
)

#: Shown when some tables are MySQL and the SQL is written in DuckDB.
PROMPT_MIXED = "\n".join(
    [
        "Tables marked in-place mysql or in-place mariadb run inside MySQL. DMS "
        "translates your SQL for them. On those tables:",
        "- Write strftime(date_col, '%Y-%m') with the date first. date_trunc, "
        "QUALIFY, and FILTER (WHERE ...) do not translate and are refused.",
        "- A conditional total is SUM(CASE WHEN cond THEN x ELSE 0 END).",
    ]
)

#: Each refusal code, with the MySQL form the model should write instead.
HINTS: Mapping[str, str] = {
    "executable_comment": "MySQL runs the body of /*! ... */ as SQL. Remove the comment.",
    "side_effect_function": (
        "That server function reads files, sleeps, or takes a lock. Query table columns only."
    ),
    "session_variable": "@ and @@ variables are refused. Use a subquery or a CTE.",
    "double_quoted_identifier": (
        "MySQL reads \"{name}\" as the text value '{name}', not a column. "
        "Quote the identifier with backticks: `{name}`."
    ),
    "strftime_argument_order": (
        "Write DATE_FORMAT(date_col, '%Y-%m') with the date first. MySQL has no strftime."
    ),
    "date_trunc": (
        "MySQL has no date_trunc. Use DATE_FORMAT(date_col, '%Y-%m-01') for a month, "
        "or YEAR(date_col) and MONTH(date_col)."
    ),
    "qualify": (
        "MySQL has no QUALIFY. Compute the window in a subquery and filter it in the outer WHERE."
    ),
    "aggregate_filter": (
        "MySQL has no FILTER (WHERE ...). Use SUM(CASE WHEN cond THEN x ELSE 0 END) "
        "or COUNT(CASE WHEN cond THEN 1 END)."
    ),
    "ilike": "MySQL has no ILIKE. Use LOWER(col) LIKE LOWER('%term%').",
    "cast_operator": "MySQL has no :: operator. Use CAST(x AS DECIMAL(18,2)).",
    "unsupported_syntax": "MySQL cannot run this form: {name}. Rewrite it in MySQL SQL.",
    "row_limit_changed": (
        "The MySQL translation changed the LIMIT. Write the LIMIT as ORDER BY ... LIMIT n."
    ),
    "readonly_unverified": "The MySQL session could not be made read-only.",
}


def enabled(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return str(source.get(FLAG_ENV) or "").strip() == "1"


def is_mysql_kind(kind: str | None) -> bool:
    return str(kind or "").strip().lower() in MYSQL_KINDS


class MysqlDialectError(ValueError):
    """A refusal. ``code`` is ``mysql_dialect:<why>``; ``detail`` names the MySQL form."""

    def __init__(self, why: str, name: str = "") -> None:
        self.why = why
        self.code = f"mysql_dialect:{why}"
        hint = HINTS.get(why, "")
        self.detail = hint.format(name=name) if hint else why
        super().__init__(f"{self.code}: {self.detail}")


@dataclass(frozen=True)
class Scan:
    """What the text shows outside string literals and comments."""

    double_quoted: tuple[str, ...] = ()
    cast_operator: bool = False
    executable_comment: bool = False


def scan(sql: str) -> Scan:
    """Quote-aware pass over MySQL text. Single quotes and backslash escapes are MySQL's."""
    text = sql or ""
    n = len(text)
    i = 0
    doubles: list[str] = []
    dcolon = False
    exec_comment = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "'":
            i += 1
            while i < n:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == "'":
                    if i + 1 < n and text[i + 1] == "'":
                        i += 2
                        continue
                    break
                i += 1
            i += 1
            continue
        if ch == "`":
            end = text.find("`", i + 1)
            while end != -1 and end + 1 < n and text[end + 1] == "`":
                end = text.find("`", end + 2)
            i = n if end == -1 else end + 1
            continue
        if ch == '"':
            j = i + 1
            buf: list[str] = []
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                    continue
                if text[j] == '"':
                    if j + 1 < n and text[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(text[j])
                j += 1
            doubles.append("".join(buf))
            i = j + 1
            continue
        if ch == "/" and nxt == "*":
            if i + 2 < n and text[i + 2] == "!":
                exec_comment = True
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "#" or (ch == "-" and nxt == "-"):
            end = text.find("\n", i)
            i = n if end == -1 else end + 1
            continue
        if ch == ":" and nxt == ":":
            dcolon = True
            i += 2
            continue
        i += 1
    return Scan(
        double_quoted=tuple(doubles),
        cast_operator=dcolon,
        executable_comment=exec_comment,
    )


@dataclass
class Checked:
    """A tree that may run in MySQL, and what was repaired to get there."""

    tree: exp.Expression
    read: str
    repairs: list[str] = field(default_factory=list)

    def note(self) -> dict[str, Any]:
        return {"target": MYSQL, "written_as": self.read, "repairs": list(self.repairs)}


def _func_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name or "").casefold()
    return ""


def guard_tree(tree: exp.Expression) -> None:
    """Refusals that hold whatever dialect the SQL was written in."""
    for node in tree.walk():
        if _func_name(node) in SIDE_EFFECT_FUNCTIONS:
            raise MysqlDialectError("side_effect_function", _func_name(node))
        if isinstance(node, exp.SessionParameter | exp.Parameter | exp.PropertyEQ):
            raise MysqlDialectError("session_variable")


def _identifier_like(lit: exp.Literal) -> bool:
    """A text literal where a column belongs: an aggregate argument, a GROUP BY or ORDER BY item."""
    parent = lit.parent
    if isinstance(parent, exp.Distinct) and isinstance(parent.parent, exp.AggFunc):
        return True
    if isinstance(parent, exp.AggFunc):
        # The value argument only: GROUP_CONCAT(x SEPARATOR ", ") keeps its text separator.
        return lit.arg_key in {"this", "expressions"}
    if isinstance(parent, exp.Group):
        return True
    if isinstance(parent, exp.Ordered):
        return True
    return False


def _check_double_quotes(
    tree: exp.Expression, doubles: Collection[str], identifiers: Collection[str]
) -> None:
    if not doubles:
        return
    quoted = {d for d in doubles}
    known = {str(i).casefold() for i in identifiers}
    for lit in tree.find_all(exp.Literal):
        if not lit.is_string or lit.this not in quoted:
            continue
        value = str(lit.this)
        if value.casefold() in known or _identifier_like(lit):
            raise MysqlDialectError("double_quoted_identifier", value)


def _repair_strftime(tree: exp.Expression, repairs: list[str]) -> exp.Expression:
    """MySQL has no strftime. Date first and a literal format is DATE_FORMAT; else refuse."""

    def _swap(node: exp.Expression) -> exp.Expression:
        if _func_name(node) != "strftime":
            return node
        args = list(node.expressions)
        if (
            len(args) == 2
            and isinstance(args[1], exp.Literal)
            and args[1].is_string
            and not (isinstance(args[0], exp.Literal) and args[0].is_string)
        ):
            fixed = sqlglot.parse_one(node.sql(dialect=DUCKDB), read=DUCKDB)
            if isinstance(fixed, exp.TimeToStr):
                if "strftime->DATE_FORMAT" not in repairs:
                    repairs.append("strftime->DATE_FORMAT")
                return fixed
        raise MysqlDialectError("strftime_argument_order")

    return tree.transform(_swap, copy=False)


def _refuse_untranslatable(tree: exp.Expression) -> None:
    for node in tree.walk():
        if isinstance(node, exp.Qualify):
            raise MysqlDialectError("qualify")
        if isinstance(node, exp.Filter):
            raise MysqlDialectError("aggregate_filter")
        if isinstance(node, exp.DateTrunc | exp.TimestampTrunc | exp.DatetimeTrunc):
            raise MysqlDialectError("date_trunc")
        if isinstance(node, exp.TimeToStr):
            this = node.this
            fmt = node.args.get("format")
            if (
                isinstance(this, exp.Literal)
                and this.is_string
                and not (isinstance(fmt, exp.Literal) and fmt.is_string)
            ):
                # strftime('%Y', date_col) read as DuckDB: the format sits where the
                # date belongs, and DATE_FORMAT('%Y', date_col) is NULL or garbage.
                raise MysqlDialectError("strftime_argument_order")


def precheck(sql: str) -> Scan:
    """Text checks before the parse of SQL the model wrote as MySQL."""
    seen = scan(sql)
    if seen.executable_comment:
        raise MysqlDialectError("executable_comment")
    return seen


def check_tree(
    tree: exp.Expression,
    seen: Scan,
    *,
    identifiers: Collection[str] = (),
) -> Checked:
    """Repair what is mechanical in SQL written as MySQL, refuse the rest.

    ``tree`` is the MySQL parse of the text ``seen`` came from. ``identifiers``
    are the granted table and column names, for the double-quote check. The
    tree is changed in place and returned.
    """
    repairs: list[str] = []
    guard_tree(tree)
    _check_double_quotes(tree, seen.double_quoted, identifiers)
    tree = _repair_strftime(tree, repairs)
    _refuse_untranslatable(tree)
    if seen.cast_operator and any(isinstance(n, exp.Cast) for n in tree.walk()):
        repairs.append("::->CAST")
    if any(isinstance(n, exp.ILike) for n in tree.walk()):
        repairs.append("ILIKE->LOWER() LIKE LOWER()")
    return Checked(tree=tree, read=MYSQL, repairs=repairs)


def translation_repairs(tree: exp.Expression) -> list[str]:
    """What sqlglot rewrites when DuckDB SQL is rendered for MySQL (reported, not refused)."""
    out: list[str] = []
    if any(isinstance(n, exp.Cast) for n in tree.walk()):
        out.append("CAST->MySQL types")
    if any(isinstance(n, exp.ILike) for n in tree.walk()):
        out.append("ILIKE->LOWER() LIKE LOWER()")
    if any(isinstance(n, exp.TimeToStr) for n in tree.walk()):
        out.append("strftime->DATE_FORMAT")
    return out


def _limit_values(tree: exp.Expression) -> list[str]:
    out: list[str] = []
    for node in tree.walk():
        if isinstance(node, exp.Limit):
            target = node.expression
            out.append("limit:" + (target.sql() if target is not None else ""))
        elif isinstance(node, exp.Fetch):
            count = node.args.get("count")
            out.append("limit:" + (count.sql() if count is not None else ""))
        elif isinstance(node, exp.Offset):
            target = node.expression
            out.append("offset:" + (target.sql() if target is not None else ""))
    return sorted(out)


def render(node: exp.Expression) -> str:
    """MySQL text for ``node``. Refuses what MySQL cannot run and any LIMIT change."""
    guard_tree(node)
    _refuse_untranslatable(node)
    try:
        sql = node.sql(dialect=MYSQL, unsupported_level=ErrorLevel.RAISE)
    except UnsupportedError as exc:
        raise MysqlDialectError("unsupported_syntax", str(exc)[:120]) from None
    try:
        back = sqlglot.parse_one(sql, read=MYSQL)
    except Exception:
        raise MysqlDialectError("unsupported_syntax", "translation does not parse") from None
    if _limit_values(back) != _limit_values(node):
        raise MysqlDialectError("row_limit_changed")
    return sql


def lint_native(sql: str) -> str | None:
    """A refusal code for SQL that runs in MySQL as written, or None.

    Nothing is repaired here: this text runs verbatim, so a DuckDB form is refused.
    """
    seen = scan(sql)
    if seen.executable_comment:
        return "mysql_dialect:executable_comment"
    if seen.cast_operator:
        return "mysql_dialect:cast_operator"
    try:
        trees = [t for t in sqlglot.parse(sql, read=MYSQL) if t is not None]
    except Exception:
        return None
    if len(trees) != 1:
        return None
    tree = trees[0]
    try:
        guard_tree(tree)
        _check_double_quotes(tree, seen.double_quoted, ())
        for node in tree.walk():
            if _func_name(node) == "strftime":
                raise MysqlDialectError("strftime_argument_order")
            if isinstance(node, exp.ILike):
                raise MysqlDialectError("ilike")
        _refuse_untranslatable(tree)
    except MysqlDialectError as exc:
        return exc.code
    return None


def _scalar(cur: Any) -> Any:
    row = cur.fetchone()
    if row is None:
        return None
    if isinstance(row, Mapping):
        return next(iter(row.values()), None)
    return row[0] if len(row) else None


def lock_session_read_only(con: Any, *, start: bool = True) -> None:
    """Make the MySQL session read-only and read the setting back. Fail closed.

    Raises ``MysqlDialectError("readonly_unverified")`` when the SET fails or the
    server does not report the session as read-only.
    """
    cur = con.cursor()
    try:
        try:
            cur.execute(READ_ONLY_SQL)
        except Exception:
            raise MysqlDialectError("readonly_unverified") from None
        value: Any = None
        for probe in READ_ONLY_PROBES:
            try:
                cur.execute(probe)
                value = _scalar(cur)
                break
            except Exception:
                continue
        if str(value).strip() not in {"1", "True", "ON"}:
            raise MysqlDialectError("readonly_unverified")
        commit = getattr(con, "commit", None)
        if callable(commit):
            commit()
        if start:
            try:
                cur.execute(START_READ_ONLY_SQL)
            except Exception:
                raise MysqlDialectError("readonly_unverified") from None
    finally:
        close = getattr(cur, "close", None)
        if callable(close):
            close()


def space_read_dialect(kinds: Collection[str]) -> str | None:
    """``mysql`` when every queryable in-place data source is MySQL or MariaDB.

    ``duckdb`` when some are and the Space mixes in other sources, None when none are.
    """
    norm = [str(k or "").strip().lower() for k in kinds]
    if not any(k in MYSQL_KINDS for k in norm):
        return None
    if all(k in MYSQL_KINDS for k in norm):
        return MYSQL
    return DUCKDB


def prompt_block(read: str | None) -> str:
    if read == MYSQL:
        return PROMPT_MYSQL
    if read == DUCKDB:
        return PROMPT_MIXED
    return ""
