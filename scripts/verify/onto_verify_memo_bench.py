"""ONTO-VERIFY-MEMO-01 bench: what one ask pays to verify a Space ontology.

Builds a scratch star schema (one fact, ``--dims`` dimensions, a link from
the fact to each), then times ``load_verified_ontology`` on ``--asks``
fresh ontologies, the way the ask path builds one per question, with
``DMS_ONTO_VERIFY_MEMO`` off and then on. Then it writes one orphan row and
asks again, and checks that the memo refuses the broken link exactly as an
unmemoized run does.

No model call (PROVIDER: none). The scratch file is deleted at the end; the
demo warehouse is never opened.

    python scripts/verify/onto_verify_memo_bench.py --fact-rows 2000000 --dims 60
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

import duckdb


def _build(path: Path, *, fact_rows: int, dims: int, dim_rows: int) -> None:
    con = duckdb.connect(str(path))
    try:
        for d in range(dims):
            con.execute(
                f"CREATE TABLE dim_{d} AS SELECT i AS dim_{d}_id, 'v' || i AS label "
                f"FROM range({dim_rows}) t(i)"
            )
        cols = ", ".join(f"(i * {d + 7}) % {dim_rows} AS dim_{d}_id" for d in range(dims))
        con.execute(
            f"CREATE TABLE fact AS SELECT i AS fact_id, {cols}, (i % 997) * 1.5 AS amount "
            f"FROM range({fact_rows}) t(i)"
        )
    finally:
        con.close()


def _ontology(dims: int):  # noqa: ANN202 - Ontology imported after sys.path setup
    from dms_executor.ontology import Ontology

    onto = Ontology()
    onto.add_object("fact", "fact", ["fact_id"])
    for d in range(dims):
        onto.add_object(f"dim_{d}", f"dim_{d}", [f"dim_{d}_id"])
        onto.add_link(f"fact_dim_{d}", "fact", [f"dim_{d}_id"], f"dim_{d}", [f"dim_{d}_id"])
    return onto


def _time_asks(lake: Path, dims: int, asks: int) -> tuple[list[float], list[str]]:
    from dms_executor.generative_ask import cached_verify_violations, load_verified_ontology

    times: list[float] = []
    verdicts: list[str] = []
    for _ in range(asks):
        start = time.perf_counter()
        loaded = load_verified_ontology(lake, _ontology(dims))
        times.append((time.perf_counter() - start) * 1000.0)
        assert loaded is not None
        found = cached_verify_violations(loaded) or []
        verdicts.append("; ".join(f"{v.check}:{v.subject}:{v.detail}" for v in found) or "verified")
    return times, verdicts


def _ms(values: list[float]) -> str:
    ordered = sorted(values)
    p95 = ordered[max(0, int(round(0.95 * (len(ordered) - 1))))]
    return f"first {values[0]:.1f} ms, p50 {statistics.median(values):.1f} ms, p95 {p95:.1f} ms"


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[2]
    for sub in ("apps/api", "packages/core", "packages/cortex_client", "packages/executor",
                "packages/ledger", "packages/ao_vendor"):
        sys.path.insert(0, str(root / sub))
    ap = argparse.ArgumentParser()
    ap.add_argument("--fact-rows", type=int, default=2_000_000)
    ap.add_argument("--dims", type=int, default=60)
    ap.add_argument("--dim-rows", type=int, default=10_000)
    ap.add_argument("--asks", type=int, default=10)
    args = ap.parse_args(argv)

    from dms_executor import verify_memo

    with tempfile.TemporaryDirectory() as tmp:
        lake = Path(tmp) / "bench.duckdb"
        _build(lake, fact_rows=args.fact_rows, dims=args.dims, dim_rows=args.dim_rows)
        print(f"lake: fact {args.fact_rows:,} rows, {args.dims} dims x {args.dim_rows:,} rows, "
              f"{args.dims + 1} objects, {args.dims} links")

        os.environ[verify_memo.FLAG] = "0"
        off, off_verdicts = _time_asks(lake, args.dims, args.asks)
        print(f"memo off: {args.asks} asks, {_ms(off)}")

        os.environ[verify_memo.FLAG] = "1"
        verify_memo.reset()
        on, on_verdicts = _time_asks(lake, args.dims, args.asks)
        print(f"memo on:  {args.asks} asks, {_ms(on)}  stats {verify_memo.stats()}")
        same = set(on_verdicts) == set(off_verdicts) == {off_verdicts[0]}
        print(f"verdict identical on every ask: {same} ({off_verdicts[0][:80]})")

        con = duckdb.connect(str(lake))
        try:
            # One fact row pointing at a dim_0 member that does not exist.
            con.execute(
                "INSERT INTO fact SELECT * REPLACE "
                "(-1 AS dim_0_id, fact_id + 100000000 AS fact_id) FROM fact LIMIT 1"
            )
        finally:
            con.close()
        broken_on, on_after = _time_asks(lake, args.dims, 2)
        os.environ[verify_memo.FLAG] = "0"
        _, off_after = _time_asks(lake, args.dims, 1)
        print(f"after an orphan write, memo on: {_ms(broken_on)}")
        refused = "fk_intact:fact_dim_0" in on_after[0]
        identical = on_after[0] == on_after[1] == off_after[0]
        print(f"broken link refused after the write: {refused}; same text as memo off: {identical}")
    ok = same and refused and identical
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
