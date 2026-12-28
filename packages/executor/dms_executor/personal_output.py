"""Privacy judged by the data an answer returns (dms#1090). ``DMS_PII_BY_DATA=1``, default off.

Nothing here reads the question. Before a statement runs, ``refuse_probe`` asks whether it
picks, compares or splits rows by a personal value. After it runs, ``withhold`` replaces every
output that traces to a personal column. The output tracer is ``pay_totals._tainted``; this
module adds only which columns are personal, and which places may use one without telling
anything about a person:

  a plain COUNT of it, a plain GROUP BY, a plain ORDER BY, and a join on it to another
  stored personal column

Any other use is refused, and anything that cannot be traced is withheld. "Plain" means the
stored column itself, followed through aliases, CTEs and subqueries: a comparison, a substring
or a typed value mixed in is not plain.

Pay keeps its own rule (``pay_totals``), which runs first and is not loosened: here pay columns
only add refusals.

Ceiling: a column whose name and values do not look personal to ``dms_core.pii`` is not known
to be personal (a person's name in ``buyer``). A steward's approved ``pii`` mark closes that.
A free-text scan that hits the ask deadline is ``unknown``: that output is withheld, and
the rest of the statement still runs.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, NamedTuple

from dms_core import pii
from sqlglot import exp, parse
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.scope import Scope, build_scope

from dms_executor.pay_totals import _full, _names, _qualified, _tainted

logger = logging.getLogger(__name__)

FLAG = "DMS_PII_BY_DATA"
#: JSON ``{"<person id>": ["table.column", ...]}``, set by the administrator of the install.
#: Swap: a column list on the people-map person record, once a steward screen writes it.
GRANTS_ENV = "DMS_PII_COLUMN_GRANTS"
REASON = "pii"
MARK = "personal_data"
UNKNOWN = "unknown"

SAMPLE = 200
#: Distinct values per page of a free-text scan. Not a personal/clear cutoff.
PAGE = 500
ScanStatus = Literal["clear", "personal", "unknown"]
#: Free text the classifier's own list leaves out.
_MORE_FREE_TEXT = re.compile(
    r"(?i)(?:^|_)(?:comments|remarks?|memos?|messages?|feedbacks?|complaints?|narratives?)$"
)
_WORDS = {
    "name": "name",
    "phone": "phone number",
    "email": "email",
    "address": "address",
    "dob": "date of birth",
    "nric": "identity number",
    "passport": "passport number",
    "account": "account number",
    "pay": "pay",
}
_ANY = "personal value"

_ASK_ADMIN = "An administrator can grant you a personal column."

Run = Callable[[str], Sequence[Sequence[Any]]]
Personal = Mapping[str, set[str]]


class _Untraced(Exception):
    """A shape whose columns meet or are renamed without a node the tracer can see."""


class _Refused(Exception):
    """The statement uses a personal column in a way that tells something about a person."""

    def __init__(self, *columns: str) -> None:
        super().__init__(", ".join(columns))
        self.columns = columns


class Verdict(NamedTuple):
    #: One flag per output, or None when the statement could not be traced: all of them.
    withheld: tuple[bool, ...] | None
    #: The personal columns a refusal names. None: no use of one is refused.
    refused: tuple[str, ...] | None = None
    #: The statement reads a table that holds a personal column.
    reads: bool = True
    known_tables: bool = True
    #: Why the statement could not be traced. The writer may send another form of it.
    untraced: str = ""


class Scan(NamedTuple):
    """Paged value scan: finished clear, a PII hit, or the deadline."""

    status: ScanStatus
    kind: str | None = None


def enabled() -> bool:
    return os.environ.get(FLAG, "0").strip() == "1"


# ------------------------------------------------------------ which columns are personal


def column_grants(person: str | None) -> set[tuple[str, str]]:
    """The ``(table, column)`` pairs this person may see. Doubt: none."""
    raw = os.environ.get(GRANTS_ENV, "").strip()
    if not raw or not person:
        return set()
    try:
        listed = json.loads(raw).get(person)
    except Exception:  # noqa: BLE001 - an unreadable grant grants nothing
        logger.warning("pii_column_grants_unreadable")
        return set()
    out: set[tuple[str, str]] = set()
    for item in listed if isinstance(listed, list) else []:
        table, _, column = str(item).strip().casefold().rpartition(".")
        if table and column:
            out.add((_bare_main(table), column))
    return out


def _bare_main(table: str) -> str:
    return table.casefold().removeprefix("main.")


def _page_kind(
    column: str,
    values: Sequence[Any],
    *,
    table: str,
    siblings: Sequence[str],
    free: bool,
) -> str | None:
    """PII kind of one scanned page, or None when this page is clear."""
    found = pii.classify_column(column, values, table=table, siblings=siblings)
    if found == "passport" and pii._source_is_code(column):
        found = None
    if found == "dob" and all(v is None or pii._cell_is_date(v) for v in values):
        # A column of whole dates with no birth in its name is a birth date only in a
        # table about people: everywhere else it is when something happened.
        found = "dob" if free or pii._table_points_to_birth(table) else None
    if not found and _MORE_FREE_TEXT.search(column):
        hit = any(isinstance(v, str) and pii._PERSON_NAME_FIND.search(v) for v in values)
        found = "name" if hit else None
    return found


def scan_column_values(
    run: Run,
    table: str,
    column: str,
    *,
    siblings: Sequence[str] = (),
    free: bool = True,
    deadline: float | None = None,
    clock: Callable[[], float] | None = None,
    page: int | None = None,
) -> Scan:
    """Paged DISTINCT scan. ``clear`` finished with no hit; ``personal`` a hit;
    ``unknown`` the deadline arrived first.
    """
    now = clock or time.monotonic
    size = PAGE if free else SAMPLE
    if page is not None:
        size = page
    ref = ".".join(_quote(part) for part in table.split("."))
    col = _quote(column)
    offset = 0
    started = False
    while True:
        # Always read the first page. A neighbour column must still get its sample
        # after a slow free-text scan has spent the clock.
        if free and started and deadline is not None and now() >= deadline:
            return Scan("unknown")
        started = True
        sql = (
            f"SELECT DISTINCT {col} AS v FROM {ref} WHERE {col} IS NOT NULL "
            f"ORDER BY 1 LIMIT {size} OFFSET {offset}"
        )
        try:
            rows = run(sql)
        except Exception:
            sql = (
                f"SELECT DISTINCT {col} AS v FROM {ref} WHERE {col} IS NOT NULL "
                f"LIMIT {size} OFFSET {offset}"
            )
            rows = run(sql)
        if not rows:
            return Scan("clear")
        values = [row[0] for row in rows]
        kind = _page_kind(column, values, table=table, siblings=siblings, free=free)
        if kind:
            return Scan("personal", kind)
        if not free or len(rows) < size:
            return Scan("clear")
        offset += size


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _steward(space_id: str | None, kind: str) -> set[tuple[str, str]]:
    """Approved steward marks of one kind. An empty table means any table."""
    from dms_core.control_plane.onto_data import approved_items

    out: set[tuple[str, str]] = set()
    for row in approved_items(space_id):
        payload = row.get("payload")
        if str(row.get("kind") or "") != kind or not isinstance(payload, Mapping):
            continue
        name = str(payload.get("column") or payload.get("name") or "").strip().casefold()
        table, _, column = name.rpartition(".")
        table = str(payload.get("table") or table).strip().casefold()
        if column:
            out.add((_bare_main(table), column))
    return out


class Judge:
    """The personal columns of one ask's granted tables, for one asker."""

    def __init__(
        self,
        tables: Mapping[str, Any],
        *,
        run: Run,
        dialect: str,
        space_id: str | None,
        unmask: Collection[str] = (),
        deadline: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        from dms_core.people_map import current_caller

        self.run = run
        self.dialect = dialect
        self.columns: dict[str, list[str]] = {}
        self.map_tables: set[str] = set()
        for info in tables.values():
            name = str(info.get("name") or "")
            self.columns[name] = [str(c["name"]) for c in info.get("columns") or []]
            if info.get("kind") == "people_map":
                self.map_tables.add(_bare_main(name))
        self.granted = column_grants(current_caller())
        self.unmask = {str(c).casefold() for c in unmask if str(c) != "*"}
        self.marked: set[tuple[str, str]] = set()
        self.tagged: set[tuple[str, str]] = set()
        self.marks_read = True
        try:
            self.marked = _steward(space_id, "pii")
            self.tagged = _steward(space_id, "non_personal") if space_id else set()
        except Exception:  # noqa: BLE001 - a mark that cannot be read may be on any column
            logger.warning("pii_steward_marks_unread")
            self.marks_read = False
        self.kinds: dict[tuple[str, str], str | None] = {}
        self.seen: dict[str, Verdict] = {}
        #: Free-text scans that hit the deadline: withhold the column, do not refuse.
        self.unfinished: set[tuple[str, str]] = set()
        self.deadline = deadline
        self.clock = clock or time.monotonic

    def cleared(self, table: str, column: str) -> bool:
        """This asker may see the column, or a steward said it is not personal."""
        key = (_bare_main(table), column.casefold())
        if key in self.granted or key[1] in self.unmask:
            return True
        if key[0] in self.map_tables:
            from dms_executor.inplace_ask import _DIRECTORY_UNMASK_COLS

            return key[1] in _DIRECTORY_UNMASK_COLS
        return key in self.tagged and key not in self.marked

    def _siblings(self, table: str, column: str) -> tuple[str, ...]:
        cols = self.columns.get(table)
        if cols is None:
            bare = _bare_main(table)
            for name, found in self.columns.items():
                if _bare_main(name) == bare:
                    cols = found
                    break
        return tuple(c for c in (cols or ()) if c.casefold() != column.casefold())

    def kind(self, table: str, column: str, *, read: bool) -> str | None:
        """The PII kind of a stored column, by name, steward mark, then its values."""
        from dms_executor.space_ontology import PROVENANCE_COLUMNS

        if column in PROVENANCE_COLUMNS or self.cleared(table, column):
            return None
        siblings = self._siblings(table, column)
        named = pii.classify_column(column, (), table=table, siblings=siblings)
        if named:
            return named
        name = column.casefold()
        marked = (_bare_main(table), name) in self.marked or ("", name) in self.marked
        if marked or not self.marks_read:
            return UNKNOWN
        if not read:
            return None
        key = (table, column)
        if key not in self.kinds:
            self.kinds[key] = self._kind_from_data(table, column, siblings)
        return self.kinds[key]

    def _scan_deadline(self) -> float | None:
        if self.deadline is not None:
            return self.deadline
        try:
            from dms_executor.lake_registry import serving_time_left_s

            left = serving_time_left_s()
        except Exception:  # noqa: BLE001 - no bound clock: scan until the pages end
            return None
        if left is None:
            return None
        return self.clock() + left

    def _kind_from_data(
        self, table: str, column: str, siblings: Sequence[str]
    ) -> str | None:
        more = _MORE_FREE_TEXT.search(column)
        free = bool(more or pii._FREE_TEXT_COL.search(column))
        try:
            got = scan_column_values(
                self.run,
                table,
                column,
                siblings=siblings,
                free=free,
                deadline=self._scan_deadline(),
                clock=self.clock,
            )
        except Exception as exc:  # noqa: BLE001 - an unread column is not known to be clear
            logger.warning("pii_column_unread kind=%s", type(exc).__name__)
            return UNKNOWN
        if got.status == "unknown":
            self.unfinished.add((_bare_main(table), column.casefold()))
            return UNKNOWN
        return got.kind

    def stored(self, leaf: str) -> tuple[str, str] | None:
        """The granted ``(table, column)`` a lineage leaf names, when only one fits."""
        table, _, column = leaf.casefold().rpartition(".")
        fits = [
            (name, col)
            for name, cols in self.columns.items()
            if f".{_bare_main(name)}".endswith(f".{_bare_main(table)}")
            for col in cols
            if col.casefold() == column
        ]
        return fits[0] if len(fits) == 1 else None

    # -------------------------------------------------------- one statement

    def judge(self, sql: str) -> Verdict:
        if sql not in self.seen:
            self.seen[sql] = self._judge(sql)
        return self.seen[sql]

    def _judge(self, sql: str) -> Verdict:
        known = {_bare_main(t): t for t in self.columns}
        try:
            statements = [tree for tree in parse(sql, read=self.dialect) if tree is not None]
            plain = statements[0]
            if len(statements) != 1 or not isinstance(plain, exp.Query):
                return Verdict(None, untraced="it is not one SELECT")
            ctes = {c.alias_or_name.casefold() for c in plain.find_all(exp.CTE)}
            read: set[str] = set()
            for table in plain.find_all(exp.Table):
                name = _full(table)
                if name in known:
                    read.add(name)  # also when a CTE has the same name: inside it, this is it
                elif name not in ctes or table.db:
                    return Verdict(None, known_tables=False)
        except Exception:  # noqa: BLE001 - an unread statement proves nothing
            return Verdict(None, untraced="it could not be read")
        text = sql.casefold().replace('""', '"')
        # A star reads every column. Otherwise only the columns the statement names are read.
        star = any(
            not isinstance(s.parent, exp.Count) for s in plain.find_all(exp.Star, exp.Columns)
        ) or any(not s.expressions for s in plain.find_all(exp.Select))
        kinds: dict[str, dict[str, str]] = {}
        for name in read:
            found = {
                c.casefold(): self.kind(known[name], c, read=star or c.casefold() in text)
                for c in self.columns[known[name]]
            }
            kinds[name] = {c: k for c, k in found.items() if k}
        if not any(kinds.values()):
            return Verdict((), reads=False)
        pay = {t: {c for c, k in cols.items() if k == "pay"} for t, cols in kinds.items()}
        other = {t: set(cols) - pay[t] for t, cols in kinds.items()}
        unfinished = {
            t: {c for c in cols if (_bare_main(t), c) in self.unfinished}
            for t, cols in other.items()
        }
        refuse = {t: cols - unfinished[t] for t, cols in other.items()}
        columns = {_bare_main(t): c for t, c in self.columns.items() if _bare_main(t) in read}
        try:
            tree = _qualified(sql, columns, self.dialect)
            root = build_scope(tree)
            _refuse_untraceable(tree)
            withheld = tuple(_tainted(root, columns, other, {}))
        except _Untraced as exc:
            return Verdict(None, untraced=str(exc))
        except OptimizeError as exc:
            return Verdict(None, untraced=str(exc))  # names a column of the statement, no value
        except Exception as exc:  # noqa: BLE001 - every output, and every use, is in doubt
            return Verdict(None, untraced=type(exc).__name__)
        assert root is not None
        try:
            _Uses(root, columns, refuse, pay=False).check()
            _Uses(root, columns, pay, pay=True).check()
        except _Refused as exc:
            return Verdict(withheld, refused=exc.columns)
        except Exception as exc:  # noqa: BLE001
            return Verdict(None, untraced=type(exc).__name__)
        return Verdict(withheld)


def _refuse_untraceable(tree: exp.Expression) -> None:
    for table in tree.find_all(exp.Table):
        alias = table.args.get("alias")
        if isinstance(alias, exp.TableAlias) and alias.columns:
            raise _Untraced("a table whose columns are renamed by position")
    for join in tree.find_all(exp.Join):
        if str(join.args.get("method") or "").upper() == "NATURAL" or join.args.get("using"):
            raise _Untraced("a join that does not name its columns")


# ------------------------------------------------------------ where a personal column is used


class _Uses:
    """Refuse a personal column anywhere but the places the module text lists."""

    def __init__(
        self, root: Scope, columns: Mapping[str, Sequence[str]], personal: Personal, *, pay: bool
    ) -> None:
        self.root = root
        self.columns = columns
        self.personal = personal
        #: Pay may be ordered by: its totals are ranked, and ``pay_totals`` checks the figures.
        self.pay = pay
        self.traced: dict[int, list[bool]] = {}
        self.stored = {str(t).casefold(): {str(c).casefold() for c in cols}
                       for t, cols in columns.items()}

    def check(self) -> None:
        if not any(self.personal.values()):
            return
        for scope in self.root.traverse():
            self._scope(scope)
            for column in scope.find_all(exp.Column):
                personal, _plain = self._trace(column, scope)
                if personal and not self._allowed(column, scope):
                    raise _Refused(column.name)

    def _outputs(self, scope: Scope) -> list[bool]:
        return _tainted(scope, self.columns, self.personal, self.traced)

    def _trace(self, column: exp.Column, scope: Scope) -> tuple[bool, bool]:
        """(may carry a personal value, is a stored column unchanged)."""
        name = column.name.casefold()
        if not column.table:
            # ORDER BY and friends may name an output of this select or union.
            names = [n.casefold() for n in _names(scope)]
            if names.count(name) != 1:
                return True, False
            at = names.index(name)
            return self._outputs(scope)[at], self._plain(scope, at)
        here: Scope | None = scope
        while here is not None:
            source = here.sources.get(column.table)
            if isinstance(source, exp.Table):
                table = _full(source)
                if name not in self.stored.get(table, set()):
                    return True, False
                return name in self.personal.get(table, set()), True
            if isinstance(source, Scope):
                names = [n.casefold() for n in _names(source)]
                if names.count(name) != 1:
                    return True, False
                at = names.index(name)
                return self._outputs(source)[at], self._plain(source, at)
            here = here.parent
        return True, False

    def _plain(self, scope: Scope, at: int, depth: int = 0) -> bool:
        if depth > 24:
            return False
        if scope.union_scopes:
            return all(self._plain(s, at, depth + 1) for s in scope.union_scopes)
        item = scope.expression.selects[at]
        item = _bare(item.this if isinstance(item, exp.Alias) else item)
        return isinstance(item, exp.Column) and self._trace(item, scope)[1]

    def _scope(self, scope: Scope) -> None:
        """Rows or groups told apart by something made from a personal column."""
        query = scope.expression
        dirty = self._outputs(scope)
        if isinstance(query, exp.SetOperation):
            keeps_all = isinstance(query, exp.Union) and not query.args.get("distinct")
            for at, hit in enumerate(dirty):
                if hit and not keeps_all and not (
                    isinstance(query, exp.Union) and self._plain(scope, at)
                ):
                    raise _Refused(_names(scope)[at])
        elif isinstance(query, exp.Select):
            group = query.args.get("group")
            order = query.args.get("order")
            by_all = group is not None and any(
                group.args.get(k) for k in ("all", "cube", "rollup", "grouping_sets", "totals")
            )
            sorts_all = order is not None and any(
                not o.this.find(exp.Column) and "ALL" in o.this.sql().upper()
                for o in order.expressions
            )
            if by_all or sorts_all or query.args.get("distinct"):
                for at, item in enumerate(query.selects):
                    total = self.pay and item.find(exp.AggFunc)
                    if dirty[at] and not total and not self._plain(scope, at):
                        raise _Refused(item.alias_or_name)
        if scope.is_subquery and any(dirty) and not self._flows_out(query):
            raise _Refused(*[n for n, hit in zip(_names(scope), dirty, strict=True) if hit])

    def _flows_out(self, query: exp.Expression) -> bool:
        """A subquery inside a SELECT list: its value reaches an output, which is traced."""
        node = query
        while node.parent is not None:
            parent = node.parent
            if isinstance(parent, exp.Exists):
                return True  # EXISTS never reads the columns it selects
            if isinstance(parent, exp.Count):
                return False
            if isinstance(parent, exp.Select):
                return node.arg_key == "expressions"
            node = parent
        return False

    def _allowed(self, column: exp.Column, scope: Scope) -> bool:
        plain = self._trace(column, scope)[1]
        parent = _up(column)
        holder = _up(parent) if isinstance(parent, exp.Distinct) else parent
        if isinstance(holder, exp.Count):
            return plain
        if isinstance(parent, exp.Group):
            return plain
        if isinstance(parent, exp.EQ) and isinstance(_joined_on(parent), exp.Join):
            sides = [_bare(parent.this), _bare(parent.expression)]
            return all(
                isinstance(s, exp.Column) and self._trace(s, scope) == (True, True) for s in sides
            )
        node: exp.Expression = column
        while node.parent is not None and node is not scope.expression:
            above = node.parent
            if isinstance(above, exp.Count):
                return False
            if isinstance(above, exp.Ordered):
                return plain and parent is above or self.pay
            if above is scope.expression:
                # In the SELECT list the value reaches the output, which is traced.
                return isinstance(above, exp.Select) and node.arg_key == "expressions"
            node = above
        return False


def _bare(node: Any) -> Any:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _up(node: Any) -> Any:
    parent = node.parent
    while isinstance(parent, exp.Paren):
        parent = parent.parent
    return parent


def _joined_on(node: exp.Expression) -> Any:
    """The join an equality belongs to, when only AND stands between them."""
    parent = _up(node)
    while isinstance(parent, exp.And):
        parent = _up(parent)
    return parent


# ------------------------------------------------------------ one ask


def _judge_of(state: Any, run: Run | None) -> Judge:
    from dms_executor.plain_path import _execute

    judge = getattr(state, "personal_judge", None)
    if judge is None:
        path, dialect = state.mapped.get("path"), str(state.mapped.get("dialect") or "")

        def run_here(probe: str) -> list[list[Any]]:
            result, err = _execute(Path(str(path)), dialect, probe, store=False)
            if err or result is None:
                raise ValueError("unread")
            return [list(row.values()) for row in result["rows"]]

        judge = Judge(
            state.mapped["tables"],
            run=run or run_here,
            dialect=dialect,
            space_id=state.space_id,
            unmask=getattr(state, "base_unmask", state.unmask_columns),
        )
        state.personal_judge = judge
    return judge


def refuse_probe(
    state: Any, sql: str, run: Run | None = None, *, peek: bool = False
) -> tuple[str, bool] | None:
    """``(tool error, stop)`` for a statement that may not run, or None.

    It runs before every other check: a check that says "no such value" would answer the
    question being refused. A refused use ends the ask, so the writer cannot drop the person
    from the question and answer a wider one. An untraced form may be written once more.
    """
    verdict = _judge_of(state, run).judge(sql)
    if not peek:
        state.private = ""
    if verdict.refused is not None:
        names = ", ".join(dict.fromkeys(verdict.refused))
        if not peek:
            state.private = (
                f"Answering that would tell you something about a person, through {names}, "
                f"so I am not answering it. {_ASK_ADMIN}"
            )
            state.failed = REASON
        why = f"it selects, compares or splits rows by {names}, which the asker may not see"
        return json.dumps({"error": f"personal_data: {why}"}), True
    if not verdict.known_tables or not verdict.untraced:
        return None  # an ungranted table has its own refusal
    state.sql_failures += 1
    if not peek:
        state.private = (
            "I could not trace that answer back to its columns, and the table holds personal "
            "data, so I am not showing it."
        )
        state.failed = REASON
    why = f"this form cannot be traced to its columns ({verdict.untraced}): name each column"
    return json.dumps({"error": f"personal_data: {why}"}), state.sql_failures > 1


#: These name what the statement says, never what a row holds.
_STATEMENT_ERRORS = ("BinderException", "CatalogException", "ParserException")


def error_text(state: Any, sql: str, err: str, run: Run | None = None) -> str:
    """A database error can quote the value it failed on."""
    if not enabled() or err.startswith((*_STATEMENT_ERRORS, "statement_timeout")):
        return err
    if not _judge_of(state, run).judge(sql).reads:
        return err
    return "execute_failed: the statement failed on a table that holds personal data"


def withhold(
    state: Any,
    sql: str,
    rows: list[dict[str, Any]],
    masked: list[dict[str, Any]],
    sources: Mapping[str, frozenset[str]],
    run: Run | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The rows and the model's rows with every personal output replaced."""
    if not rows:
        return rows, masked
    judge = _judge_of(state, run)
    verdict = judge.judge(sql)
    keys = list(rows[0])
    if not verdict.reads:
        flags = (False,) * len(keys)
    elif verdict.refused is None and len(verdict.withheld or ()) == len(keys):
        flags = verdict.withheld or ()
    else:
        flags = (True,) * len(keys)
    raws = getattr(state.mapped["masker"], "_raw_by_token", {})
    out_rows = [dict(row) for row in rows]
    out_masked = [dict(row) for row in masked]
    held: dict[str, str] = {}
    hidden: set[str] = set()
    for key, whole in zip(keys, flags, strict=True):
        base = [judge.stored(leaf) for leaf in sources.get(str(key).casefold(), ())]
        kinds = {judge.kind(*at, read=True) for at in base if at} - {None, "pay"}
        word = _WORDS.get(str(kinds.pop()), _ANY) if len(kinds) == 1 else _ANY
        clear = bool(base) and all(at and judge.cleared(*at) for at in base)
        for at, row in enumerate(rows):
            value, token = row[key], masked[at].get(key)
            if str(value).startswith("DMSMASK_pay_"):
                continue  # the pay rule already withheld it
            shape = None if whole or clear else _shape(value, str(key), sources)
            if not whole and shape is None:
                if isinstance(token, str) and token.startswith("DMSMASK_"):
                    raws[token] = str(value)
                continue
            held.setdefault(str(key), shape or word)
            if isinstance(token, str):
                raws.pop(token, None)
            if value is not None:
                hidden.add(str(value))
            out_rows[at][key] = out_masked[at][key] = f"[{shape or word} withheld]"
    state.withheld = held
    state.withheld_all = bool(held) and all(flags)
    # Short or bare numbers would blank out other figures in the text.
    state.hidden = {v for v in hidden if len(v) >= (7 if v.isdigit() else 3)}
    return out_rows, out_masked


def _shape(value: Any, key: str, sources: Mapping[str, frozenset[str]]) -> str | None:
    """A cell that is personal by its own value, in a column that is not."""
    if not isinstance(value, (str, dict, list, tuple)):
        return None
    found = pii.classify_column("", [str(value)])
    if found == "dob" and pii._cell_is_date(value):
        return None  # decided for the column, by its name and table
    if not found or (found == "passport" and pii._proven_code_column(key, sources)):
        return None
    return _WORDS.get(found, _ANY)


def nothing_left(state: Any) -> str:
    """The refusal when every output was withheld, or ""."""
    if not getattr(state, "withheld_all", False):
        return ""
    state.private = (
        f"That is personal data ({_listed(state.withheld)}), so I am not showing it. "
        f"{_ASK_ADMIN}"
    )
    state.failed = REASON
    return json.dumps({"error": "personal_data: every column of this result is withheld"})


def _listed(held: Mapping[str, str]) -> str:
    return ", ".join(name if name.casefold() == kind.casefold() else f"{name}: {kind}"
                     for name, kind in held.items())


def _pay_line(state: Any) -> str:
    """The pay columns the reader gets as cover tokens, named in words, or ""."""
    from dms_executor.plain_path import _PAY_TOKEN, _served_rows

    covered: dict[str, None] = {}
    for row in _served_rows(state):
        for key, value in row.items():
            if isinstance(value, str) and value.startswith(_PAY_TOKEN):
                covered[str(key).replace("_", " ")] = None
    if not covered:
        return ""
    return f"Not shown because pay is private: {', '.join(covered)}. {_ASK_ADMIN}"


def only_pay(state: Any) -> str:
    """What to say when every cell of the result is pay the reader may not see, or ""."""
    from dms_executor.plain_path import _PAY_TOKEN, _served_rows

    cells = [v for row in _served_rows(state) for v in row.values() if v is not None]
    hidden = bool(cells) and all(isinstance(v, str) and v.startswith(_PAY_TOKEN) for v in cells)
    return _pay_line(state) if hidden else ""


def say_withheld(state: Any, text: str) -> str:
    """The served text with no withheld value in it, and one sentence naming the columns."""
    text = f"{text}\n{_pay_line(state)}".strip()
    held = getattr(state, "withheld", None)
    if not enabled() or not held:
        return text
    for value in sorted(state.hidden, key=len, reverse=True):
        text = re.sub(rf"(?i)(?<!\w){re.escape(value)}(?!\w)", "[withheld]", text)
    return (
        f"{text}\nWithheld as personal data: {_listed(held)}. {_ASK_ADMIN}"
    ).strip()


def refusal(state: Any, *, session_id: str | None) -> dict[str, Any] | None:
    """The envelope of an ask that ended on a refused statement."""
    text = getattr(state, "private", "")
    if not enabled() or not text or state.rows:
        return None
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain

    return build_abstain(
        reason=REASON,
        question=state.question,
        stage="plain",
        answer_id=mint_id("ans"),
        text=text,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[REASON],
        space_id=state.space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )


def mark(env: dict[str, Any], state: Any) -> dict[str, Any]:
    """Record on a served answer that its columns were judged."""
    if enabled() and env.get("abstained") is not True:
        env[MARK] = {"judged": True, "withheld": sorted(getattr(state, "withheld", {}) or {})}
    return env


# ------------------------------------------------------------ answers of the other lanes


def executed_answer(env: Mapping[str, Any]) -> bool:
    return bool(str(env.get("sql_used") or "").strip())


def judged_clear(env: Mapping[str, Any]) -> bool:
    found = env.get(MARK)
    return isinstance(found, Mapping) and found.get("judged") is True


def judge_envelope(
    env: dict[str, Any],
    *,
    warehouse: Callable[[], Path | None],
    grantable: Callable[[], Collection[str]],
    dialect: str | None,
    space_id: str | None,
) -> dict[str, Any]:
    """Mark an answer another lane served, when its statement shows no personal value.

    Those lanes mask by name. Here a traced personal output must already be masked in every
    row. Without the mark ``reconfirm`` refuses the answer.
    """
    if judged_clear(env) or not executed_answer(env) or env.get("abstained") is True:
        return env
    from dms_executor.plain_path import _execute, schema_map

    try:
        lake = warehouse()
        if lake is None:
            return env
        path = Path(lake)
        grants = {str(name).lower() for name in grantable()}
        mapped = schema_map(
            path, grants, dialect=dialect, space_id=space_id, ontology_items=None
        )
        serving = str(mapped["dialect"])

        def run(probe: str) -> list[list[Any]]:
            result, err = _execute(path, serving, probe, store=False)
            if err or result is None:
                raise ValueError("unread")
            return [list(row.values()) for row in result["rows"]]

        judge = Judge(mapped["tables"], run=run, dialect=serving, space_id=space_id)
        verdict = judge.judge(str(env["sql_used"]))
    except Exception as exc:  # noqa: BLE001 - not judged, so not marked
        logger.warning("pii_envelope_unjudged kind=%s", type(exc).__name__)
        return env
    if not verdict.known_tables or verdict.refused is not None or verdict.untraced:
        return env
    held: list[str] = []
    for row in env.get("rows") or []:
        if not verdict.reads:
            break
        if not isinstance(row, Mapping) or len(verdict.withheld or ()) != len(row):
            return env
        for (key, value), dirty in zip(row.items(), verdict.withheld or (), strict=True):
            if dirty and value is not None and not pii.is_mask_token(value):
                return env
            if dirty and str(key) not in held:
                held.append(str(key))
    return {**env, MARK: {"judged": True, "withheld": held}}
