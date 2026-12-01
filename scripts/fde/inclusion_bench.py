"""LINK-INCLUSION-02 bench: type-agnostic link candidates against the gold FK graph.

Builds the five FDE-SCENARIOS-01 companies in DuckDB with no declared keys,
runs ``link_inclusion.inclusion_candidates`` over every table, and compares the
candidates with each company's declared foreign keys (the gold join graph).

This measures the statistical stage only: candidates a model adjudicates and
DMS then re-measures. It is not the end-to-end FK precision of a drafted
ontology, which needs the model and is not claimed here.

    python scripts/fde/inclusion_bench.py            # table per company + totals
    python scripts/fde/inclusion_bench.py --json     # machine-readable
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def bench(companies: list[str] | None = None) -> dict[str, Any]:
    import duckdb
    from dms_executor.link_inclusion import inclusion_candidates

    scenarios = _load("fde_scenarios_data", ROOT / "tests" / "fde_scenarios" / "scenarios.py")
    runner = _load("fde_scenarios_runner", ROOT / "scripts" / "verify" / "fde_scenarios.py")
    picked = companies or list(scenarios.COMPANIES)
    per_company: dict[str, Any] = {}
    by_type: dict[str, dict[str, int]] = {}
    totals = {"gold": 0, "strong_tp": 0, "strong_fp": 0, "any_tp": 0, "candidates": 0}
    with tempfile.TemporaryDirectory() as tmp:
        for company in picked:
            ds = scenarios.build(company)
            db = runner.build_duckdb(company, Path(tmp) / f"{company}.duckdb")
            con = duckdb.connect(str(db), read_only=True)
            try:
                got = inclusion_candidates(con, [t.name for t in ds.tables])
            finally:
                con.close()
            kinds = {(t.name, c): k for t in ds.tables for c, k in t.columns}
            gold = {(t.name, c, rt, rc) for t in ds.tables for c, rt, rc in t.fks}
            strong = {
                (c["child"], c["column"], c["parent"], c["parent_column"])
                for c in got
                if c["tier"] == "strong"
            }
            anyc = {(c["child"], c["column"], c["parent"], c["parent_column"]) for c in got}
            for edge in gold:
                slot = by_type.setdefault(
                    kinds[(edge[0], edge[1])], {"gold": 0, "strong": 0, "any": 0}
                )
                slot["gold"] += 1
                slot["strong"] += edge in strong
                slot["any"] += edge in anyc
            row = {
                "gold": len(gold),
                "strong_tp": len(strong & gold),
                "strong_fp": len(strong - gold),
                "any_tp": len(anyc & gold),
                "candidates": len(anyc),
                "missed": sorted(".".join(e[:2]) + "->" + ".".join(e[2:]) for e in gold - anyc),
            }
            per_company[company] = row
            for key in totals:
                totals[key] += row[key]
    strong_found = totals["strong_tp"] + totals["strong_fp"]
    return {
        "stage": "statistical candidates (before model adjudication)",
        "companies": per_company,
        "by_key_type": {
            k: {
                **v,
                "strong_recall": _ratio(v["strong"], v["gold"]),
                "any_recall": _ratio(v["any"], v["gold"]),
            }
            for k, v in sorted(by_type.items())
        },
        "totals": {
            **totals,
            "strong_precision": _ratio(totals["strong_tp"], strong_found),
            "strong_recall": _ratio(totals["strong_tp"], totals["gold"]),
            "any_recall": _ratio(totals["any_tp"], totals["gold"]),
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("companies", nargs="*")
    args = ap.parse_args(argv)
    out = bench(args.companies or None)
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
        return 0
    print(out["stage"])
    for name, row in out["companies"].items():
        print(
            f"{name:14} gold {row['gold']:3}  strong tp {row['strong_tp']:3}"
            f" fp {row['strong_fp']:3}  any tp {row['any_tp']:3}  missed {row['missed']}"
        )
    for kind, row in out["by_key_type"].items():
        print(
            f"key {kind:5} gold {row['gold']:3}  strong recall {row['strong_recall']}"
            f"  any recall {row['any_recall']}"
        )
    t = out["totals"]
    print(
        f"total gold {t['gold']}  strong precision {t['strong_precision']}  "
        f"strong recall {t['strong_recall']}  any recall {t['any_recall']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
