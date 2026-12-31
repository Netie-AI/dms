"""COMPANY-RULES-03, parts B and C: rules for more than one person, and files read right.

B. A rule picked on a connected database runs there (recheck 8). Saving a large
   file never stops anyone reading the rules for long (recheck 9).
C. Numbered rules on an evenly spaced PDF page are one rule each (1); a passage
   too long to offer says so (2); Word tables use "column: value" only under a row
   that names the columns, and merged cells keep their width (12); a page that
   takes too long stops inside the page (15).

Each test asserts what the person reads: the sentence, the rows, the citation.
"""

from __future__ import annotations

import io
import json
import re
import sqlite3
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pytest
from dms_core.skills.documents import read_document
from dms_core.skills.errors import SkillError
from dms_executor import company_rules
from dms_executor.company_rules import (
    RuleDocError,
    approve_rule,
    list_rules,
    propose_from_document,
)
from dms_executor.envelope import assert_envelope_valid
from test_company_rules_01 import _docx, _handbook
from test_company_rules_02 import _env as _env  # noqa: F401 - the autouse fixture

RULE_LINE = "Refunded orders do not count as sales."
OTHER_LINE = "Refunded orders count as sales until the refund settles."


# ---------------------------------------------------------- 8. a pick on a connected database


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    tool = {"id": f"c_{name}", "type": "function"}
    tool["function"] = {"name": name, "arguments": json.dumps(args)}  # type: ignore[assignment]
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [tool]}}]}


def test_a_rule_picked_on_a_connected_database_runs_there_over_http(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_executor import plain_path
    from fixtures.trading_company import build_trading_company_space

    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    monkeypatch.setenv(plain_path.FLAG, "1")
    con = sqlite3.connect(root / "shop.sqlite")
    con.execute("create table orders (amount real, status text)")
    con.executemany(
        "insert into orders values (?, ?)", [(120.0, "paid"), (80.0, "refunded"), (50.0, "paid")]
    )
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_shop",
            "alias": "shop_db",
            "name": "Shop",
            "kind": "sqlite",
            "database": "shop.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    for name, line in (("finance.docx", OTHER_LINE), ("policy.docx", RULE_LINE)):
        propose_from_document(
            space_id=fx.space_id, filename=name, data=_handbook(line), actor="s", extractor=None
        )
        rule = next(r for r in list_rules(space_id=fx.space_id)["rules"] if r["quote"] == line)
        approve_rule(rule_id=rule["rule_id"], actor="s", checker=lambda _n, _l: {"conflicts": []})
    sql = "SELECT SUM(amount) AS sales FROM shop_db.orders WHERE status <> 'refunded'"
    prompts: list[str] = []

    def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        names = [t["function"]["name"] for t in kwargs.get("tools") or []]
        first = json.dumps(messages[:2], ensure_ascii=False)
        prompts.append(first)
        picked = re.search(r"Apply company rule (R\d+)\.", first)
        if "rules_applied" in names:
            # The separate check: the rule the person picked is the one the filter applies.
            told = [re.search(r"Apply company rule (R\d+)\.", p) for p in prompts]
            short = next((m.group(1) for m in told if m), "R1")
            part = "status &lt;&gt; 'refunded'"
            item = {"rule_id": short, "sql_part": part, "rule_condition": part}
            return _call("rules_applied", {"applied": [item]})
        if picked is None and "rules_disagree" in names:
            return _call("rules_disagree", {"rule_ids": ["R1", "R2"]})
        if "run_sql" in names and not any(
            c.get("function", {}).get("name") == "run_sql"
            for m in messages
            for c in m.get("tool_calls") or []
        ):
            return _call(
                "run_sql",
                {
                    "sql": sql,
                    "measures": "sales without refunded orders",
                    "answers_question": True,
                    "sentence": "Sales were {f1}.",
                },
            )
        return _call(
            "return_answer",
            {"direct_answer": "Sales were {f1}.", "figures": [170], "rules_used": []},
        )

    monkeypatch.setattr(plain_path, "ov_chat", chat)
    asked = rig.client.post(
        "/v1/chat/ask", json={"question": "what were total sales", "space_id": fx.space_id}
    )
    assert asked.status_code == 200, asked.text
    card = asked.json()
    assert card["text"].startswith("Two company rules disagree for this question")
    readings = card["clarify"]["readings"]
    mine = next(r for r in readings if RULE_LINE in r["text"])
    picked = rig.client.post(
        "/v1/chat/clarify/pick",
        json={
            "clarify_id": card["clarify"]["clarify_id"],
            "reading_id": mine["reading_id"],
            "space_id": fx.space_id,
        },
    )
    assert picked.status_code == 200, picked.text
    env = picked.json()
    assert_envelope_valid(env)
    assert env["abstained"] is False, (env["text"], env.get("assumptions"), prompts[-3:])
    assert "170" in env["text"]
    assert [row["sales"] for row in env["rows"]] == [170.0]
    assert [c["quote"] for c in env["rules"]] == [RULE_LINE]
    # The re-ask named the picked rule by its id, never by its words.
    assert any("Apply company rule R2." in p for p in prompts)
    assert not any("<picked_reading>" in p and f"Use “{RULE_LINE}" in p for p in prompts)


# ----------------------------------------------------------------- 9. saving never blocks reading


def test_saving_a_2000_line_file_never_refuses_the_asks_beside_it(_env: None) -> None:  # noqa: F811
    space = "space-busy"
    propose_from_document(
        space_id=space, filename="first.docx", data=_handbook(), actor="s", extractor=None
    )
    first = list_rules(space_id=space)["rules"]
    rule = next(r for r in first if r["quote"] == RULE_LINE)
    approve_rule(rule_id=rule["rule_id"], actor="s")
    big = _docx([("p", f"Rule {n}: orders from branch {n} count as sales.") for n in range(1999)])
    waits: list[float] = []
    refused: list[str] = []
    done = threading.Event()

    def asks() -> None:
        while not done.is_set():
            started = time.perf_counter()
            got = company_rules.begin("What were total sales?", space_id=space)
            waits.append(time.perf_counter() - started)
            if got is None or got.unreadable:
                refused.append("unreadable")
            elif [r["quote"] for r in got.sent.values()] != [RULE_LINE]:
                refused.append("wrong rules")

    beside = [threading.Thread(target=asks) for _ in range(3)]
    for thread in beside:
        thread.start()
    try:
        receipt = propose_from_document(
            space_id=space, filename="big.docx", data=big, actor="s", extractor=None
        )
    finally:
        done.set()
        for thread in beside:
            thread.join()
    assert receipt["message"].startswith("big.docx version 1: 1999 proposed rules wait")
    assert refused == []
    assert len(waits) >= 3
    assert max(waits) < 2.0, f"an ask waited {max(waits):.2f} s behind the save"
    assert list_rules(space_id=space, limit=1000)["total"] == len(first) + 1999


def test_a_busy_store_is_tried_again_before_it_refuses(
    _env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_executor.lake_registry import ServingLeaseCap

    propose_from_document(
        space_id="space-b", filename="p.docx", data=_handbook(), actor="s", extractor=None
    )
    rule = next(r for r in list_rules(space_id="space-b")["rules"] if r["quote"] == RULE_LINE)
    approve_rule(rule_id=rule["rule_id"], actor="s")
    real = company_rules._connect
    busy = [2]

    def sometimes(path: Path, *, write: bool) -> Any:
        if not write and busy[0]:
            busy[0] -= 1
            raise ServingLeaseCap(4, 0.5)
        return real(path, write=write)

    monkeypatch.setattr(company_rules, "_connect", sometimes)
    got = company_rules.begin("sales?", space_id="space-b")
    assert got is not None and not got.unreadable
    assert [r["quote"] for r in got.sent.values()] == [RULE_LINE]


def test_a_file_part_saved_is_not_shown_and_is_cleared(
    _env: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(con: Any, *_a: Any, **_k: Any) -> Any:
        raise OSError("disk gone")

    monkeypatch.setattr(company_rules, "_finish_save", broken)
    with pytest.raises(OSError):
        propose_from_document(
            space_id="space-c", filename="p.docx", data=_handbook(), actor="s", extractor=None
        )
    assert list_rules(space_id="space-c", include_ended=True) == {
        "rules": [],
        "total": 0,
        "files": [],
        "disputes": [],
        "today": company_rules.company_today().isoformat(),
    }


# ----------------------------------------------------------------- 1. numbered rules, even spacing


def _even_pdf(lines: list[str]) -> bytes:
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    sheet = canvas.Canvas(out)
    y = 800
    for line in lines:
        if y < 40:
            sheet.showPage()
            y = 800
        sheet.drawString(60, y, line)
        y -= 14  # every line the same step: no gap to read paragraphs from
    sheet.showPage()
    sheet.save()
    return out.getvalue()


@pytest.mark.parametrize("count", [12, 45])
def test_numbered_rules_with_even_spacing_are_one_rule_each(count: int) -> None:
    lines = [f"{n}. Orders from branch {n} are counted in ringgit." for n in range(1, count + 1)]
    doc = read_document("rules.pdf", _even_pdf(lines))
    assert [p.text for p in doc.passages] == lines
    receipt = propose_from_document(
        space_id="space-even",
        filename="rules.pdf",
        data=_even_pdf(lines),
        actor="s",
        extractor=None,
    )
    assert receipt["proposed"] == count


def test_items_under_a_lead_line_stay_with_it_on_an_even_page() -> None:
    lines = [
        "1. Refunded orders do not count as sales.",
        "2. Credit limits:",
        "a) Retail customers: RM 5,000",
        "b) Trade customers: RM 50,000",
        "3. Sales are counted in ringgit.",
        "- Gift cards are not sales.",
    ]
    doc = read_document("rules.pdf", _even_pdf(lines))
    assert [p.text for p in doc.passages] == [
        "1. Refunded orders do not count as sales.",
        "2. Credit limits: a) Retail customers: RM 5,000 b) Trade customers: RM 50,000",
        "3. Sales are counted in ringgit.",
        "- Gift cards are not sales.",
    ]


# ----------------------------------------------------------------- 2. a passage too long


def test_a_passage_too_long_to_offer_says_so() -> None:
    long = ("Refunded orders do not count as sales in the month they settle. " * 63).strip()
    assert len(long) > 4000
    receipt = propose_from_document(
        space_id="space-long",
        filename="long.docx",
        data=_docx([("p", long)]),
        actor="s",
        extractor=None,
    )
    assert receipt["message"] == (
        "1 passage in long.docx is longer than 3,000 characters, and a rule is offered whole, "
        "so nothing was offered and nothing was saved. Break the long text into shorter "
        "paragraphs or numbered items, and upload the file again."
    )
    assert "We found no rules" not in receipt["message"]
    assert list_rules(space_id="space-long")["rules"] == []


# ----------------------------------------------------------------- 12. Word tables


def _table_docx(rows: list[list[tuple[str, int]]], header: bool = False) -> bytes:
    """A Word table; each cell is (text, grid columns it spans)."""
    body = []
    for n, row in enumerate(rows):
        mark = "<w:trPr><w:tblHeader/></w:trPr>" if header and n == 0 else ""
        cells = "".join(
            "<w:tc>"
            + (f'<w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>' if span > 1 else "")
            + f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p></w:tc>"
            for text, span in row
        )
        body.append(f"<w:tr>{mark}{cells}</w:tr>")
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w='
        '"http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        f"<w:tbl>{''.join(body)}</w:tbl></w:body></w:document>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml", xml)
    return out.getvalue()


def _lines(data: bytes) -> list[str]:
    return [p.text for p in read_document("t.docx", data).passages]


def test_a_two_column_limit_list_keeps_its_cells_as_they_are() -> None:
    data = _table_docx(
        [[("Refunds", 1), ("RM 500 a day", 1)], [("Discounts", 1), ("10% at most", 1)]]
    )
    assert _lines(data) == ["Refunds | RM 500 a day", "Discounts | 10% at most"]


def test_a_factory_cover_table_is_not_read_as_column_names() -> None:
    data = _table_docx(
        [
            [("Factory", 1), ("Penang plant", 1)],
            [("Prepared by", 1), ("Quality office", 1)],
            [("Issued", 1), ("1 December 2026", 1)],
        ]
    )
    assert _lines(data) == [
        "Factory | Penang plant",
        "Prepared by | Quality office",
        "Issued | 1 December 2026",
    ]


def test_a_marked_header_row_names_the_columns_and_merged_cells_keep_their_width() -> None:
    data = _table_docx(
        [
            [("Machine", 1), ("Warn", 1), ("Halt", 1), ("Owner", 1)],
            [("LASER", 1), ("Warn and halt at 3.5%", 2), ("Line A", 1)],
            [("PRESS", 1), ("2.0%", 1), ("4.5%", 1), ("Line B", 1)],
        ],
        header=True,
    )
    assert _lines(data) == [
        "Machine | Warn | Halt | Owner",
        "Machine: LASER | Warn: Warn and halt at 3.5% | Owner: Line A",
        "Machine: PRESS | Warn: 2.0% | Halt: 4.5% | Owner: Line B",
    ]


# ----------------------------------------------------------------- 15. a page that takes too long


def test_a_page_with_150000_lines_stops_inside_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    from reportlab.pdfgen import canvas

    out = io.BytesIO()
    sheet = canvas.Canvas(out, pagesize=(600, 150_000 * 2 + 100))
    text = sheet.beginText(20, 150_000 * 2 + 50)
    text.setFont("Helvetica", 1)
    text.setLeading(2)
    for n in range(150_000):
        text.textLine(f"Line {n}.")
    sheet.drawText(text)
    sheet.showPage()
    sheet.save()
    data = out.getvalue()
    monkeypatch.setattr(company_rules, "READ_SECONDS", 5)
    started = time.perf_counter()
    with pytest.raises(RuleDocError) as caught:
        propose_from_document(
            space_id="space-slow", filename="huge.pdf", data=data, actor="s", extractor=None
        )
    took = time.perf_counter() - started
    assert caught.value.code == "document_too_slow"
    assert caught.value.sentence == (
        "Reading huge.pdf took longer than 5 seconds, so it was stopped and nothing was "
        "saved. Split it into smaller files and upload each one."
    )
    assert took < 6.5, f"the reader ran {took:.1f} s against a 5 s limit"
    with pytest.raises(SkillError):
        read_document("huge.pdf", data, deadline=time.monotonic() + 0.5)


from test_trading_company_ops import rig, shim  # noqa: E402, F401 - pytest fixtures
