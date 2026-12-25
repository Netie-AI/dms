"""A join proven on the data (``DMS_PROVEN_JOINS``), for the rule 16 check.

Off unless the variable is exactly ``1``. On, a column equality between two
tables of one source that no link covers is measured. It becomes a link only
when all hold:

- the parent column is unique and non-null,
- every non-null child value is in it (an orphan drops rows from an inner join),
- both columns are of one key type,
- the child column is not the child's own key (two 1..n id ranges contain each
  other by accident),
- an integer child column is written like a pointer to that table (a count or a
  sequence also sits inside an id range).

The join rule itself is unchanged: fan and chasm traps still refuse.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.lake_registry import open_lake
from dms_executor.link_evidence import reads_as_reference
from dms_executor.link_inclusion import key_family
from dms_executor.ontology import Ontology

FLAG = "DMS_PROVEN_JOINS"

log = logging.getLogger(__name__)


def enabled(env: Mapping[str, str] | None = None) -> bool:
    bag = os.environ if env is None else env
    return bag.get(FLAG) == "1"


def add_proven_links(sql: str, onto: Ontology, catalog: Mapping[str, Any]) -> None:
    """Add to ``onto`` each undeclared join of ``sql`` the rows prove."""
    for (left, lcol), (right, rcol) in _equalities(sql, catalog):
        if _linked(onto, left, lcol, right, rcol):
            continue
        proven = [
            (child, ccol, parent, pcol)
            for child, ccol, parent, pcol in ((left, lcol, right, rcol), (right, rcol, left, lcol))
            if _proven(catalog, child, ccol, parent, pcol)
        ]
        if len(proven) != 1:
            continue
        child, ccol, parent, pcol = proven[0]
        try:
            onto.add_link(
                f"proven_{len(onto.links) + 1}",
                str(child["name"]),
                [ccol],
                str(parent["name"]),
                [pcol],
            )
        except (KeyError, ValueError):
            continue


Side = tuple[Mapping[str, Any], str]


def _equalities(sql: str, catalog: Mapping[str, Any]) -> list[tuple[Side, Side]]:
    """Column equalities relating two catalog tables, one per pair of tables.

    A pair joined on two columns needs a composite link; that is not proven here.
    """
    from dms_executor.inplace_query import _resolve_table_entry

    try:
        tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - the join rule refuses what it cannot parse
        return []
    aliases: dict[str, Mapping[str, Any]] = {}
    for node in tree.find_all(exp.Table):
        _key, entry = _resolve_table_entry(catalog, node)
        if entry is not None and entry.get("kind") != "people_map":
            aliases[node.alias_or_name.casefold()] = entry
    pairs: dict[frozenset[str], list[tuple[Side, Side]]] = {}
    for eq in tree.find_all(exp.EQ):
        sides: list[Side] = []
        for col in (eq.this, eq.expression):
            if not isinstance(col, exp.Column):
                break
            info = aliases.get(col.table.casefold())
            name = _column(info, col.name) if info is not None else None
            if info is None or name is None:
                break
            sides.append((info, name))
        if len(sides) != 2 or sides[0][0]["name"] == sides[1][0]["name"]:
            continue
        pair = frozenset(str(s[0]["name"]) for s in sides)
        pairs.setdefault(pair, []).append((sides[0], sides[1]))
    return [found[0] for found in pairs.values() if len(found) == 1]


def _column(info: Mapping[str, Any], name: str) -> str | None:
    low = name.casefold()
    return next(
        (str(c["name"]) for c in info.get("columns", []) if str(c["name"]).casefold() == low),
        None,
    )


def _family(info: Mapping[str, Any], name: str) -> str | None:
    for col in info.get("columns", []):
        if str(col["name"]) == name:
            return key_family(str(col.get("type") or ""))
    return None


def _linked(
    onto: Ontology,
    left: Mapping[str, Any],
    lcol: str,
    right: Mapping[str, Any],
    rcol: str,
) -> bool:
    ends = {
        (str(left["name"]).casefold(), lcol.casefold()),
        (str(right["name"]).casefold(), rcol.casefold()),
    }
    for link in onto.links.values():
        if len(link.from_columns) != 1:
            continue
        have = {
            (link.from_object.casefold(), link.from_columns[0].casefold()),
            (link.to_object.casefold(), link.to_columns[0].casefold()),
        }
        if have == ends:
            return True
    return False


def _proven(
    catalog: Mapping[str, Any],
    child: Mapping[str, Any],
    ccol: str,
    parent: Mapping[str, Any],
    pcol: str,
) -> bool:
    from dms_executor.inplace_query import _verify_parent_key_unique

    if child.get("source_id") != parent.get("source_id"):
        return False
    family = _family(child, ccol)
    if family is None or family != _family(parent, pcol):
        return False
    if family == "int" and not reads_as_reference(ccol, str(parent["bare_name"]), pcol):
        return False
    if not _verify_parent_key_unique(catalog, parent, [pcol]):
        return False
    if _verify_parent_key_unique(catalog, child, [ccol]):
        return False
    return _covered(catalog, child, ccol, parent, pcol)


def _covered(
    catalog: Mapping[str, Any],
    child: Mapping[str, Any],
    ccol: str,
    parent: Mapping[str, Any],
    pcol: str,
) -> bool:
    """Every non-null child value is in the parent column, and there is one."""
    from dms_executor.inplace_query import (
        _exec_fetch_all,
        _quote_ident,
        _remote_table_sql,
        open_readonly_source,
    )

    dialect = str(child.get("dialect") or SERVING_DIALECT)
    in_place = bool(child.get("in_place"))

    def ref(info: Mapping[str, Any]) -> str:
        schema, table = str(info["remote_schema"]), str(info["remote_table"])
        if in_place:
            return _remote_table_sql(dialect, schema, table)
        quoted = _quote_ident(dialect, table)
        return quoted if schema in {"", "main"} else f"{_quote_ident(dialect, schema)}.{quoted}"

    c, p = _quote_ident(dialect, ccol), _quote_ident(dialect, pcol)
    probe = (
        f"SELECT COUNT(*), SUM(CASE WHEN k.v IS NULL THEN 1 ELSE 0 END) "
        f"FROM (SELECT {c} AS v FROM {ref(child)} WHERE {c} IS NOT NULL) x "
        f"LEFT JOIN (SELECT {p} AS v FROM {ref(parent)}) k ON x.v = k.v"
    )
    try:
        if in_place:
            cfg = catalog["configs_by_id"][child["source_id"]]
            with open_readonly_source(cfg, secret_resolver=catalog.get("secret_resolver")) as guard:
                _, rows = _exec_fetch_all(guard, probe)
        else:
            wh = catalog.get("warehouse")
            if wh is None or not Path(wh).is_file():
                return False
            con = open_lake(Path(wh))
            try:
                rows = con.execute(probe).fetchall()
            finally:
                con.close()
    except Exception as exc:  # noqa: BLE001 - unmeasured is not proven
        log.info("proven_join probe failed: %s", type(exc).__name__)
        return False
    total, missing = int(rows[0][0] or 0), int(rows[0][1] or 0)
    return total > 0 and missing == 0
