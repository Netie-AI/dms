"""STATED-VALUE-01: a value the question states must restrict the SQL, or the ask abstains.

``cortex_client.qualifiers`` knows quoted strings and the demo's own vocabulary. On a
customer table it cannot tell that "in North" is a condition, so model SQL that dropped it
executed and the unfiltered total answered. This check is data-backed and structural:

1. The question is NFKC-folded and every contiguous run of its words is normalised the way
   the stored cells are (DuckDB: format characters dropped, ``strip_accents``, ``lower``,
   ``ß``->``ss``, apostrophes and dots dropped, other separators to one space; ``+ % # &``
   are kept, so ``B+`` is not ``B``; a leading minus stays, so ``-5`` is not ``5``). One
   scan per customer relation finds which runs are stored values of which text or integer
   columns. A run made only of function words counts
   only when written in capitals ("in OR", "grade A"). A run inside a longer stored run is
   covered by it ("North" in "North East").
2. Every column of every relation the SQL reads that stores the value must be restricted,
   in every query scope that reads it: a top-level AND conjunct of
   WHERE, an INNER join's ON, or HAVING on a grouped column, of the form ``col = lit`` or
   ``col IN (...)`` (bare, or under ``lower``/``upper``/``trim``). The conjunct may sit on a
   column joined to it by a bare ``a.col = b.col`` conjunct, or one pass-through scope up.
   The literals must select exactly the stored rows of stated values: every spelling of the
   value (rule 12), nothing else, and an ``IN`` of several values only when the question
   lists them ("North and South"). A value the question excludes ("excluding Alder") needs
   ``<>`` / ``NOT IN`` with the same exactness and no NULL rows dropped.
3. Literals, aliases, labels, ``OR``, ``LIKE``, ANTI/SEMI/outer joins, subqueries, column
   alias lists, reads outside any scope (``SUMMARIZE``) and comments never count. A value
   stored only in a relation the SQL does not read abstains, unless it names a relation or
   catalog column the SQL reads. A value every row of a read relation holds needs no filter,
   unless a filter of the SQL names that column.
4. Otherwise the ask abstains ``unhonored_qualifier:named_filter=<stored value>``. A cap
   hit, a lake we cannot read or SQL we cannot analyse abstains ``named_filter=unchecked``
   or ``named_filter=unparsed``. A false refusal is safe. A stated value the SQL ignores is a
   confident wrong figure.

Only customer relations are probed (non-demo; the granted ones when ``grantable`` is given,
plus any the SQL reads); the demo tables keep their own guard. Known gaps: scripts written
without spaces (CJK) form one token; full-width characters inside stored cells are not
folded; an all-lowercase function-word value ("status in") is not probed.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import sqlglot
from cortex_client.qualifiers import KIND_NAMED_FILTER, qualifier_reason
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from dms_executor.bronze import quote_ident
from dms_executor.demo_warehouse import DEMO_TABLES, SERVING_DIALECT, connect_serving

_MAX_WORDS = 64
_MAX_TABLES = 256
_MAX_COLUMNS = 4096
_MAX_PASS_THROUGH = 4
_PROBED_TYPES = ("VARCHAR", "TEXT", "STRING", "CHAR", "ENUM", "INT")
_UNPROBED_TYPES = ("[", "STRUCT", "MAP", "UNION", "INTERVAL")
_DEMO = frozenset((*DEMO_TABLES, "meta"))
_WRAPPERS: dict[type[exp.Expression], str] = {
    exp.Lower: "lower",
    exp.Upper: "upper",
    exp.Trim: "trim",
}
_SEP = r"[\s\p{Z},;:!?\"“”()\[\]{}/\\_|·•…–—-]+"

#: Words that never state a value unless written in capitals. "i" is the pronoun.
_FUNCTION_WORDS = frozenset(
    "a an the of in on at for to from by with and or not is are was were be been what which "
    "who how many much do does did show me tell give list find get all any each every per "
    "total sum count number average avg mean min max minimum maximum highest lowest top "
    "there their this that these those than over under between i".split()
)
#: Words that may sit between the members of a stated list ("North and the South").
_CONNECTORS = frozenset({"and", "or", "&", "vs", "versus", "plus", "the"})
_NEGATORS = frozenset(
    "excluding except without ignoring ignore exclude excludes omitting omit minus besides "
    "not nor non excl".split()
)
_NEGATOR_PAIRS = frozenset(
    {("other", "than"), ("apart", "from"), ("aside", "from"), ("leaving", "out"), ("leave", "out")}
)
_RANK_WORDS = frozenset(
    "top bottom first last largest smallest biggest highest lowest best worst greatest most "
    "least".split()
)
_TIME_UNITS = frozenset(
    "day days week weeks month months quarter quarters year years hour hours minute minutes".split()
)
_SQLITE_SUFFIXES = {".sqlite", ".db", ".sqlite3"}


def _norm_sql(expr: str) -> str:
    """The one normalisation, applied in DuckDB to question words and cells alike."""
    return (
        "trim(regexp_replace(regexp_replace(replace(lower(strip_accents(regexp_replace("
        "regexp_replace("
        f"CAST({expr} AS VARCHAR), '\\p{{Cf}}', '', 'g'), '(^|\\s)-(\\p{{N}})', '\\1~\\2', 'g'))), "
        f"'ß', 'ss'), '[''‘’`´.]', '', 'g'), '{_SEP}', ' ', 'g'))"
    )


@dataclass(frozen=True)
class _Hit:
    rel: tuple[str, str]  # (schema, name), lower case
    sql_rel: str  # quoted relation for probing
    col: str
    value: str  # normalised
    stored: str  # one stored cell, as the abstain names it


@dataclass
class _Question:
    words: list[str]
    spans: dict[str, list[tuple[int, int]]] = field(default_factory=dict)

    def first(self, value: str) -> tuple[int, int]:
        return min(self.spans[value])


def _question(con: Any, question: str) -> _Question | None:
    raw = unicodedata.normalize("NFKC", question or "").split()
    if len(raw) > _MAX_WORDS:
        return None
    if not raw:
        return _Question([])
    row = con.execute(
        f"SELECT list_transform(?::VARCHAR[], lambda t: {_norm_sql('t')})", [raw]
    ).fetchone()
    words: list[str] = []
    marked: list[bool] = []
    for i, (orig, normed) in enumerate(zip(raw, row[0] if row else [], strict=True)):
        letters = [ch for ch in orig if ch.isalpha()]
        caps = bool(letters) and (
            all(ch.isupper() for ch in letters) or (i > 0 and letters[0].isupper())
        )
        for w in str(normed or "").split():
            words.append(w)
            marked.append(caps and w != "i")
    if len(words) > _MAX_WORDS:
        return None
    q = _Question(words)
    for i in range(len(words)):
        for j in range(i + 1, len(words) + 1):
            if all(w in _FUNCTION_WORDS for w in words[i:j]) and not all(marked[i:j]):
                continue
            q.spans.setdefault(" ".join(words[i:j]), []).append((i, j))
    return q


def _covered(value: str, q: _Question, stored: set[str]) -> bool:
    """Every occurrence of the value sits inside a longer stored run of the question."""
    longer = [s for p in stored if p != value for s in q.spans[p]]
    return all(
        any(a <= s and e <= b and (b - a) > (e - s) for a, b in longer) for s, e in q.spans[value]
    )


def _polarity(values: set[str], q: _Question) -> dict[str, str]:
    """``pos``, ``neg`` or ``mixed`` per value; a list after an excluder is excluded too."""
    occ = sorted((s, e) for v in values for s, e in q.spans[v])
    neg_at: dict[tuple[int, int], bool] = {}
    prev: tuple[int, int] | None = None
    for s, e in occ:
        window = q.words[max(0, s - 3) : s]
        neg = any(w in _NEGATORS for w in window) or any(
            pair in _NEGATOR_PAIRS for pair in zip(window, window[1:], strict=False)
        )
        if not neg and prev is not None and prev[1] <= s and neg_at[prev]:
            neg = all(w in _CONNECTORS for w in q.words[prev[1] : s])
        neg_at[(s, e)] = neg
        prev = (s, e)
    out: dict[str, str] = {}
    for v in values:
        flags = {neg_at[sp] for sp in q.spans[v]}
        out[v] = "mixed" if len(flags) > 1 else ("neg" if flags == {True} else "pos")
    return out


def _listed(values: set[str], q: _Question) -> bool:
    """The question names the values as one list: only connectors between them."""
    occ = sorted(q.first(v) for v in values)
    return all(
        e1 <= s2 and all(w in _CONNECTORS for w in q.words[e1:s2])
        for (_s1, e1), (s2, _e2) in zip(occ, occ[1:], strict=False)
    )


def _key(t: exp.Table) -> tuple[str, str]:
    return ((t.db or "main").lower(), (t.name or "").lower())


def _relations(
    con: Any, sql_read: set[tuple[str, str]], grantable: Iterable[str] | None
) -> dict[tuple[str, str], str]:
    """Customer relations to probe: (schema, name) -> quoted name."""
    rows = con.execute(
        "SELECT schema_name, table_name FROM duckdb_tables() "
        "WHERE database_name = current_database() AND NOT internal "
        "UNION SELECT schema_name, view_name FROM duckdb_views() "
        "WHERE database_name = current_database() AND NOT internal"
    ).fetchall()
    granted = None if grantable is None else {g.lower() for g in grantable}
    out: dict[tuple[str, str], str] = {}
    for schema, name in rows:
        key = (str(schema).lower(), str(name).lower())
        if key[1] in _DEMO or key[1].startswith("_"):
            continue
        if (
            key in sql_read
            or granted is None
            or f"{key[0]}.{key[1]}" in granted
            or key[1] in granted
        ):
            out[key] = f"{quote_ident(str(schema))}.{quote_ident(str(name))}"
    return out


def _probe(
    con: Any, rels: dict[tuple[str, str], str], phrases: list[str]
) -> tuple[list[_Hit], dict[tuple[str, str], set[str]]] | None:
    """Stored-value hits, and every relation's column names. None when a cap is hit."""
    if len(rels) > _MAX_TABLES:
        return None
    hits: list[_Hit] = []
    columns: dict[tuple[str, str], set[str]] = {}
    total = 0
    for key, rel in sorted(rels.items()):
        described = con.execute(f"DESCRIBE {rel}").fetchall()
        columns[key] = {str(r[0]).lower() for r in described}
        cols = [
            str(r[0])
            for r in described
            if any(t in str(r[1]).upper() for t in _PROBED_TYPES)
            and not any(t in str(r[1]).upper() for t in _UNPROBED_TYPES)
            and not str(r[0]).startswith("_")
        ]
        total += len(cols)
        if total > _MAX_COLUMNS:
            return None
        if not cols or not phrases:
            continue
        union = " UNION ALL ".join(
            f"SELECT {i} AS c, {_norm_sql(quote_ident(c))} AS v, "
            f"CAST({quote_ident(c)} AS VARCHAR) AS raw FROM {rel}"
            for i, c in enumerate(cols)
        )
        found = con.execute(
            "WITH cand AS (SELECT unnest(?::VARCHAR[]) AS v) "
            f"SELECT c, v, min(raw) FROM ({union}) u WHERE v IN (SELECT v FROM cand) "
            "GROUP BY c, v",
            [phrases],
        ).fetchall()
        hits += [_Hit(key, rel, cols[int(c)], str(v), str(raw)) for c, v, raw in found]
    return hits, columns


def _conjuncts(cond: exp.Expression | None) -> list[exp.Expression]:
    if cond is None:
        return []
    while isinstance(cond, exp.Paren):
        cond = cond.this
    if isinstance(cond, exp.And):
        return [c for part in cond.flatten() for c in _conjuncts(part)]
    return [cond]


def _unwrap(node: exp.Expression) -> tuple[exp.Column, list[str]] | None:
    """The column under ``lower``/``upper``/``trim`` wrappers, outermost wrapper first."""
    wrappers: list[str] = []
    while True:
        while isinstance(node, exp.Paren):
            node = node.this
        if isinstance(node, exp.Column):
            return node, wrappers
        fn = _WRAPPERS.get(type(node))
        if fn is None or any(k != "this" and v for k, v in node.args.items()):
            return None
        wrappers.append(fn)
        node = node.this


def _ref(col: exp.Column, scope: Scope) -> tuple[str, str] | None:
    """(source alias, column) a column reference names, when it is plain to see."""
    if col.table:
        return col.table.lower(), col.name.lower()
    tables = [a for a, s in scope.sources.items() if isinstance(s, exp.Table)]
    if len(scope.sources) == 1 and tables:
        return tables[0].lower(), col.name.lower()
    return None


def _restrictions(scope: Scope) -> list[exp.Expression]:
    """Top-level AND conjuncts of WHERE, INNER-join ON, and HAVING on grouped columns."""
    sel = scope.expression
    where = sel.args.get("where")
    out = _conjuncts(where.this if where else None)
    for join in sel.args.get("joins") or []:
        if not join.side and (join.kind or "INNER").upper() == "INNER":
            out += _conjuncts(join.args.get("on"))
    having = sel.args.get("having")
    group = sel.args.get("group")
    grouped = {
        c.name.lower() for c in (group.expressions if group else []) if isinstance(c, exp.Column)
    }
    for conj in _conjuncts(having.this if having else None):
        if {c.name.lower() for c in conj.find_all(exp.Column)} <= grouped:
            out.append(conj)
    return out


def _joined_to(
    scope: Scope, conjs: list[exp.Expression], start: tuple[str, str]
) -> set[tuple[str, str]]:
    """Columns a bare ``a.x = b.y`` conjunct chain makes equal to ``start``."""
    edges: list[tuple[tuple[str, str], tuple[str, str]]] = []
    for conj in conjs:
        if (
            isinstance(conj, exp.EQ)
            and isinstance(conj.this, exp.Column)
            and isinstance(conj.expression, exp.Column)
        ):
            a, b = _ref(conj.this, scope), _ref(conj.expression, scope)
            if a and b:
                edges.append((a, b))
    seen = {start}
    grew = True
    while grew:
        grew = False
        for a, b in edges:
            for x, y in ((a, b), (b, a)):
                if x in seen and y not in seen:
                    seen.add(y)
                    grew = True
    return seen


def _literals(nodes: list[exp.Expression]) -> list[str] | None:
    if not nodes or not all(isinstance(n, exp.Literal) for n in nodes):
        return None
    return [n.sql(dialect=SERVING_DIALECT) for n in nodes]


def _filter_shape(conj: exp.Expression, polarity: str) -> tuple[exp.Expression, list[str]] | None:
    """(column side, literal SQL) for ``col = lit`` / ``IN`` or, excluded, ``<>`` / ``NOT IN``."""
    if polarity == "neg" and isinstance(conj, exp.Not):
        inner = conj.this
        while isinstance(inner, exp.Paren):
            inner = inner.this
        return _filter_shape(inner, "pos") if isinstance(inner, exp.In) else None
    pair = exp.EQ if polarity == "pos" else exp.NEQ
    if isinstance(conj, pair):
        for side, other in ((conj.this, conj.expression), (conj.expression, conj.this)):
            lits = _literals([other])
            if lits and not isinstance(side, exp.Literal):
                return side, lits
    if polarity == "pos" and isinstance(conj, exp.In):
        if conj.args.get("query") or conj.args.get("unnest") or conj.args.get("field"):
            return None
        lits = _literals(list(conj.expressions))
        if lits:
            return conj.this, lits
    return None


def _pass_through(scope: Scope, name: str) -> str | None:
    """The output name of column ``name`` when the scope only selects rows from one source."""
    sel = scope.expression
    if not isinstance(sel, exp.Select) or len(scope.sources) != 1:
        return None
    for arg in ("group", "having", "limit", "offset", "distinct", "qualify", "joins", "laterals"):
        if sel.args.get(arg):
            return None
    if any(p.find(exp.AggFunc, exp.Window) for p in sel.expressions):
        return None
    out: list[str] = []
    for p in sel.expressions:
        target = p.this if isinstance(p, exp.Alias) else p
        if isinstance(p, exp.Star) or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star)):
            out.append(name)
        elif isinstance(target, exp.Column) and target.name.lower() == name.lower():
            out.append(p.alias_or_name)
        elif p.alias_or_name.lower() == name.lower():
            return None  # another expression takes the column's name
    names = {o.lower() for o in out}
    return out[0] if len(names) == 1 else None


def _parents(scopes: list[Scope]) -> dict[int, list[tuple[Scope, str]]]:
    out: dict[int, list[tuple[Scope, str]]] = {}
    for scope in scopes:
        for alias, src in scope.sources.items():
            if isinstance(src, Scope):
                out.setdefault(id(src.expression), []).append((scope, alias))
    return out


@dataclass
class _Check:
    con: Any
    scopes: list[Scope]
    roots: list[exp.Expression]
    q: _Question
    allowed: dict[tuple[tuple[str, str], str, str], set[str]]  # (rel, col, polarity) -> values
    parents: dict[int, list[tuple[Scope, str]]]

    def exact(self, hit: _Hit, expr_sql: str, lits: list[str], polarity: str) -> bool:
        """The literals select every stored row of the value and only stated values."""
        n = _norm_sql(quote_ident(hit.col))
        inside = f"coalesce(e IN ({', '.join(lits)}), false)"
        row = self.con.execute(
            f"SELECT count(*) FILTER (WHERE n = ? AND NOT {inside}), "
            f"list(DISTINCT n) FILTER (WHERE {inside}), count(*) FILTER (WHERE e IS NULL) "
            f"FROM (SELECT {n} AS n, {expr_sql} AS e FROM {hit.sql_rel})",
            [hit.value],
        ).fetchone()
        if row is None:
            return False
        missing, selected, nulls = row[0], set(row[1] or []), row[2]
        allowed = self.allowed.get((hit.rel, hit.col, polarity), set())
        if missing or hit.value not in selected or not selected <= allowed:
            return False
        if polarity == "neg" and nulls:
            return False
        return len(selected) == 1 or _listed(selected, self.q)

    def restricts(self, scope: Scope, alias: str, name: str, hit: _Hit, polarity: str) -> bool:
        if not isinstance(scope.expression, exp.Select):
            return False
        conjs = _restrictions(scope)
        target = (alias.lower(), name.lower())
        joined = _joined_to(scope, conjs, target)
        for conj in conjs:
            shape = _filter_shape(conj, polarity)
            got = _unwrap(shape[0]) if shape else None
            if shape is None or got is None:
                continue
            col, wrappers = got
            ref = _ref(col, scope)
            if ref is None and not col.table and col.name.lower() == target[1]:
                ref = target
            if ref == target:
                expr_sql = quote_ident(hit.col)
                for fn in reversed(wrappers):
                    expr_sql = f"{fn}({expr_sql})"
            elif ref in joined and not wrappers:
                expr_sql = quote_ident(hit.col)
            else:
                continue
            if self.exact(hit, expr_sql, shape[1], polarity):
                return True
        return False

    def honoured_from(
        self, scope: Scope, alias: str, name: str, hit: _Hit, polarity: str, depth: int = 0
    ) -> bool:
        if self.restricts(scope, alias, name, hit, polarity):
            return True
        out = _pass_through(scope, name)
        parents = self.parents.get(id(scope.expression), [])
        if out is None or not parents or depth >= _MAX_PASS_THROUGH:
            return False
        return all(
            self.honoured_from(p, palias, out, hit, polarity, depth + 1) for p, palias in parents
        )

    def honoured(self, hit: _Hit, polarity: str) -> bool:
        """Every scope that reads the hit's relation restricts it, and no read hides outside."""
        readers = [
            (scope, alias, src)
            for scope in self.scopes
            for alias, src in scope.sources.items()
            if isinstance(src, exp.Table) and _key(src) == hit.rel
        ]
        in_tree = {id(t) for r in self.roots for t in r.find_all(exp.Table) if _key(t) == hit.rel}
        if not readers or {id(src) for _s, _a, src in readers} != in_tree:
            return False
        for scope, alias, src in readers:
            alias_node = src.args.get("alias")
            if alias_node is not None and alias_node.columns:
                return False
            if not self.honoured_from(scope, alias, hit.col, hit, polarity):
                return False
        return True


def _every_row_holds(con: Any, hit: _Hit) -> bool:
    """The column holds the stated value on every row (no NULLs): a filter changes nothing."""
    row = con.execute(
        f"SELECT count(*) FILTER (WHERE {_norm_sql(quote_ident(hit.col))} IS DISTINCT FROM ?) "
        f"FROM {hit.sql_rel}",
        [hit.value],
    ).fetchone()
    return row is not None and row[0] == 0


def _limits(roots: list[exp.Expression]) -> set[str]:
    return {
        str(lim.expression.this)
        for r in roots
        for lim in r.find_all(exp.Limit)
        if isinstance(lim.expression, exp.Literal) and not lim.expression.is_string
    }


def _not_a_value(value: str, q: _Question, limits: set[str]) -> bool:
    """A number that is the ranking cut ("top 5" with LIMIT 5) or a time window ("3 months")."""
    if not value.isdigit():
        return False
    for s, e in q.spans[value]:
        before = q.words[s - 1] if s > 0 else ""
        after = q.words[e] if e < len(q.words) else ""
        ranked = (before in _RANK_WORDS or after in _RANK_WORDS) and value in limits
        if not (ranked or after in _TIME_UNITS):
            return False
    return True


def dropped_stated_value_reason(
    question: str,
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
) -> str | None:
    """``unhonored_qualifier:named_filter=<value>`` when the SQL leaves a stated value open."""
    if warehouse is None or not Path(warehouse).is_file():
        return None
    try:
        roots = [r for r in sqlglot.parse(sql, read=SERVING_DIALECT) if r is not None]
        scopes = [s for r in roots for s in traverse_scope(r)]
    except Exception:  # noqa: BLE001 - SQL we cannot analyse proves nothing about its filters
        return qualifier_reason(KIND_NAMED_FILTER, "unparsed")
    if not roots or not scopes:
        return qualifier_reason(KIND_NAMED_FILTER, "unparsed")
    sql_read = {_key(t) for r in roots for t in r.find_all(exp.Table)}
    con = connect_serving(Path(warehouse))
    try:
        rels = _relations(con, sql_read, grantable)
        if not rels:
            return None
        q = _question(con, question)
        if q is None:
            return qualifier_reason(KIND_NAMED_FILTER, "unchecked")
        probed = _probe(con, rels, list(q.spans))
        if probed is None:
            return qualifier_reason(KIND_NAMED_FILTER, "unchecked")
        hits, columns = probed
        stored = {h.value for h in hits}
        stated = {v for v in stored if not _covered(v, q, stored)}
        polarity = _polarity(stated, q)
        allowed: dict[tuple[tuple[str, str], str, str], set[str]] = {}
        for h in hits:
            if h.value in stated:
                allowed.setdefault((h.rel, h.col, polarity[h.value]), set()).add(h.value)
        check = _Check(con, scopes, roots, q, allowed, _parents(scopes))
        read = sql_read & set(rels)
        idents = {n for k in read for n in (k[1], k[1].removeprefix("bronze_"), *columns[k])}
        limits = _limits(roots)
        # Columns some filter of the SQL names: there the filter's own rows decide (rule 12).
        filtered = {
            c.name.lower()
            for sc in scopes
            if isinstance(sc.expression, exp.Select)
            for conj in _restrictions(sc)
            for c in conj.find_all(exp.Column)
        }
        for value in sorted(stated, key=lambda v: (-len(v.split()), v)):
            at = [h for h in hits if h.value == value]
            pol = polarity[value]
            read_rels = {h.rel for h in at if h.rel in read}
            if pol == "mixed":
                pass
            elif _not_a_value(value, q, limits):
                continue
            elif read_rels:
                # Every column of a read relation that stores the value restricts it: a value
                # two columns hold ("North" as a name and a region) is ambiguous otherwise.
                if all(
                    (pol == "pos" and h.col.lower() not in filtered and _every_row_holds(con, h))
                    or check.honoured(h, pol)
                    for h in at
                    if h.rel in read_rels
                ):
                    continue
            elif " " not in value and (
                value in idents or value.removesuffix("s") in idents or f"{value}s" in idents
            ):
                # A word naming a relation or catalog column the SQL reads, stored only in
                # relations it does not read, is the question's subject, not a condition.
                continue
            return qualifier_reason(KIND_NAMED_FILTER, min(h.stored for h in at))
    except Exception:  # noqa: BLE001 - a lake we cannot read cannot vouch for the filters
        return qualifier_reason(KIND_NAMED_FILTER, "unchecked")
    finally:
        con.close()
    return None


# --- IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110, dms#876): a filter value must exist ---------

#: The reason head. Its body is the customer sentence (``gen_path_refuse``).
REASON_VALUE_NOT_FOUND = "value_not_found"
#: VALUE-VARIANT-SPLIT-01 (F-TBD-116, dms#893): the filter selects some spellings of a
#: stored value but not the others (``'MY'`` beside ``'MY '`` and ``'my'``).
REASON_VALUE_SPLIT = "value_split"

#: Runs of space, ``_`` or ``-`` with a letter or digit on both sides.
_FOLD_SEP = re.compile(r"(?<=[^\W_])[ _-]+(?=[^\W_])")


def fold_key(value: str) -> str:
    """The spelling key F-TBD-115 and F-TBD-116 share: lower case, outer whitespace
    trimmed, inner runs of space, ``_`` or ``-`` between two letters or digits removed.

    ``IN_TRANSIT`` and ``In Transit`` are ``intransit``; ``MY `` and ``my`` are ``my``;
    ``A-`` stays ``a-`` (not ``a``), ``B+`` stays ``b+`` and ``-5`` stays ``-5``.
    """
    return _FOLD_SEP.sub("", str(value).strip().lower())


#: Columns wider than this are not indexed for spellings (not checked, as today).
_SPELLINGS_INDEXED = 50_000
#: VALUE-FLAG-SPELLINGS-01 (F-TBD-120, dms#897): a flag column stores this many distinct
#: values or fewer.
_FLAG_VALUES_MAX = 40
#: The class key prefix of a flag column's meaning (``flag:false``). ``:`` survives
#: ``fold_key``, so no spelling key can equal it.
FLAG_KEY = "flag:"
_COLLISIONS: dict[tuple[str, int, int, str, str], dict[str, tuple[str, ...]]] = {}
_COLLISIONS_MAX = 2048


def _flag_classes(rows: list[tuple[Any, Any]]) -> dict[str, set[str]] | None:
    """F-TBD-120: a flag column's classes by meaning (``flag:false``, ``flag:true``), or None.

    A flag column is one whose every distinct stored value has a non-NULL
    ``TRY_CAST(value AS BOOLEAN)``, with ``_FLAG_VALUES_MAX`` values or fewer. The test is
    the engine's own cast (``N``, ``No``, ``false``, ``0`` are false), not a word list. A
    column that also stores ``pending``, ``''`` or ``2`` is not one. Two spellings of one
    ``fold_key`` that cast apart keep the column on the spelling rules alone.
    """
    if not rows or len(rows) > _FLAG_VALUES_MAX or any(b is None for _v, b in rows):
        return None
    meaning: dict[str, bool] = {}
    for value, cast in rows:
        if meaning.setdefault(fold_key(str(value)), bool(cast)) != bool(cast):
            return None
    classes: dict[str, set[str]] = {}
    for value, cast in rows:
        classes.setdefault(f"{FLAG_KEY}{str(bool(cast)).lower()}", set()).add(str(value))
    return classes


def _collisions(con: Any, warehouse: Path, rel: str, ident: str) -> dict[str, tuple[str, ...]]:
    """Keys with two or more stored spellings in one column, per lake file state.

    A key is a ``fold_key``. On a flag column (``_flag_classes``) it is the meaning the
    engine casts each value to, computed in the same pass: ``N``, ``No`` and ``false``
    are one class there.
    """
    st = Path(warehouse).stat()
    key = (str(Path(warehouse).resolve()), st.st_mtime_ns, st.st_size, rel, ident)
    hit = _COLLISIONS.get(key)
    if hit is not None:
        return hit
    text = f"CAST({ident} AS VARCHAR)"
    if isinstance(con, sqlite3.Connection):
        values = [
            value
            for (value,) in con.execute(
                f"SELECT DISTINCT {text} FROM {rel} "
                f"WHERE {ident} IS NOT NULL LIMIT {_SPELLINGS_INDEXED + 1}"
            ).fetchall()
        ]
        rows = _bool_casts(values)
    else:
        rows = con.execute(
            f"SELECT DISTINCT {text}, TRY_CAST({text} AS BOOLEAN) FROM {rel} "
            f"WHERE {ident} IS NOT NULL LIMIT {_SPELLINGS_INDEXED + 1}"
        ).fetchall()
    classes: dict[str, set[str]] = {}
    if len(rows) <= _SPELLINGS_INDEXED:
        flags = _flag_classes(rows)
        if flags is not None:
            classes = flags
        else:
            for value, _cast in rows:
                classes.setdefault(fold_key(str(value)), set()).add(str(value))
    out = {k: tuple(sorted(v)) for k, v in classes.items() if len(v) > 1}
    if len(_COLLISIONS) >= _COLLISIONS_MAX:
        _COLLISIONS.clear()
    _COLLISIONS[key] = out
    return out


def _bool_casts(values: Sequence[Any]) -> list[tuple[Any, Any]]:
    """``(value, TRY_CAST AS BOOLEAN)`` from in-memory DuckDB, same as the lake path.

    SQLite ``CAST AS BOOLEAN`` is a different function; using it here would let a
    flag column pass on sqlite and split on DuckDB (F-TBD-120).
    """
    import duckdb

    texts = [None if v is None else str(v) for v in values]
    if not texts:
        return []
    duck = duckdb.connect(":memory:")
    try:
        return list(
            duck.execute(
                "SELECT v, TRY_CAST(v AS BOOLEAN) FROM (SELECT unnest(?::VARCHAR[]) AS v)",
                [texts],
            ).fetchall()
        )
    finally:
        duck.close()


def _quoted(values: Iterable[str]) -> str:
    """``'MY'``, ``'MY '`` and ``'my'``: quotes keep a trailing space visible."""
    items = [f"'{v}'" for v in values]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]
#: Stored values the sentence lists, the ``value_link`` cap.
_VALUES_SHOWN = 40
_STRING_TYPES = ("VARCHAR", "TEXT", "STRING", "CHAR", "ENUM")
_LAKE_ALIAS = "warehouse_"


@dataclass(frozen=True)
class FilterMiss:
    """One string filter that matches no row (``pos``) or removes no row (``neg``)."""

    relation: str
    column: str
    polarity: str
    shown: tuple[str, ...]
    hidden: int
    #: True when the miss is one value among others: an IN member, an OR branch, a
    #: CASE WHEN or a FILTER clause. The figure is then not empty, only wrong.
    part: bool = False
    #: The written value, when ``part`` and the mask leaves it raw. Doubt: None.
    value: str | None = None
    #: ``miss`` (no row) or ``split`` (F-TBD-116: some spellings of a value, not all).
    kind: str = "miss"
    #: A split's spellings the filter selects and the ones it leaves out. Both empty when
    #: the mask withholds any of them; ``spellings`` then counts the class.
    selected: tuple[str, ...] = ()
    others: tuple[str, ...] = ()
    spellings: int = 0
    #: F-TBD-120: ``false`` or ``true`` when the split class is a flag column's meaning
    #: (``N``, ``No``, ``false``, ``0``), else None.
    meaning: str | None = None

    @property
    def reason_head(self) -> str:
        return REASON_VALUE_SPLIT if self.kind == "split" else REASON_VALUE_NOT_FOUND

    def _listing(self) -> str:
        if self.shown:
            listed = ", ".join(self.shown)
            more = f" ({self.hidden} more not shown)" if self.hidden else ""
            return f" Stored values of {self.column}: {listed}{more}."
        if self.hidden:
            return f" Its {self.hidden} stored values are not shown here."
        return ""

    def _flag_sentence(self) -> str:
        where = f"{self.relation}.{self.column}"
        means = f"mean {self.meaning}"
        verb_head = "exclusion" if self.polarity == "neg" else "filter"
        act = "removes" if self.polarity == "neg" else "selects"
        if self.selected and self.others:
            chosen, rest = _quoted(self.selected), _quoted(self.others)
            verb = "is" if len(self.others) == 1 else "are"
            left = "still counted" if self.polarity == "neg" else "not counted"
            head = (
                f"The {verb_head} on {where} {act} only {chosen} of the stored values that "
                f"{means}; {rest} {verb} {left}."
            )
            only = chosen
        else:
            head = (
                f"The {verb_head} on {where} {act} only some of the {self.spellings} stored "
                f"values that {means}."
            )
            only = "the one written"
        ask = (
            f" Count every value that means {self.meaning}, or only {only}? "
            "No figure was returned."
        )
        return head + self._listing() + ask

    def _split_sentence(self) -> str:
        if self.meaning is not None:
            return self._flag_sentence()
        where = f"{self.relation}.{self.column}"
        if self.selected and self.others:
            chosen, rest = _quoted(self.selected), _quoted(self.others)
            verb = "is" if len(self.others) == 1 else "are"
            if self.polarity == "neg":
                head = (
                    f"The exclusion on {where} removes only {chosen} of the spellings stored "
                    f"for one value; {rest} {verb} still counted."
                )
            else:
                head = (
                    f"The filter on {where} selects only {chosen} of the spellings stored "
                    f"for one value; {rest} {verb} not counted."
                )
            ask = f" Count all spellings, or only {chosen}? No figure was returned."
        else:
            n = self.spellings
            if self.polarity == "neg":
                head = (
                    f"The exclusion on {where} removes only some of the {n} spellings stored "
                    "for one value."
                )
            else:
                head = (
                    f"The filter on {where} selects only some of the {n} spellings stored "
                    "for one value."
                )
            ask = " Count all spellings, or only the one written? No figure was returned."
        return head + self._listing() + ask

    def sentence(self) -> str:
        if self.kind == "split":
            return self._split_sentence()
        where = f"{self.relation}.{self.column}"
        if self.part:
            which = f"'{self.value}'" if self.value is not None else "one of its values"
            if self.polarity == "neg":
                head = (
                    f"The exclusion on {where} removes no row for {which}, "
                    "so it excludes nothing as written."
                )
            else:
                head = (
                    f"The filter on {where} matches no row for {which}, "
                    "so the figure would leave out what you asked for."
                )
        elif self.polarity == "neg":
            head = f"The exclusion on {where} removes no row, so it excludes nothing as written."
        else:
            head = f"The filter on {where} matches no row, so any figure from it would be empty."
        return head + self._listing() + " Which value did you mean? No figure was returned."


def _string_conjunct(
    conj: exp.Expression,
) -> tuple[exp.Expression, exp.Column, str] | None:
    """(positive form, the one column, polarity) of a string filter, else None.

    ``=``, ``IN``, ``LIKE`` and ``ILIKE`` against string literals, positive or negated
    (``<>``, ``NOT IN``, ``NOT LIKE``), over one column under any scalar wrapper.
    """
    polarity = "pos"
    node = conj
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Not):
        polarity = "neg"
        node = node.this
        while isinstance(node, exp.Paren):
            node = node.this
    if isinstance(node, exp.NEQ):
        if polarity == "neg":
            return None
        polarity = "neg"
        node = exp.EQ(this=node.this.copy(), expression=node.expression.copy())
    if isinstance(node, (exp.EQ, exp.Like, exp.ILike)):
        sides = [(node.this, node.expression)]
        if isinstance(node, exp.EQ):
            sides.append((node.expression, node.this))
        for side, other in sides:
            if isinstance(other, exp.Literal) and other.is_string and not isinstance(
                side, exp.Literal
            ):
                col = _one_column(side)
                if col is not None:
                    return node, col, polarity
        return None
    if isinstance(node, exp.In):
        if node.args.get("query") or node.args.get("unnest") or node.args.get("field"):
            return None
        lits = list(node.expressions)
        if not lits or not all(isinstance(x, exp.Literal) and x.is_string for x in lits):
            return None
        col = _one_column(node.this)
        if col is not None:
            return node, col, polarity
    return None


#: A value holds a letter or digit; ``','`` or ``'-'`` is a format test, not a value.
_HAS_ALNUM = re.compile(r"[^\W_]")
#: What a pattern may hold besides ``^``, ``$`` and a leading or trailing ``.*`` and
#: still name a value. ``[0-9]`` or ``a|b`` is a format test.
_REGEX_META = re.compile(r"[\[\](){}|*+?.\\^$]")


def _value_literal(node: Any, *, pattern: bool = False) -> bool:
    if not (isinstance(node, exp.Literal) and node.is_string):
        return False
    text = str(node.this)
    if pattern:
        text = text.removeprefix("^").removesuffix("$")
        while text.startswith(".*"):
            text = text[2:]
        while text.endswith(".*"):
            text = text[:-2]
        if _REGEX_META.search(text):
            return False
    return _HAS_ALNUM.search(text) is not None


def _value_list(node: Any) -> bool:
    """A literal list, every member a value: ``['a','b']``, maybe in parentheses."""
    while isinstance(node, exp.Paren):
        node = node.this
    return (
        isinstance(node, exp.Array)
        and bool(node.expressions)
        and all(_value_literal(x) for x in node.expressions)
    )


def _value_test(
    conj: exp.Expression,
) -> tuple[exp.Expression, exp.Column, str] | None:
    """(positive form, the one column, polarity) of a value test ``_string_conjunct``
    does not spell: ``contains``, ``starts_with``, ``prefix``, ``suffix``, a plain
    regexp or ``SIMILAR TO``, ``= ANY``, ``list_contains``, ``IN (SELECT 'x')``,
    ``strpos`` against 0 and ``IS [NOT] DISTINCT FROM``.

    An allowlist on purpose. A date, number, NULL-or-blank or format test can hold a
    string literal too (``CAST(d AS DATE) >= DATE '2030-01-01'``), and an empty answer
    to it is real. This is only used to find a miss. The repair guard and the pick
    cards read ``_string_conjunct``, so a value test is never freed from a retry.
    """
    node, negated = conj, False
    while True:
        if isinstance(node, exp.Paren):
            node = node.this
        elif isinstance(node, exp.Not):
            node, negated = node.this, not negated
        elif isinstance(node, exp.Is) and isinstance(node.expression, exp.Boolean):
            node, negated = node.this, negated != (not node.expression.this)
        elif isinstance(node, (exp.EQ, exp.NEQ)) and isinstance(node.expression, exp.Boolean):
            flip = isinstance(node, exp.NEQ) == bool(node.expression.this)
            node, negated = node.this, negated != flip
        else:
            break

    found: tuple[exp.Expression, exp.Expression] | None = None  # (positive, column side)
    if isinstance(node, (exp.Contains, exp.StartsWith)):
        if _value_literal(node.expression):
            found = node, node.this
    elif isinstance(node, (exp.RegexpLike, exp.RegexpFullMatch, exp.SimilarTo)):
        if _value_literal(node.expression, pattern=True):
            found = node, node.this
    elif isinstance(node, exp.Anonymous) and str(node.this).upper() in ("PREFIX", "SUFFIX"):
        args = node.expressions
        if len(args) == 2 and _value_literal(args[1]):
            found = node, args[0]
    elif isinstance(node, exp.ArrayContains):
        if _value_list(node.this):
            found = node, node.expression
    elif isinstance(node, exp.In) and node.args.get("query") is not None:
        query = node.args["query"].this
        if (
            isinstance(query, exp.Select)
            and query.args.get("from") is None
            and query.args.get("from_") is None
            and query.expressions
            and all(_value_literal(x) for x in query.expressions)
        ):
            found = node, node.this
    elif isinstance(node, (exp.NullSafeEQ, exp.NullSafeNEQ)):
        for side, other in ((node.this, node.expression), (node.expression, node.this)):
            if _value_literal(other) and not isinstance(side, exp.Literal):
                found = exp.EQ(this=side.copy(), expression=other.copy()), side
                negated = negated != isinstance(node, exp.NullSafeNEQ)
                break
    elif isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE)):
        left, right = node.this, node.expression
        if isinstance(node, exp.EQ) and isinstance(right, exp.Any):
            if _value_list(right.this):
                found = node, left
        elif (
            isinstance(left, exp.StrPosition)
            and isinstance(right, exp.Literal)
            and not right.is_string
            and _value_literal(left.args.get("substr"))
            and (str(right.this), type(node)) in (
                ("0", exp.GT), ("1", exp.GTE), ("0", exp.NEQ), ("0", exp.EQ)
            )
        ):
            positive = exp.GT(this=left.copy(), expression=exp.Literal.number(0))
            found = positive, left.this
            negated = negated != isinstance(node, exp.EQ)
    if found is None:
        return None
    col = _one_column(found[1])
    return None if col is None else (found[0], col, "neg" if negated else "pos")


def _leaves(cond: exp.Expression | None) -> list[exp.Expression]:
    """The comparisons under AND and OR, each on its own. A NOT over a group stays whole."""
    if cond is None:
        return []
    while isinstance(cond, exp.Paren):
        cond = cond.this
    if isinstance(cond, (exp.And, exp.Or)):
        return [leaf for part in cond.flatten() for leaf in _leaves(part)]
    return [cond]


def _conditions(scope: Scope) -> list[tuple[exp.Expression, bool, exp.Expression]]:
    """Every condition a figure of this scope depends on: ``(leaf, nested, origin)``.

    ``nested`` is set when the leaf is one among others (an OR branch, a CASE WHEN, a
    FILTER clause). ``origin`` is the node of the parsed statement that holds the leaf's
    literal: the leaf itself, or for ``CASE col WHEN 'x'`` the ``'x'`` (the leaf is then
    built). F-TBD-115 rewrites a literal there.

    F-TBD-110 PR1c: a value that is not stored zeroes or shrinks the figure wherever the
    condition sits, not only in a top-level AND conjunct.
    """
    select = scope.expression
    out: list[tuple[exp.Expression, bool, exp.Expression]] = []
    for conj in _restrictions(scope):
        leaves = _leaves(conj)
        out.extend((leaf, len(leaves) > 1, leaf) for leaf in leaves)
    for node in select.find_all(exp.If, exp.Filter):
        if node.find_ancestor(exp.Select) is not select:
            continue
        if isinstance(node, exp.Filter):
            where = node.args.get("expression")
            cond = where.this if isinstance(where, exp.Where) else where
        else:
            cond = node.this
            case = node.parent
            if isinstance(case, exp.Case) and case.args.get("this") is not None:
                # CASE col WHEN 'x' THEN ...: the condition is col = 'x'.
                built = exp.EQ(this=case.this.copy(), expression=cond.copy())
                out.append((built, True, cond))
                continue
        out.extend((leaf, True, leaf) for leaf in _leaves(cond))
    return out


def _written(node: exp.Expression) -> str | None:
    lit = next(
        (x for x in (node.this, node.expression) if isinstance(x, exp.Literal) and x.is_string),
        None,
    )
    return str(lit.this) if lit is not None else None


def _one_column(side: exp.Expression) -> exp.Column | None:
    """The single column a scalar expression reads. No subquery, aggregate or window."""
    if side.find(exp.Subquery, exp.Select, exp.AggFunc, exp.Window, exp.Star):
        return None
    cols = list(side.find_all(exp.Column))
    if isinstance(side, exp.Column):
        cols = [side]
    if len({(c.table.lower(), c.name.lower()) for c in cols}) != 1:
        return None
    return cols[0]


def _base_column(col: exp.Column, scope: Scope, depth: int = 0) -> tuple[exp.Table, str] | None:
    """The base table and column a column reference reads, when there is exactly one.

    A CTE or derived table is followed through its projection while the projected
    expression is a plain column (``SELECT s.carrier AS c``) or a star over one
    source. Its own filters are not applied: the base relation holds every row the
    derived one can, so a value missing there is missing inside it too. Anything
    computed (``UPPER(carrier) AS c``, an aggregate, a set operation) is not followed.
    """
    if col.table:
        src = scope.sources.get(col.table) or scope.sources.get(col.table.lower())
    elif len(scope.sources) == 1:
        src = next(iter(scope.sources.values()))
    else:
        return None
    if isinstance(src, exp.Table):
        return src, col.name
    if not isinstance(src, Scope) or depth >= 8 or not isinstance(src.expression, exp.Select):
        return None
    wanted = col.name.lower()
    for proj in src.expression.expressions:
        if isinstance(proj, exp.Star) or (
            isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star)
        ):
            continue
        if proj.alias_or_name.lower() != wanted:
            continue
        inner = proj.this if isinstance(proj, exp.Alias) else proj
        return _base_column(inner, src, depth + 1) if isinstance(inner, exp.Column) else None
    stars = [
        p
        for p in src.expression.expressions
        if isinstance(p, exp.Star) or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star))
    ]
    if stars and len(src.sources) == 1:
        return _base_column(exp.column(col.name), src, depth + 1)
    return None


def _sqlite_warehouse(warehouse: Path, dialect: str | None) -> bool:
    """True when the file is a SQLite database, not a DuckDB lake."""
    if (dialect or "").lower() == "sqlite":
        return True
    return warehouse.suffix.lower() in _SQLITE_SUFFIXES


def _open_value_con(warehouse: Path, dialect: str | None) -> Any:
    """Read-only handle for clause-1 probes. SQLite files use stdlib sqlite3.

    DuckDB serving connections lock ``enable_external_access=false``, so they
    cannot LOAD sqlite or ATTACH a ``.sqlite`` file. The API image also cannot
    write ``/.duckdb`` for INSTALL. Both gaps end in ``I could not check``.
    """
    if _sqlite_warehouse(warehouse, dialect):
        con = sqlite3.connect(f"file:{quote(str(warehouse))}?mode=ro", uri=True)
        con.execute("PRAGMA query_only = ON")
        return con
    return connect_serving(warehouse)


def _sql_dialect(con: Any) -> str:
    return "sqlite" if isinstance(con, sqlite3.Connection) else SERVING_DIALECT


def _lake_relations(con: Any) -> dict[tuple[str, str], tuple[str, str]]:
    if isinstance(con, sqlite3.Connection):
        rows = con.execute(
            "SELECT 'main', name FROM sqlite_master "
            "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    else:
        rows = con.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() "
            "WHERE database_name = current_database() "
            "UNION SELECT schema_name, view_name FROM duckdb_views() "
            "WHERE database_name = current_database() AND NOT internal"
        ).fetchall()
    return {(str(s).lower(), str(n).lower()): (str(s), str(n)) for s, n in rows}


def _column_types(con: Any, schema: str, name: str) -> dict[str, tuple[str, str]]:
    """Column name -> (stored name, upper type) for a lake relation."""
    if isinstance(con, sqlite3.Connection):
        described = con.execute(f"PRAGMA table_info({quote_ident(name)})").fetchall()
        pairs = [(str(r[1]), str(r[2] or "TEXT").upper()) for r in described]
    else:
        rel = f"{quote_ident(schema)}.{quote_ident(name)}"
        described = con.execute(f"DESCRIBE {rel}").fetchall()
        pairs = [(str(r[0]), str(r[1]).upper()) for r in described]
    return {n.lower(): (n, t) for n, t in pairs}


def _resolve(
    table: exp.Table, lake: dict[tuple[str, str], tuple[str, str]]
) -> tuple[str, str] | None:
    """(schema, name) of the lake relation a table reference reads, or None."""
    name = (table.name or "").lower()
    names = [name]
    if name.startswith(_LAKE_ALIAS):
        names.append(name.removeprefix(_LAKE_ALIAS))
    schema = (table.db or "").lower()
    for n in names:
        if schema and (schema, n) in lake:
            return lake[(schema, n)]
        if not schema:
            found = [lake[k] for k in lake if k[1] == n]
            if len(found) == 1:
                return found[0]
            if (("main", n)) in lake:
                return lake[("main", n)]
    return None


def _granted(schema: str, name: str, grantable: Iterable[str] | None) -> bool:
    if grantable is None:
        return True
    granted = {str(g).lower() for g in grantable}
    return name.lower() in granted or f"{schema}.{name}".lower() in granted


def column_classed_personal(relation: str, column: str, values: list[str]) -> bool:
    """The column is a personal one by name or by values (``classify_column`` and the
    seven name patterns). Doubt: True."""
    try:
        from dms_core import pii
        from dms_core.pii import classify_column

        if classify_column(column, list(values), table=relation) is not None:
            return True
        return any(
            pat.search(column)
            for pat in (
                pii._DOB_COL,
                pii._EMAIL_COL,
                pii._NRIC_COL,
                pii._PHONE_COL,
                pii._ACCOUNT_COL,
                pii._ADDRESS_COL,
                pii._NAME_COL,
            )
        )
    except Exception:  # noqa: BLE001 - doubt: personal
        return True


#: A column with this share of its values read as a person's name lists none of them.
PEOPLE_SHARE = 1 / 3


def people_in(values: list[str]) -> tuple[bool, frozenset[str]]:
    """(the column looks like person names, the values that may name one).

    The probe reads Title Case, so a lower-case or upper-case writing is also read
    title-cased, and every writing of one value shares one answer. Doubt: the column.
    """
    try:
        from dms_executor.schema_context import _mask_would_flag

        written: dict[str, set[str]] = {}
        for value in values:
            key = "".join(ch for ch in value.casefold() if ch.isalnum())
            written.setdefault(key, set()).add(value)
        flagged = [
            group
            for group in written.values()
            if any(
                _mask_would_flag(v, variants=True)
                or (" " in v and _mask_would_flag(v.title(), variants=True))
                for v in group
            )
        ]
        whole = bool(written) and len(flagged) >= PEOPLE_SHARE * len(written)
        return whole, frozenset(v for group in flagged for v in group)
    except Exception:  # noqa: BLE001 - doubt: personal
        return True, frozenset(values)


def _listable(relation: str, column: str, values: list[str]) -> tuple[tuple[str, ...], int]:
    """(values the sentence may show, count withheld). Doubt shows nothing.

    The column must not be a personal one by name or by values
    (``column_classed_personal``). VALUE-LIST-CLEAR-01 (F-TBD-124b): the column then
    decides first. On a column the ask Space's ontology tags ``non_personal`` (with a
    source and a field: a steward's clear) a value is withheld only for a hard PII kind
    (``pii._kind_from_one_value``: email, NRIC, phone, account, ...) or when
    ``_sendable`` fails; the person-name probe flags places and people alike, so it does
    not decide there. On any other column each value must pass the mask unchanged.

    A metric-skip name alone (``status``, ``region``, ``*_code``) is not enough here.
    This sentence is also the writer model's repair hint, and a name says nothing about
    what the column stores: ``region`` holding ``Lim Wei Ming`` keeps the mask.
    """
    if column_classed_personal(relation, column, values):
        return (), len(values)
    try:
        from dms_core.pii import _kind_from_one_value

        from dms_executor.schema_context import _mask_would_flag
        from dms_executor.value_match import _sendable

        if _tagged(relation, column):
            shown = tuple(
                v
                for v in values
                if _kind_from_one_value(v) is None and _sendable(relation, column, v)
            )
        else:
            shown = tuple(
                v
                for v in values
                if not _mask_would_flag(v, variants=True) and _sendable(relation, column, v)
            )
    except Exception:  # noqa: BLE001 - doubt: show nothing
        return (), len(values)
    return shown, len(values) - len(shown)


def _shown_written(written: str | None, *, column_listed: bool) -> str | None:
    """The written value, when its column lists values and the mask passes it. Doubt: None.

    ``_listable`` also asks that a value be one the column stores (``_sendable``); a
    written miss never is, so only the column check and the mask apply here.
    """
    if written is None or not column_listed:
        return None
    try:
        from dms_executor.schema_context import _mask_would_flag

        return None if _mask_would_flag(written, variants=True) else written
    except Exception:  # noqa: BLE001 - doubt: show nothing
        return None


#: (base relation, column), lower case -> each declared group's literals.
ValueGroups = dict[tuple[str, str], frozenset[frozenset[str]]]

#: F-TBD-110 PR1c (amendment 2026-12-03d): the alias groups declared by the ontology this
#: ask loaded, and only those. One group is one concept in each lake's encoding
#: (``('OUT', 'outbound')``); clause 1 asks one stored member per group, not every member.
#: Bound per ask (``bind_value_groups``), replaced on each bind and never merged, so a
#: revoked declaration or another Space's excuses nothing. Unbound: no group is declared.
_ASK_GROUPS: ContextVar[ValueGroups | None] = ContextVar("dms_declared_value_groups", default=None)
#: F-TBD-115: (table, column), lower case, that this ask's ontology tags non_personal.
_ASK_TAGS: ContextVar[frozenset[tuple[str, str]]] = ContextVar(
    "dms_non_personal_tags", default=frozenset()
)


def _compared_literals(expression: str, column: str) -> set[str] | None:
    """The string literals ``expression`` compares a column named ``column`` to, or None."""
    try:
        tree = sqlglot.parse_one(f"SELECT {expression}", read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - an expression that does not parse declares nothing
        return None
    found: set[str] = set()
    for node in tree.find_all(exp.EQ, exp.In):
        if isinstance(node, exp.In):
            col, lits = node.this, list(node.expressions)
        else:
            col, lits = node.this, [node.expression]
            if isinstance(col, exp.Literal):
                col, lits = node.expression, [node.this]
        if isinstance(col, exp.Column) and col.name.lower() == column.lower():
            found.update(str(x.this) for x in lits if isinstance(x, exp.Literal) and x.is_string)
    return found


def _base_relation(relation: str) -> str | None:
    """The one base table an object's relation reads (``transactions``), or None."""
    try:
        tree = sqlglot.parse_one(f"SELECT * FROM {relation} AS r", read=SERVING_DIALECT)
    except Exception:  # noqa: BLE001
        return None
    names = {t.name.lower() for t in tree.find_all(exp.Table) if t.name}
    return names.pop() if len(names) == 1 else None


def check_value_groups(
    expression: str, groups: Any
) -> tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]:
    """The part of a measure's declared alias groups that holds, for the ``Measure``.

    ``groups`` maps a column to its groups (``{"txn_type": [["OUT", "outbound"]]}``).
    The load check ignores a column's declaration unless every member is a string the
    measure's own expression compares that column to, no member is blank, and no member
    sits in two groups.
    """
    if not isinstance(groups, Mapping):
        return ()
    kept: list[tuple[str, tuple[tuple[str, ...], ...]]] = []
    for column, raw in groups.items():
        if not isinstance(column, str) or not column.strip() or isinstance(raw, (str, bytes)):
            continue
        try:
            parts = [tuple(str(m) for m in g) for g in raw if not isinstance(g, (str, bytes))]
        except TypeError:
            continue
        members = [m for g in parts for m in g]
        if not parts or not all(parts) or any(not m.strip() for m in members):
            continue
        if len(members) != len(set(members)):
            continue
        compared = _compared_literals(expression, column)
        if compared is None or not set(members) <= compared:
            continue
        kept.append((column, tuple(parts)))
    return tuple(kept)


def value_groups_of(onto: Any) -> ValueGroups:
    """The declared groups of an ontology's measures, keyed by base relation and column.

    Read from the ``Measure``s in hand. A measure whose grain object does not read exactly
    one base table declares nothing.
    """
    out: dict[tuple[str, str], set[frozenset[str]]] = {}
    objects = getattr(onto, "objects", None) or {}
    for measure in (getattr(onto, "measures", None) or {}).values():
        declared = getattr(measure, "value_groups", ())
        obj = objects.get(getattr(measure, "grain", ""))
        if not declared or obj is None:
            continue
        base = _base_relation(str(obj.relation))
        if base is None:
            continue
        for column, groups in declared:
            out.setdefault((base, column.lower()), set()).update(frozenset(g) for g in groups)
    return {key: frozenset(groups) for key, groups in out.items()}


def bind_value_groups(onto: Any) -> None:
    """Make ``onto``'s declared groups the only ones this ask's clause 1 reads.

    Replaces whatever was bound before. None binds no group: every list is probed per
    member. F-TBD-115: the same ontology's ``non_personal`` tags are bound with them, so
    a value is read for a column only this ask's ontology clears.
    """
    _ASK_GROUPS.set(value_groups_of(onto) if onto is not None else None)
    tags: set[tuple[str, str]] = set()
    if onto is not None:
        try:
            from dms_executor.schema_context import _ontology_tags

            tags = {(t.lower(), c.lower()) for t, c in _ontology_tags(onto)}
        except Exception:  # noqa: BLE001 - doubt: no column is tagged
            tags = set()
    _ASK_TAGS.set(frozenset(tags))


def bind_ask_values() -> tuple[Token[Any], Token[Any]]:
    """Open this ask's clause-1 binding with nothing bound; ``reset_ask_values`` closes it.

    ``live_ask`` and the pick and held-Yes doors pair the two, so no declared group or
    tag outlives the ask that bound it, in a server thread or in one test process.
    """
    return _ASK_GROUPS.set(None), _ASK_TAGS.set(frozenset())


def reset_ask_values(tokens: tuple[Token[Any], Token[Any]]) -> None:
    groups, tags = tokens
    _ASK_TAGS.reset(tags)
    _ASK_GROUPS.reset(groups)


def _declared_cover(relation: str, column: str, members: list[str]) -> list[list[str]] | None:
    """The declared groups whose union is exactly ``members``, in written order, or None.

    Only an exact union is excused (amendment 2026-12-03d): ``IN ('OUT', 'outbound')``
    when ``('OUT', 'outbound')`` is declared, never ``IN ('OUT', 'WRITE_OFF')`` when
    ``WRITE_OFF`` is its own group and ``OUT`` shares one with ``outbound``.
    """
    declared = (_ASK_GROUPS.get() or {}).get((relation.lower(), column.lower()))
    if not declared:
        return None
    wanted = set(members)
    inside = [g for g in declared if g <= wanted]
    widest = [g for g in inside if not any(g < other for other in inside)]
    if not widest or set().union(*widest) != wanted:
        return None
    cover = [[m for m in members if m in g] for g in widest]
    return sorted(cover, key=lambda group: members.index(group[0]))


def _split(
    con: Any, warehouse: Path, rel: str, ident: str, cond: str, relation: str, column: str
) -> (
    tuple[tuple[tuple[str, ...], int], tuple[str, ...], tuple[str, ...], int, str | None]
    | None
):
    """F-TBD-116: ((shown, hidden), selected, others, spellings, meaning) when ``cond``
    selects some spellings of a stored value but not all of them, else None. ``meaning``
    is ``false`` or ``true`` on a flag column's class (F-TBD-120), else None.

    Data-driven: ``UPPER(TRIM(c)) = 'MY'`` or ``c IN ('MY', 'MY ', 'my')`` selects the
    whole class and passes; ``c = 'MY'`` and ``c LIKE 'M%'`` do not. The class is the whole
    column's, so a spelling other filters would exclude still asks: the safe side.
    """
    classes = _collisions(con, warehouse, rel, ident)
    if not classes:
        return None
    members = sorted({v for spelled in classes.values() for v in spelled})
    marks = ", ".join("?" for _ in members)
    chosen = {
        str(r[0])
        for r in con.execute(
            f"SELECT DISTINCT CAST({ident} AS VARCHAR) FROM {rel} "
            f"WHERE ({cond}) AND CAST({ident} AS VARCHAR) IN ({marks})",
            members,
        ).fetchall()
    }
    for class_key, spelled in sorted(classes.items()):
        inside = tuple(v for v in spelled if v in chosen)
        outside = tuple(v for v in spelled if v not in chosen)
        if not (inside and outside):
            continue
        meaning = class_key.removeprefix(FLAG_KEY) if class_key.startswith(FLAG_KEY) else None
        stored = [
            str(r[0])
            for r in con.execute(
                f"SELECT DISTINCT CAST({ident} AS VARCHAR) AS v FROM {rel} "
                f"WHERE {ident} IS NOT NULL ORDER BY v LIMIT {_VALUES_SHOWN + 1}"
            ).fetchall()
        ]
        more = len(stored) > _VALUES_SHOWN
        shown, hidden = _listable(relation, column, stored[:_VALUES_SHOWN])
        named_ok = bool(shown) or not hidden
        cleared, _withheld = _listable(relation, column, list(spelled))
        if not named_ok or len(cleared) != len(spelled):
            # A personal column, or a spelling the mask withholds: count, never echo, and
            # list nothing (doubt shows nothing).
            return ((), 0), (), (), len(spelled), meaning
        return (shown, hidden + (1 if more else 0)), inside, outside, len(spelled), meaning
    return None


def _on_base(expr: exp.Expression, column: str, *, dialect: str = SERVING_DIALECT) -> str:
    """``expr`` with every column renamed to ``column`` unqualified, as SQL."""
    out = expr.copy()
    for c in out.find_all(exp.Column):
        c.set("this", exp.to_identifier(column))
        c.set("table", None)
        c.set("db", None)
        c.set("catalog", None)
    if dialect == "sqlite":
        for node in list(out.find_all(exp.ILike)):
            node.replace(exp.Like(this=node.this, expression=node.expression))
    return out.sql(dialect=dialect)


def _probe_miss(
    con: Any,
    rel: str,
    relation: str,
    column: str,
    positive: exp.Expression,
    polarity: str,
    written: str | None,
    part: bool,
    seen: set[tuple[str, str, str, str]],
) -> tuple[FilterMiss, list[str], bool] | None:
    """Run one condition alone on its relation; the miss (and the stored values read for
    its sentence, with whether there were more) when no row matches."""
    cond = _on_base(positive, column, dialect=_sql_dialect(con))
    key = (rel, column, polarity, cond)
    if key in seen:
        return None
    seen.add(key)
    if con.execute(f"SELECT 1 FROM {rel} WHERE {cond} LIMIT 1").fetchall():
        return None
    ident = quote_ident(column)
    stored = [
        str(r[0])
        for r in con.execute(
            f"SELECT DISTINCT CAST({ident} AS VARCHAR) AS v FROM {rel} "
            f"WHERE {ident} IS NOT NULL ORDER BY v LIMIT {_VALUES_SHOWN + 1}"
        ).fetchall()
    ]
    more = len(stored) > _VALUES_SHOWN
    shown, hidden = _listable(relation, column, stored[:_VALUES_SHOWN])
    miss = FilterMiss(
        relation,
        column,
        polarity,
        shown,
        hidden + (1 if more else 0),
        part=part,
        value=_shown_written(written, column_listed=bool(shown) or not hidden),
    )
    return miss, stored[:_VALUES_SHOWN], more


def filter_value_misses(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
) -> list[FilterMiss] | None:
    """Every string filter of ``sql`` that matches no row, run alone on the lake.

    Rule 12. A COUNT over a filter value the column does not store is one row of 0, and
    the row-count rules pass it. Each top-level AND conjunct of WHERE, INNER-join ON and
    HAVING, in every scope, that compares one text column of a base relation (under any
    scalar wrapper) to string literals with ``=``, ``IN``, ``LIKE`` or ``ILIKE`` is run in
    its positive form as ``SELECT 1 FROM <relation> WHERE <conjunct> LIMIT 1``. No row
    means the filter matches nothing; for ``<>``, ``NOT IN`` and ``NOT LIKE`` it means
    the exclusion removes nothing (the inflated total).

    F-TBD-110 PR1c: each member of an ``IN``/``NOT IN`` list is probed on its own, and so
    is each comparison under an OR, in a CASE WHEN (``CASE col WHEN 'x'`` included) and in
    an aggregate's FILTER clause. The miss then names the written value when the mask
    leaves it raw. A list that is exactly a union of the alias groups the ontology
    declares on its column (``bind_value_groups``) is probed per group instead: one
    concept in each lake's encoding needs one stored member, not all.

    A CTE or derived-table column is followed to its base column while it is projected
    plainly (``_base_column``). A computed derived column, a relation outside the grant
    (the grant gate refuses it by name) or a non-text column is not probed. ``[]`` is no miss. None
    means the check could not finish: the caller does not serve. No lake is ``[]``: the
    other gates refuse a statement with nothing to run on.
    """
    scanned = _scan(sql, warehouse, grantable=grantable, dialect=dialect)
    return None if scanned is None else [m.miss for m in scanned[1]]


@dataclass(frozen=True)
class _Missed:
    """One clause-1 miss, with what F-TBD-115 needs to try to read it."""

    miss: FilterMiss
    #: The node of the parsed statement holding the literal (``_conditions``).
    origin: exp.Expression
    #: The literal as written, when the probe was one literal (not a declared group).
    raw: str | None
    #: The column's stored values read for the sentence (at most ``_VALUES_SHOWN``).
    stored: tuple[str, ...]
    #: True when the column stores more than that.
    more: bool
    #: The quoted lake relation.
    rel: str
    #: The column side of the probed comparison (``LOWER(s.status)``), when one.
    side: exp.Expression | None


def _scan(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
) -> tuple[list[exp.Expression], list[_Missed]] | None:
    """Clause 1's scan: the parsed statement and each miss. None: could not finish."""
    if warehouse is None or not Path(warehouse).is_file():
        return [], []
    read = dialect or SERVING_DIALECT
    try:
        roots = [r for r in sqlglot.parse(sql, read=read) if r is not None]
        scopes = [s for r in roots for s in traverse_scope(r)]
    except Exception:  # noqa: BLE001 - the parse gates refuse SQL that does not parse
        return [], []
    #: (positive form, column, polarity, scope, one among others, origin)
    found: list[tuple[exp.Expression, exp.Column, str, Scope, bool, exp.Expression]] = []
    for scope in scopes:
        if not isinstance(scope.expression, exp.Select):
            continue
        for leaf, nested, origin in _conditions(scope):
            shaped = _string_conjunct(leaf) or _value_test(leaf)
            if shaped is not None:
                found.append((shaped[0], shaped[1], shaped[2], scope, nested, origin))
    if not found:
        return roots, []
    misses: list[_Missed] = []
    seen: set[tuple[str, str, str, str]] = set()
    try:
        con = _open_value_con(Path(warehouse), dialect)
    except Exception:  # noqa: BLE001 - a lake we cannot open cannot vouch for a filter
        return None
    try:
        lake = _lake_relations(con)
        split_seen: set[tuple[str, str, str]] = set()
        for node, col, polarity, scope, nested, origin in found:
            based = _base_column(col, scope)
            if based is None:
                continue
            table, base_name = based
            resolved = _resolve(table, lake)
            if resolved is None or not _granted(*resolved, grantable):
                continue
            rel = f"{quote_ident(resolved[0])}.{quote_ident(resolved[1])}"
            types = _column_types(con, resolved[0], resolved[1])
            named = types.get(base_name.lower())
            if named is None or not any(t in named[1] for t in _STRING_TYPES):
                continue
            # Each IN/NOT IN member on its own, in WHERE and CASE alike: one live member
            # hides a dead one. The one exception is a list that is exactly a union of
            # alias groups the ontology declares on this column (amendment 2026-12-03d):
            # each group then needs one stored member. Model SQL meets the same rule.
            #: (positive form, the literal as written, one among others, value to echo)
            # Only the four operators carry a literal F-TBD-115 may rewrite.
            plain = isinstance(node, (exp.EQ, exp.Like, exp.ILike, exp.In)) and not isinstance(
                node.args.get("expression"), exp.Any
            )
            probes: list[tuple[exp.Expression, str | None, bool, str | None]] = [
                (
                    node,
                    (_member(node) if isinstance(node, exp.In) else _written(node))
                    if plain
                    else None,
                    nested,
                    _written(node) if nested and plain else None,
                )
            ]
            if isinstance(node, exp.In) and len(node.expressions) > 1:
                members = [str(lit.this) for lit in node.expressions]
                cover = _declared_cover(resolved[1], named[0], members)
                if cover is None:
                    probes = [
                        (
                            exp.EQ(this=node.this.copy(), expression=exp.Literal.string(m)),
                            m,
                            True,
                            m,
                        )
                        for m in members
                    ]
                elif len(cover) > 1:
                    probes = [
                        (
                            exp.In(
                                this=node.this.copy(),
                                expressions=[exp.Literal.string(m) for m in group],
                            ),
                            None,
                            True,
                            group[0] if len(group) == 1 else None,
                        )
                        for group in cover
                    ]
            missed = False
            for positive, raw, part, written in probes:
                probed = _probe_miss(
                    con, rel, resolved[1], named[0], positive, polarity, written, part, seen
                )
                if probed is not None:
                    miss, stored, more = probed
                    side = _side(positive) if plain else None
                    misses.append(_Missed(miss, origin, raw, tuple(stored), more, rel, side))
                    missed = True
            if missed:
                continue
            # F-TBD-116: every value is stored; does the whole condition select some
            # spellings of one stored value but not the others? A list is one selection.
            ident = quote_ident(named[0])
            whole = _on_base(node, named[0], dialect=_sql_dialect(con))
            if (rel, ident, whole) in split_seen:
                continue
            split_seen.add((rel, ident, whole))
            split = _split(con, Path(warehouse), rel, ident, whole, resolved[1], named[0])
            if split is not None:
                found_split = FilterMiss(
                    resolved[1],
                    named[0],
                    polarity,
                    *split[0],
                    kind="split",
                    selected=split[1],
                    others=split[2],
                    spellings=split[3],
                    meaning=split[4],
                )
                misses.append(_Missed(found_split, origin, None, (), False, rel, None))
    except Exception:  # noqa: BLE001 - a probe that cannot finish proves nothing
        return None
    finally:
        con.close()
    return roots, misses


def _side(node: exp.Expression) -> exp.Expression | None:
    """The column side of a positive comparison: what is compared to the literal."""
    if isinstance(node, exp.In):
        return node.this
    for side, other in ((node.this, node.expression), (node.expression, node.this)):
        if isinstance(other, exp.Literal) and other.is_string and not isinstance(
            side, exp.Literal
        ):
            return side
    return None


def _member(node: exp.In) -> str | None:
    """The one member of a one-member string IN list."""
    lits = list(node.expressions)
    if len(lits) == 1 and isinstance(lits[0], exp.Literal) and lits[0].is_string:
        return str(lits[0].this)
    return None


def missing_filter_value_reason(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
    coverage: bool = True,
) -> str | None:
    """``value_not_found:<sentence>`` for the first filter that matches nothing, or None.

    The sentence names the column and lists its stored values (masked columns and values
    are withheld). It is the repair hint the writer gets and the customer's text. A check
    that cannot finish is ``value_not_found:unchecked``: not served. ``coverage=False``: the
    caller runs PARSE-COVERAGE-02 itself (the plain path, which offers the choices).
    """
    misses = filter_value_misses(sql, warehouse, grantable=grantable, dialect=dialect)
    if misses is None:
        return (
            f"{REASON_VALUE_NOT_FOUND}:I could not check that this question's filter values "
            "exist in the data, so no figure was returned."
        )
    if not misses:
        return _after_filter_checks(sql, warehouse, grantable, dialect, coverage=coverage)
    reason = f"{misses[0].reason_head}:{misses[0].sentence()}"
    if len(misses) == 1 and misses[0].kind == "split":
        _offer_filter_split(sql, reason, warehouse, grantable, dialect)
    return reason


def _after_filter_checks(
    sql: str,
    warehouse: Path | None,
    grantable: Iterable[str] | None,
    dialect: str | None,
    *,
    coverage: bool = True,
) -> str | None:
    """Clause 1's checks that run once every filter value is stored, in order.

    F-TBD-117: spellings that split a GROUP BY or COUNT(DISTINCT) result. Then
    PARSE-COVERAGE-02 (dms#947): a figure over a cast of text that left a filled cell out
    or read it as another number. ``DMS_PARSE_COVERAGE=0``: that check is not entered.
    """
    from dms_executor.value_variants import group_split_reason

    split = group_split_reason(sql, warehouse, grantable=grantable, dialect=dialect)
    if split is not None:
        return split
    from dms_executor import parse_coverage

    if not coverage or not parse_coverage.enabled():
        return None
    return parse_coverage.no_parseable_value_reason(
        sql, warehouse, grantable=grantable, dialect=dialect
    )


def _offer_filter_split(
    sql: str,
    reason: str,
    warehouse: Path | None,
    grantable: Iterable[str] | None,
    dialect: str | None,
) -> None:
    """F-TBD-116 picks: a filter split the customer can settle is offered (``pick_kinds``)."""
    from dms_executor.value_split_picks import offer_split

    offer_split(sql, reason, warehouse, grantable, dialect)


_MISS_COLUMN = re.compile(
    r"^The (?:filter|exclusion) on (?P<rel>.+?)\.(?P<col>[^.]+?) "
    r"(?:matches no row|removes no row|selects only|removes only)"
)
#: ``FilterMiss._listing`` when every stored value of the column was withheld.
_WITHHELD = re.compile(r" Its \d+ stored values are not shown here\.")
#: VALUE-LIST-CLEAR-01 (F-TBD-124a): rows a value-list reading returns, the listing cap.
VALUE_LIST_LIMIT = _VALUES_SHOWN


def withheld_listing(reason: str) -> tuple[str, str] | None:
    """VALUE-LIST-CLEAR-01 (F-TBD-124a): (relation, column) of a ``value_not_found``
    refusal whose sentence withheld every stored value of its column, else None.

    Read from the reason this module wrote (its head and its own listing sentence),
    never from question text.
    """
    head, _, body = str(reason or "").strip().partition(":")
    if head != REASON_VALUE_NOT_FOUND:
        return None
    named = _MISS_COLUMN.match(body.strip())
    # Exactly one withheld sentence and no listing: a column whose own name carries
    # the phrase cannot stand in for the one that missed.
    if named is None or len(_WITHHELD.findall(body)) != 1 or " Stored values of " in body:
        return None
    return named.group("rel"), named.group("col")


def value_list_reading(relation: str, column: str) -> dict[str, str]:
    """The reading that lists a column's stored values to the asker, as answer rows.

    Its rows reach the asker only, through the pick door's gates; the writer model
    never sees them.
    """
    rel = ".".join(quote_ident(part) for part in relation.split("."))
    col = quote_ident(column)
    return {
        "text": f"Show the stored values of {relation}.{column}",
        "sql": (
            f"SELECT DISTINCT {col} FROM {rel} WHERE {col} IS NOT NULL "
            f"ORDER BY 1 LIMIT {VALUE_LIST_LIMIT}"
        ),
    }



def repair_protected_sql(sql: str, reason: str, dialect: str | None = None) -> str:
    """The statement a repair must keep every filter of, after a ``value_not_found``.

    The extract loop refuses a retry that drops a filter of the refused statement
    (``filter_dropped``). After this refusal the writer must change the named column's
    value, so that column's string filters leave the protected statement, under any name
    a CTE or derived table gives it; every other filter stays protected. Any other
    reason, or SQL this cannot rebuild, is ``sql``.
    """
    head, _, body = str(reason or "").partition(":")
    if head not in (REASON_VALUE_NOT_FOUND, REASON_VALUE_SPLIT):
        return sql
    named = _MISS_COLUMN.match(body.strip())
    if named is None:
        return sql
    column = named.group("col").lower()
    relation = named.group("rel").lower()
    read = dialect or SERVING_DIALECT

    def _names_the_miss(col: exp.Column, scope: Scope) -> bool:
        # A CTE or derived column renamed from the missed one (courier -> carrier)
        # is the same filter: resolve it to its base column first.
        based = _base_column(col, scope)
        if based is None:
            return col.name.lower() == column
        table = based[0].name.lower()
        return based[1].lower() == column and relation in (table, table.removeprefix(_LAKE_ALIAS))

    try:
        tree = sqlglot.parse_one(sql, read=read)
        for scope in traverse_scope(tree):
            select = scope.expression
            if not isinstance(select, exp.Select):
                continue
            for holder in (
                select.args.get("where"),
                select.args.get("having"),
                *[j for j in select.args.get("joins") or []],
            ):
                if holder is None:
                    continue
                key = "on" if isinstance(holder, exp.Join) else "this"
                cond = holder.args.get(key)
                parts = _conjuncts(cond)
                kept = []
                for part in parts:
                    # An OR over the missed column only is the writer's to change too.
                    # An OR with a branch on any other column stays protected whole:
                    # freeing it would let the repair drop that sibling filter.
                    if all(
                        (shaped := _string_conjunct(leaf)) is not None
                        and _names_the_miss(shaped[1], scope)
                        for leaf in _leaves(part)
                    ):
                        continue
                    kept.append(part.copy())
                if len(kept) == len(parts):
                    continue
                if kept:
                    holder.set(key, exp.and_(*kept))
                elif isinstance(holder, exp.Join):
                    holder.set(key, exp.true())
                else:
                    holder.pop()
        return tree.sql(dialect=read)
    except Exception:  # noqa: BLE001 - the loop keeps the refused statement as it was
        return sql


# --- F-TBD-115: a filter literal written in another spelling of a stored value ---------

#: Letters joined by one space, ``_`` or ``-`` between letters: no digit, no symbol.
_WORDY = re.compile(r"[^\W\d_]+(?:[ _-][^\W\d_]+)*")
#: A LIKE pattern F-TBD-115 reads: ``core``, ``%core``, ``core%`` or ``%core%``.
_LIKE_SHAPE = re.compile(r"(%?)([^\W\d_]+(?:_[^\W\d_]+)*)(%?)")
#: Columns wider than this are not read: the stored list must be whole.
_NORMALISE_MAX = 40


@dataclass(frozen=True)
class ValueRead:
    """One literal read as the stored value it spells (F-TBD-115)."""

    relation: str
    column: str
    #: The stored value the literal now names.
    stored: str
    #: The literal or LIKE pattern as written; None when the mask withholds it.
    written: str | None
    #: The LIKE operator as written (``LIKE``, ``NOT LIKE``), or None for a value.
    like: str | None = None

    @property
    def where(self) -> str:
        return f"{self.relation}.{self.column}"

    def line(self) -> str:
        """The sentence the answer carries."""
        if self.like is not None:
            what = (
                f"{self.like} '{self.written}'"
                if self.written is not None
                else f"the pattern written for {self.where}"
            )
            on = f" on {self.where}" if self.written is not None else ""
            return (
                f"I read {what}{on} without regard to case; it matches only {self.stored}."
            )
        if self.written is None:
            return (
                f"I read the value written for {self.where} as {self.stored}, "
                "the value stored there."
            )
        return f"I read '{self.written}' as {self.stored}, the value stored in {self.where}."

    def assumption(self) -> str:
        """``value_normalised:rel.col:X->Y``; the LIKE form names the operator."""
        written = self.written if self.written is not None else "<withheld>"
        if self.like is not None:
            ilike = self.like.replace("LIKE", "ILIKE")
            return f"value_normalised:{self.where}:{self.like} '{written}'->{ilike} ({self.stored})"
        return f"value_normalised:{self.where}:{written}->{self.stored}"


@dataclass(frozen=True)
class Normalised:
    """``sql`` as it may run, the literals read, and the clause-1 refusal if any."""

    sql: str
    reads: tuple[ValueRead, ...] = ()
    #: ``missing_filter_value_reason`` of the statement: None means clause 1 passes.
    refusal: str | None = None


def _echo(written: str) -> str | None:
    try:
        from dms_executor.schema_context import _mask_would_flag

        return None if _mask_would_flag(written, variants=True) else written
    except Exception:  # noqa: BLE001 - doubt: echo nothing
        return None


def _tagged(relation: str, column: str) -> bool:
    """The ask Space's ontology tags this column ``non_personal`` with source and field."""
    try:
        return (relation.lower(), column.lower()) in _ASK_TAGS.get()
    except Exception:  # noqa: BLE001 - doubt: not tagged
        return False


def _cleared(relation: str, column: str) -> bool:
    try:
        from dms_executor.schema_context import _column_positively_cleared

        tagged = (relation.lower(), column.lower()) in _ASK_TAGS.get()
        return _column_positively_cleared(relation, column, tagged=tagged)
    except Exception:  # noqa: BLE001 - doubt: not cleared
        return False


def _with_value(side: exp.Expression, value: str) -> exp.Expression:
    """``side`` with each column replaced by the string literal ``value``."""
    out = side.copy()
    for c in list(out.find_all(exp.Column)):
        if c is out:
            return exp.Literal.string(value)
        c.replace(exp.Literal.string(value))
    return out


def _distinct(con: Any, rel: str, ident: str, cond: str) -> list[str]:
    return [
        str(r[0])
        for r in con.execute(
            f"SELECT DISTINCT CAST({ident} AS VARCHAR) FROM {rel} WHERE {cond} LIMIT 2"
        ).fetchall()
    ]


def _resolve_miss(con: Any, warehouse: Path, m: _Missed) -> tuple[ValueRead, Any] | None:
    """The read and the in-place edit for one miss, or None: it stays a miss."""
    miss = m.miss
    if miss.kind != "miss" or m.raw is None or m.side is None or m.more:
        return None
    if len(m.stored) > _NORMALISE_MAX:
        return None
    if not _cleared(miss.relation, miss.column):
        return None
    ident = quote_ident(miss.column)
    if _collisions(con, warehouse, m.rel, ident):
        return None
    side_sql = _on_base(m.side, miss.column, dialect=_sql_dialect(con))
    like = _like_node(m.origin, m.raw)
    if like is not None:
        shape = _LIKE_SHAPE.fullmatch(m.raw)
        if shape is None or sum(ch.isalpha() for ch in shape.group(2)) < 3:
            return None
        like_op = "LIKE" if isinstance(con, sqlite3.Connection) else "ILIKE"
        hits = _distinct(
            con, m.rel, ident, f"{side_sql} {like_op} {exp.Literal.string(m.raw).sql()}"
        )
        if len(hits) != 1 or hits[0] not in miss.shown or _WORDY.fullmatch(hits[0]) is None:
            return None
        up = like.parent
        while isinstance(up, exp.Paren):
            up = up.parent
        # NOT LIKE and NOT (col LIKE ...) alike: the sentence names the negation.
        negated = isinstance(up, exp.Not)
        read = ValueRead(
            miss.relation,
            miss.column,
            hits[0],
            _echo(m.raw),
            like="NOT LIKE" if negated else "LIKE",
        )

        def to_ilike(node: exp.Like = like) -> None:
            node.replace(exp.ILike(this=node.this.copy(), expression=node.expression.copy()))

        return read, to_ilike
    if _WORDY.fullmatch(m.raw) is None:
        return None
    key = fold_key(m.raw)
    same = [v for v in m.stored if fold_key(v) == key]
    if len(same) != 1 or _WORDY.fullmatch(same[0]) is None or same[0] not in miss.shown:
        return None
    target = same[0]
    pool = [m.origin] if isinstance(m.origin, exp.Literal) else m.origin.find_all(exp.Literal)
    literals = [
        lit
        for lit in pool
        if isinstance(lit, exp.Literal)
        and lit.is_string and str(lit.this) == m.raw and _comparand(lit, m.origin)
    ]
    if not literals:
        return None
    evaluated = _with_value(m.side, target).sql(dialect=SERVING_DIALECT)
    row = con.execute(f"SELECT CAST({evaluated} AS VARCHAR)").fetchone()
    if row is None or row[0] is None:
        return None
    new = str(row[0])
    if _distinct(con, m.rel, ident, f"{side_sql} = {exp.Literal.string(new).sql()}") != [target]:
        return None
    read = ValueRead(miss.relation, miss.column, target, _echo(m.raw))

    def to_new(found: list[exp.Literal] = literals, value: str = new) -> None:
        for lit in found:
            lit.replace(exp.Literal.string(value))

    return read, to_new


def _like_node(origin: exp.Expression, raw: str) -> exp.Like | None:
    """The LIKE of ``origin`` whose pattern is ``raw`` (no ESCAPE), or None."""
    node = origin
    while isinstance(node, (exp.Paren, exp.Not)):
        node = node.this
    if (
        isinstance(node, exp.Like)
        # A parser that keeps NOT LIKE as a flag on the node is not read: fail closed.
        and not node.args.get("negate")
        and not isinstance(node.parent, exp.Escape)
        and isinstance(node.expression, exp.Literal)
        and node.expression.is_string
        and str(node.expression.this) == raw
    ):
        return node
    return None


def _comparand(lit: exp.Literal, origin: exp.Expression) -> bool:
    """True when ``lit`` is compared directly within ``origin``: not inside a subquery
    or a function, only under ``=``, ``<>``, ``IN``, ``NOT`` or parentheses."""
    node: exp.Expression | None = lit
    while node is not None and node is not origin:
        parent = node.parent
        if not isinstance(parent, (exp.EQ, exp.NEQ, exp.In, exp.Not, exp.Paren)):
            return node is origin
        node = parent
    return node is origin


def normalise_filter_values(
    sql: str,
    warehouse: Path | None,
    *,
    grantable: Iterable[str] | None = None,
    dialect: str | None = None,
    coverage: bool = True,
) -> Normalised:
    """F-TBD-115: clause 1, reading a literal written in another spelling of the value.

    Each clause-1 miss of ``=``, ``<>``, an ``IN``/``NOT IN`` member or a ``CASE col``
    operand is read as a stored value only when the written and the stored value are
    letters joined by space, ``_`` or ``-``, exactly one stored value shares its
    ``fold_key``, the column has no two spellings of one key, stores 40 values or fewer,
    lists the value (``_listable``) and is positively cleared (an ontology non_personal
    tag bound for this ask, or the mask's metric-skip name). The literal becomes the
    column side evaluated on the stored value, which must then select exactly that value.
    A LIKE/NOT LIKE miss with no ESCAPE and pattern ``core``, ``%core``, ``core%`` or
    ``%core%`` (letters, ``_`` only between them, three letters at least) is read without
    regard to case when ILIKE selects exactly one stored value, under the same guards.

    All misses resolve or none is read. One pass; the result meets clause 1 again.
    """
    read = dialect or SERVING_DIALECT
    scanned = _scan(sql, warehouse, grantable=grantable, dialect=dialect)
    if scanned is None:
        return Normalised(
            sql,
            refusal=(
                f"{REASON_VALUE_NOT_FOUND}:I could not check that this question's filter "
                "values exist in the data, so no figure was returned."
            ),
        )
    roots, misses = scanned
    if not misses:
        # F-TBD-117: no filter to read; a group the spellings split still refuses. The
        # same tail as ``missing_filter_value_reason`` (PARSE-COVERAGE-02 with it).
        split = _after_filter_checks(sql, warehouse, grantable, dialect, coverage=coverage)
        return Normalised(sql, refusal=split) if split else Normalised(sql)
    first = f"{misses[0].miss.reason_head}:{misses[0].miss.sentence()}"
    if len(misses) == 1 and misses[0].miss.kind == "split":
        _offer_filter_split(sql, first, warehouse, grantable, dialect)
    if warehouse is None:
        return Normalised(sql, refusal=first)
    try:
        con = _open_value_con(Path(warehouse), dialect)
    except Exception:  # noqa: BLE001
        return Normalised(sql, refusal=first)
    edits: list[Any] = []
    reads: list[ValueRead] = []
    try:
        for m in misses:
            resolved = _resolve_miss(con, Path(warehouse), m)
            if resolved is None:
                return Normalised(sql, refusal=f"{m.miss.reason_head}:{m.miss.sentence()}")
            reads.append(resolved[0])
            edits.append(resolved[1])
    except Exception:  # noqa: BLE001 - a read that cannot finish reads nothing
        return Normalised(sql, refusal=first)
    finally:
        con.close()
    # A stored value the statement already names is not read a second time: the fold
    # would make ``SUM(CASE WHEN s = 'in-transit' ..) + SUM(CASE WHEN s = 'IN_TRANSIT' ..)``
    # count that value twice (F-TBD-115 PR-b review).
    written = {
        str(lit.this) for root in roots for lit in root.find_all(exp.Literal) if lit.is_string
    }
    if any(r.stored in written for r in reads):
        return Normalised(sql, refusal=first)
    for edit in edits:
        edit()
    rewritten = "; ".join(r.sql(dialect=read) for r in roots)
    again = missing_filter_value_reason(
        rewritten, warehouse, grantable=grantable, dialect=dialect, coverage=coverage
    )
    if again is not None:
        return Normalised(sql, refusal=again)
    unique: dict[str, ValueRead] = {}
    for r in reads:
        unique.setdefault(r.assumption(), r)
    return Normalised(rewritten, tuple(unique.values()))
