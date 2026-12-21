"""Value-inclusion foreign-key candidates.

Moved from ``scripts/fde/fde_pipeline.py`` so derive and the FDE profile share
one check. A child column is a candidate when every non-null value sits in one
unique parent column (a single-column integer primary key), the child covers
at least ``COVERAGE_MIN`` of that parent, and the child is not wider than the
parent. Per child column only the best-covered parent is kept. An exact tie
keeps every tied parent. The list is a proposal. Nothing here is a join.

Each row is ``[child, column, parent, parent_column, coverage, fanout]``.
``coverage`` is child distinct / parent rows. ``fanout`` is child non-null
rows / child distinct (mean rows per key).
"""

from __future__ import annotations

import re
from typing import Any

# Same families the FDE profile treated as integer keys.
INTEGER = re.compile(
    r"^(TINYINT|SMALLINT|INTEGER|INT|BIGINT|UBIGINT|UINTEGER)",
    re.IGNORECASE,
)
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# A 1..4 line number fits inside a wider id column. Below this it is not a link.
COVERAGE_MIN = 0.2


def quote_ident(ident: str) -> str:
    return '"' + ident.replace('"', '""') + '"'


def _q(ident: str) -> str:
    return quote_ident(ident)


def relation_sql(name: str) -> str:
    """One or two identifier parts. A bare name stays one quoted identifier."""
    parts = name.split(".")
    if 1 <= len(parts) <= 2 and all(_IDENT.fullmatch(part) for part in parts):
        return ".".join(_q(part) for part in parts)
    return _q(name)


def infer_fk_candidates(
    con: Any,
    prof: dict[str, Any],
    pk: dict[str, list[str]],
    *,
    coverage_min: float = COVERAGE_MIN,
) -> list[list[Any]]:
    """Integer columns contained in another table's single-column integer PK.

    ``coverage_min`` 0 keeps hits the coverage gate would drop, so a caller can
    show them to a model and still refuse them. The default matches the FDE
    profile: below ``COVERAGE_MIN`` never leaves this function.
    """
    parents = {
        t: cols[0]
        for t, cols in pk.items()
        if len(cols) == 1 and t in prof and INTEGER.match(prof[t]["columns"][cols[0]]["type"])
    }
    out: list[list[Any]] = []
    for child, info in prof.items():
        own_pk = pk.get(child, [])
        for col, ci in info["columns"].items():
            if not INTEGER.match(ci["type"]) or ci["distinct"] < 2:
                continue
            if own_pk == [col]:
                continue
            for parent, pcol in parents.items():
                if parent == child:
                    continue
                pn = prof[parent]["rows"]
                if not pn or ci["distinct"] < coverage_min * pn or ci["distinct"] > pn:
                    continue
                if ci.get("min") is not None and ci["min"] < prof[parent]["columns"][pcol].get(
                    "min", 0
                ):
                    continue
                rel_c = relation_sql(child)
                rel_p = relation_sql(parent)
                qc, qp = _q(col), _q(pcol)
                missing = con.execute(
                    f"SELECT COUNT(*) FROM {rel_c} c WHERE c.{qc} IS NOT NULL "
                    "AND NOT EXISTS "
                    f"(SELECT 1 FROM {rel_p} p WHERE p.{qp} = c.{qc})"
                ).fetchone()[0]
                if missing == 0:
                    distinct = int(ci["distinct"])
                    present = int(info["rows"]) - int(ci["nulls"])
                    fanout = round(present / distinct, 3) if distinct else None
                    out.append([child, col, parent, pcol, round(distinct / pn, 3), fanout])
    # Surrogate ids overlap. Per child column keep the parent it covers best.
    # An exact tie stays ambiguous (all kept).
    best: dict[tuple[str, str], float] = {}
    for cand in out:
        best[(cand[0], cand[1])] = max(best.get((cand[0], cand[1]), 0.0), cand[4])
    return [cand for cand in out if cand[4] == best[(cand[0], cand[1])]]


# --------------------------------------------------------------------------
# LINK-INCLUSION-02: any key type, no declared key needed
# --------------------------------------------------------------------------

#: Share of a child's distinct non-null values that must be in the parent key.
CONTAINMENT_MIN = 0.95
_TEXT = re.compile(r"^(VARCHAR|TEXT|STRING|CHAR|BPCHAR)", re.IGNORECASE)
_WIDE_INT = re.compile(
    r"^(TINYINT|SMALLINT|INTEGER|INT|BIGINT|HUGEINT|UBIGINT|UINTEGER|USMALLINT|UTINYINT)",
    re.IGNORECASE,
)


def key_family(column_type: str) -> str | None:
    """``int``, ``text`` or ``uuid``; None for a type that is never a join key here.

    Decimals, floats, booleans, dates and timestamps are not offered as keys:
    a unique float or timestamp is a measurement, not an identity.
    """
    kind = str(column_type or "").strip()
    if _WIDE_INT.match(kind):
        return "int"
    if _TEXT.match(kind):
        return "text"
    if kind.upper() == "UUID":
        return "uuid"
    return None


def profile_keys(con: Any, tables: list[str]) -> dict[str, dict[str, Any]]:
    """Rows, and per key-family column its type family, nulls and distinct count."""
    out: dict[str, dict[str, Any]] = {}
    for table in tables:
        rel = relation_sql(table)
        try:
            rows = int(con.execute(f"SELECT COUNT(*) FROM {rel}").fetchone()[0])
            described = con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
        except Exception:  # noqa: BLE001 - an unreadable table offers no keys
            continue
        columns: dict[str, dict[str, Any]] = {}
        for row in described:
            name, family = str(row[0]), key_family(str(row[1]))
            if family is None or name.startswith("_dms_"):
                continue
            nulls, distinct = con.execute(
                f"SELECT COUNT(*) - COUNT({_q(name)}), COUNT(DISTINCT {_q(name)}) FROM {rel}"
            ).fetchone()
            columns[name] = {"family": family, "nulls": int(nulls), "distinct": int(distinct)}
        out[table] = {"rows": rows, "columns": columns}
    return out


def inclusion_candidates(
    con: Any,
    tables: list[str],
    *,
    containment_min: float = CONTAINMENT_MIN,
    coverage_min: float = COVERAGE_MIN,
) -> list[dict[str, Any]]:
    """Link candidates of any key type, measured, for a model to adjudicate.

    A parent key is any single column that is non-null and unique in its table,
    declared or not, whose type family is ``int``, ``text`` or ``uuid``. A child
    column of the same family is a candidate when at least ``containment_min``
    of its distinct non-null values are in the parent key, it is not wider than
    the parent, and (for ``int`` only) it covers at least ``coverage_min`` of
    the parent's rows. A
    self-reference (a manager id in the employee table) is allowed when the
    columns differ. Per child column only the best-measured parent is kept.

    ``tier`` is ``strong``, or ``uncertain`` when the child column is itself
    its table's unique key and does not cover the whole parent: two surrogate
    id ranges (1..n) contain each other by accident. Names are not read here;
    which candidates are real is the model's call, then DMS re-measures it.
    Every candidate carries ``matched``/``total`` so the reviewer sees the count.
    """
    prof = profile_keys(con, tables)
    keys = [
        (table, col, info["family"])
        for table, tinfo in prof.items()
        for col, info in tinfo["columns"].items()
        if tinfo["rows"] > 0 and info["nulls"] == 0 and info["distinct"] == tinfo["rows"]
    ]
    out: list[dict[str, Any]] = []
    for child, cinfo in prof.items():
        for col, info in cinfo["columns"].items():
            total = info["distinct"]
            if total < 2:
                continue
            own_key = info["nulls"] == 0 and total == cinfo["rows"]
            for parent, pcol, family in keys:
                if family != info["family"] or (parent, pcol) == (child, col):
                    continue
                parent_rows = prof[parent]["rows"]
                if total > parent_rows:
                    continue
                # Small integer ranges sit inside any id column by accident;
                # text and uuid values do not, so the coverage floor is int only.
                if family == "int" and total < coverage_min * parent_rows:
                    continue
                matched = int(
                    con.execute(
                        f"SELECT COUNT(*) FROM (SELECT DISTINCT {_q(col)} AS v "
                        f"FROM {relation_sql(child)} WHERE {_q(col)} IS NOT NULL) c "
                        f"WHERE c.v IN (SELECT {_q(pcol)} FROM {relation_sql(parent)})"
                    ).fetchone()[0]
                )
                if matched < containment_min * total:
                    continue
                out.append(
                    {
                        "child": child,
                        "column": col,
                        "parent": parent,
                        "parent_column": pcol,
                        "key_type": family,
                        "matched": matched,
                        "total": total,
                        "parent_rows": parent_rows,
                        "coverage": round(total / parent_rows, 4),
                        "tier": "uncertain" if own_key and matched != parent_rows else "strong",
                    }
                )
    best: dict[tuple[str, str], tuple[float, float]] = {}
    for cand in out:
        score = (cand["matched"] / cand["total"], cand["coverage"])
        slot = (cand["child"], cand["column"])
        best[slot] = max(best.get(slot, (0.0, 0.0)), score)
    return [
        c
        for c in out
        if (c["matched"] / c["total"], c["coverage"]) == best[(c["child"], c["column"])]
    ]
