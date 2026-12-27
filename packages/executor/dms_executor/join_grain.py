"""Which rows a join repeats, and whether a total reads a repeated one.

Every scope carries the base-table reads it draws on and, of those, the ones whose
rows may appear more than once. That set follows the rows through CTEs and
subqueries, so selecting a column of the "many" side does not hide a fan-out.

A total (SUM, AVG, COUNT and other aggregates that move when a row repeats) is
served only when each term it adds up reads at least one read that is not repeated:
``o.amount * rate.rate`` adds up orders, ``o.amount`` after joining its notes does
not. A row count is served while the joined rows are still the rows of one table.
A grain that cannot be worked out counts as repeated.

A key is what the join compares (CAST-KEY-01, dms#265). Codes "1" and "01" are two texts
and one number: ``ON o.customer_id = CAST(c.code AS INTEGER)`` matches both, and so does
``ON o.customer_id = c.code`` when the database turns the text into a number by itself.
Such a key is a ``Compared`` and is measured as the join compares it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from types import MappingProxyType
from typing import Any, NamedTuple

from sqlglot import exp

#: One term of a value: the base reads multiplied together in it.
Term = frozenset[int]
Value = tuple[Term, ...]
Unique = Callable[[frozenset[str]], bool]
#: Column name to the type it is stored as, where it is known.
Types = Mapping[str, str]
_NO_TYPES: Types = MappingProxyType({})


class Compared(str):
    """A join key compared through an expression over one side: ``CAST(code AS INT)``.

    Its rows are unique only where the expression's values are, so it is measured as
    written. ``node`` holds it with bare lower-case column names.
    """

    node: exp.Expression

    def __new__(cls, node: exp.Expression) -> Compared:
        made = super().__new__(cls, node.sql())
        made.node = node
        return made

    def render(self, dialect: str, names: Mapping[str, str]) -> str | None:
        """The key in ``dialect`` over the stored names, or None if a column is not there."""
        out = self.node.copy()
        for col in list(out.find_all(exp.Column)):
            stored = names.get(col.name.lower())
            if stored is None:
                return None
            col.replace(exp.column(stored, quoted=True))
        try:
            return out.sql(dialect=dialect)
        except Exception:  # noqa: BLE001 - what cannot be written cannot be measured
            return None


#: What a measuring query cannot repeat: other rows, other tables, chance.
_UNMEASURABLE = (exp.Query, exp.AggFunc, exp.Window, exp.Anonymous, exp.Rand, exp.Star)


def _compared(node: exp.Expression) -> Compared | None:
    """``node`` as a key, or None when no query on its one table can measure it."""
    if node.find(exp.Column) is None or node.find(*_UNMEASURABLE) is not None:
        return None
    out = node.copy()
    for col in list(out.find_all(exp.Column)):
        col.replace(exp.column(col.name.lower()))
    return Compared(out)


@lru_cache(maxsize=256)
def _family(type_name: str | None) -> str | None:
    """text, number, time, another type's name, or None when the type is not known."""
    if not type_name:
        return None
    try:
        kind = exp.DataType.build(type_name, udt=True).this
    except Exception:  # noqa: BLE001
        return None
    if kind in exp.DataType.TEXT_TYPES:
        return "text"
    if kind in exp.DataType.NUMERIC_TYPES:
        return "number"
    if kind in exp.DataType.TEMPORAL_TYPES:
        return "time"
    if kind == exp.DataType.Type.USERDEFINED:
        return None
    return str(kind.name).lower()


def _converted(have: str | None, want: str | None) -> bool:
    """Whether a value stored as ``have`` is converted to ``want`` to be compared.

    Text compared with a number or a date is read as one. Any two other types that
    differ are taken as converted too: the measure then reads the key as compared.
    """
    a, b = _family(have), _family(want)
    if a is None or b is None or a == b:
        return False
    return a == "text" or b != "text"


class Rel(NamedTuple):
    cols: dict[str, Value]
    reads: frozenset[int]
    repeated: frozenset[int]
    known: bool  # every column name is in ``cols``
    single: bool  # at most one row
    base: bool  # a stored table
    unique: Unique
    label: str
    types: Types = _NO_TYPES


class Fanout(Exception):
    def __init__(self, table: str, keys: Iterable[str] = ()) -> None:
        super().__init__(table)
        self.table = table
        self.keys = ", ".join(sorted(keys))


def _name(node: Any) -> str:
    return str(node.alias_or_name or "").lower()


def _strip(node: exp.Expression) -> exp.Expression:
    while isinstance(node, (exp.Paren, exp.Cast, exp.TryCast)):
        node = node.this
    return node


def _bare(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _conjuncts_equal(root: Any) -> Iterable[exp.EQ]:
    stack = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, (exp.And, exp.Paren)):
            stack.extend(c for c in (node.args.get("expression"), node.this) if c is not None)
        elif isinstance(node, exp.EQ):
            yield node


def _dedup(terms: Iterable[Term]) -> Value:
    return tuple(dict.fromkeys(t for t in terms if t))


class Grain:
    """One statement. ``table`` reads a stored table, ``one_row`` is total_guard's."""

    def __init__(
        self,
        tree: exp.Expression,
        table: Callable[[exp.Table], tuple[str, list[str], Unique, Types]],
        one_row: Callable[[exp.Select], bool],
    ) -> None:
        from dms_executor.sql_parse import rewrite_duckdb_table_form

        rewrite_duckdb_table_form(tree)
        self._table = table
        self._one_row = one_row
        self._ctes = {_name(c): c for c in tree.find_all(exp.CTE)}
        self._next = 0
        #: the join that first repeated a read, to name it in the refusal
        self._why: dict[int, tuple[str, frozenset[str]]] = {}

    def _fresh(self) -> int:
        self._next += 1
        return self._next

    def _unknown(self, label: str) -> Rel:
        read = frozenset({self._fresh()})
        return Rel({}, read, frozenset(), False, False, False, lambda _k: False, label)

    def query(self, q: Any, depth: int = 0) -> Rel:
        while isinstance(q, (exp.Paren, exp.Subquery)):
            q = q.this
        if depth > 12:
            raise Fanout("a query nested too deeply to check")
        if isinstance(q, exp.SetOperation):
            return self._set(q, depth)
        if isinstance(q, exp.Select):
            return self._select(q, depth)
        return self._unknown("a source that cannot be read")

    def _set(self, q: exp.Expression, depth: int) -> Rel:
        left, right = self.query(q.this, depth + 1), self.query(q.expression, depth + 1)
        names, others = list(left.cols), list(right.cols)
        cols = {
            n: _dedup((*left.cols[n], *(right.cols[others[i]] if i < len(others) else ())))
            for i, n in enumerate(names)
        }
        everything = frozenset(names)
        distinct = bool(q.args.get("distinct"))
        return Rel(
            cols,
            left.reads | right.reads,
            left.repeated | right.repeated,
            left.known and right.known,
            False,
            False,
            lambda k: distinct and bool(everything) and k >= everything,
            "a set operation",
        )

    def _source(self, item: exp.Expression, depth: int) -> Rel:
        cur: Any = item
        while isinstance(cur, (exp.Alias, exp.Paren)):
            cur = cur.this
        if cur.args.get("joins") or cur.args.get("pivots"):
            return self._unknown(_name(item))
        if isinstance(cur, exp.Table):
            name = str(cur.name).lower()
            cte = self._ctes.get(name) if not cur.db and not cur.catalog else None
            if cte is not None:
                rel = self.query(cte.this, depth + 1)._replace(label=name)
                given: Any = cte.args.get("alias")
            else:
                label, columns, unique, types = self._table(cur)
                # With no column list the names are unknown, but its keys can
                # still be measured on the table.
                read = self._fresh()
                rel = Rel(
                    {c: (frozenset({read}),) for c in columns},
                    frozenset({read}),
                    frozenset(),
                    bool(columns),
                    False,
                    True,
                    unique,
                    label,
                    types,
                )
                given = None
            renames = [given, cur.args.get("alias")]
        elif isinstance(cur, (exp.Subquery, exp.Select, exp.SetOperation)):
            rel = self.query(cur, depth + 1)._replace(label=_name(item) or "a subquery")
            renames = [cur.args.get("alias")]
        else:
            return self._unknown(_name(item))
        for alias in renames:
            if isinstance(alias, exp.TableAlias) and alias.columns:
                # Renamed by position: the names are new, the rows are not.
                every = _dedup(t for v in rel.cols.values() for t in v)
                cols = {str(c.name).lower(): every for c in alias.columns}
                rel = rel._replace(cols=cols, unique=lambda _k: False, types=_NO_TYPES)
        return rel

    def _resolve(
        self, col: exp.Column, sources: list[tuple[str, Rel]], extra: dict[str, Value]
    ) -> Value:
        qual, name = str(col.table or "").lower(), col.name.lower()
        picked = [rel for alias, rel in sources if not qual or alias == qual]
        hits = [rel.cols[name] for rel in picked if name in rel.cols]
        if not hits:
            hits = [(frozenset({r}),) for rel in picked if not rel.known for r in rel.reads]
        if not hits and not qual:
            return extra.get(name, ())
        return _dedup(t for v in hits for t in v)

    def _holders(self, col: exp.Column, sources: list[tuple[str, Rel]]) -> list[int]:
        qual, name = str(col.table or "").lower(), col.name.lower()
        if qual:
            return [i for i, (alias, _r) in enumerate(sources) if alias == qual]
        return [i for i, (_a, rel) in enumerate(sources) if name in rel.cols]

    def _type(self, node: exp.Expression, sources: list[tuple[str, Rel]]) -> str | None:
        """The type ``node`` is compared as, where it shows: a cast, a stored column, a number."""
        node = _bare(node)
        if isinstance(node, (exp.Cast, exp.TryCast)):
            return node.to.sql()
        if isinstance(node, exp.Column):
            name = node.name.lower()
            found = {sources[i][1].types.get(name) for i in self._holders(node, sources)}
            return found.pop() if len(found) == 1 else None
        if isinstance(node, exp.Literal) and not node.is_string:
            # A number beside a text column turns the column into numbers. A quoted value
            # is read as the column's own type.
            return "DOUBLE"
        return None

    def _key(
        self, target: exp.Expression, other: exp.Expression, sources: list[tuple[str, Rel]]
    ) -> str | None:
        """``target`` as the join compares it with ``other``: a name, a ``Compared``, or None."""
        want, have = self._type(other, sources), self._type(target, sources)
        column = isinstance(target, exp.Column)
        if column and not _converted(have, want):
            return target.name.lower()
        # What an expression gives is not known here: it is measured as it is compared.
        unknown = not column and have is None and _family(want) is not None
        if _converted(have, want) or unknown:
            target = exp.Cast(this=target.copy(), to=exp.DataType.build(str(want), udt=True))
        return _compared(target)

    def _value(
        self, node: Any, sources: list[tuple[str, Rel]], extra: dict[str, Value]
    ) -> Value:
        """The terms ``node`` adds up. A CASE condition chooses rows, it is not a term."""

        def go(n: Any) -> Value:
            return self._value(n, sources, extra)

        if node is None or isinstance(node, (exp.Literal, exp.Null, exp.Boolean, exp.Star)):
            return ()
        if isinstance(node, exp.Column):
            if isinstance(node.this, exp.Star):
                return ()
            return self._resolve(node, sources, extra)
        if isinstance(node, (exp.Add, exp.Sub)):
            return _dedup((*go(node.this), *go(node.expression)))
        if isinstance(node, (exp.Mul, exp.Div, exp.Mod)):
            left, right = go(node.this), go(node.expression)
            if left and right:
                return _dedup(a | b for a in left for b in right)
            return left or right
        if isinstance(node, exp.Case):
            branches = [i.args.get("true") for i in node.args.get("ifs") or []]
            branches.append(node.args.get("default"))
            return _dedup(t for b in branches for t in go(b))
        if isinstance(node, exp.If):
            return _dedup((*go(node.args.get("true")), *go(node.args.get("false"))))
        if isinstance(node, exp.Coalesce):
            return _dedup(t for a in (node.this, *node.expressions) for t in go(a))
        if isinstance(node, exp.Nullif):
            return go(node.this)
        if isinstance(node, exp.Query):
            return tuple(frozenset({r}) for r in sorted(self._reads(node, sources, extra)))
        # Any other function or operator: each thing it reads must stand on its own.
        # Only a product lets a repeated row's value ride on an unrepeated one.
        return _dedup(t for child in node.iter_expressions() for t in go(child))

    def _reads(
        self, node: exp.Expression, sources: list[tuple[str, Rel]], extra: dict[str, Value]
    ) -> frozenset[int]:
        return frozenset(
            r
            for col in node.find_all(exp.Column)
            if not isinstance(col.this, exp.Star)
            for term in self._resolve(col, sources, extra)
            for r in term
        )

    def _select(self, q: exp.Select, depth: int) -> Rel:
        frm = q.args.get("from") or q.args.get("from_")
        joins = [j for j in q.args.get("joins") or [] if j.this is not None]
        items: list[exp.Expression] = []
        if isinstance(frm, exp.From) and frm.this is not None:
            items = [frm.this, *frm.expressions]
        items += [j.this for j in joins]
        sources = [(_name(i), self._source(i, depth)) for i in items]
        first_join = len(items) - len(joins)
        # A SEMI or ANTI join only filters: its side adds no rows.
        semi = {
            first_join + i
            for i, j in enumerate(joins)
            if str(j.args.get("kind") or "").upper() in {"SEMI", "ANTI"}
        }
        live = [i for i in range(len(items)) if i not in semi]
        edges, fixed = self._edges(q, sources, joins, first_join)

        by_join: set[int] = set()
        for start in live:
            seen = {start}
            while len(seen) < len(live):
                reach: dict[int, set[str]] = {}
                for (i, k), keys in edges.items():
                    if i in seen and k not in seen and k not in semi:
                        reach.setdefault(k, set()).update(keys)
                k = min(reach) if reach else min(i for i in live if i not in seen)
                keys_k = frozenset(reach.get(k, set()) | fixed.get(k, set()))
                rel = sources[k][1]
                if not (rel.single or rel.unique(keys_k)):
                    by_join.add(start)
                    for read in sources[start][1].reads:
                        self._why.setdefault(read, (rel.label, frozenset(reach.get(k, set()))))
                    break
                seen.add(k)
        reads = frozenset(r for i in live for r in sources[i][1].reads)
        repeated = frozenset(r for i in live for r in sources[i][1].repeated) | frozenset(
            r for i in by_join for r in sources[i][1].reads
        )

        cols: dict[str, Value] = {}
        #: an output name, to the source it reads and that source's key for it
        passthrough: dict[str, tuple[int, str]] = {}
        types: dict[str, str] = {}
        aggregated: set[str] = set()
        known = True
        for proj in q.expressions:
            star, qual = proj if isinstance(proj, exp.Star) else None, ""
            if isinstance(proj, exp.Column) and isinstance(proj.this, exp.Star):
                star, qual = proj.this, str(proj.table or "").lower()
            if star is not None:
                dropped = {c.name.lower() for c in star.args.get("except") or []}
                for i in live:
                    alias, rel = sources[i]
                    if qual and alias != qual:
                        continue
                    known = known and rel.known
                    for name, value in rel.cols.items():
                        if name not in dropped and name not in cols:
                            cols[name] = value
                            passthrough[name] = (i, name)
                            if name in rel.types:
                                types[name] = rel.types[name]
                for new in (*(star.args.get("replace") or []), *(star.args.get("rename") or [])):
                    cols[_name(new)] = self._value(new, sources, cols)
                    passthrough.pop(_name(new), None)
                    types.pop(_name(new), None)
                continue
            name = _name(proj)
            if any(a.find_ancestor(exp.Select) is q for a in proj.find_all(exp.AggFunc)) or (
                isinstance(proj, exp.AggFunc)
            ):
                aggregated.add(name)
            cols[name] = self._value(proj, sources, cols)
            body = _bare(proj.this if isinstance(proj, exp.Alias) else proj)
            typed = self._type(body, sources)
            if typed is not None and name not in aggregated:
                types[name] = typed
            # A converted column names the rows its converted values name, not its own.
            passed = self._passed(body, sources)
            if passed is not None:
                passthrough[name] = passed

        aggs = [a for a in q.find_all(exp.AggFunc) if a.find_ancestor(exp.Select) is q]
        for agg in aggs:
            if isinstance(agg, (exp.Min, exp.Max)) or isinstance(agg.this, exp.Distinct):
                continue
            self._total(agg, sources, cols, reads, repeated)

        for sub in q.find_all(exp.Select):
            if sub is q or sub.parent_select is not q:
                continue
            holder = sub.parent
            while (
                holder is not None
                and holder is not q
                and not isinstance(holder, (exp.From, exp.Join, exp.CTE))
            ):
                holder = holder.parent
            if holder is q or (isinstance(holder, exp.Join) and sub is not holder.this):
                self.query(sub, depth + 1)

        single = not sources or self._one_row(q)
        def unique(keys: frozenset[str]) -> bool:
            found = [
                self._through(k, passthrough) if isinstance(k, Compared) else passthrough.get(k)
                for k in keys
            ]
            mapped = [f for f in found if f is not None]
            owners = {i for i, _c in mapped}
            if len(owners) != 1:
                return False
            owner = owners.pop()
            # Only the columns that map: more columns never make rows less unique.
            return owner not in by_join and sources[owner][1].unique(
                frozenset(c for _i, c in mapped)
            )

        group = q.args.get("group")
        if aggs or group is not None or q.args.get("distinct"):
            grouped = self._grouped(q, sources, cols, aggregated, repeated, known, single, unique)
            return grouped._replace(types=types)
        return Rel(cols, reads, repeated, known, single, False, unique, "a subquery", types)

    def _passed(
        self, body: exp.Expression, sources: list[tuple[str, Rel]]
    ) -> tuple[int, str] | None:
        """The one source ``body`` reads, and its key there: a name or a ``Compared``."""
        found = list(body.find_all(exp.Column))
        if not found or any(isinstance(c.this, exp.Star) for c in found):
            return None
        held = [self._holders(c, sources) for c in found]
        if any(len(h) != 1 for h in held) or len({h[0] for h in held}) != 1:
            return None
        if isinstance(body, exp.Column):
            return held[0][0], body.name.lower()
        key = _compared(body)
        return None if key is None else (held[0][0], key)

    @staticmethod
    def _through(
        key: Compared, passthrough: Mapping[str, tuple[int, str]]
    ) -> tuple[int, str] | None:
        """``key`` over output names, as the key of the one source those names read."""
        out = key.node.copy()
        owners: set[int] = set()
        for col in list(out.find_all(exp.Column)):
            got = passthrough.get(col.name.lower())
            if got is None:
                return None
            owners.add(got[0])
            inner = got[1]
            col.replace(inner.node.copy() if isinstance(inner, Compared) else exp.column(inner))
        if len(owners) != 1:
            return None
        made = _compared(out)
        return None if made is None else (owners.pop(), made)

    def _grouped(
        self,
        q: exp.Select,
        sources: list[tuple[str, Rel]],
        cols: dict[str, Value],
        aggregated: set[str],
        repeated: frozenset[int],
        known: bool,
        single: bool,
        before: Unique,
    ) -> Rel:
        """One row per group (or per distinct row): totals get a grain of their own.

        ``before``: what named one row before grouping still does. An order number names one
        order, so "order number and its branch" is still one row for each order number.
        """
        group = q.args.get("group")
        names = list(cols)
        keys: set[str] = set()
        read_by_keys: set[int] = set()
        covered = True
        if group is None:
            if q.args.get("distinct"):
                keys = set(names)
                read_by_keys = {r for v in cols.values() for t in v for r in t}
        else:
            texts = {
                (p.this if isinstance(p, exp.Alias) else p).sql().lower(): _name(p)
                for p in q.expressions
            }
            exprs: list[exp.Expression] = list(group.expressions)
            if group.args.get("all"):
                exprs = [p for p in q.expressions if _name(p) not in aggregated]
            for item in exprs:
                if isinstance(item, exp.Literal) and item.is_int:
                    at = int(item.name) - 1
                    if 0 <= at < len(q.expressions):
                        keys.add(_name(q.expressions[at]))
                        read_by_keys |= self._reads(q.expressions[at], sources, cols)
                        continue
                    covered = False
                    continue
                text = (item.this if isinstance(item, exp.Alias) else item).sql().lower()
                if text in texts:
                    keys.add(texts[text])
                elif isinstance(item, exp.Column) and item.name.lower() in names:
                    keys.add(item.name.lower())
                else:
                    covered = False
                read_by_keys |= self._reads(item, sources, cols)
        own = self._fresh()
        out = {
            n: ((frozenset({own}),) if n in aggregated else v) for n, v in cols.items()
        }
        reads = frozenset({own}) | frozenset(r for v in out.values() for t in v for r in t)
        # Grouping removes a repeat when the groups are about that read alone, or when no
        # column of the grouped rows shows it: nothing outside can add it up again.
        kept = frozenset(r for r in repeated & reads if read_by_keys - {r})
        only = frozenset(keys)
        return Rel(
            out,
            reads,
            kept,
            known,
            single,
            False,
            lambda k: (covered and bool(only) and k >= only) or before(k),
            "a grouped subquery",
        )

    def _edges(
        self,
        q: exp.Select,
        sources: list[tuple[str, Rel]],
        joins: list[exp.Join],
        first_join: int,
    ) -> tuple[dict[tuple[int, int], set[str]], dict[int, set[str]]]:
        """``edges[i, k]``: columns of k equated with i. ``fixed[k]``: equated with a value."""

        def owners(col: exp.Column) -> list[int]:
            return self._holders(col, sources)

        edges: dict[tuple[int, int], set[str]] = {}
        fixed: dict[int, set[str]] = {}
        where = q.args.get("where")
        conds: list[tuple[int | None, Any]] = [
            (first_join + i, j.args["on"])
            for i, j in enumerate(joins)
            if isinstance(j.args.get("on"), exp.Expression)
        ]
        if isinstance(where, exp.Where):
            conds.append((None, where.this))
        for held_in, cond in conds:
            outer = held_in is not None and bool(joins[held_in - first_join].args.get("side"))
            for eq in _conjuncts_equal(cond):
                for one, other in ((eq.this, eq.expression), (eq.expression, eq.this)):
                    # The key is what the join compares, cast or trimmed or not.
                    target = _bare(other)
                    found = list(target.find_all(exp.Column))
                    held = {k for c in found for k in owners(c)}
                    if not found or (not isinstance(target, exp.Column) and len(held) != 1):
                        continue
                    key = self._key(target, one, sources)
                    if key is None:
                        continue
                    if isinstance(_strip(one), exp.Literal):
                        for k in held:
                            if not outer or k == held_in:
                                fixed.setdefault(k, set()).add(key)
                        continue
                    for col in list(_bare(one).find_all(exp.Column))[:1]:
                        for i in owners(col):
                            for k in held:
                                if i != k:
                                    edges.setdefault((i, k), set()).add(key)
        for offset, join in enumerate(joins):
            k = first_join + offset
            for uexpr in join.args.get("using") or []:
                uname = str(getattr(uexpr, "name", uexpr) or "").strip('"').lower()
                for i in range(k):
                    # An earlier source without the column is not joined by it.
                    if sources[i][1].known and uname not in sources[i][1].cols:
                        continue
                    left, right = (exp.column(uname, table=sources[n][0]) for n in (i, k))
                    for at, mine, theirs in ((k, right, left), (i, left, right)):
                        key = self._key(mine, theirs, sources)
                        if key is not None:
                            edges.setdefault((k if at == i else i, at), set()).add(key)
        return edges, fixed

    def _total(
        self,
        agg: exp.AggFunc,
        sources: list[tuple[str, Rel]],
        cols: dict[str, Value],
        reads: frozenset[int],
        repeated: frozenset[int],
    ) -> None:
        if not repeated:
            return
        value = self._value(agg.this, sources, cols)
        for term in value:
            if term <= repeated:
                self._refuse(term)
        if value:
            return
        # It counts rows: the ones its condition reads, else those of the joined whole,
        # which are the rows of one table as long as any read is not repeated (one chain
        # of one-to-many). Two independent many sides repeat every read.
        condition = (
            self._reads(agg.this, sources, cols)
            if isinstance(agg.this, exp.Expression)
            else frozenset()
        )
        if condition:
            if condition <= repeated:
                self._refuse(condition)
        elif reads <= repeated:
            self._refuse(reads)

    def _refuse(self, term: frozenset[int]) -> None:
        for read in term:
            if read in self._why:
                table, keys = self._why[read]
                raise Fanout(table, keys)
        raise Fanout("a joined table")
