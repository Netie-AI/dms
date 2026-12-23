"""TRIAL-01: a link a steward approved is used, also from a table to itself.

A trial company keeps credit notes in the invoice table (``ref_inv_no`` names the
invoice) and salesman codes on the staff table, where most staff have none. Both
links were approved and both asks were refused as "no confirmed link".
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest
from dms_executor import link_propose
from dms_executor import verified_queries as vq
from dms_executor.plain_path import reset_cache

GRANTS = {"sls_hdr", "emp_mst", "target"}


def _link(name: str, child: str, ccol: str, parent: str, pcol: str) -> dict[str, object]:
    return {
        "name": name,
        "from_object": child,
        "from_columns": [ccol],
        "to_object": parent,
        "to_columns": [pcol],
    }


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "create table sls_hdr(inv_no varchar, ref_inv_no varchar, doc_type varchar, total int)"
    )
    con.execute(
        "insert into sls_hdr values ('I1',null,'INV',100),('I2',null,'INV',200),"
        "('C1','I1','CN',-10),('C2','I1','CN',-5)"
    )
    con.execute("create table emp_mst(emp_no varchar, salesman_cd varchar, grade varchar)")
    con.execute(
        "insert into emp_mst values ('E1','S1','a'),('E2','S2','b'),('E3',null,'c'),('E4',null,'d')"
    )
    con.execute("create table target(salesman_cd varchar, amount int)")
    con.execute("insert into target values ('S1',500),('S2',900)")
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda _s, _w: GRANTS)
    approved = [
        _link("cn_invoice", "sls_hdr", "ref_inv_no", "sls_hdr", "inv_no"),
        _link("target_salesman", "target", "salesman_cd", "emp_mst", "salesman_cd"),
    ]
    monkeypatch.setattr(link_propose, "approved_links", lambda _s: approved)
    reset_cache()
    return path


def _rows(path: Path, sql: str) -> list[dict[str, object]]:
    return vq.run_gated_sql(sql=sql, space_id="sp", path=path, dialect="duckdb", model_checks=True)[
        "rows"
    ]


def test_a_credit_note_reaches_its_invoice(lake: Path) -> None:
    rows = _rows(
        lake,
        "select c.inv_no as note, i.inv_no as invoice, c.total from sls_hdr c "
        "join sls_hdr i on c.ref_inv_no = i.inv_no order by c.inv_no",
    )

    assert rows == [
        {"note": "C1", "invoice": "I1", "total": -10},
        {"note": "C2", "invoice": "I1", "total": -5},
    ]


def test_a_target_reaches_the_salesman_past_staff_with_no_code(lake: Path) -> None:
    rows = _rows(
        lake,
        "select e.emp_no, sum(t.amount) as target from target t "
        "join emp_mst e on t.salesman_cd = e.salesman_cd group by e.emp_no order by e.emp_no",
    )

    assert rows == [{"emp_no": "E1", "target": 500}, {"emp_no": "E2", "target": 900}]


@pytest.mark.parametrize(
    "sql",
    [
        # the invoice's own total repeats once per credit note
        "select sum(i.total) as t from sls_hdr i join sls_hdr c on c.ref_inv_no = i.inv_no",
        # an unapproved pairing of the table with itself
        "select sum(c.total) as t from sls_hdr c join sls_hdr i on c.total = i.total",
        "select sum(c.total) as t from sls_hdr c join sls_hdr i on c.doc_type = i.doc_type",
        "select count(*) as t from sls_hdr c join sls_hdr i on c.ref_inv_no = i.ref_inv_no",
    ],
)
def test_a_self_join_that_repeats_rows_is_refused(lake: Path, sql: str) -> None:
    with pytest.raises(ValueError):
        _rows(lake, sql)


def test_a_key_that_repeats_is_still_not_a_key(lake: Path) -> None:
    con = duckdb.connect(str(lake))
    con.execute("insert into emp_mst values ('E5','S1','e')")
    con.close()
    reset_cache()

    with pytest.raises(ValueError):
        _rows(
            lake,
            "select sum(t.amount) as t from target t "
            "join emp_mst e on t.salesman_cd = e.salesman_cd",
        )
