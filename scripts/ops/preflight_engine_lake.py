"""Fail when DMS and Cortex are not configured on one named serving file (F-TBD-123 part a).

Cortex executes every answer's SQL on the file its own process reads as
``DMS_WAREHOUSE_DB`` (``/etc/netie/cortex.env``, sourced by ``start-cortex.sh``). DMS
rechecks certified answers on the file it is told Cortex uses, ``CORTEX_WAREHOUSE_DB``
(``/etc/netie/dms.env``). At this tree the doors read it as follows:

- the demo-pack door: ``warehouse_identity.executed_lake`` (F-TBD-118); an unnamed
  file is a named abstain;
- the contract door: not yet; it moves to ``executed_lake`` when #905 (F-TBD-121a)
  merges, and the VQ door with 121b;
- the generative door: ``ask_lake_default()``, which is that file only when
  ``DMS_ASK_ENGINE_LAKE=1``, and the DMS seed otherwise, until F-TBD-123 part b.

So the start is refused, with a named reason, unless all of these hold:

- ``engine_lake_not_named``: ``CORTEX_WAREHOUSE_DB`` is set (the scorer alias
  ``DMS_ORACLE_WAREHOUSE`` names nothing);
- ``engine_lake_relative``: it is an absolute path, and so is Cortex's value. The two
  services start in different directories, so ``data/x.duckdb`` on both sides is two
  files;
- ``engine_lake_missing``: it is an existing file;
- ``engine_lake_flag_off``: ``DMS_ASK_ENGINE_LAKE`` is exactly ``1``;
- ``cortex_env_unreadable``: ``cortex.env`` exists and bash can source it;
- ``cortex_lake_not_named``: it sets ``DMS_WAREHOUSE_DB`` (without it Cortex uses a
  default DMS cannot see);
- ``cortex_lake_malformed``: that value has no carriage return or surrounding
  whitespace, and is valid UTF-8;
- ``engine_lake_mismatch``: both values resolve (``os.path.realpath``) to one path.

``cortex.env`` is not parsed here. It is sourced the way ``start-cortex.sh`` sources it
(``set -a; . cortex.env``) by a bash with an empty environment, so ``export``,
repeated keys, quoting and ``$`` expansion read exactly as Cortex reads them. With
``--env-file`` the DMS side is read the same way.

This is the deploy's claim checked at start. It is not Cortex reporting its own
file; that is F-TBD-123 part c (parked).

  python scripts/ops/preflight_engine_lake.py                      # dms side from the environment
  python scripts/ops/preflight_engine_lake.py --env-file /etc/netie/dms.env
  python scripts/ops/preflight_engine_lake.py --cortex-env /path/to/cortex.env

Standard library and bash only, so it runs before any venv. Exit 0 ok, 1 refused.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

KEY = "CORTEX_WAREHOUSE_DB"
FLAG = "DMS_ASK_ENGINE_LAKE"
CORTEX_KEY = "DMS_WAREHOUSE_DB"
CORTEX_ENV = Path("/etc/netie/cortex.env")

_HINT = {
    "engine_lake_not_named": f"set {KEY} in dms.env to the serving file",
    "engine_lake_relative": f"{KEY} (dms.env) and {CORTEX_KEY} (cortex.env) must be absolute",
    "engine_lake_missing": f"{KEY} must name an existing file",
    "engine_lake_flag_off": f"set {FLAG}=1 in dms.env",
    "cortex_env_unreadable": "cortex.env is missing, unreadable, or bash cannot source it",
    "cortex_lake_not_named": f"set {CORTEX_KEY} in cortex.env to the same serving file",
    "cortex_lake_malformed": f"{CORTEX_KEY} in cortex.env has a CR, stray whitespace or non-UTF-8",
    "engine_lake_mismatch": f"{KEY} (dms.env) and {CORTEX_KEY} (cortex.env) must be one file",
}


class EnvUnreadable(Exception):
    """The env file could not be read or sourced."""


def source_env(path: Path, keys: tuple[str, ...]) -> dict[str, bytes]:
    """The values bash gives ``keys`` after ``set -a; . path``, from an empty environment.

    Values are bytes as bash holds them; a key the file does not set is absent.
    """
    bash = shutil.which("bash")
    if bash is None or not path.is_file() or not os.access(path, os.R_OK):
        raise EnvUnreadable(str(path))
    script = 'set -a; . "$1" >/dev/null 2>&1 || exit 3; shift; for k; do '
    script += 'if [ "${!k+x}" = x ]; then printf "%s=%s\\0" "$k" "${!k}"; fi; done'
    try:
        got = subprocess.run(
            [bash, "--noprofile", "--norc", "-c", script, "preflight", str(path), *keys],
            env={},
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EnvUnreadable(str(path)) from exc
    if got.returncode != 0:
        raise EnvUnreadable(str(path))
    out: dict[str, bytes] = {}
    for item in got.stdout.split(b"\0"):
        if item:
            key, _, value = item.partition(b"=")
            out[key.decode("ascii")] = value
    return out


def _cortex_value(raw: bytes | None) -> tuple[str | None, str | None]:
    """(value, refusal code) for Cortex's DMS_WAREHOUSE_DB as bash sourced it."""
    if raw is None or raw == b"":
        return None, "cortex_lake_not_named"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "cortex_lake_malformed"
    if "\r" in text or text != text.strip():
        return None, "cortex_lake_malformed"
    return text, None


def check(dms: Mapping[str, str], cortex: Mapping[str, bytes] | None) -> str | None:
    """None when DMS and Cortex name one existing serving file, else the refusal code.

    ``cortex`` None means the Cortex env file could not be read or sourced.
    """
    text = str(dms.get(KEY) or "")
    if not text.strip():
        return "engine_lake_not_named"
    if not os.path.isabs(text):
        return "engine_lake_relative"
    if not Path(text).is_file():
        return "engine_lake_missing"
    if str(dms.get(FLAG) or "") != "1":
        return "engine_lake_flag_off"
    if cortex is None:
        return "cortex_env_unreadable"
    other, code = _cortex_value(cortex.get(CORTEX_KEY))
    if code or other is None:
        return code or "cortex_lake_not_named"
    if not os.path.isabs(other):
        return "engine_lake_relative"
    if os.path.realpath(other) != os.path.realpath(text):
        return "engine_lake_mismatch"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, help="source the DMS side from this file")
    parser.add_argument(
        "--cortex-env", type=Path, default=CORTEX_ENV, help=f"Cortex env file ({CORTEX_ENV})"
    )
    args = parser.parse_args(argv)
    dms: Mapping[str, str]
    if args.env_file is not None:
        try:
            raw = source_env(args.env_file, (KEY, FLAG))
        except EnvUnreadable:
            print(f"preflight_engine_lake: {args.env_file} not readable", file=sys.stderr)
            return 1
        dms = {k: v.decode("utf-8", "replace") for k, v in raw.items()}
    else:
        dms = os.environ
    cortex: dict[str, bytes] | None
    try:
        cortex = source_env(args.cortex_env, (CORTEX_KEY,))
    except EnvUnreadable:
        cortex = None
    code = check(dms, cortex)
    if code:
        print(f"preflight_engine_lake: {code}: {_HINT[code]}", file=sys.stderr)
        return 1
    print("preflight_engine_lake: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
