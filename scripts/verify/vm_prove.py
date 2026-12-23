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

  sudo python scripts/verify/vm_prove.py --estate-pack /srv/netie/estate10 \
      --out /var/log/netie/vm_prove

grade52 --armed needs CORTEX_BASE_URL, the armed key and sha settings it documents.
Pure parts (thresholds, parsing, the report) are unit-tested in tests/test_vm_prove_01.py;
the stack-facing parts have not been run (no clean VM yet).

``--no-model`` (VM-PROVE-NOMODEL-01) runs only what needs no model call: DMS, Cortex
and OpenVault health (``build.sha``, ``dirty``, Postgres backend), the anonymous
connect probe that must answer 401 ``connect_auth_required``, scale_smoke and the
listener scan. It writes ``vm_prove.no_model.json``, never ``vm_prove.json``, and its
``ok`` covers those boxes only: the live 52 and ESTATE-10 are reported as not run.

  sudo python scripts/verify/vm_prove.py --no-model --out /var/log/netie/vm_prove \
      --expect-sha <40-hex DMS commit>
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


_SHA40 = re.compile(r"[0-9a-f]{40}")
CONNECT_PROBE_PATH = "/v1/studio/sources/sql"
# DEPLOY.md acceptance: a documentation host (RFC 5737), so a wrong answer opens nothing real.
CONNECT_PROBE_BODY = {"kind": "postgresql", "host": "192.0.2.1", "database": "x", "user": "x"}


def check_dms_health(status: int | None, body: Any, expect_sha: str | None = None) -> list[str]:
    """DMS ``/health`` against the DEPLOY.md acceptance boxes. Empty list is a pass."""
    if status is None:
        return ["dms health: unreachable"]
    if status != 200 or not isinstance(body, Mapping):
        return [f"dms health: HTTP {status}"]
    fails: list[str] = []
    if body.get("status") != "ok":
        fails.append(f"dms health: status {body.get('status')!r}, not 'ok'")
    raw_build = body.get("build")
    build: Mapping[str, Any] = raw_build if isinstance(raw_build, Mapping) else {}
    sha = str(build.get("sha") or "")
    if not _SHA40.fullmatch(sha):
        fails.append("dms health: build.sha is not a 40-hex commit")
    elif expect_sha and sha != expect_sha.strip().lower():
        fails.append(f"dms health: build.sha {sha[:12]} is not the deployed {expect_sha[:12]}")
    if build.get("dirty") is not False:
        fails.append("dms health: build.dirty is not false")
    if body.get("backend") != "postgres":
        fails.append(f"dms health: backend {body.get('backend')!r}, not 'postgres'")
    return fails


def check_up(name: str, status: int | None) -> list[str]:
    """A dependency health route answers 200."""
    if status is None:
        return [f"{name} health: unreachable"]
    if status != 200:
        return [f"{name} health: HTTP {status}"]
    return []


def check_connect_probe(status: int | None, body: Any) -> list[str]:
    """Anonymous SQL connect must be 401 ``connect_auth_required`` (DMS_CONNECT_AUTH=1)."""
    if status is None:
        return ["connect-auth probe: DMS unreachable"]
    detail = body.get("detail") if isinstance(body, Mapping) else None
    code = detail.get("code") if isinstance(detail, Mapping) else None
    if status == 401 and code == "connect_auth_required":
        return []
    shown = f"HTTP {status} {code or ''}".rstrip()
    return [
        f"connect-auth probe: {shown}, not 401 connect_auth_required: "
        "an anonymous caller can make the server connect"
    ]


def build_no_model_report(
    *,
    checks: Mapping[str, Sequence[str]],
    scale: Mapping[int, Mapping[str, float]] | None,
    listeners: Sequence[Mapping[str, Any]] | None,
    allowed_ports: Sequence[int] = (),
    expect_sha: str | None = None,
) -> dict[str, Any]:
    """The no-model JSON. ``ok`` covers these boxes only; the model packs are not run."""
    fails: list[str] = []
    for found in checks.values():
        fails.extend(found)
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
        "mode": "no_model",
        "expected_dms_sha": expect_sha,
        "ok": not fails,
        "ok_covers": "no-model boxes only; this is not a full VM prove",
        "failures": fails,
        "checks": {name: list(found) for name, found in checks.items()},
        "live52": "not run (--no-model)",
        "estate10": "not run (--no-model)",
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


def http_json(
    url: str, *, body: Mapping[str, Any] | None = None, timeout: float = 5.0
) -> tuple[int | None, Any]:
    """(status, parsed JSON or None). Status None when nothing answered. No auth header."""
    import urllib.error
    import urllib.request

    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (loopback URLs)
            status, raw = res.status, res.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except (urllib.error.URLError, OSError, ValueError):
        return None, None
    try:
        return status, json.loads(raw.decode("utf-8") or "null")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return status, None


def run_no_model_checks(
    dms_url: str, cortex_url: str, openvault_url: str, expect_sha: str | None
) -> dict[str, list[str]]:
    """Every check here is a GET or the refused connect: no model call, no ask."""
    dms = dms_url.rstrip("/")
    status, body = http_json(f"{dms}/health")
    checks = {"dms_health": check_dms_health(status, body, expect_sha)}
    checks["cortex_health"] = check_up("cortex", http_json(f"{cortex_url.rstrip('/')}/health")[0])
    checks["openvault_health"] = check_up(
        "openvault", http_json(f"{openvault_url.rstrip('/')}/api/healthz")[0]
    )
    status, body = http_json(f"{dms}{CONNECT_PROBE_PATH}", body=CONNECT_PROBE_BODY)
    checks["connect_auth"] = check_connect_probe(status, body)
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, required=True, help="directory for vm_prove.json and captures"
    )
    parser.add_argument(
        "--estate-pack",
        type=Path,
        default=None,
        help="the ESTATE-10 pack dir (questions.yaml + oracles.yaml), outside this tree; "
        "required unless --no-model",
    )
    parser.add_argument(
        "--no-model",
        action="store_true",
        help="run only checks that make no model call (health, connect-auth 401, "
        "scale_smoke, listeners); the live 52 and ESTATE-10 are not run",
    )
    parser.add_argument("--dms-url", default="http://127.0.0.1:8090")
    parser.add_argument("--cortex-url", default="http://127.0.0.1:8010")
    parser.add_argument("--openvault-url", default="http://127.0.0.1:5000")
    parser.add_argument(
        "--expect-sha", default=None, help="the 40-hex DMS commit deployed (tenant sheet)"
    )
    parser.add_argument(
        "--allow-port",
        type=int,
        action="append",
        default=[],
        help="a TCP port allowed off loopback besides nginx (recorded in the report)",
    )
    args = parser.parse_args(argv)
    if args.no_model and not _SHA40.fullmatch((args.expect_sha or "").strip().lower()):
        # The acceptance box is "build.sha is the commit you deployed", not "any commit".
        parser.error("--no-model needs --expect-sha, the 40-hex DMS commit deployed")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.no_model:
        report = build_no_model_report(
            expect_sha=args.expect_sha.strip().lower(),
            checks=run_no_model_checks(
                args.dms_url, args.cortex_url, args.openvault_url, args.expect_sha
            ),
            scale=run_scale(SCALE_ROWS),
            listeners=scan_listeners(),
            allowed_ports=args.allow_port,
        )
        dest = args.out / "vm_prove.no_model.json"
        dest.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        verdict = "OK (no-model boxes only)" if report["ok"] else "FAILED"
        print(f"vm_prove --no-model {verdict}: {dest}")
        for line in report["failures"]:
            print(f"  - {line}", file=sys.stderr)
        return 0 if report["ok"] else 1
    if args.estate_pack is None:
        parser.error("--estate-pack is required unless --no-model")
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
