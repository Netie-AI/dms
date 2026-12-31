#!/usr/bin/env python3
"""Ruff vs a shrink-only baseline.

    python scripts/ruff_gate.py              # fail on new findings, or on stale baseline rows
    python scripts/ruff_gate.py --write      # rewrite ruff-baseline.json from the live tree

Counts are (file, code) so a line-number shift on an open PR is not a new finding.
A gone file or a lower count fails until the baseline row is dropped. The set can only shrink.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(__file__).with_name("ruff-baseline.json")
RUFF_TARGETS = ("apps", "packages", "tests", "tools")


def _run(repo: Path) -> Counter[tuple[str, str]]:
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            *RUFF_TARGETS,
            "--output-format",
            "json",
            "--force-exclude",
        ],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if r.returncode == 2 or "No module named ruff" in (r.stderr or ""):
        print("ruff is not installed. CI installs it; locally: pip install ruff", file=sys.stderr)
        sys.exit(2)
    if r.returncode not in (0, 1):
        sys.stderr.write(r.stderr or r.stdout)
        sys.exit(r.returncode)
    rows = json.loads(r.stdout or "[]")
    counts: Counter[tuple[str, str]] = Counter()
    for row in rows:
        path = str(row.get("filename") or "").replace("\\", "/")
        try:
            path = Path(path).resolve().relative_to(repo.resolve()).as_posix()
        except ValueError:
            path = path.replace("\\", "/")
        code = str(row.get("code") or row.get("message") or "?").split(":")[0]
        if path.startswith("scripts/lint_past/") or path.startswith("tests/lint_past/"):
            continue
        counts[(path, code)] += 1
    return counts


def _key(path: str, code: str) -> str:
    return f"{path} {code}"


def gate(
    repo: Path,
    baseline: dict[str, int],
    now: Counter[tuple[str, str]] | None = None,
) -> list[str]:
    now = _run(repo) if now is None else now
    now_map = {_key(p, c): n for (p, c), n in now.items()}
    bad = []
    for k, n in sorted(now_map.items()):
        old = int(baseline.get(k, 0))
        if n > old:
            bad.append(
                f"{k}: {n} finding(s), baseline {old}. Fix the new ruff hit, or if this file "
                f"is new, make it clean. Do not raise the baseline."
            )
    for k, old in sorted(baseline.items()):
        path = k.rsplit(" ", 1)[0]
        n = now_map.get(k, 0)
        if not (repo / path).is_file():
            bad.append(
                f"{k}: file is gone; drop this row from ruff-baseline.json. "
                f"The baseline can only shrink."
            )
            continue
        if n < old:
            bad.append(
                f"{k}: {n} finding(s), baseline {old}. Shrink ruff-baseline.json. "
                f"The baseline can only shrink."
            )
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=ROOT)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    repo = args.repo.resolve()
    now = _run(repo)
    now_map = {_key(p, c): n for (p, c), n in sorted(now.items())}
    if args.write:
        BASE.write_text(json.dumps(now_map, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {len(now_map)} rows to {BASE.name}")
        return 0
    baseline = json.loads(BASE.read_text(encoding="utf-8")) if BASE.is_file() else {}
    bad = gate(repo, baseline, now)
    if bad:
        print("\n".join(bad))
    else:
        print(f"ok ruff {sum(now_map.values())} findings, {len(now_map)} keys")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
