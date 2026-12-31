"""BUGS.md, pstack lint and ruff: each kept check fails on a real past mistake."""
from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LINT = ROOT / "scripts" / "pstack_lint.py"
BUG = ROOT / "scripts" / "bug_log.py"
RUFF = ROOT / "scripts" / "ruff_gate.py"
PAST = ROOT / "scripts" / "lint_past"


def _lint():
    spec = importlib.util.spec_from_file_location("pstack_lint", LINT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _ruff():
    spec = importlib.util.spec_from_file_location("ruff_gate", RUFF)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _run(script: Path, *args, cwd=None):
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=cwd or ROOT,
        capture_output=True,
        text=True,
    )


def test_bug_log_check():
    r = _run(BUG, "check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip().startswith("ok ")


def test_pstack_lint_live_tree():
    r = _run(LINT, "check")
    assert r.returncode == 0, r.stdout + r.stderr


def test_pstack_prove_each_rule_fails_on_past_mistake():
    r = _run(LINT, "prove")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "ok prove" in r.stdout


def test_watermarks_no_path_past():
    P = _lint()
    hits = P.check_watermarks_no_path(ROOT, [PAST / "watermarks_no_path.py"])
    assert len(hits) >= 2, hits
    assert all("path=" in h for h in hits)
    fix = ast.parse("lookup_ingest_watermarks(path=warehouse_path())\n")
    assert P._missing_path_kw(fix, "fix.py") == []


def test_pptx_optional_import_past():
    P = _lint()
    hits = P.check_pptx_optional_import(ROOT, [PAST / "pptx_optional.py"])
    assert hits and "ImportError" in hits[0]
    fix = ast.parse("from pptx import Presentation\n")
    assert P._pptx_optional(fix, "fix.py") == []


def test_sqlite_on_duckdb_past():
    P = _lint()
    hits = P.check_sqlite_on_duckdb(ROOT, [PAST / "sqlite_on_duckdb.py"])
    assert hits, hits
    assert any("GROUP_CONCAT" in h or "strftime" in h or "SQLite" in h for h in hits)
    fix = ast.parse('SQL = "SELECT STRING_AGG(x, \',\') FROM t"\n')
    assert P._sqlite_on_duckdb(fix, "fix.py") == []


def test_double_count_total_past():
    P = _lint()
    hits = P.check_double_count_total(ROOT, [PAST / "double_count_total.py"])
    assert len(hits) >= 2, hits
    fix = ast.parse("def total_of(amount):\n    return amount\n")
    assert P._double_count(fix, "fix.py") == []


def test_empty_count_past():
    P = _lint()
    hits = P.check_empty_count(ROOT, [PAST / "empty_count.py"])
    assert hits and any("nothing to count" in h or "empty cell" in h for h in hits)
    fix = ast.parse("n = len(rows)\n")
    assert P._empty_count(fix, "fix.py") == []


def test_skip_true_past():
    P = _lint()
    hits = P.check_skip_true(ROOT, [PAST / "skip_true.py"])
    assert hits and "skip" in hits[0]
    fix = ast.parse(
        "import pytest\n"
        "@pytest.mark.skipif(os.name != 'posix', reason='posix')\n"
        "def t():\n    return\n"
    )
    assert P._skip_true(fix, "fix.py") == []


def test_abstain_green_badge_past():
    P = _lint()
    hits = P.check_abstain_green_badge(ROOT, [PAST / "abstain_green.py"])
    assert hits and "ABSTAIN" in hits[0]
    fix = ast.parse("{'abstained': True, 'badge': 'ABSTAIN'}\n")
    assert P._abstain_green(fix, "fix.py") == []


def test_pptx_not_required_past():
    P = _lint()
    assert P.check_pptx_not_required(PAST / "pptx-not-required")
    assert P.check_pptx_not_required(ROOT) is False


def test_pstack_gate_fails_when_baseline_stale():
    P = _lint()
    base = dict(P.live_sets(ROOT))
    base["watermarks-no-path"] = list(base["watermarks-no-path"]) + ["stale.py"]
    bad = P.gate(ROOT, base)
    assert any("stale.py" in m and "only shrink" in m for m in bad), bad


def _need_ruff():
    probe = subprocess.run(
        [sys.executable, "-m", "ruff", "--version"], capture_output=True, text=True
    )
    if probe.returncode != 0:
        pytest.skip("ruff is not installed")


def test_ruff_gate():
    _need_ruff()
    r = _run(RUFF)
    assert r.returncode == 0, r.stdout + r.stderr


def test_ruff_gate_fails_when_baseline_stale():
    _need_ruff()
    R = _ruff()
    now = R._run(ROOT)
    now_map = {R._key(p, c): n for (p, c), n in now.items()}
    inflated = dict(now_map)
    inflated["packages/executor/dms_executor/envelope.py E999"] = 3
    bad = R.gate(ROOT, inflated, now)
    assert any("E999" in m and "only shrink" in m for m in bad), bad
    gone = dict(now_map)
    gone["no_such_file.py F401"] = 1
    bad = R.gate(ROOT, gone, now)
    assert any("no_such_file.py" in m and "file is gone" in m for m in bad), bad
