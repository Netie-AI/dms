"""ID-LABEL-01 (F-TBD-100, #178): a grouped answer names the label it left out.

A2's arm (c), rt08: "for each warehouse" served ``warehouse_id`` only (1 -> 8,
2 -> 4). The counts were right; nobody could read them. When the served SQL
groups by an id whose object DECLARES a label column (``ObjectType.label``, set
by a steward-approved object item, never inferred), and the answer does not
return that label, the answer gains a note naming it and a suggestion to ask
again with names.

The figure stands. Nothing is rewritten, re-run or refused here: the model's
SQL is the answer, and a right count missing its label is still right. A Space
with no declared label, an abstain, or SQL this module cannot read is returned
unchanged.

An id is the label's when the grouped column is the labelled object's own
single-column key, or the single from-column of a declared link whose target is
the labelled object (``sales.warehouse_id`` -> ``warehouses``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.ontology import Ontology

NOTE_PREFIX = "id_label_missing"


@dataclass(frozen=True)
class LabelGap:
    """The grouped id, the object it identifies, and that object's declared label."""

    key: str
    relation: str
    label: str


def _fold(name: str) -> str:
    return name.strip().strip('"').casefold()


def _table_name(table: exp.Table) -> str:
    parts = [p for p in (table.catalog, table.db, table.name) if p]
    return ".".join(parts)


def _same_relation(a: str, b: str) -> bool:
    fa, fb = _fold(a), _fold(b)
    return fa == fb or fa.rsplit(".", 1)[-1] == fb or fb.rsplit(".", 1)[-1] == fa


def _outer_select(sql: str, dialect: str) -> exp.Select | None:
    try:
        tree = sqlglot.parse_one(sql, read=dialect or None)
    except Exception:  # noqa: BLE001 - unreadable SQL is not this check's to judge
        return None
    if isinstance(tree, exp.Select):
        return tree
    found = tree.find(exp.Select) if tree is not None else None
    return found if isinstance(found, exp.Select) else None


def _from_tables(select: exp.Select) -> dict[str, str]:
    """Alias (or bare name) -> table, for the outer FROM and JOINs only."""
    out: dict[str, str] = {}
    sources: list[Any] = []
    if select.args.get("from"):
        sources.append(select.args["from"].this)
    sources.extend(j.this for j in select.args.get("joins") or [])
    for src in sources:
        if isinstance(src, exp.Table):
            name = _table_name(src)
            out[_fold(src.alias_or_name)] = name
            out[_fold(name)] = name
    return out


def _grouped_columns(select: exp.Select) -> list[exp.Column]:
    group = select.args.get("group")
    if group is None:
        return []
    projections = select.expressions
    by_alias = {
        _fold(p.alias): p.this for p in projections if isinstance(p, exp.Alias) and p.alias
    }
    out: list[exp.Column] = []
    for item in group.expressions:
        target: Any = item
        if isinstance(item, exp.Literal) and item.is_int:
            idx = int(item.this) - 1
            target = projections[idx] if 0 <= idx < len(projections) else None
            if isinstance(target, exp.Alias):
                target = target.this
        elif isinstance(item, exp.Column) and not item.table and _fold(item.name) in by_alias:
            target = by_alias[_fold(item.name)]
        if isinstance(target, exp.Column):
            out.append(target)
    return out


def _projects(select: exp.Select, label: str) -> bool:
    """The outer SELECT already returns a column named ``label``, under any alias."""
    for proj in select.expressions:
        for col in proj.find_all(exp.Column):
            if _fold(col.name) == _fold(label):
                return True
    return False


def label_gaps(
    sql: str,
    onto: Ontology | None,
    *,
    returned: list[str] | None = None,
    dialect: str = SERVING_DIALECT,
) -> list[LabelGap]:
    """Declared labels the served SQL grouped by an id for and did not return."""
    if onto is None or not sql or not any(o.label for o in onto.objects.values()):
        return []
    select = _outer_select(sql, dialect)
    if select is None:
        return []
    tables = _from_tables(select)
    if not tables:
        return []
    shown = {_fold(c) for c in returned or []}
    gaps: list[LabelGap] = []
    for col in _grouped_columns(select):
        key = _fold(col.name)
        if col.table:
            where = [tables[_fold(col.table)]] if _fold(col.table) in tables else []
        else:
            where = sorted(set(tables.values()))
        for gap in _gaps_for(onto, key, where):
            if gap in gaps or _fold(gap.label) in shown or _projects(select, gap.label):
                continue
            gaps.append(gap)
    return gaps


def _gaps_for(onto: Ontology, key: str, relations: list[str]) -> list[LabelGap]:
    out: list[LabelGap] = []
    for relation in relations:
        for obj in onto.objects.values():
            own = (
                obj.label
                and _same_relation(obj.relation, relation)
                and [_fold(k) for k in obj.key] == [key]
            )
            if own:
                out.append(LabelGap(key, obj.relation, obj.label))
        for link in onto.links.values():
            src = onto.objects.get(link.from_object)
            dst = onto.objects.get(link.to_object)
            if src is None or dst is None or not dst.label:
                continue
            if not _same_relation(src.relation, relation):
                continue
            if [_fold(c) for c in link.from_columns] != [key]:
                continue
            if [_fold(c) for c in link.to_columns] != [_fold(k) for k in dst.key]:
                continue
            out.append(LabelGap(key, dst.relation, dst.label))
    return out


def _returned_columns(env: dict[str, Any]) -> list[str]:
    rows = env.get("rows")
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        return [str(k) for k in rows[0]]
    cols = env.get("columns")
    return [str(c) for c in cols] if isinstance(cols, list) else []


def attach_label_note(
    env: dict[str, Any] | None,
    *,
    question: str,
    onto: Ontology | None,
    dialect: str = SERVING_DIALECT,
) -> dict[str, Any] | None:
    """A served answer that left a declared label out says so, and offers it.

    Abstains, empty answers and Spaces with no declared label are returned as
    they came. The text gains one sentence; the figure and rows are untouched.
    """
    if not isinstance(env, dict) or env.get("abstained") is True or onto is None:
        return env
    rows = env.get("rows")
    sql = env.get("sql_used")
    if not isinstance(rows, list) or not rows or not isinstance(sql, str) or not sql.strip():
        return env
    gaps = label_gaps(sql, onto, returned=_returned_columns(env), dialect=dialect)
    if not gaps:
        return env
    from dms_executor.envelope import assert_envelope_valid

    out = dict(env)
    parts = [
        f"{g.key} is shown without its label {g.relation}.{g.label}" for g in gaps
    ]
    sentence = (
        "These rows are listed by id only: "
        + "; ".join(parts)
        + ". Ask again with names to see them."
    )
    text = str(env.get("text") or "").rstrip()
    out["text"] = f"{text}\n\n{sentence}" if text else sentence
    out["assumptions"] = [
        *(env.get("assumptions") or []),
        *(f"{NOTE_PREFIX}: {g.key} -> {g.relation}.{g.label}" for g in gaps),
    ]
    asked = question.strip().rstrip("?.!").strip()
    offer = f"{asked}, with the {gaps[0].label} of each {gaps[0].key}"
    suggestions = [s for s in (env.get("suggestions") or []) if isinstance(s, str)]
    out["suggestions"] = [offer, *[s for s in suggestions if s != offer]]
    try:
        assert_envelope_valid(out)
    except AssertionError:
        return env
    return out


__all__ = ["LabelGap", "NOTE_PREFIX", "attach_label_note", "label_gaps"]
