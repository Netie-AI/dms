"""ROW-STATE-01: label two bases of one figure from the SQL that computed them.

Off unless ``DMS_ROW_STATE_FIGURES=1``. It reads SQL structure only: an aggregate
beside the same aggregate with an exclusion (FILTER or CASE). The column that
carries the filter gets the filtered label, so the model cannot swap them.
It cannot see a total that was written with no twin.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from operator import itemgetter
from typing import Any, NamedTuple

import sqlglot
from sqlglot import exp

from dms_executor.demo_warehouse import SERVING_DIALECT

ROW_CAP = 20


class Verdict(NamedTuple):
    refuse: bool
    text: str


REFUSED = Verdict(True, "")


def enabled() -> bool:
    return os.environ.get("DMS_ROW_STATE_FIGURES", "").strip() == "1"


def _bare(node: Any) -> Any:
    while isinstance(node, (exp.Alias, exp.Coalesce, exp.Round, exp.Cast, exp.Paren)):
        node = node.this
    return node


def _split(node: Any) -> tuple[str, Any] | None:
    """(the aggregate without its condition, the condition or None)."""

    node = _bare(node)
    if isinstance(node, exp.Filter) and isinstance(node.this, exp.AggFunc):
        return node.this.sql(), node.expression.this
    if not isinstance(node, exp.AggFunc):
        return None
    case = node.this
    if isinstance(case, exp.Case) and case.this is None and len(case.args.get("ifs") or []) == 1:
        other = case.args.get("default")
        if other is None or other.sql() in {"0", "NULL"}:
            plain = node.copy()
            plain.set("this", case.args["ifs"][0].args["true"].copy())
            return plain.sql(), case.args["ifs"][0].this
    return node.sql(), None


def _condition(node: Any) -> str | None:
    """Plain words for one column held against literals, else None."""

    negated = False
    while isinstance(node, (exp.Not, exp.Paren)):
        negated ^= isinstance(node, exp.Not)
        node = node.this
    if isinstance(node, (exp.EQ, exp.NEQ)):
        negated ^= isinstance(node, exp.NEQ)
        column, values = node.this, [node.expression]
    elif isinstance(node, exp.In) and not node.args.get("query"):
        column, values = node.this, list(node.expressions)
    else:
        return None
    while isinstance(column, (exp.Lower, exp.Upper, exp.Trim, exp.Coalesce)):
        column = column.this
    if not isinstance(column, exp.Column):
        return None
    if not values or not all(isinstance(v, exp.Literal) for v in values):
        return None
    said = " or ".join(f"'{v.this}'" for v in values)
    link = "other than " if negated else ""
    return f"only rows with {column.name.replace('_', ' ')} {link}{said}"


def _figure(plain: str) -> str:
    node = sqlglot.parse_one(plain)
    kind = {"Sum": "Total", "Count": "Count of", "Avg": "Average"}.get(
        type(node).__name__, type(node).__name__
    )
    column = node.find(exp.Column)
    return f"{kind} {column.name.replace('_', ' ') if column is not None else 'rows'}"


def _said(value: Any) -> str:
    if value is None:
        return "no rows"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{int(number):,}" if number.is_integer() else f"{number:,.2f}"


def read(sql: str, dialect: str, rows: Sequence[Mapping[str, Any]]) -> Verdict | None:
    """None: no second basis in this SQL. Otherwise the labelled text, or refuse."""

    try:
        tree = sqlglot.parse_one(sql, read=dialect or SERVING_DIALECT)
    except sqlglot.errors.SqlglotError:
        return None
    found = [split for node in tree.find_all(exp.Filter, exp.AggFunc) if (split := _split(node))]
    plain_anywhere = {
        key
        for node in tree.find_all(exp.AggFunc)
        if not isinstance(node.parent, exp.Filter) and (split := _split(node)) and split[1] is None
        for key in [split[0]]
    }
    twins = {key for key, cond in found if cond is not None and key in plain_anywhere}
    if not twins:
        return None
    if not isinstance(tree, exp.Select) or not rows:
        return REFUSED

    columns = list(rows[0])
    if len(columns) != len(tree.expressions):
        return REFUSED
    top = [(columns[i], _split(node)) for i, node in enumerate(tree.expressions)]
    base = {split[0]: name for name, split in top if split and split[1] is None}
    pairs: list[tuple[str, str, str, str]] = []
    for name, split in top:
        if split and split[1] is not None and split[0] in twins:
            words = _condition(split[1])
            if words is None or split[0] not in base:
                return REFUSED
            pairs.append((_figure(split[0]), base[split[0]], name, words))
    if {_figure(key) for key in twins} - {pair[0] for pair in pairs}:
        return REFUSED

    labels = [name for name, split in top if split is None]
    grouped = bool(tree.args.get("group"))
    if (grouped or len(rows) > 1) and (tree.args.get("limit") or not labels):
        # A cut list cannot show whether the leader changes.
        return REFUSED

    lines: list[str] = []
    for row in rows[:ROW_CAP]:
        who = ", ".join(str(row.get(n)) for n in labels)
        for figure, every, part, words in pairs:
            head = f"{who}: " if who else ""
            lines.append(
                f"{head}{figure.lower() if who else figure}, every row: "
                f"{_said(row.get(every))}; {words}: {_said(row.get(part))}."
            )
    if len(rows) > ROW_CAP:
        lines.append(f"Showing the first {ROW_CAP} of {len(rows)}.")
    if labels and len(rows) > 1:
        for figure, every, part, words in pairs:
            best: list[tuple[str, Any]] = []
            for column in (every, part):
                ranked = [
                    r
                    for r in rows
                    if isinstance(r.get(column), (int, float)) or hasattr(r.get(column), "as_tuple")
                ]
                if not ranked:
                    return REFUSED
                top_row = max(ranked, key=itemgetter(column))
                best.append((", ".join(str(top_row.get(n)) for n in labels), top_row[column]))
            lines.append(
                f"Highest on every row: {best[0][0]} ({_said(best[0][1])}). "
                f"Highest counting {words}: {best[1][0]} ({_said(best[1][1])})."
                + (" The leader changes." if best[0][0] != best[1][0] else "")
            )
    return Verdict(False, "\n".join(lines))
