"""TRIAL-01: staff names, contact people and pay are personal data.

A new company's scan found the phone numbers and missed the names and the
salaries. Pay is masked row by row; a total over three or more people stays a
figure, because that is what HR reports on.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
from dms_core.pii import Masker, classify_column, mask_payload
from dms_executor import verified_queries as vq
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import (
    _Loop,
    _mask_row,
    _output_lineage,
    reset_cache,
    run_plain,
    schema_map,
)

GRANTS = {"emp_mst", "payroll"}


@pytest.mark.parametrize(
    ("table", "column", "kind"),
    [
        ("bronze.hr_emp_mst", "emp_nm", "name"),
        ("bronze.erp_cust_mst", "contact_person", "name"),
        ("bronze.x_staff", "staff_name", "name"),
        ("bronze.x_employee_master", "full_nm", "name"),
        ("bronze.hr_emp_mst", "basic_sal", "pay"),
        ("bronze.hr_payroll", "gross_pay", "pay"),
        ("bronze.hr_payroll", "net_pay", "pay"),
        ("bronze.hr_payroll", "net_amount", "pay"),
        ("bronze.hr_employees", "monthly_salary", "pay"),
        ("bronze.hr_salary_history", "base_salary_annual", "pay"),
        ("bronze.x_agents", "agent_name", "name"),
        ("bronze.x_accounts", "sales_owner", "name"),
    ],
)
def test_a_personal_column_is_classified(table: str, column: str, kind: str) -> None:
    assert classify_column(column, [], table=table) == kind


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("bronze.erp_cust_mst", "cust_nm"),
        ("bronze.erp_item_mst", "item_nm"),
        ("bronze.erp_supp_mst", "supp_nm"),
        ("bronze.erp_rcpt", "paid_amount"),
        ("bronze.erp_sls_hdr", "gross_amount"),
        ("bronze.erp_sls_hdr", "net_total"),
        ("bronze.erp_ap_inv", "payment_terms"),
        ("bronze.hr_payroll", "pay_mth"),
        ("bronze.erp_wh_mst", "wh_nm"),
    ],
)
def test_a_business_column_is_not(table: str, column: str) -> None:
    assert classify_column(column, [], table=table) is None


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table emp_mst(emp_no varchar, emp_nm varchar, dept_cd varchar)")
    con.execute(
        "insert into emp_mst values ('E1','Aina Lee','FIN'),('E2','Boon Goh','FIN'),"
        "('E3','Devi Raj','FIN'),('E4','Ivy Ng','ADMIN')"
    )
    con.execute("create table payroll(emp_no varchar, pay_mth varchar, gross_pay int)")
    con.execute(
        "insert into payroll select e, m, p from (values ('E1',4100),('E2',5200),('E3',6300),"
        "('E4',7400)) t(e,p), (values ('2025-01'),('2025-02')) n(m)"
    )
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS)
    reset_cache()
    return path


def _rows(path: Path, sql: str) -> list[dict[str, object]]:
    return vq.run_gated_sql(sql=sql, space_id="sp", path=path, dialect="duckdb", model_checks=True)[
        "rows"
    ]


JOIN = "from payroll p join emp_mst e on p.emp_no = e.emp_no "


def test_a_total_over_several_people_stays_a_figure(lake: Path) -> None:
    rows = _rows(lake, "select sum(gross_pay) as total from payroll")

    assert [r["total"] for r in rows] == [46000]


@pytest.mark.parametrize(
    "sql",
    [
        "select gross_pay as figure from payroll",
        "select max(gross_pay) as figure from payroll",
        "select sum(gross_pay) as figure from payroll where emp_no = 'E4'",
        "select emp_no, sum(gross_pay) as figure from payroll group by emp_no",
        "select e.dept_cd, sum(p.gross_pay) as figure " + JOIN + "group by e.dept_cd",
        "select sum(p.gross_pay) as figure " + JOIN + "where e.dept_cd = 'ADMIN'",
        "select sum(case when emp_no = 'E4' then gross_pay else 0 end) as figure from payroll",
        "select sum(gross_pay) filter (where emp_no = 'E4') as figure from payroll",
        "with x as (select gross_pay from payroll where emp_no = 'E4') "
        "select sum(gross_pay) as figure from x",
        # A total whose weights or contributors come down to fewer than three people.
        "select sum(gross_pay * (emp_no = 'E4')::int) as figure from payroll",
        "select sum(p.gross_pay * (e.dept_cd = 'ADMIN')::int) as figure " + JOIN,
        "select sum(coalesce(nullif(gross_pay * (emp_no = 'E4')::int, 0), 0)) as figure "
        "from payroll",
        "select sum(nullif(gross_pay, 4100)) - sum(gross_pay) as figure from payroll",
        "select sum(gross_pay * (gross_pay > 7000)::int) as figure from payroll",
        "select sum(greatest(gross_pay - 6300, 0)) as figure from payroll",
        "select sum(gross_pay // 7000) * 7000 as figure from payroll",
    ],
)
def test_one_persons_pay_is_masked(lake: Path, sql: str) -> None:
    shown = str(_rows(lake, sql))

    for figure in ("7400", "14800", "4100"):
        assert f"'figure': {figure}" not in shown
    assert "DMSMASK_pay_" in shown


def test_a_masked_pay_token_is_a_mask_token() -> None:
    out = mask_payload(rows=[{"basic_sal": 5200}], source_kinds={"basic_sal": "pay"})

    assert out["rows"] == [{"basic_sal": "DMSMASK_pay_01"}]


@pytest.mark.parametrize(
    ("sql", "shown"),
    [
        ("select sum(gross_pay) as total from payroll", 46000),
        ("select sum(gross_pay) as total from payroll where emp_no = 'E4'", "DMSMASK_pay_01"),
    ],
)
def test_the_ask_path_masks_the_same_way(lake: Path, sql: str, shown: object) -> None:
    mapped = schema_map(lake, GRANTS, dialect="duckdb", space_id=None, ontology_items=None)
    mapped.update(path=str(lake), dialect="duckdb")
    state = _Loop(
        question="q", mapped=mapped, grants=GRANTS, messages=[], space_id="sp",
        unmask_columns=set(),
    )
    value = duckdb.connect(str(lake), read_only=True).execute(sql).fetchone()

    row = _mask_row(Masker(), {"total": value[0] if value else None}, _output_lineage(state, sql, outputs=["total"]))  # noqa: E501

    assert row == {"total": shown}


@pytest.mark.parametrize("skip_compose", [True, False])
def test_the_asker_is_not_shown_one_persons_pay_without_a_grant(
    lake: Path, monkeypatch: pytest.MonkeyPatch, skip_compose: bool
) -> None:
    """The default caller (no column grant configured) on the answer envelope."""
    sql = "SELECT emp_nm, gross_pay FROM payroll p JOIN emp_mst e ON p.emp_no = e.emp_no " \
          "WHERE gross_pay = (SELECT MAX(gross_pay) FROM payroll) LIMIT 1"
    if skip_compose:
        sql = "SELECT MAX(gross_pay) AS top_pay FROM payroll"

    def chat(messages, *, tools=None, timeout=0):  # type: ignore[no-untyped-def]
        names = [t["function"]["name"] for t in tools]
        name, args = "run_sql", {"sql": sql}
        if names == ["return_answer"]:
            name, args = "return_answer", {"direct_answer": "See the row.", "figures": []}
        fn = {"name": name, "arguments": json.dumps(args)}
        call = {"id": name, "type": "function", "function": fn}
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        return {"choices": [{"message": message}]}

    out = run_plain(
        "Who is the highest paid and what do they earn?",
        warehouse=lake,
        grantable=GRANTS,
        dialect="duckdb",
        chat=chat,
        skip_compose=skip_compose,
    )
    env = out["envelope"]
    assert_envelope_valid(env)

    from dms_executor.result_store import download

    handle = str((env.get("result") or {}).get("id") or "")
    kept = download(handle, "csv")[0].decode() if handle else ""
    shown = json.dumps([env["text"], env["rows"], env.get("chart"), kept], default=str)
    assert "7400" not in shown and "7,400" not in shown, shown
    assert "DMSMASK_pay_" in shown or env["abstained"] is True


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("bronze.x_emp_mst", "commission"),
        ("bronze.x_emp_mst", "hourly_rate"),
        ("bronze.x_emp_mst", "allowance"),
        ("bronze.x_emp_mst", "bonus_amt"),
        ("bronze.x_emp_mst", "epf_er"),
        ("bronze.x_payroll", "socso_ee"),
        ("bronze.x_staff", "cpf"),
        ("bronze.x_sales_commission", "commission_amt"),
        ("bronze.x_contracts", "ctc"),
    ],
)
def test_other_parts_of_pay_are_pay(table: str, column: str) -> None:
    assert classify_column(column, [], table=table) == "pay"


@pytest.mark.parametrize(
    ("table", "column"),
    [("bronze.x_hire_rate_card", "hourly_rate"), ("bronze.x_gl", "bank_commission_gl_code")],
)
def test_a_price_is_not_pay(table: str, column: str) -> None:
    assert classify_column(column, [], table=table) is None


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("hr.payroll", "basic_pay"),
        ("hr.payroll", "base_pay"),
        ("hr.payroll", "basicPay"),
        ("hr.x", "gaji_pokok"),
        ("hr.x", "gaji"),
        ("hr.x", "monthly_pay"),
        ("hr.x", "pay_rate"),
        ("hr.x", "wage_rate"),
        ("hr.x", "upah"),
        ("hr.x_staff", "total_earnings"),
        ("hr.payroll", "total_earnings"),
        ("hr.payroll", "allowance"),
    ],
)
def test_pay_is_named_by_its_words(table: str, column: str) -> None:
    assert classify_column(column, [], table=table) == "pay"


@pytest.mark.parametrize(
    "column",
    ["payment", "payable", "paid_date", "payment_terms", "payment_amount", "pay_date",
     "accounts_payable", "payroll_id", "salary_grade", "wage_type", "pay_period",
     "amount_to_pay", "retained_earnings"],
)
def test_a_word_that_is_not_pay(column: str) -> None:
    assert classify_column(column, [], table="bronze.erp_ap_inv") != "pay"
