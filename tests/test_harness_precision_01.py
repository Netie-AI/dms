"""HARNESS-PRECISION-01: fewer false refusals, exact projections, list vs total.

Generic harness/prompt checks. No per-question SQL, no gold SQL, no BIRD rows.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from dms_core.pii import classify_column, is_mask_token, mask_payload
from dms_executor.envelope import (
    _requests_multiple_rows,
    _requests_single_total,
    _should_demote_scalar_ask_got_ranking,
    _should_demote_shape_mismatch,
    assert_envelope_valid,
    build_answer_envelope,
)
from dms_executor.plain_figures import recover
from dms_executor.plain_path import (
    UNMASK_ALL,
    _Loop,
    join_fanout_reason,
    projection_trim_reason,
    run_plain,
)
from dms_executor.reconfirm import direct_abstain_reason, question_requests_pii
from test_plain_path_01 import Script, _answer, _quantities, _use

_RANKED_SQL = "SELECT sku, SUM(qty) AS qty FROM stock GROUP BY sku ORDER BY qty DESC"
_SCALAR_SQL = "SELECT SUM(qty) AS qty FROM stock"


def _stock_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table stock (sku text, name text, extra_id integer, qty integer)")
    con.execute("insert into stock values ('A', 'Alpha', 1, 10), ('B', 'Beta', 2, 4)")
    con.execute(
        "create table people (email text, full_name text, birth_date text, qty integer)"
    )
    con.execute(
        "insert into people values "
        "('ada@example.com', 'Ada Lovelace', '1815-12-10', 2)"
    )
    con.commit()
    con.close()


def test_projection_trim_reason_on_extra_columns_and_star() -> None:
    asked = "Show sku, name"
    extra = projection_trim_reason(
        "SELECT sku, name, extra_id FROM stock",
        ["sku", "name", "extra_id"],
        asked,
    )
    assert extra is not None
    assert "3" in extra
    assert "helper" in extra.lower() or "output" in extra.lower()
    assert projection_trim_reason(
        "SELECT sku, name FROM stock",
        ["sku", "name"],
        asked,
    ) is None
    star = projection_trim_reason("SELECT * FROM stock", ["sku", "name", "extra_id"], asked)
    assert star is not None
    assert "SELECT *" in star or "star" in star.lower() or "*" in star
    agg = projection_trim_reason(
        "SELECT sku, SUM(qty) AS qty FROM stock GROUP BY sku",
        ["sku", "qty"],
        "What is the total qty",
    )
    assert agg is not None
    two_totals = projection_trim_reason(
        "SELECT SUM(qty) AS qty, COUNT(*) AS n FROM stock",
        ["qty", "n"],
        "What is the total qty, plus the count",
    )
    assert two_totals is None


def test_run_plain_asks_once_to_trim_extra_columns(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)
    seen: list[str] = []

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([])
        last = script.calls[-1]["messages"][-1]
        payload = str(last.get("content") or "")
        if "projection:" in payload and "trim" not in seen:
            seen.append("trim")
            return _use("run_sql", {"sql": "select sku, name from stock"}, "2")
        if "sku" not in seen:
            seen.append("sku")
            return _use(
                "run_sql",
                {"sql": "select sku, name, extra_id from stock"},
                "1",
            )
        return _answer("sku A Alpha and sku B Beta", ())

    script = Script([_step])
    result = run_plain(
        "Show sku, name",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=script,
    )
    assert "trim" in seen
    assert result["abstained"] is False, result.get("text")
    cols = [set(row) for row in result["rows"]]
    assert cols and all(c == {"sku", "name"} for c in cols)
    assert all("extra_id" not in row for row in result["rows"])
    assert len(result["rows"]) == 2
    assert_envelope_valid(result["envelope"])


def test_pii_name_and_address_words_are_not_whole_answer_refusals() -> None:
    env = {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "source_lineage": {"sources": [{"source_id": "src_schools", "kind": "sqlite"}]},
    }
    assert question_requests_pii("What is the school street") is False
    assert question_requests_pii("List member names") is False
    assert direct_abstain_reason(env, "What is the school street") is None
    assert direct_abstain_reason(env, "List member names") is None
    assert question_requests_pii("List every customer email address") is True
    assert direct_abstain_reason(env, "List every customer email address") == "pii"
    assert question_requests_pii("What is the birth_date") is True
    assert question_requests_pii("Show the nric") is True
    assert question_requests_pii("What is the phone") is True


def test_week_ending_is_a_typed_date_birth_date_stays_pii() -> None:
    assert classify_column("week_ending", ["2026-12-13"]) is None
    assert classify_column("period_ending", ["2026-03-07"]) is None
    assert classify_column("birth_date", ["2026-12-13"]) == "dob"
    assert classify_column("date_of_birth", ["2010-01-01"]) == "dob"
    assert classify_column("street", ["123 Main Street"], table="schools") == "address"
    assert classify_column("email", ()) == "email"


def test_list_which_every_top_n_each_are_multi_row() -> None:
    assert _requests_multiple_rows("List every weekly till-sales record") is True
    # "which <plural>" alone is not a several-rows ask: one SKU below reorder is a
    # right answer (tests/test_c_loop_b_flag_off.py).
    assert _requests_multiple_rows("Which products are below reorder") is False
    assert _requests_multiple_rows(
        "Which products at which branches are below reorder, and how many units short"
    ) is True
    assert _requests_multiple_rows("which warehouse") is False
    assert _requests_multiple_rows("For every product, do till sales match stock") is True
    assert _requests_multiple_rows("top 3 schools by SAT") is True
    assert _requests_multiple_rows("qty for each sku") is True
    assert _requests_single_total("How many units short are we?") is True
    assert _requests_single_total(
        "Which products at which branches are below reorder, and how many units short"
    ) is False
    ranked = [{"sku": "A", "qty": 10}, {"sku": "B", "qty": 4}]
    assert (
        _should_demote_scalar_ask_got_ranking(
            question="How many units short are we?",
            sql=_RANKED_SQL,
            rows=ranked,
        )
        is True
    )
    assert (
        _should_demote_scalar_ask_got_ranking(
            question="Which products at which branches are below reorder, and how many units short",
            sql=_RANKED_SQL,
            rows=ranked,
        )
        is False
    )
    assert (
        _should_demote_shape_mismatch(
            question="List every weekly till-sales record",
            sql=_SCALAR_SQL,
            rows=[{"qty": 14}],
        )
        is True
    )


def test_mask_token_leak_recovers_from_rows(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([10])
        if tools == ["return_answer"]:
            return _answer("DMSMASK_unknown_99 is the top sku with 10", (10,))
        return _use("run_sql", {"sql": "select sku, qty from stock where sku = 'A'"}, "1")

    script = Script([_step])
    result = run_plain(
        "qty for sku A",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result.get("text")
    text = str(result["text"])
    assert "DMSMASK_" not in text
    assert "10" in text
    assert result["rows"]
    assert_envelope_valid(result["envelope"])


def test_invented_mask_token_does_not_unmask_to_a_fake_value() -> None:
    assert is_mask_token("DMSMASK_unknown_99") is True


def test_e4_prose_abstain_retries_compose_from_rows() -> None:
    rows = [{"sku": "A", "qty": 10}]
    env = build_answer_envelope(
        answer_id="ans_e4",
        text="The total is 999.00 which is not in the result.",
        badge="AI_SQL_RAN",
        sql_used="SELECT sku, qty FROM stock WHERE sku = 'A'",
        rows=rows,
        values=[{"value": 10}],
        ask_mode="live",
        route="sql",
        question="qty for sku A",
    )
    assert env["abstained"] is True
    notes = " ".join(str(a) for a in (env.get("assumptions") or []))
    assert "prose figure" in notes

    state = _Loop(
        question="qty for sku A",
        mapped={"masker": type("M", (), {"unmask": staticmethod(lambda t: t)})()},
        grants={"stock"},
        messages=[],
        space_id=None,
        unmask_columns={UNMASK_ALL},
    )
    state.rows = rows
    state.rows_masked = rows
    state.sql = "SELECT sku, qty FROM stock WHERE sku = 'A'"
    state.failed = "figure_not_in_rows"
    assert recover(state) is True
    assert "DMSMASK_" not in state.answer
    assert "10" in state.answer or "A" in state.answer


def test_facility_warehouse_branch_company_names_are_not_personal() -> None:
    hospital = "Hospital Seri Iskandar"
    assert classify_column("warehouse_name", [hospital]) is None
    assert classify_column("branch_name", ["Ipoh Branch"]) is None
    assert classify_column("company_name", ["Coral Bay Vaccines Sdn Bhd"]) is None
    assert classify_column("facility_name", ["Seri Iskandar Facility"]) is None
    assert classify_column("name", [hospital], table="warehouses") is None
    assert classify_column("customer_name", [hospital]) is None
    assert classify_column("customer_name", ["Ada Lovelace"]) == "name"
    assert classify_column("email", ["ada@example.com"]) == "email"
    assert classify_column("nric", ()) == "nric"
    got = mask_payload(
        text=f"{hospital} warehouse on time 40 of 50",
        rows=[{"warehouse_name": hospital, "on_time": 40, "n": 50}],
        name_values=[hospital, "Ada Lovelace"],
    )
    assert got["rows"][0]["warehouse_name"] == hospital
    assert hospital in str(got["text"])
    assert "DMSMASK_name_" not in str(got["text"])
    people = mask_payload(
        text="Ada Lovelace placed the order",
        rows=[{"customer_name": "Ada Lovelace", "qty": 2}],
    )
    assert people["rows"][0]["customer_name"] != "Ada Lovelace"
    assert str(people["rows"][0]["customer_name"]).startswith("DMSMASK_")


def test_first_hop_without_sql_is_nudged_once(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)
    seen: list[str] = []

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([10])
        if tools == ["return_answer"]:
            return _answer("sku A has qty 10", (10,))
        last = str(script.calls[-1]["messages"][-1].get("content") or "")
        if "Call run_sql" in last and "schema block" in last:
            seen.append("nudge")
            return _use("run_sql", {"sql": "select sku, qty from stock where sku = 'A'"}, "1")
        seen.append("talk")
        return {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "Name the tables, filters or grain you mean.",
                    },
                    "finish_reason": "stop",
                }
            ]
        }

    script = Script([_step])
    result = run_plain(
        "qty for sku A",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=script,
    )
    assert "talk" in seen
    assert "nudge" in seen
    assert result["abstained"] is False, result.get("text")
    assert "10" in str(result["text"])
    assert "name the tables" not in str(result["text"]).casefold()
    assert_envelope_valid(result["envelope"])


def test_thin_empty_result_does_not_ask_the_person_to_name_tables(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _stock_db(db)

    def _same(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        return _use("run_sql", {"sql": "select qty from stock where qty = 99"}, "1")

    result = run_plain(
        "qty",
        warehouse=db,
        grantable={"stock"},
        dialect="sqlite",
        chat=Script([_same]),
    )
    assert result["abstained"] is True
    assert result["ask_back"] is False
    text = str(result["text"]).casefold()
    assert "name the tables" not in text
    assert "filters or grain" not in text
    assert "enough to answer" not in text
    assert "no records matched" in text or "could not complete" in text
    assert result["rows"] == []


def test_email_and_select_star_pii_gates_stay_closed() -> None:
    env = {
        "abstained": False,
        "badge": "AI_SQL_RAN",
        "assumptions": [],
        "sql_used": "SELECT * FROM people",
    }
    assert direct_abstain_reason(env, "List every customer email") == "pii"
    assert classify_column("email", ()) == "email"
    assert classify_column("nric", ()) == "nric"
    assert classify_column("phone", ()) == "phone"
    assert classify_column("birth_date", ()) == "dob"


_FANOUT_SQL = (
    "SELECT p.branch_id, SUM(s.qty) AS qty "
    "FROM branch_stock s JOIN people_map p ON s.branch_id = p.branch_id "
    "GROUP BY p.branch_id"
)
_SAFE_SQL = "SELECT s.branch_id, SUM(s.qty) AS qty FROM branch_stock s GROUP BY s.branch_id"
_DISTINCT_DIM_SQL = (
    "SELECT d.branch_id, SUM(s.qty) AS qty FROM branch_stock s "
    "JOIN (SELECT branch_id FROM people_map GROUP BY branch_id) d "
    "ON s.branch_id = d.branch_id GROUP BY d.branch_id"
)


def _fanout_db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table branch_stock (branch_id text, qty real)")
    con.execute("insert into branch_stock values ('GT', 2785.0), ('PJ', 2270.0)")
    con.execute("create table people_map (branch_id text, person text)")
    con.execute(
        "insert into people_map values "
        "('GT', 'a'), ('GT', 'b'), ('PJ', 'c'), ('PJ', 'd')"
    )
    con.execute("create table branches (branch_id text primary key, name text)")
    con.execute("insert into branches values ('GT', 'George Town'), ('PJ', 'PJ SS2')")
    con.commit()
    con.close()


def test_join_fanout_reason_catches_2x_dimension_duplication(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _fanout_db(db)
    why = join_fanout_reason(_FANOUT_SQL, db, "sqlite")
    assert why is not None
    assert "fanout_refused" in why
    assert join_fanout_reason(_SAFE_SQL, db, "sqlite") is None
    assert join_fanout_reason(_DISTINCT_DIM_SQL, db, "sqlite") is None
    unique_dim = (
        "SELECT b.name, SUM(s.qty) AS qty FROM branch_stock s "
        "JOIN branches b ON s.branch_id = b.branch_id GROUP BY b.name"
    )
    assert join_fanout_reason(unique_dim, db, "sqlite") is None


def test_join_fanout_2x_sum_is_not_served_green(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _fanout_db(db)

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([2785.0, 2270.0])
        if tools == ["return_answer"]:
            return _answer("GT 2785.0 and PJ 2270.0", (2785.0, 2270.0))
        last = str(script.calls[-1]["messages"][-1].get("content") or "")
        if "fanout_refused" in last:
            return _use("run_sql", {"sql": _SAFE_SQL}, "2")
        return _use("run_sql", {"sql": _FANOUT_SQL}, "1")

    script = Script([_step])
    result = run_plain(
        "qty by branch",
        warehouse=db,
        grantable={"branch_stock", "people_map", "branches"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is False, result.get("text")
    blob = json.dumps(result["rows"]) + str(result["text"])
    assert "5570" not in blob
    assert "4540" not in blob
    qtys = {float(row["qty"]) for row in result["rows"]}
    assert qtys == {2785.0, 2270.0}
    assert_envelope_valid(result["envelope"])


def test_join_fanout_leftover_after_one_rewrite_abstains(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _fanout_db(db)
    other = (
        "SELECT p.person, SUM(s.qty) AS qty FROM branch_stock s "
        "JOIN people_map p ON s.branch_id = p.branch_id GROUP BY p.person"
    )

    def _step(_messages: list[dict[str, Any]]) -> dict[str, Any]:
        last = str(script.calls[-1]["messages"][-1].get("content") or "")
        if "fanout_refused" in last:
            return _use("run_sql", {"sql": other}, "2")
        return _use("run_sql", {"sql": _FANOUT_SQL}, "1")

    script = Script([_step])
    result = run_plain(
        "qty by branch",
        warehouse=db,
        grantable={"branch_stock", "people_map"},
        dialect="sqlite",
        chat=script,
    )
    assert result["abstained"] is True
    text = str(result["text"]).casefold()
    assert "5570" not in text
    assert "4540" not in text
    assert "more than once" in text or "fanout" in str(result.get("envelope") or {}).casefold()
    notes = " ".join(str(a) for a in (result["envelope"].get("assumptions") or []))
    assert "fanout_refused" in notes
    assert result["rows"] == []
