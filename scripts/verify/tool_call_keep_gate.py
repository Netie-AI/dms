"""Flag tool_calls dicts rebuilt without extra_content. SHARED_RULES 5.

A dict with ``id`` and a nested ``function.arguments`` (or a local name bound
to that shape) that does not keep ``extra_content`` from the original call
drops provider signatures (Gemini thought_signature). The parse shape
``{id, name, args}`` used by ``plain_path._tool_calls`` is the same drop.
Existing sites are `tool_call_keep_allowlist.txt`. That file may only shrink.
``--dump`` rewrites the allowlist only. It does not touch the ceiling.

    python scripts/verify/tool_call_keep_gate.py --check
    python scripts/verify/tool_call_keep_gate.py --self-check
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shrink_allowlist import ceiling_sha256, load_keys, render, violations

NEW = (
    "{site}: new tool_calls rebuild drops extra_content. "
    "Keep extra_content from the original call or spread **original "
    "(SHARED_RULES 5). "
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
    "# Identity is path + qualname + snippet. A file move is allowed only when\n"
    "# the old path is gone. A copied site is a new site.\n"
    "# Columns: path, qualname, snippet.\n"
)
SCAN_ROOTS = ("packages", "apps", "tools")


def _str_keys(node: ast.Dict) -> set[str]:
    keys: set[str] = set()
    for key in node.keys:
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            keys.add(key.value)
    return keys


def _has_star(node: ast.Dict) -> bool:
    return any(key is None for key in node.keys)


def _dict_has_arguments(node: ast.AST) -> bool:
    return isinstance(node, ast.Dict) and "arguments" in _str_keys(node)


def _extra_from_original(value: ast.AST) -> bool:
    if isinstance(value, ast.Constant):
        return False
    if isinstance(value, (ast.Name, ast.Subscript, ast.Attribute, ast.Call)):
        return True
    if isinstance(value, ast.IfExp):
        return _extra_from_original(value.body) or _extra_from_original(value.orelse)
    return False


def _keeps_extra(node: ast.Dict) -> bool:
    for key, value in zip(node.keys, node.values, strict=False):
        if isinstance(key, ast.Constant) and key.value == "extra_content":
            return _extra_from_original(value)
    return False


def hits_in_source(source: str, rel: str = "planted.py") -> list[str]:
    tree = ast.parse(source)
    keys: list[str] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.qual: list[str] = []
            self.fn_dicts: set[str] = set()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            prev = self.fn_dicts
            self.fn_dicts = set(prev)
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()
            self.fn_dicts = prev

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()

        def visit_Assign(self, node: ast.Assign) -> None:
            if _dict_has_arguments(node.value):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.fn_dicts.add(target.id)
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None and _dict_has_arguments(node.value):
                if isinstance(node.target, ast.Name):
                    self.fn_dicts.add(node.target.id)
            self.generic_visit(node)

        def _nested_function(self, node: ast.Dict) -> bool:
            for key, value in zip(node.keys, node.values, strict=False):
                if not (isinstance(key, ast.Constant) and key.value == "function"):
                    continue
                if _dict_has_arguments(value):
                    return True
                if isinstance(value, ast.Name) and value.id in self.fn_dicts:
                    return True
            return False

        def _is_openai_rebuild(self, node: ast.Dict) -> bool:
            keys_found = _str_keys(node)
            if "id" not in keys_found:
                return False
            if not self._nested_function(node):
                return False
            if _keeps_extra(node):
                return False
            if _has_star(node):
                return False
            return True

        def _is_parse_shape(self, node: ast.Dict) -> bool:
            keys_found = _str_keys(node)
            if "id" not in keys_found or "name" not in keys_found:
                return False
            if "args" not in keys_found and "arguments" not in keys_found:
                return False
            if _keeps_extra(node):
                return False
            if _has_star(node):
                return False
            return True

        def visit_Dict(self, node: ast.Dict) -> None:
            if self._is_openai_rebuild(node) or self._is_parse_shape(node):
                snippet = ast.get_source_segment(source, node) or "{}"
                snippet = " ".join(snippet.split())[:180].rstrip()
                qual = ".".join(self.qual) or "<module>"
                keys.append(f"{rel}\t{qual}\t{snippet}")
            self.generic_visit(node)

    Visitor().visit(tree)
    return keys


def scan_runtime(root: Path = ROOT) -> list[str]:
    found: list[str] = []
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
                found.extend(hits_in_source(source, rel))
            except (OSError, SyntaxError, UnicodeError):
                continue
    return found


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

def _tool_calls(reply):
    found.append(
        {
            "id": str(call.get("id") or "call_0"),
            "name": str(fn.get("name") or ""),
            "args": args,
        }
    )

def _local_fn(call):
    fn = {"name": call["name"], "arguments": "{}"}
    return {"id": call["id"], "function": fn}

def _none_extra(call):
    return {
        "id": call["id"],
        "extra_content": None,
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

def _space():
    return {"id": "space-finance", "name": "Finance"}
'''
    bad_hits = hits_in_source(bad)
    if len(bad_hits) < 4:
        print(f"self-check: dropped extra_content was accepted: {bad_hits}", file=sys.stderr)
        return 1
    if hits_in_source(good):
        print("self-check: a keep or schema dict was flagged", file=sys.stderr)
        return 1
    planted = hits_in_source(bad, "planted.py")
    if not violations(planted, set(), set(), new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a new rebuild was accepted", file=sys.stderr)
        return 1
    one = {planted[0]}
    moved = {item.replace("planted.py", "moved.py", 1) for item in one}
    if violations(moved, one, one, new=NEW, gone=GONE, extra_ceiling=CEILING):
        print("self-check: a path-only move was treated as a new site", file=sys.stderr)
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
        ALLOWLIST_PATH.write_text(render(HEADER, set(found)), encoding="utf-8")
        print(f"count={len(set(found))}")
        return 0
    messages = check()
    if messages:
        print("\n".join(messages))
        return 1
    print(f"tool_call_keep_gate ok count={len(set(found))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
