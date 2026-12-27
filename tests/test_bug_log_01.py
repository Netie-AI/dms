"""The shared bug_log.py checker fails on the old bad BUGS.md lines."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _mod():
    path = str(ROOT / "scripts")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module("bug_log")


def test_a_malformed_line_fails_check(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "BUGS.md").write_text(
        "# BUGS\n\n- [opened] 2026-12-27 x | no-tag | nope\n",
        encoding="utf-8",
    )
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 1


def test_a_missing_guard_file_fails_check(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: tests/no_such_guard_01.py] 2026-12-27 a.py:1 | gone | x\n",
        encoding="utf-8",
    )
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 1


def test_a_nodeid_is_not_a_file(tmp_path: Path) -> None:
    """Old DMS form `[fixed: path::node]` is not a file. The shared checker fails it."""
    bugs = _mod()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_conn_pool_01.py").write_text("def test_x():\n    return\n")
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: tests/test_conn_pool_01.py::_other_tests_do_not_pause_the_clock] "
        "2026-12-27 tests/test_conn_pool_01.py:1 | gc-pause-in-timed-test | x\n",
        encoding="utf-8",
    )
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 1


def test_a_file_guard_passes(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_export.py").write_text("def test_x():\n    return\n")
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: tests/test_export.py] 2026-12-27 src/export.py:88 | empty-input | done\n",
        encoding="utf-8",
    )
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 0


def test_fenced_examples_are_not_live(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "BUGS.md").write_text(
        "# BUGS\n\n```\n- [open] 2026-12-27 src/export.py:88 | empty-input | example\n"
        "- [#412] ...\n- [fixed: tests/missing.py] 2026-12-27 x | empty-input | example\n```\n",
        encoding="utf-8",
    )
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 0


def test_three_open_of_one_cause_is_due_not_an_error() -> None:
    bugs = _mod()
    text = "\n".join(
        f"- [open] 2026-12-27 loc{i} | same-cause | line {i}" for i in range(3)
    )
    parsed, problems = bugs.parse("# BUGS\n\n" + text + "\n")
    assert problems == []
    assert bugs.check(ROOT, parsed, problems) == []
    assert "same-cause" in bugs.due(parsed)
