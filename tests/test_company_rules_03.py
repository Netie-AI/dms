"""COMPANY-RULES-02, part B: company rules do not mislead.

Each test is one way the review of PR 1137 showed an answer could mislead:

6.  the rule store fails and the answer goes out as if there were no rules;
7.  the answer cites a rule the executed SQL did not apply;
8.  a rule is cut in half (a wrapped PDF line, an "except" on the next line);
9.  two approved rules on one subject that say different things are both live;
10. scanned PDF pages are dropped in silence;
11. personal data in a rule goes to the model unmasked.

The assertions are on what the person sees: the sentence, the rows, the citation.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from dms_executor import company_rules
from dms_executor.company_rules import (
    NO_RULE_FOUND,
    NO_RULE_USED,
    RULES_UNCHECKED,
    RULES_UNREADABLE,
    RuleCheckDown,
    RuleConflict,
    RuleDocPagesWithoutText,
    approve_rule,
    propose_from_document,
    revise_rule,
)
from dms_executor.envelope import assert_envelope_valid
from test_company_rules_01 import (
    ALL_SQL,
    PAID_SQL,
    QUESTION,
    RULE_LINE,
    SPACE,
    Script,
    _answer,
    _ask,
    _client,
    _docx,
    _handbook,
    _model,
    _rules,
    _sales_db,
    _stores,  # noqa: F401 - pytest fixture
    _upload,
    _use,
)
from test_company_rules_01 import _env as _env  # noqa: F401 - the autouse fixture


def _approve(quote: str, **kw: Any) -> dict[str, Any]:
    rule = next(r for r in _rules() if r["quote"] == quote)
    return approve_rule(rule_id=rule["rule_id"], actor="steward-a", **kw)


def _no_conflict(_new: str, _live: list[dict[str, str]]) -> Any:
    return {"conflicts": []}


# ----------------------------------------------------------------- 6. rules cannot be read


def test_when_the_rules_cannot_be_read_no_figure_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    real = company_rules._connect

    def failing(path: Path, *, write: bool) -> Any:
        if not write:
            raise OSError("the rule store is not answering")
        return real(path, write=write)

    monkeypatch.setattr(company_rules, "_connect", failing)
    script = _model(ALL_SQL, "Sales were {f1}.", 250.0, [])
    env = _ask(db, script)["envelope"]
    assert env["text"] == RULES_UNREADABLE
    assert env["text"] == "The company rules cannot be read right now, so I did not give a figure."
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert "250" not in json.dumps(env)
    assert script.calls == []  # no model call, no query
    assert_envelope_valid(env)


def test_no_rule_store_yet_still_answers_and_says_no_rule_was_found(tmp_path: Path) -> None:
    db = _sales_db(tmp_path)
    env = _ask(db, _model(PAID_SQL, "Sales were {f1}.", 170.0, []))["envelope"]
    assert env["abstained"] is False
    assert env["text"].startswith("Sales were 170")
    assert [row["sales"] for row in env["rows"]] == [170.0]
    assert env["rules_note"] == NO_RULE_FOUND


# ----------------------------------------------------------------- 7. cite only what the SQL used


def test_a_rule_the_sql_did_not_apply_is_not_cited_even_when_the_answer_claims_it(
    tmp_path: Path,
) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    # The review's case: the SQL adds up every order, the answer claims the refund rule.
    script = _model(
        ALL_SQL,
        "By company policy refunded orders are left out, so sales were {f1}.",
        250.0,
        ["R1"],
        applied=[],
    )
    env = _ask(db, script)["envelope"]
    assert [row["sales"] for row in env["rows"]] == [250.0]
    assert env["rules"] == []
    assert [r["quote"] for r in env["rules_not_used"]] == [RULE_LINE]
    assert env["rules_note"] == NO_RULE_USED
    # The model writing the answer was told the query does not apply R1.
    compose = next(c for c in script.calls if "return_answer" in c["tools"])
    told = json.dumps(compose["messages"])
    assert "does not apply: R1" in told
    # The check saw the SQL that ran and the rule, nothing else from the answer.
    check = next(c for c in script.calls if c["tools"] == ["rules_applied"])
    assert ALL_SQL in check["messages"][1]["content"]
    assert RULE_LINE in check["messages"][1]["content"]
    assert_envelope_valid(env)


def test_a_rule_is_cited_only_with_a_part_that_is_in_the_executed_sql(tmp_path: Path) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    for applied in (
        [{"rule_id": "R1", "sql_part": "status <> 'refunded'"}],  # not in the SQL that ran
        [{"rule_id": "R1", "sql_part": ALL_SQL}],  # the whole statement proves nothing
        [{"rule_id": "R1", "sql_part": "amount"}],  # a bare column applies nothing
        [{"rule_id": "R9", "sql_part": "sum(amount)"}],  # an id that was never sent
    ):
        env = _ask(db, _model(ALL_SQL, "Sales were {f1}.", 250.0, ["R1"], applied=applied))[
            "envelope"
        ]
        assert env["rules"] == [], applied
        assert env["text"].startswith("Sales were 250")
    # The same rule, with a filter that is in the SQL that ran, is cited.
    script = _model(
        PAID_SQL,
        "Sales were {f1}.",
        170.0,
        [],
        applied=[{"rule_id": "R1", "sql_part": "STATUS  =  'paid'"}],
    )
    env = _ask(db, script)["envelope"]
    assert [r["quote"] for r in env["rules"]] == [RULE_LINE]
    assert "rules_not_used" not in env
    assert [row["sales"] for row in env["rows"]] == [170.0]


def test_when_the_check_cannot_run_no_rule_is_named_and_the_figure_still_stands(
    tmp_path: Path,
) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    inner = _model(PAID_SQL, "Sales were {f1}.", 170.0, ["R1"])

    def chat(messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float) -> Any:
        if [t["function"]["name"] for t in tools] == ["rules_applied"]:
            raise TimeoutError("check did not answer")
        return inner(messages, tools=tools, timeout=timeout)

    env = _ask(db, chat)["envelope"]  # type: ignore[arg-type]
    assert env["rules"] == []
    assert env["rules_note"] == RULES_UNCHECKED
    assert env["text"].startswith("Sales were 170")
    assert [row["sales"] for row in env["rows"]] == [170.0]
    assert "rules_not_used" in env  # the answer claimed R1; nothing backs it


# ----------------------------------------------------------------- 8. a rule is whole


def _wrapped_pdf(paragraphs: list[list[str]], font: str | None = None) -> bytes:
    """Lines 14 pt apart inside a paragraph, 24 pt between paragraphs, as a word processor."""
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    sheet = canvas.Canvas(out)
    if font:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont

        pdfmetrics.registerFont(UnicodeCIDFont(font))
        sheet.setFont(font, 12)
    y = 800
    for lines in paragraphs:
        for line in lines:
            sheet.drawString(72, y, line)
            y -= 14
        y -= 10
    sheet.showPage()
    sheet.save()
    return out.getvalue()


NET_SALES = (
    "Net sales are the sum of all paid orders in the month, valued in ringgit at the "
    "invoice date, except orders refunded within 30 days."
)


def test_a_rule_that_wraps_in_a_pdf_is_offered_whole_with_its_exception() -> None:
    data = _wrapped_pdf(
        [
            ["Sales policy"],
            [
                "Net sales are the sum of all paid orders in the month, valued in ringgit at the",
                "invoice date, except orders refunded within 30 days.",
            ],
            ["Credit limits:", "- Retail customers: RM 5,000", "- Trade customers: RM 50,000"],
        ]
    )

    def half(passages: list[dict[str, Any]]) -> Any:
        # A model that quotes only the first half of the sentence.
        return {
            "rules": [
                {"passage": 1, "quote": "Net sales are the sum of all paid orders"},
                {"passage": 2, "quote": "Retail customers: RM 5,000"},
            ]
        }

    receipt = propose_from_document(
        space_id=SPACE, filename="policy.pdf", data=data, actor="s", extractor=half
    )
    assert receipt["proposed"] == 2
    quotes = [r["quote"] for r in _rules()]
    assert quotes == [
        NET_SALES,
        "Credit limits: - Retail customers: RM 5,000 - Trade customers: RM 50,000",
    ]
    rule = _rules()[0]
    assert rule["location"] == "page 1, paragraph 2"
    # The steward sees the passages around it before approving.
    assert rule["before"] == "Sales policy"
    assert rule["after"].startswith("Credit limits:")


def test_chinese_and_malay_exceptions_stay_in_their_rule() -> None:
    zh = ["退款订单不计入销售额，", "除非退款在月底之后才结算。"]
    ms = [
        "Pesanan yang dibayar balik tidak dikira sebagai jualan,",
        "kecuali bayaran balik selepas akhir bulan.",
    ]
    _upload("zh.pdf", _wrapped_pdf([zh], font="STSong-Light"))
    _upload("ms.pdf", _wrapped_pdf([ms]))
    quotes = {r["file"]: r["quote"] for r in _rules()}
    assert quotes["zh.pdf"] == "退款订单不计入销售额，除非退款在月底之后才结算。"
    assert quotes["ms.pdf"] == " ".join(ms)


def test_a_word_table_row_carries_its_column_names_and_keeps_empty_cells_in_place() -> None:
    data = _docx(
        [
            ("p", "Scrap limits by machine."),
            ("t", [["Machine", "Warn", "Halt"], ["LASER", "", "3.5%"], ["PRESS", "2.0%", "4.5%"]]),
        ]
    )
    _upload("scrap.docx", data)
    rows = [r for r in _rules() if r["location"].startswith("table")]
    assert [r["quote"] for r in rows] == [
        "Machine | Warn | Halt",
        "Machine: LASER | Halt: 3.5%",
        "Machine: PRESS | Warn: 2.0% | Halt: 4.5%",
    ]
    assert rows[1]["location"] == "table 1, row 2"


def test_text_inside_a_word_content_control_is_read() -> None:
    from dms_core.skills.documents import read_document

    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xml = (
        f'<?xml version="1.0"?><w:document xmlns:w="{w}"><w:body>'
        "<w:p><w:r><w:t>Intro.</w:t></w:r></w:p>"
        "<w:sdt><w:sdtContent><w:p><w:r><w:t>Discounts above 10% need a manager.</w:t></w:r>"
        "</w:p></w:sdtContent></w:sdt></w:body></w:document>"
    )
    out = io.BytesIO()
    import zipfile

    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", xml)
    doc = read_document("t.docx", out.getvalue())
    assert [p.text for p in doc.passages] == ["Intro.", "Discounts above 10% need a manager."]
    assert doc.passages[1].place() == "paragraph 2"


def test_a_wording_may_run_on_into_the_next_passage_but_not_beyond_the_file() -> None:
    _upload("two.docx", _docx([("p", "Refunds do not count as sales,"), ("p", "unless settled.")]))
    first = _approve("Refunds do not count as sales,")
    joined = revise_rule(
        rule_id=first["rule_id"], quote="Refunds do not count as sales, unless settled.", actor="s"
    )
    assert joined["quote"] == "Refunds do not count as sales, unless settled."
    with pytest.raises(ValueError, match="quote_not_in_file"):
        revise_rule(rule_id=first["rule_id"], quote="Refunds count as sales.", actor="s")


# ----------------------------------------------------------------- 9. one live rule per subject


def test_two_new_wordings_of_one_rule_cannot_both_be_live() -> None:
    _upload("policy.docx", _docx([("p", "Refunds do not count as sales. Refunds count as sales.")]))
    whole = _approve("Refunds do not count as sales. Refunds count as sales.")
    one = revise_rule(rule_id=whole["rule_id"], quote="Refunds do not count as sales.", actor="s")
    two = revise_rule(rule_id=whole["rule_id"], quote="Refunds count as sales.", actor="s")
    approve_rule(rule_id=one["rule_id"], actor="s")
    with pytest.raises(RuleConflict) as caught:
        approve_rule(rule_id=two["rule_id"], actor="s")
    detail = caught.value.detail()
    assert detail["message"] == (
        "An approved rule on the same subject says something different. "
        "Choose which one counts, and from when."
    )
    assert detail["new"]["quote"] == "Refunds count as sales."
    assert [r["quote"] for r in detail["live"]] == ["Refunds do not count as sales."]
    assert detail["can_keep_both"] is False
    with pytest.raises(ValueError, match="rule_conflict_same_rule"):
        approve_rule(rule_id=two["rule_id"], actor="s", resolve="keep_both")
    approve_rule(rule_id=two["rule_id"], actor="s", resolve="use_new")
    assert [r["quote"] for r in company_rules.approved_rules(SPACE)] == ["Refunds count as sales."]


def test_a_rule_on_the_same_subject_in_another_file_asks_which_counts_and_from_when() -> None:
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _approve(RULE_LINE)
    other = "Refunded orders count as sales until the refund settles."
    _upload("sales.docx", _docx([("p", other)]))
    seen: list[Any] = []

    def checker(new: str, live: list[dict[str, str]]) -> Any:
        seen.append((new, live))
        return {"conflicts": [live[0]["id"]]}

    with pytest.raises(RuleConflict) as caught:
        _approve(other, checker=checker)
    assert seen == [(other, [{"id": "A1", "text": RULE_LINE}])]
    assert caught.value.detail()["can_keep_both"] is True
    # Nothing changed until the steward chose.
    assert [r["quote"] for r in company_rules.approved_rules(SPACE)] == [RULE_LINE]

    # "Use the new rule from <day>": the old one counts until then.
    later = date.today() + timedelta(days=10)
    _approve(other, checker=checker, resolve="use_new", starts=later)
    assert [r["quote"] for r in company_rules.approved_rules(SPACE)] == [RULE_LINE]
    shown = {r["quote"]: r for r in _rules()}
    assert shown[other]["starts_at"].startswith(later.isoformat())
    assert shown[RULE_LINE]["ends_at"].startswith(later.isoformat())
    # On that day the new rule is the only one live.
    then = datetime.combine(later, datetime.min.time(), tzinfo=UTC) + timedelta(hours=1)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(company_rules, "_now", lambda: then)
        assert [r["quote"] for r in company_rules.approved_rules(SPACE)] == [other]


def test_keep_the_old_rule_drops_the_new_one() -> None:
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _approve(RULE_LINE)
    other = "Refunded orders count as sales."
    _upload("sales.docx", _docx([("p", other)]))
    flag = lambda _n, live: {"conflicts": [live[0]["id"]]}  # noqa: E731
    dropped = _approve(other, checker=flag, resolve="keep_old")
    assert dropped["status"] == "withdrawn"
    assert [r["quote"] for r in company_rules.approved_rules(SPACE)] == [RULE_LINE]


def test_when_the_same_subject_check_cannot_run_nothing_is_approved() -> None:
    _upload("finance.docx", _docx([("p", RULE_LINE)]))
    _approve(RULE_LINE)
    _upload("sales.docx", _docx([("p", "Refunded orders count as sales.")]))

    def down(_n: str, _l: list[dict[str, str]]) -> Any:
        raise TimeoutError("model away")

    with pytest.raises(RuleCheckDown) as caught:
        _approve("Refunded orders count as sales.", checker=down)
    assert caught.value.sentence == (
        "We could not check this rule against the approved rules, so it was not approved. "
        "Try again in a minute."
    )
    assert [r["quote"] for r in company_rules.approved_rules(SPACE)] == [RULE_LINE]


def test_the_conflict_over_http_shows_both_texts_and_the_buttons_say_what_they_do(
    monkeypatch: pytest.MonkeyPatch,
    _stores: Any,  # noqa: F811
) -> None:
    client = _client(monkeypatch)
    for name, line in (("finance.docx", RULE_LINE), ("sales.docx", "Refunded orders count.")):
        up = client.post(
            "/v1/studio/rules/documents",
            params={"space_id": SPACE},
            files={"file": (name, _docx([("p", line)]), "application/octet-stream")},
        )
        assert up.status_code == 200, up.text
    rules = {
        r["quote"]: r
        for r in client.get("/v1/studio/rules", params={"space_id": SPACE}).json()["rules"]
    }
    assert client.post(f"/v1/studio/rules/{rules[RULE_LINE]['rule_id']}/approve").status_code == 200
    monkeypatch.setattr(
        company_rules, "_default_checker", lambda: lambda _n, live: {"conflicts": ["A1"]}
    )
    new_id = rules["Refunded orders count."]["rule_id"]
    asked = client.post(f"/v1/studio/rules/{new_id}/approve")
    assert asked.status_code == 409
    detail = asked.json()["detail"]
    assert detail["new"]["quote"] == "Refunded orders count."
    assert [r["quote"] for r in detail["live"]] == [RULE_LINE]
    chose = client.post(
        f"/v1/studio/rules/{new_id}/approve", json={"resolve": "use_new", "starts": None}
    )
    assert chose.status_code == 200, chose.text
    assert chose.json()["status"] == "approved"
    live = company_rules.approved_rules(SPACE)
    assert [r["quote"] for r in live] == ["Refunded orders count."]


def test_the_same_file_under_a_new_name_is_known_by_its_content() -> None:
    first = _upload("policy.docx", _handbook())
    again = _upload("policy v2.docx", _handbook())
    assert again["unchanged"] is True and again["doc_id"] == first["doc_id"]
    assert (
        again["message"]
        == "policy v2.docx has the same content as policy.docx version 1. Nothing changed."
    )
    assert {r["file"] for r in _rules()} == {"policy.docx"}


def test_a_file_that_replaces_an_earlier_one_under_another_name_retires_its_rules() -> None:
    first = _upload("policy.docx", _handbook())
    _approve(RULE_LINE)
    newer = "Refunded orders count as sales until the refund settles."
    v2 = _upload("policy v2.docx", _handbook(newer), replaces=first["doc_id"])
    assert v2["version"] == 2 and v2["retired"] == 1
    assert company_rules.approved_rules(SPACE) == []
    with pytest.raises(ValueError, match="document_not_found"):
        _upload("x.docx", _handbook("Another line."), replaces="rd_nosuchfile")


# ----------------------------------------------------------------- 10. pages without text


def _part_scanned_pdf() -> bytes:
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    sheet = canvas.Canvas(out)
    sheet.drawString(72, 800, RULE_LINE)
    sheet.showPage()
    for _ in range(3):
        sheet.rect(50, 50, 400, 600, fill=1)
        sheet.showPage()
    sheet.drawString(72, 800, "Sales are counted in ringgit.")
    sheet.showPage()
    sheet.save()
    return out.getvalue()


def test_pdf_pages_without_text_are_named_and_the_steward_confirms_they_are_left_out(
    monkeypatch: pytest.MonkeyPatch,
    _stores: Any,  # noqa: F811
) -> None:
    with pytest.raises(RuleDocPagesWithoutText) as caught:
        _upload("mixed.pdf", _part_scanned_pdf())
    assert caught.value.pages == [2, 3, 4]
    assert caught.value.sentence == (
        "Pages 2–4 of mixed.pdf have no text we can read; they look scanned. Rules on those "
        "pages would be left out. Upload a PDF with selectable text, or confirm that they "
        "are left out."
    )
    assert _rules() == []  # nothing stored before the steward says yes
    client = _client(monkeypatch)
    asked = client.post(
        "/v1/studio/rules/documents",
        params={"space_id": SPACE},
        files={"file": ("mixed.pdf", _part_scanned_pdf(), "application/pdf")},
    )
    assert asked.status_code == 409
    assert asked.json()["detail"]["pages"] == [2, 3, 4]
    yes = client.post(
        "/v1/studio/rules/documents",
        params={"space_id": SPACE, "pages_left_out": "true"},
        files={"file": ("mixed.pdf", _part_scanned_pdf(), "application/pdf")},
    )
    assert yes.status_code == 200, yes.text
    assert yes.json()["message"].endswith("Pages 2–4 had no text and were left out, as confirmed.")
    assert [r["location"] for r in _rules()] == ["page 1, paragraph 1", "page 5, paragraph 1"]


# ----------------------------------------------------------------- 11. personal data is masked


PERSONAL = (
    "Refunds above RM 5,000 need approval from the finance lead "
    "(IC 900101-14-5678, phone 012-345 6789, finance.lead@example.com)."
)


def test_personal_data_in_a_rule_is_masked_before_any_model_reads_it(tmp_path: Path) -> None:
    sent: list[Any] = []

    def extractor(passages: list[dict[str, Any]]) -> Any:
        sent.append(passages)
        return {"rules": [{"passage": 0, "quote": "Refunds above RM 5,000 need approval"}]}

    propose_from_document(
        space_id=SPACE,
        filename="refunds.docx",
        data=_docx([("p", PERSONAL)]),
        actor="s",
        extractor=extractor,
    )
    raw = ("900101-14-5678", "012-345 6789", "finance.lead@example.com")
    assert not any(value in json.dumps(sent) for value in raw)
    assert "RM 5,000" in json.dumps(sent)  # the rule itself still reads
    [rule] = _rules()
    assert rule["quote"] == PERSONAL  # stored and shown to the steward as written
    _approve(PERSONAL)
    db = _sales_db(tmp_path)
    script = _model(PAID_SQL, "Sales were {f1}.", 170.0, ["R1"])
    env = _ask(db, script)["envelope"]
    everything = json.dumps(script.calls, ensure_ascii=False)
    assert "<company_rules>" in everything
    assert not any(value in everything for value in raw)
    assert "DMSMASK_" in everything
    assert env["text"].startswith("Sales were 170")


# ----------------------------------------------------------------- 12. flag off


def test_flag_off_the_ask_makes_no_rule_check_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    monkeypatch.delenv("DMS_COMPANY_RULES", raising=False)
    script = _model(PAID_SQL, "Sales were {f1}.", 170.0, None)
    env = _ask(db, script)["envelope"]
    assert all(c["tools"] != ["rules_applied"] for c in script.calls)
    assert "<rules_check>" not in json.dumps(script.calls)
    assert not {"rules", "rules_note", "rules_not_used"} & set(env)
    assert env["text"].startswith("Sales were 170")


def test_disagree_question_never_offers_two_identical_choices(tmp_path: Path) -> None:
    db = _sales_db(tmp_path)
    one, two = "Refunds do not count as sales.", "Refunds count as sales."
    _upload("policy.docx", _docx([("h", "Sales"), ("p", one), ("p", two)]))
    _approve(one)
    _approve(two, checker=_no_conflict)
    env = _ask(db, Script([_use("rules_disagree", {"rule_ids": ["R1", "R2"]}, "c1")]))["envelope"]
    readings = [item["text"] for item in env["clarify"]["readings"]]
    assert len(set(readings)) == 2
    assert readings[0].startswith(f"Use “{one}”") and readings[1].startswith(f"Use “{two}”")
    assert QUESTION  # the same question as every other test here
    assert _answer  # keeps the shared helper import honest


def test_same_question_same_approved_rule_gives_the_same_figure(tmp_path: Path) -> None:
    db = _sales_db(tmp_path)
    _upload("handbook.docx", _handbook())
    _approve(RULE_LINE)
    first = _ask(db, _model(PAID_SQL, "Sales were {f1}.", 170.0, ["R1"]))["envelope"]
    second = _ask(db, _model(PAID_SQL, "Sales were {f1}.", 170.0, ["R1"]))["envelope"]
    assert first["abstained"] is False
    assert first["text"] == second["text"]
    assert first["text"].startswith("Sales were 170")
    assert [row["sales"] for row in first["rows"]] == [170.0]
    assert first["rows"] == second["rows"]
    assert first["sql_used"] == second["sql_used"] == PAID_SQL
    assert first["rules"] == second["rules"]
    assert first["rules"][0]["quote"] == RULE_LINE
    assert_envelope_valid(first)
    assert_envelope_valid(second)
