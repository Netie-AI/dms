"""The confirmed ontology of one Space, as answers may use it (CONNECT-ASK-02, dms#284).

``DMS_ONTO_ASK`` defaults off. Only the exact digit 1 turns it on. On, a question in a
Space that is not a demo Space is planned over this view and nothing else
(:mod:`dms_executor.onto_ask`).

The view holds only what a steward confirmed for this Space (``onto_data`` items with
status ``approved``), over tables the Space is granted, and only what still holds on the
data now: ``Ontology.verify`` measures every key and link again. An item that fails is
left out and named in ``set_aside``, with the reason in plain words. The Space filter
does not depend on ``DMS_ONTO_SPACE_SCOPE``.

Names a person reads are the steward's (``title``). The physical relation stays the
ontology's own name, so the join gate reads the same names the SQL does.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dms_executor.ontology import Ontology, Violation

FLAG = "DMS_ONTO_ASK"

_LANDING = ("main_", "public_")
_VIEW_CACHE: dict[tuple[Any, ...], ConfirmedView] = {}
_CACHE_MAX = 32


def enabled() -> bool:
    """True only for the exact string ``1``."""
    return os.environ.get(FLAG) == "1"


def table_title(relation: str) -> str:
    """``bronze.main_order_lines`` -> ``Order lines``. A shown name, never a match rule."""
    stem = relation.rsplit(".", 1)[-1]
    for prefix in _LANDING:
        if stem.lower().startswith(prefix) and len(stem) > len(prefix):
            stem = stem[len(prefix) :]
    words = re.sub(r"[_\s]+", " ", stem).strip()
    return words[:1].upper() + words[1:] if words else relation


def item_title(kind: str, payload: Mapping[str, Any]) -> str:
    """The name a person reads for one item: the steward's, else one from the data."""
    for key in ("title", "label"):
        got = payload.get(key)
        if isinstance(got, str) and got.strip():
            return " ".join(got.split())
    if kind == "object":
        return table_title(str(payload.get("relation") or payload.get("name") or ""))
    if kind == "link":
        cols = payload.get("from_columns")
        return ", ".join(str(c) for c in cols) if isinstance(cols, list) else ""
    return str(payload.get("name") or "").replace("_", " ").strip()


@dataclass(frozen=True)
class MeasureInfo:
    name: str
    title: str
    relation: str
    expression: str
    description: str
    unit: str
    as_of: str
    item_id: str
    #: Other words people here use for it, as the steward wrote them.
    synonyms: tuple[str, ...] = ()


@dataclass(frozen=True)
class LinkInfo:
    #: What a plan writes to name this link: ``Shipment.origin_id``.
    ref: str
    name: str
    title: str
    item_id: str


@dataclass
class ConfirmedView:
    onto: Ontology
    #: Shown name -> relation, and back.
    relation_of: dict[str, str] = field(default_factory=dict)
    title_of: dict[str, str] = field(default_factory=dict)
    descriptions: dict[str, str] = field(default_factory=dict)
    #: relation -> {column: type}, spelled as stored.
    columns: dict[str, dict[str, str]] = field(default_factory=dict)
    measures: dict[str, MeasureInfo] = field(default_factory=dict)
    links: dict[str, LinkInfo] = field(default_factory=dict)
    #: Links some rows leave blank. The rows are real, so a join must not drop them.
    blank_links: set[str] = field(default_factory=set)
    item_ids: dict[str, str] = field(default_factory=dict)
    set_aside: list[dict[str, str]] = field(default_factory=list)
    #: Items a steward confirmed, before anything was set aside.
    confirmed_count: int = 0

    @property
    def usable(self) -> bool:
        return bool(self.onto.objects)

    def link_of(self, name: str) -> LinkInfo | None:
        return next((x for x in self.links.values() if x.name == name), None)


def scoped_items(space_id: str | None, status: str) -> list[dict[str, Any]]:
    """This Space's items in one status. A store that cannot be read raises."""
    from dms_core.control_plane.onto_data import ontology_data_store

    return ontology_data_store().space_items(space_id, status)


def confirmed_view(warehouse: Path, space_id: str | None, grants: Collection[str]) -> ConfirmedView:
    """Read, scope, grant-check and measure. Cached until the data or an item changes."""
    items = scoped_items(space_id, "approved")
    path = Path(warehouse)
    stat = path.stat()
    key = (
        str(path.resolve()),
        stat.st_mtime_ns,
        stat.st_size,
        space_id or "",
        tuple(sorted(str(g).lower() for g in grants)),
        tuple(
            (str(i.get("id")), json.dumps(i.get("payload"), sort_keys=True, default=str))
            for i in items
        ),
    )
    hit = _VIEW_CACHE.get(key)
    if hit is not None:
        return hit
    from dms_executor.demo_warehouse import connect_serving

    con = connect_serving(path)
    try:
        view = build_view(con, items, grants)
    finally:
        con.close()
    if len(_VIEW_CACHE) >= _CACHE_MAX:
        _VIEW_CACHE.pop(next(iter(_VIEW_CACHE)))
    _VIEW_CACHE[key] = view
    return view


def build_view(
    con: Any, items: Sequence[Mapping[str, Any]], grants: Collection[str]
) -> ConfirmedView:
    granted = {str(g).lower() for g in grants}
    aside: list[dict[str, str]] = []

    def drop(row: Mapping[str, Any], why: str) -> None:
        payload = row.get("payload") or {}
        aside.append(
            {
                "item_id": str(row.get("id") or ""),
                "kind": str(row.get("kind") or ""),
                "title": item_title(str(row.get("kind") or ""), payload),
                "why": why,
            }
        )

    by_kind: dict[str, list[Mapping[str, Any]]] = {"object": [], "link": [], "measure": []}
    for row in items:
        kind = str(row.get("kind") or "")
        if kind in by_kind and isinstance(row.get("payload"), Mapping):
            by_kind[kind].append(row)
    confirmed = sum(len(rows) for rows in by_kind.values())

    # A later confirm of the same thing replaces the earlier one (rows are oldest first).
    objects = {str(r["payload"].get("relation") or ""): r for r in by_kind["object"]}
    objects.pop("", None)  # a type of our own with no table is not something to count
    kept_objects = {}
    for relation, row in objects.items():
        if relation.lower() in granted:
            kept_objects[relation] = row
        else:
            drop(row, "This Space is not granted its table.")
    links = {str(r["payload"].get("name") or ""): r for r in by_kind["link"]}
    measures = {str(r["payload"].get("name") or ""): r for r in by_kind["measure"]}

    def assemble() -> Ontology:
        rows = [*kept_objects.values(), *measures.values()]
        for row in links.values():
            p = row["payload"]
            # One-to-one is a claim about the child's own key. A draft that saw each parent
            # used once wrote it on any column, and the ontology then drops the link unsaid.
            own = {str(c) for c in kept_objects[str(p["from_object"])]["payload"]["key"]}
            single = bool(p.get("one_to_one")) and own == {str(c) for c in p["from_columns"]}
            rows.append({**row, "payload": {**p, "one_to_one": single}})
        return Ontology.from_store(rows)

    # Dropping one item can make another unusable, so measure until nothing fails.
    while True:
        for name, row in list(links.items()):
            ends = (row["payload"].get("from_object"), row["payload"].get("to_object"))
            if any(str(e) not in kept_objects for e in ends):
                drop(links.pop(name), "One of its two ends is not confirmed.")
        for name, row in list(measures.items()):
            if str(row["payload"].get("grain")) not in kept_objects:
                drop(measures.pop(name), "What it counts is not confirmed.")
        onto = assemble()
        unread = [n for n in links if n not in onto.links]
        unread_measures = [n for n in measures if n not in onto.measures]
        for name in unread:
            drop(links.pop(name), "It could not be read.")
        for name in unread_measures:
            drop(measures.pop(name), "It could not be read.")
        if unread or unread_measures:
            continue
        violations = onto.verify(con)
        if not violations:
            break
        subjects = {v.subject: v for v in violations}
        failed = False
        for relation in list(kept_objects):
            if relation in subjects:
                drop(kept_objects.pop(relation), plain_violation(subjects[relation]))
                failed = True
        for name in list(links):
            if name in subjects:
                drop(links.pop(name), plain_violation(subjects[name]))
                failed = True
        if not failed:  # a violation that names nothing we hold: trust none of it
            kept_objects.clear()
    for name, link in list(onto.links.items()):
        if link.cardinality != "many_to_one":
            drop(
                links[name], "The value it points to is not unique, so joining would double count."
            )
            del onto.links[name]
            links.pop(name)

    view = ConfirmedView(onto=onto, set_aside=aside, confirmed_count=confirmed)
    taken: set[str] = set()
    for relation, row in kept_objects.items():
        title = item_title("object", row["payload"])
        if title.casefold() in taken:
            title = f"{title} ({relation.rsplit('.', 1)[-1]})"
        taken.add(title.casefold())
        view.relation_of[title] = relation
        view.title_of[relation] = title
        view.item_ids[relation] = str(row.get("id") or "")
        view.descriptions[relation] = str(row["payload"].get("description") or "")
        described = con.execute(f"DESCRIBE SELECT * FROM {relation}").fetchall()
        view.columns[relation] = {
            str(r[0]): str(r[1]) for r in described if not str(r[0]).startswith("_")
        }
    for name, row in links.items():
        link = onto.links[name]
        ref = f"{view.title_of[link.from_object]}.{'+'.join(link.from_columns)}"
        if ref in view.links:  # one column pointing at two things: say which
            ref = f"{ref} to {view.title_of[link.to_object]}"
        blank = " OR ".join(f'"{c}" IS NULL' for c in link.from_columns)
        if con.execute(f"SELECT 1 FROM {link.from_object} WHERE {blank} LIMIT 1").fetchone():
            view.blank_links.add(name)
        view.links[ref] = LinkInfo(
            ref, name, item_title("link", row["payload"]), str(row.get("id") or "")
        )
    for name, row in measures.items():
        if name not in onto.measures:
            continue
        payload = row["payload"]
        columns = {c.casefold() for c in view.columns[str(payload["grain"])]}
        as_of = str(payload.get("as_of") or "")
        if as_of and as_of.casefold() not in columns:
            drop(row, "The date column it is counted on is gone.")
            del onto.measures[name]
            continue
        try:
            con.execute(f"SELECT {payload['expression']} FROM {payload['grain']} LIMIT 0")
        except Exception:  # noqa: BLE001 - a column it needs is gone
            drop(row, "Its formula no longer runs on this table.")
            del onto.measures[name]
            continue
        view.measures[name] = MeasureInfo(
            name=name,
            title=item_title("measure", payload),
            relation=str(payload["grain"]),
            expression=str(payload["expression"]),
            description=str(payload.get("description") or ""),
            unit=str(payload.get("unit") or ""),
            as_of=as_of,
            item_id=str(row.get("id") or ""),
            synonyms=tuple(str(x) for x in payload.get("synonyms") or ()),
        )
    return view


_PLAIN = {
    "key_unique": "Its key repeats, so rows could be counted twice.",
    "key_not_null": "Some rows have no key.",
    "business_key_unique": "Its own number repeats.",
    "relation_readable": "Its table could not be read.",
    "link_readable": "One of its columns could not be read.",
    "link_unmeasurable": "The table it points to is empty.",
    "fk_is_child_key": "It is built on the row's own number, not on a pointer to something else.",
    "fk_intact": "Some rows point to something that does not exist.",
}


def plain_violation(violation: Violation) -> str:
    return _PLAIN.get(violation.check, "It no longer fits the data.")
