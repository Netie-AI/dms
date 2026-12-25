"""TRIAL-01: no result cell equals one person's pay, on an upload or in place.

Default deny: whatever the statement's form, an output that traces to a pay
column, or cannot be traced, is withheld. Pay values here are unique, so any
cell equal to one is a leak.
"""

from __future__ import annotations

import os
import random
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.pii import Masker, pay_columns
from dms_executor.pay_totals import is_withheld, pay_withheld
from dms_executor.plain_path import _Loop, mask_result, reset_cache, schema_map

GRANTS = {"emp_mst", "payroll"}
PEOPLE = {  # emp_no: (dept, gross_pay, allowance)
    "E1": ("FIN", 4111, 113),
    "E2": ("FIN", 5227, 127),
    "E3": ("FIN", 6389, 131),
    "E4": ("ADMIN", 7459, 137),
    "E5": ("OPS", 8563, 139),
    "E6": ("OPS", 9677, 149),
}
SECRETS = {float(v) for _, gross, extra in PEOPLE.values() for v in (gross, extra)}


@pytest.fixture(scope="module")
def lake(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("pay") / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table emp_mst(emp_no varchar, emp_nm varchar, dept_cd varchar)")
    con.execute("create table payroll(emp_no varchar, gross_pay int, allowance int)")
    for no, (dept, gross, extra) in PEOPLE.items():
        con.execute("insert into emp_mst values (?,?,?)", [no, f"Person {no}", dept])
        con.execute("insert into payroll values (?,?,?)", [no, gross, extra])
    con.close()
    return path


@pytest.fixture(scope="module")
def state_of(lake: Path) -> Any:
    reset_cache()
    mapped = schema_map(lake, GRANTS, dialect="duckdb", space_id=None, ontology_items=None)
    mapped.update(path=str(lake), dialect="duckdb")

    def build(inplace: bool) -> _Loop:
        # In place there is no local file: the probe runs where the data is.
        seen = dict(mapped, path="") if inplace else dict(mapped)
        seen["masker"] = Masker()
        return _Loop(
            question="q", mapped=seen, grants=GRANTS, messages=[], space_id="sp",
            unmask_columns=set(),
        )

    from dms_executor.plain_path import UNMASK_ALL

    def with_grant(inplace: bool) -> _Loop:
        state = build(inplace)
        state.unmask_columns = {UNMASK_ALL}
        return state

    return with_grant


def _shown(lake: Path, state_of: Any, sql: str, inplace: bool) -> list[dict[str, Any]]:
    con = duckdb.connect(str(lake), read_only=True)
    try:
        cursor = con.execute(sql)
        names = [d[0] for d in cursor.description]
        rows = [dict(zip(names, r, strict=True)) for r in cursor.fetchall()]
    finally:
        con.close()

    def run(probe: str) -> list[list[Any]]:
        con = duckdb.connect(str(lake), read_only=True)
        try:
            return [list(r) for r in con.execute(probe).fetchall()]
        finally:
            con.close()

    served, seen_by_model, _ = mask_result(
        state_of(inplace), sql, rows, run if inplace else None
    )
    return served + seen_by_model


def _leaks(rows: list[dict[str, Any]]) -> list[Any]:
    found: list[Any] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list | tuple):
            for item in value:
                walk(item)
        elif isinstance(value, bool) or value is None:
            return
        else:
            text = str(value)
            if text.startswith("DMSMASK_"):
                return
            try:
                if float(text) in SECRETS:
                    found.append(value)
            except ValueError:
                found.extend(s for s in SECRETS if str(int(s)) in text)

    for row in rows:
        walk(row)
    return found


REPRODUCTIONS = [
    "SELECT * FROM payroll WHERE emp_no='E4'",
    "SELECT * FROM main.payroll WHERE emp_no='E4'",
    "SELECT p.* FROM payroll p JOIN emp_mst e ON p.emp_no=e.emp_no WHERE e.dept_cd='ADMIN'",
    "WITH one AS (SELECT * FROM payroll WHERE emp_no='E4') SELECT * FROM one",
    "SELECT emp_no AS a, emp_no AS b FROM emp_mst UNION ALL "
    "SELECT emp_no, gross_pay::varchar FROM payroll WHERE emp_no='E4'",
    "SELECT 0 AS v FROM emp_mst UNION ALL SELECT gross_pay FROM payroll",
    "SELECT * FROM (UNPIVOT payroll ON gross_pay, allowance INTO NAME k VALUE v)",
    "SELECT v FROM (UNPIVOT payroll ON gross_pay, allowance INTO NAME k VALUE v) u",
    "PIVOT payroll ON emp_no USING sum(gross_pay)",
    "SELECT {'a': gross_pay} AS s FROM payroll",
    "SELECT p FROM payroll p",
    "SELECT to_json(p) AS j FROM payroll p",
    "SELECT COLUMNS('gross.*') FROM payroll",
    "SELECT list(gross_pay) AS l FROM payroll",
    "SELECT string_agg(gross_pay::varchar, ',') AS s FROM payroll",
    "SELECT (SELECT max(gross_pay) FROM payroll) AS top FROM emp_mst LIMIT 1",
    "SELECT sum(gross_pay * (emp_no='E4')::int) AS v FROM payroll",
    "SELECT #2 FROM payroll WHERE emp_no='E4'",
    "SELECT (SELECT gross_pay FROM payroll WHERE emp_no='E4') AS v",
]


@pytest.mark.parametrize("inplace", [False, True])
@pytest.mark.parametrize("sql", REPRODUCTIONS)
def test_one_persons_pay_is_not_served(
    lake: Path, state_of: Any, sql: str, inplace: bool
) -> None:
    rows = _shown(lake, state_of, sql, inplace)

    assert rows and not _leaks(rows), rows


BY_DEPT = (
    "SELECT e.dept_cd, sum(p.gross_pay) AS total FROM payroll p "
    "JOIN emp_mst e ON p.emp_no=e.emp_no GROUP BY e.dept_cd ORDER BY 1"
)


@pytest.mark.parametrize("inplace", [False, True])
@pytest.mark.parametrize(
    "sql",
    [
        BY_DEPT,
        BY_DEPT.replace(" AS total", " AS total, count(*) AS n"),
        f"WITH t AS ({BY_DEPT}) SELECT dept_cd, total FROM t ORDER BY 1",
        f"SELECT * FROM ({BY_DEPT}) t",
    ],
)
def test_only_the_small_departments_are_withheld(
    lake: Path, state_of: Any, sql: str, inplace: bool
) -> None:
    rows = _shown(lake, state_of, sql, inplace)
    served = {r["dept_cd"]: r["total"] for r in rows[: len(rows) // 2]}

    assert served["FIN"] == 4111 + 5227 + 6389, served
    assert str(served["ADMIN"]).startswith("DMSMASK_pay_"), served
    assert str(served["OPS"]).startswith("DMSMASK_pay_"), served


def _random_sql(pick: random.Random) -> str:
    amount = pick.choice(
        ["gross_pay", "allowance", "p.gross_pay", "gross_pay + allowance", "gross_pay * 1",
         "coalesce(gross_pay, 0)", "nullif(gross_pay, 4111)", "greatest(gross_pay - 6000, 0)",
         "gross_pay * (emp_no = 'E4')::int", "CASE WHEN emp_no = 'E5' THEN gross_pay END"]
    )
    value = pick.choice(
        [amount, f"sum({amount})", f"avg({amount})", f"max({amount})", f"min({amount})",
         f"median({amount})", f"first({amount})", f"list({amount})", "count(*)",
         f"round(sum({amount}), 0)", f"sum({amount}) / count(*)"]
    )
    where = pick.choice(
        ["", "", " WHERE p.emp_no = 'E4'", " WHERE e.dept_cd = 'ADMIN'",
         " WHERE e.dept_cd <> 'FIN'", " WHERE p.emp_no IN ('E1','E2')",
         " WHERE e.emp_nm LIKE '%5'"]
    )
    source = "FROM payroll p JOIN emp_mst e ON p.emp_no = e.emp_no"
    amount_is_bare = not value.startswith(("sum", "avg", "max", "min", "med", "first", "list",
                                           "count", "round"))
    group = "" if amount_is_bare else pick.choice(["", "e.dept_cd", "p.emp_no", "e.emp_nm"])
    keys = f"{group} AS g, " if group else ""
    body = f"SELECT {keys}{value.replace('emp_no =', 'p.emp_no =')} AS v {source}{where}"
    if group:
        body += f" GROUP BY {group}"
    star = f"SELECT * {source}{where}"
    return pick.choice(
        [body, body, body, f"WITH t AS ({body}) SELECT * FROM t",
         f"SELECT v FROM ({body}) t", f"{body} UNION ALL {body}",
         f"SELECT v AS w FROM ({body}) t ORDER BY 1 LIMIT 2", star,
         f"WITH t AS ({star}) SELECT * EXCLUDE (emp_nm) FROM t"]
    )


@pytest.mark.parametrize("inplace", [False, True])
def test_no_random_statement_serves_one_persons_pay(
    lake: Path, state_of: Any, inplace: bool
) -> None:
    pick = random.Random(20261224)
    ran = 0
    for _ in range(int(os.environ.get("DMS_PAY_FUZZ", "150"))):
        sql = _random_sql(pick)
        try:
            rows = _shown(lake, state_of, sql, inplace)
        except duckdb.Error:
            continue
        ran += 1
        assert not _leaks(rows), (sql, rows)
    assert ran > 50


@pytest.mark.parametrize("failure", ["raises", "empty", "short"])
@pytest.mark.parametrize("inplace", [False, True])
def test_a_probe_that_proves_nothing_shows_no_total(failure: str, inplace: bool) -> None:
    cols = {"payroll": ["emp_no", "gross_pay"], "emp_mst": ["emp_no", "dept_cd"]}

    def run(probe: str) -> list[list[Any]]:
        if failure == "raises":
            raise TimeoutError("probe timed out")
        return [] if failure == "empty" else [[11, 3]]

    held = pay_withheld(BY_DEPT, cols, ["dept_cd", "total"], run, dialect="duckdb")

    assert is_withheld(held["total"], 4111 + 5227 + 6389)
    assert is_withheld(held["total"], 7459)


@pytest.mark.parametrize(
    ("table", "columns", "found"),
    [
        ("t", ["salary_per_month"], {"salary_per_month"}),
        ("t", ["basic_salary_per_month"], {"basic_salary_per_month"}),
        ("t", ["wage_per_day"], {"wage_per_day"}),
        ("t", ["monthly_income"], {"monthly_income"}),
        ("t", ["total_comp"], {"total_comp"}),
        ("t", ["employee_name", "package"], {"package"}),
        ("t", ["item_code", "package", "package_type"], set()),
    ],
)
def test_more_names_for_pay(table: str, columns: list[str], found: set[str]) -> None:
    assert pay_columns(table, columns) == found


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT EXISTS(SELECT 1 FROM payroll WHERE emp_no = 'E4') AS flag",
        "SELECT EXISTS(SELECT * FROM payroll WHERE emp_no = 'E4') AS flag",
        "SELECT dept_cd, count(*) * 100.0 / (SELECT count(*) FROM emp_mst) AS share "
        "FROM emp_mst GROUP BY dept_cd",
        "SELECT (SELECT count(*) FROM payroll) AS n",
    ],
)
def test_a_flag_or_a_share_that_reads_no_pay_is_shown(
    lake: Path, state_of: Any, sql: str
) -> None:
    rows = _shown(lake, state_of, sql, False)

    assert "DMSMASK_" not in str(rows), rows


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT EXISTS(SELECT 1 FROM payroll WHERE emp_no='E4' AND gross_pay > 7000) AS flag",
        "SELECT (SELECT count(*) FROM payroll WHERE gross_pay > 7000) AS n",
    ],
)
def test_a_flag_that_compares_pay_is_withheld(lake: Path, state_of: Any, sql: str) -> None:
    assert "DMSMASK_pay_" in str(_shown(lake, state_of, sql, False))
