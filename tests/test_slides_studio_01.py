"""SLIDES-STUDIO-01: figures come from rows that were read again, and the model cannot add one."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from dms_core import deck_design, deck_engine, slides
from dms_core.create_generator import GeneratorError

ROWS = [
    {"customer": "Alpha", "sales_rm": "200025.14"},
    {"customer": "Beta", "sales_rm": "119442.10"},
    {"customer": "Gamma", "sales_rm": "111843.11"},
]
SQL = "SELECT customer, sales_rm FROM bronze.sales WHERE year = 2026 LIMIT 3"
SAID = "Alpha led 2026 with RM 200,025.14, ahead of Beta. Next year it will reach RM 900,000."


def _spec(n: int = 3) -> dict[str, Any]:
    layouts = ["cover", "auto", "closing", "auto"]
    return {
        "kind": "deck",
        "meta": {"title": "T", "lang": "en"},
        "style": {"pack": "light-executive-insight"},
        "slides": [
            {"layout": layouts[i], "title": f"Alpha part {'abcd'[i]}", "items": [{"title": "x"}]}
            for i in range(n)
        ],
    }


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The deck engine's four answers, with no browser behind them."""
    seen: dict[str, Any] = {"fails": 0, "composed": None}

    def compose(evidence: dict[str, Any]) -> dict[str, Any]:
        seen["composed"] = evidence
        return {"spec": _spec(), "notes": []}

    def preview(spec: dict[str, Any], *, width: int = 1600) -> tuple[dict[str, Any], list[str]]:
        return {"fails": seen["fails"], "score": 90, "repair": ["too long"]}, [
            f"data:{i}" for i, _ in enumerate(spec["slides"])
        ]

    monkeypatch.setattr(deck_engine, "compose", compose)
    monkeypatch.setattr(deck_engine, "preview", preview)
    monkeypatch.setattr(deck_engine, "fetch_skills", lambda kind: {"prompt": "p", "version": "1"})
    return seen


def _run(text: str = SAID) -> dict[str, Any]:
    ask = {"question": "Top 3 customers in 2026?", "text": text, "sql": SQL}
    parts, left = slides.collect([ask], space_id="s", run_sql=lambda **_: {"rows": ROWS})
    assert left == []
    return slides.new_run(parts, title="", org="Demo", space_id="s", maker="a@b.example")


def _reply(spec: dict[str, Any]) -> dict[str, Any]:
    return {"choices": [{"message": {"content": json.dumps(spec)}}]}


def test_a_sentence_with_a_figure_that_is_not_in_the_rows_is_left_out(engine: Any) -> None:
    part = _run()["evidence"]["sections"][0]
    assert part["title"] == "Alpha led 2026 with RM 200,025.14, ahead of Beta"
    assert "900,000" not in json.dumps(part)


def test_a_chart_is_made_of_the_rows_that_were_read_again(engine: Any) -> None:
    chart = _run()["evidence"]["sections"][0]["charts"][0]
    assert chart["x"] == "customer" and chart["series"] == ["sales_rm"]
    assert chart["rows"][0]["sales_rm"] == 200025.14


def test_an_answer_that_cannot_be_read_again_is_named_and_no_figures_is_said() -> None:
    def refuse(**_: Any) -> dict[str, Any]:
        raise ValueError("not granted")

    parts, left = slides.collect(
        [{"question": "Salaries?", "sql": SQL, "text": "RM 5"}], space_id="s", run_sql=refuse
    )
    assert (parts, left) == ([], ["Salaries?"])
    with pytest.raises(slides.SlidesError, match="no_figures"):
        slides.new_run(parts, title="", org="", space_id="s", maker="")


def test_the_first_deck_needs_no_model_and_a_change_is_kept_with_a_way_back(engine: Any) -> None:
    run = _run()
    first = list(slides.start(run))
    assert [e["type"] for e in first] == ["deck", "slide", "slide", "slide"]
    assert first[0]["by"] == "engine"
    asked: list[str] = []

    def shorter(body: dict[str, Any], _key: str) -> Any:
        asked.append(body["messages"][1]["content"])
        return _reply(_spec(2))

    out = list(slides.design(run, api_key="ov_x", ask="Make it shorter", transport=shorter))
    assert out[0]["by"] == "model" and len(out) == 3
    assert "<change_request>" in asked[0] and "Make it shorter" in asked[0]
    back = list(slides.undo(run))
    assert back[0]["by"] == "engine" and len(back) == 4
    with pytest.raises(slides.SlidesError, match="nothing_to_undo"):
        list(slides.undo(run))


@pytest.mark.parametrize("why", ["figure", "unreadable", "engine", "busy"])
def test_a_refused_design_leaves_the_deck_as_it_was(engine: Any, why: str) -> None:
    run = _run()
    list(slides.start(run))
    before = copy.deepcopy(slides.current(run))
    tries: list[int] = []

    def send(_body: dict[str, Any], _key: str) -> Any:
        tries.append(1)
        if why == "busy":
            raise GeneratorError("ov_busy")
        if why == "unreadable":
            return {"choices": [{"message": {"content": "sorry"}}]}
        spec = _spec(2)
        if why == "figure":
            spec["slides"][0]["title"] = "Sales will be RM 9,999,999"
        else:
            engine["fails"] = 1
        return _reply(spec)

    out = list(slides.design(run, api_key="ov_x", transport=send))
    code = {"figure": "figure_not_in_data", "busy": "ov_busy"}.get(why, "design_refused")
    assert out == [{"type": "kept", "code": code}]
    assert len(tries) == (1 if why == "busy" else slides._TRIES)
    assert slides.current(run) == before


def test_the_engines_own_ids_are_not_figures(engine: Any) -> None:
    run = _run()
    spec = _spec()
    spec["slides"][1]["result_id"] = "part-1"
    assert deck_design.spec_issues(spec, run["evidence"]) == []
    spec["slides"][1]["title"] = "Alpha is part 1 of 7,777"
    assert deck_design.spec_issues(spec, run["evidence"]) != []


def test_a_look_changes_the_pack_and_an_unknown_one_is_refused(engine: Any) -> None:
    run = _run()
    list(slides.start(run))
    out = list(slides.change_look(run, "dark"))
    assert out[0]["look"] == "dark"
    assert slides.current(run)["style"]["pack"] == slides.LOOKS["dark"]
    with pytest.raises(slides.SlidesError, match="look_unknown"):
        list(slides.change_look(run, "../x"))


def test_off_unless_the_digit_1_and_the_engine_is_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_CREATE_DECK_ENGINE", "1")
    monkeypatch.setenv("DECK_ENGINE_URL", "http://127.0.0.1:1")
    for value, on in (("1", True), ("true", False), ("", False), (" 1", False)):
        monkeypatch.setenv("DMS_SLIDES", value)
        assert slides.enabled() is on
    monkeypatch.setenv("DMS_SLIDES", "1")
    monkeypatch.delenv("DMS_CREATE_DECK_ENGINE")
    assert slides.enabled() is False


def test_an_answer_from_a_connected_database_is_read_again_there(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from dms_api.wiring import rows_again
    from dms_core.people_map import InplaceSourceConfig, reset_space_maps, space_map_store
    from dms_executor.inplace_query import reset_inplace_cache

    path = tmp_path / "shop.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sales (region TEXT, email TEXT, total INTEGER)")
    people = [("North", "ann.lee@example.com", 7), ("South", "bo@example.com", 9)]
    con.executemany("INSERT INTO sales VALUES (?, ?, ?)", people)
    con.commit()
    con.close()
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "lake.duckdb"))
    reset_space_maps()
    reset_inplace_cache()
    try:
        space_map_store().register_inplace_source(
            InplaceSourceConfig(
                source_id="src_shop",
                space_id="sp",
                alias="shop",
                name="Shop",
                kind="sqlite",
                database=str(path),
            )
        )

        class Ask:
            _warehouse = None

        def again(*, space_id: str, sql: str) -> dict[str, Any]:
            return rows_again(Ask(), space_id=space_id, sql=sql, caller=None)

        by_region = "SELECT region, total FROM shop.sales ORDER BY total DESC"
        asked = [
            {"question": q, "text": "", "sql": sql}
            for q, sql in (
                ("Sales by region?", by_region),
                ("Who?", "SELECT email AS contact, total FROM shop.sales"),
                ("Gone?", "DELETE FROM shop.sales"),
            )
        ]
        sections, left_out = slides.collect(asked, space_id="sp", run_sql=again)
    finally:
        reset_space_maps()
        reset_inplace_cache()
    assert [s["title"] for s in sections] == ["Sales by region?", "Who?"]
    assert "South" in json.dumps(sections[0]) and "example.com" not in json.dumps(sections[1])
    assert left_out == ["Gone?"]


def test_the_model_reads_only_the_parts_of_the_guide_a_chat_deck_uses() -> None:
    guide = "Guide\n\n## 2. Titles\na\n\n## 6. Packed pages (x)\nb"
    guide += "\n\n## House library (y)\nc\n\n## Output\nd"
    assert slides._guide(guide) == "Guide\n\n## 2. Titles\na\n\n## Output\nd"
    assert slides._guide("no headings") == "no headings"


def test_a_title_rests_on_a_figure_of_the_rows() -> None:
    rows = [{"quarter": "Q1", "sales": 9}, {"quarter": "Q2", "sales": 4}]
    rising = slides._section(1, "Sales by quarter in 2026?", "Sales rose all through 2026.", rows)
    assert rising["title"] == "Sales by quarter in 2026?"
    finding = slides._section(1, "Sales by quarter in 2026?", "Q1 was the best at 9.", rows)
    assert finding["title"] == "Q1 was the best at 9"
    long = "In 2026, the sales of the year were led by Q1 with 9, followed by Q2 with 4"
    text = f"I looked at two quarters. {long}{' or so' * 9}."
    led = slides._section(1, "Sales by quarter in 2026?", text, rows)
    assert led["title"] == "In 2026, the sales of the year were led by Q1 with 9"


def test_a_design_may_say_top_5_when_the_person_did_and_no_sum_from_a_question() -> None:
    asked = "Who are the top 5 in 2026, and did we sell RM 9,999,999?"
    part = slides._section(1, asked, "", [{"who": "A", "sales": 41}, {"who": "B", "sales": 12}])
    run = slides.new_run([part], title="", org="", space_id="sp", maker="")
    judged = slides._judged(run)
    deck = {"kind": "deck", "slides": [{"layout": "cover", "title": "The top 5 in 2026"}]}
    assert deck_design.spec_issues(deck, judged) == []
    deck["slides"][0]["title"] = "We sold RM 9,999,999"
    assert deck_design.spec_issues(deck, judged) != []


def test_a_hidden_cell_says_so_and_an_answer_of_hidden_cells_is_left_out() -> None:
    held = {
        "a": [{"who": "DMSMASK_name_01", "sales": 9}, {"who": "DMSMASK_name_02", "sales": 4}],
        "b": [{"who": "DMSMASK_unknown_01", "sales": "DMSMASK_unknown_02"}],
    }
    asked = [{"question": q, "text": "", "sql": q} for q in held]
    sections, left_out = slides.collect(
        asked, space_id="sp", run_sql=lambda space_id, sql: {"rows": held[sql]}
    )
    assert left_out == ["b"]
    assert "DMSMASK" not in json.dumps(sections) and "(hidden)" in json.dumps(sections)


def test_the_sql_an_answer_showed_goes_back_to_mysql(monkeypatch: pytest.MonkeyPatch) -> None:
    """In MySQL "type" is a text, so the same SQL grouped nothing and the answer was left out."""
    from dms_executor import inplace_query as iq

    plan = {"mysql_dialect": {"read": "mysql", "target": "mysql"}, "tables": {}}
    ran: list[tuple[str, str]] = []

    def execute(sql: str, catalog: Any) -> Any:
        ran.append((iq._read_dialect(catalog), sql))
        if sql.startswith("SELECT bad") and len(ran) == 1:
            raise iq.InplaceQueryError("sql_not_analyzable", "")
        return "rows"

    monkeypatch.setattr(iq, "execute_space_sql", execute)
    sql = 'SELECT "type", COUNT(*) AS n FROM rfam.family AS family GROUP BY "type"'
    assert iq.execute_served_sql(sql, plan) == "rows"
    assert ran == [("mysql", sql.replace('"', "`"))]
    ran.clear()
    assert iq.execute_served_sql("SELECT bad", plan) == "rows"
    assert [read for read, _ in ran] == ["mysql", "duckdb"]
    ran.clear()
    iq.execute_served_sql(sql, {"tables": {}})
    assert ran == [("duckdb", sql)]
