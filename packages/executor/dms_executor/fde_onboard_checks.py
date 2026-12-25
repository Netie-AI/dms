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
from collections.abc import Mapping
from itertools import groupby
from pathlib import Path
from typing import Any

from dms_core.control_plane import onto_data
from dms_core.pii import classify_column, fail_closed_mask_payload
from sqlglot import exp, parse

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.generative_ask import validate_compiled_sql
from dms_executor.lake_registry import SERVING_ERRORS
from dms_executor.onto_propose import _ident, _relation, _schema
from dms_executor.output_lineage import UNKNOWN, output_kinds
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
    exp.Offset,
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

_CODE = re.compile(r"([a-z_]+)(?::([A-Za-z_]+)(?=$|\s))?")
_DETAILED = frozenset({"unverified_join", "repeated_input", "hostile_sql", "explain"})


def _code(why: str) -> str:
    """The refusal code alone. A reason's sentence can name tables, columns or values."""
    match = _CODE.match(why)
    if not match:
        return "refused"
    head, tail = match.groups()
    return f"{head}:{tail}" if tail and head in _DETAILED else head


def _literal(root: exp.Expression) -> bool:
    carried: set[str] = set()
    for node in root.find_all(*_CONSTANTS):
        parent = node.parent
        if (
            not isinstance(node, exp.Literal)
            or node.is_string
            or not isinstance(parent, _NUMBER_PARENTS)
            or node.find_ancestor(*_ROW_PICKERS)
            # NULLIF(x, 1) is a comparison. Only the zero divide guard passes.
            or (isinstance(parent, exp.Nullif) and node.this != "0")
        ):
            return True
        if isinstance(parent, _SCALES) and node.arg_key != "decimals":
            # The number is part of a value: only an output of the outermost SELECT may hold it.
            top: exp.Expression = node
            while top.parent is not None and not isinstance(top.parent, exp.Query):
                top = top.parent
            if top.parent is not root:
                return True
            carried.add(top.alias.casefold())
    # DuckDB lets a filter read an output by its alias, so only ORDER BY may.
    return any(
        col.name.casefold() in carried and not col.table and not isinstance(col.parent, exp.Ordered)
        for col in root.find_all(exp.Column)
    )


def _marks(space_id: str) -> set[str] | None:
    """Column names a steward marked personal, or None when they cannot be read."""
    try:
        items = onto_data.approved_items(space_id)
        return {
            str(row["payload"][key]).strip().rsplit(".", 1)[-1].casefold()
            for row in items
            if row.get("kind") == "pii"
            for key in ("name", "column")
            if row["payload"].get(key)
        }
    except Exception:  # noqa: BLE001 - the caller treats every column as personal
        return None


def _personal(statement: str, *, space_id: str, warehouse: Path, grantable: set[str]) -> bool:
    """True when an output carries a personal column, or that cannot be settled."""
    names: dict[str, str] = {}
    for table in sorted(grantable):
        bare = table.rsplit(".", 1)[-1].casefold()
        if bare in names:
            return True
        names[bare] = table
    marks = _marks(space_id)
    con = connect_serving(warehouse)
    try:
        schema = _schema(con, list(names.values()))
        seen: dict[tuple[str, str], str | None] = {}

        def kind_of(bare: str, column: str) -> str | None:
            if marks is None or column.casefold() in marks:
                return UNKNOWN
            if (bare, column) not in seen:
                table = names[bare]
                try:
                    q = _ident(column)
                    values = [
                        row[0]
                        for row in con.execute(
                            f"SELECT DISTINCT {q} FROM {_relation(table)} "
                            f"WHERE {q} IS NOT NULL LIMIT {_MAX_DISTINCT}"
                        ).fetchall()
                    ]
                    seen[bare, column] = classify_column(column, values, table=table)
                except Exception:  # noqa: BLE001 - unread is personal
                    seen[bare, column] = UNKNOWN
            return seen[bare, column]

        # Keyed by bare name: with schema-qualified keys every bronze output is unknown.
        columns = {bare: list(schema[t]) for bare, t in names.items() if t in schema}
        kinds = output_kinds(statement, columns, kind_of, dialect=SERVING_DIALECT)
    finally:
        con.close()
    return kinds is None or any(kinds)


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
        if any(
            q.args.get("limit") is not None and q.args.get("order") is None
            for q in roots[0].find_all(exp.Query)
        ):
            return "unordered_limit", statement, []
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
        code, again = _run(warehouse, statement)
        if code:
            return code, statement, []
        if not rows:
            return "no_rows", statement, []
        if len(rows) > MAX_ROWS:
            return "too_many_rows", statement, []
        if all(value is None for row in rows for value in row.values()):
            return "no_value", statement, []
        if Counter(map(repr, rows)) != Counter(map(repr, again)):
            return "unstable_result", statement, []
        rows = _json_rows(rows)
        masked = fail_closed_mask_payload(
            text="",
            rows=rows,
            values=[],
            sources=[],
            column_sources=served_column_sources(statement),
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
    marks = _marks(space_id)
    out: list[dict[str, Any]] = []
    if marks is None:
        return out
    for table in context.get("tables") or []:
        name = str(table["table"])
        for column in table["columns"]:
            col = str(column["name"])
            if (
                column["type"] != "VARCHAR"
                or not _MIN_DISTINCT <= column["distinct"] <= _MAX_DISTINCT
                or col in PROVENANCE_COLUMNS
                or col.casefold() in marks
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
                if classify_column(col, list(counts), table=name) is not None:
                    continue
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
