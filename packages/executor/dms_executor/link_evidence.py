"""ONTO-EVIDENCE-01: keys, links and column facts proposed from the landed data.

``DMS_ONTO_EVIDENCE`` defaults off. Only the digit 1 turns it on. Off, this
module is never imported by derive and the catalog is untouched.

On, the derive step hands this module the source catalog and a connection to the
landed rows, and gets back a catalog that says four things apart:

* **keys** - a declared key stays. A table with none gets the column (or pair)
  that the rows show is unique and non-null, and that reads as an identifier.
* **links served** - a declared link stays unless the data argues against it.
  An undeclared one is served only when every child value is in a unique parent
  key, the column is named for that parent, and no other parent fits as well.
* **questions** - everything else is an unverified proposed link or a plain
  sentence for the steward, with the counts that raised it. Nothing here joins.
* **column facts** - date columns (typed, or text that parses as dates), numeric
  columns that could be measures with their unit or currency evidence, columns
  whose values differ only by case or spacing, and personal-data columns.

Names are compared as word pieces (``from_bin_id`` holds ``bin_id``; ``cust``
abbreviates ``customer``). There is no table of business words, no industry
template and no rule about any one dataset.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from dms_executor.link_inclusion import key_family, quote_ident, relation_sql

FLAG = "DMS_ONTO_EVIDENCE"
BASIS = "evidence"
#: Share of a child's distinct values that must be in a parent before it is
#: worth a question. Serving a link needs all of them.
ASK_MIN = 0.9
#: Words that say "this is an identifier", not which one.
_SUFFIX = frozenset({"id", "code", "no", "num", "number", "key", "ref", "nbr", "uid", "uuid"})
_PROVENANCE = frozenset({"_src", "_ingest_id", "_source_file", "_lineage"})
_PIECES = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_NUMERIC = re.compile(
    r"^(TINYINT|SMALLINT|INTEGER|INT|BIGINT|HUGEINT|UBIGINT|UINTEGER|DECIMAL|DOUBLE|FLOAT|REAL)",
    re.IGNORECASE,
)
_CURRENCIES = frozenset(
    (
        "aud bnd cad chf cny eur gbp hkd idr inr jpy krw lkr mmk myr nzd php sgd thb twd usd vnd"
    ).split()
)
_UNIT_PIECES = {
    "kg": "kg",
    "g": "g",
    "km": "km",
    "m": "m",
    "l": "l",
    "ml": "ml",
    "min": "minutes",
    "mins": "minutes",
    "minutes": "minutes",
    "hours": "hours",
    "days": "days",
    "pct": "percent",
    "rm": "MYR",
}
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%Y/%m/%d",
    "%Y-%m-%d %H:%M:%S",
    "%d/%m/%Y %H:%M",
)


def enabled() -> bool:
    return os.environ.get(FLAG, "0").strip() == "1"


# -------------------------------------------------------------------- names
def pieces(name: str) -> tuple[str, ...]:
    out = []
    for raw in _PIECES.findall(str(name)):
        word = raw.lower()
        if len(word) > 3 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 2 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return tuple(out)


def _stem(words: Sequence[str]) -> tuple[str, ...]:
    return tuple(w for w in words if w not in _SUFFIX)


def _same_word(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    return a == b or (len(short) >= 3 and long.startswith(short))


def affinity(column: str, parent_table: str, parent_column: str) -> int:
    """3 the column is named for this key, 2 it shares a word with it, 0 neither."""
    col, pcol = pieces(column), pieces(parent_column)
    table = pieces(parent_table.split(".")[-1])
    stem, pstem = _stem(col), _stem(pcol)
    if not stem:
        return 0
    if (
        "".join(col) == "".join(pcol)
        or stem == table
        or (stem == pstem and stem[-1:] == table[-1:])
    ):
        return 3
    # A key with its own name (visit_id) is matched by that name or the table's
    # last word; only a bare one (id, code) lets any word of the table name count.
    named = (*pstem, table[-1]) if pstem and table else table
    # Only the column's last word says what it points at: the "sales" in sales_rep_id
    # qualifies the rep, and a landed name glues "SalesVisits" into one word.
    if any(_same_word(stem[-1], b) for b in named):
        return 2
    return 0


def reads_as_reference(column: str, parent_table: str, parent_column: str) -> bool:
    """Whether the column is written like a pointer to this key, not a count.

    Read on the last word as written: an identifier word (``cust_id``), the key's
    own name, or the word that names the parent (``from_bin``, ``operating_carrier``).
    ``seats`` (a quantity) and ``coupon_seq`` (an order within) are none of these.
    """
    col = pieces(column)
    last = str(_PIECES.findall(str(column))[-1:] or [""])[2:-2].lower()
    table = pieces(parent_table.split(".")[-1])
    return bool(last) and (
        last in _SUFFIX
        or "".join(col) == "".join(pieces(parent_column))
        or last in (*_stem(pieces(parent_column))[-1:], *table[-1:])
    )


# ------------------------------------------------------------------ profile
def _scalar(con: Any, sql: str) -> int:
    row = con.execute(sql).fetchone()
    return int(row[0] or 0) if row else 0


def profile(con: Any, paths: Sequence[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in paths:
        rel = relation_sql(path)
        try:
            rows = _scalar(con, f"SELECT COUNT(*) FROM {rel}")
            described = con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()
        except Exception:  # noqa: BLE001 - verify() names an unreadable table
            continue
        columns: dict[str, dict[str, Any]] = {}
        for position, row in enumerate(described):
            name, ctype = str(row[0]), str(row[1])
            if name in _PROVENANCE:
                continue
            q = quote_ident(name)
            present, distinct = con.execute(
                f"SELECT COUNT({q}), COUNT(DISTINCT {q}) FROM {rel}"
            ).fetchone()
            columns[name] = {
                "type": ctype,
                "family": key_family(ctype),
                "position": position,
                "nulls": rows - int(present),
                "distinct": int(distinct),
            }
        out[path] = {"rows": rows, "columns": columns}
    return out


def _unique(info: Mapping[str, Any], rows: int) -> bool:
    return rows > 0 and info["nulls"] == 0 and info["distinct"] == rows


def _identifierish(name: str, info: Mapping[str, Any]) -> bool:
    words = pieces(name)
    return info["position"] == 0 or bool(words and words[-1] in _SUFFIX)


def propose_key(con: Any, path: str, table: Mapping[str, Any]) -> list[str]:
    """The column, or pair among the leading columns, the rows show is a key."""
    rows, columns = table["rows"], table["columns"]
    if rows < 1:
        return []
    own = pieces(path.split(".")[-1])

    def rank(name: str) -> tuple[int, int, int, int]:
        stem = _stem(pieces(name))
        named = bool(stem) and any(_same_word(a, b) for a in stem for b in own)
        return (
            0 if named else 1,
            0 if pieces(name)[-1:] and pieces(name)[-1] in _SUFFIX else 1,
            0 if columns[name]["family"] == "int" else 1,
            columns[name]["position"],
        )

    single = [
        n for n, i in columns.items() if i["family"] and _unique(i, rows) and _identifierish(n, i)
    ]
    if single:
        return [min(single, key=rank)]
    lead = [
        n
        for n, i in columns.items()
        if i["position"] < 3 and i["nulls"] == 0 and not _NUMERIC_NOT_KEY.match(i["type"])
    ]
    for i, a in enumerate(lead):
        for b in lead[i + 1 :]:
            sql = (
                f"SELECT COUNT(*) FROM (SELECT DISTINCT {quote_ident(a)}, {quote_ident(b)} "
                f"FROM {relation_sql(path)})"
            )
            if _scalar(con, sql) == rows:
                return [a, b]
    return []


_NUMERIC_NOT_KEY = re.compile(r"^(DECIMAL|DOUBLE|FLOAT|REAL|TIMESTAMP)", re.IGNORECASE)


def _contained(con: Any, child: str, col: str, parent: str, pcol: str, family: str) -> int:
    """Distinct child values present in the parent column."""
    q, p = quote_ident(col), quote_ident(pcol)
    return _scalar(
        con,
        f"SELECT COUNT(*) FROM (SELECT DISTINCT {q} AS v FROM {relation_sql(child)} "
        f"WHERE {q} IS NOT NULL) c WHERE c.v IN (SELECT {p} FROM {relation_sql(parent)} "
        f"WHERE {p} IS NOT NULL)",
    )


def _candidates(
    con: Any, prof: Mapping[str, Any], parents: Sequence[tuple[str, str]], child: str, col: str
) -> list[dict[str, Any]]:
    info = prof[child]["columns"][col]
    if not info["family"] or info["distinct"] < 1:
        return []
    out = []
    for parent, pcol in parents:
        pinfo = prof[parent]["columns"][pcol]
        if (parent, pcol) == (child, col) or pinfo["family"] != info["family"]:
            continue
        aff = affinity(col, parent, pcol)
        if not aff and info["distinct"] > prof[parent]["rows"]:
            continue
        matched = _contained(con, child, col, parent, pcol, info["family"])
        share = matched / info["distinct"]
        part = info["family"] == "text" and share >= 0.2  # may be half of a split column
        if not matched or (not aff and share < 1 and not part):
            continue
        out.append(
            {
                "parent": parent,
                "pcol": pcol,
                "affinity": aff,
                "share": share,
                "matched": matched,
                "total": info["distinct"],
                "cover": info["distinct"] / max(prof[parent]["rows"], 1),
            }
        )
    out.sort(key=lambda c: (c["affinity"], c["share"], c["cover"]), reverse=True)
    return out


def _short(path: str) -> str:
    return path.split(".")[-1]


def _fk(child: str, col: str, parent: str, pcol: str, basis: str) -> dict[str, str]:
    return {
        "name": f"{_short(child)}_{col}_to_{_short(parent)}",
        "from_table": child,
        "from_column": col,
        "to_table": parent,
        "to_column": pcol,
        "basis": basis,
    }


def _proposed(child: str, col: str, cand: Mapping[str, Any], why: str) -> dict[str, Any]:
    name = f"{_short(child)}_{col}_to_{_short(cand['parent'])}"
    return {
        "name": name,
        "from": child,
        "from_columns": [col],
        "to": cand["parent"],
        "to_columns": [cand["pcol"]],
        "cardinality": None,
        "max_fanout": None,
        "status": "unverified",
        "coverage": round(cand["share"], 4),
        "basis": BASIS,
        "violations": [{"check": "needs_steward", "subject": name, "detail": why}],
    }


def _ask_text(child: str, col: str, cand: Mapping[str, Any]) -> str:
    return (
        f"Does {_short(child)}.{col} point to {_short(cand['parent'])}.{cand['pcol']}? "
        f"{cand['matched']} of {cand['total']} different values are found there."
    )


# ------------------------------------------------------------------- enrich
def enrich(catalog: Mapping[str, Any], con: Any) -> dict[str, Any]:
    """The catalog with proven keys and links added and doubtful ones set aside."""
    paths = [str(t["path"]) for t in catalog.get("tables") or []]
    upload = str(catalog.get("source") or "").startswith("upload://")
    old_inferred = set(catalog.get("inferred_keys") or [])
    # A previous round's guesses are measured again, never carried as declarations.
    declared_keys = {
        t: list(k)
        for t, k in (catalog.get("primary_keys") or {}).items()
        if k and not upload and t not in old_inferred
    }
    declared = [dict(f) for f in catalog.get("foreign_keys") or [] if not f.get("basis")]

    prof = profile(con, paths)
    keys: dict[str, list[str]] = {}
    inferred_keys: list[str] = []
    for path, table in prof.items():
        if path in declared_keys:
            keys[path] = declared_keys[path]
            continue
        guess = propose_key(con, path, table)
        if guess:
            keys[path] = guess
            inferred_keys.append(path)

    parents = [
        (t, k[0])
        for t, k in keys.items()
        if len(k) == 1
        and t in prof
        and k[0] in prof[t]["columns"]
        and prof[t]["columns"][k[0]]["family"]
        and _unique(prof[t]["columns"][k[0]], prof[t]["rows"])
    ]
    questions: list[dict[str, str]] = []
    proposed: list[dict[str, Any]] = []
    served: list[dict[str, str]] = []

    def ask(subject: str, text: str) -> None:
        questions.append({"subject": subject, "question": text})

    # 1. Declared links the data argues against are set aside.
    pairs = {(f["from_table"], f["from_column"], f["to_table"], f["to_column"]) for f in declared}
    composite = {
        n for n in [f["name"] for f in declared] if sum(1 for f in declared if f["name"] == n) > 1
    }
    for fk in declared:
        child, col, parent, pcol = (
            fk["from_table"],
            fk["from_column"],
            fk["to_table"],
            fk["to_column"],
        )
        if (
            child not in prof
            or parent not in prof
            or col not in prof[child]["columns"]
            or fk["name"] in composite
        ):
            served.append(fk)
            continue
        own_key = keys.get(child) == [col]
        aff = affinity(col, parent, pcol)
        why = ""
        if own_key and (parent, pcol, child, col) in pairs and keys.get(parent) != [pcol]:
            why = (
                f"it is declared both ways, and {col} is {_short(child)}'s own key, "
                "so this direction reads as backwards"
            )
        elif own_key and aff == 0:
            why = (
                f"{col} is {_short(child)}'s own key and is not named for "
                f"{_short(parent)}; matching numbers alone prove nothing"
            )
        elif aff < 3:
            better = [
                c
                for c in _candidates(con, prof, parents, child, col)
                if c["affinity"] == 3
                and c["share"] >= ASK_MIN
                and c["parent"] != parent
                and (c["parent"], c["pcol"], parent, pcol) not in pairs
            ]
            if better:
                why = (
                    f"{col} is named for {_short(better[0]['parent'])}.{better[0]['pcol']}, "
                    f"which holds {better[0]['matched']} of {better[0]['total']} of its values"
                )
        if not why:
            served.append(fk)
            continue
        proposed.append(
            _proposed(
                child,
                col,
                {"parent": parent, "pcol": pcol, "share": 0.0},
                f"declared, but held back: {why}",
            )
        )
        ask(
            fk["name"],
            f"The source says {_short(child)}.{col} points to {_short(parent)}.{pcol}, "
            f"but {why}. Which is right?",
        )

    # 2. Undeclared links, from the rows.
    taken = {(f["from_table"], f["from_column"]) for f in served}
    for child, table in prof.items():
        for col, info in table["columns"].items():
            if (child, col) in taken or not info["family"]:
                continue
            found = _candidates(con, prof, parents, child, col)
            named = [c for c in found if c["affinity"] >= 2 and c["share"] >= ASK_MIN]
            if not named:
                split = _split_meaning(con, child, col, found)
                if split:
                    ask(f"{_short(child)}.{col}", split)
                elif keys.get(child) != [col]:
                    fits = [c for c in found if c["share"] == 1][:3]
                    # An identifier-shaped column, or text codes that all match a key.
                    worth = (
                        info["position"] > 0
                        and _identifierish(col, info)
                        or (info["family"] == "text" and info["distinct"] >= 3)
                    )
                    if fits and worth:
                        for cand in fits:
                            proposed.append(
                                _proposed(
                                    child, col, cand, "the values fit but the names do not say so"
                                )
                            )
                        where = " or ".join(f"{_short(c['parent'])}.{c['pcol']}" for c in fits)
                        ask(
                            f"{_short(child)}.{col}",
                            f"Every value of {_short(child)}.{col} is also in {where}. Does it "
                            "point there, or is that a coincidence?",
                        )
                continue
            best = named[0]
            rivals = [
                c
                for c in named[1:]
                if c["affinity"] == best["affinity"] and c["share"] >= best["share"]
            ]
            own = keys.get(child) == [col] or _unique(info, table["rows"])
            sure = (
                best["share"] == 1
                and best["parent"] != child
                and reads_as_reference(col, best["parent"], best["pcol"])
                and not rivals
                and info["distinct"] >= 2
                and (not own or (best["affinity"] == 3 and keys.get(child) != [col]))
            )
            if sure:
                served.append(_fk(child, col, best["parent"], best["pcol"], BASIS))
                continue
            if own and keys.get(child) == [col]:
                continue
            why = (
                f"{best['total'] - best['matched']} values have no match"
                if best["share"] < 1
                else "more than one table fits"
                if rivals
                else "it would join the table to itself"
                if best["parent"] == child
                else "the column is not written like a reference"
                if not reads_as_reference(col, best["parent"], best["pcol"])
                else "too few values to tell"
                if info["distinct"] < 2
                else "the column is unique on its own side, so the direction is unclear"
            )
            proposed.append(_proposed(child, col, best, why))
            ask(f"{_short(child)}.{col}", f"{_ask_text(child, col, best)} Note: {why}.")

    for path, table in prof.items():
        for col, info in table["columns"].items():
            words = pieces(col)
            repeats = table["rows"] - info["nulls"] - info["distinct"]
            if (
                info["family"] == "text"
                and words
                and words[-1] in _SUFFIX
                and keys.get(path) != [col]
                and 0 < repeats <= table["rows"] * 0.02
            ):
                ask(
                    f"{_short(path)}.{col}",
                    f"{_short(path)}.{col} looks like an identifier but repeats on {repeats} "
                    "rows. Is that the same thing entered twice?",
                )
        if path not in keys:
            ask(
                _short(path),
                f"What identifies one row of {_short(path)}? No column or leading pair is unique.",
            )

    out = dict(catalog)
    out["primary_keys"] = keys
    out["inferred_keys"] = sorted(inferred_keys)
    out["foreign_keys"] = served
    out["proposed_links"] = proposed
    facts = column_facts(con, prof, keys, served)
    for row in facts["measure_candidates"]:
        if "question" in row:
            ask(f"{_short(row['table'])}.{row['column']}", row.pop("question"))
    out["steward_questions"] = questions
    out["column_facts"] = facts
    return out


def _split_meaning(con: Any, child: str, col: str, found: Sequence[Mapping[str, Any]]) -> str:
    """One column holding two parents' keys: each a part, together nearly all."""
    part = [c for c in found if 0.2 <= c["share"] < ASK_MIN]
    if len(part) < 2:
        return ""
    a, b = part[0], part[1]
    if a["matched"] + b["matched"] < 0.95 * a["total"]:
        return ""
    return (
        f"{_short(child)}.{col} seems to mean two things: {a['matched']} values are "
        f"{_short(a['parent'])}.{a['pcol']} and {b['matched']} are "
        f"{_short(b['parent'])}.{b['pcol']}. Which column says which is which?"
    )


# ------------------------------------------------------------- column facts
def _parses_as_date(value: str) -> bool:
    text = value.strip()
    for fmt in _DATE_FORMATS:
        try:
            datetime.strptime(text, fmt)
            return True
        except ValueError:
            continue
    return False


def column_facts(
    con: Any,
    prof: Mapping[str, Any],
    keys: Mapping[str, list[str]],
    links: Sequence[Mapping[str, str]],
) -> dict[str, list[dict[str, Any]]]:
    """Date columns, measure candidates with unit evidence, spellings, personal data."""
    from dms_core.pii import classify_column

    linked = {(f["from_table"], f["from_column"]) for f in links}
    parents: dict[str, list[str]] = {}
    for f in links:
        parents.setdefault(f["from_table"], []).append(f["to_table"])
    dates: list[dict[str, Any]] = []
    measures: list[dict[str, Any]] = []
    spellings: list[dict[str, Any]] = []
    personal: list[dict[str, Any]] = []
    currency_columns: dict[str, str] = {}
    text_values: dict[tuple[str, str], list[str]] = {}

    for path, table in prof.items():
        rel = relation_sql(path)
        for col, info in table["columns"].items():
            q = quote_ident(col)
            sample = [
                str(r[0])
                for r in con.execute(
                    f"SELECT DISTINCT {q} FROM {rel} WHERE {q} IS NOT NULL ORDER BY 1 LIMIT 200"
                ).fetchall()
            ]
            try:
                # A typed date's digits are not a phone number: judge it by name only.
                typed_date = info["type"].upper().startswith(("DATE", "TIMESTAMP"))
                kind = classify_column(col, [] if typed_date else sample, table=path)
            except Exception:  # noqa: BLE001 - fail closed, as the masker does
                kind = "unknown"
            if kind:
                personal.append({"table": path, "column": col, "kind": str(kind)})
            upper = info["type"].upper()
            if upper.startswith(("DATE", "TIMESTAMP")):
                dates.append({"table": path, "column": col, "stored_as": "date"})
            elif info["family"] == "text" and sample:
                if sum(map(_parses_as_date, sample)) >= 0.95 * len(sample):
                    dates.append({"table": path, "column": col, "stored_as": "text"})
                    continue
                text_values[(path, col)] = sample
                if all(v.strip().lower() in _CURRENCIES and v == v.upper() for v in sample):
                    currency_columns[path] = col
                folded = {" ".join(v.replace("_", " ").split()).casefold() for v in sample}
                if len(folded) < len(set(sample)) <= 50:
                    spellings.append({"table": path, "column": col, "values": sample})

    for path, table in prof.items():
        key = keys.get(path, [])
        for col, info in table["columns"].items():
            words = pieces(col)
            if (
                not _NUMERIC.match(info["type"])
                or col in key
                or (path, col) in linked
                or (words and words[-1] in _SUFFIX)
                or info["distinct"] <= 2
            ):
                continue
            unit, via = "", ""
            for word in words:
                if word in _CURRENCIES:
                    unit = word.upper()
                unit = unit or _UNIT_PIECES.get(word, "")
            money = info["type"].upper().startswith("DECIMAL")
            if not unit and money:
                frontier, seen = [path], {path}
                for _ in range(3):
                    hit = next((t for t in frontier if t in currency_columns), None)
                    if hit:
                        unit, via = "multi", f"{_short(hit)}.{currency_columns[hit]}"
                        break
                    frontier = [p for t in frontier for p in parents.get(t, []) if p not in seen]
                    seen.update(frontier)
            row: dict[str, Any] = {"table": path, "column": col, "unit": unit}
            if money and not unit:
                row["question"] = f"What unit or currency is {_short(path)}.{col} in?"
            if via:
                row["currency_column"] = via
            measures.append(row)
    return {
        "date_columns": dates,
        "measure_candidates": measures,
        "spelling_variants": spellings,
        "personal_columns": personal,
    }
