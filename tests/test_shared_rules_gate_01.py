"""Self-checks for the shared-rules gates, including old bad behaviour."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _verify(name: str):
    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    return importlib.import_module(name)


def test_index_covers_every_shared_rule() -> None:
    index = _verify("shared_rules_index")
    assert index.check(ROOT) == []


def test_wall_clock_self_check_and_a_new_assert_fails() -> None:
    gate = _verify("wall_clock_assert_gate")
    assert gate.main(["--self-check"]) == 0
    planted = {"tests/planted.py\ttest_flagged\tassert elapsed < 5.0"}
    messages = _verify("shrink_allowlist").violations(
        planted, set(), set(), new=gate.NEW, gone=gate.GONE, extra_ceiling=gate.CEILING
    )
    assert any("Remove the assert" in item for item in messages)
    assert any("Do not add a line" in item for item in messages)


def test_weaken_self_check_and_a_new_skip_fails() -> None:
    gate = _verify("test_weaken_gate")
    assert gate.main(["--self-check"]) == 0
    planted = gate.hits_in_source(
        "import pytest\n@pytest.mark.skip\ndef test_x():\n    return\n"
    )
    assert planted
    messages = _verify("shrink_allowlist").violations(
        planted, set(), set(), new=gate.NEW, gone=gate.GONE, extra_ceiling=gate.CEILING
    )
    assert any("strict=True" in item or "skipif" in item for item in messages)
    assert any("Do not add a line" in item for item in messages)


def test_tool_call_keep_self_check_and_a_drop_fails() -> None:
    gate = _verify("tool_call_keep_gate")
    assert gate.main(["--self-check"]) == 0
    planted = gate.hits_in_source(
        "def f(call):\n"
        "    return {'id': call['id'], 'function': {'name': 'run_sql', 'arguments': '{}'}}\n"
    )
    assert planted
    messages = _verify("shrink_allowlist").violations(
        planted, set(), set(), new=gate.NEW, gone=gate.GONE, extra_ceiling=gate.CEILING
    )
    assert any("extra_content" in item for item in messages)
    assert any("Do not add a line" in item for item in messages)


def test_a_file_move_is_not_a_new_site() -> None:
    shrink = _verify("shrink_allowlist")
    found = {"tests/new/foo.py\ttest_flagged\tassert elapsed < 5.0"}
    allow = {"tests/old/foo.py\ttest_flagged\tassert elapsed < 5.0"}
    assert shrink.violations(found, allow, allow) == []
