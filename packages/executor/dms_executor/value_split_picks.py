"""VALUE-VARIANT-SPLIT-PICKS-01 (F-TBD-116, dms#893): the two readings of a filter split.

``carrier = 'DHL MY'`` on a lake that also stores ``'DHL MY '`` and ``'dhl my'`` is refused
``value_split`` (``stated_values``). This module lets the customer settle it with a pick
from the shared registry (``pick_kinds``), in the ruling's words:

* **All spellings.** The filter selects (or, for ``<>`` / ``NOT IN`` / ``NOT LIKE``,
  excludes) exactly the whole key class: the written condition OR'd with the class's key
  (``value_variants.fold_sql``). The writer's NULL handling is kept: a NULL never matches
  the key, so ``<>`` still drops NULL as written. The class is selected by its key, never
  by listing spellings, so no withheld spelling is named in ``sql_used``. The statement
  carries the class size as a constant (``N > 0``): a spelling added later changes the
  kept SQL, so a remembered pick is not replayed over a class it never saw (V11).
  The only literal ``sql_used`` carries is the one the writer wrote, as on any answer.
* **Only this spelling.** The statement as written, with a line that says so.

Either serves ``L2_VALIDATED`` with a line, never L0 or L1.

When a card is not offered: a personal column (no card, no value shown), more than one
split class or column in the statement (the sentence would not name what the pick folds),
a condition the rewrite cannot reach (``CASE col WHEN 'x'``), or a statement that also
groups, distinct-counts or lists by a column with split spellings (F-TBD-117's check,
``value_variants``): widening the filter would serve those spellings as separate rows.
On a flag column (every stored value casts to BOOLEAN) only "only this spelling" is
offered until F-TBD-120: the key of ``N`` is not the key of ``No``, ``false`` or ``0``.

The pick settles only the filter-split sentence the card showed (``settles``): the group
split of F-TBD-117 has its own family and its own kinds (``value_variants``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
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
    _base_column,
    _collisions,
    _conditions,
    _granted,
    _lake_relations,
    _listable,
    _on_base,
    _quoted,
    _resolve,
    _scan,
    _sql_dialect,
    _string_conjunct,
    column_classed_personal,
)
from dms_executor.value_variants import fold_sql

#: The refusal families this module offers picks for (``pick_kinds``). Both carry the
#: ``value_split`` head F-TBD-117's group family shares; neither accepts the other's text.
FILTER_FAMILY = "value_split:filter"
FILTER_FLAG_FAMILY = "value_split:filter_flag"
ALL_KIND = "value_split:filter_all"
ONLY_KIND = "value_split:filter_only"
ONLY_FLAG_KIND = "value_split:filter_only_flag"
ALL_LABEL = "All spellings"
ONLY_LABEL = "Only this spelling"
NOTHING_SPLIT_LINE = (
    "No value in this filter is stored in more than one spelling now, so it ran as written."
)


@dataclass(frozen=True)
class _Class:
    key: str
    inside: tuple[str, ...]
    outside: tuple[str, ...]
    spelled: tuple[str, ...]


@dataclass(frozen=True)
class _Split:
    """One filter conjunct that selects some spellings of a stored value, not all."""

    leaf: exp.Expression
    node: exp.Expression
    col: exp.Column
    polarity: str
    rel: str
    relation: str
    column: str
    ident: str
    reachable: bool
    classes: tuple[_Class, ...]


@dataclass(frozen=True)
class _Plan:
    splits: tuple[_Split, ...]
    roots: tuple[exp.Expression, ...]
    personal: bool
    flag: bool

    @property
    def single(self) -> bool:
        """One column and one split class: the sentence names everything a pick folds."""
        keys = {(s.rel, s.ident, c.key) for s in self.splits for c in s.classes}
        return len(self.splits) >= 1 and len(keys) == 1

    @property
    def reachable(self) -> bool:
        return all(s.reachable for s in self.splits)


def _stored(con: Any, rel: str, ident: str) -> list[str]:
    return [
        str(r[0])
        for r in con.execute(
            f"SELECT DISTINCT CAST({ident} AS VARCHAR) AS v FROM {rel} "
            f"WHERE {ident} IS NOT NULL ORDER BY v LIMIT {_VALUES_SHOWN + 1}"
        ).fetchall()
    ]


def _is_flag(con: Any, rel: str, ident: str) -> bool:
    """Every distinct stored value of the column casts to BOOLEAN (at least one value)."""
    row = con.execute(
        f"SELECT COUNT(*), COUNT(TRY_CAST(v AS BOOLEAN)) FROM "
        f"(SELECT DISTINCT CAST({ident} AS VARCHAR) AS v FROM {rel} WHERE {ident} IS NOT NULL)"
    ).fetchone()
    return bool(row and row[0] and row[0] == row[1])


def _plan(
    sql: str,
    warehouse: Path,
    grantable: Iterable[str] | None,
    dialect: str | None,
) -> _Plan | None:
    """The filter splits of ``sql`` on the lake file, or None when it cannot be read."""
    if not Path(warehouse).is_file():
        return None
    try:
        roots = [r for r in sqlglot.parse(sql, read=dialect or SERVING_DIALECT) if r is not None]
        scopes = [s for r in roots for s in traverse_scope(r)]
        con = connect_serving(Path(warehouse))
    except Exception:  # noqa: BLE001 - a statement or lake that will not open has no card
        return None
    splits: list[_Split] = []
    personal = False
    flag = False
    try:
        lake = _lake_relations(con)
        for scope in scopes:
            if not isinstance(scope.expression, exp.Select):
                continue
            for leaf, _nested, _origin in _conditions(scope):
                shaped = _string_conjunct(leaf)
                if shaped is None:
                    continue
                found = _one_split(con, Path(warehouse), lake, scope, leaf, shaped, grantable)
                if found is None:
                    continue
                split, is_personal, is_flag = found
                splits.append(split)
                personal = personal or is_personal
                flag = flag or is_flag
    except Exception:  # noqa: BLE001 - a check that cannot finish offers nothing
        return None
    finally:
        con.close()
    return _Plan(tuple(splits), tuple(roots), personal, flag)


def _one_split(
    con: Any,
    warehouse: Path,
    lake: dict[tuple[str, str], tuple[str, str]],
    scope: Scope,
    leaf: exp.Expression,
    shaped: tuple[exp.Expression, exp.Column, str],
    grantable: Iterable[str] | None,
) -> tuple[_Split, bool, bool] | None:
    node, col, polarity = shaped
    based = _base_column(col, scope)
    if based is None:
        return None
    resolved = _resolve(based[0], lake)
    if resolved is None or not _granted(*resolved, grantable):
        return None
    rel = f"{quote_ident(resolved[0])}.{quote_ident(resolved[1])}"
    types = {
        str(r[0]).lower(): (str(r[0]), str(r[1]).upper())
        for r in con.execute(f"DESCRIBE {rel}").fetchall()
    }
    named = types.get(based[1].lower())
    if named is None or not any(t in named[1] for t in _STRING_TYPES):
        return None
    ident = quote_ident(named[0])
    classes = _collisions(con, warehouse, rel, ident)
    if not classes:
        return None
    members = sorted({v for spelled in classes.values() for v in spelled})
    marks = ", ".join("?" for _ in members)
    chosen = {
        str(r[0])
        for r in con.execute(
            f"SELECT DISTINCT CAST({ident} AS VARCHAR) FROM {rel} "
            f"WHERE ({_on_base(node, named[0], dialect=_sql_dialect(con))}) "
            f"AND CAST({ident} AS VARCHAR) IN ({marks})",
            members,
        ).fetchall()
    }
    split: list[_Class] = []
    for key, spelled in sorted(classes.items()):
        inside = tuple(v for v in spelled if v in chosen)
        outside = tuple(v for v in spelled if v not in chosen)
        if inside and outside:
            split.append(_Class(key, inside, outside, tuple(spelled)))
    if not split:
        return None
    stored = _stored(con, rel, ident)
    personal = column_classed_personal(resolved[1], named[0], stored[:_VALUES_SHOWN])
    flag = _is_flag(con, rel, ident)
    # A leaf the statement does not hold (``CASE col WHEN 'x'`` builds one) cannot be
    # replaced in place.
    reachable = leaf.parent is not None
    return (
        _Split(
            leaf, node, col, polarity, rel, resolved[1], named[0], ident, reachable, tuple(split)
        ),
        personal,
        flag,
    )


def _reason(sql: str, warehouse: Path, grantable: Iterable[str] | None, dialect: str | None):
    """(reason, plan) when ``sql``'s only clause-1 finding is one filter split, else None."""
    scanned = _scan(sql, warehouse, grantable=grantable, dialect=dialect)
    if scanned is None:
        return None
    misses = [m.miss for m in scanned[1]]
    if len(misses) != 1 or misses[0].kind != "split":
        return None
    plan = _plan(sql, warehouse, grantable, dialect)
    if plan is None:
        return None
    return f"{misses[0].reason_head}:{misses[0].sentence()}", plan


def _splits_a_group(sql: str, warehouse: Path, dialect: str | None) -> bool:
    """F-TBD-117's group check on ``sql``: True when merging stored spellings changes a
    GROUP BY, COUNT(DISTINCT) or DISTINCT listing of it, or the check cannot finish.
    Read through ``_check``, so it offers no group card of its own."""
    from dms_executor.value_variants import _check

    reason, _split, _offered = _check(sql, warehouse, None, dialect)
    return reason is not None


def _family(plan: _Plan) -> str | None:
    """The family a card may be offered in, or None for no card."""
    if plan.personal or not plan.single or not plan.reachable:
        return None
    return FILTER_FLAG_FAMILY if plan.flag else FILTER_FAMILY


def offer_split(
    sql: str,
    reason: str,
    warehouse: Path | None,
    grantable: Iterable[str] | None,
    dialect: str | None,
) -> None:
    """The clause-1 check that refused ``reason`` says the customer could settle it."""
    if warehouse is None or not reason.startswith(f"{REASON_VALUE_SPLIT}:"):
        return
    try:
        plan = _plan(sql, Path(warehouse), grantable, dialect)
        family = _family(plan) if plan is not None else None
        if family is None or _splits_a_group(sql, Path(warehouse), dialect):
            return
        from dms_executor import pick_kinds

        pick_kinds.offer(family, reason, sql, Path(warehouse), dialect)
    except Exception:  # noqa: BLE001 - no card is the safe side
        return


def settles(family: str):
    """The ``Excuses`` of one family: this statement's one filter split, still a split,
    still a card for this family, and the refusal the card showed, word for word."""

    def excuses(
        refusal: str,
        sql: str,
        warehouse: Path,
        grantable: Iterable[str] | None,
        dialect: str | None,
    ) -> bool:
        if not str(refusal).startswith(f"{REASON_VALUE_SPLIT}:"):
            return False
        found = _reason(sql, Path(warehouse), grantable, dialect)
        if found is None:
            return False
        reason, plan = found
        return reason == refusal and _family(plan) == family

    return excuses


# -- the rewrites ------------------------------------------------------------------------


def _spellings(split: _Split, cls: _Class) -> str:
    shown, hidden = _listable(split.relation, split.column, list(cls.spelled))
    if not shown:
        return "(spellings not shown)"
    more = f" ({hidden} more not shown)" if hidden else ""
    return f"{_quoted(shown)}{more}"


def _value_label(split: _Split, cls: _Class) -> str:
    shown, hidden = _listable(split.relation, split.column, list(cls.inside))
    return _quoted(shown) if shown and not hidden else "one value"


def all_spellings(sql: str, warehouse: Path, dialect: str | None = None) -> Any:
    """The "all spellings" pick: each split filter selects (excludes) its whole class."""
    from dms_executor.pick_kinds import Rewritten

    plan = _plan(sql, Path(warehouse), None, dialect)
    if plan is None or not plan.reachable:
        return None
    if not plan.splits:
        return Rewritten(sql, NOTHING_SPLIT_LINE)
    done: set[int] = set()
    lines: list[str] = []
    for split in plan.splits:
        if id(split.leaf) in done:
            continue
        done.add(id(split.leaf))
        keys = [exp.Literal.string(c.key) for c in split.classes]
        spelled = max(len(c.spelled) for c in split.classes)
        folded = sqlglot.parse_one(
            fold_sql(f"CAST({split.col.sql(dialect=SERVING_DIALECT)} AS VARCHAR)"),
            read=SERVING_DIALECT,
        )
        whole = exp.And(
            this=exp.In(this=folded, expressions=keys),
            # The class size, so a spelling that joins later changes the kept SQL (V11).
            expression=exp.GT(this=exp.Literal.number(spelled), expression=exp.Literal.number(0)),
        )
        either: exp.Expression = exp.Paren(
            this=exp.Or(this=split.node.copy(), expression=exp.Paren(this=whole))
        )
        if split.polarity == "neg":
            either = exp.Not(this=either)
        split.leaf.replace(either)
        cls = split.classes[0]
        verb = "Excluded" if split.polarity == "neg" else "Counted"
        lines.append(
            f"{verb} all {len(cls.spelled)} spellings of {_value_label(split, cls)} in "
            f"{split.relation}.{split.column}: {_spellings(split, cls)}."
        )
    widened = "; ".join(r.sql(dialect=SERVING_DIALECT) for r in plan.roots)
    # The widened filter must not let a split spelling through as its own row.
    if _splits_a_group(widened, Path(warehouse), dialect):
        return None
    return Rewritten(widened, " ".join(lines))


def only_this_spelling(sql: str, warehouse: Path, dialect: str | None = None) -> Any:
    """The "only this spelling" pick: the statement as written, and a line that says so."""
    from dms_executor.pick_kinds import Rewritten

    plan = _plan(sql, Path(warehouse), None, dialect)
    if plan is None:
        return None  # a lake that cannot be read says nothing about its spellings
    if not plan.splits:
        return Rewritten(sql, NOTHING_SPLIT_LINE)
    lines: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for split in plan.splits:
        cls = split.classes[0]
        if (split.rel, split.ident, cls.key) in seen:
            continue
        seen.add((split.rel, split.ident, cls.key))
        others = len(cls.outside)
        plural = "spelling was" if others == 1 else "spellings were"
        where = f"{split.relation}.{split.column}"
        label = _value_label(split, cls)
        exact = f"the exact spelling {label}" if label != "one value" else "the spelling as written"
        if split.polarity == "neg":
            lines.append(
                f"Excluded only {exact} in {where}; {others} other {plural} still counted."
            )
        else:
            lines.append(
                f"Counted only {exact} in {where}; {others} other {plural} not counted."
            )
    return Rewritten(sql, " ".join(lines))


def _register() -> None:
    from dms_executor.pick_kinds import PickKind, register

    for kind, family, label, rewrite in (
        (ALL_KIND, FILTER_FAMILY, ALL_LABEL, all_spellings),
        (ONLY_KIND, FILTER_FAMILY, ONLY_LABEL, only_this_spelling),
        (ONLY_FLAG_KIND, FILTER_FLAG_FAMILY, ONLY_LABEL, only_this_spelling),
    ):
        register(PickKind(kind, family, label, rewrite, settles(family)))


_register()
