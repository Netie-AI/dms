"""Run model SQL on the extract, return the error, retry.

The read-only run is the extract engine (DuckDB). Conjunct comparison and
SQL normalisation use that dialect, supplied by the caller. This module
names no warehouse table or column.

Retry only on a database execution error or a checker flag. Hostile SQL,
multi-statement SQL, file reads, ungranted tables, a missing extract, and
a reply with no SQL abstain at once and are not pasted into a retry prompt.
The second reading sets ``recover_failures`` and also feeds back a pre-run
refusal and an empty result. Hostile SQL stays out of that prompt.

``DMS_SHAPE_CHECK`` defaults off. Off, a successful execute is served as
before and no shape call is made. On, one OpenVault call with role ``reason``
checks the result shape. One misfit is repaired through the schema-retry
feedback slot. A second misfit, or an unreadable reply, is a ``shape_misfit``
reconfirm and is not served.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from cortex_client.ask_clock import note_progress
from cortex_client.compute import (
    cloop_b_enabled,
    generate_model_called,
    insights_call_cap,
)

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.lake_registry import SERVING_ERRORS
from dms_executor.sql_currency import dropped_conjuncts, sql_byte_equal

#: sqlglot dialect for a connector kind. The extract engine is separate.
#: The serving name is the imported constant, not a second literal.
_CONNECTOR_DIALECT: dict[str, str] = {
    "postgresql": "postgres",
    "postgres": "postgres",
    "mysql": "mysql",
    "sqlserver": "tsql",
    "mssql": "tsql",
    "tsql": "tsql",
    SERVING_DIALECT: SERVING_DIALECT,
}
#: Read-only extract engine. SQL that runs here is compared in this dialect.
EXTRACT_DIALECT = SERVING_DIALECT
MAX_SQL_RETRIES = 2
EMPTY_NOTE = "no rows match"
#: VALUE-EXISTS-01 later returns None from ``empty_result_reason`` so the
#: caller can serve this empty answer. Until then the reason is an abstain.
EMPTY_UNVERIFIED = "empty_result_unverified:value_exists_pending"
_NO_RETRY_HEADS = frozenset(
    {
        "hostile_sql",
        "ungranted",
        "multi_statement",
        "warehouse_missing",
        "statement_not_allowed",
        "sql_not_analyzable",
    }
)
# Key-name segments after splitting on non-alphanumerics. "token" is a
# segment, so "prompt_tokens" is not a secret key.
_SECRET_SEGMENTS = frozenset(
    {
        "secret",
        "password",
        "apikey",
        "authorization",
        "accesstoken",
        "bearer",
        "token",
        "cookie",
        "xapikey",
    }
)
_PII_KEYS = frozenset({"name", "dob", "passport", "contact"})
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_ASSIGNED_KEY = re.compile(r"(?i)\b(?:api[_-]?key|key|token|secret)\s*=\s*\S+")
_SK = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_\-]{24,}\b")


class UnknownConnectorDialect(Exception):
    """The connector kind is not a dialect this process can name.

    ``envelope`` is the ``sql_dialect_unknown`` abstain from ``build_abstain``.
    """

    def __init__(self, envelope: dict[str, Any]) -> None:
        self.envelope = envelope
        super().__init__("sql_dialect_unknown")


def dialect_for_connector(kind: str | None) -> str:
    """sqlglot dialect for a connector kind.

    An unknown kind does not become the extract dialect. It is the named
    ``sql_dialect_unknown`` abstain, and the ticket is the one ``build_abstain``
    writes.
    """
    key = str(kind or "").strip().lower()
    found = _CONNECTOR_DIALECT.get(key)
    if found is None and key == "gauss":
        from dms_executor.drivers.gauss import enabled

        if enabled():
            found = "postgres"
    if found is None and key == "oracle":
        from dms_executor.drivers.oracle import enabled

        if enabled():
            found = "oracle"
    if found is None and key in {"s3", "azure_blob", "salesforce"}:
        from dms_executor.drivers.azure_blob import enabled as azure_on
        from dms_executor.drivers.s3 import enabled as s3_on
        from dms_executor.drivers.salesforce import enabled as sf_on

        flags = {"s3": s3_on, "azure_blob": azure_on, "salesforce": sf_on}
        if flags[key]():
            found = "postgres"
    if found is None and key == "azure_sql":
        from dms_executor.drivers.azure_sql import enabled as azure_sql_on

        if azure_sql_on():
            found = "tsql"
    if found is None:
        from dms_executor.grant_struct import sql_refusal_envelope

        raise UnknownConnectorDialect(
            sql_refusal_envelope(
                reason="sql_dialect_unknown",
                space_id=None,
                session_id=None,
                route="connector",
                question="",
            )
        )
    return found


def extract_dialect(dialect: str | None) -> str:
    """The dialect the caller passed, when sqlglot knows that name.

    An unknown or missing dialect is an empty name. It is not replaced
    with the extract engine.
    """
    from dms_executor.grant_struct import sqlglot_dialect

    return sqlglot_dialect(dialect) or ""


def empty_result_reason(sql: str) -> str | None:
    """Decision for a checker-clean empty result. Not a retry.

    Returns a pipeline-failure reason. The caller abstains, keeps ``sql`` on
    the stored attempt, and does not serve the rows.

    VALUE-EXISTS-01 integration: when every filter literal is known to exist
    in its column, return None. The caller then serves the empty answer
    (rows [], note ``no rows match``) instead of abstaining. This function
    is the only switch. It does not read a Cortex confirmation field.
    """
    if not isinstance(sql, str):
        return EMPTY_UNVERIFIED
    return EMPTY_UNVERIFIED


#: A column of a granted table may ride in a db error code. Anything else may
#: not: a name outside this shape could carry the separator or a value.
_CODE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,63}")
_CODE_COLUMN = re.compile(r"[\w ]{1,64}")


def typed_db_error(exc: BaseException, columns: Iterable[str] = ()) -> str:
    """Reduce a database error to ``Class`` or ``Class:name``, never the message.

    DuckDB echoes the offending cell value in cast and constraint errors, an
    ENUM member list in binder errors, and a file error echoes a path. The
    message body therefore never leaves the run. ``columns`` come from
    ``written_names``: a column the statement wrote, or a string literal that
    is a cast operand. The name is attached only when exactly one of them
    appears in the message, and the spelling is the schema or SQL spelling,
    never text copied from the message. A message that names none, or several
    (a binder candidate list), names none.
    """
    name = type(exc).__name__
    code = name if _CODE_NAME.fullmatch(name) else "Error"
    text = str(exc)
    hits = {
        col
        for col in columns
        if isinstance(col, str)
        and _CODE_COLUMN.fullmatch(col)
        and re.search(rf"(?<![A-Za-z0-9_]){re.escape(col)}(?![A-Za-z0-9_])", text, re.I)
    }
    if len(hits) == 1:
        return f"{code}:{hits.pop()}"
    return code


def written_names(con: Any, sql: str) -> list[str]:
    """Names ``sql`` itself writes, the only names a db error code may carry.

    A name that is a column of a table the statement cites comes back in
    schema spelling. Any other written name (a misspelt column, an alias the
    statement refers to, a string literal that is a cast operand) comes back
    as the SQL spelled it, so the retry still hears which name was wrong. A
    cast of a column offers the column, not the cell value the message
    quotes. No name is taken from the database message, so a cell value that
    spells some other column cannot ride out as a name. A CTE name is not a
    table, and a schema-qualified table matches only its own schema. Anything
    that does not parse offers nothing.
    """
    try:
        from sqlglot import exp, parse_one

        tree = parse_one(sql, read=EXTRACT_DIALECT)
        written: dict[str, str] = {}
        for col in tree.find_all(exp.Column):
            if col.name:
                written.setdefault(col.name.lower(), col.name)
        # TryCast is a Cast. The operand literal is the model's own text.
        literals: dict[str, str] = {}
        for cast in tree.find_all(exp.Cast):
            lit = cast.this
            if (
                isinstance(lit, exp.Literal)
                and lit.is_string
                and isinstance(lit.this, str)
                and lit.this
            ):
                literals.setdefault(lit.this.lower(), lit.this)
        if not written and not literals:
            return []
        ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
        cited = {
            (t.db.lower(), t.name.lower())
            for t in tree.find_all(exp.Table)
            if t.name and (t.db or t.name.lower() not in ctes)
        }
    except Exception:
        return []
    names = sorted({name for _, name in cited})
    if names:
        try:
            marks = ",".join("?" for _ in names)
            got = con.execute(
                "SELECT table_schema, table_name, column_name FROM information_schema.columns "
                f"WHERE lower(table_name) IN ({marks})",
                names,
            ).fetchall()
        except Exception:
            got = []
        for schema, table, column in got:
            key = str(column).lower()
            here = (str(schema).lower(), str(table).lower())
            if key in written and (here in cited or ("", here[1]) in cited):
                written[key] = str(column)
    for key, name in literals.items():
        written.setdefault(key, name)
    return sorted(written.values())


#: Refusals for SQL that is not exactly one SELECT. Nothing executed.
_REFUSED_SHAPES = frozenset(
    {"multi_statement", "statement_not_allowed", "sql_not_analyzable"}
)
#: Harness refusals abstain once. They are not pasted into a retry prompt.
_HARNESS_STOP = frozenset(
    {
        "ungranted",
        "hostile_sql",
        "sql_relation_not_granted",
        "sql_column_not_granted",
        "sql_relation_unresolved",
        "sql_dialect_unknown",
        "row_cap",
        "statement_timeout",
    }
)


def _one_select(con: Any, sql: str) -> str | None:
    """None when ``sql`` is one SELECT, else the refusal code. Nothing ran.

    ``WITH`` that ends in SELECT is a SELECT. Any other statement type and any
    other count are refused without executing. The type comes from the parser,
    not from the text of the question or the SQL.

    A parse failure also executes nothing, but it is a syntax error, not a
    hostile shape: it comes back as ``explain:<Error>``, the code main gave it,
    so the extract loop still feeds the error back and the repaired SQL can be
    served. Refusing it with no retry threw that repair away (R-0005).
    """
    import duckdb

    try:
        stmts = con.extract_statements(sql)
    except Exception as exc:  # noqa: BLE001 - nothing ran; retryable like EXPLAIN
        return f"explain:{type(exc).__name__}"
    if len(stmts) != 1:
        return "multi_statement"
    if stmts[0].type != duckdb.StatementType.SELECT:
        return "statement_not_allowed"
    return None


def _fetch(con: Any, sql: str) -> tuple[list[dict[str, Any]] | None, str | None]:
    try:
        cur = con.execute(sql)
        desc = cur.description or []
        cols = [d[0] for d in desc]
        rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
        try:
            from dms_executor.result_store import store_rows

            store_rows(cols, rows, sql=sql)
        except Exception:
            pass
        return rows, None
    except SERVING_ERRORS:
        raise
    except Exception as exc:  # noqa: BLE001 — engine error is the extract result
        # A typed code: DuckDB echoes cell values and paths in its messages.
        return None, typed_db_error(exc, written_names(con, sql))


def _cte_name(cte: Any) -> str:
    alias = cte.args.get("alias")
    name = getattr(alias, "name", None) if alias is not None else None
    return name.lower() if isinstance(name, str) else ""


def _right_reads_cte(union: Any, name: str) -> bool:
    from sqlglot import exp

    right = union.expression
    if right is None or not name:
        return False
    return any((table.name or "").lower() == name for table in right.find_all(exp.Table))


def _is_recursive_cte_union(union: Any) -> bool:
    """Skip only the recursive UNION of a WITH RECURSIVE CTE.

    A star stack that happens to sit inside ``WITH RECURSIVE`` but whose
    right arm does not read that CTE is not recursive and must still match
    by name.
    """
    from sqlglot import exp

    cte = None
    cur = union.parent
    while cur is not None:
        if cte is None and isinstance(cur, exp.CTE):
            cte = cur
        if isinstance(cur, exp.With):
            if cte is None or not cur.args.get("recursive"):
                return False
            return _right_reads_cte(union, _cte_name(cte))
        cur = cur.parent
    return False


def _select_has_star(select: Any) -> bool:
    from sqlglot import exp

    if not isinstance(select, exp.Select):
        return False
    for proj in select.expressions:
        if isinstance(proj, (exp.Star, exp.Columns)):
            return True
        if isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star):
            return True
        if any(
            isinstance(star.parent, (exp.Column, exp.Columns))
            for star in proj.find_all(exp.Star)
        ):
            return True
    return False


def _union_has_star(node: Any) -> bool:
    from sqlglot import exp

    cur = node
    while isinstance(cur, (exp.Paren, exp.Subquery)):
        cur = cur.this
    if isinstance(cur, exp.Union):
        return _union_has_star(cur.this) or _union_has_star(cur.expression)
    return _select_has_star(cur)


_DDL_BEFORE_TABLE = frozenset(
    {"create", "drop", "alter", "truncate", "replace", "temp", "temporary"}
)
# ``(`` after these starts a subquery/arm, not a function argument list.
_SUBQUERY_OPENERS = frozenset(
    {
        "as",
        "in",
        "exists",
        "from",
        "join",
        "union",
        "except",
        "intersect",
        "select",
        "where",
        "and",
        "or",
        "not",
        "when",
        "then",
        "else",
        "case",
        "having",
        "on",
    }
)
_QUAL_IDENT = re.compile(
    r'(?:"[^"]+"|[A-Za-z_]\w*)(?:\s*\.\s*(?:"[^"]+"|[A-Za-z_]\w*))*'
)
_DOLLAR_OPEN = re.compile(r"\$[A-Za-z_]*\$")


def _skip_ws_comments(sql: str, i: int) -> int:
    n = len(sql)
    while i < n:
        if sql[i] in " \t\r\n":
            i += 1
            continue
        if sql.startswith("--", i):
            nl = sql.find("\n", i + 2)
            i = n if nl < 0 else nl + 1
            continue
        if sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
            continue
        break
    return i


def _skip_string(sql: str, i: int) -> int:
    q = sql[i]
    i += 1
    n = len(sql)
    while i < n:
        if sql[i] == q:
            if i + 1 < n and sql[i + 1] == q:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _skip_literal(sql: str, i: int) -> int | None:
    """End index of a quote, ``$$...$$``, or ``$tag$...$tag$`` literal."""
    n = len(sql)
    if sql[i] in "'\"":
        return _skip_string(sql, i)
    if sql[i] != "$":
        return None
    m = _DOLLAR_OPEN.match(sql, i)
    if m is None:
        return None
    tag = m.group(0)
    j = sql.find(tag, m.end())
    return n if j < 0 else j + len(tag)


def _emit_by_name(sql: str, i: int, out: list[str]) -> None:
    out.append(" BY NAME")
    if i < len(sql) and not sql[i].isspace():
        out.append(" ")


def _keyword_at(sql: str, i: int) -> tuple[str, int]:
    n = len(sql)
    if i >= n or not (sql[i].isalpha() or sql[i] == "_"):
        return "", i
    j = i + 1
    while j < n and (sql[j].isalnum() or sql[j] == "_"):
        j += 1
    return sql[i:j].lower(), j


def _copy_ws_comments(sql: str, i: int, out: list[str]) -> int:
    j = _skip_ws_comments(sql, i)
    if j > i:
        out.append(sql[i:j])
    return j


def _take_union_tail(sql: str, i: int, out: list[str]) -> tuple[int, str]:
    """Copy optional ALL/DISTINCT after UNION. Return (index, next keyword)."""
    i = _copy_ws_comments(sql, i, out)
    nxt, nk = _keyword_at(sql, i)
    if nxt in {"all", "distinct"}:
        out.append(sql[i:nk])
        i = _copy_ws_comments(sql, nk, out)
        nxt, nk = _keyword_at(sql, i)
        if nxt in {"all", "distinct"}:
            out.append(sql[i:nk])
            i = _copy_ws_comments(sql, nk, out)
            nxt, _ = _keyword_at(sql, i)
    return i, nxt


def _normalize_star_union_arms(sql: str) -> str:
    """FROM-first and TABLE ident arms become ``SELECT * FROM ident``."""
    out: list[str] = []
    i = 0
    n = len(sql)
    arm_start = True
    last_word = ""
    last_sig = ""
    while i < n:
        i = _copy_ws_comments(sql, i, out)
        if i >= n:
            break
        lit = _skip_literal(sql, i)
        if lit is not None:
            out.append(sql[i:lit])
            i = lit
            arm_start = False
            last_sig = "'"
            continue
        word, k = _keyword_at(sql, i)
        if word == "union":
            out.append(sql[i:k])
            i, nxt = _take_union_tail(sql, k, out)
            if nxt == "by":
                nk = _keyword_at(sql, i)[1]
                out.append(sql[i:nk])
                i = _copy_ws_comments(sql, nk, out)
                nxt, nk = _keyword_at(sql, i)
                if nxt == "name":
                    out.append(sql[i:nk])
                    i = nk
            arm_start = True
            last_word = "union"
            last_sig = "union"
            continue
        if word == "from" and arm_start:
            out.append("SELECT * ")
            out.append(sql[i:k])
            i = k
            arm_start = False
            last_word = "from"
            last_sig = "from"
            continue
        if word == "table" and arm_start and last_word not in _DDL_BEFORE_TABLE:
            after = _skip_ws_comments(sql, k)
            if after < n and sql[after] != "(":
                ident = _QUAL_IDENT.match(sql, after)
                if ident is not None:
                    out.append("SELECT * FROM ")
                    out.append(ident.group(0))
                    i = ident.end()
                    arm_start = False
                    last_word = "table"
                    last_sig = "table"
                    continue
        if word:
            out.append(sql[i:k])
            i = k
            last_word = word
            last_sig = word
            arm_start = False
            continue
        if sql[i] == "(":
            out.append("(")
            i += 1
            if not (last_sig.isidentifier() and last_sig not in _SUBQUERY_OPENERS):
                arm_start = True
            last_sig = "("
            continue
        out.append(sql[i])
        last_sig = sql[i]
        i += 1
        arm_start = False
    return "".join(out)


def _insert_union_by_name(sql: str) -> str:
    """Insert ``BY NAME`` after each ``UNION [ALL|DISTINCT]`` that lacks it."""
    out: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        i = _copy_ws_comments(sql, i, out)
        if i >= n:
            break
        lit = _skip_literal(sql, i)
        if lit is not None:
            out.append(sql[i:lit])
            i = lit
            continue
        word, k = _keyword_at(sql, i)
        if word != "union":
            if word:
                out.append(sql[i:k])
                i = k
            else:
                out.append(sql[i])
                i += 1
            continue
        out.append(sql[i:k])
        i, nxt = _take_union_tail(sql, k, out)
        if nxt != "by":
            _emit_by_name(sql, i, out)
            continue
        peek = _skip_ws_comments(sql, _keyword_at(sql, i)[1])
        if _keyword_at(sql, peek)[0] != "name":
            _emit_by_name(sql, i, out)
    return "".join(out)


def align_star_union_sql(sql: str, dialect: str = EXTRACT_DIALECT) -> str:
    """Match ``UNION ALL SELECT *`` by column name, not position.

    DuckDB binds a positional ``UNION ALL`` of stars by ordinal. Two tables
    with the same names in a different order then mix columns, so
    ``SUM(amount)`` can return 460 for a true 1,120. ``UNION ALL BY NAME``
    matches names. A true recursive CTE union (right arm reads that CTE)
    and arms with no star stay as written. Dialects without ``BY NAME``
    (SQLite) are left alone. ``FROM t`` and ``TABLE t`` are star arms.
    An unparseable DuckDB UNION is rewritten to ``BY NAME``, never run
    positionally.
    """
    if dialect not in {EXTRACT_DIALECT, SERVING_DIALECT}:
        return sql
    # Most asks are not unions. The AST decides whether an arm is a star
    # (SELECT *, FROM t, TABLE t, COLUMNS(...)).
    if "union" not in sql.lower():
        return sql
    from sqlglot import exp, parse_one

    source = _normalize_star_union_arms(sql)
    try:
        tree = parse_one(source, read=dialect)
    except Exception:
        return _insert_union_by_name(source)
    changed = False
    for union in tree.find_all(exp.Union):
        if union.args.get("by_name") or _is_recursive_cte_union(union):
            continue
        if not _union_has_star(union):
            continue
        union.set("by_name", True)
        changed = True
    if not changed:
        return sql
    try:
        return tree.sql(dialect=dialect)
    except Exception:
        return _insert_union_by_name(source)


def _is_strftime_format_literal(node: Any) -> bool:
    """True when ``node`` is a string literal that starts with ``%`` (a format)."""
    from sqlglot import exp

    return (
        isinstance(node, exp.Literal)
        and bool(node.is_string)
        and isinstance(node.this, str)
        and node.this.startswith("%")
    )


def _timestamp_arg(node: Any) -> Any:
    """DuckDB binds ``strftime(timestamp, format)``. A string date needs a cast."""
    from sqlglot import exp

    return exp.Cast(this=node, to=exp.DataType.build("TIMESTAMP"))


def rewrite_sqlite_strftime(sql: str, dialect: str = EXTRACT_DIALECT) -> str:
    """Swap SQLite-ordered ``STRFTIME('%...', expr)`` to DuckDB ``STRFTIME(expr, '%...')``.

    DuckDB's ``strftime`` takes the timestamp first. SQLite (and BIRD gold)
    takes the format first. Parsed as DuckDB, that lands as ``TimeToStr``
    whose ``this`` is a format literal starting with ``%``. Swapping and
    casting the date argument to ``TIMESTAMP`` is the sqlite-to-duckdb
    translation sqlglot already knows; native DuckDB calls (date first)
    are left byte-identical. Unparseable SQL is unchanged.
    """
    if dialect not in {EXTRACT_DIALECT, SERVING_DIALECT}:
        return sql
    if "strftime" not in sql.lower():
        return sql
    from sqlglot import exp, parse_one

    try:
        tree = parse_one(sql, read=dialect)
    except Exception:
        return sql
    changed = False

    def _swap(node: Any) -> Any:
        nonlocal changed
        if isinstance(node, exp.TimeToStr):
            this = node.this
            fmt = node.args.get("format")
            if (
                this is not None
                and fmt is not None
                and _is_strftime_format_literal(this)
                and not _is_strftime_format_literal(fmt)
            ):
                node.set("this", _timestamp_arg(fmt.copy()))
                node.set("format", this.copy())
                changed = True
            return node
        name = ""
        if isinstance(node, exp.Anonymous):
            name = str(node.name or node.this or "").casefold()
        if name == "strftime":
            args = list(node.expressions)
            if (
                len(args) >= 2
                and _is_strftime_format_literal(args[0])
                and not _is_strftime_format_literal(args[1])
            ):
                swapped = [_timestamp_arg(args[1].copy()), args[0].copy()]
                swapped.extend(a.copy() for a in args[2:])
                node.set("expressions", swapped)
                changed = True
        return node

    tree = tree.transform(_swap, copy=False)
    if not changed:
        return sql
    try:
        return tree.sql(dialect=dialect)
    except Exception:
        return sql


def _unwrap_paren(node: Any) -> Any:
    from sqlglot import exp

    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _is_bare_column(node: Any) -> bool:
    """True when the projection is a table column, not an expression."""
    from sqlglot import exp

    node = _unwrap_paren(node)
    return isinstance(node, exp.Column) and not isinstance(node.this, exp.Star)


def _output_select(tree: Any) -> Any | None:
    """The outermost SELECT whose projections are the result columns."""
    from sqlglot import exp

    node = tree
    if isinstance(node, exp.With):
        node = node.this
    while isinstance(node, (exp.Subquery, exp.Paren)):
        node = node.this
    if isinstance(node, exp.Union):
        node = node.this
        while isinstance(node, (exp.Subquery, exp.Paren, exp.Union)):
            node = node.this
    if isinstance(node, exp.Select):
        return node
    return None


def _computed_output_names(sql: str, dialect: str) -> list[str]:
    """Aliases of outer projections that are expressions, not bare columns."""
    from sqlglot import exp, parse_one

    try:
        tree = parse_one(sql, read=dialect or EXTRACT_DIALECT)
    except Exception:
        return []
    select = _output_select(tree)
    if select is None:
        return []
    names: list[str] = []
    for proj in select.expressions:
        inner = proj.this if isinstance(proj, exp.Alias) else proj
        if isinstance(inner, (exp.Star, exp.Columns)):
            continue
        if _is_bare_column(inner):
            continue
        name = proj.alias_or_name
        if isinstance(name, str) and name:
            names.append(name)
    return names


def all_null_computed_reason(sql: str, rows: list[dict[str, Any]], dialect: str) -> str | None:
    """Reason when a computed expression column is NULL on every returned row.

    Empty results are not this case. A bare table column that happens to be
    all NULL is data, not a dialect miss. Parse failure returns None so a
    checker-clean result is still served.
    """
    if not rows:
        return None
    names = _computed_output_names(sql, dialect)
    if not names:
        return None
    keys = list(rows[0].keys())
    folded = {str(key).casefold(): str(key) for key in keys}
    for name in names:
        key = name if name in rows[0] else folded.get(name.casefold())
        if key is None:
            continue
        if all(row.get(key) is None for row in rows):
            return (
                f"computed column `{key}` evaluated to NULL on every row; "
                "check date/cast dialect syntax"
            )
    return None


def run_readonly(
    sql: str,
    warehouse: Path,
    *,
    grants: set[str] | None = None,
    columns: Mapping[str, set[str]] | None = None,
    prompt: str = "",
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Execute on a pooled serving cursor. ``(rows, None)`` or ``(None, error)``.

    The cursor comes from ``connect_serving``: the lake registry's one parent
    for this file, opened read-only with external access off and the config
    locked. Every open of the file in the process shares that configuration,
    so this open cannot clash with the schema index or the checker. A writer
    waits for it, and a lease miss raises the registry's named serving error
    to the ask boundary. One SELECT runs. A WITH that ends in SELECT is a
    SELECT. Anything else, including a parse failure, is refused without
    executing. An engine error comes back as a typed code from
    ``typed_db_error``, never the database message.

    ``DMS_HARNESS_SEC=1`` parses first and refuses ungranted relations,
    ungranted columns, and a non-query before the cursor opens. That runs
    only when the caller passes ``grants`` or a scope is bound: a caller with
    no grant set (Create's catalog, verified queries, bench) keeps the old
    path, flag on or off. An empty ``grants`` set is bound and refuses all.
    The extra arguments are ignored while that flag is off.
    """
    from dms_core.harness_sec import enabled as harness_enabled

    run_sql = rewrite_sqlite_strftime(align_star_union_sql(sql, EXTRACT_DIALECT), EXTRACT_DIALECT)
    scope = None
    guarded = False
    if harness_enabled():
        from dms_executor.harness_sql import current_scope, guard_sql

        scope = current_scope()
        guarded = grants is not None or scope is not None
    if guarded:
        tables = set(grants) if grants is not None else set(scope.tables if scope else ())
        cols = columns if columns is not None else (scope.columns if scope else None)
        code = guard_sql(sql, tables=tables, columns=cols, dialect=EXTRACT_DIALECT)
        if code:
            return None, code
    from dms_executor.demo_warehouse import connect_serving

    try:
        con = connect_serving(Path(warehouse))
    except SERVING_ERRORS:
        raise
    except Exception as exc:  # noqa: BLE001
        return None, typed_db_error(exc)
    try:
        if guarded:
            from dms_executor.harness_sql import audit_run, cited_tables, fetch_capped

            try:
                rows, err = fetch_capped(con, run_sql)
            except SERVING_ERRORS:
                raise
            except Exception as exc:  # noqa: BLE001
                return None, typed_db_error(exc, written_names(con, run_sql))
            if err is None and rows is not None:
                audit_run(prompt=prompt, tables=cited_tables(sql, EXTRACT_DIALECT))
            return rows, err
        gate = _one_select(con, run_sql)
        if gate is not None:
            return None, gate
        return _fetch(con, run_sql)
    finally:
        con.close()


def _norm_key(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


def _key_segments(name: str) -> list[str]:
    return [part for part in re.split(r"[^a-z0-9]+", name.lower()) if part]


def _secret_key(name: str) -> bool:
    parts = _key_segments(name)
    joined = "".join(parts)
    if joined in _SECRET_SEGMENTS or any(part in _SECRET_SEGMENTS for part in parts):
        return True
    return "apikey" in joined or "accesstoken" in joined


def _high_entropy(token: str) -> bool:
    if len(token) < 24 or any(ch.isspace() for ch in token):
        return False
    kinds = (
        any(ch.islower() for ch in token),
        any(ch.isupper() for ch in token),
        any(ch.isdigit() for ch in token),
    )
    return sum(kinds) >= 2


def _scrub_string(text: str) -> str:
    text = _BEARER.sub("[redacted]", text)
    text = _ASSIGNED_KEY.sub("[redacted]", text)
    text = _SK.sub("[redacted]", text)

    def _repl(match: re.Match[str]) -> str:
        token = match.group(0)
        return "[redacted]" if _high_entropy(token) else token

    return _LONG_TOKEN.sub(_repl, text)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return _scrub_string(value)
    if isinstance(value, dict):
        return {
            str(key): _scrub(item)
            for key, item in value.items()
            if not _secret_key(str(key))
        }
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


def _drop_named_pii(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _drop_named_pii(item)
            for key, item in value.items()
            if _norm_key(str(key)) not in _PII_KEYS
        }
    if isinstance(value, list):
        return [_drop_named_pii(item) for item in value]
    return value


def _pii_kept(original: Any, masked: Any) -> Any:
    """Drop PII-shaped fields the masker left unchanged."""
    if isinstance(original, dict):
        masked_d = masked if isinstance(masked, dict) else {}
        out: dict[str, Any] = {}
        for key, item in original.items():
            name = str(key)
            if _norm_key(name) in _PII_KEYS:
                got = masked_d.get(name, item)
                if got == item or not (isinstance(got, str) and got.startswith("DMSMASK_")):
                    continue
                out[name] = got
                continue
            out[name] = _pii_kept(item, masked_d.get(name))
        return out
    if isinstance(original, list):
        masked_l = masked if isinstance(masked, list) else []
        return [
            _pii_kept(item, masked_l[idx] if idx < len(masked_l) else None)
            for idx, item in enumerate(original)
        ]
    return masked


def mask_feedback_text(text: str) -> str:
    """Mask row values and key material before a prompt, attempt, or envelope.

    A masker failure stores nothing from the original text.
    """
    scrubbed = _scrub_string(text or "")
    try:
        from dms_core.pii import fail_closed_mask_payload

        got = fail_closed_mask_payload(text=scrubbed)
    except Exception:
        return ""
    if not isinstance(got, dict):
        return ""
    return str(got.get("text") or "")


def _mask_stored(value: Any) -> Any:
    """Run one stored value through the PII masker. Fail closed on the PII fields."""
    scrubbed = _scrub(value)
    try:
        from dms_core.pii import fail_closed_mask_payload

        if isinstance(scrubbed, dict):
            got = fail_closed_mask_payload(rows=[scrubbed])
            rows = got.get("rows") if isinstance(got, dict) else None
            masked = rows[0] if isinstance(rows, list) and rows else {}
            return _pii_kept(scrubbed, masked if isinstance(masked, dict) else {})
        if isinstance(scrubbed, str):
            got = fail_closed_mask_payload(text=scrubbed)
            return str(got.get("text") or "") if isinstance(got, dict) else ""
        if isinstance(scrubbed, list):
            return [_mask_stored(item) for item in scrubbed]
    except Exception:
        return _drop_named_pii(scrubbed)
    return scrubbed


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _key_id(payload: Mapping[str, Any] | None) -> str | None:
    if not isinstance(payload, Mapping):
        return None
    for name in ("ov_key_id", "key_id", "route_key_id"):
        got = _text(payload.get(name))
        if got:
            return got
    return None


def _tokens(payload: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(payload, Mapping):
        return None
    raw = payload.get("tokens")
    if not isinstance(raw, dict):
        raw = payload.get("usage")
    if not isinstance(raw, dict):
        flat: dict[str, Any] = {}
        if "prompt_tokens" in payload:
            flat["prompt_tokens"] = payload.get("prompt_tokens")
        if "completion_tokens" in payload:
            flat["completion_tokens"] = payload.get("completion_tokens")
        raw = flat or None
    if not isinstance(raw, dict):
        return None
    return {str(key): value for key, value in raw.items() if not _secret_key(str(key))}


def _raw_reply(payload: Mapping[str, Any] | None) -> Any:
    if not isinstance(payload, Mapping):
        return None
    if "raw_reply" in payload:
        return payload.get("raw_reply")
    return dict(payload)


def _route_fields(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Key route only from Cortex's ``ov_route``. A learning-store id stays itself."""
    store = _text(payload.get("route_store_id")) if isinstance(payload, Mapping) else None
    route_id = _text(payload.get("route_id")) if isinstance(payload, Mapping) else None
    ov_route = _text(payload.get("ov_route")) if isinstance(payload, Mapping) else None
    out: dict[str, Any] = {
        "ov_route": ov_route,
        "ov_route_reason": None if ov_route else "unattributed",
    }
    if store is not None:
        out["route_store_id"] = store
    if route_id is not None:
        out["route_id"] = route_id
    return out


def loop_entry(
    *,
    prompt: str,
    payload: Mapping[str, Any] | None,
    sql: str | None,
    outcome: str,
    dialect: str,
) -> dict[str, Any]:
    """One model attempt. ``outcome`` is never empty. Secrets are not stored."""
    why = str(outcome or "").strip() or "no_outcome"
    model = _text(payload.get("served_model") if isinstance(payload, Mapping) else None)
    if model is None and isinstance(payload, Mapping):
        model = _text(payload.get("model"))
    provider = _text(payload.get("served_provider") if isinstance(payload, Mapping) else None)
    entry: dict[str, Any] = {
        "prompt": prompt,
        "raw_reply": _raw_reply(payload),
        "model": model,
        "provider": provider,
        "key": _key_id(payload),
        "tokens": _tokens(payload),
        "sql": sql,
        "outcome": why,
        "model_wrote": bool(sql),
        "dialect": dialect,
    }
    entry.update(_route_fields(payload))
    masked_prompt = _mask_stored(entry.get("prompt"))
    entry["prompt"] = masked_prompt if isinstance(masked_prompt, str) else ""
    entry["raw_reply"] = _mask_stored(entry.get("raw_reply"))
    if isinstance(entry.get("sql"), str):
        entry["sql"] = mask_feedback_text(entry["sql"])
    return entry


def feedback_prompt(question: str, *, previous_sql: str | None, reason: str | None) -> str:
    """Prompt for one attempt. A retry appends the previous SQL and the error."""
    if not reason:
        return question
    safe_reason = mask_feedback_text(reason)
    safe_sql = mask_feedback_text(previous_sql or "")
    from dms_core.harness_sec import enabled as harness_enabled
    from dms_core.harness_sec import provider_context

    if harness_enabled():
        data = provider_context(values=f"{safe_sql}\n{safe_reason}")
        return f"{question}\n{data}"
    return f"{question}\n\nprevious_sql:\n{safe_sql}\n\nfeedback:\n{safe_reason}"


#: Pre-run refusals the second reading feeds back. Hostile stays in
#: ``_NO_RETRY_HEADS`` and is not pasted into the prompt.
_SECOND_RECOVER_HEADS = frozenset(
    {
        "statement_not_allowed",
        "sql_not_analyzable",
        "multi_statement",
    }
)


def _refusal_head(why: str) -> str:
    return why.split(":", 1)[0]


def _no_model_retry(why: str, extra: frozenset[str]) -> bool:
    """True when this checker reason must abstain without another model call."""
    if why in extra:
        return True
    return _refusal_head(why) in _NO_RETRY_HEADS


class AskCallBudget:
    """One insights cap for the first reading, the second reading, and retries."""

    def __init__(self) -> None:
        self.cap = insights_call_cap()
        self.used = 0

    def allow(self) -> bool:
        return self.used < self.cap

    def take(self) -> bool:
        if not self.allow():
            return False
        self.used += 1
        return True


def _can_retry(*, retries: int, budget: AskCallBudget) -> bool:
    return retries < MAX_SQL_RETRIES and budget.allow()


def _served_outcome(env: dict[str, Any]) -> str:
    """Log ``served`` only when the envelope is not an abstain."""
    if not env.get("abstained"):
        return "served"
    prefix = "GEN-01: "
    for item in env.get("assumptions") or []:
        text = str(item)
        if text.startswith(prefix):
            reason = text[len(prefix):].strip()
            if reason and reason != "served":
                return reason
    return "abstain"


def _finish_attempt(
    env: dict[str, Any],
    *,
    attempts: list[dict[str, Any]],
    prompt: str,
    payload: dict[str, Any] | None,
    sql: str,
    dialect: str,
) -> dict[str, Any]:
    attempts.append(
        loop_entry(
            prompt=prompt,
            payload=payload,
            sql=sql,
            outcome=_served_outcome(env),
            dialect=dialect,
        )
    )
    return env


def _model_called(payload: dict[str, Any] | None, loop: list[dict[str, Any]] | None) -> bool:
    if generate_model_called(payload):
        return True
    for attempt in loop or []:
        raw = attempt.get("raw_reply")
        if isinstance(raw, dict) and generate_model_called(raw):
            return True
        if attempt.get("model") or attempt.get("provider") or attempt.get("key"):
            return True
    return False


def _tag_rung(attempts: list[dict[str, Any]], schema_ladder: Any) -> None:
    """Stamp the rung that produced the attempt just recorded. Flag off: no-op."""
    if schema_ladder is None or not schema_ladder.pending_rung or not attempts:
        return
    item = attempts[-1]
    if item.get("rung"):
        return
    item["rung"] = schema_ladder.pending_rung
    model = item.get("model")
    if isinstance(model, str) and model:
        item["served_model"] = model
    if item.get("outcome") == "served":
        item["repair"] = f"repair_ok@{schema_ladder.pending_rung}"


def _schema_dispatch(
    *,
    schema_ladder: Any,
    outcome: str,
    sql: str,
    ctx: dict[str, Any],
    question: str,
    payload: dict[str, Any] | None,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    model_sql: Callable[[dict[str, Any] | None], str | None],
    budget: AskCallBudget,
    attempts: list[dict[str, Any]],
    dialect: str,
) -> tuple[str, Any] | None:
    """None keeps today's retry. ``abstain`` / ``retry`` only when the flag is on."""
    if schema_ladder is None:
        return None
    from dms_executor.schema_retry import (
        feedback_payload,
        route_refused,
    )

    plan = schema_ladder.plan(
        outcome=outcome,
        sql=sql,
        attempts=attempts,
        budget=budget,
        question=question,
    )
    if plan is None:
        return None
    if plan.abstain:
        return ("abstain", plan.abstain)
    if not budget.take():
        return ("abstain", f"schema_repair_exhausted:{plan.kind}")
    nxt = dict(ctx)
    if plan.schema_slice is not None:
        nxt = schema_ladder.attach_schema(nxt, question, plan.schema_slice)
    nxt["sql_loop_feedback"] = feedback_payload(plan, previous_sql=sql, reason=outcome)
    nxt.pop("route_hint", None)
    if plan.route_hint == "escalate":
        nxt["route_hint"] = "escalate"
    try:
        got = compute(nxt)
    except Exception:  # noqa: BLE001 - a missed repair rung reconfirms
        got = None
    refused = plan.route_hint == "escalate" and route_refused(
        got if isinstance(got, dict) else None
    )
    produced = model_sql(got) if isinstance(got, dict) else None
    if refused or not produced:
        attempts.append(
            loop_entry(
                prompt=plan.prompt,
                payload=got if isinstance(got, dict) else payload,
                sql=None,
                outcome="route_refused" if refused else f"schema_repair_exhausted:{plan.kind}",
                dialect=dialect,
            )
        )
        _tag_rung(attempts, schema_ladder)
        if attempts:
            attempts[-1]["error_kind"] = plan.kind
        return ("abstain", f"schema_repair_exhausted:{plan.kind}")
    return ("retry", got)


def _shape_flag_on() -> bool:
    """True only when ``DMS_SHAPE_CHECK`` is the digit 1. Unset is off."""
    return os.environ.get("DMS_SHAPE_CHECK", "0").strip() == "1"


def _shape_rung():
    """#570's ladder supplies ``shape_rung`` once it has that name.

    Until then this is ``dms_executor.shape_check.shape_rung``. The flag-off
    path does not import either module.
    """
    import importlib

    try:
        module = importlib.import_module("dms_executor.ask_ladder")
    except ImportError:
        module = None
    if module is not None:
        found = getattr(module, "shape_rung", None)
        if callable(found):
            return found
    from dms_executor.shape_check import shape_rung

    return shape_rung


def _shape_reconfirm(
    abstain: Callable[..., dict[str, Any]],
    attempts: list[dict[str, Any]],
    sql: str,
    retries: int,
    kind: str,
    reasons: list[str],
) -> dict[str, Any]:
    """Reconfirm. Rows and SQL are cleared so a misfit is not served."""
    env = abstain("shape_misfit", attempts, sql=sql, retries=retries)
    if not isinstance(env, dict):
        env = {}
    # Badge, abstained, and abstain_reason stay on the builder. This only
    # clears the served figure and attaches the typed reconfirm.
    env["rows"] = []
    env["values"] = []
    env["sql_used"] = None
    shown = "; ".join(reasons) if reasons else kind
    env["text"] = f"shape_misfit: {shown}"
    assumptions = [item for item in (env.get("assumptions") or []) if isinstance(item, str)]
    for item in reasons:
        line = f"shape_reason: {item}"
        if line not in assumptions:
            assumptions.append(line)
    env["assumptions"] = assumptions
    env["reconfirm"] = {
        "reason_code": "shape_misfit",
        "verdict": kind if kind in {"misfit", "unknown"} else "unknown",
        "reasons": list(reasons),
        "why": "shape_misfit",
        "closest_question": "",
    }
    return env


def _shape_after_execute(
    *,
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    dialect: str,
    ctx: dict[str, Any],
    attempts: list[dict[str, Any]],
    prompt: str,
    payload: dict[str, Any] | None,
    budget: AskCallBudget,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    abstain: Callable[..., dict[str, Any]],
    retries: int,
    shape_repairs: int,
) -> tuple[str, Any]:
    """``serve`` keeps today's path. ``repair`` and ``reconfirm`` do not serve.

    Flag off returns ``serve`` before any shape import or model call.
    """
    if not _shape_flag_on():
        return ("serve", None)
    ontology = ctx.get("shape_ontology")
    if ontology is None:
        ontology = ctx.get("ontology")
    try:
        verdict = _shape_rung()(
            question,
            sql,
            rows=rows,
            ontology=ontology,
            dialect=dialect,
        )
    except Exception:
        verdict = {"verdict": "unknown", "reasons": ["shape_call_failed"], "fix_hint": None}
    if not isinstance(verdict, dict):
        verdict = {"verdict": "unknown", "reasons": ["shape_call_failed"], "fix_hint": None}
    kind = verdict.get("verdict")
    raw_reasons = verdict.get("reasons")
    if isinstance(raw_reasons, list):
        reasons = [item for item in raw_reasons if isinstance(item, str)]
    else:
        reasons = []
    hint = verdict.get("fix_hint") if isinstance(verdict.get("fix_hint"), str) else None
    if kind in {"skipped", "fit"}:
        return ("serve", None)
    attempts.append(
        loop_entry(
            prompt=prompt,
            payload=payload,
            sql=sql,
            outcome="shape_unknown" if kind == "unknown" else "shape_misfit",
            dialect=dialect,
        )
    )
    if kind == "misfit" and shape_repairs < 1 and budget.take():
        reason = "shape_misfit"
        if hint:
            reason = f"{reason}\nfix_hint:\n{hint}"
        repair_prompt = feedback_prompt(question, previous_sql=sql, reason=reason)
        feedback = {
            "previous_sql": mask_feedback_text(sql),
            "reason": mask_feedback_text(reason),
            "prompt": repair_prompt,
            "repair_hint": {
                "kind": "shape_misfit",
                "fix_hint": mask_feedback_text(hint or ""),
                "reasons": [mask_feedback_text(item) for item in reasons],
            },
        }
        nxt = dict(ctx)
        nxt["sql_loop_feedback"] = feedback
        try:
            got = compute(nxt)
        except Exception:
            got = None
        return (
            "repair",
            {
                "current": got if isinstance(got, dict) else None,
                "reason": reason,
                "shape_repairs": shape_repairs + 1,
                "retries": retries + 1,
            },
        )
    return (
        "reconfirm",
        _shape_reconfirm(
            abstain,
            attempts,
            sql,
            retries,
            str(kind or "unknown"),
            reasons,
        ),
    )


def _judge_blocks(
    payload: dict[str, Any] | None,
    abstain: Callable[..., dict[str, Any]],
    attempts: list[dict[str, Any]],
    sql: str,
    retries: int,
) -> dict[str, Any] | None:
    """None when the judge passed or the harness flag is off."""
    from dms_core.harness_sec import enabled as harness_enabled
    from dms_core.harness_sec import judge_step

    if not harness_enabled():
        return None
    verdict = judge_step(payload)
    if verdict["passed"]:
        return None
    return abstain("judge_refused", attempts, sql=sql, retries=retries)


def run_model_loop(
    *,
    question: str,
    ctx: dict[str, Any],
    payload: dict[str, Any] | None,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    warehouse: Path | None,
    dialect: str,
    model_sql: Callable[[dict[str, Any] | None], str | None],
    check: Callable[[str], str | None],
    submit_sql: Callable[[str, list[dict[str, Any]]], dict[str, Any]],
    abstain: Callable[..., dict[str, Any]],
    empty_answer: Callable[[str, list[dict[str, Any]]], dict[str, Any]],
    attempts: list[dict[str, Any]],
    no_retry_reasons: frozenset[str] = frozenset(),
    recover_failures: bool = False,
    budget: AskCallBudget,
    schema_ladder: Any = None,
    grants: set[str] | None = None,
) -> dict[str, Any]:
    """Bind table grants for the harness, then run the loop.

    ``grants`` is ignored while ``DMS_HARNESS_SEC`` is off. The loop body
    is unchanged.
    """
    from dms_executor.harness_sql import bind_scope, reset_scope

    token = bind_scope(set(grants)) if grants is not None else None
    try:
        return _run_model_loop_inner(
            question=question,
            ctx=ctx,
            payload=payload,
            compute=compute,
            warehouse=warehouse,
            dialect=dialect,
            model_sql=model_sql,
            check=check,
            submit_sql=submit_sql,
            abstain=abstain,
            empty_answer=empty_answer,
            attempts=attempts,
            no_retry_reasons=no_retry_reasons,
            recover_failures=recover_failures,
            budget=budget,
            schema_ladder=schema_ladder,
        )
    finally:
        if token is not None:
            reset_scope(token)


def _run_model_loop_inner(
    *,
    question: str,
    ctx: dict[str, Any],
    payload: dict[str, Any] | None,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    warehouse: Path | None,
    dialect: str,
    model_sql: Callable[[dict[str, Any] | None], str | None],
    check: Callable[[str], str | None],
    submit_sql: Callable[[str, list[dict[str, Any]]], dict[str, Any]],
    abstain: Callable[..., dict[str, Any]],
    empty_answer: Callable[[str, list[dict[str, Any]]], dict[str, Any]],
    attempts: list[dict[str, Any]],
    no_retry_reasons: frozenset[str] = frozenset(),
    recover_failures: bool = False,
    budget: AskCallBudget,
    schema_ladder: Any = None,
) -> dict[str, Any]:
    """Checker, read-only run, feedback retry.

    An empty result does not retry. It abstains until VALUE-EXISTS-01
    switches ``empty_result_reason``. Hostile, multi-statement, file-read,
    and ungranted SQL abstain on the first call.

    ``budget`` is the ask's one cap. The opening compute already took a
    call. Retries take from what is left. They do not start a new cap.
    ``schema_ladder`` is set when ``DMS_SCHEMA_RETRY`` or ``DMS_SCALE_MISS``
    is on. Off, it stays None and this loop is the pre-ladder retry.

    ``recover_failures`` is the second reading only. It feeds back a reply
    with no SQL, a statement refused before execute, and an empty result.
    The next SQL still goes through ``check``. Hostile SQL does not.
    """
    retries = 0
    shape_repairs = 0
    null_repairs = 0
    current = payload if isinstance(payload, dict) else None
    reason: str | None = None
    prev_sql: str | None = None
    protected_sql: str | None = None
    if schema_ladder is not None:
        schema_ladder.begin()

    while True:
        prompt = feedback_prompt(question, previous_sql=prev_sql, reason=reason)
        if schema_ladder is not None and schema_ladder.prompt_suffix:
            prompt = prompt + "\n" + schema_ladder.prompt_suffix
        sql = model_sql(current)
        if not sql:
            attempts.append(
                loop_entry(
                    prompt=prompt,
                    payload=current,
                    sql=None,
                    outcome="no_sql",
                    dialect=dialect,
                )
            )
            from dms_executor.scale_miss import enabled as scale_miss_enabled

            if scale_miss_enabled():
                from dms_executor.scale_miss import empty_sql_askback, fill_empty_sql

                filled = fill_empty_sql(compute, ctx, question)
                if isinstance(filled, dict):
                    current = filled
                    continue
                return empty_sql_askback(question)
            if recover_failures and _can_retry(retries=retries, budget=budget):
                retries += 1
                budget.take()
                prev_sql = None
                reason = "pre_run_refusal:no_sql"
                current = _call(compute, ctx, prompt, reason, None)
                continue
            return abstain("no_sql", attempts, sql=None, retries=retries)

        if protected_sql:
            dropped = dropped_conjuncts(protected_sql, sql, dialect)
            if dropped is None:
                flag = "checker:filter_parse_failed"
                attempts.append(
                    loop_entry(
                        prompt=prompt,
                        payload=current,
                        sql=sql,
                        outcome=flag,
                        dialect=dialect,
                    )
                )
                if not _can_retry(retries=retries, budget=budget):
                    head = f"loop_exhausted:{flag}"
                    return abstain(head, attempts, sql=sql, retries=retries)
                retries += 1
                budget.take()
                prev_sql = sql
                reason = flag
                current = _call(compute, ctx, prompt, reason, sql)
                continue
            if dropped:
                attempts.append(
                    loop_entry(
                        prompt=prompt,
                        payload=current,
                        sql=sql,
                        outcome="filter_dropped",
                        dialect=dialect,
                    )
                )
                if not _can_retry(retries=retries, budget=budget):
                    head = "loop_exhausted:filter_dropped"
                    return abstain(head, attempts, sql=sql, retries=retries)
                retries += 1
                budget.take()
                prev_sql = sql
                reason = "filter_dropped"
                current = _call(compute, ctx, prompt, reason, sql)
                continue

        note_progress("sql")
        why = check(sql)
        if why and os.environ.get("DMS_JOIN_DECLARED_FK", "0").strip() == "1":
            from dms_executor.join_flags import join_repair_stop

            if join_repair_stop(why):
                attempts.append(
                    loop_entry(
                        prompt=prompt,
                        payload=current,
                        sql=sql,
                        outcome=f"checker:{mask_feedback_text(why)}",
                        dialect=dialect,
                    )
                )
                return abstain(why, attempts, sql=sql, retries=retries)
        if why:
            safe_why = mask_feedback_text(why)
            outcome = f"checker:{safe_why}"
            attempts.append(
                loop_entry(
                    prompt=prompt,
                    payload=current,
                    sql=sql,
                    outcome=outcome,
                    dialect=dialect,
                )
            )
            _tag_rung(attempts, schema_ladder)
            if why in no_retry_reasons:
                return abstain(why, attempts, sql=sql, retries=retries)
            if (
                str(why).startswith("explain:")
                and os.environ.get("DMS_EXPLAIN_REPAIR_TRACE", "0").strip() == "1"
            ):
                from dms_executor.explain_repair import facts_bound, repair_explain

                if facts_bound():
                    return repair_explain(
                        asked=question,
                        sql=sql,
                        why=why,
                        compute=compute,
                        ctx=ctx,
                        budget=budget,
                        check=check,
                        submit_ok=lambda statement, _got: submit_sql(statement, attempts),
                        abstain_direct=lambda reason, failed: abstain(
                            reason, attempts, sql=failed, retries=retries
                        ),
                    )
            schema_step = _schema_dispatch(
                schema_ladder=schema_ladder,
                outcome=outcome,
                sql=sql,
                ctx=ctx,
                question=question,
                payload=current,
                compute=compute,
                model_sql=model_sql,
                budget=budget,
                attempts=attempts,
                dialect=dialect,
            )
            if schema_step is not None:
                if schema_step[0] == "abstain":
                    return abstain(schema_step[1], attempts, sql=sql, retries=retries)
                protected_sql = sql
                prev_sql = sql
                reason = outcome
                current = schema_step[1]
                continue
            blocked = _no_model_retry(why, no_retry_reasons)
            if recover_failures and _refusal_head(why) in _SECOND_RECOVER_HEADS:
                blocked = False
            if blocked or not _can_retry(retries=retries, budget=budget):
                head = outcome if blocked else f"loop_exhausted:{outcome}"
                return abstain(head, attempts, sql=sql, retries=retries)
            # F-TBD-110: after value_not_found the named column's value may change.
            from dms_executor.stated_values import repair_protected_sql

            protected_sql = repair_protected_sql(sql, why, dialect)
            retries += 1
            budget.take()
            prev_sql = sql
            reason = outcome
            current = _call(compute, ctx, prompt, reason, sql)
            continue

        if warehouse is None or not Path(warehouse).is_file():
            outcome = "checker:warehouse_missing"
            attempts.append(
                loop_entry(
                    prompt=prompt, payload=current, sql=sql, outcome=outcome, dialect=dialect
                )
            )
            return abstain(outcome, attempts, sql=sql, retries=retries)

        rows, exec_err = run_readonly(sql, Path(warehouse), prompt=prompt)
        head = (exec_err or "").split(":", 1)[0]
        if head in _HARNESS_STOP:
            attempts.append(
                loop_entry(
                    prompt=prompt,
                    payload=current,
                    sql=sql,
                    outcome=f"checker:{exec_err}",
                    dialect=dialect,
                )
            )
            return abstain(exec_err or "ungranted", attempts, sql=sql, retries=retries)
        if exec_err in _REFUSED_SHAPES:
            # Not one SELECT. The first reading stops. The second reading
            # feeds the refusal back and still checks the next SQL.
            attempts.append(
                loop_entry(
                    prompt=prompt,
                    payload=current,
                    sql=sql,
                    outcome=f"checker:{exec_err}",
                    dialect=dialect,
                )
            )
            if recover_failures and _can_retry(retries=retries, budget=budget):
                retries += 1
                budget.take()
                prev_sql = sql
                reason = f"pre_run_refusal:{exec_err}"
                current = _call(compute, ctx, prompt, reason, sql)
                continue
            return abstain(exec_err, attempts, sql=sql, retries=retries)
        if exec_err:
            # A typed code from run_readonly. The database message never gets
            # here. The name in it is one the SQL wrote, so it is masked like
            # the SQL itself.
            outcome = f"db_error:{mask_feedback_text(exec_err)}"
            attempts.append(
                loop_entry(
                    prompt=prompt, payload=current, sql=sql, outcome=outcome, dialect=dialect
                )
            )
            _tag_rung(attempts, schema_ladder)
            protected_sql = sql
            schema_step = _schema_dispatch(
                schema_ladder=schema_ladder,
                outcome=outcome,
                sql=sql,
                ctx=ctx,
                question=question,
                payload=current,
                compute=compute,
                model_sql=model_sql,
                budget=budget,
                attempts=attempts,
                dialect=dialect,
            )
            if schema_step is not None:
                if schema_step[0] == "abstain":
                    return abstain(schema_step[1], attempts, sql=sql, retries=retries)
                prev_sql = sql
                reason = outcome
                current = schema_step[1]
                continue
            if not _can_retry(retries=retries, budget=budget):
                head = f"loop_exhausted:{outcome}"
                return abstain(head, attempts, sql=sql, retries=retries)
            retries += 1
            budget.take()
            prev_sql = sql
            reason = outcome
            current = _call(compute, ctx, prompt, reason, sql)
            continue

        got = rows or []
        action, detail = _shape_after_execute(
            question=question,
            sql=sql,
            rows=got,
            dialect=dialect,
            ctx=ctx,
            attempts=attempts,
            prompt=prompt,
            payload=current,
            budget=budget,
            compute=compute,
            abstain=abstain,
            retries=retries,
            shape_repairs=shape_repairs,
        )
        if action == "reconfirm":
            return detail
        if action == "repair":
            shape_repairs = int(detail["shape_repairs"])
            retries = int(detail["retries"])
            prev_sql = sql
            reason = str(detail["reason"])
            current = detail["current"]
            if not protected_sql:
                protected_sql = sql
            continue
        judge_stop = _judge_blocks(current, abstain, attempts, sql, retries)
        if judge_stop is not None:
            return judge_stop
        if not got:
            decision = empty_result_reason(sql)
            if decision:
                attempts.append(
                    loop_entry(
                        prompt=prompt,
                        payload=current,
                        sql=sql,
                        outcome=decision,
                        dialect=dialect,
                    )
                )
                if recover_failures and _can_retry(retries=retries, budget=budget):
                    retries += 1
                    budget.take()
                    prev_sql = sql
                    reason = decision
                    current = _call(compute, ctx, prompt, reason, sql)
                    continue
                return abstain(decision, attempts, sql=sql, retries=retries)
            env = _finish_attempt(
                empty_answer(sql, attempts),
                attempts=attempts,
                prompt=prompt,
                payload=current,
                sql=sql,
                dialect=dialect,
            )
            _tag_rung(attempts, schema_ladder)
            return env
        null_why = all_null_computed_reason(sql, got, dialect)
        if null_why and null_repairs < 1 and _can_retry(retries=retries, budget=budget):
            attempts.append(
                loop_entry(
                    prompt=prompt,
                    payload=current,
                    sql=sql,
                    outcome=null_why,
                    dialect=dialect,
                )
            )
            null_repairs += 1
            retries += 1
            budget.take()
            prev_sql = sql
            reason = null_why
            current = _call(compute, ctx, prompt, reason, sql)
            continue
        env = _finish_attempt(
            submit_sql(sql, attempts),
            attempts=attempts,
            prompt=prompt,
            payload=current,
            sql=sql,
            dialect=dialect,
        )
        _tag_rung(attempts, schema_ladder)
        return env


def _call(
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    ctx: dict[str, Any],
    prompt: str,
    reason: str,
    previous_sql: str | None,
) -> dict[str, Any] | None:
    feedback = {
        "previous_sql": mask_feedback_text(previous_sql or ""),
        "reason": mask_feedback_text(reason),
        "prompt": prompt,
    }
    nxt = dict(ctx)
    nxt["sql_loop_feedback"] = feedback
    try:
        got = compute(nxt)
    except Exception:
        return None
    return got if isinstance(got, dict) else None


def _clear_credit(env: dict[str, Any]) -> None:
    """No model call: drop credit fields so none does not name a model.

    Absent is null for readers. Writing the keys, even as null, changes
    flag-off bytes versus f9ffc3e (those envelopes omitted them) and
    ``ov_key_id`` puts ``ov_`` on the envelope.
    """
    env.pop("served_model", None)
    env.pop("served_provider", None)
    env.pop("ov_key_id", None)


def _stamp_reported(
    env: dict[str, Any], *, model: str, provider: str | None, key: str | None
) -> None:
    env["served_attribution"] = "reported"
    env["served_model"] = model
    if provider:
        env["served_provider"] = provider
    # Main never sends this key. Only the extract loop may add it.
    if key and cloop_b_enabled():
        env["ov_key_id"] = key


def apply_sql_credit(
    env: dict[str, Any],
    payload: dict[str, Any] | None,
    loop: list[dict[str, Any]] | None,
    *,
    dialect: str,
) -> None:
    """Name the model only when the served SQL is one a model attempt wrote.

    With ``DMS_CLOOP_B`` off, this is a no-op besides dropping ``ov_key_id``.
    Main never sends that key, and ``with_served_attribution`` has already
    set ``served_attribution``. The rewrite runs only when the flag is on.
    """
    if not cloop_b_enabled():
        env.pop("ov_key_id", None)
        return
    _apply_sql_credit(env, payload, loop, dialect=dialect)


def _apply_sql_credit(
    env: dict[str, Any],
    payload: dict[str, Any] | None,
    loop: list[dict[str, Any]] | None,
    *,
    dialect: str,
) -> None:
    """Name the model only when the served SQL is one a model attempt wrote.

    Every path sets ``served_attribution``. ``reported`` is a loop attempt,
    or the payload SQL when the loop did not write a different statement,
    and only with a model plus a key or provider. ``missing`` means a model
    call happened and nothing it wrote was served. ``none`` means no model
    call; the credit fields are null.
    """
    served = env.get("sql_used")
    served_s = served if isinstance(served, str) else None
    called = _model_called(payload if isinstance(payload, dict) else None, loop)
    match: dict[str, Any] | None = None
    loop_wrote_other = False
    for attempt in loop or []:
        if not attempt.get("model_wrote"):
            continue
        attempt_dialect = _text(attempt.get("dialect")) or dialect
        same = sql_byte_equal(served_s, _text(attempt.get("sql")), attempt_dialect)
        if same and match is None:
            match = attempt
        elif not same:
            loop_wrote_other = True
    if match is not None:
        model = _text(match.get("model"))
        provider = _text(match.get("provider"))
        key = _text(match.get("key"))
        if model and (key or provider):
            _stamp_reported(env, model=model, provider=provider, key=key)
            return
        env["served_attribution"] = "missing"
        return
    if isinstance(payload, dict) and not loop_wrote_other:
        from cortex_client.compute import insights_query_sql

        raw = _text(payload.get("query_sql")) or insights_query_sql(payload)
        if raw and sql_byte_equal(served_s, raw, dialect):
            model = _text(payload.get("served_model"))
            provider = _text(payload.get("served_provider"))
            key = _key_id(payload)
            if model and (key or provider):
                _stamp_reported(env, model=model, provider=provider, key=key)
                return
            env["served_attribution"] = "missing" if called else "none"
            if env["served_attribution"] == "none":
                _clear_credit(env)
            return
    if called:
        env["served_attribution"] = "missing"
        return
    env["served_attribution"] = "none"
    _clear_credit(env)
