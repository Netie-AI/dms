"""DMS_AI_FLOOR_DIRECT. Default off. The digit 1 only.

The AI floor without the Cortex think step. One harness, any database:

  describe the database that executes (tables, columns, keys, a few values)
  retrieve the tables that fit the question when the schema is large
  OpenVault role ``sql`` writes one SELECT
  check: one read-only SELECT, granted tables, then execute read-only
  every failed attempt (SQL, the exact database error, the model) is kept
  and fed into the next attempt; from attempt 3 the role is ``reason``
  (OpenVault picks the stronger model)

The database does every sum and grouping. Every row the query produces
returns and is stored. The model sees a 50-row preview plus the exact
row_count and schema. Slow queries time out. Abstain only on an ungranted
table or a statement that is not a read-only SELECT. A miss after the last
attempt states no figure and keeps the first failure reason. No provider
and no model id are named here.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
import urllib.error
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from dms_core.ov_chat import (
    CODE_BUDGET,
    CODE_DEADLINE,
    CODE_KEY_MISSING,
    CODE_UNAUTHORIZED,
    CODE_URL_MISSING,
    Egress,
    OvBusy,
    OvCallError,
    Sends,
    busy_reason,
    is_busy_reason,
    is_egress_denied,
    retry_after_seconds,
)

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.result_store import PREVIEW_ROWS, store_rows

DIRECT_ENV = "DMS_AI_FLOOR_DIRECT"
ATTEMPTS_ENV = "DMS_AI_FLOOR_ATTEMPTS"
TIMEOUT_ENV = "DMS_AI_FLOOR_CALL_TIMEOUT_S"
SCHEMA_CHARS_ENV = "DMS_AI_FLOOR_SCHEMA_CHARS"
ROW_CAP = PREVIEW_ROWS
DEFAULT_ATTEMPTS = 4
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_OV_URL = "http://127.0.0.1:5000"
DEFAULT_SCHEMA_CHARS = 40000  # about 10k tokens; a small schema goes in whole
ESCALATE_FROM = 3
#: OpenVault answers that no further attempt in this ask can cure.
_OV_STOP = frozenset(
    {CODE_BUDGET, CODE_DEADLINE, CODE_KEY_MISSING, CODE_UNAUTHORIZED, CODE_URL_MISSING}
)
SAMPLE_VALUES = 3
MAX_OUT_TOKENS = 1500
#: EGRESS-GATE-01: what the floor sends. The question, the schema with a few
#: sample values per column, and the rows of earlier attempts. Raw today (#272).
SENDS = frozenset({Sends.QUESTION, Sends.SCHEMA, Sends.SAMPLES, Sends.ROWS})


def enabled(env: Mapping[str, str] | None = None) -> bool:
    source = os.environ if env is None else env
    return str(source.get(DIRECT_ENV) or "").strip() == "1"


def _env_num(name: str, default: float) -> float:
    raw = str(os.environ.get(name) or "").strip()
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _constraint_names(value: Any) -> list[str]:
    """Column names from a DuckDB constraint payload (list or text)."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip().strip("[]{}")
    out: list[str] = []
    for part in text.split(","):
        name = part.strip().strip("'\"")
        if name:
            out.append(name)
    return out


# ---------------------------------------------------------------- database
class Db:
    """Read-only handle on the database that executes. DuckDB or SQLite."""

    def __init__(self, path: Path | str, dialect: str | None = None) -> None:
        self.path = Path(path)
        self.dialect = dialect or (
            "sqlite" if self.path.suffix in {".sqlite", ".db", ".sqlite3"} else SERVING_DIALECT
        )
        self.con: Any
        if self.dialect == "sqlite":
            self.con = sqlite3.connect(
                f"file:{self.path}?mode=ro", uri=True, check_same_thread=False
            )
        else:
            # Lake files open only through the registry: one read-only parent
            # per file, so this never clashes with serving or ingest.
            from dms_executor.lake_registry import open_lake

            self.con = open_lake(self.path)

    def close(self) -> None:
        try:
            self.con.close()
        except Exception:  # noqa: BLE001
            pass

    def __enter__(self) -> Db:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def run(
        self, sql: str, cap: int | None = None
    ) -> tuple[list[str], list[tuple[Any, ...]], bool]:
        """Execute ``sql``. Star unions match by name. Every row is stored. ``cap`` is ignored."""
        _ = cap
        from dms_executor.sql_loop import align_star_union_sql

        sql = align_star_union_sql(sql, self.dialect)
        cur = self.con.execute(sql)
        cols = [c[0] for c in (cur.description or [])]
        raw = [tuple(r) for r in cur.fetchall()]
        store_rows(cols, [dict(zip(cols, row, strict=False)) for row in raw], sql=sql)
        return cols, raw, False

    def tables(self) -> list[str]:
        if self.dialect == "sqlite":
            q = (
                "select name from sqlite_master where type in ('table','view') and "
                "name not like 'sqlite_%' order by name"
            )
        else:
            q = (
                "select table_schema, table_name from information_schema.tables where "
                "table_schema not in ('information_schema','pg_catalog') order by 1, 2"
            )
            return [
                n if sch == "main" else f"{sch}.{n}" for sch, n in self.con.execute(q).fetchall()
            ]
        return [r[0] for r in self.con.execute(q).fetchall()]

    @staticmethod
    def _split(table: str) -> tuple[str, str]:
        if "." in table:
            sch, name = table.split(".", 1)
            return sch, name
        return "main", table

    def _ref(self, table: str) -> str:
        if self.dialect != "sqlite" and "." in table:
            sch, name = self._split(table)
            return f'"{sch}"."{name}"'
        return f'"{table}"'

    def columns(self, table: str) -> list[tuple[str, str, bool]]:
        if self.dialect == "sqlite":
            rows = self.con.execute(f'pragma table_info("{table}")').fetchall()
            return [(r[1], r[2] or "", bool(r[5])) for r in rows]
        sch, name = self._split(table)
        rows = self.con.execute(
            "select column_name, data_type from information_schema.columns where "
            "table_schema = ? and table_name = ? order by ordinal_position",
            [sch, name],
        ).fetchall()
        pks = {item.lower() for item in self._constraint_cols(sch, name, "PRIMARY KEY")}
        return [(r[0], r[1], str(r[0]).lower() in pks) for r in rows]

    def foreign_keys(self, table: str) -> list[tuple[str, str, str]]:
        if self.dialect == "sqlite":
            try:
                rows = self.con.execute(f'pragma foreign_key_list("{table}")').fetchall()
            except Exception:  # noqa: BLE001
                return []
            return [(r[3], r[2], r[4] or "") for r in rows]
        sch, name = self._split(table)
        try:
            rows = self.con.execute(
                "select constraint_column_names, referenced_table, "
                "referenced_column_names from duckdb_constraints() "
                "where constraint_type = 'FOREIGN KEY' and table_name = ? "
                "and schema_name = ?",
                [name, sch],
            ).fetchall()
        except Exception:  # noqa: BLE001
            return []
        out: list[tuple[str, str, str]] = []
        for columns, referenced, referenced_columns in rows:
            child_cols = _constraint_names(columns)
            parent_cols = _constraint_names(referenced_columns)
            parent = str(referenced or "").strip()
            for col, ref_col in zip(child_cols, parent_cols, strict=False):
                if col and parent and ref_col:
                    out.append((col, parent, ref_col))
        return out

    def _constraint_cols(self, schema: str, table: str, kind: str) -> list[str]:
        try:
            rows = self.con.execute(
                "select constraint_column_names from duckdb_constraints() "
                "where constraint_type = ? and table_name = ? and schema_name = ?",
                [kind, table, schema],
            ).fetchall()
        except Exception:  # noqa: BLE001
            return []
        names: list[str] = []
        for (raw,) in rows:
            names.extend(_constraint_names(raw))
        return names

    def ddl(self, table: str) -> str:
        if self.dialect != "sqlite":
            return ""
        try:
            row = self.con.execute(
                "select sql from sqlite_master where type='table' and name = ?", [table]
            ).fetchone()
        except Exception:  # noqa: BLE001
            return ""
        return str(row[0]).strip() if row and row[0] else ""

    def example_rows(self, table: str, k: int = 3, withhold: Collection[str] = ()) -> str:
        """A few real rows. A cell in a ``withhold`` column is not sent (FLOOR-PII-01)."""
        try:
            cur = self.con.execute(f"select * from {self._ref(table)} limit {k}")
            cols = [c[0] for c in cur.description]
            rows = cur.fetchall()
        except Exception:  # noqa: BLE001
            return ""
        if not rows:
            return ""
        hidden = {str(c).casefold() for c in withhold}
        body = "\n".join(
            "\t".join(
                WITHHELD if str(col).casefold() in hidden else str(v)[:60]
                for col, v in zip(cols, r, strict=False)
            )
            for r in rows
        )
        return f"\n/* {len(rows)} example rows:\n" + "\t".join(cols) + "\n" + body + "\n*/"

    def samples(self, table: str, column: str, k: int = SAMPLE_VALUES) -> list[str]:
        q = (
            f'select distinct "{column}" from {self._ref(table)} '
            f'where "{column}" is not null limit {k}'
        )
        try:
            return [str(r[0])[:40] for r in self.con.execute(q).fetchall()]
        except Exception:  # noqa: BLE001
            return []


def _quote(dialect: str) -> str:
    return "SQLite" if dialect == "sqlite" else "DuckDB"


_WORD = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for word in _WORD.findall(text.lower().replace("_", " ")):
        out.add(word)
        if len(word) > 4 and word.endswith("s"):
            out.add(word[:-1])
    return out


def describe(
    db: Db, question: str, grantable: set[str] | None, budget: int
) -> tuple[str, list[str], int]:
    """Schema text for the prompt, the tables in it, and how many tables exist.

    Every granted table goes in when it fits the budget. Otherwise tables are
    ranked by name and column overlap with the question (generic retrieval),
    and foreign-key neighbours of the picked tables follow them in.
    """
    names = [t for t in db.tables() if grantable is None or t.lower() in grantable]
    blocks: dict[str, str] = {}
    fks: dict[str, list[tuple[str, str, str]]] = {}
    score: dict[str, float] = {}
    q = _tokens(question)
    for t in names:
        cols = db.columns(t)
        fks[t] = db.foreign_keys(t)
        lines = [f"TABLE {t} ("]
        hit = len(q & _tokens(t)) * 3.0
        personal: set[str] = set()
        for name, typ, pk in cols:
            extra = " PRIMARY KEY" if pk else ""
            vals = ""
            sample: list[str] = []
            if "char" in typ.lower() or "text" in typ.lower() or typ == "":
                sample = db.samples(t, name)
            # FLOOR-PII-01 (#931): a personal-data column sends no values.
            if _personal(t, name, sample):
                personal.add(name)
                vals = f" e.g. {WITHHELD}"
            elif sample:
                vals = " e.g. " + ", ".join(repr(v) for v in sample)
            lines.append(f"  {name} {typ}{extra}{vals}")
            hit += len(q & _tokens(name))
        for col, ref, refcol in fks[t]:
            lines.append(f"  FOREIGN KEY ({col}) REFERENCES {ref}({refcol})")
        lines.append(")")
        # The database's own DDL keeps column comments and constraints the
        # owner wrote; a few real rows show formats (the published
        # text-to-SQL prompt shape). Both are generic, from the DB itself.
        native = db.ddl(t)
        head = native if native else "\n".join(lines)
        blocks[t] = head + db.example_rows(t, withhold=personal)
        score[t] = hit
    total = sum(len(b) for b in blocks.values())
    if total <= budget:
        chosen = names
    else:
        ranked = sorted(names, key=lambda t: -score[t])
        chosen, used = [], 0
        for t in ranked:
            if t in chosen:
                continue
            for cand in [t] + [ref for _c, ref, _r in fks.get(t, []) if ref in blocks]:
                if cand in chosen or used + len(blocks[cand]) > budget:
                    continue
                chosen.append(cand)
                used += len(blocks[cand])
        if not chosen and ranked:
            # One table wider than the budget. Over budget beats an empty
            # schema: the model gets the best-ranked table, not nothing.
            chosen = [ranked[0]]
    return "\n\n".join(blocks[t] for t in chosen), chosen, len(names)


# ---------------------------------------------------------------- checks
_SELECT_HEAD = re.compile(r"(?is)^\s*(with|select)\b")


#: Row sources besides a table. An allowlist: each one makes rows from its own arguments
#: only. Any other function in FROM can read the catalog (``duckdb_tables()``), a table
#: named in a string (``query('select ...')``) or a file, so it needs a grant it cannot have.
_ROW_SOURCES = frozenset({"generate_series", "range", "unnest", "json_each", "json_tree"})


def _fold(name: object) -> str:
    """ASCII case only, the way both engines match a name."""
    return re.sub(r"[A-Z]+", lambda m: m.group(0).lower(), str(name or ""))


def _reads_cte(table: Any, dialect: str) -> bool:
    """True when a WITH around ``table`` binds its name. Scope, not spelling.

    A qualified name is never a CTE. In DuckDB a CTE body sees the CTEs before it, and
    itself only in the step of a WITH RECURSIVE; any other use reads the stored table.
    SQLite binds every CTE of the WITH.
    """
    from sqlglot import exp

    if table.args.get("db") or table.args.get("catalog"):
        return False
    name = _fold(table.name)
    trail: list[Any] = [table]
    node = table.parent
    while node is not None:
        child = trail[-1]
        if isinstance(node, exp.With):
            ctes = list(node.expressions)
            at = next((i for i, cte in enumerate(ctes) if cte is child), 0)
            seen = ctes if dialect == "sqlite" else ctes[:at]
            if any(_fold(cte.alias) == name for cte in seen):
                return True
            body = child.this if isinstance(child, exp.CTE) else None
            if (
                node.args.get("recursive")
                and _fold(child.alias) == name
                and isinstance(body, exp.Union)
                and any(step is body.expression for step in trail)
            ):
                return True
        else:
            # sqlglot 28 renamed this arg to ``with_``.
            with_ = node.args.get("with") or node.args.get("with_")
            if isinstance(with_, exp.With) and with_ is not child:
                if any(_fold(cte.alias) == name for cte in with_.expressions):
                    return True
        trail.append(node)
        node = node.parent
    return False


def _ungranted_source(tree: Any, sql: str, dialect: str, grantable: set[str]) -> str | None:
    """The first thing ``sql`` reads rows from that no grant covers, or None."""
    from sqlglot import exp

    for node in tree.find_all(exp.Table, exp.From, exp.Join, exp.Lateral):
        source = node.this
        if isinstance(node, exp.Table) and isinstance(source, exp.Identifier):
            name = node.name.lower()
            qual = f"{node.db}.{node.name}".lower() if node.db else name
            if name in grantable or qual in grantable or _reads_cte(node, dialect):
                continue
            return str(node.name)
        if isinstance(source, (exp.Unnest, exp.GenerateSeries)):
            continue
        if isinstance(source, exp.Func):
            called = source.name if isinstance(source, exp.Anonymous) else source.sql_name()
            if _fold(called) not in _ROW_SOURCES:
                return str(called)
        elif isinstance(node, exp.Table):
            return str(node.name or "unnamed source")
    return _engine_only_source(tree, sql) if dialect == SERVING_DIALECT else None


def _engine_only_source(tree: Any, sql: str) -> str | None:
    """A source DuckDB's own parse reads and sqlglot's does not name, or None.

    sqlglot reads DuckDB's ``(TABLE t)`` as a column called ``table``, so the walk above
    never sees ``t``. The engine that runs the text has the last word (parse only).
    """
    from sqlglot import exp

    from dms_executor.grant_struct import _duckdb_statements

    parsed = _duckdb_statements(sql)
    if isinstance(parsed, str):
        if parsed.startswith("explain:"):
            return None  # a syntax error: the engine tells the writer what is wrong
        if parsed != "statement_not_allowed":
            return "unreadable source"
        # DuckDB does not serialise a PIVOT. TABLE is reserved, so a bare column of that
        # name can only be the statement above.
        bare = (c.this for c in tree.find_all(exp.Column) if isinstance(c.this, exp.Identifier))
        hidden = any(_fold(c.name) == "table" and not c.args.get("quoted") for c in bare)
        return "unreadable source" if hidden else None
    named = {(_fold(t.db), _fold(t.name)) for t in tree.find_all(exp.Table)}
    todo: list[Any] = [parsed]
    while todo:
        node = todo.pop()
        if isinstance(node, list):
            todo.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        todo.extend(node.values())
        if "class" in node:
            continue
        kind = node.get("type")
        if kind == "BASE_TABLE":
            if (_fold(node.get("schema_name")), _fold(node.get("table_name"))) not in named:
                return str(node.get("table_name"))
        elif kind == "TABLE_FUNCTION":
            called = str((node.get("function") or {}).get("function_name") or "")
            if _fold(called) not in _ROW_SOURCES:
                return called or "unnamed source"
        elif kind == "SHOW_REF":
            return "unreadable source"  # SHOW, DESCRIBE or SUMMARIZE
    return None


def check_sql(sql: str, dialect: str, grantable: set[str] | None) -> str | None:
    """None when the SQL is one read-only SELECT over granted tables."""
    from sqlglot import exp

    from dms_executor.sql_loop import align_star_union_sql
    from dms_executor.sql_parse import parse_cached

    sql = align_star_union_sql(sql, dialect)
    try:
        trees = [t for t in parse_cached(sql, dialect) if t is not None]
    except Exception as exc:  # noqa: BLE001
        return f"sql_not_analyzable: {str(exc)[:200]}"
    if len(trees) != 1:
        return "multi_statement"
    tree = trees[0]
    if not isinstance(
        tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)
    ) and not _SELECT_HEAD.match(sql):
        return "statement_not_allowed"
    for bad in (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Command):
        if tree.find(bad) is not None:
            return "statement_not_allowed"
    if grantable is not None:
        source = _ungranted_source(tree, sql, dialect, grantable)
        if source is not None:
            return f"ungranted: {source}"
    return None


#: What the model sees in place of a personal-data value (FLOOR-PII-01, #931).
#: Withheld, not tokenised: this door writes SQL, and a token in a filter
#: would match nothing (rule 12).
WITHHELD = "[values withheld: personal data]"


def _personal(table: str, column: str, values: Sequence[object] = ()) -> bool:
    """True when the column is personal data. A classifier error fails closed."""
    from dms_core.pii import classify_column

    try:
        return bool(classify_column(column, list(values), table=table))
    except Exception:  # noqa: BLE001
        return True


def _feedback(error: Any) -> str:
    """A database or checker error with row values masked before the prompt."""
    from dms_executor.sql_loop import mask_feedback_text

    return mask_feedback_text(str(error or ""))


def _preview_withheld(preview: Mapping[str, Any], sql: str) -> dict[str, Any]:
    """An earlier attempt's result head with personal-data cells withheld.

    A column is withheld by its output name, by its values, or by any source
    column its lineage traces to, so an alias does not decide.
    """
    from dms_executor.sql_currency import served_column_sources

    cols = [str(c) for c in preview.get("columns") or []]
    rows = [list(r) for r in preview.get("rows") or []]
    try:
        sources = served_column_sources(sql) if sql else {}
    except Exception:  # noqa: BLE001
        sources = {}
    hide: set[int] = set()
    for i, col in enumerate(cols):
        values = [r[i] for r in rows if i < len(r)]
        leaves = sources.get(col.casefold(), frozenset())
        if _personal("", col, values) or any(
            _personal(leaf.rpartition(".")[0], leaf.rpartition(".")[2]) for leaf in leaves
        ):
            hide.add(i)
    shown = [[WITHHELD if i in hide else v for i, v in enumerate(r)] for r in rows]
    return {**preview, "rows": shown}


_DIRECT_STOP = ("ungranted", "statement_not_allowed", "multi_statement")


_DECLINE = re.compile(r"^(CANNOT|ASK)\s*:\s*(.+)$", re.S | re.I)


def _extract_sql(text: str) -> str:
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.S | re.I)
    body = (m.group(1) if m else text).strip().rstrip(";").strip()
    # A fenced block always goes to the checker, so a DELETE is named
    # statement_not_allowed instead of hiding behind no_sql.
    return body if (m or _SELECT_HEAD.match(body)) else ""


# ---------------------------------------------------------------- model call
def ov_chat(role: str, messages: list[dict[str, Any]], *, timeout: float) -> dict[str, Any]:
    """OpenVault chat through ``dms_core.ov_chat``. Routing stays in OpenVault.

    Only the role is sent. ``timeout`` is the model time once OpenVault has a
    slot; the queue wait is what is left of the ask deadline. A busy
    OpenVault raises ``OvBusy`` and is not retried here (DMS-OV-WAIT-01).
    """
    from dms_core.ov_chat import post_chat

    body = {"role": role, "messages": messages, "max_tokens": MAX_OUT_TOKENS, "temperature": 0}
    reply = post_chat(
        body,
        egress=Egress(role=role, sends=SENDS),
        upstream_s=timeout,
        default_base=DEFAULT_OV_URL,
    )
    if not isinstance(reply, dict):
        raise ValueError("model_reply_not_an_object")
    return reply


# ---------------------------------------------------------------- harness
def _prompt(
    question: str,
    schema: str,
    dialect: str,
    attempts: Sequence[Mapping[str, Any]],
    today: str | None = None,
) -> list[dict[str, Any]]:
    # Rules then DATABASE, marked. Date, question, and attempts sit after the
    # breakpoint so a 5-minute prefix read is not paid as a write on every ask.
    rules = (
        f"You write one read-only {_quote(dialect)} SELECT that answers the "
        f"user's question from the database below. "
        "Let the database do every count, sum, average and grouping. Use only "
        "tables and columns that exist below. "
        "Reply with exactly one SQL query in a ```sql block and nothing else. "
        "Only when no SQL can answer it, reply with one line instead: "
        "CANNOT: <reason> if the question asks to change data or the database "
        "has no data for it, or "
        "ASK: <one clarifying question> if it can be read in more than one "
        "materially different way."
    )
    database = f"DATABASE ({_quote(dialect)}):\n{schema}"
    user: list[str] = []
    if today:
        user.append(f"Today is {today}.")
        user.append("")
    user.append(f"QUESTION: {question}")
    failed = [a for a in attempts if a.get("error")]
    if failed:
        user.append("")
        user.append("EARLIER ATTEMPTS THAT FAILED (fix the cause; do not repeat them):")
        for i, a in enumerate(failed, 1):
            user.append(f"-- attempt {i} SQL:\n{a.get('sql') or '(no SQL in the reply)'}")
            user.append(f"-- database / checker error: {_feedback(a.get('error'))}")
        if any(str(a.get("error") or "").startswith("ungranted") for a in failed):
            # N3 (F-TBD-104): a table outside the grant gets one retry, and
            # the writer is told it may decline rather than substitute.
            user.append(
                "-- that table is not granted to this Space. Use only the tables in "
                "DATABASE above. If the question needs data that is not in them, "
                "reply CANNOT: <reason>."
            )
    ran = [a for a in attempts if a.get("result_preview")]
    if ran:
        user.append("")
        user.append(
            "EARLIER ATTEMPTS THAT RAN (not yet accepted; check each answers the "
            "question exactly, then return the best SQL):"
        )
        for a in ran:
            pv = _preview_withheld(a["result_preview"], str(a.get("sql") or ""))
            user.append(f"-- SQL:\n{a.get('sql')}")
            user.append(
                f"-- returned {pv['row_count']} row(s), columns {pv['columns']}, first "
                f"rows {pv['rows']}"
            )
    return [
        {"role": "system", "content": rules},
        {
            "role": "system",
            "content": database,
            "cache_control": {"type": "ephemeral"},
        },
        {"role": "user", "content": "\n".join(user)},
    ]


def run_direct(
    question: str,
    *,
    db: Db,
    grantable: set[str] | None = None,
    prior_attempts: Sequence[Mapping[str, Any]] = (),
    chat: Callable[..., dict[str, Any]] = ov_chat,
    max_attempts: int | None = None,
    today: str | None = None,
) -> dict[str, Any]:
    """Run the floor. Returns rows, sql, every attempt, and per-stage times."""
    started = time.perf_counter()
    grant = {g.lower() for g in grantable} if grantable is not None else None
    max_attempts = int(max_attempts or _env_num(ATTEMPTS_ENV, DEFAULT_ATTEMPTS))
    timeout = _env_num(TIMEOUT_ENV, DEFAULT_TIMEOUT_S)
    t0 = time.perf_counter()
    schema, chosen, n_tables = describe(
        db, question, grant, int(_env_num(SCHEMA_CHARS_ENV, DEFAULT_SCHEMA_CHARS))
    )
    stages: dict[str, float] = {"schema_ms": round((time.perf_counter() - t0) * 1000, 1)}
    attempts: list[dict[str, Any]] = []

    def try_sql(sql: str, rec: dict[str, Any]) -> dict[str, Any] | None:
        t = time.perf_counter()
        why = check_sql(sql, db.dialect, grant)
        rec["check_ms"] = round((time.perf_counter() - t) * 1000, 1)
        if why:
            rec["error"] = why
            return None
        t = time.perf_counter()
        try:
            cols, rows, truncated = db.run(sql)
        except Exception as exc:  # noqa: BLE001
            rec["exec_ms"] = round((time.perf_counter() - t) * 1000, 1)
            rec["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
            return None
        rec["exec_ms"] = round((time.perf_counter() - t) * 1000, 1)
        rec["rows_returned"] = len(rows)
        rec["truncated"] = truncated
        return {"columns": cols, "rows": rows, "truncated": truncated}

    # Earlier failed attempts are kept. Their SQL is re-run here first so the
    # next model call sees this database's real error, not a stale one.
    for prior in prior_attempts:
        sql = str(prior.get("sql") or "").strip()
        rec: dict[str, Any] = {
            "n": len(attempts),
            "source": "prior",
            "sql": sql,
            "prior_error": prior.get("error"),
            "model": prior.get("model"),
        }
        attempts.append(rec)
        if sql and prior.get("rejected"):
            # It ran; the floor's checks refused it. Re-running only hides why.
            rec["error"] = str(prior.get("error") or "checker: refused")
        elif sql:
            res = try_sql(sql, rec)
            if res is not None:
                # A prior SQL that runs is not served unseen: the model sees it
                # with its result head and decides (WRONG must stay 0).
                rec["result_preview"] = {
                    "columns": res["columns"],
                    "rows": [list(map(str, r))[:8] for r in res["rows"][:PREVIEW_ROWS]],
                    "row_count": len(res["rows"]),
                }
        else:
            rec["error"] = str(prior.get("error") or "no_sql")
    calls = 0
    while calls < max_attempts:
        calls += 1
        role = "reason" if calls >= ESCALATE_FROM else "sql"
        messages = _prompt(question, schema, db.dialect, attempts, today)
        rec = {
            "n": len(attempts),
            "source": "model",
            "role": role,
            "prompt_chars": sum(len(m["content"]) for m in messages),
        }
        attempts.append(rec)
        t = time.perf_counter()
        try:
            reply = chat(role, messages, timeout=timeout)
        except OvBusy as exc:
            # Busy is not a model miss. Another attempt now only adds load.
            rec["call_ms"] = round((time.perf_counter() - t) * 1000, 1)
            rec["error"] = busy_reason(exc.retry_after_s)
            rec["retry_after_s"] = exc.retry_after_s
            rec["stop"] = True
            break
        except OvCallError as exc:
            rec["call_ms"] = round((time.perf_counter() - t) * 1000, 1)
            rec["error"] = f"model_http_{exc.status}" if exc.status else exc.code
            if (
                exc.status in (400, 401, 402, 403, 422)
                or exc.code in _OV_STOP
                or is_egress_denied(exc.code)
            ):
                rec["stop"] = True
                break
            continue
        except urllib.error.HTTPError as exc:
            rec["call_ms"] = round((time.perf_counter() - t) * 1000, 1)
            if exc.code in (429, 503):
                retry = retry_after_seconds(exc)
                rec["error"] = busy_reason(retry)
                rec["retry_after_s"] = retry
                rec["stop"] = True
                break
            rec["error"] = f"model_http_{exc.code}"
            if exc.code in (401, 402, 403):
                rec["stop"] = True
                break
            continue
        except Exception as exc:  # noqa: BLE001
            rec["call_ms"] = round((time.perf_counter() - t) * 1000, 1)
            rec["error"] = f"model_call_failed: {type(exc).__name__}"
            continue
        rec["call_ms"] = round((time.perf_counter() - t) * 1000, 1)
        usage = reply.get("usage") or {}
        rec["model"] = reply.get("served_model") or reply.get("model")
        rec["provider"] = reply.get("served_provider")
        rec["tokens_in"] = usage.get("prompt_tokens")
        rec["tokens_out"] = usage.get("completion_tokens")
        rec["cost_usd"] = reply.get("est_cost_usd")
        text = ((reply.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        decline = _DECLINE.match(text.strip())
        if decline and "```" not in text:
            # The model says no SQL can answer it. Keep its words; do not force SQL.
            kind, why = decline.group(1).upper(), decline.group(2).strip()[:400]
            rec["error"] = ("model_asks: " if kind == "ASK" else "model_cannot: ") + why
            out = _trace(
                stopped=True,
                reason=rec["error"],
                last_reason=rec["error"],
                attempts=attempts,
                stages=_stages(stages, attempts, started),
                tables_given=chosen,
                tables_total=n_tables,
                schema_chars=len(schema),
            )
            if kind == "ASK":
                out["ask"] = why
            return out
        sql = _extract_sql(text)
        rec["sql"] = sql
        if not sql:
            rec["error"] = "no_sql_in_reply: " + text.strip()[:300]
            continue
        res = try_sql(sql, rec)
        if res is not None:
            return _done(question, res, sql, attempts, stages, started, chosen, n_tables, schema)
        if any(str(rec.get("error", "")).startswith(s) for s in _DIRECT_STOP):
            break
    first = next((a["error"] for a in attempts if a.get("error")), "no_attempt")
    last = attempts[-1] if attempts else {}
    if is_busy_reason(str(last.get("error") or "")):
        # Busy names the stop: the earlier reason did not end this ask.
        first = str(last["error"])
    return _trace(
        stopped=True,
        reason=first,
        last_reason=attempts[-1].get("error") if attempts else None,
        attempts=attempts,
        stages=_stages(stages, attempts, started),
        tables_given=chosen,
        tables_total=n_tables,
        schema_chars=len(schema),
    )


def _stages(
    stages: dict[str, float], attempts: list[dict[str, Any]], started: float
) -> dict[str, float]:
    out = dict(stages)
    out["model_ms"] = round(sum(a.get("call_ms") or 0 for a in attempts), 1)
    out["check_ms"] = round(sum(a.get("check_ms") or 0 for a in attempts), 1)
    out["exec_ms"] = round(sum(a.get("exec_ms") or 0 for a in attempts), 1)
    out["total_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return out


def _done(
    question, res, sql, attempts, stages, started, chosen, n_tables, schema
) -> dict[str, Any]:
    cols = res["columns"]
    rows = [
        dict(zip(cols, [v.isoformat() if hasattr(v, "isoformat") else v for v in r]))
        for r in res["rows"]
    ]
    return _trace(
        stopped=False,
        rows=rows,
        row_list=[list(r) for r in res["rows"]],
        truncated=res["truncated"],
        sql=sql,
        attempts=attempts,
        stages=_stages(stages, attempts, started),
        tables_given=chosen,
        tables_total=n_tables,
        schema_chars=len(schema),
    )


def _trace(*, stopped: bool, **fields: Any) -> dict[str, Any]:
    """Internal harness record. Not a served envelope, so it has no abstain mark."""
    fields["stopped"] = stopped
    fields.setdefault("rows", [])
    fields.setdefault("sql", None)
    return fields


def _mark_rejected(kept: list[dict[str, Any]], miss: Any) -> None:
    """FLOOR-MISS-01 (F-TBD-140): the floor refused the SQL this writer returned.

    The refusal (the value check's stored values, the currency, the total guard, a
    demotion's sentence) becomes that attempt's error, so the next prompt lists it
    under the attempts that failed. Before, the attempt was re-run, shown as "ran,
    not yet accepted" with no reason, and the model resubmitted the same SQL.
    """
    if not isinstance(miss, dict) or not miss.get("error"):
        return
    sql = str(miss.get("sql") or "").strip()
    for attempt in reversed(kept):
        if attempt.get("error") or not attempt.get("sql"):
            continue
        if sql and str(attempt["sql"]).strip() != sql:
            return
        attempt["error"] = f"checker: {miss['error']}"
        attempt["rejected"] = True
        return


def floor_compute(
    question: str,
    *,
    db_path: str | Path,
    grantable: set[str] | None,
    dialect: str = SERVING_DIALECT,
    today: str | None = None,
    chat: Callable[..., dict[str, Any]] = ov_chat,
) -> Callable[[Any], dict[str, Any]]:
    """A ``compute`` seam for ``ai_floor.run_floor`` that asks OV role sql directly.

    Each call is one model attempt. Every earlier attempt (SQL, exact database
    error, result preview) is kept in this closure and fed into the next one,
    so nothing a failed try learned is thrown away. The database is the one
    the answer executes on, opened read-only.
    """
    kept: list[dict[str, Any]] = []

    def compute(catalog: Any) -> dict[str, Any]:
        _mark_rejected(kept, catalog.get("floor_miss") if isinstance(catalog, dict) else None)
        with Db(
            db_path,
            "sqlite" if str(dialect).lower() == "sqlite" else SERVING_DIALECT,
        ) as db:
            out = run_direct(
                question,
                db=db,
                grantable=grantable,
                prior_attempts=list(kept),
                chat=chat,
                max_attempts=1,
                today=today,
            )
        fresh = [a for a in out["attempts"] if a.get("source") == "model"]
        kept.extend(fresh)
        model = next((a.get("model") for a in reversed(fresh) if a.get("model")), None)
        reason = str(out.get("reason") or "")
        if is_busy_reason(reason):
            # run_floor stops on this. A busy OpenVault gets no second attempt.
            busy: dict[str, Any] = next(
                (a for a in reversed(fresh) if is_busy_reason(str(a.get("error")))), {}
            )
            raise OvBusy(retry_after_s=busy.get("retry_after_s"))
        if out.get("stopped") or not out.get("sql"):
            refused = next((str(a.get("sql") or "") for a in reversed(fresh) if a.get("sql")), "")
            failed: dict[str, Any] = {"error": reason or "no accepted SQL", "served_model": model}
            if refused:
                # The floor keeps a refused statement on its receipt (N3).
                failed["refused_sql"] = refused
            return failed
        return {"query_sql": out["sql"], "served_model": model, "ai_floor_direct": True}

    compute.kept = kept  # type: ignore[attr-defined]
    return compute
