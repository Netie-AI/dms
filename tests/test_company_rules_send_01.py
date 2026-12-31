"""Send every approved company rule up to a character budget (job 3).

``SEND_MAX = 12`` ranked by exact English tokens: a Chinese question gets 0
rules, and "revenues" misses "revenue". These tests fail on that cap.

Invented rules and questions only. No held-out eval items.
"""

from __future__ import annotations

from pathlib import Path

from dms_executor import company_rules
from dms_executor.company_rules import approve_rule, begin, block
from test_company_rules_01 import (
    PAID_SQL,
    SPACE,
    _ask,
    _docx,
    _model,
    _rules,
    _sales_db,
    _upload,
)
from test_company_rules_01 import _env as _env  # noqa: F401 - the autouse fixture

FY_RULE = "The fiscal year runs from 1 December to 30 November."
REVENUE_RULE = "Net revenue is quantity times unit price after refunds."
CHINESE_Q = "这个财年是从几月几日开始的？"
REVENUES_Q = "What were revenues last month?"
N_RULES = 163


def _approve_all() -> None:
    for rule in _rules():
        if rule["status"] == "proposed":
            approve_rule(rule_id=rule["rule_id"], actor="steward-a", checker=None)


def _plant(quotes: list[str]) -> None:
    _upload("policy.docx", _docx([("p", q) for q in quotes]))
    _approve_all()


def test_163_rules_chinese_question_sends_the_financial_year_rule(tmp_path: Path) -> None:
    db = _sales_db(tmp_path)
    fillers = [f"Warehouse bin {i:03d} is in zone A." for i in range(1, N_RULES)]
    _plant([*fillers, FY_RULE])
    assert len(company_rules.approved_rules(SPACE)) == N_RULES
    script = _model(PAID_SQL, "Sales were {f1}.", 170.0, [])
    _ask(db, script, question=CHINESE_Q)
    prompt = script.prompt()
    assert "<company_rules>" in prompt
    assert FY_RULE in prompt
    assert "were not sent" not in prompt


def test_english_plural_keeps_the_revenue_rule_when_over_budget() -> None:
    fat = ("Bin slot stores spare packing tape only. " * 50).strip()
    assert 1_500 < len(fat) < 3_000
    _plant([f"{fat} Slot {i:03d}." for i in range(1, 13)] + [REVENUE_RULE])
    assert len(company_rules.approved_rules(SPACE)) == 13
    asked = begin(REVENUES_Q, space_id=SPACE)
    assert asked is not None and not asked.unreadable
    sent = [r["quote"] for r in asked.sent.values()]
    assert REVENUE_RULE in sent
    prompt = block(asked)
    assert REVENUE_RULE in prompt
    assert asked.left_out > 0
    bit = "1 approved rule was" if asked.left_out == 1 else f"{asked.left_out} approved rules were"
    assert f"{bit} not sent (over the length budget)." in prompt
