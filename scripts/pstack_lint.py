#!/usr/bin/env python3
"""Stop the mistake classes agents keep repeating in this repo.

    python scripts/pstack_lint.py check              # live tree vs baseline (CI)
    python scripts/pstack_lint.py prove              # each kept rule fails on real past code
    python scripts/pstack_lint.py dump-baseline      # reprint the live sets (shrink only)

Existing cases are listed in pstack_baseline.json. A new one fails. A gone one fails
until it is dropped from the baseline (the set can only shrink).

Each finding names the file or function to use instead.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
BASE = Path(__file__).with_name("pstack_baseline.json")
PAST = ROOT / "scripts" / "lint_past"

_WATERMARK_FUNCS = frozenset(
    {
        "lookup_ingest_watermarks",
        "stamp_contributing_source_watermarks",
        "grouped_member_map",
    }
)
_COUNT_NAMES = frozenset(
    {"rows", "records", "items", "hits", "results", "values", "answers", "cells"}
)
_TOTAL_FN = re.compile(r"(total|tally|double_count|count_figure|sum_figure|figure_sum)", re.I)
_SQLITE_SQL = re.compile(
    r"GROUP_CONCAT|JULIANDAY|AUTOINCREMENT|datetime\(\s*['\"]now['\"]\s*\)"
    r"|strftime\s*\(\s*['\"]%",
    re.I,
)
_SUM_TWICE = re.compile(
    r"SUM\s*\(\s*([A-Za-z_][\w.]*)\s*\)\s*\+\s*SUM\s*\(\s*\1\s*\)",
    re.I,
)
_SKIP_DIR = {
    "/scripts/lint_past/",
    "/tests/lint_past/",
    "/.venv/",
    "/__pycache__/",
    "/build/",
    "/dist/",
    "/attic/",
    "/packages/cortex_client/cortex_client/generated/",
}
_SQLITE_SKIP = {
    "mysql_dialect.py",
    "minidev_gold.py",
}


def _posix(p: Path, repo: Path) -> str:
    return p.resolve().relative_to(repo.resolve()).as_posix()


def _py_files(repo: Path, under: str = "") -> list[Path]:
    root = repo / under if under else repo
    if not root.is_dir():
        return []
    out = []
    for f in root.rglob("*.py"):
        posix = f.as_posix().replace("\\", "/")
        if any(s in posix for s in _SKIP_DIR):
            continue
        out.append(f)
    return out


def _parse(path: Path) -> ast.AST | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError):
        return None


def _call_name(n: ast.Call) -> str | None:
    if isinstance(n.func, ast.Name):
        return n.func.id
    if isinstance(n.func, ast.Attribute):
        return n.func.attr
    return None


def _rel_or_str(f: Path, repo: Path) -> str:
    try:
        return _posix(f, repo)
    except ValueError:
        return str(f)


def _scan(repo: Path, under: str, check, files: list[Path] | None = None) -> list[str]:
    hits = []
    for f in files or _py_files(repo, under=under):
        tree = _parse(f)
        if tree is None:
            continue
        hits.extend(check(tree, _rel_or_str(f, repo)))
    return hits


def _missing_path_kw(tree: ast.AST, path: str) -> list[str]:
    hits = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = _call_name(n)
        if name not in _WATERMARK_FUNCS:
            continue
        if any(k.arg == "path" for k in n.keywords):
            continue
        hits.append(
            f"{path}:{n.lineno}: {name}() is missing path=. "
            f"Pass path=warehouse_path() (or the Space warehouse Path) so the "
            f"ingest registry is not read from the process default file."
        )
    return hits


def check_watermarks_no_path(repo: Path, files: list[Path] | None = None) -> list[str]:
    if files is not None:
        return _scan(repo, "", _missing_path_kw, files)
    return _scan(repo, "packages", _missing_path_kw) + _scan(repo, "apps", _missing_path_kw)


def _is_import_error(h: ast.ExceptHandler) -> bool:
    t = h.type
    if t is None:
        return False
    if isinstance(t, ast.Name) and t.id == "ImportError":
        return True
    if isinstance(t, ast.Tuple):
        return any(isinstance(x, ast.Name) and x.id == "ImportError" for x in t.elts)
    return False


def _imports_pptx(stmts: list[ast.stmt]) -> bool:
    for n in stmts:
        for c in ast.walk(n):
            if isinstance(c, ast.Import):
                if any(a.name == "pptx" or a.name.startswith("pptx.") for a in c.names):
                    return True
            if isinstance(c, ast.ImportFrom) and (c.module or "").split(".", 1)[0] == "pptx":
                return True
    return False


def _pptx_optional(tree: ast.AST, path: str) -> list[str]:
    hits = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Try):
            continue
        if not any(_is_import_error(h) for h in n.handlers):
            continue
        if not _imports_pptx(n.body):
            continue
        hits.append(
            f"{path}:{n.lineno}: python-pptx is caught as optional (ImportError). "
            f"Declare python-pptx on the package that imports it and import it "
            f"directly. A missing extra used to skip the deck the customer asked for."
        )
    return hits


def check_pptx_optional_import(repo: Path, files: list[Path] | None = None) -> list[str]:
    if files is not None:
        return _scan(repo, "", _pptx_optional, files)
    return _scan(repo, "packages", _pptx_optional) + _scan(repo, "apps", _pptx_optional)


def _pkg_imports_pptx(pkg: Path) -> bool:
    for f in pkg.rglob("*.py"):
        tree = _parse(f)
        if tree is None:
            continue
        if _imports_pptx(list(tree.body)):
            return True
    return False


def _has_pptx_dep(data: dict) -> bool:
    deps = data.get("project", {}).get("dependencies") or []
    names = (str(d).split(">")[0].split("=")[0].split("[")[0].strip() for d in deps)
    return any(name == "python-pptx" for name in names)


def check_pptx_not_required(repo: Path) -> bool:
    """True when a package that imports pptx does not list python-pptx as required."""
    root = repo / "packages"
    if not root.is_dir():
        return False
    for pyproject in sorted(root.glob("*/pyproject.toml")):
        pkg = pyproject.parent
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if _pkg_imports_pptx(pkg) and not _has_pptx_dep(data):
            return True
    return False


def _sqlite_skip(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if name in _SQLITE_SKIP:
        return True
    return "/drivers/" in path.replace("\\", "/")


def _parents(tree: ast.AST) -> dict[int, ast.AST]:
    out: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            out[id(child)] = parent
    return out


def _is_dialect_sqlite(test: ast.expr) -> bool:
    if not isinstance(test, ast.Compare) or len(test.ops) != 1:
        return False
    if not isinstance(test.ops[0], ast.Eq):
        return False
    bits = [test.left, test.comparators[0]]
    names = {x.id for x in bits if isinstance(x, ast.Name)}
    consts = {x.value for x in bits if isinstance(x, ast.Constant)}
    return "dialect" in names and "sqlite" in consts


def _in_sqlite_dialect_branch(node: ast.AST, parents: dict[int, ast.AST]) -> bool:
    cur: ast.AST | None = node
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        cur = parents.get(id(cur))
        if isinstance(cur, ast.If) and _is_dialect_sqlite(cur.test):
            return True
    return False


def _sqlite_on_duckdb(tree: ast.AST, path: str) -> list[str]:
    if _sqlite_skip(path):
        return []
    parents = _parents(tree)
    hits = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Constant) or not isinstance(n.value, str):
            continue
        if not _SQLITE_SQL.search(n.value):
            continue
        if _in_sqlite_dialect_branch(n, parents):
            continue
        hits.append(
            f"{path}:{n.lineno}: SQLite-only SQL in a DuckDB serving module. "
            f"Use SERVING_DIALECT (DuckDB): STRING_AGG not GROUP_CONCAT, "
            f"strftime(ts, format) not strftime(format, ts), now() not datetime('now')."
        )
    return hits


def check_sqlite_on_duckdb(repo: Path, files: list[Path] | None = None) -> list[str]:
    if files is not None:
        return _scan(repo, "", _sqlite_on_duckdb, files)
    return _scan(repo, "packages/executor/dms_executor", _sqlite_on_duckdb)


def _docstring_constants(tree: ast.AST) -> set[int]:
    skip: set[int] = set()

    def take(body: list[ast.stmt]) -> None:
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            skip.add(id(body[0].value))

    if isinstance(tree, ast.Module):
        take(tree.body)
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            take(n.body)
    return skip


def _double_count(tree: ast.AST, path: str) -> list[str]:
    docs = _docstring_constants(tree)
    hits = []
    for n in ast.walk(tree):
        if (
            isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and id(n) not in docs
            and _SUM_TWICE.search(n.value)
        ):
            hits.append(
                f"{path}:{n.lineno}: SUM(col)+SUM(col) counts that figure twice. "
                f"Write one SUM, or refuse via parse_coverage kind 'twice'."
            )
        if isinstance(n, ast.FunctionDef) and _TOTAL_FN.search(n.name):
            for c in ast.walk(n):
                if (
                    isinstance(c, ast.BinOp)
                    and isinstance(c.op, ast.Add)
                    and isinstance(c.left, ast.Name)
                    and isinstance(c.right, ast.Name)
                    and c.left.id == c.right.id
                ):
                    hits.append(
                        f"{path}:{c.lineno}: {n.name} adds {c.left.id} to itself. "
                        f"That counts the figure twice. Use the value once, or refuse."
                    )
    return hits


def check_double_count_total(repo: Path, files: list[Path] | None = None) -> list[str]:
    if files is not None:
        return _scan(repo, "", _double_count, files)
    return _scan(repo, "packages", _double_count) + _scan(repo, "apps", _double_count)


def _len_name(n: ast.expr) -> str | None:
    if not isinstance(n, ast.Call):
        return None
    if not (isinstance(n.func, ast.Name) and n.func.id == "len" and n.args):
        return None
    arg = n.args[0]
    if isinstance(arg, ast.Name):
        return arg.id
    return None


def _empty_count(tree: ast.AST, path: str) -> list[str]:
    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.BoolOp) and isinstance(n.op, ast.Or) and len(n.values) == 2:
            left, right = n.values
            name = _len_name(left)
            if (
                name in _COUNT_NAMES
                and isinstance(right, ast.Constant)
                and right.value == 1
            ):
                hits.append(
                    f"{path}:{n.lineno}: len({name}) or 1 counts a record when "
                    f"there is nothing to count. Use len({name}) (0 when empty)."
                )
    return hits


def check_empty_count(repo: Path, files: list[Path] | None = None) -> list[str]:
    if files is not None:
        return _scan(repo, "", _empty_count, files)
    return _scan(repo, "packages", _empty_count) + _scan(repo, "apps", _empty_count)


def _const_true(n: ast.expr) -> bool:
    return isinstance(n, ast.Constant) and n.value is True


def _skip_call(n: ast.Call) -> bool:
    name = _call_name(n)
    if name == "skip":
        if not n.args and not n.keywords:
            return True
        if n.args and _const_true(n.args[0]):
            return True
        return False
    if name == "skipif":
        if n.args and _const_true(n.args[0]):
            return True
        for k in n.keywords:
            if k.arg in {"condition", None} and _const_true(k.value):
                return True
    return False


def _skip_true(tree: ast.AST, path: str) -> list[str]:
    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _skip_call(n):
            hits.append(
                f"{path}:{n.lineno}: unconditional pytest skip. Use skipif on a "
                f"real condition, or delete the test. Do not skip(True)."
            )
        if isinstance(n, ast.Assign):
            if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets):
                continue
            val = n.value
            if isinstance(val, ast.Call) and _call_name(val) == "skip":
                hits.append(
                    f"{path}:{n.lineno}: pytestmark = pytest.mark.skip skips the file. "
                    f"Use skipif on a real condition, or delete the tests."
                )
    return hits


def check_skip_true(repo: Path, files: list[Path] | None = None) -> list[str]:
    if files is not None:
        return _scan(repo, "", _skip_true, files)
    return _scan(repo, "tests", _skip_true)


def _badge_value(n: ast.expr) -> str | None:
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return n.value
    return None


def _abstain_green(tree: ast.AST, path: str) -> list[str]:
    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Dict):
            keys: dict[str, ast.expr] = {}
            for k, v in zip(n.keys, n.values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    keys[k.value] = v
            if "abstained" in keys and "badge" in keys:
                ab = keys["abstained"]
                badge = _badge_value(keys["badge"])
                if (
                    isinstance(ab, ast.Constant)
                    and ab.value is True
                    and badge is not None
                    and badge != "ABSTAIN"
                ):
                    hits.append(
                        f"{path}:{n.lineno}: abstained=True with badge {badge!r}. "
                        f"Set badge='ABSTAIN' (build_answer_envelope does this) so a "
                        f"green badge never rides abstention prose."
                    )
        if isinstance(n, ast.Call):
            kw = {k.arg: k.value for k in n.keywords if k.arg}
            if "abstained" in kw and "badge" in kw:
                ab = kw["abstained"]
                badge = _badge_value(kw["badge"])
                if (
                    isinstance(ab, ast.Constant)
                    and ab.value is True
                    and badge is not None
                    and badge != "ABSTAIN"
                ):
                    hits.append(
                        f"{path}:{n.lineno}: call sets abstained=True with badge {badge!r}. "
                        f"Pass badge='ABSTAIN'."
                    )
    return hits


def check_abstain_green_badge(repo: Path, files: list[Path] | None = None) -> list[str]:
    if files is not None:
        return _scan(repo, "", _abstain_green, files)
    return _scan(repo, "packages", _abstain_green) + _scan(repo, "apps", _abstain_green)


def live_sets(repo: Path) -> dict:
    """The sets the baseline stores: paths, not full messages."""
    return {
        "watermarks-no-path": sorted({m.split(":", 1)[0] for m in check_watermarks_no_path(repo)}),
        "pptx-optional-import": sorted(
            {m.split(":", 1)[0] for m in check_pptx_optional_import(repo)}
        ),
        "pptx-not-required": check_pptx_not_required(repo),
        "sqlite-on-duckdb": sorted({m.split(":", 1)[0] for m in check_sqlite_on_duckdb(repo)}),
        "double-count-total": sorted({m.split(":", 1)[0] for m in check_double_count_total(repo)}),
        "empty-count": sorted({m.split(":", 1)[0] for m in check_empty_count(repo)}),
        "skip-true": sorted({m.split(":", 1)[0] for m in check_skip_true(repo)}),
        "abstain-green-badge": sorted(
            {m.split(":", 1)[0] for m in check_abstain_green_badge(repo)}
        ),
    }


def _gone(now: list, old: list) -> list:
    return [x for x in old if x not in now]


def _shrink_msg(kind: str, name: str) -> str:
    return (
        f"pstack_baseline.json {kind} {name} is gone. Drop it from the baseline. "
        f"The set can only shrink."
    )


def _new_path_msg(kind: str, path: str, how: str) -> str:
    return f"{path}: new {kind}. {how}"


_HOW = {
    "watermarks-no-path": "Pass path=warehouse_path() (or the Space warehouse).",
    "pptx-optional-import": "Import pptx directly; declare python-pptx on the package.",
    "sqlite-on-duckdb": "Write DuckDB SQL (SERVING_DIALECT), not SQLite.",
    "double-count-total": "Do not add a figure to itself; refuse via parse_coverage.",
    "empty-count": "Do not count an empty record as 1 or unread cells as 0.",
    "skip-true": "Do not skip(True). Use skipif on a real condition.",
    "abstain-green-badge": "Set badge='ABSTAIN' when abstained is True.",
}


def gate(repo: Path, baseline: dict) -> list[str]:
    now = live_sets(repo)
    bad: list[str] = []
    for kind in (
        "watermarks-no-path",
        "pptx-optional-import",
        "sqlite-on-duckdb",
        "double-count-total",
        "empty-count",
        "skip-true",
        "abstain-green-badge",
    ):
        old = baseline.get(kind) or []
        for path in [x for x in now[kind] if x not in old]:
            bad.append(_new_path_msg(kind, path, _HOW[kind]))
        for path in _gone(now[kind], old):
            bad.append(_shrink_msg(kind, path))
    was = bool(baseline.get("pptx-not-required", True))
    is_off = bool(now["pptx-not-required"])
    if was and not is_off:
        bad.append(
            "pstack_baseline.json pptx-not-required is now required. Set it to false. "
            "The baseline can only shrink."
        )
    if (not was) and is_off:
        bad.append(
            "python-pptx was a required dep of the package that imports it and is now "
            "optional. Put it back on that package's dependencies."
        )
    return bad


def prove(repo: Path) -> list[str]:
    """Each kept rule must fail on real past code and pass on the real fix shape."""
    bad: list[str] = []
    past = repo / "scripts" / "lint_past"

    w = past / "watermarks_no_path.py"
    if not w.is_file():
        bad.append("prove: missing fixture scripts/lint_past/watermarks_no_path.py")
    else:
        hits = check_watermarks_no_path(repo, [w])
        if len(hits) < 2:
            bad.append(
                "prove: watermarks-no-path did not fail on lookup_ingest_watermarks() "
                "without path= (envelope.py past shape)."
            )
        fix = ast.parse("lookup_ingest_watermarks(path=warehouse_path())\n")
        if _missing_path_kw(fix, "fix.py"):
            bad.append("prove: watermarks-no-path flags path=warehouse_path(), which is the fix")

    p = past / "pptx_optional.py"
    if not p.is_file():
        bad.append("prove: missing fixture scripts/lint_past/pptx_optional.py")
    else:
        hits = check_pptx_optional_import(repo, [p])
        if not hits:
            bad.append("prove: pptx-optional-import did not fail on ImportError around pptx")
        fix = ast.parse("from pptx import Presentation\n")
        if _pptx_optional(fix, "fix.py"):
            bad.append("prove: pptx-optional-import flags a direct pptx import")

    s = past / "sqlite_on_duckdb.py"
    if not s.is_file():
        bad.append("prove: missing fixture scripts/lint_past/sqlite_on_duckdb.py")
    else:
        hits = check_sqlite_on_duckdb(repo, [s])
        if not hits:
            bad.append("prove: sqlite-on-duckdb did not fail on GROUP_CONCAT / strftime('%Y'")
        fix = ast.parse('SQL = "SELECT STRING_AGG(x, \',\') FROM t"\n')
        if _sqlite_on_duckdb(fix, "fix.py"):
            bad.append("prove: sqlite-on-duckdb flags STRING_AGG, which is DuckDB")

    d = past / "double_count_total.py"
    if not d.is_file():
        bad.append("prove: missing fixture scripts/lint_past/double_count_total.py")
    else:
        hits = check_double_count_total(repo, [d])
        if len(hits) < 2:
            bad.append("prove: double-count-total did not fail on amount+amount / SUM(x)+SUM(x)")
        fix = ast.parse("def total_of(amount):\n    return amount\n")
        if _double_count(fix, "fix.py"):
            bad.append("prove: double-count-total flags a single use of amount")

    e = past / "empty_count.py"
    if not e.is_file():
        bad.append("prove: missing fixture scripts/lint_past/empty_count.py")
    else:
        hits = check_empty_count(repo, [e])
        if not hits:
            bad.append("prove: empty-count did not fail on len(rows) or 1")
        fix = ast.parse("n = len(rows)\n")
        if _empty_count(fix, "fix.py"):
            bad.append("prove: empty-count flags len(rows), which is the fix")

    sk = past / "skip_true.py"
    if not sk.is_file():
        bad.append("prove: missing fixture scripts/lint_past/skip_true.py")
    else:
        hits = check_skip_true(repo, [sk])
        if not hits:
            bad.append("prove: skip-true did not fail on pytest.mark.skipif(True)")
        fix = ast.parse(
            "import pytest\n"
            "@pytest.mark.skipif(os.name != 'posix', reason='posix')\n"
            "def t():\n    return\n"
        )
        if _skip_true(fix, "fix.py"):
            bad.append("prove: skip-true flags a conditional skipif")

    a = past / "abstain_green.py"
    if not a.is_file():
        bad.append("prove: missing fixture scripts/lint_past/abstain_green.py")
    else:
        hits = check_abstain_green_badge(repo, [a])
        if not hits:
            bad.append("prove: abstain-green-badge did not fail on abstained=True + green badge")
        fix = ast.parse("{'abstained': True, 'badge': 'ABSTAIN'}\n")
        if _abstain_green(fix, "fix.py"):
            bad.append("prove: abstain-green-badge flags badge='ABSTAIN', which is the fix")

    mini = past / "pptx-not-required"
    if mini.is_dir() and not check_pptx_not_required(mini):
        bad.append(
            "prove: pptx-not-required did not fail on a package that imports pptx "
            "without listing python-pptx"
        )

    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=ROOT)
    ap.add_argument("cmd", choices=("check", "prove", "dump-baseline"))
    args = ap.parse_args(argv)
    repo = args.repo.resolve()
    if args.cmd == "dump-baseline":
        print(json.dumps(live_sets(repo), indent=2))
        return 0
    if args.cmd == "prove":
        bad = prove(repo)
        print("\n".join(bad) if bad else "ok prove")
        return 1 if bad else 0
    baseline = json.loads(BASE.read_text(encoding="utf-8"))
    bad = gate(repo, baseline)
    print("\n".join(bad) if bad else f"ok {len(live_sets(repo))} sets")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
