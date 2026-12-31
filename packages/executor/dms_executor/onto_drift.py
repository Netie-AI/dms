"""ONTO-DRIFT-01: an approved item whose table or column is gone is stale.

``DMS_ONTO_DRIFT`` defaults to 0. When it is 1, the customer-Space ask path
compares each approved object, link, measure and grain with the columns the
lake holds now. An item that names a table or a column that is no longer
there is left out of the served ontology and kept, with the reason, under
``onto.__dict__["_stale_items"]``. The rest is verified and served as before.

What it does not do: it does not change the store (the item stays approved
until a steward revokes or re-approves it), it does not read a measure's
expression, and it does not check a relation that is not one plain table
name in the main schema (a subquery, a path, another schema). Those are left
to ``Ontology.verify``. A lake whose columns cannot be listed checks nothing.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_executor.ontology import Ontology, _payload_columns, _table_columns


def onto_drift_enabled() -> bool:
    """True only when ``DMS_ONTO_DRIFT`` is the digit 1. Unset is off."""
    return os.environ.get("DMS_ONTO_DRIFT", "0").strip() == "1"


@dataclass(frozen=True)
class StaleItem:
    item_id: str
    kind: str
    name: str
    reason: str

    def as_dict(self) -> dict[str, str]:
        return {"id": self.item_id, "kind": self.kind, "name": self.name, "reason": self.reason}


def _plain_table(relation: object) -> str:
    """The table a relation names, or "" when it is not one plain main-schema name."""
    text = str(relation or "").strip()
    if text.startswith('"') and text.endswith('"') and text.count('"') == 2:
        text = text[1:-1]
    if not text or not text.replace("_", "a").isalnum():
        return ""
    return text.casefold()


def _names(raw: object) -> list[str]:
    return [str(c).strip() for c in raw if str(c).strip()] if isinstance(raw, list) else []


def stale_items(
    items: Sequence[Mapping[str, Any]],
    table_columns: Mapping[str, set[str]],
) -> list[StaleItem]:
    """Approved items that name a table or column the lake no longer holds.

    ``table_columns`` is what is on disk now. Empty means it could not be
    read, and nothing is called stale on no evidence.
    """
    if not table_columns:
        return []
    live = {
        str(t).casefold(): {str(c).casefold() for c in cols} for t, cols in table_columns.items()
    }
    approved = [
        row
        for row in items
        if str(row.get("status") or "") == "approved" and isinstance(row.get("payload"), dict)
    ]
    out: list[StaleItem] = []
    gone: dict[str, str] = {}  # object name -> why it is stale
    tables: dict[str, str] = {}  # object name -> its plain table, "" when unchecked

    def _add(row: Mapping[str, Any], reason: str) -> None:
        payload = row["payload"]
        out.append(
            StaleItem(
                str(row.get("id") or ""),
                str(row.get("kind") or ""),
                str(payload.get("name") or ""),
                reason,
            )
        )

    def _missing(table: str, columns: Sequence[str]) -> list[str]:
        return sorted({c for c in columns if c.casefold() not in live[table]})

    for row in approved:
        if row.get("kind") != "object":
            continue
        payload = row["payload"]
        name = str(payload.get("name") or "")
        table = _plain_table(payload.get("relation"))
        tables[name] = table
        if not table:
            continue
        if table not in live:
            reason = f"table {table} is gone"
        else:
            lost = _missing(table, sorted(_payload_columns(payload)))
            reason = f"column {table}.{lost[0]} is gone" if lost else ""
        if reason:
            gone[name] = reason
            _add(row, reason)

    for row in approved:
        kind = row.get("kind")
        payload = row["payload"]
        if kind == "link":
            reason = ""
            for side, cols_key in (("from_object", "from_columns"), ("to_object", "to_columns")):
                obj = str(payload.get(side) or "")
                if obj in gone:
                    reason = f"object {obj} is stale: {gone[obj]}"
                    break
                table = tables.get(obj, "")
                if table and table in live:
                    lost = _missing(table, _names(payload.get(cols_key)))
                    if lost:
                        reason = f"column {table}.{lost[0]} is gone"
                        break
            if reason:
                _add(row, reason)
        elif kind in ("measure", "grain"):
            obj = str(payload.get("grain" if kind == "measure" else "object") or "")
            if obj in gone:
                _add(row, f"object {obj} is stale: {gone[obj]}")
    return out


def _approved_for_ask() -> list[dict[str, Any]]:
    """The approved items ``Ontology.from_store`` would read for this ask."""
    from dms_core.control_plane.onto_data import (
        ask_space_id,
        onto_space_scope_enabled,
        ontology_data_store,
    )

    store = ontology_data_store()
    if onto_space_scope_enabled():
        return list(store.approved_items(ask_space_id()))
    return list(store.approved_items())


def from_store_without_stale(warehouse: Path) -> Ontology:
    """``Ontology.from_store`` over the approved items that still match the lake."""
    items = _approved_for_ask()
    stale = stale_items(items, _table_columns(Path(warehouse)))
    dropped = {s.item_id for s in stale}
    kept = [row for row in items if str(row.get("id") or "") not in dropped] if stale else items
    onto = Ontology.from_store(kept)
    onto.__dict__["_stale_items"] = tuple(stale)
    return onto


def stale_of(onto: Ontology | None) -> tuple[StaleItem, ...]:
    """The stale items left out of ``onto``. Empty when the check did not run."""
    if onto is None:
        return ()
    return tuple(onto.__dict__.get("_stale_items") or ())
