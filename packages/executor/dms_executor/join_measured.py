"""Rows decide a join on a connected database (``DMS_JOIN_MEASURED``, off unless ``1``).

Two faults on the connected-database path, both refusing correct SQL:

- The fan-out check asked the Space's own lake file whether a key is unique. A
  connected table is not in that file, so every key without a declared primary
  key read as not unique. ``source_unique`` asks the source that holds the table.
- Rule 16 (``unverified_join_reason``) refuses a statement by its shape: a fan or
  chasm trap, repeated parent rows, a subquery it does not walk. The upload path
  accepts such a statement when every join is on a key it knows and the rows do
  not repeat what is added up. ``shape_refusal`` runs those same two checks here.

A third, for data scattered over several systems (LINK-MEASURED-01): a CRM keeps the ERP's
customer code under another name, so no name match and no foreign key links them.
``measured_links`` reads the join the statement wrote. One side has to name one row, and the
codes of the other side have to be found there. What was checked is said beside the answer.

Nothing here accepts a join without a key: each one must be on a link whose
parent side was measured unique in the source. A statement either check cannot
finish keeps rule 16's refusal.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.join_grain import Compared, Fanout, Grain
from dms_executor.ontology import Ontology

FLAG = "DMS_JOIN_MEASURED"

#: Rule 16 refusals about the statement's shape. An undeclared link is not one.
_SHAPES = (
    "fan_trap",
    "chasm_trap",
    "parent_rows_repeat",
    "subquery_shape",
    "join_kind",
    "derived_table_over_join",
    # A comparison beside the key ("paid more than its invoice") only drops rows. The key
    # itself is still checked, so a comparison in place of a key stays refused.
    "non_link_predicate",
    "set_operation",
)

log = logging.getLogger(__name__)

Unique = Callable[[Mapping[str, Any], frozenset[str]], bool]
#: Rows a statement returns, and how many of them differ. None when it cannot run.
Counts = Callable[[exp.Expression], "tuple[int, int] | None"]


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(FLAG) == "1"


def is_shape(why: str) -> bool:
    return str(why).partition(":")[2].strip().startswith(_SHAPES)


def source_unique(catalog: Mapping[str, Any]) -> Unique:
    """Whether a table's columns name one row, measured where the table lives."""
    from dms_executor.inplace_query import _verify_parent_key_unique

    def unique(info: Mapping[str, Any], keys: frozenset[str]) -> bool:
        names = {str(c["name"]).lower(): str(c["name"]) for c in info.get("columns") or []}
        plain = sorted(k for k in keys if not isinstance(k, Compared))
        if not keys or not set(plain) <= set(names):
            return False
        # A converted key is measured in the source, written in the source's own SQL.
        dialect = str(info.get("dialect") or SERVING_DIALECT)
        written = [k.render(dialect, names) for k in keys if isinstance(k, Compared)]
        if any(w is None for w in written):
            return False
        if not written:
            return _verify_parent_key_unique(catalog, info, [names[k] for k in plain])
        return _verify_parent_key_unique(
            catalog, info, [names[k] for k in plain], exprs=sorted(str(w) for w in written)
        )

    return unique


def shape_refusal(
    sql: str,
    why: str,
    onto: Ontology,
    catalog: Mapping[str, Any],
    *,
    unique: Unique,
    counts: Counts,
) -> str | None:
    """``why`` again, or None when keys and rows show the statement is safe."""
    if not is_shape(why):
        return why
    try:
        return None if _safe(sql, onto, catalog, unique, counts) else why
    except Exception as exc:  # noqa: BLE001 - what cannot be checked stays refused
        log.info("join_measured could not finish: %s", type(exc).__name__)
        return why


@dataclass(frozen=True)
class MeasuredLink:
    """A join between two tables that nobody declared, and what checking it found."""

    child: str
    column: str
    parent: str
    key: str
    found: int
    checked: int

    def line(self) -> str:
        """Said to the reader, so without the schema or the upload's id in the name."""
        child, parent = _shown(self.child), _shown(self.parent)
        return (
            f"Matched {child} ({_shown(self.column)}) with {parent} ({_shown(self.key)}): "
            f"{self.found} of {self.checked} values checked were found."
        )


def _shown(name: str) -> str:
    return re.sub(r"_[0-9a-f]{8}$", "", name.rsplit(".", 1)[-1]).replace("_", " ")


#: Different codes read from the side that points, and the share that has to be found.
_LINK_SAMPLE = 400
_LINK_FOUND = 0.95
#: Fewer different codes than this overlap by chance, so a short list (six branches) has to
#: be found whole and be names or codes of three letters or more, not A, B and C.
_LINK_LEAST = 20
_LINK_FEW = 3


def measured_links(
    sql: str,
    onto: Ontology,
    catalog: Mapping[str, Any],
    *,
    columns_of: Mapping[str, set[str]],
    unique: Unique,
    run: Callable[[str], Sequence[Sequence[Any]]],
) -> list[MeasuredLink]:
    """The joins of ``sql`` that no link names, where rows show they are links.

    A number is found in any table numbered from 1, so two number columns are a link only
    when one name holds the other. A join that is not shown stays refused by rule 16.
    """
    known = {
        frozenset({li.from_object.lower(), li.to_object.lower()}) for li in onto.links.values()
    }
    out: list[MeasuredLink] = []
    try:
        edges = _matched(sqlglot.parse_one(sql, read=SERVING_DIALECT), columns_of)
    except Exception as exc:  # noqa: BLE001 - what cannot be read stays refused
        log.info("measured_links could not read the join: %s", type(exc).__name__)
        return []
    for pair, rows in edges.items():
        if pair in known or len(rows) != 1:
            continue
        a, ca, b, cb = rows[0]
        for child, column, parent, key in ((a, ca, b, cb), (b, cb, a, ca)):
            try:
                link = _measure_link(child, column, parent, key, catalog, unique, run)
            except Exception as exc:  # noqa: BLE001 - a link that cannot be measured is none
                log.info("measured_links could not measure: %s", type(exc).__name__)
                link = None
            if link is not None:
                out.append(link)
                break
    return out


#: (table, column) of two stored columns the statement holds equal.
_Pair = tuple[str, str, str, str]


def _matched(
    tree: exp.Expression, columns_of: Mapping[str, set[str]]
) -> dict[frozenset[str], list[_Pair]]:
    """Stored columns a statement matches: joined, by IN, or from an inner query to its outer.

    A column of a named step or a derived table is followed to the stored column it passes on.
    """
    out: dict[frozenset[str], list[_Pair]] = {}
    for scope in traverse_scope(tree):
        for node in scope.find_all(exp.EQ, exp.In):
            left: Any = node.this
            right: Any = node.expression if isinstance(node, exp.EQ) else None
            inner = scope
            if isinstance(node, exp.In):
                query = node.args.get("query")
                query = query.unnest() if isinstance(query, exp.Expression) else None
                if not isinstance(query, exp.Select) or len(query.expressions) != 1:
                    continue
                right = query.expressions[0].unalias()
                found = [s for s in scope.subquery_scopes if s.expression is query]
                if not found:
                    continue
                inner = found[0]
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            a, b = _stored(left, scope, columns_of), _stored(right, inner, columns_of)
            if a is None or b is None or a[0] == b[0]:
                continue
            a, b = sorted((a, b))
            pairs = out.setdefault(frozenset({a[0], b[0]}), [])
            if (*a, *b) not in pairs:
                pairs.append((*a, *b))
    return out


def _stored(
    col: exp.Column, scope: Scope | None, columns_of: Mapping[str, set[str]], deep: int = 0
) -> tuple[str, str] | None:
    """The table and column a reference reads, or None when it is computed or unclear."""
    name = col.name.lower()
    while scope is not None and deep < 12:
        named = {str(k).lower(): v for k, v in scope.sources.items()}
        if col.table:
            hits = [named[col.table.lower()]] if col.table.lower() in named else []
        else:
            hits = [v for v in named.values() if name in _outputs(v, columns_of)]
        if len(hits) > 1:
            return None
        if hits:
            source = hits[0]
            if isinstance(source, exp.Table):
                return _label(source), name
            passed = [
                p.unalias()
                for p in getattr(source.expression, "expressions", [])
                if p.alias_or_name.lower() == name
            ]
            if len(passed) != 1 or not isinstance(passed[0], exp.Column):
                return None
            return _stored(passed[0], source, columns_of, deep + 1)
        scope, deep = scope.parent, deep + 1
    return None


def _label(table: exp.Table) -> str:
    return ".".join(p for p in (table.db, table.name) if p).lower()


def _outputs(source: exp.Table | Scope, columns_of: Mapping[str, set[str]]) -> set[str]:
    if isinstance(source, exp.Table):
        return columns_of.get(_label(source), set())
    return {p.alias_or_name.lower() for p in getattr(source.expression, "expressions", [])}


def _measure_link(
    child: str,
    column: str,
    parent: str,
    key: str,
    catalog: Mapping[str, Any],
    unique: Unique,
    run: Callable[[str], Sequence[Sequence[Any]]],
) -> MeasuredLink | None:
    infos = [_info(catalog, name) for name in (child, parent)]
    if any(i is None or i.get("kind") == "people_map" for i in infos):
        return None
    child_info, parent_info = infos
    assert child_info is not None and parent_info is not None
    if not unique(parent_info, frozenset({key.lower()})):
        return None
    child_ref, parent_ref = (_ref(str(i["name"])) for i in (child_info, parent_info))
    col, pk = exp.column(column, quoted=True), exp.column(key, quoted=True)
    codes = [
        r[0]
        for r in run(
            exp.select(col)
            .distinct()
            .from_(child_ref)
            .where(exp.Not(this=exp.Is(this=col.copy(), expression=exp.null())))
            .limit(_LINK_SAMPLE)
            .sql(dialect=SERVING_DIALECT)
        )
        if r[0] not in (None, "")
    ]
    few = len(codes) < _LINK_LEAST
    if few and (len(codes) < _LINK_FEW or not all(_is_word(c) for c in codes)):
        return None
    if all(str(c).strip().lstrip("-").isdigit() for c in codes):
        short, long = sorted((column.lower(), key.lower()), key=len)
        if len(short) < 4 or short not in long:
            return None
    hits = run(
        exp.select(exp.Count(this=exp.Distinct(expressions=[pk])))
        .from_(parent_ref)
        .where(exp.In(this=pk.copy(), expressions=[exp.convert(c) for c in codes]))
        .sql(dialect=SERVING_DIALECT)
    )
    found = int(hits[0][0] or 0) if hits else 0
    if found < (1.0 if few else _LINK_FOUND) * len(codes):
        return None
    return MeasuredLink(
        str(child_info["name"]), column, str(parent_info["name"]), key, found, len(codes)
    )


def _is_word(code: Any) -> bool:
    return isinstance(code, str) and len(code.strip()) >= 3 and any(c.isalpha() for c in code)


def _info(catalog: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    hit = catalog["tables"].get(name.casefold())
    if hit is not None:
        return hit  # type: ignore[no-any-return]
    bare = [i for i in catalog["tables"].values() if str(i["bare_name"]).lower() == name.lower()]
    return bare[0] if len(bare) == 1 else None


def _ref(name: str) -> exp.Table:
    parts = [exp.to_identifier(p, quoted=True) for p in name.split(".")]
    return exp.Table(this=parts[-1], db=parts[-2] if len(parts) > 1 else None)


def _safe(
    sql: str, onto: Ontology, catalog: Mapping[str, Any], unique: Unique, counts: Counts
) -> bool:
    from dms_executor.plain_path import _evaluate_join_and_union
    from dms_executor.total_guard import one_row_select

    tree = sqlglot.parse_one(sql, read=SERVING_DIALECT)
    if _unreadable(tree):
        return False
    refused, _bases = _evaluate_join_and_union(
        sql, space_id=str(catalog["space_id"]), mapped=_mapped(onto, catalog)
    )
    if refused:
        return False

    tables = catalog["tables"]

    def table(
        node: exp.Table,
    ) -> tuple[str, list[str], Callable[[frozenset[str]], bool], dict[str, str]]:
        full = ".".join(p for p in (node.db, node.name) if p).lower()
        info = tables.get(full)
        if info is None:
            named = [t for t in tables.values() if str(t["bare_name"]).lower() == full]
            if len(named) != 1:
                raise LookupError(full)
            info = named[0]
        listed = info.get("columns") or []
        columns = [str(c["name"]).lower() for c in listed]
        types = {str(c["name"]).lower(): str(c["type"]) for c in listed if c.get("type")}
        return str(info["name"]).lower(), columns, lambda keys: unique(info, keys), types

    try:
        rel = Grain(tree, table, lambda s: one_row_select(s) is True).query(tree)
    except Fanout:
        return False
    if rel.single or _grouped(tree):
        return True
    # A list of rows. Columns of two sides that both repeat are pairs nobody asked
    # for; one repeated side is a list only while no row comes back twice.
    shown = frozenset(r for value in rel.cols.values() for term in value for r in term)
    if not rel.repeated:
        return True
    if len(shown) > 1 and shown <= rel.repeated:
        return False
    found = counts(tree)
    return found is not None and found[0] == found[1]


def _unreadable(tree: exp.Expression) -> bool:
    """Shapes where a repeated row changes the answer without a total to show it."""
    if tree.find(exp.Window, exp.Offset, exp.Anonymous, exp.AnonymousAggFunc) is not None:
        return True
    # SUM(DISTINCT x) drops equal amounts of different rows.
    return any(
        isinstance(agg.this, exp.Distinct) and not isinstance(agg, exp.Count)
        for agg in tree.find_all(exp.AggFunc)
    )


def _grouped(tree: exp.Expression) -> bool:
    while isinstance(tree, (exp.Paren, exp.Subquery)):
        tree = tree.this
    return isinstance(tree, exp.Select) and bool(
        tree.args.get("group") or tree.args.get("distinct")
    )


def _mapped(onto: Ontology, catalog: Mapping[str, Any]) -> dict[str, Any]:
    """The upload path's schema map, holding only links measured many-to-one."""
    single: list[dict[str, str]] = []
    several: list[dict[str, Any]] = []
    for name, link in onto.links.items():
        if link.cardinality != "many_to_one":
            continue
        basis = f"source_key({name})"
        if len(link.from_columns) == 1:
            single.append(
                {
                    "child": link.from_object,
                    "column": link.from_columns[0],
                    "parent": link.to_object,
                    "ref_column": link.to_columns[0],
                    "basis": basis,
                }
            )
        else:
            several.append(
                {
                    "child": link.from_object,
                    "columns": list(link.from_columns),
                    "parent": link.to_object,
                    "ref_columns": list(link.to_columns),
                    "partial": list(link.to_columns),
                    "basis": basis,
                }
            )
    return {
        "dialect": SERVING_DIALECT,
        "tables": {k: v for k, v in catalog["tables"].items() if v.get("kind") != "people_map"},
        "plausible_links": single,
        "composite_links": several,
        "path": None,
    }
