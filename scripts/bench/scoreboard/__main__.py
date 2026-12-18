"""Cold-start scoreboard CLI.

python scripts/bench/scoreboard/__main__.py offline --out scoreboard-out
DMS_COLD_SCOREBOARD=1 python scripts/bench/scoreboard/__main__.py live --out scoreboard-out
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from eval_isolation import scoped_arm  # noqa: E402

from bench.scoreboard import FLAG, OFFLINE_LABEL, enabled, surface  # noqa: E402
from bench.scoreboard.adapters import DEFAULT_FIXTURE, datasets_from_paths  # noqa: E402
from bench.scoreboard.report import (  # noqa: E402
    build_scoreboard,
    dms_version,
    load_baseline,
    render_md,
    write_outputs,
)
from bench.scoreboard.run import (  # noqa: E402
    grade_live_dms,
    grade_live_plain,
    grade_offline,
    live_reachable,
    post_json,
)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2
DEFAULT_BASELINE = ROOT / "tests" / "fixtures" / "cold_scoreboard" / "baseline.json"


def _ov_headers() -> dict[str, str]:
    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY"):
        raw = os.environ.get(name, "").strip()
        if raw.startswith("ov_"):
            return {"Authorization": "Bearer " + raw}
    return {}


def cmd_offline(args: argparse.Namespace) -> int:
    work = Path(args.work) if args.work else Path(args.out) / "_dbs"
    packs, _absent = datasets_from_paths(synthetic=Path(args.fixture), work=work)
    questions = [item for pack in packs for item in pack["questions"]]
    records, expected = grade_offline(
        questions, ts_eval_root=Path(args.test_suite_eval) if args.test_suite_eval else None
    )
    label = packs[0]["label"] if packs else OFFLINE_LABEL
    baseline = load_baseline(Path(args.baseline) if args.baseline else None)
    board = build_scoreboard(
        mode="offline",
        label=label,
        records=records,
        expected=expected,
        baseline=baseline,
        tolerance=float(args.tolerance),
        pin=str(args.pin or dms_version()),
        reason="",
    )
    write_outputs(Path(args.out), board)
    print(render_md(board), end="")
    return EXIT_OK if board["status"] == "COMPLETE" and not board["regressed"] else EXIT_FAIL


def cmd_live(args: argparse.Namespace) -> int:
    out = Path(args.out)
    pin = str(args.pin or dms_version())
    baseline = load_baseline(Path(args.baseline) if args.baseline else None)
    tolerance = float(args.tolerance)
    ts_root = Path(args.test_suite_eval) if args.test_suite_eval else None
    if not enabled():
        board = build_scoreboard(
            mode="live",
            label="not run",
            records=[],
            expected=0,
            baseline=baseline,
            tolerance=tolerance,
            pin=pin,
            not_run=[{"arm": "dms", "reason": f"{FLAG} is off"}],
            reason=f"{FLAG} is off. No ask was sent. Not a score.",
        )
        write_outputs(out, board)
        print(render_md(board), end="")
        return EXIT_CONFIG
    api_base = (args.dms_api or os.environ.get("DMS_API_BASE", "")).strip()
    ov_url = (args.openvault_url or os.environ.get("OPENVAULT_URL", "")).strip()
    ok, why = live_reachable(api_base, ov_url)
    if not ok:
        board = build_scoreboard(
            mode="live",
            label="not run",
            records=[],
            expected=0,
            baseline=baseline,
            tolerance=tolerance,
            pin=pin,
            not_run=[{"arm": "live", "reason": why}],
            reason=why,
        )
        write_outputs(out, board)
        print(render_md(board), end="")
        return EXIT_CONFIG

    work = Path(args.work) if args.work else out / "_dbs"
    bird = Path(args.bird) if args.bird else None
    spider = Path(args.spider) if args.spider else None
    synthetic = Path(args.fixture) if args.include_synthetic else None
    packs, absent = datasets_from_paths(synthetic=synthetic, work=work, bird=bird, spider=spider)
    not_run = list(absent)
    if not packs and not not_run:
        not_run.append({"dataset": "live", "reason": "no corpus path supplied"})
    questions = [item for pack in packs for item in pack["questions"]]
    records: list[dict] = []
    space_id = str(args.space_id or "")
    headers = _ov_headers()
    if api_base:
        if not space_id:
            not_run.append({"arm": "dms", "reason": "space_id missing"})
        else:
            for question in questions:
                records.append(
                    grade_live_dms(
                        question,
                        post=post_json,
                        api_base=api_base,
                        space_id=space_id,
                        ts_eval_root=ts_root,
                    )
                )
    else:
        not_run.append({"arm": "dms", "reason": "DMS_API_BASE empty"})
    if ov_url and headers:
        for question in questions:
            records.append(
                grade_live_plain(
                    question,
                    post=post_json,
                    ov_url=ov_url,
                    ov_headers=headers,
                    ts_eval_root=ts_root,
                )
            )
    elif ov_url:
        not_run.append({"arm": "plain", "reason": "OpenVault key missing"})
    else:
        not_run.append({"arm": "plain", "reason": "OPENVAULT_URL empty"})

    reason = ""
    if not records:
        reason = not_run[0]["reason"] if not_run else "not run"
    arms = int(bool(api_base and space_id)) + int(bool(ov_url and headers))
    board = build_scoreboard(
        mode="live",
        label="live",
        records=records,
        expected=len(questions) * arms if arms else None,
        baseline=baseline,
        tolerance=tolerance,
        pin=pin,
        not_run=not_run,
        reason=reason,
    )
    write_outputs(out, board)
    print(render_md(board), end="")
    if board["status"] == "not_run":
        return EXIT_CONFIG
    return EXIT_OK if board["status"] == "COMPLETE" and not board["regressed"] else EXIT_FAIL


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    offline = sub.add_parser("offline", help="recorded synthetic stub, no model")
    offline.add_argument("--out", type=Path, required=True)
    offline.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    offline.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    offline.add_argument("--tolerance", type=float, default=0.0)
    offline.add_argument("--pin", default="")
    offline.add_argument("--work", type=Path, default=None)
    offline.add_argument("--test-suite-eval", default="")
    live = sub.add_parser("live", help="POST /v1/chat/ask plus a plain one-shot arm")
    live.add_argument("--out", type=Path, required=True)
    live.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    live.add_argument("--include-synthetic", action="store_true")
    live.add_argument("--bird", default="")
    live.add_argument("--spider", default="")
    live.add_argument("--dms-api", default="")
    live.add_argument("--openvault-url", default="")
    live.add_argument("--space-id", default="")
    live.add_argument("--baseline", type=Path, default=None)
    live.add_argument("--tolerance", type=float, default=0.0)
    live.add_argument("--pin", default="")
    live.add_argument("--work", type=Path, default=None)
    live.add_argument("--test-suite-eval", default="")
    args = parser.parse_args(argv)
    _ = surface()
    try:
        if args.cmd == "offline":
            return cmd_offline(args)
        with scoped_arm():
            return cmd_live(args)
    except Exception as exc:
        print(f"FAIL: {exc}")
        return EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
