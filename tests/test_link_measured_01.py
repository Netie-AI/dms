"""LINK-MEASURED-01: two systems that name the same code differently.

The CRM keeps the ERP's customer code as ``erp_ref``. No key and no name match links
them, so the rows decide. Every refused case would pair rows that do not belong together.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor import inplace_query, join_measured
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures


def _db(path: Path, ddl: str, rows: dict[str, list[tuple[Any, ...]]]) -> None:
    con = sqlite3.connect(path)
    con.executescript(ddl)
    for table, data in rows.items():
        marks = ",".join("?" * len(data[0]))
        con.executemany(f"insert into {table} values ({marks})", data)
    con.commit()
    con.close()


@pytest.fixture
def space(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    _db(
        root / "erp.sqlite",
        """create table buyers (cust_code text primary key, region text, seats integer);
           create table loose (tag text, region text);
           create table branches (branch_name text primary key, desks integer);
           create table grades (grade text primary key, points integer);
           create table moves (move_no integer primary key, place text, buyer text, n integer,
                               foreign key (place) references branches(branch_name),
                               foreign key (buyer) references buyers(cust_code));""",
        {
            "buyers": [(f"C{i:04d}", "North" if i % 2 else "South", i) for i in range(1, 61)],
            "branches": [(n, len(n)) for n in ("Penang", "Ipoh", "Kuching", "Johor")],
            "moves": [
                (i, ("Penang", "Ipoh", "Kuching")[i % 3], f"C{i:04d}", i) for i in range(1, 31)
            ],
            "grades": [(g, i) for i, g in enumerate("ABCDEF")],
            # every code twice: neither row is the one meant
            "loose": [(f"C{i:04d}", r) for i in range(1, 61) for r in ("North", "South")],
        },
    )
    _db(
        root / "crm.sqlite",
        """create table deals (deal_no integer primary key, erp_ref text, half_ref text,
                               few_ref text, qty integer);
           create table goals (place text, goal integer);
           create table odd_goals (place text, goal integer);""",
        {
            "deals": [
                (
                    n,
                    f"C{n % 50 + 1:04d}",
                    f"C{n % 50 + 1:04d}" if n % 2 else f"X{n:04d}",
                    "ABCDE"[n % 5],
                    n % 50 + 1,
                )
                for n in range(1, 101)
            ],
            "goals": [("Penang", 10), ("Ipoh", 20), ("Kuching", 30)],
            "odd_goals": [("Penang", 10), ("Ipoh", 20), ("Kuching", 30), ("Kedah", 40)],
        },
    )
    rig.as_person("mei_sg")
    for name in ("erp", "crm"):
        reg = rig.client.post(
            f"/v1/spaces/{fx.space_id}/inplace-sources",
            json={
                "source_id": f"src_{name}",
                "alias": name,
                "name": name,
                "kind": "sqlite",
                "database": f"{name}.sqlite",
                "owner_person_id": "mei_sg",
                "query_person_ids": ["mei_sg"],
                "location": "Singapore",
            },
        )
        assert reg.status_code == 201, reg.text
    reset_inplace_cache()
    monkeypatch.setenv(join_measured.FLAG, "1")
    return rig, fx.space_id


def _run(space: Any, sql: str) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
    own, space_id = space
    catalog = build_space_catalog(
        space_id=space_id, warehouse=own.lake, lake_grantable=set(), caller_person_id="mei_sg"
    )
    rows = [tuple(r.values()) for r in execute_space_sql(sql, catalog).rows]
    return rows, catalog.get("measured_links") or {}


BY_REGION = (
    "SELECT b.region, COUNT(*) AS n FROM crm.deals d JOIN erp.buyers b "
    "ON d.{col} = b.{key} GROUP BY b.region ORDER BY b.region"
)


def test_a_code_under_another_name_links_the_two_systems(space: Any) -> None:
    rows, said = _run(space, BY_REGION.format(col="erp_ref", key="cust_code"))
    assert rows == [("North", 50), ("South", 50)]
    assert list(said) == [
        "Matched deals (erp ref) with buyers (cust code): 50 of 50 values checked were found."
    ]


def test_the_reader_is_not_shown_internal_names() -> None:
    link = join_measured.MeasuredLink(
        "bronze.sales_targets_2026_aebb3ade", "branch", "erp.branches", "branch_name", 6, 6
    )
    assert link.line() == (
        "Matched sales targets 2026 (branch) with branches (branch name): "
        "6 of 6 values checked were found."
    )


def test_a_short_list_of_names_links_when_all_are_found(space: Any) -> None:
    sql = (
        "SELECT g.place, g.goal, b.desks FROM crm.{t} g JOIN erp.branches b "
        "ON g.place = b.branch_name ORDER BY g.goal"
    )
    rows, said = _run(space, sql.format(t="goals"))
    assert rows == [("Penang", 10, 6), ("Ipoh", 20, 4), ("Kuching", 30, 7)]
    assert "3 of 3 values checked were found" in next(iter(said))
    with pytest.raises(InplaceQueryError, match="unverified_join"):
        _run(space, sql.format(t="odd_goals"))


def test_off_the_flag_the_join_stays_refused(space: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(join_measured.FLAG, "0")
    with pytest.raises(InplaceQueryError, match="unverified_join"):
        _run(space, BY_REGION.format(col="erp_ref", key="cust_code"))


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(BY_REGION.format(col="half_ref", key="cust_code"), id="half_not_found"),
        pytest.param(
            "SELECT COUNT(*) AS n FROM crm.deals d JOIN erp.grades g ON d.few_ref = g.grade",
            id="single_letters_overlap_by_chance",
        ),
        # 1 to 50 is found in any table numbered from 1
        pytest.param(BY_REGION.format(col="qty", key="seats"), id="counting_numbers"),
        pytest.param(
            "SELECT b.region, COUNT(*) AS n FROM crm.deals d JOIN erp.loose b "
            "ON d.erp_ref = b.tag GROUP BY b.region",
            id="no_side_names_one_row",
        ),
        pytest.param(
            "SELECT SUM(b.seats) AS s FROM crm.deals d JOIN erp.buyers b "
            "ON d.erp_ref = b.cust_code",
            id="parent_total_repeated_per_deal",
        ),
    ],
)
def test_a_link_the_rows_do_not_show_is_refused(space: Any, sql: str) -> None:
    with pytest.raises(InplaceQueryError, match="unverified_join"):
        _run(space, sql)


#: 60 buyers, 50 of them with two deals each. Ten have none.
_NONE = 10


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        pytest.param(
            "SELECT COUNT(*) AS n FROM erp.buyers b LEFT JOIN crm.deals d "
            "ON d.erp_ref = b.cust_code WHERE d.deal_no IS NULL",
            [(_NONE,)],
            id="buyers_without_deals",
        ),
        pytest.param(
            "SELECT COUNT(*) AS n FROM erp.buyers b "
            "WHERE b.cust_code NOT IN (SELECT d.erp_ref FROM crm.deals d)",
            [(_NONE,)],
            id="not_in",
        ),
        pytest.param(
            "SELECT COUNT(*) AS n FROM erp.buyers b WHERE NOT EXISTS "
            "(SELECT 1 FROM crm.deals d WHERE d.erp_ref = b.cust_code)",
            [(_NONE,)],
            id="not_exists",
        ),
        pytest.param(
            "WITH hot AS (SELECT DISTINCT erp_ref AS c FROM crm.deals WHERE qty > 40), "
            "small AS (SELECT DISTINCT cust_code AS c FROM erp.buyers WHERE seats < 48) "
            "SELECT COUNT(*) AS n FROM hot JOIN small ON hot.c = small.c",
            [(7,)],
            id="both_conditions_in_named_steps",
        ),
        pytest.param(
            "SELECT b.region, COUNT(*) AS n FROM erp.buyers b WHERE (SELECT COUNT(*) "
            "FROM crm.deals d WHERE d.erp_ref = b.cust_code) > 1 GROUP BY 1 ORDER BY 1",
            [("North", 25), ("South", 25)],
            id="a_count_per_buyer",
        ),
    ],
)
def test_membership_across_two_systems(space: Any, sql: str, rows: list[Any]) -> None:
    got, said = _run(space, sql)
    assert got == rows
    assert len(said) == 1


def test_membership_on_codes_that_do_not_match_is_refused(space: Any) -> None:
    sql = (
        "SELECT COUNT(*) AS n FROM erp.buyers b "
        "WHERE b.cust_code NOT IN (SELECT d.half_ref FROM crm.deals d)"
    )
    with pytest.raises(InplaceQueryError, match="unverified_join"):
        _run(space, sql)


BUYER_DEALS = (
    "SELECT b.region, SUM(d.qty) AS q FROM crm.deals d JOIN erp.buyers b "
    "ON d.erp_ref = b.cust_code WHERE d.qty + b.seats > 0 GROUP BY b.region ORDER BY 1"
)
PER_SOURCE = (
    "WITH q AS (SELECT erp_ref, SUM(qty) AS q FROM crm.deals GROUP BY erp_ref) "
    "SELECT b.region, SUM(q.q) AS q FROM q JOIN erp.buyers b ON q.erp_ref = b.cust_code "
    "GROUP BY b.region ORDER BY 1"
)


def test_whole_tables_are_not_read_here_to_join_them(
    space: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    right = [("North", 1250), ("South", 1300)]
    assert _run(space, BUYER_DEALS)[0] == right
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 70)
    with pytest.raises(InplaceQueryError) as stopped:
        _run(space, BUYER_DEALS)
    assert stopped.value.code == "too_many_rows_to_join"
    assert "one CTE" in stopped.value.detail and "crm.deals" in stopped.value.detail
    # The same question, added up in the source first, fits.
    assert _run(space, PER_SOURCE)[0] == right


def test_a_result_too_long_to_hold_is_refused_not_cut(
    space: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 70)
    with pytest.raises(InplaceQueryError) as stopped:
        _run(space, "SELECT deal_no FROM crm.deals")
    assert stopped.value.code == "result_too_large"
    assert len(_run(space, "SELECT deal_no FROM crm.deals LIMIT 70")[0]) == 70


@pytest.mark.parametrize(
    ("sql", "several"),
    [(BUYER_DEALS, True), (PER_SOURCE, True), ("SELECT COUNT(*) FROM crm.deals", False)],
)
def test_the_advice_knows_when_two_sources_are_read(space: Any, sql: str, several: bool) -> None:
    own, space_id = space
    catalog = build_space_catalog(
        space_id=space_id, warehouse=own.lake, lake_grantable=set(), caller_person_id="mei_sg"
    )
    assert inplace_query.several_sources(sql, catalog) is several
