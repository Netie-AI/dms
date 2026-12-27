"""Flag tool_calls dicts rebuilt without extra_content. SHARED_RULES 5.

A dict with ``id`` and a nested ``function.arguments`` that does not keep
``extra_content`` and does not spread ``**original`` drops provider signatures
(Gemini thought_signature). Existing sites are `tool_call_keep_allowlist.txt`.
That file may only shrink.

    python scripts/verify/tool_call_keep_gate.py --check
    python scripts/verify/tool_call_keep_gate.py --self-check
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shrink_allowlist import load_keys, render, violations

NEW = (
    "{site}: new tool_calls rebuild drops extra_content. "
    "Keep extra_content or spread **original (SHARED_RULES 5). "
    "Do not add a line to scripts/verify/tool_call_keep_allowlist.txt."
)
GONE = (
    "this listed rebuild is gone from the code; "
    "delete this line from scripts/verify/tool_call_keep_allowlist.txt: {site}"
)
CEILING = (
    "do not add keys to scripts/verify/tool_call_keep_allowlist.txt "
    "(the ceiling may only shrink). Remove: {site}"
)

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST_PATH = Path(__file__).with_name("tool_call_keep_allowlist.txt")
CEILING_PATH = Path(__file__).with_name("tool_call_keep_allowlist.ceiling")
HEADER = (
    "# tool_calls rebuilds that drop extra_content. This file may only shrink.\n"
    "# Do not add a key. Remove a line when that rebuild is deleted or keeps extra_content.\n"
    "# Columns: path, qualname, snippet.\n"
)
SCAN_ROOTS = ("packages", "apps")


def _str_keys(node: ast.Dict) -> set[str]:
    keys: set[str] = set()
    for key in node.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.add(key.value)
    return keys


def _has_star(node: ast.Dict) -> bool:
    return any(key is None for key in node.keys)


def _nested_function_arguments(node: ast.Dict) -> bool:
    for key, value in zip(node.keys, node.values, strict=False):
        if not (isinstance(key, ast.Constant) and key.value == "function"):
            continue
        if isinstance(value, ast.Dict) and "arguments" in _str_keys(value):
            return True
    return False


def _is_rebuild(node: ast.Dict) -> bool:
    keys = _str_keys(node)
    if "id" not in keys:
        return False
    if not _nested_function_arguments(node):
        return False
    if "extra_content" in keys:
        return False
    if _has_star(node):
        return False
    return True


def hits_in_source(source: str, rel: str = "planted.py") -> set[str]:
    tree = ast.parse(source)
    keys: set[str] = set()

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.qual: list[str] = []

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()

        def visit_Dict(self, node: ast.Dict) -> None:
            if _is_rebuild(node):
                snippet = ast.get_source_segment(source, node) or "{}"
                snippet = " ".join(snippet.split())[:180]
                qual = ".".join(self.qual) or "<module>"
                keys.add(f"{rel}\t{qual}\t{snippet}")
            self.generic_visit(node)

    Visitor().visit(tree)
    return keys


def scan_runtime(root: Path = ROOT) -> set[str]:
    keys: set[str] = set()
    for name in SCAN_ROOTS:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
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
    found = scan_runtime(root)
    allow = load_keys(ALLOWLIST_PATH.read_text(encoding="utf-8"))
    ceiling = load_keys(CEILING_PATH.read_text(encoding="utf-8"))
    return violations(found, allow, ceiling, new=NEW, gone=GONE, extra_ceiling=CEILING)


def _self_check() -> int:
    bad = '''
def _assistant_message(calls):
    return {
        "id": call["id"],
        "type": "function",
        "function": {"name": call["name"], "arguments": "{}"},
    }
'''
    good = '''
def _assistant_message(call):
    return {
        **call,
        "id": call["id"],
        "type": "function",
        "function": {"name": call["name"], "arguments": "{}"},
    }

def _kept(call):
    return {
        "id": call["id"],
        "type": "function",
        "extra_content": call.get("extra_content"),
        "function": {"name": call["name"], "arguments": "{}"},
    }

def _schema():
    return {"type": "function", "function": {"name": "run_sql", "parameters": {}}}
'''
    if not hits_in_source(bad):
        print("self-check: dropped extra_content was accepted", file=sys.stderr)
        return 1
    if hits_in_source(good):
        print("self-check: a keep or schema dict was flagged", file=sys.stderr)
        return 1
    planted = hits_in_source(bad, "planted.py")
    if not violations(planted, set(), set(), new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a new rebuild was accepted", file=sys.stderr)
        return 1
    moved = {item.replace("planted.py", "moved.py", 1) for item in planted}
    if violations(moved, planted, planted, new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a file move was treated as a new site", file=sys.stderr)
        return 1
    print("tool_call_keep_gate self-check ok")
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
    found = scan_runtime()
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
    print(f"tool_call_keep_gate ok count={len(found)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
