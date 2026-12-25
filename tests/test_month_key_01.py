"""A declared key part may be the month of a date column (currency + month rates).

``ar_invoice`` joins ``fx_rate`` on currency and the month of the invoice date.
The link is declared, approved by a steward, unique on the parent, and every
child row has a parent row. Anything less serves no figure. The figure and the
envelope are asserted; the SQL is the model's.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain
from dms_executor.space_ontology import check_sql_against_space, load_space_ontology

SPACE = "0b8f9a52-6c3e-4f0a-9d59-0f4f3a1c2d10"
INV, FX = "bronze.erp_ar_invoice", "bronze.erp_fx_rate"
CATALOG = {
    "tables": [
        {"schema": "bronze", "table": "erp_ar_invoice", "path": "x"},
        {"schema": "bronze", "table": "erp_fx_rate", "path": "x"},
    ],
    "primary_keys": {INV: ["invoice_no"]},
    "foreign_keys": [],
}
MONTH = "strftime(i.invoice_date, '%Y-%m') = f.month"
CUR = "i.currency = f.currency"
SQL = "SELECT SUM(i.amount * f.rate) AS total FROM " + INV + " i JOIN " + FX + " f ON {on}"
TOTAL = 10 * 4 + 10 * 5 + 10 * 3
LINK = {
    "name": "invoice_rate",
    "from_object": INV,
    "from_columns": ["currency", "invoice_date"],
    "from_transforms": ["", "month"],
    "to_object": FX,
    "to_columns": ["currency", "month"],
}


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    for flag in ("DMS_ONTO_SPACE_SCOPE", "DMS_ONTO_PG", "DATABASE_URL"):
        monkeypatch.delenv(flag, raising=False)
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    con.execute(
        f"CREATE TABLE {INV} (invoice_no VARCHAR, currency VARCHAR, invoice_date DATE, "
        "due_date DATE, amount INTEGER)"
    )
    con.execute(f"CREATE TABLE {FX} (currency VARCHAR, month VARCHAR, rate INTEGER)")
    con.execute(
        f"INSERT INTO {INV} VALUES ('a','USD','2025-01-09','2025-02-09',10), "
        "('b','USD','2025-02-11','2025-03-11',10), ('c','SGD','2025-01-30','2025-02-28',10)"
    )
    con.execute(
        f"INSERT INTO {FX} VALUES ('USD','2025-01',4), ('USD','2025-02',5), "
        "('SGD','2025-01',3), ('USD','2025-03',7), ('SGD','2025-02',3)"
    )
    con.close()
    monkeypatch.setattr(
        "dms_executor.space_ontology.stored_catalogs", lambda *_a, **_k: [CATALOG]
    )
    reset_ontology_data_store()
    reset_cache()
    yield db
    reset_ontology_data_store()
    reset_cache()


def _declare(*, approve: bool = True, space: str = SPACE, **change: Any) -> str:
    stored = ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "source": "onto-propose-ai",
            "import_items": [{"kind": "link", "payload": {**LINK, **change}}],
        },
        created_by="11111111-1111-4111-8111-111111111111",
        space_id=space,
    )
    item = str(stored["items"][0]["id"])
    if approve:
        assert ontology_data_store().approve(item, actor="steward") is not None
    return item


def _do(db: Path, sql: str) -> None:
    con = duckdb.connect(str(db))
    con.execute(sql)
    con.close()
    reset_cache()


def _ask(db: Path, sql: str) -> dict[str, Any]:
    def chat(messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        call = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    result = run_plain(
        "What did we bill in ringgit?",
        warehouse=db,
        grantable={INV, FX},
        dialect="duckdb",
        space_id=SPACE,
        chat=chat,
    )
    assert_envelope_valid(result["envelope"])
    return result


def _served(result: dict[str, Any]) -> None:
    assert result["abstained"] is False, result["text"]
    assert result["rows"] == [{"total": TOTAL}]
    assert result["envelope"]["badge"] != "ABSTAIN"


def _refused(result: dict[str, Any]) -> None:
    assert result["abstained"] is True, result["rows"]
    assert result["rows"] == []
    assert result["envelope"]["badge"] == "ABSTAIN"
    assert str(TOTAL) not in result["text"]


@pytest.mark.parametrize(
    "sql",
    [
        SQL.format(on=f"{CUR} AND {MONTH}"),
        SQL.format(on=f"{MONTH} AND {CUR}"),
        SQL.format(on=f"{CUR} AND f.month = strftime(CAST(i.invoice_date AS DATE), '%Y-%m')"),
        SQL.format(on=f"{CUR} AND substr(CAST(i.invoice_date AS VARCHAR), 1, 7) = f.month"),
        SQL.format(on=f"{CUR} AND left(CAST(i.invoice_date AS VARCHAR), 7) = f.month"),
        f"WITH i AS (SELECT currency, strftime(invoice_date, '%Y-%m') AS mon, amount FROM {INV}) "
        f"SELECT SUM(i.amount * f.rate) AS total FROM i JOIN {FX} f "
        "ON i.currency = f.currency AND i.mon = f.month",
    ],
)
def test_the_declared_month_key_serves_the_figure(lake: Path, sql: str) -> None:
    _declare()
    _served(_ask(lake, sql))


@pytest.mark.parametrize(
    "on",
    [
        CUR,
        MONTH,
        f"{CUR} OR {MONTH}",
        f"{CUR} AND ({MONTH} OR 1 = 1)",
        f"{CUR} AND NOT ({MONTH})",
        f"{CUR} AND strftime(i.due_date, '%Y-%m') = f.month",
        f"{CUR} AND strftime(i.invoice_date, '%Y') = substr(f.month, 1, 4)",
        f"{CUR} AND substr(CAST(i.invoice_date AS VARCHAR), 1, 4) = f.month",
        f"{CUR} AND strftime(i.invoice_date + INTERVAL 1 MONTH, '%Y-%m') = f.month",
        f"{CUR} AND i.invoice_date = f.month",
        f"{CUR} AND CAST(strftime(i.invoice_date, '%Y-%m') AS BOOLEAN) = "
        "CAST(f.month AS BOOLEAN)",
        f"{CUR} AND substr(CAST(CAST(i.invoice_date AS BOOLEAN) AS VARCHAR), 1, 7) = f.month",
        f"CAST(i.currency AS BOOLEAN) = CAST(f.currency AS BOOLEAN) AND {MONTH}",
    ],
)
def test_any_other_key_serves_no_figure(lake: Path, on: str) -> None:
    _declare()
    _refused(_ask(lake, SQL.format(on=on)))


GOOD = SQL.format(on=f"{CUR} AND {MONTH}")


def test_not_approved_serves_no_figure(lake: Path) -> None:
    _declare(approve=False)
    _refused(_ask(lake, GOOD))


def test_revoked_serves_no_figure(lake: Path) -> None:
    item = _declare()
    _served(_ask(lake, GOOD))
    ontology_data_store().revoke(item, actor="steward")
    _refused(_ask(lake, GOOD))


def test_a_second_rate_for_a_month_serves_no_figure(lake: Path) -> None:
    _declare()
    _do(lake, f"INSERT INTO {FX} VALUES ('USD','2025-01',9)")
    _refused(_ask(lake, GOOD))


@pytest.mark.parametrize(
    ("row", "covered"),
    [
        (f"INSERT INTO {INV} VALUES ('d','USD','2025-09-01',NULL,10)", "3 of 4"),
        (f"INSERT INTO {INV} VALUES ('d','USD',NULL,NULL,10)", "3 of 4"),
    ],
)
def test_a_row_with_no_rate_serves_no_figure_and_says_the_coverage(
    lake: Path, row: str, covered: str
) -> None:
    _declare()
    _do(lake, row)
    result = _ask(lake, GOOD)
    _refused(result)
    assert covered in result["text"], result["text"]


def test_a_rate_month_written_another_way_serves_no_figure(lake: Path) -> None:
    _declare()
    _do(lake, f"UPDATE {FX} SET month = replace(month, '-', '/')")
    _refused(_ask(lake, GOOD))


def test_the_contract_gate_does_not_take_the_month_key(lake: Path) -> None:
    """No widening of rule 16: the other gate reads no derived link and still refuses."""
    _declare()
    onto = load_space_ontology(SPACE)
    assert onto is not None and not onto.links
    assert check_sql_against_space(GOOD, onto, lake) is not None


def test_two_rows_of_one_month_are_not_one_row(lake: Path) -> None:
    _declare()
    by_month = (
        f"SELECT SUM(a.amount) AS total FROM {INV} a JOIN {INV} b "
        "ON strftime(a.invoice_date, '%Y-%m') = strftime(b.invoice_date, '%Y-%m')"
    )
    through_a_cte = (
        f"WITH m AS (SELECT strftime(invoice_date, '%Y-%m') AS mon, amount FROM {INV}) "
        "SELECT SUM(a.amount) AS total FROM m a JOIN m b ON a.mon = b.mon"
    )
    for sql in (by_month, through_a_cte):
        _refused(_ask(lake, sql))


@pytest.mark.parametrize(("day", "serves"), [("01", True), ("15", False)])
def test_a_parent_month_held_as_a_date(lake: Path, day: str, serves: bool) -> None:
    _declare()
    _do(lake, f"ALTER TABLE {FX} ALTER month TYPE DATE USING CAST(month || '-{day}' AS DATE)")
    sql = SQL.format(on=f"{CUR} AND date_trunc('month', i.invoice_date) = f.month")
    result = _ask(lake, sql)
    if serves:
        _served(result)
    else:
        _refused(result)


def test_a_month_of_a_time_zoned_column_is_not_used(lake: Path) -> None:
    _declare()
    _do(lake, f"ALTER TABLE {INV} ALTER invoice_date TYPE TIMESTAMPTZ")
    _refused(_ask(lake, GOOD))
