"""Self-checks for the shared-rules gates, including old bad behaviour."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WALL_CLOCK_CEILING_SHA256 = (
    "4daef71ab6682c3559df32b2fb0eaf0b5bf7bc352d8dfedc4ed2e60576b2f87c"
)
WEAKEN_CEILING_SHA256 = (
    "2745f97b34c9823043eacee02680ab42774a663f2711347982e1da28f629055e"
)
TOOL_CALL_CEILING_SHA256 = (
    "0e3415320888db13136f2ee1488070ec99b1bf80546547131aac2b0c365b609b"
)


def _verify(name: str):
    path = str(ROOT / "scripts" / "verify")
    if path not in sys.path:
        sys.path.insert(0, path)
    if name in sys.modules:
        return importlib.reload(sys.modules[name])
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


def test_wall_clock_nested_map_helper_and_percentile() -> None:
    gate = _verify("wall_clock_assert_gate")
    source = """
import time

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
"""
    snippets = {snippet for _line, snippet in gate.hits_in_source(source)}
    assert "assert out[\"first_s\"] < 10" in snippets
    assert "assert slow < 3.0" in snippets
    assert "assert p95 < 2.0" in snippets


def test_wall_clock_helper_chained_subscript_attr_and_reversed() -> None:
    gate = _verify("wall_clock_assert_gate")
    source = """
import time

def _timed(fn):
    t0 = time.perf_counter()
    fn()
    return time.perf_counter() - t0

def test_helper():
    took = _timed(lambda: None)
    assert took < 1.0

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
"""
    snippets = {snippet for _line, snippet in gate.hits_in_source(source)}
    assert "assert took < 1.0" in snippets
    assert "assert 0.8 < elapsed < 2.2" in snippets
    assert "assert t[3] < CEILING" in snippets
    assert "assert time.monotonic() - started < sc.INDEX_BUILD_BUDGET_S" in snippets
    assert "assert 5 > elapsed" in snippets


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


def test_weaken_pytestmark_skipif_true_and_alias() -> None:
    gate = _verify("test_weaken_gate")
    source = """
import pytest
import sys

skip = pytest.mark.skip
pytestmark = pytest.mark.skip

@pytest.mark.skipif(True, reason="always")
def test_always():
    return

@skip
def test_alias():
    return

@pytest.mark.skipif(sys.platform == "win32", reason="env")
def test_env():
    return

def test_runtime():
    pytest.skip("postgres down")
"""
    hits = "\n".join(gate.hits_in_source(source))
    assert "pytest.mark.skip" in hits
    assert "test_always" in hits
    assert "test_alias" in hits
    assert "test_env" not in hits
    assert "test_runtime" not in hits


def test_weaken_param_marks_and_skipif_condition_true() -> None:
    gate = _verify("test_weaken_gate")
    source = """
import pytest

@pytest.mark.skipif(condition=True, reason="always")
def test_always():
    return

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
def test_rows(sql):
    return
"""
    hits = "\n".join(gate.hits_in_source(source))
    assert "test_always" in hits
    assert "test_rows" in hits
    assert "pytest.mark.skip" in hits
    assert "strict=True" not in hits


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


def test_tool_call_parse_shape_local_fn_and_none_extra() -> None:
    gate = _verify("tool_call_keep_gate")
    bad = """
def _tool_calls(reply):
    for call in reply.get("tool_calls") or []:
        fn = call.get("function")
        return {"id": call.get("id"), "name": fn.get("name"), "args": args}

def _local_fn(call):
    fn = {"name": call["name"], "arguments": "{}"}
    return {"id": call["id"], "function": fn}

def _none_extra(call):
    return {
        "id": call["id"],
        "extra_content": None,
        "function": {"name": call["name"], "arguments": "{}"},
    }
"""
    good = """
def _kept(call):
    return {
        "id": call["id"],
        "extra_content": call.get("extra_content"),
        "function": {"name": call["name"], "arguments": "{}"},
    }

def _star(call):
    return {**call, "id": call["id"], "function": {"name": "run_sql", "arguments": "{}"}}

def _space():
    return {"id": "space-finance", "name": "Finance"}
"""
    hits = "\n".join(gate.hits_in_source(bad))
    assert "_tool_calls" in hits
    assert "_local_fn" in hits
    assert "_none_extra" in hits
    assert gate.hits_in_source(good) == []


def test_a_from_scratch_call_is_not_flagged() -> None:
    gate = _verify("tool_call_keep_gate")
    source = """
def run_plain(remembered):
    call = {"id": "picked", "name": "run_sql", "args": {"sql": remembered}}
    return call

def _tagged_calls(name, args, calls):
    return {"id": f"call_{len(calls) + 1}", "name": name, "arguments": args}

def parse_cli_output(raw, tools):
    data = {}
    return {
        "id": str(data.get("id") or "call_1"),
        "name": data["name"],
        "arguments": data.get("arguments"),
    }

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
"""
    assert gate.hits_in_source(source) == []


def test_a_bound_id_from_an_existing_call_is_flagged() -> None:
    gate = _verify("tool_call_keep_gate")
    source = """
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
"""
    hits = "\n".join(gate.hits_in_source(source))
    assert "parse_cli_output" in hits
    assert "call_id" in hits


def test_extra_content_under_another_key_is_a_keep() -> None:
    gate = _verify("tool_call_keep_gate")
    source = """
def _beside(call):
    return {
        "id": call["id"],
        "type": "function",
        "beside": call.get("extra_content"),
        "function": {"name": call["name"], "arguments": "{}"},
    }
"""
    assert gate.hits_in_source(source) == []


def test_a_path_only_move_is_not_a_new_site() -> None:
    shrink = _verify("shrink_allowlist")
    found = {"tests/new/foo.py\ttest_flagged\tassert elapsed < 5.0"}
    allow = {"tests/old/foo.py\ttest_flagged\tassert elapsed < 5.0"}
    assert shrink.violations(found, allow, allow) == []


def test_a_copied_site_is_a_new_site() -> None:
    shrink = _verify("shrink_allowlist")
    found = {
        "tests/old/foo.py\ttest_flagged\tassert elapsed < 5.0",
        "tests/new/foo.py\ttest_flagged\tassert elapsed < 5.0",
    }
    allow = {"tests/old/foo.py\ttest_flagged\tassert elapsed < 5.0"}
    messages = shrink.violations(found, allow, allow)
    assert any("tests/new/foo.py" in item and "new site" in item for item in messages)


def test_two_sites_sharing_one_identity_fail() -> None:
    shrink = _verify("shrink_allowlist")
    key = "tests/a.py\ttest_x\tassert elapsed < 1.0"
    messages = shrink.violations([key, key], {key}, {key})
    assert any("two sites share one identity" in item for item in messages)


def test_a_gone_allowlist_line_is_a_warning_not_a_fail(
    capsys, monkeypatch
) -> None:
    shrink = _verify("shrink_allowlist")
    site = "tests/old.py\ttest_x\tassert elapsed < 1.0"
    failures, gone = shrink.classify(set(), {site}, {site})
    assert failures == []
    assert any("gone from the code" in item and site in item for item in gone)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    for msg in gone:
        shrink.emit_warning(msg)
    err = capsys.readouterr().err
    assert "gone from the code" in err
    assert "::warning::" in err
    assert site in err


def test_ceilings_are_pinned() -> None:
    wall = _verify("wall_clock_assert_gate")
    weaken = _verify("test_weaken_gate")
    tool = _verify("tool_call_keep_gate")
    assert wall.ceiling_sha256(wall.CEILING_PATH.read_text(encoding="utf-8")) == (
        WALL_CLOCK_CEILING_SHA256
    )
    assert weaken.ceiling_sha256(weaken.CEILING_PATH.read_text(encoding="utf-8")) == (
        WEAKEN_CEILING_SHA256
    )
    assert tool.ceiling_sha256(tool.CEILING_PATH.read_text(encoding="utf-8")) == (
        TOOL_CALL_CEILING_SHA256
    )


def test_dump_does_not_rewrite_the_ceiling(tmp_path: Path, monkeypatch) -> None:
    gate = _verify("wall_clock_assert_gate")
    monkeypatch.setattr(gate, "ALLOWLIST_PATH", tmp_path / "allow.txt")
    ceiling = tmp_path / "ceiling"
    ceiling.write_text("PINNED\n", encoding="utf-8")
    monkeypatch.setattr(gate, "CEILING_PATH", ceiling)
    monkeypatch.setattr(gate, "scan_tests", lambda root=None: [])
    assert gate.main(["--dump"]) == 0
    assert ceiling.read_text(encoding="utf-8") == "PINNED\n"
    assert (tmp_path / "allow.txt").is_file()
