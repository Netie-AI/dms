"""Held-out vault command.

  python -m evals.heldout self-check
  DMS_HELDOUT_VAULT=1 python -m evals.heldout nightly --dest DIR
  python -m evals.heldout frozen --questions ... --stub FILE
  python -m evals.heldout bakeoff --shop 60 --dest DIR --stub FILE

``self-check`` does not download and does not call a model. ``nightly`` and
``frozen`` without ``--stub`` stay disarmed. ``bakeoff`` without ``--stub``
calls OpenVault (and official dsh for that arm) and names any missing secret
or dsh driver without printing a value.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _add_score_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--questions", type=Path, default=None)
    parser.add_argument("--questions-sha256", default=None)
    parser.add_argument("--reference", type=Path, default=None)
    parser.add_argument("--reference-sha256", default=None)
    parser.add_argument("--db-root", type=Path, default=None)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--stub", type=Path, default=None)
    parser.add_argument("--one-by-one", action="store_true")
    parser.add_argument("--stop-on-fail", action="store_true")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("self-check")
    nightly = sub.add_parser("nightly")
    nightly.add_argument("--dest", type=Path, required=True)
    frozen = sub.add_parser("frozen")
    _add_score_args(frozen)
    bakeoff = sub.add_parser("bakeoff")
    _add_score_args(bakeoff)
    bakeoff.add_argument("--shop", type=int, default=0)
    bakeoff.add_argument("--role", default="claude")
    bakeoff.add_argument("--max-wrong", type=int, default=5)
    bakeoff.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.cmd == "self-check":
        from evals.heldout.check import self_check

        return self_check()
    if args.cmd == "frozen":
        return _run_frozen(args)
    if args.cmd == "bakeoff":
        return _run_bakeoff(args)
    from evals.heldout.engine import nightly as run_nightly

    return run_nightly(args.dest)


def _paths(args: argparse.Namespace) -> tuple[Path, str, Path, str, Path]:
    from evals.heldout.frozen import FreezeError

    needed = (
        args.questions,
        args.questions_sha256,
        args.reference,
        args.reference_sha256,
        args.db_root,
    )
    if any(item is None for item in needed):
        raise FreezeError("hash_unpinned")
    return (
        args.questions,
        args.questions_sha256,
        args.reference,
        args.reference_sha256,
        args.db_root,
    )


def _run_frozen(args: argparse.Namespace) -> int:
    from evals.heldout.frozen import FreezeError, load_frozen, score_stub

    try:
        questions, qsha, reference, rsha, db_root = _paths(args)
        load_frozen(questions, qsha, reference, rsha, db_root)
    except FreezeError as exc:
        print(f"FAIL: {exc.code}")
        return 1
    if args.stub is None:
        print("live eval disarmed (founder cost freeze)")
        return 0
    try:
        return score_stub(
            questions,
            qsha,
            reference,
            rsha,
            db_root,
            args.stub,
            args.dest,
            stop_on_fail=args.stop_on_fail,
            one_by_one=args.one_by_one,
        )
    except FreezeError as exc:
        print(f"FAIL: {exc.code}")
        return 1


def _run_bakeoff(args: argparse.Namespace) -> int:
    from evals.heldout.bakeoff import score_live_bakeoff, score_stub_bakeoff
    from evals.heldout.engine import post_json
    from evals.heldout.frozen import FreezeError, file_sha256, load_frozen

    try:
        if int(args.shop or 0) > 0:
            from evals.heldout.bakeoff import build_shop

            pack = args.dest / "pack"
            pack.mkdir(parents=True, exist_ok=True)
            paths = build_shop(pack, int(args.shop))
            questions = paths["questions"]
            reference = paths["reference"]
            db_root = paths["db_root"]
            qsha = file_sha256(questions)
            rsha = file_sha256(reference)
            load_frozen(questions, qsha, reference, rsha, db_root)
        else:
            questions, qsha, reference, rsha, db_root = _paths(args)
            load_frozen(questions, qsha, reference, rsha, db_root)
    except FreezeError as exc:
        print(f"FAIL: {exc.code}")
        return 1
    try:
        if args.stub is not None:
            return score_stub_bakeoff(
                questions,
                qsha,
                reference,
                rsha,
                db_root,
                args.stub,
                args.dest,
                stop_on_fail=args.stop_on_fail,
                role=args.role,
                max_wrong=args.max_wrong,
                repeats=args.repeats,
            )
        return score_live_bakeoff(
            questions,
            qsha,
            reference,
            rsha,
            db_root,
            args.dest,
            os.environ,
            post_json,
            stop_on_fail=args.stop_on_fail,
            role=args.role,
            max_wrong=args.max_wrong,
            repeats=args.repeats,
        )
    except FreezeError as exc:
        print(f"FAIL: {exc.code}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
