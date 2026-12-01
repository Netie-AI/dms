"""VM-PROVE-01: one driver that proves a running stack. Writes one JSON.

Run it ON the host, against the running stack, as root (the port check needs process
names). It does three measurements and one scan:

  1. grade52 --armed --gate on the live 52          (WRONG, correct, p50, p95, cost)
  2. grade52 --armed --gate --pack DIR on ESTATE-10 (the pack lives outside this tree)
  3. scale_smoke at 1,000,000 rows                   (p50 and p95 at 1, 5 and 20 callers)
  4. a listener scan: only nginx may listen off loopback

It fails (exit 1) when WRONG > 0, when any scale_smoke p95 is over 2x the recorded
47/112/379 ms, or when anything but nginx listens off 127.0.0.1. A measurement that
could not run is a failure, never a pass. Cost that is not stamped is reported as
``cost_unknown``, never as 0.

  sudo python scripts/verify/vm_prove.py \n      --estate-pack /srv/netie/estate10 --out /var/log/netie/vm_prove

grade52 --armed needs CORTEX_BASE_URL, the armed key and sha settings it documents.
Pure parts (thresholds, parsing, the report) are unit-tested in tests/test_vm_prove_01.py;
the stack-facing parts have not been run (no clean VM yet).
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
VERIFY = Path(__file__).resolve().parent

# Recorded p95 in ms at 1, 5 and 20 concurrent callers (Netie#66 provisional row).
BASELINE_P95_MS: dict[int, float] = {1: 47.0, 5: 112.0, 20: 379.0}
SCALE_FACTOR = 2.0
SCALE_ROWS = 1_000_000
ALLOWED_PROCESS = "nginx"
SCHEMA = "vm_prove/1"

_SCALE_LINE = re.compile(
    r"rows=(\d+) concurrency=(\d+) samples=(\d+) p50_ms=([0-9.]+) p95_ms=([0-9.]+)"
)


def percentile(samples: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile, ``p`` in (0, 1]. None for no samples."""
    ordered = sorted(samples)
    if not ordered:
        return None
    rank = min(len(ordered), max(1, math.ceil(p * len(ordered))))
    return ordered[rank - 1]


def parse_scale_output(text: str) -> dict[int, dict[str, float]]:
    """scale_smoke stdout to ``{concurrency: {rows, samples, p50_ms, p95_ms}}``."""
    out: dict[int, dict[str, float]] = {}
    for m in _SCALE_LINE.finditer(text):
        rows, conc, samples, p50, p95 = m.groups()
        out[int(conc)] = {
            "rows": float(rows),
            "samples": float(samples),
            "p50_ms": float(p50),
            "p95_ms": float(p95),
        }
    return out


def check_scale(
    measured: Mapping[int, Mapping[str, float]],
    baseline: Mapping[int, float] = BASELINE_P95_MS,
    factor: float = SCALE_FACTOR,
) -> list[str]:
    """One failure line per level that is missing or whose p95 is over factor x baseline."""
    fails: list[str] = []
    for conc, base in sorted(baseline.items()):
        row = measured.get(conc)
        if row is None:
            fails.append(f"scale_smoke: no result at {conc} concurrent")
            continue
        limit = base * factor
        if row["p95_ms"] > limit:
            fails.append(
                f"scale_smoke: p95 {row['p95_ms']:.1f} ms at {conc} concurrent "
                f"is over {limit:.0f} ms ({factor:g}x {base:g})"
            )
    return fails


def summarise_capture(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """p50, p95 and cost over a grade52 armed capture's ``{id, env, timings}`` lines.

    A question whose envelope stamps no ``cost_usd`` counts in ``cost_unknown``; the
    total is then a floor, and the report says so. It is never read as 0.
    """
    times: list[float] = []
    cost = 0.0
    stamped = unknown = 0
    for rec in records:
        total = ((rec.get("timings") or {}).get("spans_ms") or {}).get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            times.append(float(total))
        value = (rec.get("env") or {}).get("cost_usd")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            cost += float(value)
            stamped += 1
        else:
            unknown += 1
    return {
        "asks": stamped + unknown,
        "timed": len(times),
        "p50_ms": percentile(times, 0.50),
        "p95_ms": percentile(times, 0.95),
        "cost_usd": round(cost, 6),
        "cost_stamped": stamped,
        "cost_unknown": unknown,
    }


def read_capture(path: Path) -> list[dict[str, Any]]:
    """Records of a grade52 capture: JSONL, one header line, then one record per ask."""
    rows: list[dict[str, Any]] = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if i == 0 or not line.strip():
            continue
        rows.append(json.loads(line))
    return rows


def _is_loopback(host: str) -> bool:
    h = host.strip("[]")
    h = h.split("%", 1)[0]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


_SS_PROC = re.compile(r'\("([^"]+)"')


def parse_ss(text: str) -> list[dict[str, Any]]:
    """Parse ``ss -H -ltnp`` (TCP, listening, numeric, with processes)."""
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        local = parts[3]
        host, _, port = local.rpartition(":")
        m = _SS_PROC.search(line)
        out.append(
            {
                "host": host or "*",
                "port": int(port) if port.isdigit() else None,
                "process": m.group(1) if m else None,
            }
        )
    return out


def check_listeners(
    listeners: Iterable[Mapping[str, Any]],
    allowed_ports: Iterable[int] = (),
) -> list[str]:
    """Failures: a TCP listener off loopback whose process is not nginx.

    An unknown process (not root, or hidden) off loopback fails: the scan cannot say
    it is nginx. ``allowed_ports`` is for a port the operator names on the command
    line (admin ssh, say); it is recorded in the report.
    """
    allow = set(allowed_ports)
    fails: list[str] = []
    for item in listeners:
        host = str(item.get("host", ""))
        if _is_loopback(host):
            continue
        if item.get("port") in allow:
            continue
        if item.get("process") == ALLOWED_PROCESS:
            continue
        fails.append(
            f"listener {host}:{item.get('port')} process={item.get('process') or 'unknown'} "
            f"is off loopback and is not {ALLOWED_PROCESS}"
        )
    return fails


def build_report(
    *,
    live52: Mapping[str, Any] | None,
    estate10: Mapping[str, Any] | None,
    scale: Mapping[int, Mapping[str, float]] | None,
    listeners: Sequence[Mapping[str, Any]] | None,
    allowed_ports: Sequence[int] = (),
    errors: Sequence[str] = (),
) -> dict[str, Any]:
    """The one JSON. Top-level wrong, correct, p50, p95 and cost are the two packs together."""
    fails: list[str] = list(errors)
    packs = {"live52": live52, "estate10": estate10}
    wrong = correct = 0
    times_p50: list[float] = []
    times_p95: list[float] = []
    cost = 0.0
    unknown = 0
    for name, pack in packs.items():
        if pack is None:
            fails.append(f"{name}: not measured")
            continue
        wrong += int(pack["wrong"])
        correct += int(pack["correct"])
        if int(pack["wrong"]) > 0:
            fails.append(f"{name}: WRONG {pack['wrong']} (must be 0)")
        lat = pack.get("latency") or {}
        if lat.get("p50_ms") is None:
            fails.append(f"{name}: no timing in the capture, so no p50 (not a pass)")
        if lat.get("p50_ms") is not None:
            times_p50.append(float(lat["p50_ms"]))
        if lat.get("p95_ms") is not None:
            times_p95.append(float(lat["p95_ms"]))
        cost += float(lat.get("cost_usd") or 0.0)
        unknown += int(lat.get("cost_unknown") or 0)
    if scale is None:
        fails.append("scale_smoke: not measured")
    else:
        fails.extend(check_scale(scale))
    if listeners is None:
        fails.append("port check: not measured")
    else:
        fails.extend(check_listeners(listeners, allowed_ports))
    return {
        "schema": SCHEMA,
        "ok": not fails,
        "failures": fails,
        "wrong": wrong,
        "correct": correct,
        # Worst pack, not a blend: a median of two medians would hide a slow pack.
        "p50_ms": max(times_p50) if times_p50 else None,
        "p95_ms": max(times_p95) if times_p95 else None,
        "cost_usd": round(cost, 6),
        "cost_unknown_asks": unknown,
        "live52": dict(live52) if live52 else None,
        "estate10": dict(estate10) if estate10 else None,
        "scale_smoke": {
            "rows": SCALE_ROWS,
            "baseline_p95_ms": {str(k): v for k, v in BASELINE_P95_MS.items()},
            "factor": SCALE_FACTOR,
            "measured": {str(k): dict(v) for k, v in (scale or {}).items()},
        },
        "ports": {
            "allowed_extra_ports": list(allowed_ports),
            "listeners": [dict(x) for x in (listeners or [])],
        },
    }


# ---- stack-facing parts (not run until a stack exists) -----------------------------


def run_grade(name: str, out: Path, pack: Path | None) -> dict[str, Any] | None:
    """grade52 --armed --gate into ``out/name``; summary of its report and capture."""
    work = out / name
    work.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(VERIFY / "grade52.py"), "--armed", "--gate"]
    if pack is not None:
        cmd += ["--pack", str(pack)]
    env = dict(os.environ, RUNNER_TEMP=str(work))
    subprocess.run(cmd, env=env, check=False)  # exit code is read from the report, not here
    report_path = work / "grade52" / "grade52.json"
    capture_path = work / "grade52" / "grade52.armed.jsonl"
    if not report_path.is_file() or not capture_path.is_file():
        return None
    rep = json.loads(report_path.read_text(encoding="utf-8"))
    return {
        "wrong": int(rep["wrong"]),
        "correct": int(rep["correct"]),
        "n": rep.get("n"),
        "dms_sha": rep.get("dms_sha"),
        "cortex_sha": rep.get("cortex_sha"),
        "report": str(report_path),
        "capture": str(capture_path),
        "latency": summarise_capture(read_capture(capture_path)),
    }


def run_scale(rows: int) -> dict[int, dict[str, float]] | None:
    proc = subprocess.run(
        [sys.executable, str(VERIFY / "scale_smoke.py"), "--rows", str(rows)],
        capture_output=True,
        text=True,
        check=False,
    )
    sys.stderr.write(proc.stderr)
    return parse_scale_output(proc.stdout) or None


def scan_listeners() -> list[dict[str, Any]] | None:
    try:
        proc = subprocess.run(["ss", "-H", "-ltnp"], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return parse_ss(proc.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, required=True, help="directory for vm_prove.json and captures"
    )
    parser.add_argument(
        "--estate-pack",
        type=Path,
        required=True,
        help="the ESTATE-10 pack dir (questions.yaml + oracles.yaml), outside this tree",
    )
    parser.add_argument(
        "--allow-port",
        type=int,
        action="append",
        default=[],
        help="a TCP port allowed off loopback besides nginx (recorded in the report)",
    )
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    if not args.estate_pack.is_dir():
        errors.append(f"estate10: pack dir {args.estate_pack} not found")
    live = run_grade("live52", args.out, None)
    estate = run_grade("estate10", args.out, args.estate_pack) if not errors else None
    scale = run_scale(SCALE_ROWS)
    listeners = scan_listeners()
    report = build_report(
        live52=live,
        estate10=estate,
        scale=scale,
        listeners=listeners,
        allowed_ports=args.allow_port,
        errors=errors,
    )
    dest = args.out / "vm_prove.json"
    dest.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"vm_prove {'OK' if report['ok'] else 'FAILED'}: {dest}")
    for line in report["failures"]:
        print(f"  - {line}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
