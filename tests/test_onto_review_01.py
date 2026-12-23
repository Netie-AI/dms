"""The review: found by measuring, worded for a person, decided one by one (dms#283, #284)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from onto_companies import Company, Q, link, logistics, mea, obj, trading
from onto_rig import Rig

DRAFT = {
    "objects": [
        {"table": "bronze.orders", "key": ["order_no"], "label": "Order"},
        {"table": "bronze.order_lines", "key": ["line_id"], "label": "Order line"},
        {"table": "bronze.customers", "key": ["region"], "label": "Customer"},
    ],
    "links": [
        {
            "from_table": "bronze.order_lines",
            "from_column": "order_no",
            "to_table": "bronze.orders",
            "to_column": "order_no",
            "label": "part of",
        },
        {
            "from_table": "bronze.order_lines",
            "from_column": "amount",
            "to_table": "bronze.orders",
            "to_column": "order_no",
            "label": "nonsense",
        },
    ],
    "measures": [
        {
            "name": "sales",
            "table": "bronze.order_lines",
            "expression": "SUM(amount)",
            "description": "money from order lines",
            "unit": "RM",
        },
        {"name": "margin", "table": "bronze.order_lines", "expression": "SUM(amount - cost)"},
    ],
}


@pytest.fixture()
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Rig, str]:
    rig = Rig(tmp_path, monkeypatch)
    return rig, rig.land(trading())


def _model(rig: Rig, *drafts: Any) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def reply(_url: str, _headers: dict[str, str], body: dict[str, Any]) -> Any:
        sent.append(body)
        return drafts[min(len(sent), len(drafts)) - 1]

    rig.monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", reply)
    return sent


def _cards(rig: Rig, space: str) -> dict[tuple[str, str], dict[str, Any]]:
    items = rig.get("/review", space_id=space)["items"]
    return {(i["kind"], i["title"]): i for i in items}


def test_the_model_drafts_and_only_what_fits_is_shown(shop: Any) -> None:
    rig, space = shop
    sent = _model(rig, DRAFT)
    got = rig.post("/review/propose", space_id=space)
    assert got["found"] == {"object": 2, "link": 1, "measure": 1} and got["measures_by"] == "model"
    assert {d["reason"] for d in got["dropped"]} == {
        "key_not_unique",
        "coverage_below_floor",
        "column_unknown",
    }
    assert sent[0]["role"] == "ontology" and "model" not in sent[0]  # OpenVault picks
    cards = _cards(rig, space)
    order, part, sales = (
        cards["object", "Order"],
        cards["link", "part of"],
        cards["measure", "sales"],
    )
    assert order["says"] == "Each row of Orders is one Order, told apart by order_no."
    assert order["evidence"] == ["60 rows, each with its own order_no. None blank, none twice."]
    lines = rig.sql("SELECT COUNT(*), SUM(amount) FROM bronze.order_lines")[0]
    assert part["evidence"] == [
        f"{lines[0]} of {lines[0]} order_no values lead to an Order that exists."
    ]
    assert sales["example"] == f"Right now this is {lines[1]:,} RM."
    assert all(c["status"] == "proposed" for c in cards.values())


def test_with_no_model_no_measure_is_made_up(shop: Any) -> None:
    rig, space = shop
    got = rig.post("/review/propose", space_id=space)
    assert got["found"] == {"object": 6, "link": 7, "measure": 0} and got["reason"]
    cards = _cards(rig, space)
    # A quantity of 3 and row number 3 fit each other by chance. That is not a link.
    ons = {c["on"] for c in cards.values() if c["kind"] == "link"}
    assert ons == {"customer_id", "order_no", "item_id", "ship_from", "bill_from", "wh_code"}


def test_confirm_rename_refuse_and_the_words_reach_the_answer(shop: Any) -> None:
    rig, space = shop
    _model(rig, DRAFT)
    rig.post("/review/propose", space_id=space)
    cards = _cards(rig, space)
    sales = cards["measure", "sales"]["item_id"]
    early = rig.post(f"/review/items/{sales}", 409, space_id=space, decision="confirm")
    assert early["detail"]["message"] == "What it counts is not confirmed."
    for name in ("Order line", "Order"):
        rig.post(
            f"/review/items/{cards['object', name]['item_id']}", space_id=space, decision="confirm"
        )
    ok = "SUM(amount) FILTER (WHERE state <> 'cancelled')"
    rig.post(
        f"/review/items/{sales}",
        space_id=space,
        decision="confirm",
        changes={"title": "Takings", "expression": ok, "description": "cancelled left out"},
    )
    assert len(rig.ledger) == 3 and {e.event_type for e in rig.ledger} == {"ontology.confirm"}
    q = Q("What are the {m|takings}?", None, {"measures": ["sales"]})
    rig.model.plans[q.text] = [q.full_plan()]
    env = rig.ask(q.text, space)
    assert env["rows"][0]["sales"] == rig.sql(f"SELECT {ok} FROM bronze.order_lines")[0][0]
    assert "Takings, counted on Order line" in env["text"]

    rig.post(f"/review/items/{sales}", space_id=space, decision="refuse")
    assert rig.ask(q.text, space)["abstain_reason"] == "no_declared_measure"
    # Refused stays refused when the same thing is found again.
    rig.post("/review/propose", space_id=space)
    assert _cards(rig, space)["measure", "Takings"]["status"] == "revoked"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"title": "  "}, "title_required"),
        ({"title": "x" * 90}, "too_long"),
        ({"grain": "bronze.items"}, "change_not_allowed"),
        ({"expression": "SUM(gone)"}, "does_not_fit"),
        ({"expression": "SUM(amount); DROP TABLE x"}, "does_not_fit"),
        ({"expression": "amount"}, "does_not_fit"),
        ({"as_of": "gone"}, "does_not_fit"),
        ({"title": "units sold"}, "name_taken"),
    ],
)
def test_a_change_that_does_not_hold(shop: Any, changes: dict[str, str], code: str) -> None:
    rig, space = shop
    ids, ledger = rig.seed(trading(), space), len(rig.ledger)
    items = {m["title"]: m for m in rig.get("/review", space_id=space)["items"]}
    assert "units sold" in items
    got = rig.post(
        f"/review/items/{ids['sales']}", 409, space_id=space, decision="confirm", changes=changes
    )
    assert got["detail"]["code"] == code
    assert len(rig.ledger) == ledger


def test_a_level_listed_on_many_dates_is_pointed_out(shop: Any) -> None:
    rig, space = shop
    rig.seed(trading(), space)
    rig.post(
        "/review/measure",
        space_id=space,
        title="shelf",
        counted_on="Stock count",
        expression="SUM(on_hand)",
    )
    rig.post(
        "/review/measure",
        space_id=space,
        title="pieces",
        counted_on="Order line",
        expression="SUM(qty)",
    )
    cards = _cards(rig, space)
    assert "3 different count_date values" in cards["measure", "shelf"]["warning"]
    assert cards["measure", "pieces"]["warning"] == ""
    assert cards["measure", "stock on hand"]["as_of"] == "count_date"


def test_a_link_to_nowhere_cannot_be_confirmed(tmp_path: Path, monkeypatch: Any) -> None:
    rig, company = Rig(tmp_path, monkeypatch), logistics()
    space = rig.land(company)
    lost = next(p for k, p in company.confirmed if k == "link" and p["title"] == "happened on")
    company.confirmed = [i for i in company.confirmed if i[1] is not lost]
    company.waiting.append(("link", lost))
    ids = rig.seed(company, space)
    card = _cards(rig, space)["link", "happened on"]
    assert not card["fits"] and "3 rows point to a Trip that does not exist" in card["evidence"][1]
    got = rig.post(f"/review/items/{ids[lost['name']]}", 409, space_id=space, decision="confirm")
    assert got["detail"]["message"] == "Some rows point to something that does not exist."


def test_a_question_that_lacked_a_link_gets_one_to_check(shop: Any) -> None:
    rig, space = shop
    company = trading()
    company.waiting = []
    rig.seed(company, space)
    q = next(q for q in company.questions if q.text == "Stock on hand by warehouse?")
    rig.model.plans[q.text] = [q.full_plan()]
    need = rig.ask(q.text, space)["not_confirmed"]
    got = rig.post(
        "/review/need",
        space_id=space,
        kind=need["kind"],
        words=need["words"],
        from_object=need["from"],
        to_object=need["to"],
    )
    [new] = got["item_ids"]
    rig.post(f"/review/items/{new}", space_id=space, decision="confirm")
    env = rig.ask(q.text, space)
    truth = rig.sql(
        "SELECT w.wh_name, SUM(s.on_hand) FROM bronze.stock_counts s JOIN "
        "bronze.warehouses w ON w.wh_code = s.wh_code WHERE count_date = '2026-05-31' "
        "GROUP BY 1"
    )
    assert {tuple(r.values()) for r in env["rows"]} == set(truth)
    assert "Stock count to Warehouse by wh_code" in env["text"]


def test_a_figure_the_data_does_not_hold_is_not_drafted(shop: Any) -> None:
    rig, space = shop
    rig.seed(trading(), space)
    empty = {"objects": [], "links": [], "measures": []}
    aov = {
        **empty,
        "measures": [
            {
                "name": "aov",
                "table": "bronze.order_lines",
                "expression": "SUM(amount) / COUNT(DISTINCT order_no)",
            }
        ],
    }
    sent = _model(rig, empty, aov)
    body = {"space_id": space, "kind": "measure"}
    none = rig.post("/review/need", words="profit", **body)
    assert (none["status"], none["reason"]) == ("refused", "data_does_not_hold_it")
    got = rig.post("/review/need", words="basket size", **body)
    assert got["found"]["measure"] == 1 and "basket size" in str(sent[1])
    assert _cards(rig, space)["measure", "basket size"]["status"] == "proposed"


def test_no_ledger_no_write(shop: Any) -> None:
    rig, space = shop
    ids = rig.seed(trading(), space)

    def down(_req: Any) -> Any:
        raise RuntimeError("ledger down")

    rig.cortex.ledger_append = down
    rig.post(f"/review/items/{ids['sales']}", 503, space_id=space, decision="refuse")
    assert _cards(rig, space)["measure", "sales"]["status"] == "approved"


def test_a_personal_value_is_never_the_example(tmp_path: Path, monkeypatch: Any) -> None:
    rig = Rig(tmp_path, monkeypatch)
    people = Company(
        "people",
        {
            "guests": [("guest_id", "email"), (1, "ada@example.com"), (2, "bob@example.com")],
            "stays": [("stay_id", "guest_id"), (1, 1), (2, 2), (3, 2)],
        },
        [
            obj("guests", "guest_id", "Guest"),
            obj("stays", "stay_id", "Stay"),
            link("stays", "guest_id", "guests", "guest_id", "of guest"),
            mea("stays", "stays", "COUNT(*)", "stays"),
        ],
        [],
        [],
        [],
    )
    space = rig.land(people)
    rig.seed(people, space)
    page = str(rig.get("/review", space_id=space))
    assert "example.com" not in page and "(hidden)" in page


def test_another_spaces_item_cannot_be_decided(shop: Any) -> None:
    rig, space = shop
    ids = rig.seed(trading(), space)
    other = rig.land(logistics())
    got = rig.post(f"/review/items/{ids['sales']}", 404, space_id=other, decision="refuse")
    assert got["detail"]["code"] == "item_not_found"
