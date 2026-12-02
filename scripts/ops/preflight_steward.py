"""Fail when DMS_ACTOR_USER_ID is still the shipped default, unset, or not a UUID.

Insight confirm, replay and revoke refuse the default as ``steward_identity_unset``
and a non-UUID as ``steward_identity_invalid`` (apps/api/dms_api/routes/insight_proof.py).
This script runs the same test before the service starts, so the install fails at the
shell instead of at the first steward click. It does not change the route.

  python scripts/ops/preflight_steward.py                      # reads the environment
  python scripts/ops/preflight_steward.py --env-file /etc/netie/dms.env
  python scripts/ops/preflight_steward.py --generate           # prints a fresh UUID

Standard library only, so it runs before any venv. Exit 0 ok, 1 refused.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from pathlib import Path

# Same value as insight_proof.DEFAULT_ACTOR; tests/test_vm_prove_01.py pins them equal.
SHIPPED_DEFAULT = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
KEY = "DMS_ACTOR_USER_ID"


def check(actor: object) -> str | None:
    """None when ``actor`` can name a steward, else the refusal code."""
    text = str(actor or "").strip()
    if not text:
        return "steward_identity_unset"
    try:
        parsed = uuid.UUID(text)
    except ValueError:
        return "steward_identity_invalid"
    if parsed == uuid.UUID(SHIPPED_DEFAULT):
        return "steward_identity_unset"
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
    parser.add_argument("--env-file", type=Path, help="read DMS_ACTOR_USER_ID from this file")
    parser.add_argument("--generate", action="store_true", help="print a new UUID and exit")
    args = parser.parse_args(argv)
    if args.generate:
        print(uuid.uuid4())
        return 0
    if args.env_file is not None:
        if not args.env_file.is_file():
            print(f"preflight_steward: {args.env_file} not found", file=sys.stderr)
            return 1
        actor = read_env_file(args.env_file).get(KEY)
    else:
        actor = os.environ.get(KEY)
    code = check(actor)
    if code:
        print(
            f"preflight_steward: {code}: set {KEY} to a UUID that is not the shipped default",
            file=sys.stderr,
        )
        return 1
    print("preflight_steward: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
