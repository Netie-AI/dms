"""BUSINESS-VIEW-01: the second template, for a service or software company."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import business_view as bv
from dms_executor.plain_path import reset_cache
from test_business_view_01 import Writer, _client

PULLS, ISSUES, LEADS = "bronze.pulls", "bronze.issues", "bronze.leads"
GOODS = "bronze.items"
WORK = {PULLS, ISSUES, LEADS}
PULL_COLUMNS = ["repository", "title", "state", "created_at", "merged_at", "author"]


@pytest.fixture
def db(tmp_path: Path) -> Path:
    """Read on Friday 18 December 2031. Merged: 2 in one week, 1 in the next."""
    reset_cache()
    path = tmp_path / "w" / "lake.duckdb"
    path.parent.mkdir()
    con = duckdb.connect(str(path))
    con.execute(
        "create schema bronze;"
        f"create table {PULLS} (repository varchar, title varchar, state varchar, draft boolean,"
        " created_at timestamp, merged_at timestamp, author varchar, read_on date);"
        f"insert into {PULLS} values"
        " ('api','A','merged',false,'2031-12-01','2031-12-02 09:00','Ana','2031-12-18'),"
        " ('api','B','merged',false,'2031-12-01','2031-12-05 23:00','Ana','2031-12-18'),"
        " ('app','C','merged',false,'2031-12-01','2031-12-08 00:10','Bram','2031-12-18'),"
        " ('app','Old one','open',false,'2031-12-03',null,'Bram','2031-12-18'),"
        " ('app','New one','open',false,'2031-12-15',null,'Bram','2031-12-18'),"
        " ('app','Draft','open',true,'2031-11-01',null,'Bram','2031-12-18');"
        f"create table {ISSUES} (repository varchar, title varchar, state varchar,"
        " created_at timestamp, closed_at timestamp, read_on date);"
        f"insert into {ISSUES} values ('api','x','open','2031-12-08',null,'2031-12-18'),"
        " ('api','y','open','2031-11-28',null,'2031-12-18'),"
        " ('api','z','closed','2031-01-01','2031-01-02','2031-12-18');"
        f"create table {LEADS} (lead varchar, stage varchar, value_myr double, next_step varchar);"
        f"insert into {LEADS} values ('L1','new',10,null), ('L2','new',20,'Call'),"
        " ('L3','quoted',30,'Send'), ('L4','won',99,null);"
        f"create table {GOODS} (sku varchar, reorder_level int);"
        f"insert into {GOODS} values ('a',1);"
    )
    con.close()
    return path


def _scope(db: Path, grants: set[str] = WORK) -> dict[str, Any]:
    return {"space_id": "s1", "warehouse": db, "grantable": grants, "dialect": "duckdb"}


def _chosen(db: Path, grants: set[str] = WORK) -> tuple[str, str]:
    said = bv.view(**_scope(db, grants))["template"]
    return said["id"], said["chosen_by"]


def _ids(db: Path) -> list[str]:
    return [t["id"] for t in bv.view(**_scope(db))["tiles"]]


@pytest.mark.parametrize(
    ("columns", "wanted"),
    [
        ({"p": PULL_COLUMNS}, "service"),
        ({"t": ["task_id", "assignee", "completed_on"]}, "service"),
        ({"t": ["Ticket No", "Resolved At"]}, "service"),
        # Goods win: a trading company may keep tasks too.
        ({"p": PULL_COLUMNS, "s": ["item", "reorder_level"]}, "trading"),
        ({"p": PULL_COLUMNS, "s": ["SKU"]}, "trading"),
        # A deal that closed is not finished work, and the two signs must be in one table.
        ({"d": ["deal", "customer", "closed_on", "amount"]}, "trading"),
        ({"a": ["merged_at"], "b": ["repository"]}, "trading"),
        ({"i": ["invoice_no", "due_date", "amount_rm"]}, "trading"),
        ({"u": ["unmerged_attask"]}, "trading"),
        ({}, "trading"),
    ],
)
def test_the_rule_on_column_names(columns: dict[str, list[str]], wanted: str) -> None:
    assert bv.template_for(columns) == wanted


def test_a_new_space_gets_the_page_its_tables_fit(db: Path) -> None:
    assert _chosen(db) == ("service", "data")
    assert _ids(db) == [t.id for t in bv.SERVICE]
    assert _chosen(db, WORK | {GOODS}) == ("trading", "data")
    # A table the caller may not read says nothing, not even which page this is.
    assert _chosen(db, {LEADS}) == ("trading", "data")


def test_a_space_fitted_before_there_were_two_templates_keeps_its_page(db: Path) -> None:
    store = bv._store(db, "s1")
    sql = f"select stage, sum(value_myr) as v from {LEADS} group by stage"
    old = {"tiles": {"pipeline": {"status": "ok", "sql": sql, "why": "", "fitted_at": 1}}}
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps(old), encoding="utf-8")
    seen = bv.view(**_scope(db))
    assert seen["template"]["id"] == "trading"
    assert [t["id"] for t in seen["tiles"]] == [t.id for t in bv.TEMPLATE]
    assert next(t for t in seen["tiles"] if t["id"] == "pipeline")["status"] == "ok"
    assert json.loads(store.read_text(encoding="utf-8")) == old
    # Fitting one more tile adds that tile and touches nothing else.
    bv.fit_tile("owed", chat=Writer(f"select sum(value_myr) as t from {LEADS}"), **_scope(db))
    kept = json.loads(store.read_text(encoding="utf-8"))
    assert kept["tiles"]["pipeline"] == old["tiles"]["pipeline"]
    assert set(kept) == {"tiles"} and _chosen(db) == ("trading", "data")


def test_the_trading_tiles_are_sent_as_before(db: Path) -> None:
    assert [t.id for t in bv.TEMPLATE] == [
        "sales_by_month", "profit_by_month", "owed", "overdue_customers", "top_customers",
        "quiet_customers", "sales_by_category", "pipeline", "deals_to_close", "low_stock",
        "late_suppliers",
    ]  # fmt: skip
    seen = bv.view(**_scope(db, {GOODS}))
    assert all("unit" not in t and "every" not in t for t in seen["tiles"])
    assert len(bv.BY_ID) == len(bv.TEMPLATE) + len(bv.SERVICE)


def test_the_persons_choice_wins_and_loses_no_fit(db: Path) -> None:
    by_week = f"select stage, count(*) as leads from {LEADS} group by stage"
    bv.fit_tile("leads_by_stage", chat=Writer(by_week), **_scope(db))
    where = {"space_id": "s1", "warehouse": db}
    said = bv.choose_template("trading", **where)
    assert said is not None and (said["id"], said["chosen_by"]) == ("trading", "person")
    assert _chosen(db) == ("trading", "person")
    bv.fit_tile("pipeline", chat=Writer(by_week), **_scope(db))
    assert _chosen(db) == ("trading", "person")
    bv.choose_template("service", **where)
    tiles = {t["id"]: t["status"] for t in bv.view(**_scope(db))["tiles"]}
    assert tiles["leads_by_stage"] == "ok"
    assert bv.choose_template("nope", **where) is None
    assert _chosen(db) == ("service", "person")


def test_the_first_fit_settles_the_page(db: Path) -> None:
    sql = f"select stage, count(*) as leads from {LEADS} group by stage"
    bv.fit_tile("leads_by_stage", chat=Writer(sql), **_scope(db))
    assert _chosen(db, WORK | {GOODS}) == ("service", "data")


AGE = "date_diff('day', cast(created_at as date), read_on)"


@pytest.mark.parametrize(
    ("tile_id", "sql", "rows"),
    [
        (
            "work_by_week",
            "select strftime(date_trunc('week', merged_at), '%Y-%m-%d') as week_start, "
            f"count(*) as finished from {PULLS} where merged_at is not null group by 1 order by 1",
            [["2031-12-01", 2], ["2031-12-08", 1]],
        ),
        (
            "open_work",
            f"select count(*) as open_now, avg({AGE}) as average_days, max({AGE}) as oldest_days "
            f"from {ISSUES} where state = 'open'",
            [[2, 15, 20]],
        ),
        (
            "stuck_reviews",
            f"select title, repository, {AGE} as days_open from {PULLS} "
            f"where state = 'open' and not draft and {AGE} > 7 order by 3 desc",
            [["Old one", "app", 15]],
        ),
        (
            "leads_no_next_step",
            f"select lead, stage from {LEADS} where next_step is null and stage <> 'won'",
            [["L1", "new"]],
        ),
    ],
)
def test_a_service_tile_reads_the_rows_a_person_would_count(
    db: Path, tile_id: str, sql: str, rows: list[list[Any]]
) -> None:
    assert bv.fit_tile(tile_id, chat=Writer(sql), **_scope(db))["status"] == "ok"
    tile = next(t for t in bv.view(**_scope(db))["tiles"] if t["id"] == tile_id)
    assert [list(r.values()) for r in tile["rows"]] == rows


def test_counts_and_weeks_are_said_to_the_reader(db: Path) -> None:
    tiles = {t["id"]: t for t in bv.view(**_scope(db))["tiles"]}
    assert (tiles["work_by_week"]["unit"], tiles["work_by_week"]["every"]) == ("count", "week")
    assert tiles["money_in_by_month"]["unit"] == "money"
    assert "every" not in tiles["money_in_by_month"]


def test_a_tile_says_the_day_its_rows_were_read(db: Path) -> None:
    by_week = "select strftime(date_trunc('week', merged_at), '%Y-%m-%d') as w, count(*) as n "
    by_week += f"from {PULLS} where merged_at is not null group by 1 order by 1"
    bv.fit_tile("work_by_week", chat=Writer(by_week), **_scope(db))
    by_stage = f"select stage, count(*) as n from {LEADS} group by stage"
    bv.fit_tile("leads_by_stage", chat=Writer(by_stage), **_scope(db))
    tiles = {t["id"]: t for t in bv.view(**_scope(db))["tiles"]}
    assert tiles["work_by_week"]["as_of"] == "2031-12-18"
    assert "as_of" not in tiles["leads_by_stage"]


def test_the_route_keeps_a_choice_only_past_the_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_api.routes import business_view as routes
    from fastapi import HTTPException

    client = _client(monkeypatch, "1")
    space = client.get("/v1/spaces").json()["spaces"][0]["id"]
    asked: list[str] = []

    def keep(_ask: Any, *, space_id: str, template: str) -> dict[str, Any] | None:
        asked.append(template)
        return {"id": template} if template in bv.TEMPLATES else None

    def refuse(_decision: Any) -> None:
        raise HTTPException(status_code=503, detail="gate_unavailable")

    monkeypatch.setattr(routes, "compliance_gate", lambda **_k: None)
    monkeypatch.setattr(routes, "business_template", keep)
    monkeypatch.setattr(routes, "enforce", refuse)
    path = f"/v1/business/{space}/template"
    assert client.post(path, json={"template": "service"}).status_code == 503
    assert asked == []
    monkeypatch.setattr(routes, "enforce", lambda _d: None)
    monkeypatch.setattr(routes, "guard_feature", lambda *_a: None)
    assert client.post(path, json={"template": "service"}).json() == {"id": "service"}
    assert client.post(path, json={"template": "nope"}).json()["detail"] == "template_not_found"
    gone = client.post("/v1/business/nope/template", json={"template": "service"})
    assert gone.json()["detail"] == "space_not_found"


def test_a_changed_question_is_worked_out_again(db: Path) -> None:
    sql = f"select stage, count(*) as leads from {LEADS} group by stage"
    bv.fit_tile("leads_by_stage", chat=Writer(sql), **_scope(db))
    store = bv._store(db, "s1")
    kept = json.loads(store.read_text(encoding="utf-8"))

    def status() -> str:
        store.write_text(json.dumps(kept), encoding="utf-8")
        tiles = {t["id"]: t["status"] for t in bv.view(**_scope(db))["tiles"]}
        return tiles["leads_by_stage"]

    assert status() == "ok"
    kept["tiles"]["leads_by_stage"]["asked"] = "An older wording?"
    assert status() == "refit"
    del kept["tiles"]["leads_by_stage"]["asked"]  # made before the wording was kept
    assert status() == "ok"
