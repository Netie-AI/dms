"""CONTEXT-LENS-01: show the business context an answer rests on, and the answer without it.

``context_map`` reads what the plain path already gives the model for one Space: tables,
columns, links, the values of short text columns, look-alike writings, and the rows of a
definitions table. It is a picture of the prompt, not a second ontology.

``bare_ask`` is the comparison. The same model gets the same question with the table and
column names and a read-only query tool, and nothing else: no definitions (a definitions
table is left out, by name and by grant), no stored values, no links. It is never a product
answer. The caller labels it, and nothing is stored or learned from it.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dms_executor import plain_path as pp

FLAG = "DMS_CONTEXT_LENS"
#: Tool turns the bare agent gets. Enough to look at the data and fix one error.
BARE_TURNS = 4
#: Rows one bare query shows the model.
BARE_ROWS = 30
#: A definitions table: at most this many rows, all text, one column of sentences.
TERM_ROWS = 60
TERM_CHARS = 25


def enabled() -> bool:
    return os.environ.get(FLAG, "0") == "1"


def _bare_name(table: str) -> str:
    return table.split(".")[-1]


def _is_text(kind: str) -> bool:
    return any(t in kind.upper() for t in ("CHAR", "TEXT", "STRING", "ENUM"))


def _terms(db: Any, table: str, columns: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The rows of a definitions table as ``{name, text}``, else nothing.

    Read off the data: a short table, every column text, whose longest column holds
    sentences. A table with a personal column is not one.
    """
    from dms_core.pii import classify_column

    own = [c for c in columns if str(c["name"]) not in pp._INTERNAL_BRONZE_COLS]
    if not 2 <= len(own) <= 4 or not all(_is_text(str(c["type"])) for c in own):
        return []
    names = [str(c["name"]) for c in own]
    picked = ", ".join('"' + n.replace('"', '""') + '"' for n in names)
    try:
        ref = db._ref(table)
        rows = db.con.execute(f"select {picked} from {ref} limit {TERM_ROWS + 1}").fetchall()
    except Exception:  # noqa: BLE001 - a table we cannot read has no terms to show
        return []
    if not rows or len(rows) > TERM_ROWS:
        return []
    size = [sum(len(str(r[i] or "")) for r in rows) / len(rows) for i in range(len(names))]
    body = max(range(len(names)), key=size.__getitem__)
    if size[body] < TERM_CHARS:
        return []
    for i, name in enumerate(names):
        if classify_column(name, [r[i] for r in rows], table=table) is not None:
            return []
    head = next(i for i in range(len(names)) if i != body)
    return [{"name": str(r[head] or ""), "text": str(r[body] or "")} for r in rows]


def _spellings(values: Sequence[str]) -> list[list[str]]:
    """Stored values that look like one thing written several ways."""
    from dms_executor.value_lookalikes import _reach

    left, groups = list(values), []
    while left:
        first = left.pop(0)
        found = _reach({first}, left)
        if found:
            groups.append(sorted([first, *found]))
            left = [v for v in left if v not in found]
    return groups


def context_map(
    warehouse: Path | None, grants: set[str], *, dialect: str | None, space_id: str | None
) -> dict[str, Any]:
    from dms_executor.ai_floor_direct import Db

    empty: dict[str, Any] = {"tables": [], "links": [], "terms": [], "spellings": []}
    if warehouse is None or not Path(warehouse).exists() or not grants:
        return empty
    mapped = pp.schema_map(
        Path(warehouse), grants, dialect=dialect, space_id=space_id, ontology_items=None
    )
    masker = pp._clone_masker(mapped["masker"])
    db = Db(Path(warehouse), dialect)
    out = empty
    seen: set[tuple[str, str]] = set()
    try:
        for info in mapped["tables"].values():
            table = str(info["name"])
            columns = []
            for col in info["columns"]:
                name, kind = str(col["name"]), str(col["type"])
                if name in pp._INTERNAL_BRONZE_COLS:
                    continue
                raws, label = pp._column_values(db, table, name, kind)
                item: dict[str, Any] = {"name": name, "type": kind, "key": bool(col.get("pk"))}
                if label == "all values":
                    shown = [str(pp._mask_cell(masker, table, name, v)) for v in raws]
                    if not any("DMSMASK_" in v for v in shown):
                        item["values"] = shown
                        for group in _spellings(shown):
                            out["spellings"].append(
                                {"table": table, "column": name, "values": group}
                            )
                columns.append(item)
            terms = _terms(db, table, info["columns"])
            for term in terms:
                out["terms"].append({**term, "source": table})
            count = db.con.execute(f"select count(*) from {db._ref(table)}").fetchone()
            out["tables"].append(
                {
                    "name": table,
                    "label": _bare_name(table),
                    "rows": int(count[0]) if count else 0,
                    "columns": columns,
                    "definitions": bool(terms),
                }
            )
            for fk in info["fks"]:
                one, two = sorted((table.lower(), str(fk["ref"]).lower()))
                ends = (one, two)
                if ends in seen or one == two:
                    continue
                seen.add(ends)
                out["links"].append(
                    {
                        "from": table,
                        "column": fk["column"],
                        "to": fk["ref"],
                        "ref_column": fk["ref_column"],
                    }
                )
    finally:
        db.close()
    for line in pp._ontology_text(space_id, list(mapped["tables"]), None).splitlines():
        name, _, text = line.partition(": ")
        out["terms"].append({"name": name, "text": text, "source": "approved ontology"})
    return out


_BARE_PROMPT = (
    "You answer questions about a company's data by querying it. You see the table and "
    "column names below. Call run_sql with one read-only SELECT (dialect: {dialect}). You "
    "may call it a few times. Then reply in one or two sentences with the answer. If the "
    "data cannot answer the question, say so.\n\n{schema}"
)


def bare_ask(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    chat: pp.Chat | None = None,
) -> dict[str, Any]:
    """The same model and question with table and column names only. Never stored."""
    from dms_executor.ai_floor_direct import check_sql

    started = time.perf_counter()
    grants = {str(name).lower() for name in grantable if str(name).strip()}
    if warehouse is None or not Path(warehouse).exists() or not grants:
        return _bare_result(started, "This Space has no data to read.", failed="no_database")
    mapped = pp.schema_map(
        Path(warehouse), grants, dialect=dialect, space_id=None, ontology_items=[]
    )
    lines = []
    from dms_executor.ai_floor_direct import Db

    db = Db(Path(warehouse), dialect)
    try:
        notes = {
            key
            for key, info in mapped["tables"].items()
            if _terms(db, str(info["name"]), info["columns"])
        }
    finally:
        db.close()
    grants = {g for g in grants if g not in notes and f"bronze.{g}" not in notes}
    for key, info in mapped["tables"].items():
        if key in notes:
            continue
        cols = [
            f"{c['name']} {c['type']}"
            for c in info["columns"]
            if str(c["name"]) not in pp._INTERNAL_BRONZE_COLS
        ]
        lines.append(f"{info['name']}({', '.join(cols)})")
    prompt = _BARE_PROMPT.format(dialect=mapped["dialect"], schema="\n".join(lines))
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": question.strip()},
    ]
    call = chat if chat is not None else pp._guarded_ov()
    tools = [tool for tool in pp._tool_defs() if tool["function"]["name"] == "run_sql"]
    masker = pp._clone_masker(mapped["masker"])
    queries, sql = 0, None
    rows: list[dict[str, Any]] = []
    for turn in range(BARE_TURNS + 1):
        last = turn == BARE_TURNS
        try:
            reply = call(messages, tools=None if last else tools, timeout=pp.STATEMENT_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - the comparison says it failed, the page goes on
            return _bare_result(started, "", failed=type(exc).__name__, queries=queries)
        calls = [] if last else pp._tool_calls(reply)
        if not calls:
            text = _unmask(pp._text_of(reply).strip(), masker)
            return _bare_result(started, text, sql=sql, rows=rows, queries=queries)
        messages.append(pp._assistant_message(reply, calls))
        for item in calls:
            statement = str(item["args"].get("sql") or "").strip()
            why = check_sql(statement, mapped["dialect"], grants) if statement else "empty_sql"
            result, err = (None, why)
            if not why:
                result, err = pp._execute(
                    mapped["path"], mapped["dialect"], statement, store=False
                )
            queries += 1
            if err or result is None:
                payload: dict[str, Any] = {"error": err or "failed"}
            else:
                sql, rows = statement, result["rows"]
                shown = [pp._mask_row(masker, row) for row in rows[:BARE_ROWS]]
                payload = {"rows": shown, "row_count": len(rows)}
            messages.append(pp._tool_result(item, json.dumps(payload, default=str), bool(err)))
    return _bare_result(started, "", failed="turn_cap", queries=queries)


def _unmask(text: str, masker: Any) -> str:
    return str(pp._unmask_granted(masker, text, {pp.UNMASK_ALL}))


def _bare_result(
    started: float,
    text: str,
    *,
    sql: str | None = None,
    rows: Sequence[Mapping[str, Any]] = (),
    queries: int = 0,
    failed: str = "",
) -> dict[str, Any]:
    return {
        "kind": "comparison",
        "text": text,
        "sql": sql,
        "rows": [dict(row) for row in rows[:BARE_ROWS]],
        "queries": queries,
        "failed": failed,
        "seconds": round(time.perf_counter() - started, 1),
    }
