"""COMPANY-RULES last repair: the 29 frozen cases at fe1cbbf1 that served a wrong figure,
a false claim about a rule, or refused though right.

1. Numbers in a rule reach the model readable; personal data stays masked; a query
   that keeps a rule's mask token is sent back once, then refused.
2. Which rules are live is worked out again from the plans after every change.
3. A rule is cited only when the query keeps the rows the rule keeps, on the data.
4. No sentence about a rule without a proven rule: DMS's own line instead.
6. More than 12 approved rules: the answer says how many were not looked at, and
   the person can name one.

Every answer test goes through ``POST /v1/chat/ask`` with a scripted model and
asserts the text the person reads and the rows. The data is invented.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from dms_executor import company_rules
from dms_executor.company_rules import (
    NO_RULE_USED,
    RuleConflict,
    approve_rule,
    approved_rules,
    list_rules,
    propose_from_document,
    withdraw_rule,
)
from dms_executor.plain_reasons import plain_sentence
from test_company_rules_01 import (
    _API_SPACE,
    Script,
    _answer,
    _api_ask,
    _api_client,
    _docx,
    _env,  # noqa: F401 - the autouse fixture
    _use,
)

RANGE_RULES = {
    "en": "Orders 2026010001 to 2026019999 do not count as sales.",
    "zh": "订单 2026010001 至 2026019999 不计入销售额。",
    "ms": "Pesanan 2026010001 hingga 2026019999 tidak dikira sebagai jualan.",
}
REFUND_RULE = "Refunded orders do not count as sales."
REFUND_COUNTS = "Refunded orders count as sales."
REFUND_SETTLES = "Refunded orders count as sales until the refund settles."
RANGE_SQL = (
    "select sum(amount) as sales from sales where order_no not between 2026010001 and 2026019999"
)
RIGHT_SQL = "select sum(amount) as sales from sales where status <> 'refunded'"
ALL_SQL = "select sum(amount) as sales from sales where 1=1"
REFUND = "status <> 'refunded'"


# ----------------------------------------------------------------- the film company


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The chat/ask client over an invented film distributor's ``sales``: 1,490 in all.

    Order 2026010005 (120) is in the January test range; order 2026020001 (120) was
    refunded. Without either, sales are 1,370.
    """
    client = _api_client(tmp_path, monkeypatch)
    con = sqlite3.connect(tmp_path / "sales.sqlite")
    con.execute("drop table sales")
    con.execute("create table sales (order_no integer, day text, status text, amount integer)")
    con.executemany(
        "insert into sales values (?, ?, ?, ?)",
        [
            (2025120001, "2025-12-20", "paid", 1000),
            (2026010005, "2026-01-03", "paid", 120),
            (2025120002, "2025-12-28", "paid", 250),
            (2026020001, "2026-02-02", "refunded", 120),
        ],
    )
    con.commit()
    con.close()
    return client


def _rule(name: str, line: str, *, approve: bool = True) -> dict[str, Any]:
    propose_from_document(
        space_id=_API_SPACE,
        filename=name,
        data=_docx([("h", "Sales"), ("p", line)]),
        actor="s",
        extractor=None,
    )
    rule = next(r for r in list_rules(space_id=_API_SPACE)["rules"] if r["quote"] == line)
    if not approve:
        return rule
    return approve_rule(
        rule_id=rule["rule_id"], actor="steward-a", checker=lambda _n, _l: {"conflicts": []}
    )


def _rules_block(messages: list[dict[str, Any]]) -> str:
    text = json.dumps(messages, ensure_ascii=False)
    if "<company_rules>" not in text:
        return ""
    return text[text.index("<company_rules>") : text.index("</company_rules>")]


def _model(
    sql: Callable[[str, int], str] | str,
    text: str,
    figure: float,
    *,
    applied: Callable[[str], list[dict[str, str]]] | None = None,
    rules_used: list[str] | None = None,
    sentences: list[dict[str, Any]] | None = None,
) -> Script:
    """Writes ``sql`` (a function of the rules it read and the try), then answers ``text``.

    ``applied`` is what the separate rule check says about the SQL that ran.
    """

    def step(messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["rules_applied"]:
            ran = re.search(r"<sql>\\n(.*?)\\n</sql>", json.dumps(messages)).group(1)  # type: ignore[union-attr]
            return _use("rules_applied", {"applied": applied(ran) if applied else []}, "rc")
        if tools == ["list_quantities"]:
            return _use("list_quantities", {"quantities": [figure]}, "chk")
        tries = sum(
            1
            for m in messages
            for c in m.get("tool_calls") or []
            if (c.get("function") or {}).get("name") == "run_sql"
        )
        refused = any(
            m.get("role") == "tool" and "error" in str(m.get("content") or "") for m in messages
        )
        if "run_sql" in tools and (tries == 0 or (refused and tries < 3)):
            said = sql(_rules_block(script.calls[0]["messages"]), tries) if callable(sql) else sql
            return _use("run_sql", {"sql": said}, f"q{tries}")
        reply = _answer(text, [figure], rules_used if rules_used is not None else [])
        if sentences is not None:
            call = reply["choices"][0]["message"]["tool_calls"][0]["function"]
            args = json.loads(call["arguments"])
            args["rule_sentences"] = sentences
            call["arguments"] = json.dumps(args)
        return reply

    script = Script([step])
    return script


def _applies(part: str, condition: str, rule_id: str = "R1") -> Callable[[str], list[dict]]:
    return lambda _sql: [{"rule_id": rule_id, "sql_part": part, "rule_condition": condition}]


def _sent(script: Script) -> list[str]:
    block = _rules_block(script.calls[0]["messages"])
    return re.findall(r">([^<]+)</rule>", block)


# ----------------------------------------------------------------- 1. numbers in a rule


def _range_sql(block: str, _try: int) -> str:
    """What a model writes from what it read: the numbers, or the tokens it was given."""
    tokens = re.findall(r"DMSMASK_rule_[a-z]+_\d+", block)
    if len(tokens) >= 2:
        return (
            "select sum(amount) as sales from sales "
            f"where order_no not between '{tokens[0]}' and '{tokens[1]}'"
        )
    return RANGE_SQL


@pytest.mark.parametrize("lang", ["en", "zh", "ms"])
def test_order_numbers_in_a_rule_reach_the_model_and_1370_is_served(
    lang: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    line = RANGE_RULES[lang]
    rule = _rule("orders.docx", line)
    part = "order_no not between 2026010001 and 2026019999"
    script = _model(
        _range_sql,
        "Sales were {f1}.",
        1370.0,
        applied=lambda ran: (
            [{"rule_id": "R1", "sql_part": part, "rule_condition": part}] if part in ran else []
        ),
        rules_used=["R1"],
        sentences=[{"sentence": "Sales were {f1}.", "rule_ids": ["R1"]}],
    )
    body = _api_ask(client, monkeypatch, script)
    block = _rules_block(script.calls[0]["messages"])
    assert "2026010001" in block and "2026019999" in block
    assert "DMSMASK_rule_" not in block
    assert body["abstained"] is False
    assert body["rows"] == [{"sales": 1370}]
    assert body["text"].startswith("Sales were 1370"), body["text"]
    # Cited. The reader's copy of the quote goes through the envelope's own scan.
    assert [r["rule_id"] for r in body["rules"]] == [rule["rule_id"]]


def test_name_phone_and_email_stay_masked_beside_readable_order_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    line = (
        "Orders 2026010001 to 2026019999 do not count as sales. Questions go to "
        "finance.lead@example.com or 012-345 6789, account 512100, document INV2026010001."
    )
    _rule("orders.docx", line)
    script = _model(RANGE_SQL, "Sales were {f1}.", 1370.0)
    _api_ask(client, monkeypatch, script)
    prompt = json.dumps([c["messages"] for c in script.calls], ensure_ascii=False)
    assert "finance.lead@example.com" not in prompt and "012-345 6789" not in prompt
    block = _rules_block(script.calls[0]["messages"])
    assert "DMSMASK_rule_email_01" in block and "DMSMASK_rule_phone_01" in block
    for readable in ("2026010001", "2026019999", "512100", "INV2026010001"):
        assert readable in block


TOKEN_RULE = "Orders taken on the hotline 012-345 6789 do not count as sales."


def _token_sql(insist: bool) -> Callable[[str, int], str]:
    def write(block: str, tries: int) -> str:
        token = re.findall(r"DMSMASK_rule_phone_\d+", block)[0]
        if tries == 0 or insist:
            spaces = " " * (tries + 1)
            return f"select sum(amount) as sales from sales where{spaces}status <> '{token}'"
        return RIGHT_SQL

    return write


def test_a_query_that_keeps_a_rule_token_is_refused_after_one_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    _rule("hotline.docx", TOKEN_RULE)
    script = _model(_token_sql(insist=True), "Sales were {f1}.", 1490.0)
    body = _api_ask(client, monkeypatch, script)
    assert body["abstained"] is True
    assert body["text"] == plain_sentence("company_rule_masked")
    assert body["text"].startswith("A company rule this answer needs holds a value")
    assert body["rows"] == [] and body["values"] == []
    told = [m for c in script.calls for m in c["messages"] if m.get("role") == "tool"]
    assert any("DMSMASK_rule_ word" in str(m.get("content")) for m in told)


def test_a_query_rewritten_without_the_token_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    _rule("hotline.docx", TOKEN_RULE)
    script = _model(_token_sql(insist=False), "Sales were {f1}.", 1370.0)
    body = _api_ask(client, monkeypatch, script)
    assert body["abstained"] is False
    assert body["rows"] == [{"sales": 1370}]
    assert "1370" in body["text"] and "DMSMASK_" not in body["text"]


# ----------------------------------------------------------------- 3. proven against the data


@pytest.mark.parametrize(
    ("sql", "part", "figure"),
    [
        (ALL_SQL, "1=1", 1490),
        (
            "select sum(amount) as sales from sales where day >= '2026-01-01'",
            "day >= '2026-01-01'",
            240,
        ),
        (
            "select sum(amount) as sales from sales where status = 'refunded'",
            "status = 'refunded'",
            120,
        ),
    ],
    ids=["where_1_1", "date_filter", "opposite_filter"],
)
def test_a_filter_that_keeps_other_rows_than_the_rule_is_not_cited(
    sql: str, part: str, figure: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    _rule("refunds.docx", REFUND_RULE)
    script = _model(
        sql,
        "Sales were {f1}.",
        float(figure),
        applied=_applies(part, REFUND),
        rules_used=["R1"],
    )
    body = _api_ask(client, monkeypatch, script)
    assert body["rows"] == [{"sales": figure}]
    assert body["rules"] == []
    assert "rules_unproven" not in body
    assert body["rules_note"] == NO_RULE_USED
    assert [r["quote"] for r in body["rules_not_used"]] == [REFUND_RULE]
    assert str(figure) in body["text"]


def test_the_filter_that_keeps_the_rules_rows_is_cited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    _rule("refunds.docx", REFUND_RULE)
    script = _model(
        RIGHT_SQL,
        "Sales without refunds were {f1}.",
        1370.0,
        applied=_applies(REFUND, "status != 'refunded'"),
        rules_used=["R1"],
        sentences=[{"sentence": "Sales without refunds were {f1}.", "rule_ids": ["R1"]}],
    )
    body = _api_ask(client, monkeypatch, script)
    assert body["rows"] == [{"sales": 1370}]
    assert body["text"].startswith("Sales without refunds were 1370"), body["text"]
    assert [r["quote"] for r in body["rules"]] == [REFUND_RULE]


def test_a_rule_the_check_cannot_prove_is_sent_not_proven_never_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    _rule("refunds.docx", REFUND_RULE)
    case = "case when status <> 'refunded' then amount else 0 end"
    sql = f"select sum({case}) as sales from sales"
    script = _model(
        sql,
        "Following company policy, sales were {f1}.",
        1370.0,
        applied=_applies(case, REFUND),
        rules_used=["R1"],
        sentences=[{"sentence": "Following company policy, sales were {f1}.", "rule_ids": ["R1"]}],
    )
    body = _api_ask(client, monkeypatch, script)
    assert body["rows"] == [{"sales": 1370}]
    assert body["rules"] == []
    assert [r["quote"] for r in body["rules_unproven"]] == [REFUND_RULE]
    assert body["rules_note"] == company_rules.RULES_UNPROVEN
    assert "policy" not in body["text"].lower() and "1370" in body["text"]


# ----------------------------------------------------------------- 4. no claim without a rule


def test_a_policy_sentence_without_a_proven_rule_is_replaced_by_dms_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    _rule("refunds.docx", REFUND_RULE)
    claim = "By company policy refunded orders are left out, so net sales were {f1}."
    script = _model(ALL_SQL, claim, 1490.0, rules_used=[], sentences=[])
    body = _api_ask(client, monkeypatch, script)
    assert body["rows"] == [{"sales": 1490}]
    assert "policy" not in body["text"].lower(), body["text"]
    assert "left out" not in body["text"]
    assert "1490" in body["text"] or "1,490" in body["text"]
    assert body["rules"] == [] and body["rules_note"] == NO_RULE_USED


def test_a_sentence_declared_on_a_rule_that_is_not_proven_is_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    _rule("refunds.docx", REFUND_RULE)
    _rule("range.docx", RANGE_RULES["en"])
    claim = "Refunds and test orders are left out by company rule, so sales were {f1}."
    script = _model(
        RIGHT_SQL,
        claim,
        1370.0,
        # R1 is range.docx, R2 refunds.docx (sent by file name). The check says the
        # refund filter applies both; the range rule's own condition keeps other rows.
        applied=lambda _s: [
            {"rule_id": "R1", "sql_part": REFUND, "rule_condition": RANGE_SQL.split("where ")[1]},
            {"rule_id": "R2", "sql_part": REFUND, "rule_condition": REFUND},
        ],
        rules_used=["R1"],
        sentences=[{"sentence": claim, "rule_ids": ["R1", "R2"]}],
    )
    body = _api_ask(client, monkeypatch, script)
    assert body["rows"] == [{"sales": 1370}]
    assert "company rule" not in body["text"], body["text"]
    assert "1370" in body["text"] or "1,370" in body["text"]
    assert [r["quote"] for r in body["rules"]] == [REFUND_RULE]


# ----------------------------------------------------------------- 2. live rules worked out again


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[int], None]:
    """``clock(n)`` moves the rule store's today ``n`` days ahead of 2027-03-01 09:00 UTC."""
    base = datetime(2027, 3, 1, 9, 0, tzinfo=UTC)
    monkeypatch.delenv("TZ", raising=False)

    def move(days: int) -> None:
        monkeypatch.setattr(company_rules, "_now", lambda: base + timedelta(days=days))

    move(0)
    return move


def _flags(*conflicts: str) -> Callable[[str, list[dict[str, str]]], dict[str, Any]]:
    """A same-subject check that flags the live rules whose text is in ``conflicts``."""

    def check(_new: str, live: list[dict[str, str]]) -> dict[str, Any]:
        return {"conflicts": [r["id"] for r in live if r["text"] in conflicts]}

    return check


def _plan(name: str, line: str, starts: date, *, shown: list[str], flags: tuple[str, ...]) -> dict:
    rule = _rule(name, line, approve=False)
    return approve_rule(
        rule_id=rule["rule_id"],
        actor="steward-a",
        resolve="use_new",
        starts=starts,
        shown=shown,
        compared=shown,
        checker=_flags(*flags),
    )


def _live_on(clock: Callable[[int], None], day: int) -> list[str]:
    clock(day)
    return [r["quote"] for r in approved_rules(_API_SPACE)]


def test_a_planned_rule_whose_file_is_replaced_leaves_the_old_rule_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Callable[[int], None]
) -> None:
    client = _client(tmp_path, monkeypatch)
    old = _rule("refunds.docx", REFUND_RULE)
    _plan(
        "plan.docx", REFUND_COUNTS, date(2027, 3, 3), shown=[old["rule_id"]], flags=(REFUND_RULE,)
    )
    assert _live_on(clock, 3) == [REFUND_COUNTS]
    clock(0)
    # The plan's file is replaced before its start day: the plan never starts.
    propose_from_document(
        space_id=_API_SPACE,
        filename="plan.docx",
        data=_docx([("h", "Sales"), ("p", "Sales are counted in ringgit.")]),
        actor="s",
        extractor=None,
    )
    assert _live_on(clock, 3) == [REFUND_RULE]
    script = _model(RIGHT_SQL, "Sales were {f1}.", 1370.0, applied=_applies(REFUND, REFUND))
    body = _api_ask(client, monkeypatch, script)
    assert body["rows"] == [{"sales": 1370}]
    assert [r["quote"] for r in body["rules"]] == [REFUND_RULE]


def test_two_plans_for_one_rule_never_leave_two_rules_live_unasked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Callable[[int], None]
) -> None:
    client = _client(tmp_path, monkeypatch)
    old = _rule("refunds.docx", REFUND_RULE)
    first = _plan(
        "counts.docx", REFUND_COUNTS, date(2027, 3, 3), shown=[old["rule_id"]], flags=(REFUND_RULE,)
    )
    # The second plan for the same rule; the check flags only the old rule.
    second = _plan(
        "settles.docx",
        REFUND_SETTLES,
        date(2027, 3, 5),
        shown=[old["rule_id"]],
        flags=(REFUND_RULE,),
    )
    assert _live_on(clock, 1) == [REFUND_RULE]
    # The old rule ends at the first plan's start, not the second's.
    assert _live_on(clock, 2) == [REFUND_COUNTS]
    clock(4)
    live = approved_rules(_API_SPACE)
    assert sorted(r["quote"] for r in live) == sorted([REFUND_COUNTS, REFUND_SETTLES])
    assert all(r["disputed"] for r in live)
    listed = list_rules(space_id=_API_SPACE)
    assert sorted(listed["disputes"][0]) == sorted([first["rule_id"], second["rule_id"]])
    # Until the steward chooses, a question that needs them gets no figure: the query
    # applies the first plan's rule (R1, counts.docx), which waits for the steward.
    counted = "select sum(amount) as sales from sales where status is not null"
    script = _model(
        counted,
        "Sales were {f1}.",
        1490.0,
        applied=_applies("status is not null", "status is not null"),
    )
    body = _api_ask(client, monkeypatch, script)
    assert body["abstained"] is True
    assert body["text"] == plain_sentence("company_rules_disputed")
    assert body["rows"] == [] and body["values"] == []
    # The steward withdraws one: the other stands alone and the answer is given.
    withdraw_rule(rule_id=second["rule_id"], actor="steward-a")
    assert list_rules(space_id=_API_SPACE)["disputes"] == []
    script = _model(
        counted,
        "Sales were {f1}.",
        1490.0,
        applied=_applies("status is not null", "status is not null"),
    )
    body = _api_ask(client, monkeypatch, script)
    assert body["abstained"] is False and body["rows"] == [{"sales": 1490}]
    assert body["text"].startswith("Sales were 1490"), body["text"]
    assert [r["quote"] for r in body["rules"]] == [REFUND_COUNTS]


def test_use_the_new_rule_after_a_shown_rule_was_withdrawn_asks_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Callable[[int], None]
) -> None:
    _client(tmp_path, monkeypatch)
    old = _rule("refunds.docx", REFUND_RULE)
    plan = _plan(
        "counts.docx", REFUND_COUNTS, date(2027, 3, 5), shown=[old["rule_id"]], flags=(REFUND_RULE,)
    )
    new = _rule("settles.docx", REFUND_SETTLES, approve=False)
    with pytest.raises(RuleConflict) as asked:
        approve_rule(
            rule_id=new["rule_id"], actor="steward-a", checker=_flags(REFUND_RULE, REFUND_COUNTS)
        )
    shown = [r["rule_id"] for r in asked.value.live]
    assert sorted(shown) == sorted([old["rule_id"], plan["rule_id"]])
    # The planned rule is withdrawn while the steward is choosing: the old rule stays.
    withdraw_rule(rule_id=plan["rule_id"], actor="steward-b")
    assert _live_on(clock, 6) == [REFUND_RULE]
    clock(0)
    # "Use the new rule", and the same-subject check now says nothing: asked again.
    with pytest.raises(RuleConflict) as again:
        approve_rule(
            rule_id=new["rule_id"],
            actor="steward-a",
            resolve="use_new",
            shown=shown,
            compared=asked.value.compared,
            checker=_flags(),
        )
    assert [r["quote"] for r in again.value.live] == [REFUND_RULE]
    assert _live_on(clock, 0) == [REFUND_RULE]


# ----------------------------------------------------------------- 6. more than 12 rules


def _thirteen() -> list[dict[str, Any]]:
    lines = [f"Orders from branch {n} count as sales." for n in range(1, 13)]
    lines.append("Orders 2026010001 to 2026019999 do not count as sales.")
    blocks: list[tuple[str, Any]] = [("h", "Sales")] + [("p", line) for line in lines]
    propose_from_document(
        space_id=_API_SPACE, filename="many.docx", data=_docx(blocks), actor="s", extractor=None
    )
    out = []
    for rule in list_rules(space_id=_API_SPACE)["rules"]:
        out.append(
            approve_rule(
                rule_id=rule["rule_id"], actor="s", checker=lambda _n, _l: {"conflicts": []}
            )
        )
    return out


def test_rules_left_out_are_counted_above_the_figure_and_one_can_be_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path, monkeypatch)
    rules = _thirteen()
    script = _model(ALL_SQL, "Sales were {f1}.", 1490.0)
    body = _api_ask(client, monkeypatch, script)
    assert len(_sent(script)) == 12
    left = body["rules_left_out"]
    assert left["count"] == len(rules) - 12 == 2
    assert left["message"] == "2 approved rules were not looked at for this answer."
    assert len(left["rules"]) == 2
    missing = left["rules"][0]
    assert missing["short"] not in _sent(script)
    # The person names the rule that was left out: it is sent with the question.
    from dms_api.settings import get_settings
    from dms_executor import plain_path

    named = _model(RANGE_SQL, "Sales were {f1}.", 1370.0)
    monkeypatch.setenv(plain_path.FLAG, "1")
    monkeypatch.setattr(plain_path, "ov_chat", named)
    try:
        resp = client.post(
            "/v1/chat/ask",
            json={
                "question": "What were total sales?",
                "space_id": _API_SPACE,
                "session_id": "ses_rules",
                "rule_ids": [missing["rule_id"]],
            },
        )
    finally:
        get_settings.cache_clear()
    assert resp.status_code == 200, resp.text
    assert missing["short"] in _sent(named)
    assert len(_sent(named)) == 12
    assert {r["rule_id"] for r in rules} >= {missing["rule_id"]}
    assert resp.json()["rows"] == [{"sales": 1370}]


def test_rule_and_file_ids_hold_no_digit_run_the_envelope_scan_could_rewrite() -> None:
    """A random ``cr_<hex>`` once held ``7247584583``; the envelope read it as a phone."""
    from dms_core.pii import mask_unknown_keys

    ids = [company_rules._new_id(p) for p in ("cr", "rd") for _ in range(500)]
    assert all(not any(c.isdigit() for c in i) for i in ids)
    cited = [{"rule_id": i} for i in ids]
    assert mask_unknown_keys({"rules": cited})["rules"] == cited
