"""Fail when DMS and Cortex are not configured on one named serving file (F-TBD-123 part a).

Cortex executes every answer's SQL on the file its own process reads as
``DMS_WAREHOUSE_DB`` (``/etc/netie/cortex.env``). DMS rechecks certified answers on
the file it is told Cortex uses, ``CORTEX_WAREHOUSE_DB`` (``/etc/netie/dms.env``).
Today the doors read it as follows:

- the demo-pack door: ``warehouse_identity.executed_lake``; an unnamed file is a
  named abstain (``engine_lake_not_named``);
- the contract and VQ doors: the same, after F-TBD-121 (#905, and 121b);
- the generative door: ``ask_lake_default()``, which is that file only when
  ``DMS_ASK_ENGINE_LAKE=1``, and the DMS seed otherwise, until F-TBD-123 part b.

So the start is refused, with a named reason, unless all of these hold:

- ``engine_lake_not_named``: ``CORTEX_WAREHOUSE_DB`` is set (the scorer alias
  ``DMS_ORACLE_WAREHOUSE`` names nothing);
- ``engine_lake_missing``: it is an existing file;
- ``engine_lake_flag_off``: ``DMS_ASK_ENGINE_LAKE`` is exactly ``1``;
- ``cortex_lake_not_named``: ``cortex.env`` sets ``DMS_WAREHOUSE_DB`` (without it
  Cortex uses a default DMS cannot see);
- ``engine_lake_mismatch``: the two absolute paths are the same file.

This is the deploy's claim checked at start. It is not Cortex reporting its own
file; that is F-TBD-123 part c (parked).

  python scripts/ops/preflight_engine_lake.py                      # dms side from the environment
  python scripts/ops/preflight_engine_lake.py --env-file /etc/netie/dms.env
  python scripts/ops/preflight_engine_lake.py --cortex-env /path/to/cortex.env

Standard library only, so it runs before any venv. Exit 0 ok, 1 refused.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Mapping
from pathlib import Path

KEY = "CORTEX_WAREHOUSE_DB"
FLAG = "DMS_ASK_ENGINE_LAKE"
CORTEX_KEY = "DMS_WAREHOUSE_DB"
CORTEX_ENV = Path("/etc/netie/cortex.env")

_HINT = {
    "engine_lake_not_named": f"set {KEY} in dms.env to the serving file",
    "engine_lake_missing": f"{KEY} must name an existing file",
    "engine_lake_flag_off": f"set {FLAG}=1 in dms.env",
    "cortex_lake_not_named": f"set {CORTEX_KEY} in cortex.env to the same serving file",
    "engine_lake_mismatch": f"{KEY} (dms.env) and {CORTEX_KEY} (cortex.env) must be one file",
}


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve() or os.path.samefile(a, b)
    except OSError:
        return False


def check(dms: Mapping[str, str], cortex: Mapping[str, str] | None) -> str | None:
    """None when DMS and Cortex name one existing serving file, else the refusal code.

    ``cortex`` None means the Cortex env file could not be read.
    """
    text = str(dms.get(KEY) or "").strip()
    if not text:
        return "engine_lake_not_named"
    named = Path(text)
    if not named.is_file():
        return "engine_lake_missing"
    if str(dms.get(FLAG) or "").strip() != "1":
        return "engine_lake_flag_off"
    other = str((cortex or {}).get(CORTEX_KEY) or "").strip()
    if not other:
        return "cortex_lake_not_named"
    if not _same_file(named, Path(other)):
        return "engine_lake_mismatch"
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
    parser.add_argument("--env-file", type=Path, help="read the DMS side from this file")
    parser.add_argument(
        "--cortex-env", type=Path, default=CORTEX_ENV, help=f"Cortex env file ({CORTEX_ENV})"
    )
    args = parser.parse_args(argv)
    if args.env_file is not None:
        if not args.env_file.is_file():
            print(f"preflight_engine_lake: {args.env_file} not found", file=sys.stderr)
            return 1
        dms: Mapping[str, str] = read_env_file(args.env_file)
    else:
        dms = os.environ
    cortex: dict[str, str] | None
    try:
        cortex = read_env_file(args.cortex_env)
    except OSError:
        cortex = None
    code = check(dms, cortex)
    if code:
        print(f"preflight_engine_lake: {code}: {_HINT[code]}", file=sys.stderr)
        return 1
    print("preflight_engine_lake: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
