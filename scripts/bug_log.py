#!/usr/bin/env python3
"""bug_log - one line per bug you noticed, grouped by cause. DR-0005.

    python3 scripts/bug_log.py [--repo DIR]                 # what is open, by cause
    python3 scripts/bug_log.py add PLACE CAUSE TEXT         # log one, keep working
    python3 scripts/bug_log.py check                        # exit 1 on a line that lies

A line in BUGS.md:

    - [open] 2026-12-27 src/export.py:88 | empty-input | empty list exports no header, should export it
    - [#412] ...                              one ticket for the whole cause
    - [fixed: tests/test_export.py] ...                    the file that stops the cause coming back
    - [fixed: tests/test_export.py::test_empty] ...        that file, and the named test or function in it
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

#: Three open bugs with one cause are one job, not three.
LIMIT = 3
LINE = re.compile(
    r"^- \[(?P<state>open|#\d+|fixed: [^\]]+)\] (?P<day>\d{4}-\d{2}-\d{2}) "
    r"(?P<place>[^|]+?) \| (?P<cause>[a-z0-9]+(?:-[a-z0-9]+)*) \| (?P<text>\S.*)$"
)


def parse(text: str) -> tuple[list[dict[str, str]], list[str]]:
    """Return (bugs, problems). Every line that starts like an entry must be one."""
    bugs: list[dict[str, str]] = []
    problems: list[str] = []
    seen: dict[tuple[str, str, str, str], int] = {}
    fenced = False
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fenced = not fenced
        if fenced or not line.startswith("- ["):
            continue
        hit = LINE.match(line)
        if not hit:
            problems.append(f"BUGS.md:{n} not `- [state] YYYY-MM-DD place | cause | text`")
            continue
        bug = hit.groupdict()
        key = (bug["day"], bug["place"], bug["cause"], bug["text"])
        if key in seen:
            problems.append(f"BUGS.md:{n} is line {seen[key]} again, keep the newer state")
        seen[key] = n
        bugs.append(bug)
    return bugs, problems


def due(bugs: list[dict[str, str]]) -> dict[str, str]:
    """Causes to fix at the root now, with the reason."""
    states: dict[str, list[str]] = defaultdict(list)
    for bug in bugs:
        states[bug["cause"]].append(bug["state"])
    out: dict[str, str] = {}
    for cause, found in states.items():
        n = found.count("open")
        if n and any(s.startswith("fixed") for s in found):
            out[cause] = "came back after a fix, so that fix missed the cause"
        elif n >= LIMIT:
            out[cause] = f"{n} open with one cause"
    return out


def _has_node(text: str, name: str) -> bool:
    return bool(
        re.search(
            rf"(?:^|\n)[ \t]*(?:async[ \t]+)?(?:def|class|function)[ \t]+{re.escape(name)}\b",
            text,
        )
    )


def check(repo: Path, bugs: list[dict[str, str]], problems: list[str]) -> list[str]:
    """A cause that is due is work, not an error: it never blocks someone else's merge."""
    out = list(problems)
    for bug in bugs:
        if bug["state"].startswith("fixed: "):
            guard = bug["state"].removeprefix("fixed: ").replace("\\", "/")
            rel, _, node = guard.partition("::")
            path = repo / rel
            if not path.is_file():
                out.append(f"{bug['place']} says fixed, but its guard {rel} does not exist")
                continue
            if node and not all(_has_node(path.read_text(encoding="utf-8"), n) for n in node.split("::") if n):
                out.append(f"{bug['place']} says fixed, but its guard {rel} has no {node}")
    return out


def warn_due(bugs: list[dict[str, str]]) -> None:
    """Print due causes as a warning. Never a non-zero exit."""
    on_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    for cause, why in sorted(due(bugs).items()):
        msg = f"FIX THE CAUSE NOW  {cause}: {why}"
        print(f"WARNING: {msg}", file=sys.stderr)
        if on_ci:
            print(f"::warning file=BUGS.md,title=bug log::{msg}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    sub = ap.add_subparsers(dest="cmd")
    add = sub.add_parser("add")
    for name in ("place", "cause", "text"):
        add.add_argument(name)
    sub.add_parser("check")
    args = ap.parse_args(argv)

    path = args.repo / "BUGS.md"
    if not path.is_file():
        print(f"no BUGS.md in {args.repo}. Run netie_init.py on it first.")
        return 1
    text = path.read_text(encoding="utf-8")

    if args.cmd == "add":
        line = f"- [open] {date.today()} {args.place} | {args.cause} | {args.text}"
        new, bad = parse(line)
        if bad or not new:
            print("not logged: cause is lower-case-with-dashes, and no line breaks or | in place")
            return 1
        text = text.rstrip("\n") + "\n" + line + "\n"
        path.write_text(text, encoding="utf-8", newline="\n")
        print(line)

    bugs, problems = parse(text)
    if args.cmd == "check":
        bad = check(args.repo, bugs, problems)
        warn_due(bugs)
        print("\n".join(bad) if bad else f"ok {len(bugs)} lines")
        return 1 if bad else 0

    for cause, why in sorted(due(bugs).items()):
        print(f"FIX THE CAUSE NOW  {cause}: {why}")
    if args.cmd is None:
        counts: dict[str, int] = defaultdict(int)
        for bug in bugs:
            if bug["state"] == "open":
                counts[bug["cause"]] += 1
        for cause, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"{n:3} open  {cause}")
        if problems:
            print(f"{len(problems)} broken lines, run check")
    return 0


if __name__ == "__main__":
    sys.exit(main())
