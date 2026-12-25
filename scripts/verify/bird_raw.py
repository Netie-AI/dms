"""The raw-model arm: schema, sample rows and evidence in one call, no harness.

DEV only. Same split, same question text and same scorer as ``bird_run``. Each
answer is saved as it arrives, so a rerun never asks a saved question again.
``--against`` names a DMS run and lists where the raw model was right and DMS
was not.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import bird_run
from bench.bird.corpus import asked_text, db_id_of, gold_sql_of, load_questions
from bench.bird.gold import execute_readonly, locate_db

SAMPLE_ROWS = 3
CELL_CHARS = 120

SYSTEM = """You answer one question about a SQLite database.
You get its schema, a few sample rows of each table, and the question with a \
note on what its terms mean.
Reply with one SQLite SELECT statement in a ```sql block and nothing else.
If only the person who asked can settle what the question means, reply instead \
with one line that starts with ASK: and states your question to them."""


def schema_text(db: Path) -> str:
    """Every CREATE TABLE as the database states it, then sample rows."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        parts = []
        for name, ddl in con.execute(
            "select name, sql from sqlite_master where type='table' "
            "and name not like 'sqlite_%' order by name"
        ).fetchall():
            quoted = name.replace('"', '""')
            cur = con.execute(f'select * from "{quoted}" limit {SAMPLE_ROWS}')
            head = [d[0] for d in cur.description]
            rows = [[str(v)[:CELL_CHARS] for v in row] for row in cur.fetchall()]
            parts.append(f"{ddl}\n-- sample rows: {json.dumps([head, *rows])}")
        return "\n\n".join(parts)
    finally:
        con.close()


def parse_answer(text: str) -> tuple[str, str]:
    """``("ask", question)``, ``("sql", statement)`` or ``("none", "")``."""
    body = text.strip()
    if body.startswith("ASK:"):
        return "ask", body[4:].strip()
    block = re.search(r"```(?:sql)?\s*(.*?)```", body, re.S)
    statement = (block.group(1) if block else body).strip()
    return ("sql", statement) if statement else ("none", "")


def judge(db: Path, kind: str, value: str, gold_rows: list[tuple[Any, ...]]) -> str:
    if kind == "ask":
        return "asked"
    if kind != "sql":
        return "error"
    rows, err = execute_readonly(db, value, 120.0)
    if err or rows is None:
        return "error"
    return bird_run.grade({"rows": rows}, gold_rows)


def call(base: str, model: str, schema: str, question: str) -> tuple[str, str | None]:
    payload = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"{schema}\n\nQuestion: {question}"},
            ],
        }
    ).encode()
    req = urllib.request.Request(
        base.rstrip("/") + "/chat/completions",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:  # noqa: S310
        body = json.loads(resp.read())
    return str(body["choices"][0]["message"]["content"]), body.get("model")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="OpenAI-style /v1 base")
    ap.add_argument("--model", default="claude")
    ap.add_argument("--bird-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--gold-cache", required=True)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--against", help="a DMS run directory to compare with")
    args = ap.parse_args(argv)

    bird, out = Path(args.bird_dir), Path(args.out)
    questions = load_questions(bird / "mini_dev_sqlite.json")
    by_id = {bird_run.qid_of(q, i): q for i, q in enumerate(questions)}
    wanted = sorted(bird_run.split_ids(list(by_id)))
    dbs = {db_id_of(by_id[q]) for q in wanted}
    sources = {db: locate_db(bird / "dev_databases", db) for db in dbs}
    cache = Path(args.gold_cache)
    gold_dbs = {db: bird_run.gold_copy(p, cache / p.name) for db, p in sources.items()}
    schemas = {db: schema_text(p) for db, p in sources.items()}

    def one(qid: str) -> None:
        saved = out / "answers" / f"{qid}.json"
        if saved.is_file():
            return
        item = by_id[qid]
        db = db_id_of(item)
        sql = gold_sql_of(item)
        digest = hashlib.sha256(f"{qid}\n{sql}".encode()).hexdigest()[:16]
        gold_rows, err = bird_run.gold_rows_of(
            gold_dbs[db], sql, out.parent / "goldrows" / f"{digest}.pickle", 300.0
        )
        if err or gold_rows is None:
            print(f"{qid} gold_error {err}", flush=True)
            return
        started = time.perf_counter()
        try:
            text, served = call(args.base, args.model, schemas[db], asked_text(item, evidence=True))
        except Exception as exc:  # noqa: BLE001 - no answer is asked again, never scored
            print(f"{qid} no_answer {type(exc).__name__}", flush=True)
            return
        latency = round((time.perf_counter() - started) * 1000.0, 1)
        kind, value = parse_answer(text)
        result = judge(sources[db], kind, value, gold_rows)
        bird_run._save(out / "debug" / f"{qid}.json", {"kind": kind, "value": value})
        bird_run._save(
            saved,
            {
                "qid": qid,
                "db_id": db,
                "result": result,
                "latency_ms": latency,
                "served_model": served,
            },
        )
        print(f"{qid} {db} {result}", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        list(pool.map(one, wanted))

    records = bird_run.load_records(out)
    counts: dict[str, int] = {}
    for record in records:
        counts[record["result"]] = counts.get(record["result"], 0) + 1
    latencies = [float(r["latency_ms"]) for r in records]
    report: dict[str, Any] = {
        "n": len(records),
        "missing": len(wanted) - len(records),
        "counts": counts,
        "p50_s": round((bird_run.percentile(latencies, 50) or 0.0) / 1000.0, 1),
    }
    if args.against:
        dms = {r["qid"]: r for r in bird_run.load_records(Path(args.against))}
        both = [r for r in records if r["qid"] in dms]
        right = {r["qid"] for r in both if r["result"] == "correct"}
        ours = {q for q, r in dms.items() if r["first"] == "correct"}
        report["paired_n"] = len(both)
        report["raw_right"] = len(right)
        report["dms_right"] = len(ours & {r["qid"] for r in both})
        report["raw_only"] = {
            q: [dms[q]["first"], dms[q].get("tag")] for q in sorted(right - ours)
        }
        report["dms_only"] = sorted(ours & {r["qid"] for r in both} - right)
    bird_run._save(out / "report.json", report)
    print(json.dumps(report), flush=True)
    return 0 if report["missing"] == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
