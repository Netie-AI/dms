"""Flag wall-clock upper-bound asserts in tests. SHARED_RULES 6.

Existing sites are `wall_clock_allowlist.txt`. That file may only shrink.
A new ``assert elapsed < N`` (or equivalent) fails ``--check``.

    python scripts/verify/wall_clock_assert_gate.py --check
    python scripts/verify/wall_clock_assert_gate.py --self-check
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shrink_allowlist import load_keys, render, violations

NEW = (
    "{site}: new wall-clock upper-bound assert. "
    "Remove the assert (do not time the CI machine; SHARED_RULES 6). "
    "Do not add a line to scripts/verify/wall_clock_allowlist.txt."
)
GONE = (
    "this listed assert is gone from the tests; "
    "delete this line from scripts/verify/wall_clock_allowlist.txt: {site}"
)
CEILING = (
    "do not add keys to scripts/verify/wall_clock_allowlist.txt "
    "(the ceiling may only shrink). Remove: {site}"
)

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = Path(__file__).with_name("wall_clock_allowlist.txt")
CEILING_PATH = Path(__file__).with_name("wall_clock_allowlist.ceiling")
HEADER = (
    "# Wall-clock upper-bound asserts in tests. This file may only shrink.\n"
    "# Do not add a key. Remove a line when that assert is deleted.\n"
    "# Columns: path, qualname, snippet.\n"
)
CLOCK_FUNCS = frozenset({"monotonic", "perf_counter", "time", "process_time", "thread_time"})
CLOCK_MODS = frozenset({"time", "timeit"})


def _is_clock_call(node: ast.AST, imported: dict[str, str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id in CLOCK_MODS and func.attr in CLOCK_FUNCS
    if isinstance(func, ast.Name):
        return imported.get(func.id) in CLOCK_FUNCS
    return False


def _imported_clocks(tree: ast.AST) -> dict[str, str]:
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in CLOCK_MODS:
            for alias in node.names:
                if alias.name in CLOCK_FUNCS:
                    names[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in CLOCK_MODS:
                    names[alias.asname or alias.name] = alias.name
    return names


def _assign_targets(node: ast.Assign | ast.AnnAssign) -> list[str]:
    if isinstance(node, ast.AnnAssign):
        target = node.target
        return [target.id] if isinstance(target, ast.Name) else []
    out: list[str] = []
    for target in node.targets:
        if isinstance(target, ast.Name):
            out.append(target.id)
        elif isinstance(target, ast.Tuple):
            out.extend(elt.id for elt in target.elts if isinstance(elt, ast.Name))
    return out


def _duration_expr(node: ast.AST, imported: dict[str, str], clocks: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in clocks
    if _is_clock_call(node, imported):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
        return _is_clock_call(node.left, imported) or (
            isinstance(node.left, ast.Name) and node.left.id in clocks
        )
    return False


def _bound(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return True
    if isinstance(node, ast.Name):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
        return _bound(node.left) or _bound(node.right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return _bound(node.operand)
    return False


def hits_in_source(source: str) -> list[tuple[int, str]]:
    """(line, snippet) of wall-clock upper-bound asserts."""
    tree = ast.parse(source)
    imported = _imported_clocks(tree)
    found: list[tuple[int, str]] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.clocks: set[str] = set()
            self.qual: list[str] = []

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            prev = self.clocks
            self.clocks = set(prev)
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()
            self.clocks = prev

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()

        def visit_Assign(self, node: ast.Assign) -> None:
            if _duration_expr(node.value, imported, self.clocks) or _is_clock_call(
                node.value, imported
            ):
                self.clocks.update(_assign_targets(node))
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None and (
                _duration_expr(node.value, imported, self.clocks)
                or _is_clock_call(node.value, imported)
            ):
                self.clocks.update(_assign_targets(node))
            self.generic_visit(node)

        def visit_Assert(self, node: ast.Assert) -> None:
            test = node.test
            if isinstance(test, ast.Compare) and len(test.ops) == 1:
                if isinstance(test.ops[0], (ast.Lt, ast.LtE)) and _duration_expr(
                    test.left, imported, self.clocks
                ):
                    if _bound(test.comparators[0]):
                        snippet = (ast.get_source_segment(source, node) or "assert").strip()
                        snippet = " ".join(snippet.split())
                        found.append((node.lineno, snippet))
            self.generic_visit(node)

    visitor = Visitor()
    visitor.visit(tree)
    return found


def _rel(path: Path, root: Path = ROOT) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def scan_tests(root: Path = ROOT) -> set[str]:
    keys: set[str] = set()
    tests = root / "tests"
    if not tests.is_dir():
        return keys
    for path in sorted(tests.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        imported = _imported_clocks(tree)
        rel = _rel(path, root)

        class Visitor(ast.NodeVisitor):
            def __init__(self) -> None:
                self.clocks: set[str] = set()
                self.qual: list[str] = []

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                prev = self.clocks
                self.clocks = set(prev)
                self.qual.append(node.name)
                self.generic_visit(node)
                self.qual.pop()
                self.clocks = prev

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_ClassDef(self, node: ast.ClassDef) -> None:
                self.qual.append(node.name)
                self.generic_visit(node)
                self.qual.pop()

            def visit_Assign(self, node: ast.Assign) -> None:
                if _duration_expr(node.value, imported, self.clocks) or _is_clock_call(
                    node.value, imported
                ):
                    self.clocks.update(_assign_targets(node))
                self.generic_visit(node)

            def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
                if node.value is not None and (
                    _duration_expr(node.value, imported, self.clocks)
                    or _is_clock_call(node.value, imported)
                ):
                    self.clocks.update(_assign_targets(node))
                self.generic_visit(node)

            def visit_Assert(self, node: ast.Assert) -> None:
                test = node.test
                if isinstance(test, ast.Compare) and len(test.ops) == 1:
                    if isinstance(test.ops[0], (ast.Lt, ast.LtE)) and _duration_expr(
                        test.left, imported, self.clocks
                    ):
                        if _bound(test.comparators[0]):
                            snippet = (ast.get_source_segment(source, node) or "assert").strip()
                            snippet = " ".join(snippet.split())
                            qual = ".".join(self.qual) or "<module>"
                            keys.add(f"{rel}\t{qual}\t{snippet}")
                self.generic_visit(node)

        Visitor().visit(tree)
    return keys


def check(root: Path = ROOT) -> list[str]:
    found = scan_tests(root)
    allow = load_keys(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    ceiling = load_keys(CEILING_PATH.read_text(encoding="utf-8"))
    return violations(found, allow, ceiling, new=NEW, gone=GONE, extra_ceiling=CEILING)


def _self_check() -> int:
    planted = """
import time
from time import perf_counter

def test_flagged():
    t0 = time.perf_counter()
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0

def test_direct():
    started = time.monotonic()
    assert time.monotonic() - started <= 2

def test_not_a_clock():
    n = 3
    assert n < 5

def test_waited_at_least():
    t0 = time.monotonic()
    elapsed = time.monotonic() - t0
    assert elapsed >= 0.8

def test_deadline_token():
    until = time.monotonic() + 30
    while time.monotonic() < until:
        break

def test_imported():
    t0 = perf_counter()
    assert perf_counter() - t0 < 1.0
"""
    hits = {snippet for _line, snippet in hits_in_source(planted)}
    wanted = {
        "assert elapsed < 5.0",
        "assert time.monotonic() - started <= 2",
        "assert perf_counter() - t0 < 1.0",
    }
    if hits != wanted:
        print(f"self-check: hits {hits} != {wanted}", file=sys.stderr)
        return 1
    fake = {"tests/planted.py\ttest_flagged\tassert elapsed < 5.0"}
    if not violations(fake, set(), set(), new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a new wall-clock assert was accepted", file=sys.stderr)
        return 1
    if violations(fake, fake, fake, new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a listed site was rejected", file=sys.stderr)
        return 1
    moved = {"tests/new/foo.py\ttest_flagged\tassert elapsed < 5.0"}
    listed = {"tests/old/foo.py\ttest_flagged\tassert elapsed < 5.0"}
    if violations(moved, listed, listed, new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a file move was treated as a new site", file=sys.stderr)
        return 1
    print("wall_clock_assert_gate self-check ok")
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
    print(f"wall_clock_assert_gate ok count={len(found)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
