"""Flag unconditional pytest.skip markers and xfail without strict=True.

SHARED_RULES 8. Existing sites are `test_weaken_allowlist.txt`. That file may
only shrink. ``skipif`` and ``pytest.skip("reason")`` are left alone.

    python scripts/verify/test_weaken_gate.py --check
    python scripts/verify/test_weaken_gate.py --self-check
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shrink_allowlist import load_keys, render, violations

NEW = (
    "{site}: new unconditional pytest.mark.skip or xfail without strict=True. "
    "For skip, use skipif with a named reason or delete the skip. "
    "For xfail, add strict=True. SHARED_RULES 8. "
    "Do not add a line to scripts/verify/test_weaken_allowlist.txt."
)
GONE = (
    "this listed skip/xfail is gone from the tests; "
    "delete this line from scripts/verify/test_weaken_allowlist.txt: {site}"
)
CEILING = (
    "do not add keys to scripts/verify/test_weaken_allowlist.txt "
    "(the ceiling may only shrink). Remove: {site}"
)

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = Path(__file__).with_name("test_weaken_allowlist.txt")
CEILING_PATH = Path(__file__).with_name("test_weaken_allowlist.ceiling")
HEADER = (
    "# Unconditional pytest.mark.skip and xfail without strict=True.\n"
    "# This file may only shrink. skipif and pytest.skip(reason) are not listed.\n"
    "# Columns: path, qualname, kind, snippet.\n"
)


def _snippet(source: str, node: ast.AST) -> str:
    raw = ast.get_source_segment(source, node) or type(node).__name__
    text = " ".join(raw.split())
    return text[:180]


def _is_pytest_mark(func: ast.AST, attr: str) -> bool:
    """pytest.mark.<attr> or mark.<attr>."""
    if not isinstance(func, ast.Attribute) or func.attr != attr:
        return False
    value = func.value
    if isinstance(value, ast.Attribute) and value.attr == "mark":
        return True
    return isinstance(value, ast.Name) and value.id == "mark"


def _strict_true(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "strict" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True
    return False


def hits_in_source(source: str, rel: str = "planted.py") -> set[str]:
    tree = ast.parse(source)
    keys: set[str] = set()

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.qual: list[str] = []

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.qual.append(node.name)
            self._decorators(node)
            self.generic_visit(node)
            self.qual.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.qual.append(node.name)
            self._decorators(node)
            self.generic_visit(node)
            self.qual.pop()

        def _decorators(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
            qual = ".".join(self.qual) or "<module>"
            for dec in node.decorator_list:
                self._mark(dec, qual)

        def visit_Call(self, node: ast.Call) -> None:
            qual = ".".join(self.qual) or "<module>"
            self._mark(node, qual)
            self.generic_visit(node)

        def _mark(self, node: ast.AST, qual: str) -> None:
            if isinstance(node, ast.Attribute) and _is_pytest_mark(node, "skip"):
                keys.add(f"{rel}\t{qual}\tskip\t{_snippet(source, node)}")
                return
            if not isinstance(node, ast.Call):
                return
            func = node.func
            if _is_pytest_mark(func, "skip"):
                keys.add(f"{rel}\t{qual}\tskip\t{_snippet(source, node)}")
            elif _is_pytest_mark(func, "xfail") and not _strict_true(node):
                keys.add(f"{rel}\t{qual}\txfail\t{_snippet(source, node)}")

    Visitor().visit(tree)
    return keys


def scan_tests(root: Path = ROOT) -> set[str]:
    keys: set[str] = set()
    tests = root / "tests"
    if not tests.is_dir():
        return keys
    for path in sorted(tests.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            keys |= hits_in_source(source, rel)
        except (OSError, SyntaxError, UnicodeError):
            continue
    return keys


def check(root: Path = ROOT) -> list[str]:
    found = scan_tests(root)
    allow = load_keys(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    ceiling = load_keys(CEILING_PATH.read_text(encoding="utf-8"))
    return violations(found, allow, ceiling, new=NEW, gone=GONE, extra_ceiling=CEILING)


def _self_check() -> int:
    planted = """
import pytest

@pytest.mark.skip
def test_bare_skip():
    return

@pytest.mark.skip(reason="later")
def test_skip_reason():
    return

@pytest.mark.skipif(True, reason="env")
def test_skipif_ok():
    return

@pytest.mark.xfail(reason="open")
def test_xfail_loose():
    return

@pytest.mark.xfail(strict=True, reason="open PR #1")
def test_xfail_strict():
    return

def test_runtime_skip():
    pytest.skip("postgres down")
"""
    hits = hits_in_source(planted)
    kinds = {key.split("\t")[2] for key in hits}
    if kinds != {"skip", "xfail"}:
        print(f"self-check: kinds {kinds}", file=sys.stderr)
        return 1
    if not any("test_bare_skip" in key and "\tskip\t" in key for key in hits):
        print("self-check: bare skip missed", file=sys.stderr)
        return 1
    if any("test_skipif_ok" in key for key in hits):
        print("self-check: skipif was flagged", file=sys.stderr)
        return 1
    if any("test_xfail_strict" in key for key in hits):
        print("self-check: strict xfail was flagged", file=sys.stderr)
        return 1
    if any("test_runtime_skip" in key for key in hits):
        print("self-check: pytest.skip() was flagged", file=sys.stderr)
        return 1
    if not violations(hits, set(), set(), new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: new weaken sites were accepted", file=sys.stderr)
        return 1
    moved = {"tests/new/foo.py\ttest_bare_skip\tskip\t@pytest.mark.skip"}
    listed = {"tests/old/foo.py\ttest_bare_skip\tskip\t@pytest.mark.skip"}
    if violations(moved, listed, listed, new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a file move was treated as a new site", file=sys.stderr)
        return 1
    print("test_weaken_gate self-check ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--self-check", action="store_true")
    group.add_argument("--dump", action="store_true")
    args = parser.parse_args(argv)
    if args.self_check:
        return _self_check()
    found = scan_tests()
    if args.dump:
        ALLOWLIST_PATH.write_text(render(HEADER, found), encoding="utf-8")
        body = "\n".join(sorted(found)) + ("\n" if found else "")
        CEILING_PATH.write_text(body, encoding="utf-8")
        print(f"count={len(found)}")
        return 0
    messages = check()
    if messages:
        print("\n".join(messages))
        return 1
    print(f"test_weaken_gate ok count={len(found)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
