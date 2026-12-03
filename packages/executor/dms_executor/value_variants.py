"""VALUE-VARIANT-GROUP-01 (F-TBD-117, dms#894, P0 class): spellings that split a group.

``GROUP BY status`` on a column that stores ``delivered``, ``DELIVERED`` and ``delivered ``
shows one status under three labels, each with part of its count (redteam D-053, D-054,
D-065). ``COUNT(DISTINCT status)`` counts them as three values (D-058). Each figure is
right for its raw label and wrong for the question, and it served under L2_VALIDATED.

The check, data-driven and on the result side (the ASKBACK-DIFF principle):

1. Every ``GROUP BY`` key and every ``COUNT(DISTINCT x)`` argument of a SELECT scope that
   reads one text column of a granted base relation, under any scalar wrapper, through
   plain CTE and derived-table projections (``stated_values._base_column``, clause 1's
   walk). A key that does not trace is not checked.
2. A column with no two spellings of one key (``stated_values._collisions``, F-TBD-116's
   index, cached per lake file state) costs nothing more: no statement runs.
3. Otherwise the statement runs twice, read-only and with its own LIMIT: as written, and
   with each such column read through its merged spelling (``merged_reading``). The
   results are compared with string cells folded by ``fold_key`` and blanks as NULL. Only
   when they differ is the statement refused ``value_split``: no figure, and the sentence
   names the column and each split value's spellings (masked ones counted, never shown).

The merged reading: each spelling class reads as its most frequent stored spelling (ties
by sort order), selected by the key expression (``fold_sql``), never by listing spellings.
NULL, ``''`` and whitespace-only read as NULL: one blank group, and no value for
``COUNT(DISTINCT)``. That applies to grouping and distinct only; filters keep F-TBD-116's
rules.

A check that cannot finish (a lake that will not open, a statement that will not run, a
result over ``_ROWS_COMPARED`` rows) refuses: a false ask is safe, a split figure is not.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from dms_executor.bronze import quote_ident
from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.stated_values import (
    _STRING_TYPES,
    _VALUES_SHOWN,
    REASON_VALUE_SPLIT,
    _collisions,
    _granted,
    _lake_relations,
    _listable,
    _one_column,
    _quoted,
    _resolve,
    fold_key,
)

#: Rows each reading may return and still be compared. More: not checked, refused.
_ROWS_COMPARED = 10_000
#: Split values the sentence names; the rest are counted.
_CLASSES_NAMED = 5

#: Whitespace as ``str.strip`` removes it (``str.isspace``), as RE2 classes.
_SPACE = r"[\t-\r\x{1c}-\x{20}\x{85}\p{Z}]"
#: Runs of space, ``_`` or ``-`` between two letters or digits (``stated_values._FOLD_SEP``).
#: RE2 has no lookaround, so the run is matched with its neighbours and put back; a second
#: pass joins what the first pass's neighbours overlapped (``a b c``).
_JOIN = r"([\pL\pN])[ _-]+([\pL\pN])"


def fold_sql(expr: str) -> str:
    """``fold_key`` as a DuckDB expression over the VARCHAR ``expr``.

    ``str.lower`` maps U+0130 (dotted capital I) to ``i`` plus U+0307; DuckDB's ``lower``
    maps it to ``i``. It is spelled out first so the two keys agree. Known residual: a
    capital sigma at the end of a word, which ``str.lower`` makes final and DuckDB does not.
    The two characters are written as literals: ``chr(`` reads as hostile SQL
    (``manifest.reject_hostile_chat_sql``), and a pick runs and keeps this statement.
    """
    trimmed = f"regexp_replace({expr}, '^{_SPACE}+|{_SPACE}+$', '', 'g')"
    dotted = f"replace({trimmed}, '\u0130', 'i\u0307')"
    once = f"regexp_replace(lower({dotted}),'{_JOIN}', '\\1\\2', 'g')"
    return f"regexp_replace({once}, '{_JOIN}', '\\1\\2', 'g')"


def blank_sql(expr: str) -> str:
    """True when ``expr`` is NULL, ``''`` or whitespace only."""
    return f"({expr} IS NULL OR regexp_matches({expr}, '^{_SPACE}*$'))"


@dataclass(frozen=True)
class _Key:
    """One grouped or distinct-counted column that stores a value in several spellings."""

    table: exp.Table
    rel: str
    relation: str
    column: str
    kind: str  # "group", "distinct" or "list"
    classes: dict[str, tuple[str, ...]]


def _group_keys(select: exp.Select) -> list[exp.Expression]:
    """The GROUP BY expressions, positions and output aliases read as what they name."""
    group = select.args.get("group")
    if group is None:
        return []
    projections = list(select.expressions)
    by_alias = {
        p.alias.lower(): p.this for p in projections if isinstance(p, exp.Alias) and p.alias
    }
    if group.args.get("all"):
        return [
            p.this if isinstance(p, exp.Alias) else p
            for p in projections
            if not p.find(exp.AggFunc, exp.Window)
        ]
    keys: list[exp.Expression] = []
    for node in group.expressions:
        if isinstance(node, exp.Literal) and not node.is_string:
            try:
                picked = projections[int(str(node.this)) - 1]
            except (ValueError, IndexError):
                continue
            keys.append(picked.this if isinstance(picked, exp.Alias) else picked)
        elif isinstance(node, exp.Column) and not node.table and node.name.lower() in by_alias:
            keys.append(by_alias[node.name.lower()])
        else:
            keys.append(node)
    for sets in ("rollup", "cube", "grouping_sets"):
        for node in group.args.get(sets) or []:
            keys.extend(node.find_all(exp.Column))
    return keys


def _distinct_args(select: exp.Select) -> list[exp.Expression]:
    """The argument of each one-argument ``COUNT(DISTINCT x)`` in this SELECT itself."""
    out: list[exp.Expression] = []
    for count in select.find_all(exp.Count):
        if count.find_ancestor(exp.Select) is not select:
            continue
        inner = count.this
        if isinstance(inner, exp.Distinct) and len(inner.expressions) == 1:
            out.append(inner.expressions[0])
    return out


def _selects(scope: Scope) -> list[Scope]:
    """The SELECT scopes a scope reads rows from: itself, or each branch of a set operation."""
    if isinstance(scope.expression, exp.Select):
        return [scope]
    out: list[Scope] = []
    for branch in getattr(scope, "union_scopes", None) or []:
        out.extend(_selects(branch))
    return out


def _projected(select: exp.Select, name: str, index: int | None) -> exp.Expression | None:
    """The expression a SELECT projects under ``name`` (or at ``index``, for a later
    set-operation branch, whose names come from the first branch)."""
    projections = list(select.expressions)
    if index is not None:
        if index >= len(projections):
            return None
        picked = projections[index]
        return picked.this if isinstance(picked, exp.Alias) else picked
    for proj in projections:
        if isinstance(proj, exp.Star) or (
            isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star)
        ):
            continue
        if proj.alias_or_name.lower() == name.lower():
            return proj.this if isinstance(proj, exp.Alias) else proj
    return None


def _trace(expr: exp.Expression, scope: Scope, depth: int = 0) -> list[tuple[exp.Table, str]]:
    """Each base (table, column) a scalar expression over one column reads.

    Clause 1's walk (``_base_column``), widened as F-TBD-117 needs: a projection one or
    more levels in may itself be computed (``UPPER(carrier) AS st``, ``COALESCE``,
    ``CASE``, ``substring``), and a set-operation source is traced branch by branch.
    """
    col = _one_column(expr)
    if col is None or depth >= 8:
        return []
    if col.table:
        src = scope.sources.get(col.table) or scope.sources.get(col.table.lower())
    elif len(scope.sources) == 1:
        src = next(iter(scope.sources.values()))
    else:
        return []
    if isinstance(src, exp.Table):
        return [(src, col.name)]
    if not isinstance(src, Scope):
        return []
    branches = _selects(src)
    out: list[tuple[exp.Table, str]] = []
    index: int | None = None
    for i, branch in enumerate(branches):
        select = branch.expression
        inner = _projected(select, col.name, index if i else None)
        if inner is None and i == 0:
            stars = [
                p
                for p in select.expressions
                if isinstance(p, exp.Star)
                or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star))
            ]
            if stars and len(branch.sources) == 1:
                out.extend(_trace(exp.column(col.name), branch, depth + 1))
            continue
        if inner is None:
            continue
        if i == 0 and len(branches) > 1:
            names = [p.alias_or_name.lower() for p in select.expressions]
            index = names.index(col.name.lower()) if col.name.lower() in names else None
        out.extend(_trace(inner, branch, depth + 1))
    return out


def _windows(select: exp.Select) -> list[exp.Expression]:
    """Each PARTITION BY expression of a window in this SELECT itself."""
    out: list[exp.Expression] = []
    for window in select.find_all(exp.Window):
        if window.find_ancestor(exp.Select) is not select:
            continue
        out.extend(window.args.get("partition_by") or [])
    return out


def _listed(select: exp.Select) -> list[exp.Expression]:
    """``SELECT DISTINCT`` (or ``DISTINCT ON``): the expressions it deduplicates on."""
    distinct = select.args.get("distinct")
    if distinct is None:
        return []
    on = distinct.args.get("on")
    if on is not None:
        return list(on.expressions) if isinstance(on, exp.Tuple) else [on]
    return [
        p.this if isinstance(p, exp.Alias) else p
        for p in select.expressions
        if not p.find(exp.AggFunc, exp.Window)
    ]


def _targets(scopes: list[Scope]) -> list[tuple[exp.Expression, str, Scope]]:
    """(expression, kind, the scope to trace it in) for every shape that can split a value:
    GROUP BY keys, COUNT(DISTINCT) arguments, SELECT DISTINCT, PARTITION BY, and each
    branch of a deduplicating set operation (UNION, INTERSECT, EXCEPT)."""
    out: list[tuple[exp.Expression, str, Scope]] = []
    for scope in scopes:
        node = scope.expression
        if isinstance(node, exp.Select):
            out += [(k, "group", scope) for k in _group_keys(node)]
            out += [(a, "distinct", scope) for a in _distinct_args(node)]
            out += [(k, "list", scope) for k in _listed(node)]
            out += [(k, "group", scope) for k in _windows(node)]
        elif isinstance(node, exp.SetOperation) and node.args.get("distinct") is not False:
            for branch in _selects(scope):
                out += [
                    (p.this if isinstance(p, exp.Alias) else p, "list", branch)
                    for p in branch.expression.expressions
                    if not p.find(exp.AggFunc, exp.Window)
                ]
    return out


def _keys(
    con: Any,
    targets: list[tuple[exp.Expression, str, Scope]],
    warehouse: Path,
    grantable: Iterable[str] | None,
) -> list[_Key]:
    lake = _lake_relations(con)
    types: dict[str, dict[str, tuple[str, str]]] = {}
    out: list[_Key] = []
    seen: set[tuple[int, str]] = set()
    for expr, kind, scope in targets:
        for table, name in _trace(expr, scope):
            resolved = _resolve(table, lake)
            if resolved is None or not _granted(*resolved, grantable):
                continue
            rel = f"{quote_ident(resolved[0])}.{quote_ident(resolved[1])}"
            if rel not in types:
                types[rel] = {
                    str(r[0]).lower(): (str(r[0]), str(r[1]).upper())
                    for r in con.execute(f"DESCRIBE {rel}").fetchall()
                }
            named = types[rel].get(name.lower())
            if named is None or not any(t in named[1] for t in _STRING_TYPES):
                continue
            mark = (id(table), named[0].lower())
            if mark in seen:
                continue
            seen.add(mark)
            classes = _collisions(con, warehouse, rel, quote_ident(named[0]))
            if classes:
                out.append(_Key(table, rel, resolved[1], named[0], kind, classes))
    return out


def _merged_relation(rel: str, columns: list[str]) -> str:
    """``rel`` with each of ``columns`` read through its merged spelling."""
    replaced: list[str] = []
    joins: list[str] = []
    for i, column in enumerate(columns):
        ident = quote_ident(column)
        v = f"CAST(t.{ident} AS VARCHAR)"
        canon = (
            f"(SELECT {fold_sql('v')} AS k, first(v ORDER BY n DESC, v) AS v FROM "
            f"(SELECT CAST({ident} AS VARCHAR) AS v, COUNT(*) AS n FROM {rel} "
            f"WHERE NOT {blank_sql(f'CAST({ident} AS VARCHAR)')} GROUP BY 1) GROUP BY 1)"
        )
        joins.append(f"LEFT JOIN {canon} AS m{i} ON m{i}.k = {fold_sql(v)}")
        replaced.append(f"CASE WHEN {blank_sql(v)} THEN NULL ELSE m{i}.v END AS {ident}")
    return f"(SELECT t.* REPLACE ({', '.join(replaced)}) FROM {rel} AS t {' '.join(joins)})"


def _resolved_tables(scopes: list[Scope], lake: dict[tuple[str, str], tuple[str, str]]) -> None:
    """Point every base-table reference at the lake relation it reads (aliases kept)."""
    for scope in scopes:
        for source in scope.sources.values():
            if not isinstance(source, exp.Table):
                continue
            resolved = _resolve(source, lake)
            if resolved is None:
                continue
            alias = source.alias_or_name
            source.set("this", exp.to_identifier(resolved[1], quoted=True))
            source.set("db", exp.to_identifier(resolved[0], quoted=True))
            source.set("catalog", None)
            if not source.alias:
                source.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))


def merged_reading(roots: list[exp.Expression], keys: list[_Key]) -> str:
    """The statement with each key's relation read through its merged spellings."""
    by_table: dict[int, tuple[exp.Table, str, list[str]]] = {}
    for key in keys:
        entry = by_table.setdefault(id(key.table), (key.table, key.rel, []))
        if key.column not in entry[2]:
            entry[2].append(key.column)
    for table, rel, columns in by_table.values():
        alias = table.alias_or_name
        sub = sqlglot.parse_one(_merged_relation(rel, columns), read=SERVING_DIALECT)
        table.replace(exp.Subquery(this=sub, alias=exp.TableAlias(this=exp.to_identifier(alias))))
    return "; ".join(r.sql(dialect=SERVING_DIALECT) for r in roots)


def _cell(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        folded = fold_key(value)
        return folded or None
    if isinstance(value, bool):
        return value
    if isinstance(value, (float, Decimal)):
        return float(f"{float(value):.12g}")
    return value


def _rows(con: Any, sql: str) -> Counter[tuple[Any, ...]] | None:
    rows = con.execute(sql).fetchmany(_ROWS_COMPARED + 1)
    if len(rows) > _ROWS_COMPARED:
        return None
    return Counter(tuple(_cell(c) for c in row) for row in rows)


def _class_phrase(relation: str, column: str, spelled: tuple[str, ...]) -> str | None:
    """``'DELIVERED' is also stored as 'delivered' and 'delivered '``, or None.

    F-TBD-116's rule: a class with any spelling the mask withholds is counted, never
    named, so no withheld spelling is echoed and none is hinted at by its neighbours.
    """
    shown, hidden = _listable(relation, column, list(spelled))
    if hidden or len(shown) != len(spelled):
        return None
    return f"'{shown[0]}' is also stored as {_quoted(shown[1:])}"


def _personal(con: Any, key: _Key) -> bool:
    """The column is a personal one: its stored values are withheld, none shown (V9)."""
    ident = quote_ident(key.column)
    stored = [
        str(r[0])
        for r in con.execute(
            f"SELECT DISTINCT CAST({ident} AS VARCHAR) AS v FROM {key.rel} "
            f"WHERE {ident} IS NOT NULL ORDER BY v LIMIT {_VALUES_SHOWN}"
        ).fetchall()
    ]
    shown, hidden = _listable(key.relation, key.column, stored)
    return hidden > 0 and not shown


def _sentence(con: Any, key: _Key, *, ask: bool = True) -> str:
    where = f"{key.relation}.{key.column}"
    if key.kind == "distinct":
        head = f"Counting distinct values of {where} counts one value once per stored spelling."
    elif key.kind == "list":
        head = f"Listing distinct values of {where} lists one value once per stored spelling."
    else:
        head = f"Grouping by {where} splits one value across its stored spellings."
    personal = _personal(con, key)
    phrases: list[str] = []
    withheld = 0
    for _k, spelled in sorted(key.classes.items()):
        phrase = None if personal else _class_phrase(key.relation, key.column, spelled)
        if phrase is not None and len(phrases) < _CLASSES_NAMED:
            phrases.append(phrase)
        else:
            withheld += 1
    body = ""
    if phrases:
        body = " " + "; ".join(phrases) + "."
        if withheld:
            body += " Other values stored in several spellings are not shown."
    elif withheld:
        # No count: the sentence names spellings, it never states a figure.
        body = " The spellings are not shown here."
    # The question only where a card answers it (``_check``'s ``offered``).
    question = " Merge the spellings, or keep them as stored?" if ask else ""
    return head + body + question + " No figure was returned."


#: Every refusal from a check that could not finish starts with this.
_UNCHECKED_HEAD = f"{REASON_VALUE_SPLIT}:I could not check whether grouping"


def _unchecked(key: _Key | None) -> str:
    where = f" by {key.relation}.{key.column}" if key is not None else ""
    return (
        f"{_UNCHECKED_HEAD}{where} splits one value "
        "across its stored spellings, so no figure was returned."
    )


def split_unchecked(reason: str | None) -> bool:
    """True when ``reason`` is a check that could not finish, not a split it saw."""
    return str(reason or "").startswith(_UNCHECKED_HEAD)


def group_split_reason(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
) -> str | None:
    """``value_split:<sentence>`` when merging stored spellings changes a GROUP BY or
    COUNT(DISTINCT) result of ``sql``, else None. The clause-1 entry point calls it.

    A split both readings showed is offered to the customer as a pick (``pick_kinds``):
    merge the spellings, or keep them as stored. A check that could not finish is not.
    """
    reason, split, offered = _check(sql, warehouse, grantable, dialect)
    if split and offered and reason and warehouse is not None:
        from dms_executor import pick_kinds

        pick_kinds.offer(GROUP_FAMILY, reason, sql, Path(warehouse), dialect)
    return reason


def _check(
    sql: str,
    warehouse: Path | None,
    grantable: Iterable[str] | None,
    dialect: str | None,
) -> tuple[str | None, bool, bool]:
    """(reason, split, offered): split when both readings ran and differ; offered when the
    customer may settle it with a pick (every split value named, no personal column)."""
    if warehouse is None or not Path(warehouse).is_file():
        return None, False, False
    read = dialect or SERVING_DIALECT
    try:
        roots = [r for r in sqlglot.parse(sql, read=read) if r is not None]
        scopes = [s for r in roots for s in traverse_scope(r)]
    except Exception:  # noqa: BLE001 - the parse gates refuse SQL that does not parse
        return None, False, False
    # Only a shape that can split a value opens the lake: a plain COUNT(*) costs nothing.
    targets = _targets(scopes)
    if not targets:
        return None, False, False
    try:
        con = connect_serving(Path(warehouse))
    except Exception:  # noqa: BLE001 - a lake we cannot open cannot vouch for a group
        return _unchecked(None), False, False
    key: _Key | None = None
    try:
        keys = _keys(con, targets, Path(warehouse), grantable)
        if not keys:
            return None, False, False
        key = keys[0]
        _resolved_tables(scopes, _lake_relations(con))
        written = "; ".join(r.sql(dialect=SERVING_DIALECT) for r in roots)
        merged = merged_reading(roots, keys)
        as_written = _rows(con, written)
        as_merged = _rows(con, merged)
        if as_written is None or as_merged is None:
            return _unchecked(key), False, False
        if as_written == as_merged:
            return None, False, False
        differing = next((k for k in keys if k.kind == "group"), keys[0])
        # A pick only where the sentence names every value the merge would fold: one
        # split column, every class of it named (never a blind choice), and no personal
        # column (merged or not, its rows would list people).
        offered = (
            len({(k.rel, k.column.lower()) for k in keys}) == 1
            and len(differing.classes) <= _CLASSES_NAMED
            and not _personal(con, differing)
            and all(
                _class_phrase(differing.relation, differing.column, sp) is not None
                for sp in differing.classes.values()
            )
        )
        sentence = _sentence(con, differing, ask=offered)
        return f"{REASON_VALUE_SPLIT}:{sentence}", True, offered
    except Exception:  # noqa: BLE001 - a check that cannot finish proves nothing
        return _unchecked(key), False, False
    finally:
        con.close()


# -- picks (F-TBD-117): merge the spellings, or keep them as stored ---------------------

#: The refusal family this module offers picks for (``pick_kinds``).
GROUP_FAMILY = "value_split:group"
MERGE_KIND = "value_split:merge"
AS_STORED_KIND = "value_split:as_stored"
MERGE_LABEL = "Merge the spellings"
AS_STORED_LABEL = "Keep them as stored"
AS_STORED_LINE = "Each stored spelling is kept as its own value, as you chose; none were merged."
NOTHING_MERGED_LINE = (
    "No value in this breakdown is stored in more than one spelling now, so nothing was merged."
)


def merged_sql(sql: str, warehouse: Path, dialect: str | None = None) -> Any:
    """The merge pick: ``sql`` with each split column read through its merged spelling,
    and a line naming the columns. A lake that no longer splits a value runs ``sql`` as
    written and says so. None when nothing traces or the lake will not open."""
    from dms_executor.pick_kinds import Rewritten

    try:
        roots = [r for r in sqlglot.parse(sql, read=dialect or SERVING_DIALECT) if r is not None]
        scopes = [s for r in roots for s in traverse_scope(r)]
        targets = _targets(scopes)
    except Exception:  # noqa: BLE001 - a statement that does not parse has no merged reading
        return None
    if not targets:
        return None
    try:
        con = connect_serving(Path(warehouse))
    except Exception:  # noqa: BLE001
        return None
    try:
        keys = _keys(con, targets, Path(warehouse), None)
        if not keys:
            return Rewritten(sql, NOTHING_MERGED_LINE)
        _resolved_tables(scopes, _lake_relations(con))
        merged = merged_reading(roots, keys)
    except Exception:  # noqa: BLE001 - a rewrite that cannot be built runs nothing
        return None
    finally:
        con.close()
    named = ", ".join(sorted({f"{k.relation}.{k.column}" for k in keys}))
    return Rewritten(
        merged,
        f"Spellings of one value in {named} were merged before counting (case, spaces, "
        "'_' and '-' ignored); blank labels count as no value.",
    )


def _as_stored(sql: str, warehouse: Path, dialect: str | None = None) -> Any:
    from dms_executor.pick_kinds import Rewritten

    return Rewritten(sql, AS_STORED_LINE)


def settles_split(
    refusal: str,
    sql: str,
    warehouse: Path,
    grantable: Iterable[str] | None,
    dialect: str | None,
) -> bool:
    """The pick settles ``refusal`` only when it is this statement's group split, both
    readings ran, they still differ, and a card may still be offered for it (one split
    column, every class named). A filter split or an unfinished check: no. The caller
    also holds ``refusal`` to the sentence the card showed."""
    reason, split, offered = _check(sql, warehouse, grantable, dialect)
    return split and offered and reason == refusal


def _register() -> None:
    from dms_executor.pick_kinds import PickKind, register

    for kind, label, rewrite in (
        (MERGE_KIND, MERGE_LABEL, merged_sql),
        (AS_STORED_KIND, AS_STORED_LABEL, _as_stored),
    ):
        register(PickKind(kind, GROUP_FAMILY, label, rewrite, settles_split))


_register()
