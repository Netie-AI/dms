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
FORM = "- [state] YYYY-MM-DD place | cause | text"
LIST = re.compile(r"^[ \t]*[-*+][ \t]+")
LINE = re.compile(
    r"^[ \t]*- \[(?P<state>open|#\d+|fixed: [^\]]+)\] (?P<day>\d{4}-\d{2}-\d{2}) "
    r"(?P<place>[^|]+?) \| (?P<cause>[a-z0-9]+(?:-[a-z0-9]+)*) \| (?P<text>\S.*)$"
)


def parse(text: str) -> tuple[list[dict[str, str]], list[str]]:
    """Return (bugs, problems). Every list entry outside a fence must be FORM."""
    bugs: list[dict[str, str]] = []
    problems: list[str] = []
    seen: dict[tuple[str, str, str, str], int] = {}
    fenced = False
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        if fenced or not LIST.match(line):
            continue
        hit = LINE.match(line)
        if not hit:
            problems.append(
                f"BUGS.md:{n} is a list entry that is not `{FORM}`. "
                f"Change it to that form, or write it as prose"
            )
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


CODE_EXT = frozenset(
    {
        ".py",
        ".pyi",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".sh",
        ".ps1",
        ".go",
        ".rs",
        ".toml",
        ".yml",
        ".yaml",
        ".ini",
        ".cfg",
        ".json",
    }
)
PROSE_EXT = frozenset({".md", ".txt"})


def _is_code_or_config(name: str) -> bool:
    if name in {"Makefile", "makefile", "GNUmakefile", ".importlinter"} or name.startswith(
        ".eslintrc"
    ):
        return True
    return Path(name).suffix.lower() in CODE_EXT


def _guard_file(repo: Path, rel: str) -> tuple[Path | None, str | None]:
    posix = rel.replace("\\", "/").strip()
    if (
        not posix
        or posix.startswith(("/", "~"))
        or re.match(r"^[A-Za-z]:/", posix)
        or any(part == ".." for part in posix.split("/"))
    ):
        return None, (
            "must stay inside the repo (no absolute path, no ..). "
            "Change [fixed:] to a relative path like tests/test_foo.py"
        )
    root = repo.resolve()
    path = (root / posix).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None, (
            "resolves outside the repo (symlink or path escape). "
            "Point [fixed:] at a real file inside the repo"
        )
    if not path.is_file():
        return None, (
            "does not exist. Add that file, or point [fixed:] at the test or check that exists"
        )
    if not path.read_bytes().strip():
        return None, (
            "is empty. Put the test or check in that file, or point [fixed:] at a file that has one"
        )
    name = posix.rsplit("/", 1)[-1]
    suffix = Path(name).suffix.lower()
    if suffix in PROSE_EXT:
        return None, (
            "is documentation, not a code or config check. "
            "Point [fixed:] at a .py, .yml, Makefile or lint config, not a .md or .txt file"
        )
    if not _is_code_or_config(name):
        return None, (
            "is not a code or config file. "
            "Point [fixed:] at a .py, .yml, Makefile or lint config, not documentation"
        )
    return path, None


def check(repo: Path, bugs: list[dict[str, str]], problems: list[str]) -> list[str]:
    """A cause that is due is work, not an error: it never blocks someone else's merge."""
    out = list(problems)
    for bug in bugs:
        if bug["state"].startswith("fixed: "):
            guard = bug["state"].removeprefix("fixed: ").replace("\\", "/")
            rel, _, node = guard.partition("::")
            path, err = _guard_file(repo, rel)
            if err:
                out.append(f"{bug['place']} says fixed, but its guard {rel} {err}")
                continue
            assert path is not None
            if node and not all(
                _has_node(path.read_text(encoding="utf-8"), n) for n in node.split("::") if n
            ):
                out.append(
                    f"{bug['place']} says fixed, but its guard {rel} has no {node}. "
                    f"Define that test or function, or drop ::{node}"
                )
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
