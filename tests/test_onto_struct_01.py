"""DMS_ONTO_STRUCT: structured ontology block in the plain path prompt.

A mocked model records the prompt prefix. Nothing calls a live model.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor import onto_struct
from dms_executor.onto_struct import render_onto_struct
from dms_executor.plain_path import FLAG, reset_cache, run_plain
from test_plain_path_01 import Script, _answer


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.delenv(onto_struct.FLAG, raising=False)
    monkeypatch.delenv(onto_struct.BUDGET_ENV, raising=False)
    reset_cache()


def _db(path: Path) -> None:
    con = sqlite3.connect(path)
    con.execute("create table customers (id integer primary key, region text, email text)")
    con.execute("create table orders (id integer primary key, customer_id integer, amount real)")
    con.executemany(
        "insert into customers values (?,?,?)",
        [
            (1, "North", "ada@example.com"),
            (2, "North", "bea@example.com"),
            (3, "South", "cy@example.com"),
        ],
    )
    con.executemany(
        "insert into orders values (?,?,?)", [(1, 1, 10.0), (2, 1, 20.0), (3, 2, 5.0)]
    )
    con.commit()
    con.close()


ITEMS: list[dict[str, Any]] = [
    {
        "kind": "object",
        "status": "approved",
        "payload": {
            "name": "Customer",
            "relation": "customers",
            "key": ["id"],
            "attributes": [
                {
                    "source_column": "region",
                    "display_name": "Sales region",
                    "synonyms": ["territory"],
                },
                {"source_column": "email", "display_name": "Email"},
            ],
        },
    },
    {
        "kind": "link",
        "status": "approved",
        "payload": {
            "name": "orders_customer",
            "from_object": "orders",
            "from_columns": ["customer_id"],
            "to_object": "customers",
            "to_columns": ["id"],
            "one_to_one": False,
            "cardinality": "many-to-one",
            "max_fanout": 2,
        },
    },
    {
        "kind": "measure",
        "status": "approved",
        "payload": {
            "name": "revenue",
            "expression": "SUM(orders.amount)",
            "grain": "orders",
            "additive": True,
            "table": "orders",
            "synonyms": ["sales"],
        },
    },
    {
        "kind": "measure",
        "status": "approved",
        "payload": {
            "name": "credit_limit",
            "expression": "MAX(customers.credit_limit)",
            "grain": "customers",
            "additive": True,
            "table": "customers",
        },
    },
    {"kind": "pii", "status": "approved", "payload": {"table": "customers", "column": "region"}},
    {
        "kind": "rule",
        "status": "approved",
        "payload": {"table": "orders", "name": "net", "description": "Net means after refunds."},
    },
]


def _prefix(db: Path, items: list[dict[str, Any]]) -> str:
    script = Script([_answer("none", ())])
    run_plain(
        "how many",
        warehouse=db,
        grantable={"customers", "orders"},
        dialect="sqlite",
        space_id="s",
        session_id="a",
        chat=script,
        ontology_items=items,
    )
    return str(script.calls[0]["messages"][0]["content"][0]["text"])


def _onto(prefix: str) -> str:
    return prefix.split("<ontology>")[1].split("</ontology>")[0]


def test_flag_off_is_the_legacy_text(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    onto = _onto(_prefix(db, ITEMS))
    # Byte-for-byte the free-text lines: one per approved item, with its structure
    # (ONTO-BUILD: a bare name told the model nothing), measures first.
    assert onto == (
        "\nrevenue; formula SUM(orders.amount); on orders; also called sales\n"
        "credit_limit; formula MAX(customers.credit_limit); on customers\n"
        "link: orders.customer_id -&gt; customers.id (many-to-one)\n"
        "customers (key id): Customer\n"
        "net: Net means after refunds.\n"
        "personal data: customers.region\n"
    )
    assert "double_count" not in onto
    assert "default_aggregation" not in onto


def test_flag_off_snapshot_has_no_struct_sections(tmp_path: Path) -> None:
    db = tmp_path / "t.sqlite"
    _db(db)
    onto = _onto(_prefix(db, ITEMS))
    for word in ("measures:", "links:", "dimensions:", "grain=", "cut ("):
        assert word not in onto


def test_flag_on_has_grain_and_double_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(onto_struct.FLAG, "1")
    db = tmp_path / "t.sqlite"
    _db(db)
    onto = _onto(_prefix(db, ITEMS))
    assert "- revenue: expression=SUM(orders.amount); grain=orders; default_aggregation=SUM" in onto
    assert "synonyms=sales" in onto
    assert "double_count:" in onto
    assert "credit_limit (grain customers): do not SUM across a join to orders" in onto
    assert "orders.customer_id -&gt; customers.id; cardinality=many-to-one; max_fanout=2" in onto
    assert "territory" in onto
    # the steward rule still reaches the model, once, as before
    assert "net: Net means after refunds." in onto
    # structured kinds are not repeated as free text
    assert "revenue: \n" not in onto


def test_pii_columns_never_show_sample_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(onto_struct.FLAG, "1")
    db = tmp_path / "t.sqlite"
    _db(db)
    onto = _onto(_prefix(db, ITEMS))
    # region is a steward pii item: no values. email trips the classifier.
    assert "customers.region" in onto
    assert "North" not in onto and "South" not in onto
    assert "ada@example.com" not in onto
    assert onto.count("values=withheld (personal data)") >= 2


def test_value_domain_shown_for_a_non_pii_dimension(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(onto_struct.FLAG, "1")
    db = tmp_path / "t.sqlite"
    _db(db)
    items = [i for i in ITEMS if i["kind"] != "pii"]
    onto = _onto(_prefix(db, items))
    assert "values=North | South" in onto


def test_cap_names_what_it_cut() -> None:
    measures = [
        {
            "kind": "measure",
            "payload": {
                "name": f"m{i}",
                "expression": f"SUM(t.c{i})",
                "grain": "t",
                "additive": True,
            },
        }
        for i in range(30)
    ]
    text = render_onto_struct(measures, [], cap=700)
    cut_line = text.splitlines()[-1]
    assert cut_line.startswith("cut (size cap 700 chars): ")
    assert "measures (" in cut_line
    kept = [ln for ln in text.splitlines() if ln.startswith("- m")]
    assert 0 < len(kept) < 30
    cut_n = int(cut_line.split(": ", 1)[1].split(" ")[0])
    assert cut_n == 30 - len(kept)
    assert "+" in cut_line  # more than the named limit: counted, not hidden
    assert len(text) - len(cut_line) <= 700 + 1


def test_unverified_link_is_not_shown() -> None:
    items = [
        {
            "kind": "link",
            "payload": {
                "from_object": "a",
                "from_columns": ["x"],
                "to_object": "b",
                "to_columns": ["y"],
                "status": "unverified",
            },
        }
    ]
    assert render_onto_struct(items, []) == ""
