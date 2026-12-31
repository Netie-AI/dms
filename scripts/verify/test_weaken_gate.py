"""Flag unconditional pytest.skip markers and xfail without strict=True.

SHARED_RULES 8. Existing sites are `test_weaken_allowlist.txt`. That file may
only shrink. Env-conditional ``skipif`` and runtime ``pytest.skip("reason")``
are left alone. ``--dump`` rewrites the allowlist only. It does not touch
the ceiling.

    python scripts/verify/test_weaken_gate.py --check
    python scripts/verify/test_weaken_gate.py --self-check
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
    "# This file may only shrink. A listed site gone from the code is a warning,\n"
    "# not a fail. skipif(env) and pytest.skip(reason) are not listed.\n"
    "# Identity is path + qualname + kind + snippet. A file move is allowed only\n"
    "# when the old path is gone. A copied site is a new site.\n"
    "# Columns: path, qualname, kind, snippet.\n"
)


def _snippet(source: str, node: ast.AST) -> str:
    raw = ast.get_source_segment(source, node) or type(node).__name__
    text = " ".join(raw.split())
    return text[:180].rstrip()


def _is_pytest_attr(node: ast.AST, attr: str) -> bool:
    """pytest.mark.<attr> or mark.<attr>."""
    if not isinstance(node, ast.Attribute) or node.attr != attr:
        return False
    value = node.value
    if isinstance(value, ast.Attribute) and value.attr == "mark":
        return True
    return isinstance(value, ast.Name) and value.id == "mark"


def _strict_true(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg == "strict" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True
    return False


def _constant_true(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _skipif_always(call: ast.Call) -> bool:
    if call.args and _constant_true(call.args[0]):
        return True
    for kw in call.keywords:
        if kw.arg == "condition" and _constant_true(kw.value):
            return True
    return False


def _mark_values(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, (ast.List, ast.Tuple)):
        out: list[ast.AST] = []
        for elt in node.elts:
            out.extend(_mark_values(elt))
        return out
    if isinstance(node, ast.IfExp):
        return [*_mark_values(node.body), *_mark_values(node.orelse)]
    return [node]


def _mark_kind(
    node: ast.AST,
    aliases: dict[str, tuple[str, bool]],
) -> str | None:
    """Return 'skip' or 'xfail' when this decorator/call weakens a test."""
    if isinstance(node, ast.Name) and node.id in aliases:
        kind, strict = aliases[node.id]
        if kind == "xfail" and strict:
            return None
        if kind == "skipif":
            return None
        return kind
    if isinstance(node, ast.Attribute):
        if _is_pytest_attr(node, "skip"):
            return "skip"
        return None
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name) and func.id in aliases:
        kind, strict = aliases[func.id]
        if kind == "skip":
            return "skip"
        if kind == "xfail":
            return None if (_strict_true(node) or strict) else "xfail"
        if kind == "skipif":
            return "skip" if _skipif_always(node) else None
        return None
    if _is_pytest_attr(func, "skip"):
        return "skip"
    if _is_pytest_attr(func, "xfail"):
        return None if _strict_true(node) else "xfail"
    if _is_pytest_attr(func, "skipif"):
        return "skip" if _skipif_always(node) else None
    return None


def _alias_binding(node: ast.AST) -> tuple[str, bool] | None:
    """(kind, strict) for a name bound to a pytest.mark.* object or call."""
    if isinstance(node, ast.Attribute):
        if _is_pytest_attr(node, "skip"):
            return ("skip", False)
        if _is_pytest_attr(node, "xfail"):
            return ("xfail", False)
        if _is_pytest_attr(node, "skipif"):
            return ("skipif", False)
        return None
    if isinstance(node, ast.Call):
        func = node.func
        if _is_pytest_attr(func, "skip"):
            return ("skip", False)
        if _is_pytest_attr(func, "xfail"):
            return ("xfail", _strict_true(node))
        if _is_pytest_attr(func, "skipif"):
            if _skipif_always(node):
                return ("skip", False)
            return ("skipif", False)
    return None


def _pytestmark_nodes(value: ast.AST) -> list[ast.AST]:
    if isinstance(value, ast.List):
        return list(value.elts)
    return [value]


def hits_in_source(source: str, rel: str = "planted.py") -> list[str]:
    tree = ast.parse(source)
    keys: list[str] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.qual: list[str] = []
            self.aliases: dict[str, tuple[str, bool]] = {}

        def visit_Assign(self, node: ast.Assign) -> None:
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if any(name == "pytestmark" for name in names):
                qual = ".".join(self.qual) or "<module>"
                for item in _pytestmark_nodes(node.value):
                    kind = _mark_kind(item, self.aliases)
                    if kind:
                        keys.append(f"{rel}\t{qual}\t{kind}\t{_snippet(source, item)}")
            binding = _alias_binding(node.value)
            if binding is not None:
                for name in names:
                    if name != "pytestmark":
                        self.aliases[name] = binding
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if isinstance(node.target, ast.Name) and node.value is not None:
                if node.target.id == "pytestmark":
                    qual = ".".join(self.qual) or "<module>"
                    for item in _pytestmark_nodes(node.value):
                        kind = _mark_kind(item, self.aliases)
                        if kind:
                            keys.append(
                                f"{rel}\t{qual}\t{kind}\t{_snippet(source, item)}"
                            )
                else:
                    binding = _alias_binding(node.value)
                    if binding is not None:
                        self.aliases[node.target.id] = binding
            self.generic_visit(node)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            prev = self.aliases
            self.aliases = dict(prev)
            self.qual.append(node.name)
            self._decorators(node)
            self.generic_visit(node)
            self.qual.pop()
            self.aliases = prev

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            prev = self.aliases
            self.aliases = dict(prev)
            self.qual.append(node.name)
            self._decorators(node)
            self.generic_visit(node)
            self.qual.pop()
            self.aliases = prev

        def _decorators(
            self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
        ) -> None:
            qual = ".".join(self.qual) or "<module>"
            for dec in node.decorator_list:
                kind = _mark_kind(dec, self.aliases)
                if kind:
                    keys.append(f"{rel}\t{qual}\t{kind}\t{_snippet(source, dec)}")

        def visit_Call(self, node: ast.Call) -> None:
            # pytest.param(..., marks=...) or any marks= skip / non-strict xfail.
            # Do not flag pytest.skip("reason") runtime calls.
            for kw in node.keywords:
                if kw.arg != "marks":
                    continue
                qual = ".".join(self.qual) or "<module>"
                for item in _mark_values(kw.value):
                    kind = _mark_kind(item, self.aliases)
                    if kind:
                        keys.append(
                            f"{rel}\t{qual}\t{kind}\t{_snippet(source, item)}"
                        )
            self.generic_visit(node)

    Visitor().visit(tree)
    return keys


def scan_tests(root: Path = ROOT) -> list[str]:
    keys: list[str] = []
    tests = root / "tests"
    if not tests.is_dir():
        return keys
    for path in sorted(tests.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            keys.extend(hits_in_source(source, rel))
        except (OSError, SyntaxError, UnicodeError):
            continue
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
import pytest
import sys

skip = pytest.mark.skip
always = pytest.mark.skipif(True, reason="always")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="env")

pytestmark = pytest.mark.skip

@pytest.mark.skip
def test_bare_skip():
    return

@pytest.mark.skip(reason="later")
def test_skip_reason():
    return

@pytest.mark.skipif(True, reason="always")
def test_skipif_true():
    return

@pytest.mark.skipif(condition=True, reason="always")
def test_skipif_condition_true():
    return

@pytest.mark.skipif(sys.platform == "win32", reason="env")
def test_skipif_ok():
    return

@skip
def test_alias_skip():
    return

@always
def test_alias_skipif_true():
    return

@posix_only
def test_alias_skipif_env():
    return

@pytest.mark.xfail(reason="open")
def test_xfail_loose():
    return

@pytest.mark.xfail(strict=True, reason="open PR #1")
def test_xfail_strict():
    return

def test_runtime_skip():
    pytest.skip("postgres down")

@pytest.mark.parametrize(
    "sql",
    [
        pytest.param("SELECT 1", marks=pytest.mark.skip),
        pytest.param("SELECT 2", marks=pytest.mark.xfail(reason="open")),
        pytest.param(
            "SELECT 3",
            marks=pytest.mark.xfail(strict=True, reason="open PR #1"),
        ),
    ],
)
def test_param_marks(sql):
    return
"""
    hits = hits_in_source(planted)
    kinds = {key.split("\t")[2] for key in hits}
    if kinds != {"skip", "xfail"}:
        print(f"self-check: kinds {kinds} hits {hits}", file=sys.stderr)
        return 1
    blob = "\n".join(hits)
    if "test_bare_skip" not in blob or "\tskip\t" not in blob:
        print("self-check: bare skip missed", file=sys.stderr)
        return 1
    if "test_skipif_true" not in blob:
        print("self-check: skipif(True) missed", file=sys.stderr)
        return 1
    if "test_skipif_condition_true" not in blob:
        print("self-check: skipif(condition=True) missed", file=sys.stderr)
        return 1
    if "test_param_marks" not in blob or "pytest.mark.skip" not in blob:
        print("self-check: pytest.param marks= skip missed", file=sys.stderr)
        return 1
    param_blob = "\n".join(item for item in hits if "test_param_marks" in item)
    if "strict=True" in param_blob:
        print("self-check: strict xfail in param was flagged", file=sys.stderr)
        return 1
    if "<module>" not in blob:
        print("self-check: pytestmark skip missed", file=sys.stderr)
        return 1
    if "test_alias_skip" not in blob:
        print("self-check: alias skip missed", file=sys.stderr)
        return 1
    if "test_skipif_ok" in blob or "test_alias_skipif_env" in blob:
        print("self-check: env skipif was flagged", file=sys.stderr)
        return 1
    if "test_xfail_strict" in blob:
        print("self-check: strict xfail was flagged", file=sys.stderr)
        return 1
    if "test_runtime_skip" in blob:
        print("self-check: pytest.skip() was flagged", file=sys.stderr)
        return 1
    if not violations(hits, set(), set(), new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: new weaken sites were accepted", file=sys.stderr)
        return 1
    moved = {"tests/new/foo.py\ttest_bare_skip\tskip\t@pytest.mark.skip"}
    listed = {"tests/old/foo.py\ttest_bare_skip\tskip\t@pytest.mark.skip"}
    if violations(moved, listed, listed, new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a path-only move was treated as a new site", file=sys.stderr)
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
        ALLOWLIST_PATH.write_text(render(HEADER, set(found)), encoding="utf-8")
        print(f"count={len(set(found))}")
        return 0
    messages = check()
    if messages:
        print("\n".join(messages))
        return 1
    print(f"test_weaken_gate ok count={len(set(found))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
