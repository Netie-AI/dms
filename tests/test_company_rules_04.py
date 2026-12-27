"""COMPANY-RULES-03, part A: no wrong or unsafe answer from a company rule.

A rule changes an answer only when a person approved it, it is in force today,
the SQL that ran applies it, and nobody reads a personal value because of it.
Each test is one point of the recheck of PR 1137 (the number in its comment),
and asserts what the person reads: the sentence, the rows, the citation.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from dms_executor import company_rules
from dms_executor.company_rules import (
    NO_RULE_FOUND,
    NOT_COMPARED,
    RULES_UNREADABLE,
    RuleConflict,
    approve_rule,
    list_rules,
    revise_rule,
    withdraw_rule,
)
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_reasons import REASON_SENTENCES
from test_company_rules_01 import (
    ALL_SQL,
    PAID_SQL,
    RULE_LINE,
    SPACE,
    Script,
    _answer,
    _ask,
    _calls_made,
    _docx,
    _handbook,
    _model,
    _rules,
    _sales_db,
    _upload,
    _use,
)
from test_company_rules_01 import _env as _env  # noqa: F401 - the autouse fixture

OTHER_LINE = "Refunded orders count as sales until the refund settles."


def _approve(quote: str, **kw: Any) -> dict[str, Any]:
    rule = next(r for r in _rules() if r["quote"] == quote)
    return approve_rule(rule_id=rule["rule_id"], actor="steward-a", **kw)


def _flags(*quotes: str) -> Any:
    """A same-subject check that names the approved rules with these quotes."""

    def check(_new: str, live: list[dict[str, str]]) -> Any:
        wanted = {company_rules.masked(q) for q in quotes}
        return {"conflicts": [item["id"] for item in live if item["text"] in wanted]}

    return check


def _live() -> list[str]:
    return [r["quote"] for r in company_rules.approved_rules(SPACE)]


# ----------------------------------------------------------------- 4. rule tokens


def _phone_db(tmp_path: Path) -> Path:
    db = tmp_path / "phones.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table orders (region text, amount real, status text, phone text)")
    con.executemany(
        "insert into orders values (?, ?, ?, ?)",
        [
            ("North", 120.0, "paid", "019-876 5432"),
            ("North", 80.0, "refunded", "017-222 3344"),
            ("South", 50.0, "paid", "016-555 6677"),
        ],
    )
    con.commit()
    con.close()
    return db


def test_a_phone_number_in_a_rule_never_comes_back_as_a_customers_phone(tmp_path: Path) -> None:
    db = _phone_db(tmp_path)
    line = (
        "Refunded orders do not count as sales. Questions go to the finance desk at "
        "012-345 6789. Account 512100 and order 20261201-0042 are test entries."
    )
    _upload("refunds.docx", _docx([("h", "Refunds"), ("p", line)]))
    _approve(line)
    customers = ("019-876 5432", "017-222 3344", "016-555 6677")

    def echo(messages: list[dict[str, Any]]) -> dict[str, Any]:
        # The worst case: the model repeats the token it read in the rule.
        if script.calls[-1]["tools"] == ["rules_applied"]:
            sql_part = "status = 'paid'"
            applied = [{"rule_id": "R1", "sql_part": sql_part, "rule_condition": sql_part}]
            return _use("rules_applied", {"applied": applied})
        if not any(c["name"] == "run_sql" for c in _calls_made(messages)):
            return _use("run_sql", {"sql": PAID_SQL}, "q1")
        prompt = json.dumps(script.calls[0]["messages"])
        rule = prompt[prompt.index("<company_rules>") : prompt.index("</company_rules>")]
        token = re.findall(r"DMSMASK_[a-z_]+_\d+", rule)[0]
        return _answer(f"Sales were {{f1}}. Call {token} with questions.", [170.0], ["R1"])

    script = Script([echo])
    env = _ask(db, script)["envelope"]
    shown = json.dumps(env, ensure_ascii=False)
    assert not any(phone in shown for phone in customers)
    # The rule's own number stays hidden in the answer; the citation quotes the rule.
    assert "012-345 6789" not in env["text"]
    assert "DMSMASK_" not in env["text"]
    assert "170" in env["text"]
    assert [row["sales"] for row in env["rows"]] == [170.0]
    prompt = json.dumps(script.calls[0]["messages"], ensure_ascii=False)
    rule = prompt[prompt.index("<company_rules>") : prompt.index("</company_rules>")]
    # The rule's token is its own: no table token is equal to it or inside it.
    assert "DMSMASK_rule_phone_01" in rule
    assert "012-345 6789" not in prompt
    # Account and order numbers stay readable for the model.
    assert "Account 512100" in rule and "20261201-0042" in rule
    assert_envelope_valid(env)


def test_rule_tokens_and_table_tokens_never_meet() -> None:
    said = company_rules.masked("Call 012-345 6789 or DMSMASK_phone_01 about refunds.")
    assert said == "Call DMSMASK_rule_phone_01 or DMSMASK_rule_phone_01 about refunds."
    assert not re.search(r"(?<!rule_)\bDMSMASK_phone_\d+", said)


# ----------------------------------------------------------------- 11. no false claim


def test_an_answer_that_claims_a_rule_the_sql_did_not_apply_is_said_plainly(
    tmp_path: Path,
) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    # The first review's case: the SQL adds every order, the answer claims the rule.
    script = _model(
        ALL_SQL,
        "By company policy refunded orders are left out, so sales were {f1}.",
        250.0,
        ["R1"],
        applied=[],
    )
    env = _ask(db, script)["envelope"]
    assert env["text"] == "Sales: 250."
    assert "policy" not in env["text"] and "refund" not in env["text"].lower()
    assert [row["sales"] for row in env["rows"]] == [250.0]
    assert env["rules"] == []
    assert [r["quote"] for r in env["rules_not_used"]] == [RULE_LINE]
    assert_envelope_valid(env)


# ----------------------------------------------------------------- 10. what applies a rule


def test_a_plain_sum_applies_no_rule_and_a_not_equal_filter_does(tmp_path: Path) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    summed = _model(
        ALL_SQL,
        "Sales were {f1}.",
        250.0,
        [],
        applied=[{"rule_id": "R1", "sql_part": "sum(amount)"}],
    )
    env = _ask(db, summed)["envelope"]
    assert env["rules"] == []
    # No rule was proven used: DMS's own line, not the model's sentence.
    assert env["text"] == "Sales: 250."
    assert [row["sales"] for row in env["rows"]] == [250.0]

    not_refunded = "select sum(amount) as sales from orders where status <> 'refunded'"
    # The check model saw the SQL escaped and copies what it saw.
    filtered = _model(
        not_refunded,
        "Sales were {f1}.",
        170.0,
        [],
        applied=[
            {
                "rule_id": "R1",
                "sql_part": "status &lt;&gt; 'refunded'",
                "rule_condition": "status <> 'refunded'",
            }
        ],
    )
    env = _ask(db, filtered)["envelope"]
    assert [r["quote"] for r in env["rules"]] == [RULE_LINE]
    assert env["text"].startswith("Sales were 170")
    assert [row["sales"] for row in env["rows"]] == [170.0]
    assert_envelope_valid(env)


@pytest.mark.parametrize(
    ("part", "applies"),
    [
        ("sum(amount)", False),
        ("amount", False),
        ("o.region", False),
        ("status = 'paid'", True),
        ("WHERE status = 'paid'", True),
        ("o.cid = c.id", True),
        ("CASE WHEN status = 'paid' THEN amount ELSE 0 END", True),
        ("count(*) > 1", True),
    ],
)
def test_only_a_filter_a_join_condition_or_a_case_applies_a_rule(part: str, applies: bool) -> None:
    sql = (
        "select o.region, sum(case when status = 'paid' then amount else 0 end) as sales "
        "from orders o join customers c on o.cid = c.id where status = 'paid' "
        "group by o.region having count(*) > 1"
    )
    assert company_rules._part_in_sql(part, sql) is applies


# ----------------------------------------------------------------- 14. masked before the model


def test_a_phone_number_in_a_heading_is_masked_before_the_model(tmp_path: Path) -> None:
    db = _sales_db(tmp_path)
    _upload(
        "refunds 012-345 6789.docx",
        _docx([("h", "Refunds: call 012-345 6789"), ("p", RULE_LINE)]),
    )
    _approve(RULE_LINE)
    script = _model(PAID_SQL, "Sales were {f1}.", 170.0, ["R1"])
    env = _ask(db, script)["envelope"]
    everything = json.dumps(script.calls, ensure_ascii=False)
    assert "012-345 6789" not in everything
    assert "<company_rules>" in everything
    assert env["text"].startswith("Sales were 170")
    # The person still sees where the rule is, as written.
    assert env["rules"][0]["location"] == "section “Refunds: call 012-345 6789”, paragraph 2"


def test_after_a_pick_the_model_reads_the_rule_id_not_its_words(tmp_path: Path) -> None:
    from dms_executor.plain_path import picked_reading

    db = _sales_db(tmp_path)
    personal = "Refunds above RM 500 need the finance lead (IC 900101-14-5678) to approve."
    _upload("handbook.docx", _handbook())
    _upload("finance.docx", _docx([("p", personal)]))
    _approve(RULE_LINE)
    _approve(personal)
    asked = _ask(db, Script([_use("rules_disagree", {"rule_ids": ["R1", "R2"]}, "c1")]))
    readings = asked["envelope"]["clarify"]["readings"]
    picked = next(r for r in readings if "900101-14-5678" in r["text"])
    from dms_executor.clarify import resolve_pick

    pick = resolve_pick(
        asked["envelope"]["clarify"]["clarify_id"],
        reading_id=picked["reading_id"],
        text=None,
        grantable={"orders"},
        dialect="sqlite",
    )
    assert pick.picked is not None and pick.picked[3]
    script = _model(PAID_SQL, "Sales were {f1}.", 170.0, ["R1"])
    with picked_reading(*pick.picked):
        env = _ask(db, script)["envelope"]
    everything = json.dumps(script.calls, ensure_ascii=False)
    assert "900101-14-5678" not in everything
    # Rules go in file order: finance.docx is R1.
    assert "<picked_reading>\nApply company rule R1.\n</picked_reading>" in everything.replace(
        "\\n", "\n"
    )
    assert env["text"].startswith("Sales were 170")
    assert [row["sales"] for row in env["rows"]] == [170.0]


# ----------------------------------------------------------------- 13. no rules vs cannot read


@pytest.mark.parametrize("table", ["_rule_documents", "_rule_passages"])
def test_a_missing_file_or_passage_table_gives_no_figure(
    tmp_path: Path, _env: Path, table: str  # noqa: F811
) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    con = company_rules._connect(_env, write=True)
    con.execute(f"DROP TABLE main.{table}")
    con.close()
    script = _model(ALL_SQL, "Sales were {f1}.", 250.0, [])
    env = _ask(db, script)["envelope"]
    assert env["text"] == RULES_UNREADABLE
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert script.calls == []
    assert_envelope_valid(env)


def test_only_a_missing_rules_table_means_no_rules(tmp_path: Path, _env: Path) -> None:  # noqa: F811
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    con = company_rules._connect(_env, write=True)
    con.execute("DROP TABLE main._company_rules")
    con.close()
    env = _ask(db, _model(PAID_SQL, "Sales were {f1}.", 170.0, []))["envelope"]
    assert env["text"].startswith("Sales were 170")
    assert [row["sales"] for row in env["rows"]] == [170.0]
    assert env["rules_note"] == NO_RULE_FOUND


def test_a_malformed_hold_back_setting_gives_no_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    monkeypatch.setenv("DMS_SCORED_ITEM_HASHES", "not a hash")
    script = _model(ALL_SQL, "Sales were {f1}.", 250.0, [])
    env = _ask(db, script)["envelope"]
    assert env["text"] == RULES_UNREADABLE
    assert "250" not in json.dumps(env)
    assert script.calls == []
    assert_envelope_valid(env)


# ----------------------------------------------------------------- 17. the plain sentence


def test_rules_that_cannot_be_read_have_a_plain_sentence() -> None:
    said = REASON_SENTENCES["company_rules_unreadable"]
    assert said == (
        "The company rules cannot be read right now, so I did not give a figure. "
        "Ask again in a minute, and if it keeps happening, tell your administrator."
    )
    assert said.startswith(RULES_UNREADABLE)


# ----------------------------------------------------------------- 5. the choice the steward saw


def _two_files() -> None:
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _upload("currency.docx", _docx([("p", "Sales are counted in ringgit.")]))
    _approve(RULE_LINE)
    _approve("Sales are counted in ringgit.")
    _upload("sales.docx", _docx([("p", OTHER_LINE)]))


def test_the_choice_acts_on_the_rules_shown_when_the_model_changes_its_answer() -> None:
    _two_files()
    answers = [_flags(RULE_LINE), _flags("Sales are counted in ringgit.")]

    def changing(new: str, live: list[dict[str, str]]) -> Any:
        return answers.pop(0)(new, live) if answers else {"conflicts": []}

    with pytest.raises(RuleConflict) as caught:
        _approve(OTHER_LINE, checker=changing)
    detail = caught.value.detail()
    assert [r["quote"] for r in detail["live"]] == [RULE_LINE]
    _approve(
        OTHER_LINE,
        checker=changing,
        resolve="use_new",
        shown=detail["shown"],
        compared=detail["compared"],
    )
    # The rule the steward was shown ended; the one the model named later did not.
    assert sorted(_live()) == sorted(["Sales are counted in ringgit.", OTHER_LINE])


def test_two_stewards_at_once_the_second_is_asked_again() -> None:
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _approve(RULE_LINE)
    _upload("sales.docx", _docx([("p", OTHER_LINE)]))
    third = "Refunded orders count as half a sale."
    _upload("half.docx", _docx([("p", third)]))
    check = _flags(RULE_LINE, OTHER_LINE, third)
    seen = {}
    for quote in (OTHER_LINE, third):
        with pytest.raises(RuleConflict) as caught:
            _approve(quote, checker=check)
        seen[quote] = caught.value.detail()
    first = seen[OTHER_LINE]
    _approve(OTHER_LINE, checker=check, resolve="use_new", shown=first["shown"])
    second = seen[third]
    with pytest.raises(RuleConflict) as again:
        _approve(third, checker=check, resolve="use_new", shown=second["shown"])
    assert [r["quote"] for r in again.value.detail()["live"]] == [OTHER_LINE]
    assert _live() == [OTHER_LINE]


def test_a_change_between_the_check_and_the_save_asks_again() -> None:
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _upload("sales.docx", _docx([("p", OTHER_LINE)]))
    other = next(r for r in _rules() if r["quote"] == OTHER_LINE)
    landed: list[bool] = []

    def meanwhile(_new: str, live: list[dict[str, str]]) -> Any:
        if not landed:
            # Another steward approves the other rule while this check runs.
            landed.append(True)
            approve_rule(rule_id=other["rule_id"], actor="steward-b", checker=None)
            return {"conflicts": []}
        return {"conflicts": [item["id"] for item in live]}

    _upload("x.docx", _docx([("p", "Gift cards are not sales.")]))
    _approve("Gift cards are not sales.", checker=None)
    with pytest.raises(RuleConflict) as caught:
        _approve(RULE_LINE, checker=meanwhile)
    assert OTHER_LINE in [r["quote"] for r in caught.value.detail()["live"]]
    assert RULE_LINE not in _live()


def test_a_third_wording_approved_meanwhile_asks_again() -> None:
    whole = (
        "Refunds do not count as sales. Refunds count as sales. "
        "Store credit counts as a payment."
    )
    _upload("policy.docx", _docx([("p", whole)]))
    first = _approve(whole)
    two = revise_rule(rule_id=first["rule_id"], quote="Refunds do not count as sales.", actor="s")
    three = revise_rule(rule_id=first["rule_id"], quote="Refunds count as sales.", actor="s")
    four = revise_rule(
        rule_id=first["rule_id"], quote="Store credit counts as a payment.", actor="s"
    )
    approve_rule(rule_id=two["rule_id"], actor="s")
    with pytest.raises(RuleConflict) as caught:
        approve_rule(rule_id=three["rule_id"], actor="s")
    shown = caught.value.detail()["shown"]
    # Meanwhile another steward replaces wording two with wording four.
    approve_rule(rule_id=four["rule_id"], actor="t", resolve="use_new", shown=shown)
    with pytest.raises(RuleConflict) as again:
        approve_rule(rule_id=three["rule_id"], actor="s", resolve="use_new", shown=shown)
    assert [r["quote"] for r in again.value.detail()["live"]] == [
        "Store credit counts as a payment."
    ]
    assert _live() == ["Store credit counts as a payment."]


# ----------------------------------------------------------------- 6. withdraw before the start


def test_withdrawing_a_rule_that_has_not_started_gives_the_old_rule_its_place_back() -> None:
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _approve(RULE_LINE)
    _upload("sales.docx", _docx([("p", OTHER_LINE)]))
    later = date.today() + timedelta(days=5)
    new = _approve(OTHER_LINE, checker=_flags(RULE_LINE), resolve="use_new", starts=later)
    withdraw_rule(rule_id=new["rule_id"], actor="steward-a")
    day_six = datetime.combine(date.today() + timedelta(days=6), datetime.min.time(), tzinfo=UTC)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(company_rules, "_now", lambda: day_six)
        assert _live() == [RULE_LINE]
    shown = {r["quote"]: r for r in _rules()}
    assert shown[RULE_LINE]["ends_at"] == "" and shown[RULE_LINE]["status"] == "approved"


# ----------------------------------------------------------------- 7. no model to compare


def test_with_no_model_a_new_rule_says_it_was_not_compared_before_approval() -> None:
    first = _upload("policy.docx", _docx([("p", RULE_LINE)]))
    [alone] = _rules()
    assert "not_compared" not in alone  # nothing approved yet to compare with
    _approve(RULE_LINE)
    _upload("policy v2.docx", _docx([("p", OTHER_LINE)]))
    assert first["doc_id"]
    new = next(r for r in _rules() if r["quote"] == OTHER_LINE)
    assert new["not_compared"] == (
        "This rule was not compared with the other approved rules, because no model is set "
        "up to compare them. Check that it does not say something different from one of them."
    )
    assert new["not_compared"] == NOT_COMPARED
    approved = _approve(OTHER_LINE)
    assert approved["note"] == NOT_COMPARED
    assert sorted(_live()) == sorted([RULE_LINE, OTHER_LINE])
    assert "not_compared" not in next(r for r in _rules() if r["quote"] == OTHER_LINE)


# ----------------------------------------------------------------- 3. two things in one passage


def test_a_refund_rule_and_a_credit_rule_from_one_passage_may_both_be_live() -> None:
    whole = "Refunded orders do not count as sales. Store credit counts as a payment."
    _upload("policy.docx", _docx([("p", whole)]))
    first = _approve(whole)
    refund = revise_rule(
        rule_id=first["rule_id"], quote="Refunded orders do not count as sales.", actor="s"
    )
    credit = revise_rule(
        rule_id=first["rule_id"], quote="Store credit counts as a payment.", actor="s"
    )
    approve_rule(rule_id=refund["rule_id"], actor="s")
    with pytest.raises(RuleConflict) as caught:
        approve_rule(rule_id=credit["rule_id"], actor="s")
    detail = caught.value.detail()
    assert detail["can_keep_both"] is True
    approve_rule(rule_id=credit["rule_id"], actor="s", resolve="keep_both", shown=detail["shown"])
    assert sorted(_live()) == sorted(
        ["Refunded orders do not count as sales.", "Store credit counts as a payment."]
    )


# ----------------------------------------------------------------- 16. company time zone


def test_a_start_day_begins_at_midnight_in_malaysia(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Asia/Kuala_Lumpur")
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _approve(RULE_LINE)
    _upload("sales.docx", _docx([("p", OTHER_LINE)]))
    day = date.today() + timedelta(days=3)
    _approve(OTHER_LINE, checker=_flags(RULE_LINE), resolve="use_new", starts=day)
    shown = {r["quote"]: r for r in _rules()}
    assert shown[OTHER_LINE]["starts_at"] == f"{day.isoformat()}T00:00:00+08:00"
    # 00:30 in Kuala Lumpur on that day is 16:30 UTC the day before.
    just_after = datetime.combine(day, datetime.min.time(), tzinfo=UTC) - timedelta(hours=7.5)
    just_before = just_after - timedelta(hours=1)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(company_rules, "_now", lambda: just_before)
        assert _live() == [RULE_LINE]
        mp.setattr(company_rules, "_now", lambda: just_after)
        assert _live() == [OTHER_LINE]
    assert list_rules(space_id=SPACE)["total"] == 2
