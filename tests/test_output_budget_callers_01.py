"""F-TBD-89: every reasoning-role caller that answers in JSON binds an output budget.

Lane B's audit: the judge (qualifier_ai), loop_call, join_repair,
compile_honour and the arbiter's shape check (shape_check) all sent no
``max_tokens``, so OpenVault held its default of 1024 and a reasoning model's
JSON came back cut (live F4/W1, finish_reason=length). Each now binds
``JSON_REPLY_BUDGET`` with ``output_budget`` around its transport, injected or
default, and ``post_chat`` sends it. The judge's answer-path effect is asserted
on ``POST /v1/chat/ask`` in ``test_judge_tokens_01``. This file pins the
wiring of the other four, and greps the five callers: the bound number is
``JSON_REPLY_BUDGET`` (or the judge's alias of it), and no provider or model
name is chosen.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
from dms_core.ov_chat import JSON_REPLY_BUDGET, current_output_budget
from pydantic import BaseModel

_ROOT = Path(__file__).resolve().parents[1]
# Product and provider names. A hit on a budget binding means DMS chose one.
_VENDOR = re.compile(
    r"\b(claude|anthropic|openai|gpt-\d|gemini|grok|mistral|deepseek|together|llama|qwen)\b",
    re.IGNORECASE,
)
_BUDGET_NAMES = frozenset({"JSON_REPLY_BUDGET", "JUDGE_MAX_TOKENS"})
_CALLERS = (
    "packages/executor/dms_executor/qualifier_ai.py",
    "packages/executor/dms_executor/loop_call.py",
    "packages/executor/dms_executor/join_repair.py",
    "packages/executor/dms_executor/compile_honour.py",
    "packages/executor/dms_executor/shape_check.py",
)


def _seen() -> tuple[list[int | None], Any]:
    seen: list[int | None] = []

    def transport(_body: dict[str, Any]) -> dict[str, Any]:
        seen.append(current_output_budget())
        return {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}

    return seen, transport


def _is_output_budget(call: ast.Call) -> bool:
    fn = call.func
    if isinstance(fn, ast.Name):
        return fn.id == "output_budget"
    return isinstance(fn, ast.Attribute) and fn.attr == "output_budget"


def test_the_budget_is_unbound_outside_a_call() -> None:
    assert current_output_budget() is None
    assert 1024 < JSON_REPLY_BUDGET <= 32000


def test_the_budget_is_a_caller_parameter_and_names_no_provider_or_model() -> None:
    """The number is one caller parameter passed to OpenVault. No provider or model picks it."""
    ov_path = _ROOT / "packages/core/dms_core/ov_chat.py"
    ov = ov_path.read_text(encoding="utf-8")
    assigned = [
        node
        for node in ast.parse(ov).body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "JSON_REPLY_BUDGET" for t in node.targets)
    ]
    assert len(assigned) == 1
    value = assigned[0].value
    assert isinstance(value, ast.Constant) and value.value == JSON_REPLY_BUDGET
    assert _VENDOR.search(ov.splitlines()[assigned[0].lineno - 1]) is None

    seen = 0
    for rel in _CALLERS:
        source = (_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(source)
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _is_output_budget(node)
        ]
        assert calls, rel
        seen += 1
        for call in calls:
            assert len(call.args) == 1 and not call.keywords, rel
            arg = call.args[0]
            assert isinstance(arg, ast.Name) and arg.id in _BUDGET_NAMES, (rel, ast.dump(arg))
            assert _VENDOR.search(source.splitlines()[call.lineno - 1]) is None, rel
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef):
                continue
            if not any(isinstance(c, ast.Call) and _is_output_budget(c) for c in ast.walk(node)):
                continue
            segment = ast.get_source_segment(source, node) or ""
            hit = _VENDOR.search(segment)
            assert hit is None, (rel, node.name, hit.group(0) if hit else "")
        if rel.endswith("qualifier_ai.py"):
            alias = [
                node
                for node in tree.body
                if isinstance(node, ast.Assign)
                and any(
                    isinstance(t, ast.Name) and t.id == "JUDGE_MAX_TOKENS" for t in node.targets
                )
            ]
            assert len(alias) == 1
            assert isinstance(alias[0].value, ast.Name) and alias[0].value.id == "JSON_REPLY_BUDGET"
    assert seen == 5


def test_loop_call_binds_the_budget() -> None:
    from dms_executor.loop_call import LoopCallError, structured_call

    class _Reply(BaseModel):
        ok: bool

    seen, transport = _seen()
    with pytest.raises(LoopCallError):
        structured_call(
            role="reason",
            schema_name="Probe",
            model=_Reply,
            system="s",
            user={"q": "x"},
            transport=transport,
        )
    assert seen == [JSON_REPLY_BUDGET]
    assert current_output_budget() is None


def test_join_repair_binds_the_budget() -> None:
    from dms_executor.join_repair import _generate

    seen, transport = _seen()
    assert _generate("SELECT 1 FROM t", "unverified_join:fan_trap", transport) is None
    assert seen == [JSON_REPLY_BUDGET]


def test_compile_honour_binds_the_budget() -> None:
    from dms_executor.compile_honour import _send

    seen, transport = _seen()
    _send({"messages": []}, transport)
    assert seen == [JSON_REPLY_BUDGET]


def test_shape_check_binds_the_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.shape_check import check_answer_shape

    monkeypatch.setenv("DMS_SHAPE_CHECK", "1")
    seen, transport = _seen()
    check_answer_shape(
        "How many SKUs?",
        "SELECT COUNT(*) AS n FROM inventory",
        rows=[{"n": 7}],
        columns=[{"name": "n", "type": "BIGINT"}],
        row_count=1,
        transport=transport,
    )
    assert seen == [JSON_REPLY_BUDGET]
