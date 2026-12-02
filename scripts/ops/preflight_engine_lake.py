"""Fail when DMS cannot name the serving file Cortex executes on (F-TBD-123 part a).

Every certified door rechecks its SQL on the file Cortex runs it on
(``warehouse_identity.executed_lake``). On a host where DMS has no file of its own,
that file is ``CORTEX_WAREHOUSE_DB``. Unset, the doors abstain by name
(``engine_lake_not_named``) on every certified answer. A path that does not exist is
the same as unset. This script refuses the start instead, so the install fails at the
shell and not at the first question.

The deploy names one serving file twice: ``cortex.env`` sets
``DMS_WAREHOUSE_DB=<file>`` (Cortex reads that name) and ``dms.env`` sets
``CORTEX_WAREHOUSE_DB=<same file>`` and ``DMS_ASK_ENGINE_LAKE=1``. That the two
are equal is an operator check in docs/DEPLOY.md until Cortex reports its own file
(F-TBD-123 part c). ``DMS_ORACLE_WAREHOUSE`` is a scorer alias and names nothing here.

  python scripts/ops/preflight_engine_lake.py                      # reads the environment
  python scripts/ops/preflight_engine_lake.py --env-file /etc/netie/dms.env

Standard library only, so it runs before any venv. Exit 0 ok, 1 refused.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

KEY = "CORTEX_WAREHOUSE_DB"


def check(raw: object) -> str | None:
    """None when ``raw`` names an existing file, else the refusal code."""
    text = str(raw or "").strip()
    if not text:
        return "engine_lake_not_named"
    if not Path(text).is_file():
        return "engine_lake_missing"
    return None


def read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.split(" #", 1)[0].strip().strip("'\"")
        out[key.strip()] = value
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, help=f"read {KEY} from this file")
    args = parser.parse_args(argv)
    if args.env_file is not None:
        if not args.env_file.is_file():
            print(f"preflight_engine_lake: {args.env_file} not found", file=sys.stderr)
            return 1
        raw = read_env_file(args.env_file).get(KEY)
    else:
        raw = os.environ.get(KEY)
    code = check(raw)
    if code:
        print(
            f"preflight_engine_lake: {code}: set {KEY} to the serving file Cortex runs on "
            "(the DMS_WAREHOUSE_DB in /etc/netie/cortex.env)",
            file=sys.stderr,
        )
        return 1
    print("preflight_engine_lake: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
