"""Flag tool_calls dicts rebuilt without extra_content. SHARED_RULES 5.

A dict with ``id`` and a nested ``function.arguments`` (or a local name bound
to that shape) that does not keep ``extra_content`` from the original call
drops provider signatures (Gemini thought_signature). The parse shape
``{id, name, args}`` used by ``plain_path._tool_calls`` is the same drop.

Only a rebuild or parse of an existing call is a hit: ``id`` or function
fields are read from another call object (``call["id"]``, ``call.get("id")``,
``fn.get("name")``). A call built from scratch with a literal or generated
id is not. Existing sites are `tool_call_keep_allowlist.txt`. That file may
only shrink. ``--dump`` rewrites the allowlist only. It does not touch the
ceiling.

    python scripts/verify/tool_call_keep_gate.py --check
    python scripts/verify/tool_call_keep_gate.py --self-check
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
    "# Do not add a key. A listed site gone from the code is a warning, not a fail.\n"
    "# Remove a line when that rebuild is deleted or keeps extra_content.\n"
    "# Identity is path + qualname + snippet. A file move is allowed only when\n"
    "# the old path is gone. A copied site is a new site.\n"
    "# Columns: path, qualname, snippet.\n"
)
SCAN_ROOTS = ("packages", "apps", "tools")
CALL_FIELD_KEYS = frozenset({"id", "name", "function", "args", "arguments", "extra_content"})
CALL_OBJECT_KEYS = frozenset({"function", "tool_calls"})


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


def _is_extra_content_read(node: ast.AST) -> bool:
    """True when node reads extra_content off a call object."""
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return node.slice.value == "extra_content"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr == "get" and node.args:
            arg0 = node.args[0]
            if isinstance(arg0, ast.Constant) and arg0.value == "extra_content":
                return True
        return any(_is_extra_content_read(arg) for arg in node.args)
    if isinstance(node, ast.IfExp):
        return _is_extra_content_read(node.body) or _is_extra_content_read(node.orelse)
    if isinstance(node, ast.BoolOp):
        return any(_is_extra_content_read(elt) for elt in node.values)
    if isinstance(node, ast.BinOp):
        return _is_extra_content_read(node.left) or _is_extra_content_read(node.right)
    return False


def _keeps_extra(node: ast.Dict, extra_names: set[str]) -> bool:
    """Keep when extra_content is copied, even under another key (beside)."""
    for key, value in zip(node.keys, node.values, strict=False):
        if value is None:
            continue
        if isinstance(key, ast.Constant) and key.value == "extra_content":
            if _extra_from_original(value):
                return True
        if _is_extra_content_read(value):
            return True
        if isinstance(value, ast.Name) and value.id in extra_names:
            return True
        if isinstance(value, ast.Dict) and _keeps_extra(value, extra_names):
            return True
    return False


def _field_read(node: ast.AST, sources: set[str], keys: frozenset[str]) -> bool:
    """True when node is source[key] or source.get(key) for a tracked call object."""
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        sl = node.slice
        return node.value.id in sources and isinstance(sl, ast.Constant) and sl.value in keys
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr != "get" or not isinstance(node.func.value, ast.Name):
            return False
        if node.func.value.id not in sources or not node.args:
            return False
        arg0 = node.args[0]
        return isinstance(arg0, ast.Constant) and arg0.value in keys
    return False


def _contains_field_read(
    node: ast.AST,
    sources: set[str],
    keys: frozenset[str],
    field_names: set[str] | None = None,
) -> bool:
    names = field_names or set()
    if isinstance(node, ast.Name) and node.id in names:
        return True
    if _field_read(node, sources, keys):
        return True
    if isinstance(node, ast.Call):
        return any(
            _contains_field_read(arg, sources, keys, names) for arg in node.args
        )
    if isinstance(node, ast.BoolOp):
        return any(
            _contains_field_read(elt, sources, keys, names) for elt in node.values
        )
    if isinstance(node, ast.BinOp):
        return _contains_field_read(
            node.left, sources, keys, names
        ) or _contains_field_read(node.right, sources, keys, names)
    if isinstance(node, ast.UnaryOp):
        return _contains_field_read(node.operand, sources, keys, names)
    if isinstance(node, ast.IfExp):
        return (
            _contains_field_read(node.body, sources, keys, names)
            or _contains_field_read(node.orelse, sources, keys, names)
            or _contains_field_read(node.test, sources, keys, names)
        )
    if isinstance(node, ast.JoinedStr):
        return any(
            _contains_field_read(part.value, sources, keys, names)
            for part in node.values
            if isinstance(part, ast.FormattedValue)
        )
    return False


def _from_existing_call(
    node: ast.Dict, sources: set[str], field_names: set[str]
) -> bool:
    """id or function fields are read from another call object.

    A Name bound from ``source["id"]`` / ``source.get("name")`` counts.
    A Name used as a value that was not bound that way (``{"sql": sql}``)
    does not.
    """
    for value in node.values:
        if value is None:
            continue
        if _contains_field_read(value, sources, CALL_FIELD_KEYS, field_names):
            return True
        if isinstance(value, ast.Dict) and _from_existing_call(
            value, sources, field_names
        ):
            return True
    return False


def _assign_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, ast.Tuple):
        names: list[str] = []
        for elt in target.elts:
            names.extend(_assign_names(elt))
        return names
    return []


def hits_in_source(source: str, rel: str = "planted.py") -> list[str]:
    tree = ast.parse(source)
    keys: list[str] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.qual: list[str] = []
            self.fn_dicts: set[str] = set()
            self.sources: set[str] = set()
            self.field_names: set[str] = set()
            self.extra_names: set[str] = set()

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            prev_fn, prev_src = self.fn_dicts, self.sources
            prev_fields, prev_extra = self.field_names, self.extra_names
            self.fn_dicts = set(prev_fn)
            self.sources = set(prev_src)
            self.field_names = set(prev_fields)
            self.extra_names = set(prev_extra)
            for arg in node.args.args:
                self.sources.add(arg.arg)
            for arg in node.args.kwonlyargs:
                self.sources.add(arg.arg)
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()
            self.fn_dicts, self.sources = prev_fn, prev_src
            self.field_names, self.extra_names = prev_fields, prev_extra

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.qual.append(node.name)
            self.generic_visit(node)
            self.qual.pop()

        def _bind_object(self, target: ast.AST, value: ast.AST) -> None:
            if _contains_field_read(
                value, self.sources, CALL_OBJECT_KEYS, self.field_names
            ):
                for name in _assign_names(target):
                    self.sources.add(name)
            if _contains_field_read(
                value, self.sources, CALL_FIELD_KEYS, self.field_names
            ):
                for name in _assign_names(target):
                    self.field_names.add(name)
            if _contains_field_read(
                value, self.sources, frozenset({"extra_content"}), self.extra_names
            ) or _is_extra_content_read(value):
                for name in _assign_names(target):
                    self.extra_names.add(name)
            if _dict_has_arguments(value):
                for name in _assign_names(target):
                    self.fn_dicts.add(name)

        def visit_Assign(self, node: ast.Assign) -> None:
            for target in node.targets:
                self._bind_object(target, node.value)
            self.generic_visit(node)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            if node.value is not None:
                self._bind_object(node.target, node.value)
            self.generic_visit(node)

        def visit_For(self, node: ast.For) -> None:
            prev = self.sources
            prev_fields, prev_extra = self.field_names, self.extra_names
            self.sources = set(prev)
            self.field_names = set(prev_fields)
            self.extra_names = set(prev_extra)
            for name in _assign_names(node.target):
                self.sources.add(name)
            self.generic_visit(node)
            self.sources = prev
            self.field_names, self.extra_names = prev_fields, prev_extra

        def visit_ListComp(self, node: ast.ListComp) -> None:
            self._visit_comp(node.elt, node.generators)

        def visit_SetComp(self, node: ast.SetComp) -> None:
            self._visit_comp(node.elt, node.generators)

        def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
            self._visit_comp(node.elt, node.generators)

        def _visit_comp(self, elt: ast.AST, generators: list[ast.comprehension]) -> None:
            prev = self.sources
            prev_fields, prev_extra = self.field_names, self.extra_names
            self.sources = set(prev)
            self.field_names = set(prev_fields)
            self.extra_names = set(prev_extra)
            for gen in generators:
                for name in _assign_names(gen.target):
                    self.sources.add(name)
                self.visit(gen.iter)
                for iff in gen.ifs:
                    self.visit(iff)
            self.visit(elt)
            self.sources = prev
            self.field_names, self.extra_names = prev_fields, prev_extra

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
            if _keeps_extra(node, self.extra_names):
                return False
            if _has_star(node):
                return False
            return _from_existing_call(node, self.sources, self.field_names)

        def _is_parse_shape(self, node: ast.Dict) -> bool:
            keys_found = _str_keys(node)
            if "id" not in keys_found or "name" not in keys_found:
                return False
            if "args" not in keys_found and "arguments" not in keys_found:
                return False
            if _keeps_extra(node, self.extra_names):
                return False
            if _has_star(node):
                return False
            return _from_existing_call(node, self.sources, self.field_names)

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
    failures, gone = classify(
        found, allow, ceiling, new=NEW, gone=GONE, extra_ceiling=CEILING
    )
    for msg in gone:
        emit_warning(msg)
    return failures


def _self_check() -> int:
    bad = '''
def _assistant_message(calls):
    for call in calls:
        return {
            "id": call["id"],
            "type": "function",
            "function": {"name": call["name"], "arguments": "{}"},
        }

def _tool_calls(reply):
    for call in reply.get("tool_calls") or []:
        fn = call.get("function")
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

def parse_cli_output(raw, tools):
    for index, call in enumerate(calls):
        call_id = str(call.get("id") or f"call_{index + 1}")
        name = str(call.get("name") or "")
        args = call.get("arguments")
        shaped.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
        )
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

def _beside(call):
    return {
        "id": call["id"],
        "type": "function",
        "beside": call.get("extra_content"),
        "function": {"name": call["name"], "arguments": "{}"},
    }

def _schema():
    return {"type": "function", "function": {"name": "run_sql", "parameters": {}}}

def _space():
    return {"id": "space-finance", "name": "Finance"}

def run_plain(remembered):
    call = {"id": "picked", "name": "run_sql", "args": {"sql": remembered}}
    return call

def _tagged_calls(name, args, calls):
    return {"id": f"call_{len(calls) + 1}", "name": name, "arguments": args}

def _deterministic():
    return {
        "id": "call_det_ans",
        "name": "return_answer",
        "arguments": {"direct_answer": "none"},
    }

def _deterministic_turn(prompt):
    mapping = {}
    for q_key, sql in mapping.items():
        return {
            "id": "call_det_sql",
            "name": "run_sql",
            "arguments": {"sql": sql},
        }
'''
    bad_hits = hits_in_source(bad)
    if len(bad_hits) < 5:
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
