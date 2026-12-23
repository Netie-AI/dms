"""Measure hybrid retrieval recall. Not a product path. Nothing is marketed.

Run ``python scripts/bench/hybrid_retrieve_eval.py --self-check``.
Pass ``--fixture`` for the committed synthetic file, or ``--questions`` plus
``--corpus`` for a local BIRD Mini-Dev tree. Offline: no downloads.

FlagEmbedding / sentence-transformers are not required.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT / "packages" / "executor"))
    sys.path.insert(0, str(ROOT / "packages" / "core"))
    sys.path.insert(0, str(ROOT / "packages" / "cortex_client"))
    sys.path.insert(0, str(ROOT / "packages" / "ledger"))
    sys.path.insert(0, str(ROOT / "apps" / "api"))

from dms_executor.hybrid_retrieve import (  # noqa: E402
    DEFAULT_K,
    RetrieveResult,
    build_index,
    picked_columns,
    picked_tables,
    picked_values,
    probe_extensions,
    retrieve,
)

FIXTURE = ROOT / "tests" / "fixtures" / "hybrid_retrieve" / "synthetic.json"
RUNGS = ("token_bm25", "fts", "fts_vector", "fts_vector_rerank")


def load_fixture(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("fixture_object")
    return raw


def gold_from_sql(sql: str) -> tuple[list[str], list[str]]:
    """Tables and qualified columns from a gold SELECT. Empty on parse miss."""
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:
        return [], []
    try:
        parsed = sqlglot.parse_one(sql, read="sqlite")
    except Exception:
        try:
            parsed = sqlglot.parse_one(sql, read="duckdb")
        except Exception:
            return [], []
    if parsed is None:
        return [], []
    tables: list[str] = []
    seen_t: set[str] = set()
    for node in parsed.find_all(exp.Table):
        name = str(node.name or "")
        key = name.casefold()
        if name and key not in seen_t:
            seen_t.add(key)
            tables.append(name)
    columns: list[str] = []
    seen_c: set[str] = set()
    for node in parsed.find_all(exp.Column):
        col = str(node.name or "")
        table = str(node.table or "")
        if not col:
            continue
        label = f"{table}.{col}" if table else col
        key = label.casefold()
        if key not in seen_c:
            seen_c.add(key)
            columns.append(label)
    return tables, columns


_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def catalog_from_sqlite(path: Path) -> dict[str, Any]:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [
            str(row[0])
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        datasets: list[dict[str, Any]] = []
        for table in tables:
            if not _IDENT.fullmatch(table or ""):
                continue
            cols = con.execute(f"PRAGMA table_info({table})").fetchall()
            columns = []
            for col in cols:
                name = str(col[1]) if len(col) > 1 else ""
                type_name = str(col[2]) if len(col) > 2 else "text"
                if name:
                    columns.append({"name": name, "type": type_name or "text"})
            datasets.append({"name": table, "columns": columns})
        return {"dialect": "sqlite", "datasets": datasets}
    finally:
        con.close()


def _recall(predicted: Sequence[str], gold: Sequence[str]) -> float:
    if not gold:
        return 1.0
    have = {item.casefold() for item in predicted}
    hits = sum(1 for item in gold if str(item).casefold() in have)
    return hits / len(gold)


def _mrr(predicted: Sequence[str], gold: Sequence[str]) -> float:
    if not gold:
        return 1.0
    want = {item.casefold() for item in gold}
    for rank, item in enumerate(predicted, start=1):
        if item.casefold() in want:
            return 1.0 / rank
    return 0.0


def _rung_kwargs(rung: str, *, fts: bool) -> dict[str, Any] | None:
    if rung == "token_bm25":
        return {
            "allow_fts": False,
            "allow_vector": False,
            "allow_rerank": False,
            "allow_vss": False,
        }
    if rung == "fts":
        if not fts:
            return None
        return {
            "allow_fts": True,
            "allow_vector": False,
            "allow_rerank": False,
            "allow_vss": False,
        }
    if rung == "fts_vector":
        if not fts:
            return None
        return {
            "allow_fts": True,
            "allow_vector": True,
            "allow_rerank": False,
            "allow_vss": True,
        }
    if rung == "fts_vector_rerank":
        if not fts:
            return None
        return {
            "allow_fts": True,
            "allow_vector": True,
            "allow_rerank": True,
            "allow_vss": True,
        }
    return None


def score_result(
    result: RetrieveResult,
    gold_tables: Sequence[str],
    gold_columns: Sequence[str],
    gold_values: Sequence[str],
) -> dict[str, float]:
    tables = picked_tables(result)
    columns = picked_columns(result)
    values = picked_values(result)
    return {
        "table_recall": _recall(tables, gold_tables),
        "column_recall": _recall(columns, gold_columns),
        "value_recall": _recall(values, gold_values),
        "table_mrr": _mrr(tables, gold_tables),
    }


def evaluate(
    questions: Sequence[Mapping[str, Any]],
    *,
    catalog: Mapping[str, Any],
    grantable: Sequence[str],
    k: int = DEFAULT_K,
    ontology: Any | None = None,
    embedder: Any | None = None,
    reranker: Any | None = None,
) -> dict[str, Any]:
    fts, vss = probe_extensions()
    by_rung: dict[str, list[dict[str, float]]] = {name: [] for name in RUNGS}
    skipped: dict[str, str] = {}
    for rung in RUNGS:
        kwargs = _rung_kwargs(rung, fts=fts)
        if kwargs is None:
            skipped[rung] = "extension_absent"
            continue
        if rung in {"fts_vector", "fts_vector_rerank"} and embedder is None:
            skipped[rung] = "embedder_absent"
            continue
        if rung == "fts_vector_rerank" and reranker is None:
            skipped[rung] = "reranker_absent"
            continue
        for row in questions:
            question = str(row.get("question") or "")
            gold_tables = [str(item) for item in (row.get("gold_tables") or [])]
            gold_columns = [str(item) for item in (row.get("gold_columns") or [])]
            gold_values = [str(item) for item in (row.get("gold_values") or [])]
            result = retrieve(
                question,
                catalog,
                grantable=grantable,
                ontology=ontology,
                embedder=embedder,
                reranker=reranker,
                k=k,
                **kwargs,
            )
            by_rung[rung].append(score_result(result, gold_tables, gold_columns, gold_values))
    report: dict[str, Any] = {
        "n": len(questions),
        "k": k,
        "capabilities": {
            "fts": fts,
            "vss": vss,
            "embedder": embedder is not None,
            "reranker": reranker is not None,
        },
        "rungs": {},
        "baseline": "token_bm25",
        "index_docs": len(build_index(catalog, grantable, ontology)),
    }
    for rung in RUNGS:
        if rung in skipped:
            report["rungs"][rung] = {"available": False, "reason": skipped[rung]}
            continue
        rows = by_rung[rung]
        if not rows:
            report["rungs"][rung] = {"available": False, "reason": "no_rows"}
            continue
        averaged = {
            key: sum(item[key] for item in rows) / len(rows)
            for key in ("table_recall", "column_recall", "value_recall", "table_mrr")
        }
        report["rungs"][rung] = {"available": True, **averaged}
    return report


def questions_from_bird(path: Path) -> list[dict[str, Any]]:
    parsed = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(parsed, list):
        rows = parsed
    else:
        rows = parsed.get("questions") or parsed.get("data") or []
    if not isinstance(rows, list):
        raise ValueError("questions_json")
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        sql = ""
        for key in ("SQL", "sql", "gold_sql"):
            raw = row.get(key)
            if isinstance(raw, str) and raw.strip():
                sql = raw.strip()
                break
        tables, columns = gold_from_sql(sql) if sql else ([], [])
        qid = row.get("question_id", row.get("id"))
        out.append(
            {
                "id": "" if qid is None else str(qid),
                "question": str(row.get("question") or ""),
                "db_id": str(row.get("db_id") or ""),
                "gold_tables": tables,
                "gold_columns": columns,
                "gold_values": [],
                "sql": sql,
            }
        )
    return out


def _corpus_sqlite(root: Path, db_id: str) -> Path | None:
    candidates = (
        root / db_id / f"{db_id}.sqlite",
        root / "dev_databases" / db_id / f"{db_id}.sqlite",
        root / "minidev" / "MINIDEV" / "dev_databases" / db_id / f"{db_id}.sqlite",
        root / "MINIDEV" / "dev_databases" / db_id / f"{db_id}.sqlite",
    )
    return next((path for path in candidates if path.is_file()), None)


def evaluate_bird(questions_path: Path, corpus: Path, *, k: int) -> dict[str, Any]:
    rows = questions_from_bird(questions_path)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("db_id") or ""), []).append(row)
    merged: list[dict[str, Any]] = []
    reports: list[dict[str, Any]] = []
    for db_id, batch in grouped.items():
        if not _IDENT.fullmatch(db_id):
            continue
        sqlite_path = _corpus_sqlite(corpus, db_id)
        if sqlite_path is None:
            continue
        catalog = catalog_from_sqlite(sqlite_path)
        grantable = [
            str(item.get("name") or "")
            for item in catalog.get("datasets") or []
            if isinstance(item, dict)
        ]
        report = evaluate(batch, catalog=catalog, grantable=grantable, k=k)
        report["db_id"] = db_id
        reports.append(report)
        merged.extend(batch)
    if not reports:
        raise FileNotFoundError("bird_corpus")
    return _merge_bird(reports, len(merged), k)


def _merge_bird(reports: list[dict[str, Any]], n: int, k: int) -> dict[str, Any]:
    # Per-db evaluate already averaged inside each db. Re-average weighted by n
    # is not stored; report the first capabilities and skip a fake global index.
    # Callers who need one number re-run per question with the matching catalog.
    # Here we weight each db equally only as a convenience roll-up.
    rungs: dict[str, Any] = {}
    for name in RUNGS:
        available = [
            item["rungs"][name] for item in reports if item["rungs"].get(name, {}).get("available")
        ]
        if not available:
            reason = next(
                (
                    item["rungs"][name].get("reason", "extension_absent")
                    for item in reports
                    if name in item["rungs"]
                ),
                "extension_absent",
            )
            rungs[name] = {"available": False, "reason": reason}
            continue
        rungs[name] = {
            "available": True,
            "table_recall": sum(item["table_recall"] for item in available) / len(available),
            "column_recall": sum(item["column_recall"] for item in available) / len(available),
            "value_recall": sum(item["value_recall"] for item in available) / len(available),
            "table_mrr": sum(item["table_mrr"] for item in available) / len(available),
        }
    caps = reports[0]["capabilities"]
    return {
        "n": n,
        "k": k,
        "capabilities": caps,
        "rungs": rungs,
        "baseline": "token_bm25",
        "databases": [item.get("db_id") for item in reports],
    }


def evaluate_fixture(path: Path, *, k: int) -> dict[str, Any]:
    payload = load_fixture(path)
    catalog = payload.get("catalog") if isinstance(payload.get("catalog"), dict) else {}
    grantable = [str(item) for item in (payload.get("grantable") or [])]
    questions = payload.get("questions") if isinstance(payload.get("questions"), list) else []
    rows = [row for row in questions if isinstance(row, dict)]
    return evaluate(rows, catalog=catalog, grantable=grantable, k=k)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hybrid retrieval recall. Offline by default.")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--fixture", type=Path, default=None)
    parser.add_argument("--questions", type=Path, default=None)
    parser.add_argument("--corpus", type=Path, default=None)
    parser.add_argument("--k", type=int, default=DEFAULT_K)
    args = parser.parse_args(argv)
    if args.self_check or (args.fixture is None and args.questions is None):
        report = evaluate_fixture(FIXTURE, k=args.k)
        report["fixture"] = str(FIXTURE)
        print(json.dumps(report, indent=2, sort_keys=True))
        token = report["rungs"].get("token_bm25") or {}
        if not token.get("available"):
            print("FAIL: token_bm25 unavailable", file=sys.stderr)
            return 1
        return 0
    if args.questions is not None:
        if args.corpus is None:
            print("CONFIG: --corpus is required with --questions", file=sys.stderr)
            return 2
        report = evaluate_bird(args.questions, args.corpus, k=args.k)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    report = evaluate_fixture(args.fixture, k=args.k)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
