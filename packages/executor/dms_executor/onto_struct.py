"""DMS_ONTO_STRUCT: the approved Space ontology as a compact structured block.

Default off. Off, nothing here runs and the plain path prompt is unchanged.
On, ``render_onto_struct`` turns approved ontology items into sections the
model reads as context (it is context, not a rule that answers):

- ``measures``: expression, grain, default aggregation, synonyms.
- ``dimensions``: column, synonyms, value domain (top values, capped).
- ``links``: verified join links with cardinality.
- ``double_count``: which measures must not be summed across which joins.

A size cap applies (``DMS_ONTO_STRUCT_BUDGET`` characters). What it cuts is
named in a ``cut:`` line, never dropped silently (SILENT-CAPS).

PII columns (a ``pii`` item, or a column the PII classifier flags) never show
sample values.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

FLAG = "DMS_ONTO_STRUCT"
BUDGET_ENV = "DMS_ONTO_STRUCT_BUDGET"
DEFAULT_BUDGET = 6000
VALUE_CAP = 8
VALUE_WIDTH = 40
NAMED_CUT_LIMIT = 12
#: Item kinds the structured block replaces in the free-text ontology lines.
STRUCT_KINDS = frozenset({"object", "link", "measure", "grain", "pii"})

# values(table, column) -> top distinct values, already masked by the caller.
Values = Callable[[str, str], Sequence[str]]
# is_personal(table, column, sample_values) -> True when values must be hidden.
IsPersonal = Callable[[str, str, Sequence[str]], bool]


def enabled(env: Mapping[str, str] | None = None) -> bool:
    bag = os.environ if env is None else env
    return str(bag.get(FLAG, "")).strip() == "1"


def budget() -> int:
    raw = os.environ.get(BUDGET_ENV, "").strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BUDGET
    return value if value > 0 else DEFAULT_BUDGET


def _payload(item: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = item.get("payload")
    return raw if isinstance(raw, Mapping) else {}


def _s(value: Any) -> str:
    return " ".join(str(value or "").split())


def _bare(name: str) -> str:
    return _s(name).split(".")[-1].casefold()


def _strs(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [_s(v) for v in value if _s(v)]


def _tied(names: set[str], *labels: str) -> bool:
    if not names:
        return True
    return any(_bare(lab) in names or lab.casefold() in names for lab in labels if lab)


def _aggregation(payload: Mapping[str, Any]) -> str:
    explicit = _s(
        payload.get("aggregation") or payload.get("agg") or payload.get("default_aggregation")
    )
    if explicit:
        return explicit
    additive = payload.get("additive")
    if additive is True:
        return "SUM"
    if additive is False:
        return "none (not additive; never SUM)"
    return "unstated"


def _measure_line(payload: Mapping[str, Any]) -> str:
    name = _s(payload.get("name"))
    expr = _s(payload.get("expression") or payload.get("expr"))
    grain = _s(payload.get("grain") or payload.get("table"))
    parts = [f"- {name}: expression={expr or 'unstated'}; grain={grain or 'unstated'}; "
             f"default_aggregation={_aggregation(payload)}"]
    syn = _strs(payload.get("synonyms"))
    if syn:
        parts.append(f"; synonyms={', '.join(syn[:6])}")
    return "".join(parts)


def _link_line(payload: Mapping[str, Any]) -> str:
    left = _s(payload.get("from_object")) + "." + ",".join(_strs(payload.get("from_columns")))
    right = _s(payload.get("to_object")) + "." + ",".join(_strs(payload.get("to_columns")))
    if payload.get("one_to_one"):
        card = "one-to-one"
    else:
        card = _s(payload.get("cardinality")) or "many-to-one"
    fan = payload.get("max_fanout")
    if fan is None:
        fan = payload.get("fanout")
    ok = isinstance(fan, (int, float)) and not isinstance(fan, bool)
    extra = f"; max_fanout={fan}" if ok else ""
    return f"- {left} -> {right}; cardinality={card}{extra}"


def _is_unverified(payload: Mapping[str, Any]) -> bool:
    return _s(payload.get("status")) == "unverified"


def _double_count(
    measures: Sequence[Mapping[str, Any]], links: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Measures at a parent grain repeat once per child row after a join.

    A link ``child -> parent`` that is not one-to-one fans the parent's rows
    out. A measure whose grain is the parent must not be summed across it.
    """
    lines: list[str] = []
    for m in measures:
        name = _s(m.get("name"))
        grain = _bare(_s(m.get("grain") or m.get("table")))
        if not name:
            continue
        if m.get("additive") is False:
            lines.append(f"- {name}: not additive; never SUM it across any join or group.")
            continue
        if not grain:
            continue
        fans: list[str] = []
        for link in links:
            if link.get("one_to_one"):
                continue
            parent = _bare(_s(link.get("to_object")))
            child = _s(link.get("from_object"))
            if parent == grain and child and child not in fans:
                fans.append(child)
        if fans:
            lines.append(
                f"- {name} (grain {grain}): do not SUM across a join to "
                f"{', '.join(fans)}; each {grain} row repeats once per child row. "
                f"Aggregate {name} before the join, or on {grain} alone."
            )
    return lines


def _dimension_lines(
    objects: Sequence[Mapping[str, Any]],
    pii: set[tuple[str, str]],
    values: Values | None,
    is_personal: IsPersonal | None,
) -> list[str]:
    lines: list[str] = []
    for obj in objects:
        relation = _s(obj.get("relation") or obj.get("name"))
        attrs = obj.get("attributes")
        if not isinstance(attrs, list):
            continue
        for attr in attrs:
            if not isinstance(attr, Mapping):
                continue
            col = _s(attr.get("source_column") or attr.get("column") or attr.get("name"))
            if not col:
                continue
            label = _s(attr.get("display_name"))
            syn = _strs(attr.get("synonyms"))
            head = f"- {relation}.{col}"
            if label and label.casefold() != col.casefold():
                syn = [label, *[s for s in syn if s.casefold() != label.casefold()]]
            tail = f"; synonyms={', '.join(syn[:6])}" if syn else ""
            key = (_bare(relation), col.casefold())
            if key in pii or ("", col.casefold()) in pii:
                tail += "; values=withheld (personal data)"
            elif values is not None:
                got = [str(v)[:VALUE_WIDTH] for v in values(relation, col)][:VALUE_CAP]
                if got and is_personal is not None and is_personal(relation, col, got):
                    tail += "; values=withheld (personal data)"
                elif got:
                    tail += f"; values={' | '.join(got)}"
            lines.append(head + tail)
    return lines


def _pii_keys(items: Sequence[Mapping[str, Any]]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for item in items:
        if item.get("kind") != "pii":
            continue
        p = _payload(item)
        rel = _bare(_s(p.get("relation") or p.get("table")))
        col = _s(p.get("column")).casefold()
        name = _s(p.get("name"))
        if not col and "." in name:
            left, right = name.split(".", 1)
            rel, col = _bare(left), right.strip().casefold()
        if col:
            keys.add((rel, col))
    return keys


def render_onto_struct(
    items: Sequence[Mapping[str, Any]],
    tables: Sequence[str],
    *,
    values: Values | None = None,
    is_personal: IsPersonal | None = None,
    cap: int | None = None,
) -> str:
    """Structured ontology block, at most ``cap`` characters plus one ``cut:`` line."""
    limit = cap if cap is not None else budget()
    names = {_bare(t) for t in tables if t}
    rows = [i for i in items if isinstance(i, Mapping)]
    objects: list[Mapping[str, Any]] = []
    obj_relation: dict[str, str] = {}
    for item in rows:
        if item.get("kind") == "object":
            p = _payload(item)
            objects.append(p)
            obj_relation[_s(p.get("name")).casefold()] = _s(p.get("relation"))
    objects = [o for o in objects if _tied(names, _s(o.get("relation")), _s(o.get("name")))]

    def relation_of(label: str) -> str:
        return obj_relation.get(label.casefold(), label)

    measures = [
        _payload(i)
        for i in rows
        if i.get("kind") == "measure"
        and _s(_payload(i).get("name"))
        and _tied(names, _s(_payload(i).get("table")), _s(_payload(i).get("grain")))
    ]
    links = [
        _payload(i)
        for i in rows
        if i.get("kind") == "link"
        and not _is_unverified(_payload(i))
        and _tied(names, relation_of(_s(_payload(i).get("from_object"))))
        and _tied(names, relation_of(_s(_payload(i).get("to_object"))))
    ]
    pii = _pii_keys(rows)
    sections: list[tuple[str, list[str]]] = [
        ("double_count", _double_count(measures, links)),
        ("measures", [_measure_line(m) for m in measures]),
        ("links", [_link_line(link) for link in links]),
        ("dimensions", _dimension_lines(objects, pii, values, is_personal)),
    ]
    out: list[str] = []
    used = 0
    cut: dict[str, list[str]] = {}
    for title, lines in sections:
        if not lines:
            continue
        head = f"{title}:"
        kept: list[str] = []
        for line in lines:
            cost = len(line) + 1 + (0 if kept else len(head) + 1)
            if used + cost > limit:
                cut.setdefault(title, []).append(line[2:].split(":")[0].split(";")[0].strip())
                continue
            if not kept:
                out.append(head)
            kept.append(line)
            out.append(line)
            used += cost
    if cut:
        parts = []
        for title, labels in cut.items():
            shown = ", ".join(labels[:NAMED_CUT_LIMIT])
            more = len(labels) - NAMED_CUT_LIMIT
            parts.append(
                f"{len(labels)} {title} ({shown}" + (f", +{more} more" if more > 0 else "") + ")"
            )
        out.append(f"cut (size cap {limit} chars): " + "; ".join(parts))
    return "\n".join(out)
