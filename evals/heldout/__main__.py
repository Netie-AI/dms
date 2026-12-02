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
    args = parser.parse_args(argv)
    if args.cmd == "self-check":
        from evals.heldout.check import self_check

        return self_check()
    from evals.heldout.engine import nightly as run_nightly

    return run_nightly(args.dest)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
