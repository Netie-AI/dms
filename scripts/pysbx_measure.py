"""DMS-PYSBX-01 measured run: a large Parquet aggregation under a memory cap.

Writes a seeded Parquet file of about ``--gb`` GB, registers it as a result,
then runs the aggregation inside the analysis sandbox (DuckDB, then Polars
streaming) under ``--memory-gb`` and checks every figure against totals the
host computed while writing the file. Also runs a library check (statsforecast,
statsmodels, scikit-learn, LightGBM, pandas, Polars, DuckDB under the guards).

    python scripts/pysbx_measure.py --gb 2 --memory-gb 4 \
        --python .venv-sbx/bin/python --report /tmp/pysbx_report.json

Exit 0 only when every run passed and every figure matched.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "executor"))

import types  # noqa: E402

import numpy as np  # noqa: E402
import pyarrow as pa  # noqa: E402
import pyarrow.parquet as pq  # noqa: E402

# The sandbox modules only. dms_executor/__init__ needs the Cortex client,
# which a measuring host may not have installed.
if "dms_executor" not in sys.modules:
    _pkg = types.ModuleType("dms_executor")
    _pkg.__path__ = [str(ROOT / "packages" / "executor" / "dms_executor")]  # type: ignore[attr-defined]
    sys.modules["dms_executor"] = _pkg
from dms_executor.py_sandbox import SandboxLimits, run_analysis  # noqa: E402
from dms_executor.result_registry import ResultRegistry  # noqa: E402

GiB = 1024**3
BATCH = 1_000_000
STORES = 500
DAYS = 1096

DUCKDB_CODE = """
import json, os, duckdb
src = INPUTS["sales"]
duckdb.sql(f'''COPY (
    SELECT store, day, COUNT(*) AS n, SUM(qty) AS qty, SUM(amount) AS amount, AVG(price) AS price
    FROM read_parquet('{src}') GROUP BY store, day ORDER BY store, day
) TO '{OUT}/by_store_day.parquet' (FORMAT parquet)''')
rows, qty, amount = duckdb.sql(
    f"SELECT COUNT(*), SUM(qty), SUM(amount) FROM read_parquet('{src}')").fetchall()[0]
json.dump({"rows": int(rows), "qty": int(qty), "amount": float(amount)},
          open(os.path.join(OUT, "totals.json"), "w"))
print("duckdb rows", rows)
"""

POLARS_CODE = """
import json, os, polars as pl
lf = pl.scan_parquet(INPUTS["sales"])
agg = (lf.group_by("store", "day")
         .agg(pl.len().alias("n"), pl.col("qty").sum(), pl.col("amount").sum())
         .sort("store", "day"))
agg.sink_parquet(os.path.join(OUT, "by_store_day_polars.parquet"))
tot = lf.select(pl.len().alias("rows"), pl.col("qty").sum(), pl.col("amount").sum()).collect(
    engine="streaming")
json.dump({"rows": int(tot["rows"][0]), "qty": int(tot["qty"][0]),
           "amount": float(tot["amount"][0])}, open(os.path.join(OUT, "totals_polars.json"), "w"))
print("polars rows", tot["rows"][0])
"""

LIBS_CODE = """
import json, os
import numpy as np
rng = np.random.default_rng(7)
t = np.arange(120)
y = 100 + 0.5 * t + 10 * np.sin(2 * np.pi * t / 12) + rng.normal(0, 1, 120)
X = t.reshape(-1, 1).astype(float)
seen = {}

def check(name, fn):
    try:
        seen[name] = {"ok": True, **fn()}
    except Exception as exc:
        seen[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}

def _duckdb():
    import duckdb
    total = duckdb.sql("SELECT SUM(x) FROM range(10) t(x)").fetchall()[0][0]
    return {"version": duckdb.__version__, "sum": total}

def _polars():
    import polars as pl
    return {"version": pl.__version__, "sum": int(pl.DataFrame({"x": range(10)})["x"].sum())}

def _pandas():
    import pandas as pd
    return {"version": pd.__version__, "sum": int(pd.Series(range(10)).sum())}

def _statsforecast():
    import pandas as pd, polars as pl, statsforecast
    from statsforecast import StatsForecast
    from statsforecast.models import AutoETS, SeasonalNaive
    ds = pd.date_range("2016-01-01", periods=120, freq="MS")
    df = pd.DataFrame({"unique_id": "s1", "ds": ds, "y": y})
    models = [AutoETS(season_length=12), SeasonalNaive(season_length=12)]
    sf = StatsForecast(models=models, freq="MS", n_jobs=1)
    fc = sf.forecast(df=df, h=12)
    pl.from_pandas(fc).write_parquet(os.path.join(OUT, "forecast.parquet"))
    return {"version": statsforecast.__version__, "forecast_rows": int(len(fc))}

def _statsmodels():
    import statsmodels, statsmodels.api as sm
    slope = float(sm.OLS(y, sm.add_constant(t)).fit().params[1])
    return {"version": statsmodels.__version__, "slope": slope}

def _sklearn():
    import sklearn
    from sklearn.linear_model import LinearRegression
    return {"version": sklearn.__version__, "slope": float(LinearRegression().fit(X, y).coef_[0])}

def _lightgbm():
    import lightgbm as lgb
    m = lgb.LGBMRegressor(n_estimators=20, verbose=-1, n_jobs=1).fit(X, y)
    return {"version": lgb.__version__, "pred_0": float(m.predict(np.array([[0.0]]))[0])}

for name, fn in [("duckdb", _duckdb), ("polars", _polars), ("pandas", _pandas),
                 ("statsforecast", _statsforecast), ("statsmodels", _statsmodels),
                 ("scikit-learn", _sklearn), ("lightgbm", _lightgbm)]:
    check(name, fn)
json.dump(seen, open(os.path.join(OUT, "libs.json"), "w"))
print({k: v["ok"] for k, v in seen.items()})
"""


def write_parquet(path: Path, target_bytes: int, seed: int) -> dict[str, float | int]:
    rng = np.random.default_rng(seed)
    rows = 0
    qty_total = 0
    sums: list[float] = []
    schema = pa.schema(
        [
            ("id", pa.int64()),
            ("store", pa.int32()),
            ("day", pa.int32()),
            ("qty", pa.int32()),
            ("amount", pa.float64()),
            ("price", pa.float64()),
            ("customer", pa.int64()),
        ]
    )
    with pq.ParquetWriter(path, schema, compression="snappy") as writer:
        while not path.exists() or path.stat().st_size < target_bytes:
            qty = rng.integers(1, 50, BATCH, dtype=np.int32)
            amount = rng.normal(100.0, 40.0, BATCH)
            batch = pa.table(
                {
                    "id": np.arange(rows, rows + BATCH, dtype=np.int64),
                    "store": rng.integers(0, STORES, BATCH, dtype=np.int32),
                    "day": rng.integers(0, DAYS, BATCH, dtype=np.int32),
                    "qty": qty,
                    "amount": amount,
                    "price": rng.uniform(1.0, 500.0, BATCH),
                    "customer": rng.integers(0, 10**12, BATCH, dtype=np.int64),
                },
                schema=schema,
            )
            writer.write_table(batch, row_group_size=BATCH)
            rows += BATCH
            qty_total += int(qty.sum(dtype=np.int64))
            sums.append(math.fsum(amount.tolist()))
    return {"rows": rows, "qty": qty_total, "amount": math.fsum(sums)}


def _check(totals: dict, truth: dict) -> list[str]:  # type: ignore[type-arg]
    bad = []
    if totals["rows"] != truth["rows"]:
        bad.append(f"rows {totals['rows']} != {truth['rows']}")
    if totals["qty"] != truth["qty"]:
        bad.append(f"qty {totals['qty']} != {truth['qty']}")
    if not math.isclose(totals["amount"], truth["amount"], rel_tol=1e-9):
        bad.append(f"amount {totals['amount']} != {truth['amount']}")
    return bad


def _summary(res: dict) -> dict:  # type: ignore[type-arg]
    keep = (
        "ok",
        "code",
        "error",
        "backend",
        "wall_s",
        "peak_rss_bytes",
        "peak_source",
        "limits",
        "guards",
        "stdout",
    )
    body = {k: res.get(k) for k in keep}
    body["outputs"] = [
        {k: o.get(k) for k in ("result_id", "name", "kind", "row_count", "bytes", "sha256")}
        for o in res.get("outputs", [])
    ]
    if not res.get("ok"):
        body["stderr"] = res.get("stderr", "")[-2000:]
    return body


def _load_json(reg: ResultRegistry, res: dict, name: str) -> dict:  # type: ignore[type-arg]
    rec = next(o for o in res["outputs"] if o["name"] == name)
    stored = reg.get(rec["result_id"])
    assert stored is not None
    return json.loads(Path(stored.path).read_text(encoding="utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gb", type=float, default=2.0)
    ap.add_argument("--memory-gb", type=float, default=4.0)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--timeout", type=float, default=900.0)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--work", default="/tmp/dms-pysbx-measure")
    ap.add_argument("--report", default="")
    ap.add_argument("--seed", type=int, default=20261212)
    ap.add_argument("--skip-polars", action="store_true")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    work = Path(args.work)
    if work.exists():
        for p in work.rglob("*"):
            if p.is_dir():
                p.chmod(0o755)
        shutil.rmtree(work)
    work.mkdir(parents=True)
    reg = ResultRegistry(work / "results")
    limits = SandboxLimits(
        memory_bytes=int(args.memory_gb * GiB), timeout_s=args.timeout, threads=args.threads
    )
    report: dict = {  # type: ignore[type-arg]
        "host": {
            "machine": platform.machine(),
            "kernel": platform.release(),
            "cpus": os.cpu_count(),
            "python_sandbox": args.python,
        },
        "limits": {
            "memory_bytes": limits.memory_bytes,
            "threads": limits.threads,
            "timeout_s": limits.timeout_s,
        },
    }
    failures: list[str] = []

    t0 = time.monotonic()
    raw = work / "sales.parquet"
    truth = write_parquet(raw, int(args.gb * 1e9), args.seed)
    report["input"] = {
        "bytes": raw.stat().st_size,
        "rows": truth["rows"],
        "write_s": round(time.monotonic() - t0, 1),
        "row_groups": pq.ParquetFile(raw).num_row_groups,
    }
    rec = reg.register_file(raw, name="sales", move=True)
    report["input"]["result_id"] = rec.result_id
    report["input"]["sha256"] = rec.sha256

    runs = [("duckdb", DUCKDB_CODE, "totals", "by_store_day")]
    if not args.skip_polars:
        runs.append(("polars", POLARS_CODE, "totals_polars", "by_store_day_polars"))
    for label, code, totals_name, agg_name in runs:
        res = run_analysis(
            code,
            {"sales": rec.result_id},
            registry=reg,
            limits=limits,
            backend="local",
            python=args.python,
            work_dir=work,
        )
        report[label] = _summary(res)
        if not res["ok"]:
            failures.append(f"{label}: {res['code']}")
            continue
        totals = _load_json(reg, res, totals_name)
        report[label]["totals"] = totals
        bad = _check(totals, truth)
        agg = next(o for o in res["outputs"] if o["name"] == agg_name)
        n_sum = int(
            pq.read_table(reg.get(agg["result_id"]).path, columns=["n"])["n"]  # type: ignore[union-attr]
            .to_numpy()
            .sum()
        )
        report[label]["agg_n_sum"] = n_sum
        if n_sum != truth["rows"]:
            bad.append(f"sum of group n {n_sum} != {truth['rows']}")
        if agg["row_count"] > STORES * DAYS:
            bad.append(f"{agg['row_count']} groups > {STORES * DAYS}")
        if res["peak_rss_bytes"] > limits.memory_bytes:
            bad.append("peak over the cap")
        report[label]["checks"] = bad or ["all figures match host truth"]
        failures += [f"{label}: {b}" for b in bad]

    libs = run_analysis(
        LIBS_CODE,
        {},
        registry=reg,
        limits=SandboxLimits(timeout_s=300.0, threads=2),
        backend="local",
        python=args.python,
        work_dir=work,
    )
    report["libs"] = _summary(libs)
    if libs["ok"]:
        per_lib = _load_json(reg, libs, "libs")
        report["libs"]["result"] = per_lib
        failures += [f"libs: {k}: {v['error']}" for k, v in per_lib.items() if not v["ok"]]
    else:
        failures.append(f"libs: {libs['code']}")

    report["truth"] = truth
    report["failures"] = failures
    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    print(text)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    if not args.keep:
        for p in work.rglob("*"):
            if p.is_dir():
                p.chmod(0o755)
        shutil.rmtree(work, ignore_errors=True)
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
