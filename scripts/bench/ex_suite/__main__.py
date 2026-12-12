"""One-command EX suite.

  python scripts/bench/ex_suite/__main__.py --dry-run
  DMS_EX_SUITE=1 python scripts/bench/ex_suite/__main__.py \\
      --dataset bird98 --questions mini_dev_sqlite.json --db-root dev_databases \\
      --spaces spaces.json --out .tmp/ex --runs 3

``--dry-run`` is offline on a two-question fixture. It does not need the flag.
Live ``dms`` and ``baseline`` arms need ``DMS_EX_SUITE=1``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from bench.bird.run import post_json  # noqa: E402
from bench.ex_suite import (  # noqa: E402
    ARMS,
    DATASETS,
    DEFAULT_RUNS,
    EXIT_CONFIG,
    EXIT_FAIL,
    EXIT_PASS,
    FLAG,
)
from bench.ex_suite.model import (  # noqa: E402
    ModelConfigError,
    load_endpoint,
    redact,
    secret_values,
)
from bench.ex_suite.suite import (  # noqa: E402
    dry_run,
    enabled,
    load_dataset,
    markdown_report,
    read_spaces,
    run_suite,
    surface,
    write_outputs,
)


def _config(message: str) -> int:
    print(redact(f"CONFIG: {message}"))
    return EXIT_CONFIG


def _need_flag() -> int | None:
    if enabled():
        return None
    print(f"CONFIG: {FLAG} is off. No ask was sent. Not a score.")
    return EXIT_CONFIG


def _print_doc(doc: dict) -> None:
    text = redact(markdown_report(doc))
    print(text, end="" if text.endswith("\n") else "\n")
    print("pass=false target=null")
    for value in secret_values():
        if value and value in text:
            raise RuntimeError("secret_printed")


def cmd_dry_run(args: argparse.Namespace) -> int:
    doc = dry_run(n_runs=args.runs)
    if args.out:
        write_outputs(Path(args.out), doc)
    _print_doc(doc)
    print("ex-suite dry-run ok")
    print("Not PASS")
    return EXIT_PASS


def cmd_run(args: argparse.Namespace) -> int:
    blocked = _need_flag()
    if blocked is not None:
        return blocked
    if args.dataset not in DATASETS:
        return _config("dataset")
    if args.runs < 1:
        return _config("runs")
    arms = tuple(args.arms) if args.arms else ARMS
    for arm in arms:
        if arm not in ARMS:
            return _config("arm")
    api_base = (args.api or os.environ.get("DMS_API_BASE") or "").strip()
    endpoint = None
    if "dms" in arms and not api_base:
        return _config("DMS_API_BASE is required for the dms arm. No default host.")
    if "baseline" in arms:
        try:
            endpoint = load_endpoint()
        except ModelConfigError as exc:
            return _config(str(exc))
    questions_path = Path(args.questions) if args.questions else None
    db_root = Path(args.db_root) if args.db_root else None
    spider_root = Path(args.root) if args.root else None
    try:
        questions, db_path, dataset = load_dataset(
            args.dataset,
            questions_path=questions_path,
            db_root=db_root,
            spider_root=spider_root,
            limit=args.limit,
        )
        spaces = read_spaces(Path(args.spaces) if args.spaces else None)
    except ValueError as exc:
        return _config(str(exc) + ". Not a score.")
    except (OSError, json.JSONDecodeError):
        return _config("source_unreadable. Not a score.")
    if "dms" in arms and (not spaces) and not args.space:
        return _config("spaces are required for the dms arm.")
    if args.space:
        for question in questions:
            db_id = str(question.get("db_id") or "")
            spaces.setdefault(db_id, args.space)
    smoke = args.limit is not None
    doc = run_suite(
        questions,
        dataset=dataset,
        db_root=db_path,
        spaces=spaces,
        arms=arms,
        n_runs=args.runs,
        post=post_json,
        api_base=api_base,
        endpoint=endpoint,
        endpoint_env=os.environ,
        smoke=smoke,
    )
    out = Path(args.out) if args.out else Path(".tmp") / "ex_suite"
    write_outputs(out, doc)
    _print_doc(doc)
    if smoke:
        print("smoke, not a dataset score")
    print(f"out={out}")
    print("Not PASS")
    assert surface() == {"prompt": None, "envelope": None, "route": None}
    return EXIT_PASS


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="BIRD 98 and Spider 2.0-Lite SQLite 135 EX suite")
    parser.add_argument("--dry-run", action="store_true", help="offline two-question fixture")
    parser.add_argument("--dataset", choices=DATASETS)
    parser.add_argument("--questions", help="BIRD Mini-Dev JSON")
    parser.add_argument("--db-root", help="BIRD sqlite root")
    parser.add_argument("--root", help="Spider 2.0-lite unpack root")
    parser.add_argument("--spaces", help="JSON map of db_id to space_id")
    parser.add_argument("--space", help="one space_id for every db")
    parser.add_argument("--api", help="DMS_API_BASE override")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--limit", type=int, help="smoke size. Not a dataset score.")
    parser.add_argument("--arms", nargs="+", choices=ARMS)
    parser.add_argument("--out", help="directory for report.json and report.md")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.dry_run:
            return cmd_dry_run(args)
        if not args.dataset:
            return _config("dataset is required unless --dry-run")
        return cmd_run(args)
    except RuntimeError as exc:
        print(f"FAIL: {exc}")
        return EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
