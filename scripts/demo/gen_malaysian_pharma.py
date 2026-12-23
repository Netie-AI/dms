#!/usr/bin/env python3
"""CLI generator for the Malaysian Pharmacy & Distributor sales-demo scenario.

Usage:
  python scripts/demo/gen_malaysian_pharma.py --out /tmp/pharma_demo --print-script
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for rel in ("packages/core", "packages/executor", "tests"):
    p = str(ROOT / rel)
    if p not in sys.path:
        sys.path.insert(0, p)

from fixtures.malaysian_pharma import PHARMA_DEMO_QUESTIONS, write_pharma_bundle  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("/tmp/dms-malaysian-pharma-demo"),
        help="Output directory for generated SQLite/DuckDB databases, Excel workbooks, and ground truth",
    )
    parser.add_argument(
        "--print-script",
        action="store_true",
        help="Print the 8 demo questions and expected answers to stdout",
    )
    args = parser.parse_args(argv)

    pack = write_pharma_bundle(args.out)
    summary = {
        "out_dir": str(args.out),
        "company": pack["company"],
        "people": len(pack["people"]),
        "workbooks": sorted(p.name for p in (args.out / "workbooks").glob("*.xlsx")),
        "questions": len(PHARMA_DEMO_QUESTIONS),
    }
    print(json.dumps(summary, indent=2))

    if args.print_script:
        print("\n=== Demo Script: Malaysian Pharmacy & Distributor ===")
        for idx, item in enumerate(pack["questions"], start=1):
            print(f"\nQ{idx} [{item['qid']}] (act_as={item['actor']}): {item['question']}")
            if item["expect_abstain_reason"]:
                print(f"  Expected: ABSTAIN ({item['expect_abstain_reason']})")
            else:
                rows = item["expected_rows"]
                preview = rows[:3]
                suffix = f" ... ({len(rows)} rows total)" if len(rows) > 3 else f" ({len(rows)} rows)"
                print(f"  Expected{suffix}: {json.dumps(preview)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
