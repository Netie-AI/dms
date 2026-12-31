"""Flag wall-clock upper-bound asserts in tests. SHARED_RULES 6.

Existing sites are `wall_clock_allowlist.txt`. That file may only shrink.
A new ``assert elapsed < N`` (or equivalent) fails ``--check``.
``--dump`` rewrites the allowlist only. It does not touch the ceiling.

    python scripts/verify/wall_clock_assert_gate.py --check
    python scripts/verify/wall_clock_assert_gate.py --self-check
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shrink_allowlist import ceiling_sha256 as ceiling_sha256
from shrink_allowlist import classify, emit_warning, load_keys, render, violations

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
    "# Do not add a key. A listed site gone from the code is a warning, not a fail.\n"
    "# Remove a line when that assert is deleted.\n"
    "# Identity is path + qualname + snippet. A file move is allowed only when\n"
    "# the old path is gone. A copied site is a new site.\n"
    "# Columns: path, qualname, snippet.\n"
)
CLOCK_FUNCS = frozenset({"monotonic", "perf_counter", "time", "process_time", "thread_time"})
CLOCK_MODS = frozenset({"time", "timeit"})
WRAP_FUNCS = frozenset({"float", "int", "min", "max", "sorted", "list", "tuple"})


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


def _assign_targets(node: ast.Assign | ast.AnnAssign) -> list[ast.AST]:
    if isinstance(node, ast.AnnAssign):
        return [node.target]
    return list(node.targets)


def _duration_expr(
    node: ast.AST,
    imported: dict[str, str],
    clocks: set[str],
    maps: set[str],
    helpers: set[str],
) -> bool:
    if isinstance(node, ast.Name):
        return node.id in clocks or node.id in maps
    if _is_clock_call(node, imported):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id in helpers:
            return True
        if isinstance(func, ast.Name) and func.id in WRAP_FUNCS:
            return any(
                _duration_expr(arg, imported, clocks, maps, helpers) for arg in node.args
            )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
        return _is_clock_call(node.left, imported) or (
            isinstance(node.left, ast.Name) and node.left.id in clocks
        )
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        return node.value.id in maps or node.value.id in clocks
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id in clocks
    if isinstance(node, ast.Tuple):
        return any(
            _duration_expr(elt, imported, clocks, maps, helpers) for elt in node.elts
        )
    return False


def _bound(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return True
    if isinstance(node, ast.Name):
        return True
    if isinstance(node, ast.Attribute):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult)):
        return _bound(node.left) or _bound(node.right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return _bound(node.operand)
    return False


def _is_upper_bound(
    test: ast.AST,
    imported: dict[str, str],
    clocks: set[str],
    maps: set[str],
    helpers: set[str],
) -> bool:
    if not isinstance(test, ast.Compare) or not test.ops:
        return False
    operands = [test.left, *test.comparators]
    for i, op in enumerate(test.ops):
        left, right = operands[i], operands[i + 1]
        if isinstance(op, (ast.Lt, ast.LtE)):
            if _duration_expr(left, imported, clocks, maps, helpers) and _bound(right):
                return True
        elif isinstance(op, (ast.Gt, ast.GtE)):
            if _duration_expr(right, imported, clocks, maps, helpers) and _bound(left):
                return True
    return False


def _note_value(
    value: ast.AST,
    targets: list[ast.AST],
    imported: dict[str, str],
    clocks: set[str],
    maps: set[str],
    helpers: set[str],
) -> None:
    dur = _duration_expr(value, imported, clocks, maps, helpers)
    clock = _is_clock_call(value, imported)
    if not dur and not clock:
        return
    for target in targets:
        if isinstance(target, ast.Name):
            clocks.add(target.id)
        elif isinstance(target, ast.Tuple):
            for elt in target.elts:
                if isinstance(elt, ast.Name) and dur:
                    clocks.add(elt.id)
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and dur:
            maps.add(target.value.id)


def _bind_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for elt in target.elts:
            names.extend(_bind_names(elt))
        return names
    return []


def _function_locals(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names this function binds. nonlocal/global names are not local."""
    names: set[str] = set()
    free: set[str] = set()
    for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
        names.add(arg.arg)
    if fn.args.vararg:
        names.add(fn.args.vararg.arg)
    if fn.args.kwarg:
        names.add(fn.args.kwarg.arg)

    class Collect(ast.NodeVisitor):
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            if node is fn:
                self.generic_visit(node)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            return

        def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
            free.update(node.names)

        def visit_Global(self, node: ast.Global) -> None:
            free.update(node.names)

        def visit_Assign(self, node: ast.Assign) -> None:
            for target in node.targets:
                names.update(_bind_names(target))
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            names.update(_bind_names(node.target))
            self.generic_visit(node)

        def visit_For(self, node: ast.For) -> None:
            names.update(_bind_names(node.target))
            self.generic_visit(node)

        def visit_With(self, node: ast.With) -> None:
            for item in node.items:
                if item.optional_vars is not None:
                    names.update(_bind_names(item.optional_vars))
            self.generic_visit(node)

        def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
            if node.name:
                names.add(node.name)
            self.generic_visit(node)

    Collect().visit(fn)
    return names - free


def _note_append(
    node: ast.Call,
    imported: dict[str, str],
    clocks: set[str],
    maps: set[str],
    helpers: set[str],
) -> None:
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "append":
        return
    if not node.args:
        return
    if not _duration_expr(node.args[0], imported, clocks, maps, helpers):
        return
    if isinstance(node.func.value, ast.Name):
        maps.add(node.func.value.id)


def _is_clock_helper(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    imported: dict[str, str],
    outer_helpers: set[str],
) -> bool:
    clocks: set[str] = set()
    maps: set[str] = set()
    helpers = set(outer_helpers)
    hit = False

    class Body(ast.NodeVisitor):
        def __init__(self) -> None:
            self.depth = 0

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.depth += 1
            self.generic_visit(node)
            self.depth -= 1

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            return

        def visit_Assign(self, node: ast.Assign) -> None:
            _note_value(node.value, _assign_targets(node), imported, clocks, maps, helpers)
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None:
                _note_value(
                    node.value, _assign_targets(node), imported, clocks, maps, helpers
                )
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            _note_append(node, imported, clocks, maps, helpers)
            self.generic_visit(node)

        def visit_Return(self, node: ast.Return) -> None:
            nonlocal hit
            if (
                self.depth == 0
                and node.value is not None
                and _duration_expr(node.value, imported, clocks, maps, helpers)
            ):
                hit = True
            self.generic_visit(node)

    visitor = Body()
    for stmt in fn.body:
        visitor.visit(stmt)
    return hit


def _collect_keys(source: str, rel: str) -> list[str]:
    tree = ast.parse(source)
    imported = _imported_clocks(tree)
    keys: list[str] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.clocks: set[str] = set()
            self.maps: set[str] = set()
            self.helpers: set[str] = set()
            self.qual: list[str] = []

        def _register_helpers(self, body: list[ast.stmt]) -> None:
            for stmt in body:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if _is_clock_helper(stmt, imported, self.helpers):
                        self.helpers.add(stmt.name)

        def visit_Module(self, node: ast.Module) -> None:
            self._register_helpers(node.body)
            self.generic_visit(node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            prev = (self.clocks, self.maps, self.helpers)
            self.clocks = set(prev[0])
            self.maps = set(prev[1])
            self.helpers = set(prev[2])
            self._register_helpers(node.body)
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()
            locals_here = _function_locals(node)
            leaked_maps = {name for name in self.maps if name not in locals_here}
            leaked_clocks = {name for name in self.clocks if name not in locals_here}
            self.clocks, self.maps, self.helpers = prev
            self.maps.update(leaked_maps)
            self.clocks.update(leaked_clocks)

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.qual.append(node.name)
            self._register_helpers(node.body)
            self.generic_visit(node)
            self.qual.pop()

        def visit_Assign(self, node: ast.Assign) -> None:
            _note_value(
                node.value,
                _assign_targets(node),
                imported,
                self.clocks,
                self.maps,
                self.helpers,
            )
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None:
                _note_value(
                    node.value,
                    _assign_targets(node),
                    imported,
                    self.clocks,
                    self.maps,
                    self.helpers,
                )
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            _note_append(node, imported, self.clocks, self.maps, self.helpers)
            self.generic_visit(node)

        def visit_Assert(self, node: ast.Assert) -> None:
            if _is_upper_bound(
                node.test, imported, self.clocks, self.maps, self.helpers
            ):
                snippet = (ast.get_source_segment(source, node) or "assert").strip()
                snippet = " ".join(snippet.split()).rstrip()
                qual = ".".join(self.qual) or "<module>"
                keys.append(f"{rel}\t{qual}\t{snippet}")
            self.generic_visit(node)

    Visitor().visit(tree)
    return keys


def hits_in_source(source: str, rel: str = "planted.py") -> list[tuple[int, str]]:
    """(line, snippet) of wall-clock upper-bound asserts."""
    tree = ast.parse(source)
    keys = _collect_keys(source, rel)
    # line numbers from a second walk of the snippets, in source order
    found: list[tuple[int, str]] = []
    for key in keys:
        snippet = key.split("\t", 2)[-1]
        for node in ast.walk(tree):
            if isinstance(node, ast.Assert):
                text = " ".join((ast.get_source_segment(source, node) or "").split())
                if text == snippet and (node.lineno, snippet) not in found:
                    found.append((node.lineno, snippet))
                    break
    return found


def scan_tests(root: Path = ROOT) -> list[str]:
    keys: list[str] = []
    tests = root / "tests"
    if not tests.is_dir():
        return keys
    for path in sorted(tests.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            source = path.read_text(encoding="utf-8")
            ast.parse(source)
        except (OSError, SyntaxError, UnicodeError):
            continue
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        keys.extend(_collect_keys(source, rel))
    return keys


def check(root: Path = ROOT) -> list[str]:
    found = scan_tests(root)
    allow = load_keys(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    ceiling = load_keys(CEILING_PATH.read_text(encoding="utf-8"))
    failures, gone = classify(
        found, allow, ceiling, new=NEW, gone=GONE, extra_ceiling=CEILING
    )
    for msg in gone:
        emit_warning(msg)
    return failures


def _self_check() -> int:
    planted = """
import time
from time import perf_counter

def _timed(fn):
    t0 = time.perf_counter()
    fn()
    return time.perf_counter() - t0

def test_flagged():
    t0 = time.perf_counter()
    elapsed = time.perf_counter() - t0
    assert elapsed < 5.0

def test_direct():
    started = time.monotonic()
    assert time.monotonic() - started <= 2

def test_helper():
    took = _timed(lambda: None)
    assert took < 1.0

def test_helper_call():
    assert _timed(lambda: None) < 1.0

def test_chained():
    t0 = time.monotonic()
    elapsed = time.monotonic() - t0
    assert 0.8 < elapsed < 2.2

def test_subscript():
    t = {}
    t0 = time.perf_counter()
    t[3] = time.perf_counter() - t0
    assert t[3] < CEILING

def test_attr_bound():
    started = time.monotonic()
    assert time.monotonic() - started < sc.INDEX_BUILD_BUDGET_S

def test_reversed():
    t0 = time.monotonic()
    elapsed = time.monotonic() - t0
    assert 5 > elapsed

def test_nested_map():
    out = {}
    t0 = time.monotonic()
    def run():
        out["first_s"] = time.monotonic() - t0
    run()
    assert out["first_s"] < 10

def _ask_beside():
    done = {}
    def run_slow():
        t0 = time.perf_counter()
        done["slow"] = time.perf_counter() - t0
    run_slow()
    return done["slow"], 0.0

def test_helper_from_nested():
    slow, wait = _ask_beside()
    assert slow < 3.0

def test_percentile():
    times = []
    t0 = time.perf_counter()
    times.append(time.perf_counter() - t0)
    ordered = sorted(times)
    p95 = ordered[0]
    assert p95 < 2.0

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
        "assert took < 1.0",
        "assert _timed(lambda: None) < 1.0",
        "assert 0.8 < elapsed < 2.2",
        "assert t[3] < CEILING",
        "assert time.monotonic() - started < sc.INDEX_BUILD_BUDGET_S",
        "assert 5 > elapsed",
        "assert perf_counter() - t0 < 1.0",
        "assert out[\"first_s\"] < 10",
        "assert slow < 3.0",
        "assert p95 < 2.0",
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
        print("self-check: a path-only move was treated as a new site", file=sys.stderr)
        return 1
    copied = {
        "tests/old/foo.py\ttest_flagged\tassert elapsed < 5.0",
        "tests/new/foo.py\ttest_flagged\tassert elapsed < 5.0",
    }
    if not violations(copied, listed, listed, new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a copied site was accepted", file=sys.stderr)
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
        ALLOWLIST_PATH.write_text(render(HEADER, set(found)), encoding="utf-8")
        print(f"count={len(set(found))}")
        return 0
    messages = check()
    if messages:
        print("\n".join(messages))
        return 1
    print(f"wall_clock_assert_gate ok count={len(set(found))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
