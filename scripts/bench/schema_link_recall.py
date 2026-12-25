"""Offline gold-column recall of the plain-path schema prompt, DMS_SCHEMA_LINK off vs hybrid.

No model is called. For each question the script builds the real plain-path
schema map of its SQLite database (``plain_path.schema_map``), then:

- off: the whole-schema prefix (``mapped["prefix"]``), every column sent;
- hybrid: the per-question prefix (``plain_path._linked_prefix``).

Gold columns are the ``(table, column)`` pairs the gold SQL reads, resolved
with sqlglot (qualify, then scope sources). Recall is the share of gold
columns the prompt's schema block sends. The left-out block names the rest
but is not counted as sent.

    python scripts/bench/schema_link_recall.py \\
        --questions /path/mini_dev_sqlite.json --db-root /path/dev_databases \\
        --per-db 25 --out /tmp/recall.json

Questions and databases are read from the given paths and never written to
the repo. The JSON output holds aggregates and per-question counts only; it
does not copy question text or SQL.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
for sub in ("apps/api", "packages/core", "packages/cortex_client", "packages/executor",
            "packages/ledger", "scripts"):
    path = str(ROOT / sub)
    if path not in sys.path:
        sys.path.insert(0, path)

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402
from sqlglot.optimizer.qualify import qualify  # noqa: E402
from sqlglot.optimizer.scope import traverse_scope  # noqa: E402

from bench.bird.corpus import asked_text, db_id_of, gold_sql_of, load_questions  # noqa: E402


def gold_columns(
    sql: str, schema: dict[str, dict[str, str]]
) -> tuple[set[tuple[str, str]], int]:
    """``(table, column)`` pairs read by ``sql`` (lower case), and the unresolved count."""
    tree = sqlglot.parse_one(sql, read="sqlite")
    try:
        tree = qualify(
            tree,
            schema=schema,
            dialect="sqlite",
            validate_qualify_columns=False,
            identify=False,
        )
    except Exception:
        pass
    lower = {t.casefold(): {c.casefold() for c in cols} for t, cols in schema.items()}
    found: set[tuple[str, str]] = set()
    unresolved = 0
    for scope in traverse_scope(tree):
        for col in scope.columns:
            name = col.name.casefold()
            source = scope.sources.get(col.table) if col.table else None
            if isinstance(source, exp.Table):
                table = source.name.casefold()
                if name in lower.get(table, set()):
                    found.add((table, name))
                    continue
            if source is not None and not isinstance(source, exp.Table):
                continue  # a derived table; its inner scope holds the real column
            owners = [t for t, cols in lower.items() if name in cols]
            in_scope = {
                s.name.casefold() for s in scope.sources.values() if isinstance(s, exp.Table)
            }
            owners = [t for t in owners if t in in_scope] or owners
            if len(owners) == 1:
                found.add((owners[0], name))
            elif name not in {"*"}:
                unresolved += 1
    return found, unresolved


def _sample(rows: list[dict[str, Any]], db_root: Path, per_db: int | None) -> list[dict]:
    have = [r for r in rows if (db_root / db_id_of(r) / f"{db_id_of(r)}.sqlite").is_file()]
    if per_db is None:
        return have
    taken: Counter[str] = Counter()
    out = []
    for row in have:
        db = db_id_of(row)
        if taken[db] < per_db:
            out.append(row)
            taken[db] += 1
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--questions", type=Path, required=True)
    parser.add_argument("--db-root", type=Path, required=True)
    parser.add_argument("--per-db", type=int, default=None)
    parser.add_argument("--no-evidence", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--column-budget", type=int, default=None, help="sweep only")
    parser.add_argument("--table-k", type=int, default=None, help="sweep only")
    args = parser.parse_args(argv)

    os.environ.setdefault("DMS_PLAIN_PROMPT_DIR", str(ROOT / "prompts" / "plain"))
    from dms_executor import plain_path as pp
    from dms_executor import schema_link as sl

    if args.column_budget is not None:
        sl.COLUMN_BUDGET = args.column_budget
    if args.table_k is not None:
        sl.TABLE_K = args.table_k

    rows = _sample(load_questions(args.questions), args.db_root, args.per_db)
    per_q: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        db_id = db_id_of(row)
        db = args.db_root / db_id / f"{db_id}.sqlite"
        question = asked_text(row, evidence=not args.no_evidence)
        from dms_executor.ai_floor_direct import Db

        with Db(db, "sqlite") as probe:
            grants = {t.lower() for t in probe.tables()}
        mapped = pp.schema_map(db, grants, dialect="sqlite", space_id=None, ontology_items=[])
        schema = {
            str(info["name"]).split(".")[-1]: {
                str(c["name"]): str(c["type"] or "TEXT") for c in info["columns"]
            }
            for info in mapped["tables"].values()
        }
        try:
            gold, unresolved = gold_columns(gold_sql_of(row), schema)
        except Exception as exc:  # noqa: BLE001
            per_q.append({"index": index, "db": db_id, "error": type(exc).__name__})
            continue
        selection, tables, _onto = pp.link_selection(
            question, mapped, grants=grants, space_id=None, ontology_items=[]
        )
        on_prefix, _meta = pp._linked_prefix(
            question, mapped, grants=grants, space_id=None, ontology_items=[]
        )
        off_prefix = str(mapped["prefix"])
        kept = {(t.split(".")[-1], c) for t, c in selection.kept()}
        hit = sum(1 for item in gold if item in kept)
        off_schema = off_prefix.split("<schema>", 1)[1].split("</schema>", 1)[0]
        on_schema = on_prefix.split("<schema>", 1)[1].split("</schema>", 1)[0]
        on_left = ""
        if "<schema_left_out>" in on_prefix:
            on_left = on_prefix.split("<schema_left_out>", 1)[1].split("</schema_left_out>", 1)[0]
        gold_tables = {t for t, _c in gold}
        kept_tables = {t.split(".")[-1] for t in selection.tables}
        per_q.append(
            {
                "index": index,
                "db": db_id,
                "difficulty": row.get("difficulty"),
                "gold_cols": len(gold),
                "unresolved": unresolved,
                "hit_cols": hit,
                "gold_tables": len(gold_tables),
                "hit_tables": len(gold_tables & kept_tables),
                "whole": selection.whole,
                "cols_total": sum(len(t.columns) for t in tables.values()),
                "cols_sent": sum(len(v) for v in selection.columns.values()),
                "off_schema_chars": len(off_schema),
                "on_schema_chars": len(on_schema),
                "on_left_chars": len(on_left),
                "off_prefix_chars": len(off_prefix),
                "on_prefix_chars": len(on_prefix),
                "missed": sorted(f"{t}.{c}" for t, c in gold if (t, c) not in kept),
            }
        )
    ok =[q for q in per_q if "error" not in q]
    n = len(ok)

    def _sum(key: str) -> int:
        return sum(int(q[key]) for q in ok)

    def _avg(key: str) -> float:
        return round(_sum(key) / n, 1) if n else 0.0

    summary = {
        "questions": len(per_q),
        "parsed": n,
        "parse_errors": len(per_q) - n,
        "evidence": not args.no_evidence,
        "dbs": dict(Counter(q["db"] for q in per_q)),
        "gold_cols": _sum("gold_cols"),
        "unresolved_refs": _sum("unresolved"),
        "off": {
            "hit_cols": _sum("gold_cols"),
            "questions_all_gold_cols": n,
            "avg_schema_chars": _avg("off_schema_chars"),
            "avg_prefix_chars": _avg("off_prefix_chars"),
            "avg_prefix_tokens_len_div_4": round(_avg("off_prefix_chars") / 4, 1),
            "avg_cols_sent": _avg("cols_total"),
        },
        "hybrid": {
            "hit_cols": _sum("hit_cols"),
            "questions_all_gold_cols": sum(1 for q in ok if q["hit_cols"] == q["gold_cols"]),
            "gold_tables": _sum("gold_tables"),
            "hit_tables": _sum("hit_tables"),
            "questions_sent_whole": sum(1 for q in ok if q["whole"]),
            "avg_schema_chars": _avg("on_schema_chars"),
            "avg_left_out_chars": _avg("on_left_chars"),
            "avg_prefix_chars": _avg("on_prefix_chars"),
            "avg_prefix_tokens_len_div_4": round(_avg("on_prefix_chars") / 4, 1),
            "avg_cols_sent": _avg("cols_sent"),
        },
        "budget": {"table_k": sl.TABLE_K, "column_budget": sl.COLUMN_BUDGET},
    }
    text = json.dumps({"summary": summary, "per_question": per_q}, indent=2)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
