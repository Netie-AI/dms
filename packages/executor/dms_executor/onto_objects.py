"""The confirmed things as the action engine sees them (dms#280): types, and a read-only look
at the customer's rows. The engine itself is ``dms_core.control_plane.onto_actions``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dms_core.control_plane.onto_actions import (
    MAX_OBJECTS,
    ActionRefused,
    Catalog,
    ObjectType,
    SourceLink,
    declare,
    key_text,
    things_store,
)

from dms_executor.onto_propose import _ident, _relation
from dms_executor.onto_view import build_view, item_title, scoped_items

PAGE = 50


class SpaceRows:
    """The customer's rows, read from the lake. Keys compare as text, exactly as stored."""

    def __init__(self, warehouse: Path | str, types: Mapping[str, ObjectType]) -> None:
        self.path = Path(warehouse)
        self.types = types

    def _read(self, sql: str, args: Sequence[Any]) -> list[dict[str, Any]]:
        from dms_executor.demo_warehouse import connect_serving

        con = connect_serving(self.path)
        try:
            cur = con.execute(sql, list(args))
            names = [d[0] for d in cur.description]
            return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
        finally:
            con.close()

    def row(self, kind: ObjectType, key: Mapping[str, str]) -> dict[str, Any] | None:
        where = " AND ".join(f"CAST({_ident(k)} AS VARCHAR) = ?" for k in kind.key)
        got = self._read(
            f"SELECT * FROM {_relation(kind.name)} WHERE {where} LIMIT 2",
            [key[k] for k in kind.key],
        )
        return got[0] if len(got) == 1 else None

    def children(self, link: SourceLink, parent_key: str) -> list[dict[str, str]]:
        child = self.types[link.child]
        cols = ", ".join(f"CAST({_ident(k)} AS VARCHAR) AS {_ident(k)}" for k in child.key)
        got = self._read(
            f"SELECT {cols} FROM {_relation(child.name)} WHERE CAST({_ident(link.column)} AS "
            f"VARCHAR) = ? ORDER BY ALL LIMIT {MAX_OBJECTS + 1}",
            [parent_key],
        )
        return [{k: str(v) for k, v in r.items()} for r in got]


def space_catalog(
    warehouse: Path | str, tables: Sequence[str], space_id: str
) -> tuple[Catalog, SpaceRows]:
    """Only what is confirmed, granted and still fits the data, plus types of our own."""
    from dms_executor.demo_warehouse import connect_serving

    items = scoped_items(space_id, "approved")
    con = connect_serving(Path(warehouse))
    try:
        view = build_view(con, items, tables)
    finally:
        con.close()
    types: dict[str, ObjectType] = {}
    for row in items:
        payload = row["payload"]
        if row["kind"] != "object":
            continue
        relation = str(payload.get("relation") or "")
        if not payload.get("own") and relation not in view.title_of:
            continue
        kind = declare(
            payload,
            item_id=str(row["id"]),
            title=view.title_of.get(relation) or item_title("object", payload),
            columns=list(view.columns.get(relation, {})),
        )
        types[kind.name] = kind
    links = []
    for info in view.links.values():
        link = view.onto.links[info.name]
        if len(link.from_columns) == 1:
            links.append(
                SourceLink(info.ref, link.from_object, link.from_columns[0], link.to_object)
            )
    return Catalog(types, tuple(links)), SpaceRows(warehouse, types)


def things(
    catalog: Catalog, rows: SpaceRows, space_id: str, title: str, find: str = ""
) -> dict[str, Any]:
    """A page of one kind of thing, the customer's values beside DMS's own."""
    kind = catalog.find(title)
    mine = {key_text(r.key): r for r in things_store().all(space_id, kind.name)}
    found: list[dict[str, Any]] = []
    if kind.own:
        for row in list(mine.values()):
            shown = {**row.key, **row.props}
            if find.casefold() in " ".join(str(v) for v in shown.values()).casefold():
                found.append({"key": row.key, "source": {}, "own": row.props})
    else:
        from dms_core.pii import Masker

        from dms_executor.plain_path import _mask_cell

        cols = ", ".join(_ident(c) for c in kind.source)
        texts = " OR ".join(
            f"CAST({_ident(c)} AS VARCHAR) ILIKE ? ESCAPE '\\'" for c in kind.source
        )
        safe = find.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        order = ", ".join(_ident(k) for k in kind.key)
        masker = Masker()
        for raw in rows._read(
            f"SELECT {cols} FROM {_relation(kind.name)} WHERE {texts} ORDER BY {order} "
            f"LIMIT {PAGE + 1}",
            [f"%{safe}%"] * len(kind.source),
        ):
            key = {k: str(raw[k]) for k in kind.key}
            kept = mine.get(key_text(key))
            shown = {
                c: _mask_cell(masker, kind.name, c, raw[c]) for c in kind.source if c not in key
            }
            found.append({"key": key, "source": shown, "own": kept.props if kept else {}})
    return {
        "type": kind.title,
        "own": kind.own,
        "key": list(kind.key),
        "properties": [vars(p) for p in kind.props.values()],
        "things": found[:PAGE],
        "more": len(found) > PAGE,
    }


def changed_object(
    warehouse: Path | str,
    tables: Sequence[str],
    space_id: str,
    item_id: str,
    own_properties: Sequence[Any],
    rules: Sequence[Any],
) -> dict[str, Any]:
    """The confirmed object's payload with new properties and rules, or a refusal."""
    row = next((r for r in scoped_items(space_id, "approved") if r["id"] == item_id), None)
    if row is None or row["kind"] != "object":
        raise ActionRefused("type_not_defined", "Confirm the thing first.")
    catalog, _rows = space_catalog(warehouse, tables, space_id)
    now = next((t for t in catalog.types.values() if t.item_id == item_id), None)
    if now is None:
        raise ActionRefused("type_not_defined", "That thing no longer fits its data.")
    payload = {**row["payload"], "own_properties": list(own_properties), "rules": list(rules)}
    kind = declare(payload, item_id=item_id, title=now.title, columns=now.source)
    for prop in kind.props.values():
        if prop.type == "link":
            catalog.find(prop.to)
    gone = set(now.props) - set(kind.props)
    held = {n for r in things_store().all(space_id, kind.name) for n in r.props}
    if gone & held:
        raise ActionRefused(
            "property_in_use", f"{', '.join(sorted(gone & held))} still holds values."
        )
    return payload


def own_type(title: str, key: str) -> dict[str, Any]:
    """A thing that lives in DMS only: no table, one key."""
    from dms_core.control_plane.onto_actions import _name

    name = " ".join(title.split())
    if not name or len(name) > 80:
        raise ActionRefused("title_required", "It needs a name.")
    column = _name(key, "key")
    return {
        "name": f"own:{name.casefold()}",
        "relation": "",
        "own": True,
        "key": [column],
        "title": name,
        "description": "",
        "own_properties": [],
        "rules": [],
    }
