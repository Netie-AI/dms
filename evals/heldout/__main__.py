"""Held-out vault command.

  python -m evals.heldout self-check
  DMS_HELDOUT_VAULT=1 python -m evals.heldout nightly --dest DIR

``self-check`` does not download and does not call a model. ``nightly`` refuses
unless the flag is the exact string 1, and names any missing secret without
printing its value.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("self-check")
    nightly = sub.add_parser("nightly")
    nightly.add_argument("--dest", type=Path, required=True)
    frozen = sub.add_parser("frozen")
    frozen.add_argument("--questions", type=Path, required=True)
    frozen.add_argument("--questions-sha256", required=True)
    frozen.add_argument("--reference", type=Path, required=True)
    frozen.add_argument("--reference-sha256", required=True)
    frozen.add_argument("--db-root", type=Path, required=True)
    frozen.add_argument("--dest", type=Path, required=True)
    frozen.add_argument("--stub", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.cmd == "self-check":
        from evals.heldout.check import self_check

        return self_check()
    if args.cmd == "frozen":
        from evals.heldout.frozen import FreezeError, load_frozen, score_stub

        try:
            load_frozen(
                args.questions,
                args.questions_sha256,
                args.reference,
                args.reference_sha256,
                args.db_root,
            )
        except FreezeError as exc:
            print(f"FAIL: {exc.code}")
            return 1
        if args.stub is None:
            print("live eval disarmed (founder cost freeze)")
            return 0
        try:
            return score_stub(
                args.questions,
                args.questions_sha256,
                args.reference,
                args.reference_sha256,
                args.db_root,
                args.stub,
                args.dest,
            )
        except FreezeError as exc:
            print(f"FAIL: {exc.code}")
            return 1
    from evals.heldout.engine import nightly as run_nightly

    return run_nightly(args.dest)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
