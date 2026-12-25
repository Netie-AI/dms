"""JOIN-PROBE-01 (F-TBD-114, dms#879): measure a join's keys when the Space declares none.

A customer Space with no stored ontology has no declared link to check a join
against. Rule 16 then had two answers, both wrong for some SQL: refuse every
join (the generative default, #520), or serve every join amber (the floor,
F-TBD-104 check 4 option A), fan traps included.

This module measures instead of trusting. For ONE statement it:

1. parses it once and collects each top-level column equality between two
   base relations (ON and WHERE, every scope);
2. measures each side on the lake: ``COUNT(*)`` against ``COUNT(DISTINCT key)``
   over non-NULL keys, a composite key as a tuple. It measures the base table,
   so a filter in the SQL can only make the result safer;
3. builds a per-statement ``Ontology``: one object per relation, a link from
   child to parent where the parent side is unique, a one-to-one link where
   both sides are unique, and no link where neither is;
4. runs ``Ontology.verify()`` (key_unique, key_not_null, fk_intact,
   fk_is_child_key, cardinality) and then ``unverified_join_reason``. One
   allowlist, no second analyser: every shape rule 16 refuses (fan trap, chasm
   trap, parent rows repeated, CTE or derived table over a join, set
   operation) refuses here too.

A join neither side of which is unique refuses as ``no_unique_side`` before
the rule runs, with the measured counts, so the writer learns why.

Read-only serving cursor, nothing written. A probe that cannot finish refuses
``unverified_join:check_unavailable`` (fail closed). Uniqueness is cached per
lake file state and key. No flag, no model call, no new config key.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from pathlib import Path

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from dms_executor.demo_warehouse import SERVING_DIALECT, connect_serving
from dms_executor.ontology import Ontology, _ident, _same_columns
from dms_executor.space_ontology import (
    REASON_UNVERIFIED_JOIN,
    _conjuncts,
    _owner,
    _source_label,
    _sources,
    column_alias_list_reason,
    unverified_join_reason,
)

#: One measured side: (non-NULL rows, distinct keys).
_Counts = tuple[int, int]
#: (relation, column) pairs that equal each other, per relation pair.
_Edge = list[tuple[str, str, str, str]]

_CACHE: dict[tuple[str, int, int, str, tuple[str, ...]], _Counts] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 1024

#: Milliseconds the last probe on this thread spent, for the receipt.
_LAST = threading.local()


def last_probe_ms() -> int | None:
    """Wall-clock milliseconds of this thread's last ``join_probe_reason`` call."""
    return getattr(_LAST, "ms", None)


def _lake_state(warehouse: Path) -> tuple[str, int, int]:
    st = Path(warehouse).stat()
    return str(Path(warehouse).resolve()), st.st_mtime_ns, st.st_size


def _counts(
    con: object, state: tuple[str, int, int], relation: str, cols: tuple[str, ...]
) -> _Counts:
    key = (*state, relation, cols)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
    if hit is not None:
        return hit
    quoted = ", ".join(_ident(c) for c in cols)
    not_null = " AND ".join(f"{_ident(c)} IS NOT NULL" for c in cols)
    n, distinct = con.execute(  # type: ignore[attr-defined]
        f"SELECT COUNT(*), COUNT(DISTINCT ({quoted})) FROM {relation} WHERE {not_null}"
    ).fetchone()
    out = (int(n), int(distinct))
    with _CACHE_LOCK:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[key] = out
    return out


def _base_label(col: exp.Column, scope: object, columns_of: Mapping[str, set[str]]) -> str | None:
    """The base relation a column reads, or None (CTE, derived table, unresolved)."""
    try:
        sc, alias = _owner(col, scope, columns_of)  # type: ignore[arg-type]
    except Exception:  # noqa: BLE001 - the rule refuses what cannot be resolved
        return None
    src = _sources(sc).get(alias)
    if not isinstance(src, exp.Table):
        return None
    return _source_label(src)


def join_edges(
    root: exp.Expression, columns_of: Mapping[str, set[str]]
) -> dict[frozenset[str], _Edge]:
    """Every column equality between two base relations, grouped by relation pair."""
    edges: dict[frozenset[str], _Edge] = {}
    for scope in traverse_scope(root):
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        conjuncts = list(_conjuncts(select.args.get("where")))
        for join in select.args.get("joins") or []:
            conjuncts.extend(_conjuncts(join.args.get("on")))
        for c in conjuncts:
            if not (
                isinstance(c, exp.EQ)
                and isinstance(c.this, exp.Column)
                and isinstance(c.expression, exp.Column)
            ):
                continue
            a = _base_label(c.this, scope, columns_of)
            b = _base_label(c.expression, scope, columns_of)
            if a is None or b is None or a == b:
                continue
            pair = (a, c.this.name.lower(), b, c.expression.name.lower())
            if a > b:
                pair = (b, pair[3], a, pair[1])
            row = edges.setdefault(frozenset({a, b}), [])
            if pair not in row:
                row.append(pair)
    return edges


def probe_ontology(
    sql: str,
    warehouse: Path,
    *,
    columns_of: Mapping[str, set[str]],
    dialect: str | None = None,
) -> tuple[Ontology, list, exp.Expression] | str:
    """The statement's measured Ontology and its violations, or a refusal reason."""
    from dms_executor.sql_parse import parse_cached

    roots = [r for r in parse_cached(sql, dialect or SERVING_DIALECT) if r is not None]
    if len(roots) != 1:
        return f"{REASON_UNVERIFIED_JOIN}:statements"
    root = roots[0]
    edges = join_edges(root.copy(), columns_of)
    onto = Ontology()
    if not edges:
        return onto, [], root
    state = _lake_state(warehouse)
    con = connect_serving(Path(warehouse))
    try:
        measured: list[tuple[str, tuple[str, ...], bool, str, tuple[str, ...], bool]] = []
        for pairs in edges.values():
            a, b = pairs[0][0], pairs[0][2]
            ca = tuple(p[1] for p in pairs)
            cb = tuple(p[3] for p in pairs)
            na, da = _counts(con, state, a, ca)
            nb, db = _counts(con, state, b, cb)
            ua, ub = na == da, nb == db
            if not (ua or ub):
                return (
                    f"{REASON_UNVERIFIED_JOIN}:no_unique_side ({a} x {b} joined on "
                    f"{', '.join(f'{p[0]}.{p[1]} = {p[2]}.{p[3]}' for p in pairs)}: "
                    f"{na:,} {a} rows hold {da:,} distinct keys and {nb:,} {b} rows hold "
                    f"{db:,}, so each side repeats the other's rows)"
                )
            measured.append((a, ca, ua, b, cb, ub))
        keys: dict[str, tuple[str, ...]] = {}
        for a, ca, ua, b, cb, ub in measured:
            if ua:
                keys.setdefault(a, ca)
            if ub:
                keys.setdefault(b, cb)
        for rel in sorted({m[0] for m in measured} | {m[3] for m in measured}):
            onto.add_object(rel, rel, keys.get(rel, ()))
        for i, (a, ca, ua, b, cb, ub) in enumerate(measured):
            # Child -> parent: the parent is the unique side. Both unique is a
            # one-to-one link, declared as such only on the child's own key.
            child, ccols, parent, pcols = (a, ca, b, cb) if ub else (b, cb, a, ca)
            one = ua and ub and _same_columns(ccols, keys.get(child, ()))
            onto.add_link(f"probe_{i}", child, ccols, parent, pcols, one_to_one=one)
        violations = list(onto.verify(con))
    finally:
        con.close()
    return onto, violations, root


def join_probe_reason(
    sql: str,
    warehouse: Path | None,
    *,
    columns_of: Mapping[str, set[str]],
    dialect: str | None = None,
) -> str | None:
    """``unverified_join:<why>`` unless the statement's measured joins pass rule 16.

    Fail closed: no lake, or a probe that cannot finish, is
    ``unverified_join:check_unavailable``.
    """
    from dms_executor.generative_ask import join_check_unavailable

    started = time.perf_counter()
    try:
        # JOIN-ALIAS-LIST-01: before a key is measured on the column it only looks like.
        renamed = column_alias_list_reason(sql, dialect or SERVING_DIALECT, columns_of)
        if renamed:
            return renamed
        if warehouse is None or not Path(warehouse).is_file():
            raise FileNotFoundError("warehouse")
        probed = probe_ontology(sql, warehouse, columns_of=columns_of, dialect=dialect)
        if isinstance(probed, str):
            return probed
        onto, violations, root = probed
        return unverified_join_reason(sql, onto, violations, columns_of=columns_of, root=root)
    except Exception as exc:  # noqa: BLE001 - CONNECT-ASK-05: a probe that cannot finish refuses
        return join_check_unavailable(exc)
    finally:
        _LAST.ms = int((time.perf_counter() - started) * 1000)


def _reset_cache() -> None:
    """Tests: forget every measured key."""
    with _CACHE_LOCK:
        _CACHE.clear()
