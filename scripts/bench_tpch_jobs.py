"""TPC-H through DMS query jobs (DMS-JOBS-01). Measures; does not grade.

Generates TPC-H at ``--sf`` with DuckDB's ``tpch`` extension (once, into
``--db``), then submits the 22 reference queries one at a time through
``dms_executor.query_jobs``: the same gate, child process, memory cap,
spill directory, progress events and Parquet result a user's job gets.
Nothing is sent to a model.

Per query it records: status, wall seconds (submit to terminal event),
the count of progress events and the highest percent DuckDB reported,
the child's peak RSS, the peak spill bytes, the exact result row count,
the result hash, and the planner's estimated scan rows. Where DuckDB ships
reference answers for the scale factor (0.01, 0.1, 1), the row count is
compared to that answer.

    python scripts/bench_tpch_jobs.py --sf 10 --memory-limit 2GB --threads 4 \
        --db .tmp/tpch/sf10.duckdb --out .tmp/tpch/sf10.json

Needs the DuckDB ``tpch`` extension (``INSTALL tpch`` downloads it once).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _pkg in (
    "apps/api",
    "packages/core",
    "packages/cortex_client",
    "packages/executor",
    "packages/ledger",
):
    _p = str(ROOT / _pkg)
    if _p not in sys.path:
        sys.path.insert(0, _p)

TABLES = ("customer", "lineitem", "nation", "orders", "part", "partsupp", "region", "supplier")
ACTOR = "bench"
SPACE = "bench_tpch"


def _generate_child(db: Path, sf: float) -> None:
    import duckdb

    con = duckdb.connect(str(db))
    # Bounded so generation shares the host: chunks of about SF1 each.
    con.execute("SET memory_limit='3GB'")
    con.execute("INSTALL tpch")
    con.execute("LOAD tpch")
    children = max(1, math.ceil(sf))
    if children == 1:
        con.execute(f"CALL dbgen(sf={sf})")
    else:
        for step in range(children):
            con.execute(f"CALL dbgen(sf={sf}, children={children}, step={step})")
    con.execute("CHECKPOINT")
    con.close()


def generate(db: Path, sf: float) -> dict[str, Any]:
    """dbgen in a child process, so its peak RSS is measured on its own."""
    db.parent.mkdir(parents=True, exist_ok=True)
    tmp = db.with_suffix(".part.duckdb")
    tmp.unlink(missing_ok=True)
    t0 = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    subprocess.run(
        [sys.executable, __file__, "--generate-into", str(tmp), "--sf", str(sf)],
        check=True,
    )
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    os.replace(tmp, db)
    return {
        "seconds": round(time.monotonic() - t0, 2),
        "peak_rss_bytes": max(before, after) * 1024,
        "db_bytes": db.stat().st_size,
    }


def tpch_queries_and_answers(sf: float) -> tuple[dict[int, str], dict[int, int]]:
    import duckdb

    con = duckdb.connect()
    con.execute("LOAD tpch")
    queries = {
        int(n): str(q)
        for n, q in con.execute("SELECT query_nr, query FROM tpch_queries()").fetchall()
    }
    answers: dict[int, int] = {}
    for n, sf_row, text in con.execute(
        "SELECT query_nr, scale_factor, answer FROM tpch_answers()"
    ).fetchall():
        if math.isclose(float(sf_row), float(sf)):
            lines = [ln for ln in str(text).splitlines() if ln.strip()]
            answers[int(n)] = max(0, len(lines) - 1)  # header line
    con.close()
    return queries, answers


def table_rows(db: Path) -> dict[str, int]:
    import duckdb

    con = duckdb.connect(str(db), read_only=True)
    try:
        return {t: int(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in TABLES}
    finally:
        con.close()


def machine() -> dict[str, Any]:
    info: dict[str, Any] = {"cpus": os.cpu_count()}
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    info["mem_total_bytes"] = int(line.split()[1]) * 1024
    except OSError:
        pass
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("model name"):
                    info["cpu"] = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    import duckdb

    info["duckdb"] = duckdb.__version__
    info["python"] = sys.version.split()[0]
    return info


def run_query(qnr: int, sql: str, db: Path, timeout_s: float) -> dict[str, Any]:
    from dms_executor import query_jobs

    t0 = time.monotonic()
    doc = query_jobs.submit(
        sql=sql,
        space_id=SPACE,
        actor=ACTOR,
        warehouse=db,
        grants=set(TABLES),
        timeout_s=timeout_s,
    )
    doc = query_jobs.wait(doc["job_id"], actor=ACTOR, space_id=SPACE, timeout=timeout_s + 60)
    wall = time.monotonic() - t0
    events = query_jobs.events(doc["job_id"], actor=ACTOR, space_id=SPACE)
    progress = [e for e in events if e["stage"] in {"running", "writing"}]
    engine = [e for e in progress if e.get("source") == "engine"]
    pcts = [float(e["progress"]) for e in engine if e.get("progress") is not None]
    est = doc.get("estimate") or {}
    return {
        "q": qnr,
        "status": doc["status"],
        "error": doc.get("error"),
        "seconds": round(wall, 3),
        "engine_ms": doc.get("elapsed_ms"),
        "progress_events": len(progress),
        "engine_progress_events": len(engine),
        "max_engine_progress_pct": round(max(pcts), 1) if pcts else None,
        "stages": [e["stage"] for e in events if e["stage"] not in {"running", "writing"}],
        "peak_rss_bytes": doc.get("peak_rss_bytes"),
        "spill_peak_bytes": doc.get("spill_peak_bytes"),
        "row_count": doc.get("row_count"),
        "sha256": doc.get("sha256"),
        "est_scan_rows": est.get("scan_rows"),
        "est_result_rows": est.get("result_rows"),
    }


def _mb(n: Any) -> str:
    return "n/a" if n is None else f"{n / 1_048_576:.1f}"


def pct(values: list[float], q: float) -> float:
    """Nearest-rank percentile. No interpolation, nothing rounded up."""
    ordered = sorted(values)
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[rank - 1]


def markdown(report: dict[str, Any]) -> str:
    rows = report["queries"]
    host = report["machine"]
    head = (
        "| Q | status | seconds | progress events (engine) | max engine % "
        "| peak RSS MB | spill peak MB | rows | rows vs answer |"
    )
    rule = "|---" * 9 + "|"
    lines = [
        f"TPC-H SF{report['sf']} via query jobs: memory_limit {report['memory_limit']}, "
        f"threads {report['threads']}, {host.get('cpu', '?')}, "
        f"{_mb(host.get('mem_total_bytes'))} MB RAM, DuckDB {host['duckdb']}.",
        "",
        head,
        rule,
    ]
    for r in rows:
        check = r.get("answer_rows_match")
        top = r["max_engine_progress_pct"]
        lines.append(
            f"| {r['q']} | {r['status']} | {r['seconds']:.2f} | "
            f"{r['progress_events']} ({r['engine_progress_events']}) | "
            f"{top if top is not None else 'n/a'} | "
            f"{_mb(r['peak_rss_bytes'])} | {_mb(r['spill_peak_bytes'])} | {r['row_count']} | "
            f"{'n/a' if check is None else ('match' if check else 'MISMATCH')} |"
        )
    s = report["summary"]
    lines += [
        "",
        f"Finished {s['done']}/{s['total']} done; with at least one progress event: "
        f"{s['with_progress_events']}/{s['total']}; with at least one DuckDB engine sample: "
        f"{s['with_engine_progress']}/{s['total']}. Total {s['total_seconds']:.2f} s, "
        f"p50 {s['p50_seconds']:.2f} s, p95 {s['p95_seconds']:.2f} s, "
        f"geomean {s['geomean_seconds']:.3f} s. "
        f"Max peak RSS {_mb(s['max_peak_rss_bytes'])} MB. Max spill {_mb(s['max_spill_bytes'])} MB "
        f"({s['queries_that_spilled']} queries spilled).",
    ]
    gen = report.get("generate")
    if gen:
        lines.append(
            f"dbgen: {gen['seconds']} s, peak RSS {_mb(gen['peak_rss_bytes'])} MB, "
            f"file {_mb(gen['db_bytes'])} MB."
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--sf", type=float, default=10.0)
    ap.add_argument("--db", type=Path, default=None)
    ap.add_argument("--jobs-dir", type=Path, default=None)
    ap.add_argument("--memory-limit", default="2GB")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=1800.0)
    ap.add_argument("--queries", default="1-22", help="e.g. 1-22 or 1,6,18")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--generate-into", type=Path, default=None, help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.generate_into is not None:
        _generate_child(args.generate_into, args.sf)
        return 0

    tag = f"sf{args.sf:g}"
    db = args.db or ROOT / ".tmp" / "tpch" / f"{tag}.duckdb"
    jobs_dir = args.jobs_dir or ROOT / ".tmp" / "tpch" / f"jobs_{tag}"
    out = args.out or ROOT / ".tmp" / "tpch" / f"{tag}.json"
    os.environ["DMS_QUERY_JOBS"] = "1"
    os.environ["DMS_QUERY_JOBS_DIR"] = str(jobs_dir)
    os.environ["DMS_LAKE_MEMORY_LIMIT"] = args.memory_limit
    os.environ["DMS_LAKE_THREADS"] = str(args.threads)
    os.environ["DMS_QUERY_JOBS_MAX_ACTIVE"] = "1"

    gen = None
    if not db.is_file():
        print(f"generating TPC-H {tag} into {db}", flush=True)
        gen = generate(db, args.sf)
        print(f"  {gen}", flush=True)
    queries, answers = tpch_queries_and_answers(args.sf)
    if "-" in args.queries:
        lo, hi = (int(x) for x in args.queries.split("-"))
        wanted = list(range(lo, hi + 1))
    else:
        wanted = [int(x) for x in args.queries.split(",")]
    results = []
    for n in wanted:
        r = run_query(n, queries[n], db, args.timeout)
        if n in answers and r["row_count"] is not None:
            r["answer_rows"] = answers[n]
            r["answer_rows_match"] = r["row_count"] == answers[n]
        results.append(r)
        print(
            f"Q{n:02d} {r['status']:9s} {r['seconds']:8.2f}s events={r['progress_events']:3d} "
            f"engine={r['engine_progress_events']:3d} max%={r['max_engine_progress_pct']} "
            f"rss={_mb(r['peak_rss_bytes'])}MB "
            f"spill={_mb(r['spill_peak_bytes'])}MB rows={r['row_count']}",
            flush=True,
        )
    secs = [r["seconds"] for r in results]
    done = [r for r in results if r["status"] == "done"]
    summary = {
        "total": len(results),
        "done": len(done),
        "with_progress_events": sum(1 for r in results if r["progress_events"] > 0),
        "with_engine_progress": sum(1 for r in results if r["engine_progress_events"] > 0),
        "total_seconds": sum(secs),
        "p50_seconds": pct(secs, 0.50),
        "p95_seconds": pct(secs, 0.95),
        "geomean_seconds": math.exp(statistics.fmean(math.log(max(s, 1e-6)) for s in secs)),
        "max_peak_rss_bytes": max((r["peak_rss_bytes"] or 0) for r in results),
        "max_spill_bytes": max((r["spill_peak_bytes"] or 0) for r in results),
        "queries_that_spilled": sum(1 for r in results if (r["spill_peak_bytes"] or 0) > 0),
        "answer_rows_checked": sum(1 for r in results if "answer_rows_match" in r),
        "answer_rows_mismatch": sum(1 for r in results if r.get("answer_rows_match") is False),
    }
    report = {
        "sf": args.sf,
        "memory_limit": args.memory_limit,
        "threads": args.threads,
        "db_bytes": db.stat().st_size,
        "table_rows": table_rows(db),
        "machine": machine(),
        "generate": gen,
        "queries": results,
        "summary": summary,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    md = markdown(report)
    out.with_suffix(".md").write_text(md, encoding="utf-8")
    print(md)
    return 0 if summary["done"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
