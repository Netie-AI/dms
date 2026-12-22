"""Second-pair-of-eyes check of draft PR 1054 (business view, look-alike values, peek_sql).

Written by a checker who did not write the code (crew issue #3). Each ``xfail`` is a break
that was run and seen, with the reason. The tests that pass lock in what held under attack.
The model is scripted; every SQL runs on a real DuckDB file.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import threading
import time
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import business_view as bv
from dms_executor.plain_path import reset_cache, run_plain, schema_map
from dms_executor.value_lookalikes import alike, left_out

GRANTS = {"bronze.bills", "bronze.firms"}
BY_MONTH = "select month, sum(amount) as sales from bronze.bills group by month order by month"
BY_FIRM = (
    "select f.firm, sum(b.amount) as owed from bronze.bills b "
    "join bronze.firms f on f.firm_id = b.firm_id where b.amount > 0 group by f.firm order by 2"
)
OWED = (
    "select sum(amount) as outstanding, "
    "sum(amount) filter (where month < '2031-02') as overdue from bronze.bills"
)


def _make(path: Path, *, rows: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(
        "create schema bronze;"
        "create table bronze.bills (month varchar, amount double, firm_id bigint);"
        "create table bronze.firms (firm_id bigint, firm varchar);"
        "create table bronze.private (pay double);"
    )
    if rows:
        con.execute(
            "insert into bronze.bills values ('2031-01', 100, 1), ('2031-02', 250, 2);"
            "insert into bronze.firms values (1, 'Alpha'), (2, 'Beta');"
            "insert into bronze.private values (9999);"
        )
    con.close()
    return path


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DMS_RESULT_STORE", str(tmp_path / "results"))
    monkeypatch.delenv("DMS_BUSINESS_VIEW_DIR", raising=False)
    reset_cache()
    return _make(tmp_path / "w" / "lake.duckdb")


def _reply(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    message = {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": fn}]}
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}]}


class Writer:
    """Writes one SQL for a tile and a plain answer over its rows."""

    def __init__(self, sql: str) -> None:
        self.sql = sql

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        names = [t["function"]["name"] for t in tools]
        if names == ["list_quantities"]:
            return _reply("list_quantities", {"quantities": []})
        if names == ["return_answer"]:
            args = {"direct_answer": "Here they are.", "explanation": "none"}
            args |= {"chart_hint": "none", "caveats": "none", "figures": []}
            return _reply("return_answer", args)
        return _reply("run_sql", {"sql": self.sql})


def _scope(db: Path, **over: Any) -> dict[str, Any]:
    return {"space_id": "s1", "warehouse": db, "grantable": GRANTS, "dialect": "duckdb"} | over


def _keep(db: Path, tile_id: str, sql: str) -> None:
    bv._save(bv._store(db, "s1"), {"tiles": {tile_id: {"status": "ok", "sql": sql}}})


def _tile(db: Path, tile_id: str, **over: Any) -> dict[str, Any]:
    return next(t for t in bv.view(**_scope(db, **over))["tiles"] if t["id"] == tile_id)


def _sql(db: Path, statement: str) -> None:
    con = duckdb.connect(str(db))
    con.execute(statement)
    con.close()


def _advise(db: Path, *points: Any, heard: list[str] | None = None) -> dict[str, Any]:
    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        if heard is not None:
            heard.append(str(messages[1]["content"]))
        return _reply("give_insights", {"insights": list(points)})

    return bv.insights(chat=chat, **_scope(db))


def _point(headline: str = "Chase Beta", **over: Any) -> dict[str, Any]:
    base = {
        "headline": headline,
        "because": "Beta owes 250.",
        "do_next": "Call Beta this week.",
        "tile": "overdue_customers",
        "tone": "risk",
        "subject": "Beta",
    }
    return base | over


# ====================================================================== 1. lost grant
def test_lost_grant_sends_no_rows_of_that_tile_to_the_model(db: Path) -> None:
    """HELD. The insight call after a grant is lost carries none of the lost tile's rows."""
    _keep(db, "overdue_customers", BY_FIRM)
    _keep(db, "sales_by_month", BY_MONTH)
    _advise(db, _point())
    assert bv.follow("Chase Beta", **_scope(db)) is not None
    heard: list[str] = []
    narrowed = {"grantable": {"bronze.bills"}}

    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        heard.append(str(messages[1]["content"]))
        return _reply("give_insights", {"insights": []})

    bv.insights(chat=chat, **_scope(db, **narrowed))
    assert 'id="sales_by_month"' in heard[0]
    assert "overdue_customers" not in heard[0] and "Beta" not in heard[0]
    assert bv.follow("Chase Beta", **_scope(db, **narrowed)) is None


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: duckdb_tables() is a table function, not a table, so check_sql lets it "
    "through. A kept (or model-written) tile lists every table in the file, ungranted ones "
    "included, with their row counts.",
)
def test_a_tile_cannot_list_ungranted_tables(db: Path) -> None:
    _keep(db, "sales_by_category", "select table_name, estimated_size from duckdb_tables()")
    tile = _tile(db, "sales_by_category")
    assert "private" not in json.dumps(tile["rows"])


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: peek_sql runs duckdb_tables() with no grant at all and shows the model "
    "the names and sizes of tables the Space never granted.",
)
def test_a_peek_cannot_list_ungranted_tables(db: Path) -> None:
    seen: list[str] = []

    def model(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        seen.extend(str(m["content"]) for m in messages if m["role"] == "tool")
        names = [t["function"]["name"] for t in tools]
        if "peek_sql" not in names:
            return _reply(names[0], {})
        if not seen:
            return _reply("peek_sql", {"sql": "select table_name from duckdb_tables()"})
        message = {"role": "assistant", "content": "I cannot answer."}
        return {"choices": [{"message": message, "finish_reason": "stop"}]}

    run_plain(
        "How much do I pay staff?",
        warehouse=db,
        grantable={"bronze.bills"},
        dialect="duckdb",
        space_id="s1",
        session_id=None,
        chat=model,
    )
    assert seen and "private" not in " ".join(seen)


# ====================================================================== 2. kept SQL edited
@pytest.mark.parametrize(
    "sql",
    [
        "select 'x' as a, v from read_csv_auto('/etc/hostname')",
        "select 'x' as a, v from '/etc/hostname'",
        "select 'x' as a, content from read_text('/etc/hostname')",
        "select 'x' as a, file from glob('/etc/*')",
        "select 'x' as a, pay from BRONZE.PRIVATE",
        'select \'x\' as a, pay from "bronze"."private"',
        "select 'x' as a, pay from lake.bronze.private",
        "with b as (select * from bronze.private) select 'x' as a, pay from b",
        "select month, amount from bronze.bills union all select 'x', pay from bronze.private",
        "select month, (select max(pay) from bronze.private) as p from bronze.bills",
        "select 'x' as a, count(*) as n from information_schema.tables",
        "select 'x' as a, getenv('HOME') as h",
        "copy (select * from bronze.bills) to '/tmp/crew3_copy_out.csv'",
        "attach ':memory:' as m",
        "update bronze.bills set amount = 0",
        "insert into bronze.bills values ('x', 1, 1)",
        "drop table bronze.bills",
        "create table bronze.x as select 1",
        "pragma database_list",
        "set memory_limit='1GB'",
        "install httpfs",
        "select month, sum(amount) from bronze.bills group by month; delete from bronze.bills",
    ],
)
def test_an_edited_kept_query_cannot_read_more_or_write(db: Path, sql: str) -> None:
    """HELD. Every edit that reads another table, a file, or writes is refused on view."""
    _keep(db, "sales_by_month", sql)
    tile = _tile(db, "sales_by_month")
    assert (tile["status"], tile["rows"], tile["sql"]) == ("refit", [], "")
    con = duckdb.connect(str(db), read_only=True)
    assert con.execute("select count(*) from bronze.bills").fetchone() == (2,)
    assert con.execute("select count(*) from duckdb_tables()").fetchone() == (3,)
    con.close()
    assert not Path("/tmp/crew3_copy_out.csv").exists()


@pytest.mark.parametrize(
    ("tile_id", "sql"),
    [
        (
            "top_customers",
            "select f.firm, sum(b.amount) as s from bronze.bills b "
            "cross join bronze.firms f group by 1",
        ),
        (
            "sales_by_month",
            "select b.month, sum(b.amount) as s from bronze.bills b, bronze.bills c group by 1",
        ),
    ],
)
def test_fit_refuses_a_fan_out_join(db: Path, tile_id: str, sql: str) -> None:
    """HELD. The fit path refuses a join that counts each row more than once."""
    assert bv.fit_tile(tile_id, chat=Writer(sql), **_scope(db))["status"] == "misfit"


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: view re-checks kept SQL with check_sql only (read-only, granted tables). "
    "It skips the join, union and repeated-input guards the fit ran, so a kept query edited "
    "to a cross join or self join is served as ok with doubled figures (Alpha 350, Beta 350).",
)
@pytest.mark.parametrize(
    ("tile_id", "sql"),
    [
        (
            "top_customers",
            "select f.firm, sum(b.amount) as s from bronze.bills b "
            "cross join bronze.firms f group by 1",
        ),
        (
            "sales_by_month",
            "select b.month, sum(b.amount) as s from bronze.bills b, bronze.bills c group by 1",
        ),
    ],
)
def test_view_refuses_what_fit_refuses(db: Path, tile_id: str, sql: str) -> None:
    _keep(db, tile_id, sql)
    assert _tile(db, tile_id)["status"] == "refit"


# ====================================================================== 3. two saves at once
def test_two_tiles_fitted_at_once_in_one_process_are_both_kept(db: Path) -> None:
    """HELD. _save holds one lock over read, merge and write inside a process."""
    go = threading.Barrier(8)

    def save(i: int) -> None:
        go.wait()
        bv._save(bv._store(db, "s1"), {"tiles": {f"t{i}": {"status": "ok", "sql": "x"}}})

    threads = [threading.Thread(target=save, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(bv._load(bv._store(db, "s1"))["tiles"]) == 8


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: follow() reads the page, checks for an existing action, then saves, with "
    "no lock across the three. Two clicks on 'I'm doing this' at the same moment keep two "
    "actions for one point (FastAPI runs sync routes on a thread pool).",
)
def test_two_clicks_at_once_keep_one_action(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _keep(db, "overdue_customers", BY_FIRM)
    _advise(db, _point())
    real = bv.view
    both = threading.Barrier(2)

    def slow_view(**kw: Any) -> dict[str, Any]:
        got = real(**kw)
        try:
            both.wait(timeout=5)
        except threading.BrokenBarrierError:
            pass
        return got

    monkeypatch.setattr(bv, "view", slow_view)
    ids: list[str] = []
    threads = [
        threading.Thread(target=lambda: ids.append(bv.follow("Chase Beta", **_scope(db))["id"]))
        for _ in range(2)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    monkeypatch.setattr(bv, "view", real)
    assert len(bv.view(**_scope(db))["actions"]) == 1
    assert len(set(ids)) == 1


def _save_many(path: str, tag: str, n: int, go: Any) -> None:
    go.wait()
    for i in range(n):
        bv._save(Path(path), {"tiles": {f"{tag}{i}": {"status": "ok"}}})


@pytest.mark.xfail(
    strict=False,
    reason="BROKE (only with more than one API process): _save's lock is a threading.Lock, "
    "so two worker processes read, merge and replace the same JSON file and lose each "
    "other's writes. Seen: 400 saves kept 249 and 295. Timing-dependent, hence not strict.",
)
def test_two_processes_saving_at_once_lose_nothing(tmp_path: Path) -> None:
    store = tmp_path / "business_view" / "s1.json"
    ctx = mp.get_context("spawn")
    go = ctx.Event()
    procs = [ctx.Process(target=_save_many, args=(str(store), t, 600, go)) for t in "ab"]
    [p.start() for p in procs]
    time.sleep(3)
    go.set()
    [p.join(timeout=120) for p in procs]
    assert len(bv._load(store).get("tiles", {})) == 1200


# ====================================================================== 4. rounded / words
@pytest.mark.parametrize(
    ("because", "kept"),
    [
        ("Beta owes 250.", True),
        ("Beta owes RM 250.00.", True),
        ("The two owe 350 together.", True),  # a column total: backed by the rows
        ("Beta owes about 300.", False),
        ("Beta owes 249.", False),
        ("Beta owes 250.4.", False),
        ("Beta owes 250,000.", False),
        ("Beta owes 25% of it.", False),
    ],
)
def test_digits_in_an_insight_are_checked_against_its_tile(
    db: Path, because: str, kept: bool
) -> None:
    """HELD for digits: exact, grouped or currency forms are kept, a wrong rounding goes."""
    _keep(db, "overdue_customers", BY_FIRM)
    out = _advise(db, _point(because=because))
    assert (len(out["points"]), out["dropped"]) == ((1, 0) if kept else (0, 1))


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: the insight figure check only reads digit literals. A figure written in "
    "words, with a k/m suffix, as a multiple, or in Chinese numerals is never checked, so "
    "a made-up figure is kept and shown (the module says it is dropped).",
)
@pytest.mark.parametrize(
    "because",
    [
        "Beta owes seven hundred and seventy-seven.",
        "Beta owes RM500k.",
        "Beta owes 1.2m.",
        "Beta owes 3x what Alpha does.",
        "Beta owes 七百.",
    ],
)
def test_a_figure_in_words_or_with_a_suffix_is_checked_too(db: Path, because: str) -> None:
    _keep(db, "overdue_customers", BY_FIRM)
    out = _advise(db, _point(because=because))
    assert out["points"] == [] and out["dropped"] == 1


# ====================================================================== 5. three spellings
@pytest.fixture
def penang(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("DMS_RESULT_STORE", str(tmp_path / "results"))
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    reset_cache()
    path = tmp_path / "shop.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "create table shops (state varchar, amount integer);"
        "insert into shops values ('Pulau Pinang', 5), ('Penang', 7), ('槟城', 11),"
        " ('P. Pinang', 13), ('pulau pinang', 17), ('Kedah', 19);"
    )
    con.close()
    return path


def test_all_three_language_spellings_are_listed_to_the_writer(penang: Path) -> None:
    """HELD. The schema block lists every writing of a short text column, so the model sees
    the Malay, English and Chinese names. This listing is the only defence for translations."""
    text = schema_map(penang, {"shops"}, dialect="duckdb", space_id=None, ontology_items=[])
    line = next(x for x in text["prefix"].splitlines() if x.strip().startswith("state "))
    assert "all values:" in line
    for value in ("Pulau Pinang", "Penang", "槟城", "P. Pinang", "pulau pinang"):
        assert value in line


def test_malay_short_forms_are_disclosed_and_translations_are_not(penang: Path) -> None:
    """HELD as designed (data only, no word list): short forms and case variants of the Malay
    name are told; 'Penang' and '槟城' are not look-alikes of 'Pulau Pinang' by data alone."""
    sql = "select sum(amount) from shops where state = 'Pulau Pinang'"
    found = left_out(sql, penang, grantable={"shops"}, dialect="duckdb")
    assert [f.left_out for f in found] == [("P. Pinang", "pulau pinang")]
    sql = "select sum(amount) from shops where state = 'Penang'"
    assert left_out(sql, penang, grantable={"shops"}, dialect="duckdb") == []


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: value_lookalikes' own docstring names S'gor-style short forms as the case "
    "it exists for, but the apostrophe splits S'gor into two words and alike() says no.",
)
def test_the_short_form_the_module_names_is_alike() -> None:
    assert alike("S'gor", "Selangor")


# ====================================================================== 6. empty warehouse
def test_a_warehouse_with_no_tables_shows_the_template_and_calls_no_model(
    tmp_path: Path,
) -> None:
    """HELD. No table, no grant: every tile is unfitted and advice makes no call."""
    path = tmp_path / "w" / "empty.duckdb"
    path.parent.mkdir()
    duckdb.connect(str(path)).close()

    def never(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise AssertionError("model was called")

    scope = _scope(path, grantable=set())
    seen = bv.view(**scope)
    assert {t["status"] for t in seen["tiles"]} == {"unfitted"}
    assert (seen["tables"], seen["actions"], seen["insights"]) == (0, [], None)
    assert bv.insights(chat=never, **scope)["failed"] == "no_tiles"


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: on tables that hold no rows yet, a series, rank or totals tile is fitted "
    "as 'misfit' (the page says the AI could not write it) because the refusal reason "
    "empty_result is not in _NO_DATA; only table tiles get the empty-list case.",
)
@pytest.mark.parametrize(
    ("tile_id", "sql"), [("owed", OWED), ("sales_by_month", BY_MONTH), ("top_customers", BY_FIRM)]
)
def test_empty_tables_are_not_reported_as_the_writers_fault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tile_id: str, sql: str
) -> None:
    monkeypatch.setenv("DMS_RESULT_STORE", str(tmp_path / "results"))
    reset_cache()
    path = _make(tmp_path / "w" / "lake.duckdb", rows=False)
    assert bv.fit_tile(tile_id, chat=Writer(sql), **_scope(path))["status"] != "misfit"


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: when the data behind a fitted totals tile is emptied, SUM gives one row of "
    "NULLs; shape_problem calls that not_one_row_of_figures and view says 'refit', which "
    "the page offers to re-fit with a model call. A series tile in the same state says "
    "'empty'.",
)
def test_a_totals_tile_over_emptied_data_is_empty_not_refit(db: Path) -> None:
    _keep(db, "owed", OWED)
    assert _tile(db, "owed")["status"] == "ok"
    _sql(db, "delete from bronze.bills")
    assert _tile(db, "owed")["status"] == "empty"


# ====================================================================== 7. renamed customer
def test_a_customer_who_pays_leaves_the_list(db: Path) -> None:
    """HELD. A paid-up customer reads as gone, with the figure then kept."""
    _keep(db, "overdue_customers", BY_FIRM)
    _advise(db, _point())
    took = bv.follow("Chase Beta", **_scope(db))
    assert took is not None and took["before"] == 250
    _sql(db, "update bronze.bills set amount = 0 where firm_id = 2")
    act = bv.view(**_scope(db))["actions"][0]
    assert (act["before"], act["now"], act["gone"]) == (250, None, True)


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: an action follows its customer by display name. Renaming 'Beta' to "
    "'Beta Sdn Bhd' (still owing 250) reads exactly like paying up: gone=True on the page "
    "('no longer in Who to chase') and left_the_list=true in the next advice prompt.",
)
def test_a_renamed_customer_is_not_reported_as_off_the_list(db: Path) -> None:
    _keep(db, "overdue_customers", BY_FIRM)
    _advise(db, _point())
    assert bv.follow("Chase Beta", **_scope(db)) is not None
    _sql(db, "update bronze.firms set firm = 'Beta Sdn Bhd' where firm_id = 2")
    act = bv.view(**_scope(db))["actions"][0]
    assert act["gone"] is False


# ====================================================================== 8. long headline
@pytest.mark.xfail(
    strict=True,
    reason="BROKE: insights() keeps a headline of any length, but POST /actions caps "
    "headline at 400 characters. A long headline is shown with an 'I'm doing this' button "
    "that can only ever get 422.",
)
def test_every_kept_headline_can_be_taken_up_through_the_route(db: Path) -> None:
    from dms_api.routes.business_view import FollowBody

    _keep(db, "overdue_customers", BY_FIRM)
    out = _advise(db, _point(" ".join(["Beta"] * 120)))
    for point in out["points"]:
        FollowBody(headline=point["headline"])


@pytest.mark.xfail(
    strict=True,
    reason="BROKE: points are found by headline. Two points with one headline (Beta and "
    "Alpha) are both kept; following either takes up the first, the page then marks both "
    "'You are on this', and the second can never be followed.",
)
def test_two_points_with_one_headline_can_each_be_followed(db: Path) -> None:
    _keep(db, "overdue_customers", BY_FIRM)
    alpha = _point("Chase them", subject="Alpha", because="Alpha owes 100.")
    out = _advise(db, _point("Chase them"), alpha)
    assert len({p["headline"] for p in out["points"]}) == len(out["points"])


# ====================================================================== cost of a page open
@pytest.mark.xfail(
    strict=True,
    reason="BROKE (storage): every page open re-runs each tile through plain_path._execute, "
    "which writes a new Parquet and meta file per tile to the result store. The view never "
    "returns the result id, so the copies are unreachable, and nothing prunes them.",
)
def test_opening_the_page_twice_does_not_grow_the_result_store(db: Path, tmp_path: Path) -> None:
    _keep(db, "sales_by_month", BY_MONTH)
    _keep(db, "overdue_customers", BY_FIRM)
    bv.view(**_scope(db))
    before = len(list((tmp_path / "results").iterdir()))
    for _ in range(3):
        bv.view(**_scope(db))
    assert len(list((tmp_path / "results").iterdir())) == before
