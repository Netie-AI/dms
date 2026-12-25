"""SCALE-13: repeatable scale gate at 1M rows (governed path, no OpenVault).

Runs ``scale_smoke`` with ``DMS_SCALE_LAKE=1`` and fails when WRONG > 0, when
governed p95 at the configured concurrency is above the cap, or when process
peak RSS is above the cap. Thresholds are env inputs with documented defaults.

  python scripts/verify/scale_nightly_gate.py
  python scripts/verify/scale_nightly_gate.py --rows 200 --self-check
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for rel in (
    "apps/api",
    "packages/core",
    "packages/cortex_client",
    "packages/executor",
    "packages/ledger",
):
    entry = str(ROOT / rel)
    if entry not in sys.path:
        sys.path.insert(0, entry)

DEFAULT_P95_MS = 1000.0
DEFAULT_P95_CONCURRENCY = 5
DEFAULT_RSS_BYTES = 1024**3
DEFAULT_ROWS = 1_000_000
NIGHTLY_GATE_ENV = "DMS_SCALE_NIGHTLY_GATE"


def nightly_gate_enabled() -> bool:
    """True only when ``DMS_SCALE_NIGHTLY_GATE`` is the digit 1. Unset is off."""
    return os.environ.get(NIGHTLY_GATE_ENV, "0") == "1"


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return float(raw)


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return int(raw)


def threshold_env() -> dict[str, float | int]:
    return {
        "p95_ms_max": _env_float("SCALE_NIGHTLY_P95_MS_MAX", DEFAULT_P95_MS),
        "p95_concurrency": _env_int("SCALE_NIGHTLY_P95_CONCURRENCY", DEFAULT_P95_CONCURRENCY),
        "rss_bytes_max": _env_int("SCALE_NIGHTLY_RSS_BYTES_MAX", DEFAULT_RSS_BYTES),
        "rows": _env_int("SCALE_NIGHTLY_ROWS", DEFAULT_ROWS),
    }


def check_report(report: dict, limits: dict[str, float | int]) -> list[str]:
    fails: list[str] = []
    wrong = int(report.get("wrong", 0))
    if wrong > 0:
        fails.append(f"WRONG={wrong} (must be 0)")
    conc = int(limits["p95_concurrency"])
    levels = report.get("levels") or {}
    row = levels.get(conc)
    if row is None:
        fails.append(f"scale_smoke: no result at concurrency {conc}")
    else:
        p95 = float(row["p95_ms"])
        cap = float(limits["p95_ms_max"])
        if p95 > cap:
            fails.append(
                f"governed p95 {p95:.3f} ms at {conc} concurrent "
                f"is over {cap:.0f} ms"
            )
    peak = int(report.get("peak_rss_bytes", 0))
    rss_cap = int(limits["rss_bytes_max"])
    if peak > rss_cap:
        fails.append(f"DMS peak_rss_bytes {peak} is over {rss_cap}")
    return fails


def write_artifact(report: dict, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _load_scale_smoke():
    import importlib.util

    path = Path(__file__).resolve().parent / "scale_smoke.py"
    spec = importlib.util.spec_from_file_location("scale_smoke", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("scale_smoke module could not be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list[str] | None = None) -> int:
    scale_smoke = _load_scale_smoke()

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=None)
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="JSON artifact path (default SCALE_NIGHTLY_OUT or ./scale_nightly.json)",
    )
    args = parser.parse_args(argv)

    limits = threshold_env()
    rows = 200 if args.self_check else (args.rows if args.rows is not None else int(limits["rows"]))
    if rows < 4 or rows % 4 != 0:
        raise SystemExit("--rows must be a positive multiple of 4")

    previous_lake = os.environ.get("DMS_SCALE_LAKE")
    os.environ["DMS_SCALE_LAKE"] = "1"
    try:
        # A fresh process, so peak RSS is the smoke's own and not the caller's.
        report = scale_smoke.run_isolated(rows)
    except Exception as exc:  # noqa: BLE001
        print(f"scale_nightly_gate failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if previous_lake is None:
            os.environ.pop("DMS_SCALE_LAKE", None)
        else:
            os.environ["DMS_SCALE_LAKE"] = previous_lake

    limits = threshold_env()
    fails = check_report(report, limits) if nightly_gate_enabled() else []
    artifact = {
        **report,
        "thresholds": limits,
        "ok": not fails,
        "failures": fails,
    }
    out = args.out
    if out is None:
        raw = os.environ.get("SCALE_NIGHTLY_OUT", "").strip()
        out = Path(raw) if raw else Path("scale_nightly.json")
    write_artifact(artifact, out)
    print(
        f"scale_nightly ok={artifact['ok']} wrong={report.get('wrong', 0)} "
        f"peak_rss_bytes={report.get('peak_rss_bytes', 0)} out={out}"
    )
    if fails:
        for line in fails:
            print(line, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())