"""Check /etc/netie/dms.env against the host-install rules before the first start.

docs/DEPLOY.md step 5 states what dms.env may and may not hold. A slip there
does not fail loudly: a word like ``true`` leaves a digit-1-only flag off, and
an unswitched connect lets an anonymous caller aim the server at any host.
This script reads the file the way the launcher's ``set -a; . dms.env`` does
for plain ``KEY=VALUE`` lines and reports by key name only. It never prints a
value, so a secret pasted by mistake does not reach the terminal or a log.

  python scripts/ops/lint_dms_env.py                         # /etc/netie/dms.env
  python scripts/ops/lint_dms_env.py --env-file path/to/dms.env

Exit 0: no refusal (warnings may be printed). Exit 1: at least one refusal.
Exit 2: the file cannot be read. Standard library only, so it runs before any
venv. It is run by hand from the deploy checklist; the launcher does not call it.
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from pathlib import Path

DEFAULT_ENV = "/etc/netie/dms.env"

# Every rule below cites the docs/DEPLOY.md text it enforces.
NEVER_SET = ("DMS_AUTH_DISABLED", "CORTEX_DEV_MODE")  # DEPLOY.md, Cortex verify settings
CONNECT_SWITCHES = ("DMS_CONNECT_AUTH", "DMS_HARNESS_SEC")  # DEPLOY.md step 5
WORD_TRUE = frozenset({"true", "yes", "on", "y", "t"})
_KEY = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=")


def parse(text: str) -> tuple[dict[str, str], list[tuple[int, str]]]:
    """``KEY=VALUE`` pairs as bash would assign them, and lines that are not one.

    A later line wins, as in bash. Comments and blank lines are skipped. A line
    shlex cannot split (an open quote) is returned as unparsed.
    """
    values: dict[str, str] = {}
    bad: list[tuple[int, str]] = []
    for n, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _KEY.match(line)
        if not m:
            bad.append((n, "not_an_assignment"))
            continue
        if "<" in line.split("#", 1)[0] or ">" in line.split("#", 1)[0]:
            # An unfilled ``<placeholder>`` is a redirect when the launcher sources it.
            bad.append((n, "placeholder_or_redirect"))
            continue
        try:
            parts = shlex.split(line, comments=True, posix=True)
        except ValueError:
            bad.append((n, "unclosed_quote"))
            continue
        if parts and parts[0] == "export":
            parts = parts[1:]
        if len(parts) != 1:
            # ``KEY=a b`` runs ``b`` as a command under the launcher.
            bad.append((n, "unquoted_space"))
            continue
        key, _, value = parts[0].partition("=")
        values[key] = value
    return values, bad


def lint(text: str) -> tuple[list[str], list[str]]:
    """(refusals, warnings). Each names a key or a line number, never a value."""
    values, bad = parse(text)
    refusals = [f"line {n}: {code}" for n, code in bad]
    fallback = values.get("DMS_DEMO_FALLBACK")
    if fallback not in (None, "", "0"):
        refusals.append("DMS_DEMO_FALLBACK: must be unset or 0 (CLAUDE.md rule 11)")
    for key in NEVER_SET:
        if values.get(key):
            refusals.append(f"{key}: never set on a real host")
    if not any(values.get(k) == "1" for k in CONNECT_SWITCHES):
        refusals.append(
            "DMS_CONNECT_AUTH: neither it nor DMS_HARNESS_SEC is exactly 1, so an "
            "anonymous caller can make the server connect to any host"
        )
    if values.get("DMS_SSO") != "1":
        refusals.append("DMS_SSO: must be exactly 1 (the host launcher refuses to start open)")
    if not values.get("DMS_SSO_BOOTSTRAP_FILE"):
        refusals.append("DMS_SSO_BOOTSTRAP_FILE: a sign-in users file is required")
    if "DATABASE_URL" in values:
        refusals.append("DATABASE_URL: the launcher builds it from db.env; remove it here")
    for key in sorted(values):
        if key.endswith("_API_KEY"):
            refusals.append(
                f"{key}: no provider or service key in dms.env (keys live in OpenVault)"
            )
    warnings: list[str] = []
    for key in sorted(values):
        if not key.startswith("DMS_"):
            continue
        value = values[key]
        if value.strip().lower() in WORD_TRUE:
            warnings.append(f"{key}: a word, not the digit 1; most DMS flags read it as off")
        elif value != value.strip() and value.strip() == "1":
            warnings.append(f"{key}: a padded 1; digit-1-only flags read it as off")
    return refusals, warnings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env-file", default=DEFAULT_ENV)
    args = ap.parse_args(argv)
    try:
        text = Path(args.env_file).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"dms.env unreadable: {exc.__class__.__name__}", file=sys.stderr)
        return 2
    refusals, warnings = lint(text)
    for w in warnings:
        print(f"WARN {w}")
    for r in refusals:
        print(f"REFUSE {r}")
    if refusals:
        print(f"dms.env refused: {len(refusals)} problem(s)")
        return 1
    print("dms.env ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
