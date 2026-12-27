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
    if "bug_log" in sys.modules:
        return importlib.reload(sys.modules["bug_log"])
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


def test_a_path_and_node_guard_passes(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_export.py").write_text(
        "def test_empty():\n    return\n",
        encoding="utf-8",
    )
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: tests/test_export.py::test_empty] 2026-12-27 src/export.py:88 "
        "| empty-input | done\n",
        encoding="utf-8",
    )
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 0


def test_a_missing_node_fails_check(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_export.py").write_text(
        "def test_empty():\n    return\n",
        encoding="utf-8",
    )
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: tests/test_export.py::test_missing] 2026-12-27 src/export.py:88 "
        "| empty-input | done\n",
        encoding="utf-8",
    )
    parsed, problems = bugs.parse((tmp_path / "BUGS.md").read_text(encoding="utf-8"))
    bad = bugs.check(tmp_path, parsed, problems)
    assert bad and "has no test_missing" in bad[0]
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


def test_a_noncanonical_list_line_fails_check(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "BUGS.md").write_text(
        "# BUGS\n\n- not the form, just a bullet\n",
        encoding="utf-8",
    )
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 1


def test_an_empty_guard_file_fails_check(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "empty.py").write_text("   \n", encoding="utf-8")
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: tests/empty.py] 2026-12-27 a.py:1 | gone | x\n",
        encoding="utf-8",
    )
    parsed, problems = bugs.parse((tmp_path / "BUGS.md").read_text(encoding="utf-8"))
    bad = bugs.check(tmp_path, parsed, problems)
    assert bad and "is empty" in bad[0]
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 1


def test_a_markdown_guard_fails_check(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "note.md").write_text("# note\n\nfixed it\n", encoding="utf-8")
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: docs/note.md] 2026-12-27 a.py:1 | gone | x\n",
        encoding="utf-8",
    )
    parsed, problems = bugs.parse((tmp_path / "BUGS.md").read_text(encoding="utf-8"))
    bad = bugs.check(tmp_path, parsed, problems)
    assert bad and "documentation" in bad[0]
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 1


def test_a_guard_outside_the_repo_fails_check(tmp_path: Path) -> None:
    bugs = _mod()
    (tmp_path / "BUGS.md").write_text(
        "- [fixed: ../secret.py] 2026-12-27 a.py:1 | gone | x\n",
        encoding="utf-8",
    )
    parsed, problems = bugs.parse((tmp_path / "BUGS.md").read_text(encoding="utf-8"))
    bad = bugs.check(tmp_path, parsed, problems)
    assert bad and "inside the repo" in bad[0]
    assert bugs.main(["--repo", str(tmp_path), "check"]) == 1


def test_live_bugs_md_check_is_green() -> None:
    bugs = _mod()
    assert bugs.main(["--repo", str(ROOT), "check"]) == 0
