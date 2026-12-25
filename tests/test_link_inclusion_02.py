"""LINK-INCLUSION-02: link candidates for any key type, with no declared key.

The critic gap (lane B, 2026-12-01): ``infer_fk_candidates`` only offers a
single-column *integer* parent with a *declared* primary key, so a text
customer number, a UUID or an undeclared key never became a link candidate.

``inclusion_candidates`` finds unique non-null columns of type int, text or
uuid itself and measures containment. Floors below are measured on the five
FDE-SCENARIOS-01 companies (43 gold foreign keys: 30 int, 13 text) loaded with
no declared keys. They score the statistical stage only, the candidates a model
adjudicates; they are not an end-to-end FK precision.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.link_inclusion import INTEGER, inclusion_candidates, key_family

ROOT = Path(__file__).resolve().parents[1]


def _bench() -> Any:
    path = ROOT / "scripts" / "fde" / "inclusion_bench.py"
    spec = importlib.util.spec_from_file_location("inclusion_bench", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def measured() -> dict[str, Any]:
    return _bench().bench()


def test_text_keys_are_found_that_the_integer_rule_cannot_reach(measured: dict[str, Any]) -> None:
    text = measured["by_key_type"]["text"]
    assert text["gold"] == 13
    assert INTEGER.match("VARCHAR") is None  # the old rule never offers a text parent
    assert text["any_recall"] == 1.0
    assert text["strong_recall"] >= 0.8


def test_floors_on_the_five_companies(measured: dict[str, Any]) -> None:
    t = measured["totals"]
    assert t["gold"] == 43
    # Measured 2026-12-02: any 43/43, strong 39/43 at precision 0.736.
    assert t["any_recall"] == 1.0
    assert t["strong_recall"] >= 0.88
    assert t["strong_precision"] >= 0.7
    assert measured["by_key_type"]["int"]["any_recall"] == 1.0


def test_undeclared_text_uuid_and_self_keys(tmp_path: Path) -> None:
    con = duckdb.connect(str(tmp_path / "k.duckdb"))
    con.execute(
        "CREATE TABLE customers AS SELECT * FROM (VALUES "
        "('C-001', 'North'), ('C-002', 'South'), ('C-003', 'East')) v(cust_no, region)"
    )
    con.execute(
        "CREATE TABLE invoices AS SELECT * FROM (VALUES "
        "('I-1', 'C-001'), ('I-2', 'C-001'), ('I-3', 'C-002'), ('I-4', 'C-003')) v(inv, cust_no)"
    )
    con.execute("CREATE TABLE devices AS SELECT uuid() AS device_id FROM range(4)")
    con.execute("CREATE TABLE pings AS SELECT device_id FROM devices, range(3)")
    con.execute(
        "CREATE TABLE staff AS SELECT * FROM (VALUES (1, NULL), (2, 1), (3, 1), (4, 2)) v(id, boss)"
    )
    got = {
        (c["child"], c["column"], c["parent"], c["parent_column"]): c
        for c in inclusion_candidates(con, ["customers", "invoices", "devices", "pings", "staff"])
    }
    con.close()
    inv = got[("invoices", "cust_no", "customers", "cust_no")]
    assert (inv["key_type"], inv["matched"], inv["total"], inv["tier"]) == ("text", 3, 3, "strong")
    assert got[("pings", "device_id", "devices", "device_id")]["key_type"] == "uuid"
    boss = got[("staff", "boss", "staff", "id")]
    assert (boss["matched"], boss["total"]) == (2, 2)
    assert key_family("DECIMAL(12,2)") is None and key_family("DATE") is None


def test_a_partly_contained_column_is_not_a_candidate(tmp_path: Path) -> None:
    con = duckdb.connect(str(tmp_path / "p.duckdb"))
    con.execute("CREATE TABLE p AS SELECT range AS id FROM range(1, 11)")
    con.execute("CREATE TABLE c AS SELECT * FROM (VALUES (1), (2), (3), (99)) v(pid)")
    got = inclusion_candidates(con, ["p", "c"])
    con.close()
    assert not [g for g in got if g["child"] == "c"]  # 3 of 4 is below 0.95
