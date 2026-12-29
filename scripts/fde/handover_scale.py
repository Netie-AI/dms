"""Measured scale run of the handover check. Not part of the test suite.

    python scripts/fde/handover_scale.py --rows 1000000 --work /tmp/hv-scale

Builds two DuckDB files of ``--rows`` rows by 12 columns each (the new side
renamed, as a new system would be), plants a known number of missing, extra,
duplicated and changed rows plus rows that match only through a declared rule,
runs the kit with a DuckDB memory limit (default 2GB), and checks that every
planted fault is found and nothing else. Prints the time and the peak memory of
this process. Exit 0 only when every count matches.

Invented data only: ``range()`` and arithmetic, no customer row.
"""

from __future__ import annotations

import argparse
import json
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

_FDE = Path(__file__).resolve().parent
if str(_FDE) not in sys.path:
    sys.path.insert(0, str(_FDE))

PLANT = {"missing": 100, "extra": 50, "duplicate": 50, "changed": 100, "trimmed": 1000}

OLD_SQL = """
CREATE SCHEMA bronze;
CREATE TABLE bronze.orders AS
SELECT
  i AS id,
  'C' || lpad(CAST(i % 50000 AS VARCHAR), 6, '0') AS code,
  'Customer ' || CAST(i % 7919 AS VARCHAR)
    || CASE WHEN i % {trim_every} = 0 THEN '  ' ELSE '' END AS name,
  CAST((i % 100000) / 100.0 AS DECIMAL(14,2)) AS amount,
  CAST(i % 97 AS INTEGER) AS qty,
  (i % 1000) / 7.0 AS rate,
  CASE i % 3 WHEN 0 THEN 'MYR' WHEN 1 THEN 'SGD' ELSE 'USD' END AS ccy,
  DATE '2020-01-01' + CAST(i % 2000 AS INTEGER) AS created,
  TIMESTAMP '2024-01-01 00:00:00' + INTERVAL (i % 86400) SECOND AS updated,
  CASE WHEN i % 5 = 0 THEN 'N' ELSE 'Y' END AS status,
  repeat('x', CAST(i % 40 AS INTEGER)) AS note,
  i % 2 = 0 AS flag
FROM range(1, {rows} + 1) t(i);
"""

COLS = [
    "id",
    "code",
    "name",
    "amount",
    "qty",
    "rate",
    "ccy",
    "created",
    "updated",
    "status",
    "note",
    "flag",
]


def build(work: Path, rows: int) -> tuple[Path, Path]:
    import duckdb

    old, new = work / "old.duckdb", work / "new.duckdb"
    for p in (old, new):
        if p.exists():
            p.unlink()
    trim_every = max(1, rows // PLANT["trimmed"])
    sql = OLD_SQL.format(rows=rows, trim_every=trim_every)
    con = duckdb.connect(str(old))
    con.execute("SET memory_limit = '2GB'")
    con.execute(sql)
    con.close()
    con = duckdb.connect(str(new))
    con.execute("SET memory_limit = '2GB'")
    con.execute(sql)
    t = "bronze.orders"
    step = rows // 1000
    # Missing: every step-th id from 1 up to 100 of them.
    con.execute(f"DELETE FROM {t} WHERE id % {step} = 1 AND id < {step * PLANT['missing']}")
    # Changed: amount + 1 on ids ending in 7 within a band that nothing else touches.
    con.execute(
        f"UPDATE {t} SET amount = amount + 1 WHERE id % {step} = 7 "
        f"AND id < {step * PLANT['changed']}"
    )
    # Duplicate: copy rows whose id % step == 3.
    con.execute(
        f"INSERT INTO {t} SELECT * FROM {t} WHERE id % {step} = 3 "
        f"AND id < {step * PLANT['duplicate']}"
    )
    # Extra: keys the old system never had.
    con.execute(
        f"INSERT INTO {t} SELECT * REPLACE (id + {rows * 10} AS id) FROM {t} "
        f"WHERE id <= {PLANT['extra']} AND id % {step} NOT IN (1, 3)"
    )
    # The new system trims names and spells status out: format changes, not faults.
    con.execute(
        f"UPDATE {t} SET name = trim(name), "
        "status = CASE status WHEN 'Y' THEN 'Active' ELSE 'Closed' END"
    )
    for c in COLS:
        con.execute(f'ALTER TABLE {t} RENAME COLUMN "{c}" TO "n_{c}"')
    con.execute(f"ALTER TABLE {t} RENAME TO order_v2")
    con.close()
    return old, new


def expected(rows: int) -> dict[str, int]:
    step = rows // 1000
    missing = len([i for i in range(1, step * PLANT["missing"]) if i % step == 1])
    changed = len([i for i in range(1, step * PLANT["changed"]) if i % step == 7])
    dup = len([i for i in range(1, step * PLANT["duplicate"]) if i % step == 3])
    extra = len([i for i in range(1, PLANT["extra"] + 1) if i % step not in (1, 3)])
    return {
        "missing_row": missing,
        "changed_value": changed,
        "duplicate_row": dup,
        "extra_row": extra,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--rows", type=int, default=1_000_000)
    ap.add_argument("--work", default="")
    ap.add_argument("--memory-limit", default="2GB")
    ap.add_argument("--threads", type=int, default=2)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)
    import yaml
    from kits import handover as kit

    work = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="hv-scale-"))
    work.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    build(work, args.rows)
    built = time.perf_counter() - t0
    mapping = {
        "approved_by": "scale run",
        "approved_at": "2026-12-25",
        "tables": [
            {
                "old": "orders",
                "new": "order_v2",
                "key": ["id"],
                "columns": {
                    **{c: f"n_{c}" for c in COLS},
                    "name": {"new": "n_name", "rules": ["trim"]},
                    "status": {
                        "new": "n_status",
                        "rules": [{"value_map": {"Y": "Active", "N": "Closed"}}],
                    },
                    "amount": {"new": "n_amount", "unit": "ccy"},
                },
            }
        ],
    }
    (work / "handover_map.yaml").write_text(yaml.safe_dump(mapping), encoding="utf-8")
    data = {
        "handover": {
            "old": {"landed": "old.duckdb"},
            "new": {"landed": "new.duckdb"},
            "memory_limit": args.memory_limit,
            "threads": args.threads,
            "temp_dir": str(work / "spill"),
        }
    }
    run_dir = work / "runs" / "scale"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    t1 = time.perf_counter()
    doc = kit.run(work, data, run_dir)
    checked = time.perf_counter() - t1
    peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    rows_check = next((c for c in doc["checks"] if c["id"] == "K13.10.01"), None)
    if rows_check is None:
        print(json.dumps(doc["checks"], indent=1, default=str))
        return 1
    got = rows_check["evidence"]["findings"]
    want = expected(args.rows)
    ok = got == want
    out = {
        "rows_per_side": args.rows,
        "columns": len(COLS),
        "memory_limit": args.memory_limit,
        "threads": args.threads,
        "build_seconds": round(built, 1),
        "check_seconds": round(checked, 1),
        "peak_rss_mb": round(peak_mb),
        "status": doc["status"],
        "findings": got,
        "expected": want,
        "matched_by_rule": rows_check["evidence"]["matched_by_rule"],
        "totals_status": next(c for c in doc["checks"] if c["id"] == "K13.20.01")["status"],
        "ok": ok,
    }
    print(json.dumps(out, indent=1))
    if not args.keep and not args.work:
        shutil.rmtree(work, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
