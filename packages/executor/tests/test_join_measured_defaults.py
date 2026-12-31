"""JOIN-MEASURED defaults: on unless 0/false; grouped_join_not_on_key is a shape."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from dms_executor import join_measured
from dms_executor.ontology import Ontology

FLAG = join_measured.FLAG


def test_enabled_default_on() -> None:
    assert join_measured.enabled({}) is True
    assert join_measured.enabled({FLAG: "0"}) is False
    assert join_measured.enabled({FLAG: "false"}) is False


def test_is_shape_grouped_join_not_on_key() -> None:
    assert join_measured.is_shape("unverified_join: grouped_join_not_on_key") is True
    assert join_measured.is_shape("unverified_join: no declared link") is False


def test_shape_refusal_fail_closed_keeps_the_reason() -> None:
    onto = Ontology()
    catalog: dict[str, Any] = {"space_id": "s", "tables": {}}

    def unique(_info: Any, _keys: frozenset[str]) -> bool:
        raise TimeoutError("cannot measure")

    why = "unverified_join: grouped_join_not_on_key"
    sql = (
        "SELECT SUM(c.credit) AS s FROM shop.customer c "
        "JOIN shop.orders o ON c.customer_id = o.customer_id"
    )
    assert (
        join_measured.shape_refusal(sql, why, onto, catalog, unique=unique, counts=lambda _t: None)
        == why
    )


def _table(name: str, columns: tuple[str, ...]) -> dict[str, Any]:
    return {
        "name": name,
        "bare_name": name.split(".")[-1],
        "columns": [{"name": c, "type": "INTEGER", "pk": False} for c in columns],
        "kind": "sqlite",
        "in_place": True,
    }


def _shop(
    tmp_path: Path,
) -> tuple[sqlite3.Connection, Ontology, dict[str, Any], Callable[..., bool]]:
    con = sqlite3.connect(tmp_path / "shop.sqlite")
    con.executescript(
        """
        create table customer (customer_id integer, credit integer);
        create table orders (order_id integer, customer_id integer, amount integer);
        create table badge (customer_id integer, level integer);
        insert into customer values (1,100),(2,200),(3,300);
        insert into orders values (10,1,5),(11,1,7),(12,2,9);
        insert into badge values (1,1),(2,2),(3,2);
        """
    )
    onto = Ontology()
    onto.add_object("shop.customer", "shop.customer", ["customer_id"])
    onto.add_object("shop.orders", "shop.orders", ["order_id"])
    onto.add_object("shop.badge", "shop.badge", ["customer_id"])
    onto.add_link(
        "orders_customer", "shop.orders", ["customer_id"], "shop.customer", ["customer_id"]
    )
    onto.add_link("badge_customer", "shop.badge", ["customer_id"], "shop.customer", ["customer_id"])
    for name, link in list(onto.links.items()):
        onto.links[name] = replace(link, cardinality="many_to_one", max_fanout=1)
    catalog = {
        "space_id": "s",
        "tables": {
            "shop.customer": _table("shop.customer", ("customer_id", "credit")),
            "shop.orders": _table("shop.orders", ("order_id", "customer_id", "amount")),
            "shop.badge": _table("shop.badge", ("customer_id", "level")),
        },
    }

    def unique(info: Any, keys: frozenset[str]) -> bool:
        if not keys:
            return False
        table = str(info["bare_name"])
        cols = ", ".join(sorted(keys))
        n_all, n_nn, n_dist = con.execute(
            f"select count(*), count({cols}), count(distinct {cols}) from {table}"
        ).fetchone()
        return bool(n_all) and n_all == n_nn and n_all == n_dist

    return con, onto, catalog, unique


def test_sqlite_unique_parent_passes_and_fan_trap_refuses(tmp_path: Path) -> None:
    con, onto, catalog, unique = _shop(tmp_path)
    try:
        ok = (
            "SELECT SUM(c.credit) AS s FROM shop.customer c "
            "JOIN shop.badge b ON c.customer_id = b.customer_id"
        )
        bad = (
            "SELECT SUM(c.credit) AS s FROM shop.customer c "
            "JOIN shop.orders o ON c.customer_id = o.customer_id"
        )
        why_group = "unverified_join: grouped_join_not_on_key"
        why_fan = "unverified_join:fan_trap"
        assert (
            join_measured.shape_refusal(
                ok, why_group, onto, catalog, unique=unique, counts=lambda _t: (1, 1)
            )
            is None
        )
        assert (
            join_measured.shape_refusal(
                bad, why_fan, onto, catalog, unique=unique, counts=lambda _t: (3, 2)
            )
            == why_fan
        )
    finally:
        con.close()
