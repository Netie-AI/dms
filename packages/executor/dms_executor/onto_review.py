"""What a steward sees and decides before answers may use it (dms#284, dms#283).

One page: every thing, every link and every measure DMS found, each in plain words, with
what was checked on the data **now** (the numbers are measured when the page is read, not
copied from the draft) and one example. The steward confirms, renames or refuses each.

Objects and links are found by measuring keys. A measure is never made up by this code
(rule 16): it comes from the model's draft or from the steward's own formula, and it is
only run here, not judged.

Only reached with ``DMS_ONTO_ASK=1``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dms_executor.onto_propose import (
    DraftLink,
    DraftMeasure,
    DraftObject,
    _check_link,
    _check_measure,
    _check_object,
    _ident,
    _relation,
    _schema,
)
from dms_executor.onto_view import build_view, item_title, scoped_items, table_title

SOURCE = "onto-review"
TITLE_MAX = 80
TEXT_MAX = 400
NEED_LINKS = 3
_ORDER = {"object": 0, "link": 1, "measure": 2}


class ReviewRefused(ValueError):
    """A decision that cannot be taken. ``code`` is stable; the text is for the page."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code = code


def _connect(warehouse: Path | str) -> Any:
    from dms_executor.demo_warehouse import connect_serving

    return connect_serving(Path(warehouse))


# ---------------------------------------------------------------- the page
def _latest(space_id: str) -> list[dict[str, Any]]:
    """One row per thing: confirmed wins, then refused, then the newest proposal."""
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for status in ("proposed", "revoked", "approved"):
        for row in scoped_items(space_id, status):
            payload = row.get("payload") or {}
            if row.get("kind") in _ORDER and payload.get("name"):
                rows[(str(row["kind"]), str(payload["name"]))] = row
    return list(rows.values())


def review(warehouse: Path | str, tables: Sequence[str], space_id: str) -> dict[str, Any]:
    rows = _latest(space_id)
    con = _connect(warehouse)
    try:
        view = build_view(con, [r for r in rows if r["status"] == "approved"], tables)
        aside = {x["item_id"]: x["why"] for x in view.set_aside}
        titles = {
            str(r["payload"].get("relation") or r["payload"]["name"]): item_title(
                "object", r["payload"]
            )
            for r in rows
            if r["kind"] == "object"
        }
        cards = [_card(con, row, titles, {str(t).lower() for t in tables}) for row in rows]
    finally:
        con.close()
    for card in cards:
        why = aside.get(card["item_id"])
        if why:
            card["not_used"] = why
    cards.sort(key=lambda c: (_ORDER[c["kind"]], c["title"].casefold()))
    count = {s: sum(1 for c in cards if c["status"] == s) for s in ("proposed", "approved")}
    return {
        "space_id": space_id,
        "waiting": count["proposed"],
        "confirmed": count["approved"],
        "items": cards,
        "tables_without_object": sorted(
            table_title(t) for t in tables if t not in titles and _readable(t)
        ),
    }


def _readable(table: str) -> bool:
    return not table.rsplit(".", 1)[-1].startswith("_")


def _card(
    con: Any, row: Mapping[str, Any], titles: Mapping[str, str], granted: set[str]
) -> dict[str, Any]:
    kind, payload = str(row["kind"]), row["payload"]
    card: dict[str, Any] = {
        "item_id": str(row["id"]),
        "kind": kind,
        "status": str(row["status"]),
        "title": item_title(kind, payload),
        "description": str(payload.get("description") or ""),
        "from_model": str(row.get("source") or "") == "onto-propose-ai",
        "fits": False,
        "says": "",
        "evidence": [],
        "example": "",
        "warning": "",
    }
    reader = {"object": _object_facts, "link": _link_facts, "measure": _measure_facts}[kind]
    reads = {
        "object": (payload.get("relation"),),
        "link": (payload.get("from_object"), payload.get("to_object")),
        "measure": (payload.get("grain"),),
    }[kind]
    if kind == "object" and payload.get("own"):
        card.update(says="Kept in DMS only.", fits=True, own=True, key=list(payload["key"]))
    elif any(str(t).lower() not in granted for t in reads):
        card["evidence"] = ["This Space cannot read the table any more."]
    else:
        try:
            card.update(reader(con, payload, titles))
        except Exception:  # noqa: BLE001 - the page says so; the item cannot be confirmed
            card["evidence"] = ["DMS could not check this on the data."]
    if kind == "object":
        card["own_properties"] = list(payload.get("own_properties") or [])
        card["rules"] = list(payload.get("rules") or [])
    return card


def _n(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:,.2f}"
    return f"{value:,}" if isinstance(value, int) else str(value)


def _rows(n: int) -> str:
    return f"{_n(n)} row" if n == 1 else f"{_n(n)} rows"


def _a(name: str) -> str:
    return f"{'an' if name[:1].lower() in 'aeiou' else 'a'} {name}"


def _thing(relation: str) -> str:
    """A first name for one row of a table: ``order_lines`` -> ``Order line``. He may rename."""
    from dms_executor.plain_path import _singular

    words = table_title(relation).split(" ")
    if words[-1].isascii() and words[-1].isalpha():
        words[-1] = _singular(words[-1])
    title = " ".join(words)
    return title[:1].upper() + title[1:]


def _maybe_chance(con: Any, child: str, column: str, parent: str, key: str) -> bool:
    """Two columns of plain numbers fit each other by accident (a quantity of 3 and row 3).

    True when the values are whole numbers and neither name leads to the other.
    """
    from dms_executor.onto_plan import family
    from dms_executor.plain_path import _alnum, _col_stem, _table_stems

    kinds = {
        str(c).casefold(): family(str(k))
        for c, k, *_ in con.execute(f"DESCRIBE SELECT * FROM {_relation(child)}").fetchall()
    }
    if kinds.get(column.casefold()) != "number":
        return False
    names = {_alnum(key), _col_stem(key), *_table_stems(parent)} - {None, "id"}
    return not ({_alnum(column), _col_stem(column)} & names)


def _shown(relation: str, column: str, value: Any) -> str:
    """A cell for the page. A personal value shows as hidden, never as itself."""
    from dms_core.pii import Masker, is_mask_token

    from dms_executor.plain_path import _mask_cell

    got = _mask_cell(Masker(), relation, column, value)
    return "(hidden)" if is_mask_token(got) or "DMSMASK_" in str(got) else str(got)


def _object_facts(con: Any, p: Mapping[str, Any], _t: Mapping[str, str]) -> dict[str, Any]:
    rel, key = str(p["relation"]), [str(k) for k in p["key"]]
    table = _relation(rel)
    cols = ", ".join(_ident(k) for k in key)
    blank = " OR ".join(f"{_ident(k)} IS NULL" for k in key)
    total, empty, distinct = con.execute(
        f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {blank}), "
        f"(SELECT COUNT(*) FROM (SELECT DISTINCT {cols} FROM {table})) FROM {table}"
    ).fetchone()
    name, words = item_title("object", p), " + ".join(key)
    out: dict[str, Any] = {
        "says": f"Each row of {table_title(rel)} is one {name}, told apart by {words}.",
        "fits": total > 0 and not empty and distinct == total,
        "key": key,
    }
    if out["fits"]:
        out["evidence"] = [f"{_rows(total)}, each with its own {words}. None blank, none twice."]
        first = con.execute(f"SELECT {cols} FROM {table} ORDER BY {cols} LIMIT 1").fetchone()
        shown = ", ".join(_shown(rel, k, v) for k, v in zip(key, first, strict=True))
        out["example"] = f"{name} {shown}"
    else:
        out["evidence"] = [
            "The table is empty."
            if not total
            else f"{_n(total - distinct)} of {_rows(total)} repeat a {words} and {_n(empty)} have "
            "none, so rows could be counted twice."
        ]
    return out


def _link_facts(con: Any, p: Mapping[str, Any], titles: Mapping[str, str]) -> dict[str, Any]:
    child, parent = str(p["from_object"]), str(p["to_object"])
    cc, pc = [str(c) for c in p["from_columns"]], [str(c) for c in p["to_columns"]]
    a, b = titles.get(child) or table_title(child), titles.get(parent) or table_title(parent)
    on = " AND ".join(f"p.{_ident(y)} = c.{_ident(x)}" for x, y in zip(cc, pc, strict=True))
    blank = " OR ".join(f"c.{_ident(x)} IS NULL" for x in cc)
    found = f"EXISTS (SELECT 1 FROM {_relation(parent)} p WHERE {on})"
    total, empty, lost = con.execute(
        f"SELECT COUNT(*), COUNT(*) FILTER (WHERE {blank}), "
        f"COUNT(*) FILTER (WHERE NOT ({blank}) AND NOT {found}) FROM {_relation(child)} c"
    ).fetchone()
    keys = ", ".join(_ident(c) for c in pc)
    rows, distinct = con.execute(
        f"SELECT COUNT(*), (SELECT COUNT(*) FROM (SELECT DISTINCT {keys} FROM "
        f"{_relation(parent)})) FROM {_relation(parent)}"
    ).fetchone()
    named = total - empty
    words = ", ".join(cc)
    out: dict[str, Any] = {
        "says": f"Each {a} has one {b}, found by {words}.",
        "fits": named > 0 and not lost and rows == distinct,
        "from": a,
        "to": b,
        "on": words,
    }
    seen = [f"{_n(named - lost)} of {_n(named)} {words} values lead to {_a(b)} that exists."]
    if empty:
        seen.append(
            f"{_rows(empty)} leave it blank. They stay in every total, in a group of their own."
        )
    if lost:
        seen.append(
            f"{_rows(lost)} point to {_a(b)} that does not exist, so answers cannot use this link "
            "until that is put right."
        )
    if rows != distinct:
        seen.append(f"{b} has the same {', '.join(pc)} more than once, so rows would count double.")
    out["evidence"] = seen
    if len(cc) == 1 and _maybe_chance(con, child, cc[0], parent, pc[0]):
        out["warning"] = (
            f"{words} and {', '.join(pc)} are both plain numbers and their names do not match, so "
            "this may fit by chance."
        )
    # One real pair, so a wrong link is easy to see.
    key = ", ".join(f"c.{_ident(x)}" for x in cc)
    label = _name_column(con, parent, pc)
    shown = f"p.{_ident(label or pc[0])}"
    first = con.execute(
        f"SELECT {key}, {shown} FROM {_relation(child)} c JOIN {_relation(parent)} p "
        f"ON {on} ORDER BY {key} LIMIT 1"
    ).fetchone()
    if first:
        left = ", ".join(_shown(child, x, v) for x, v in zip(cc, first, strict=False))
        right = _shown(parent, label, first[-1]) if label else left
        out["example"] = f"{words} {left} is the {b} {right}"
    return out


def _name_column(con: Any, relation: str, key: Sequence[str]) -> str:
    """A text column that names each row once, to show beside a key. Empty when none does."""
    from dms_executor.onto_plan import family

    for name, kind, *_ in con.execute(f"DESCRIBE SELECT * FROM {_relation(relation)}").fetchall():
        if name in key or str(name).startswith("_") or family(str(kind)) != "text":
            continue
        rows, distinct = con.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT {_ident(name)}) FROM {_relation(relation)}"
        ).fetchone()
        if rows == distinct:
            return str(name)
    return ""


def _measure_facts(con: Any, p: Mapping[str, Any], titles: Mapping[str, str]) -> dict[str, Any]:
    from dms_executor.onto_plan import family

    grain, formula = str(p["grain"]), str(p["expression"])
    name = titles.get(grain) or table_title(grain)
    as_of = str(p.get("as_of") or "")
    where = (
        f" WHERE {_ident(as_of)} = (SELECT MAX({_ident(as_of)}) FROM {_relation(grain)})"
        if as_of
        else ""
    )
    total, value = con.execute(
        f"SELECT COUNT(*), {formula} FROM {_relation(grain)}{where}"
    ).fetchone()
    unit = str(p.get("unit") or "").strip()
    says = str(p.get("description") or "").strip() or f"Worked out as {formula}."
    out: dict[str, Any] = {
        "says": says[:1].upper() + says[1:],
        "formula": formula,
        "counted_on": name,
        "as_of": as_of,
        "unit": unit,
        "synonyms": [str(x) for x in p.get("synonyms") or []],
        "fits": value is not None,
        "evidence": [
            f"Counted on {_rows(total)} of {name}"
            + (f", the ones on the latest {as_of}." if as_of else ".")
        ],
        "example": f"Right now this is {_n(value)}{' ' + unit if unit else ''}."
        if value is not None
        else "Right now this has no value.",
        "date_columns": [
            str(c)
            for c, kind, *_ in con.execute(f"DESCRIBE SELECT * FROM {_relation(grain)}").fetchall()
            if family(str(kind)) in {"date", "time"}
        ],
    }
    if not as_of:
        out["warning"] = _snapshot_warning(con, grain, formula, out["date_columns"])
    return out


def _snapshot_warning(con: Any, grain: str, formula: str, dates: Sequence[str]) -> str:
    """The same things listed again on every date: a SUM would add a level to itself.

    Measured, not guessed from names: some other columns name a row together with the date,
    and most of those things are there on more than one date. The steward decides.
    """
    if not formula.upper().lstrip().startswith("SUM"):
        return ""
    from dms_executor.onto_plan import family

    table = _relation(grain)
    total = int(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    others = [
        str(c)
        for c, kind, *_ in con.execute(f"DESCRIBE SELECT * FROM {table}").fetchall()
        if not str(c).startswith("_") and family(str(kind)) in {"text", "number"}
    ]
    for day in dates:
        days = int(con.execute(f"SELECT COUNT(DISTINCT {_ident(day)}) FROM {table}").fetchone()[0])
        if not 1 < days < total / 2:
            continue
        # Columns whose values come back on every date, as an item or a place does.
        back = [
            c
            for c in others
            if con.execute(
                f"SELECT COUNT(*) > 0 AND MIN(n) = {days} FROM (SELECT COUNT(DISTINCT "
                f"{_ident(day)}) AS n FROM {table} GROUP BY {_ident(c)})"
            ).fetchone()[0]
        ]
        if not back:
            continue
        cols = ", ".join(_ident(c) for c in [*back, day])
        rows = int(
            con.execute(f"SELECT COUNT(*) FROM (SELECT DISTINCT {cols} FROM {table})").fetchone()[0]
        )
        if rows == total:
            return (
                f"The same {', '.join(back)} is listed on {days} different {day} values. If this "
                f"is a level, like stock, count it on the latest {day} only."
            )
    return ""


# ---------------------------------------------------------------- decide
def decide(
    warehouse: Path | str,
    tables: Sequence[str],
    space_id: str,
    item_id: str,
    decision: str,
    changes: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Check one decision. Returns ``(the item as it is, the payload to store or None)``.

    Nothing is written here: the route writes after the gate and the ledger. A confirm is
    checked on the data as it is now, not as it was when it was drafted.
    """
    row = next(
        (
            r
            for status in ("proposed", "approved", "revoked")
            for r in scoped_items(space_id, status)
            if r["id"] == item_id and r["kind"] in _ORDER
        ),
        None,
    )
    if row is None:
        raise ReviewRefused("item_not_found", "That item is not in this Space.")
    if decision == "refuse":
        return row, None
    kind = str(row["kind"])
    payload = _changed(kind, dict(row["payload"]), changes or {})
    con = _connect(warehouse)
    try:
        if kind == "measure":
            _recheck_measure(con, payload)
        others = [r for r in scoped_items(space_id, "approved") if r["id"] != item_id]
        named = item_title(kind, payload).casefold()
        if kind != "link" and any(
            r["kind"] == kind
            and item_title(kind, r["payload"]).casefold() == named
            and r["payload"].get("name") != payload.get("name")
            for r in others
        ):
            raise ReviewRefused("name_taken", f"There is already a confirmed {kind} of that name.")
        if payload.get("own"):
            return row, payload
        view = build_view(con, [*others, {**row, "status": "approved", "payload": payload}], tables)
    finally:
        con.close()
    why = next((x["why"] for x in view.set_aside if x["item_id"] == item_id), "")
    if why:
        raise ReviewRefused("does_not_fit", why)
    return row, payload


def _changed(kind: str, payload: dict[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {"title", "description"}
    if kind == "measure":
        allowed |= {"expression", "unit", "as_of", "synonyms"}
    extra = set(changes) - allowed
    if extra:
        raise ReviewRefused("change_not_allowed", f"{', '.join(sorted(extra))} cannot be changed.")
    for name, raw in changes.items():
        value = " ".join(str(raw or "").split())
        if len(value) > (TITLE_MAX if name == "title" else TEXT_MAX):
            raise ReviewRefused("too_long", f"The {name} is too long.")
        if name == "title" and not re.search(r"\w", value):
            raise ReviewRefused("title_required", "It needs a name.")
        payload[name] = (
            [x.strip() for x in value.split(",") if x.strip()] if name == "synonyms" else value
        )
    return payload


def _recheck_measure(con: Any, payload: dict[str, Any]) -> None:
    grain = str(payload.get("grain") or "")
    schema = _schema(con, [grain])
    if payload.get("as_of") and payload["as_of"] not in schema.get(grain, {}):
        raise ReviewRefused("does_not_fit", f"There is no {payload['as_of']} in that table.")
    reason, checked = _check_measure(
        con,
        schema,
        {grain: ["-"]},
        DraftMeasure(
            name=str(payload.get("name") or ""),
            table=grain,
            expression=str(payload.get("expression") or ""),
        ),
    )
    if reason:
        raise ReviewRefused(
            "does_not_fit", _FORMULA.get(reason, "That formula does not work here.")
        )
    payload["expression"] = checked["expression"]


_FORMULA = {
    "column_unknown": "The formula names a column that is not in this table.",
    "expression_not_an_aggregate": "The formula has to add up, count or average something.",
    "function_not_allowed": "The formula uses a function that is not allowed.",
    "expression_not_one_number": "The formula does not give one number.",
    "expression_unparsed": "The formula cannot be read.",
    "expression_failed": "The formula does not run on this table.",
    "name_invalid": "The name needs a letter first, and letters, digits or _ after it.",
}


# ---------------------------------------------------------------- propose
def propose(
    warehouse: Path | str,
    tables: Sequence[str],
    *,
    space_id: str,
    actor: str,
    tenant_id: str = "",
    client: Any = None,
) -> dict[str, Any]:
    """The model drafts and DMS measures. With no model, DMS still finds things and links.

    What the steward already confirmed or refused is not proposed again.
    """
    from dms_executor.onto_propose import draft_space_ontology

    usable = [t for t in tables if _readable(t)]
    out = draft_space_ontology(
        warehouse,
        usable,
        space_id=space_id,
        actor=actor,
        tenant_id=tenant_id,
        client=client,
        trigger="review",
    )
    if out.get("status") == "proposed":
        return {
            "status": "proposed",
            "found": _counts(out["items"]),
            "measures_by": "model",
            "dropped": out.get("dropped") or [],
        }
    con = _connect(warehouse)
    try:
        items = _measured(con, usable)
    finally:
        con.close()
    if not items:
        return {"status": "refused", "reason": str(out.get("reason") or ""), "found": {}}
    got = _store(items, space_id, actor, tenant_id)
    return {
        "status": "proposed",
        "found": _counts(got["items"]),
        "measures_by": "",
        "reason": str(out.get("reason") or ""),
    }


def _counts(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return {k: sum(1 for i in items if i["kind"] == k) for k in _ORDER}


def _store(
    items: Sequence[tuple[str, dict[str, Any]]], space_id: str, actor: str, tenant_id: str
) -> dict[str, Any]:
    from dms_core.control_plane.onto_data import store_proposal

    return store_proposal(
        {
            "status": "proposed",
            "source": SOURCE,
            "import_items": [{"kind": k, "payload": p} for k, p in items],
        },
        created_by=actor,
        space_id=space_id,
        tenant_id=tenant_id,
    )


def _measured(con: Any, tables: Sequence[str]) -> list[tuple[str, dict[str, Any]]]:
    """Objects by a unique key, links by containment. No measure: code never makes one up."""
    from dms_executor.link_inclusion import inclusion_candidates
    from dms_executor.semantic_draft import _pick_key

    schema = _schema(con, tables)
    objects: dict[str, list[str]] = {}
    items: list[tuple[str, dict[str, Any]]] = []
    for table, cols in schema.items():
        key = _pick_key(con, table, cols)
        reason, payload = _check_object(con, schema, DraftObject(table=table, key=key))
        if not reason:
            objects[table] = key
            items.append(("object", {**payload, "label": _thing(table)}))
    for hit in inclusion_candidates(con, list(schema)):
        if hit.get("tier") != "strong" or _maybe_chance(
            con, hit["child"], hit["column"], hit["parent"], hit["parent_column"]
        ):
            continue
        reason, payload = _check_link(
            con,
            schema,
            objects,
            DraftLink(
                from_table=hit["child"],
                from_column=hit["column"],
                to_table=hit["parent"],
                to_column=hit["parent_column"],
            ),
        )
        if not reason:
            items.append(("link", payload))
    return items


def propose_need(
    warehouse: Path | str,
    tables: Sequence[str],
    need: Mapping[str, Any],
    *,
    space_id: str,
    actor: str,
    tenant_id: str = "",
    client: Any = None,
) -> dict[str, Any]:
    """Look for the one thing a question lacked, and leave it for the steward."""
    kind = str(need.get("kind") or "")
    if kind == "object":
        return propose(
            warehouse, tables, space_id=space_id, actor=actor, tenant_id=tenant_id, client=client
        )
    con = _connect(warehouse)
    try:
        schema = _schema(con, [t for t in tables if _readable(t)])
        named = _object_tables(space_id)
        if kind == "link":
            items = _need_links(con, schema, named, need)
            reason = "no_column_fits"
        elif kind == "measure":
            items, reason = _need_measure(con, schema, named, str(need.get("words") or ""), client)
        else:
            raise ReviewRefused("cannot_propose", "There is nothing to propose for that.")
    finally:
        con.close()
    if not items:
        return {"status": "refused", "reason": reason, "found": {}}
    got = _store(items, space_id, actor, tenant_id)
    return {
        "status": "proposed",
        "found": _counts(got["items"]),
        "item_ids": [i["id"] for i in got["items"]],
    }


def _object_tables(space_id: str) -> dict[str, tuple[str, list[str]]]:
    """Shown name -> (table, key), over confirmed and waiting objects."""
    out: dict[str, tuple[str, list[str]]] = {}
    for status in ("proposed", "approved"):
        for row in scoped_items(space_id, status):
            p = row["payload"]
            if row["kind"] == "object" and p.get("relation"):
                name = item_title("object", p).casefold()
                out[name] = (str(p["relation"]), [str(k) for k in p["key"]])
    return out


def _need_links(
    con: Any,
    schema: Mapping[str, Mapping[str, str]],
    named: Mapping[str, tuple[str, list[str]]],
    need: Mapping[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    ends = [named.get(str(need.get(k) or "").casefold()) for k in ("from", "to")]
    if not all(ends):
        raise ReviewRefused("ends_unknown", "Say which two things to link.")
    objects = {table: key for table, key in named.values()}
    found: list[tuple[str, dict[str, Any]]] = []
    # Either end may hold the pointer; the data says which.
    for (child, _ck), (parent, pk) in ((ends[0], ends[1]), (ends[1], ends[0])):  # type: ignore[misc]
        if len(pk) != 1 or child not in schema or parent not in schema:
            continue
        for column in schema[child]:
            if objects.get(child) == [column]:
                continue  # a row's own number is not a pointer
            reason, payload = _check_link(
                con,
                schema,
                objects,
                DraftLink(from_table=child, from_column=column, to_table=parent, to_column=pk[0]),
            )
            if not reason and payload["evidence"]["child_distinct"] > 1:
                found.append(("link", payload))
    found.sort(key=lambda x: -x[1]["evidence"]["coverage"])
    return found[:NEED_LINKS]


_NEED_PROMPT = (
    "\nA person asked for one figure this company has not defined yet. need holds their words. "
    "Draft only measures that mean exactly that, from the tables given. Leave measures empty "
    "when the data does not hold it (profit needs a cost). Return empty objects and links."
)


def _need_measure(
    con: Any,
    schema: Mapping[str, Mapping[str, str]],
    named: Mapping[str, tuple[str, list[str]]],
    words: str,
    client: Any,
) -> tuple[list[tuple[str, dict[str, Any]]], str]:
    from dms_executor.onto_propose import SYSTEM_PROMPT, OntologyDraft, _context

    objects = {table: key for table, key in named.values()}
    context = {**_context(con, {t: c for t, c in schema.items() if t in objects}), "need": words}
    try:
        from ao_vendor.llm.messages import HumanMessage, SystemMessage
        from ao_vendor.llm.ov_client import get_llm_client

        draft = (client or get_llm_client()).complete_structured(
            [
                SystemMessage(SYSTEM_PROMPT + _NEED_PROMPT),
                HumanMessage(json.dumps(context, sort_keys=True, default=str)),
            ],
            OntologyDraft,
        )
    except Exception:  # noqa: BLE001 - the page offers the steward the form instead
        return [], "model_unavailable"
    items = []
    for measure in draft.measures[:NEED_LINKS]:
        reason, payload = _check_measure(con, schema, objects, measure)
        if not reason:
            items.append(("measure", {**payload, "title": words[:TITLE_MAX]}))
    return items, "data_does_not_hold_it"


def write_measure(
    warehouse: Path | str,
    tables: Sequence[str],
    body: Mapping[str, Any],
    *,
    space_id: str,
    actor: str,
    tenant_id: str = "",
) -> dict[str, Any]:
    """The steward's own formula, checked and left waiting like any other proposal."""
    named = _object_tables(space_id)
    counted_on = named.get(str(body.get("counted_on") or "").casefold())
    if counted_on is None or counted_on[0] not in tables:
        raise ReviewRefused("counted_on_unknown", "Say what it is counted on.")
    title = " ".join(str(body.get("title") or "").split())
    name = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_") or "measure"
    if not name[0].isalpha():
        name = f"m_{name}"
    taken = {
        str(r["payload"].get("name"))
        for status in ("approved", "proposed", "revoked")
        for r in scoped_items(space_id, status)
        if r["kind"] == "measure"
    }
    # A refused formula of the same name stays refused; this is a new one.
    name = next(
        n for n in [name[:60], *(f"{name[:60]}_{i}" for i in range(2, 1000))] if n not in taken
    )
    payload = _changed(
        "measure",
        {"name": name, "grain": counted_on[0], "expression": "", "additive": False},
        {k: body.get(k) or "" for k in ("title", "description", "expression", "unit", "as_of")},
    )
    con = _connect(warehouse)
    try:
        _recheck_measure(con, payload)
    finally:
        con.close()
    got = _store([("measure", payload)], space_id, actor, tenant_id)
    return {
        "status": "proposed",
        "found": _counts(got["items"]),
        "item_ids": [i["id"] for i in got["items"]],
    }
