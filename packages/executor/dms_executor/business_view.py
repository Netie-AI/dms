"""BUSINESS-VIEW-01: a business template, fitted to a Space's own data.

A template is a fixed list of tiles: ``trading`` (sales, money owed, customers, pipeline,
stock, suppliers) or ``service`` (work finished, open work, reviews, checks, leads, money in
and out). ``_picked`` says which one a Space shows: the person's choice, else what the Space
was fitted with, else a fixed rule on column names. Nothing here knows a customer's tables. **Fit**
asks each tile's question through the plain path, the same checked route an ask takes,
and keeps the SQL that answered it. **View** re-runs the kept SQL, so opening the page
costs no model call and always shows today's rows. Kept SQL passes every check a new
statement passes, on every read (``plain_path.clear_kept_sql``). A tile whose question the
data cannot answer says what to connect; it never shows a sample figure.

**Insights** is one model call over the tiles' own rows, then one ``list_quantities`` call
for each point, the reader an answer passes, so a figure in words is checked too. A sentence
with a number that is not in its tile's rows is dropped and counted, never shown.

**Actions** close the loop. When the owner takes up a point, the figure it rests on is kept
as it stands that day. Later views read the same figure again and show both. The next
insights call is told what was tried and what the figure did. Before and after is not proof
that the action caused the change, and nothing here says it is.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from dms_executor import plain_path as pp
from dms_executor.lake_registry import hold_lake_reads

FLAG = "DMS_BUSINESS_VIEW"
TILE_ROWS = 60
INSIGHT_ROWS = 12
MAX_INSIGHTS = 5
MAX_ACTIONS = 20
#: The longest headline a point keeps. The route takes the same length, so every point
#: on the page can be taken up.
MAX_HEADLINE = 400
#: Refusals that say something about the data. Any other refusal is the writer's.
_NO_DATA = ("no_sql", "model_cannot", "model_asks", "not_in_data", "no_database", "ungranted")
_LOCK = threading.Lock()
_SPACE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


def enabled() -> bool:
    return os.environ.get(FLAG, "0") == "1"


@dataclass(frozen=True)
class Tile:
    id: str
    group: str
    #: series (time, figure), rank (name, figure), totals (one row), table (rows)
    kind: str
    title: str
    question: str
    #: What a Space without the data has to connect.
    needs: str
    #: Which figure column (counting only figure columns) an action on this tile follows.
    follow: int = 0
    #: What the first figure is, when its column name may not say: "count" or "money".
    unit: str = ""
    #: The step of a series that is not by month.
    every: str = ""


_LATEST = "Count back from the latest date in the data, not from today."

TEMPLATE: tuple[Tile, ...] = (
    Tile(
        "sales_by_month",
        "sales",
        "series",
        "Sales by month",
        "What were total sales in each calendar month? Return the month as YYYY-MM and the "
        "sales amount, oldest month first, for every month in the data.",
        "invoices or orders with a date and an amount",
    ),
    Tile(
        "profit_by_month",
        "sales",
        "series",
        "Gross profit by month",
        "What was gross profit in each calendar month? Return the month as YYYY-MM and the "
        "gross profit amount, oldest month first, for every month in the data.",
        "sales lines with a cost for each product",
    ),
    Tile(
        "owed",
        "money",
        "totals",
        "Money owed to you",
        "How much do customers owe us in total, and how much of that is past its due date as "
        "at the latest invoice or payment date in the data? Return one row: outstanding amount, "
        "overdue amount.",
        "invoices with due dates, and payments",
    ),
    Tile(
        "overdue_customers",
        "money",
        "table",
        "Who to chase",
        "Which 10 customers owe the most past the due date, as at the latest invoice or payment "
        "date in the data? Return customer, overdue amount, number of overdue invoices, and the "
        "earliest due date still unpaid.",
        "invoices with due dates, and payments",
    ),
    Tile(
        "top_customers",
        "customers",
        "rank",
        "Best customers, last 12 months",
        f"Who are our top 10 customers by sales over the last 12 months? {_LATEST} Return "
        "customer and sales amount.",
        "sales linked to customers",
    ),
    Tile(
        "quiet_customers",
        "customers",
        "table",
        "Gone quiet",
        "Which customers have bought from us before but bought nothing in the last 90 days? "
        f"{_LATEST} Return customer, date of last purchase, and total sales ever, the largest "
        "first, up to 10.",
        "sales linked to customers",
    ),
    Tile(
        "sales_by_category",
        "sales",
        "rank",
        "What sells, last 12 months",
        f"What are sales by product category over the last 12 months? {_LATEST} Return category "
        "and sales amount, the largest first.",
        "products with a category, linked to sales",
    ),
    Tile(
        "pipeline",
        "customers",
        "rank",
        "Open deals by stage",
        "What is the value of open sales deals or quotations in each stage? Return stage, "
        "total value, and number of deals. Leave out deals already won or lost.",
        "a deals, quotations or CRM table",
    ),
    Tile(
        "deals_to_close",
        "customers",
        "table",
        "Deals to close next",
        "Which 10 open sales deals or quotations have the nearest expected close date? Leave out "
        "deals already won or lost. Return deal, customer, stage, value, and expected close date.",
        "a deals, quotations or CRM table",
    ),
    Tile(
        "low_stock",
        "operations",
        "table",
        "Reorder now",
        "Which products are at or below their reorder level? Return product, location or branch "
        "if there is one, quantity on hand, and reorder level, the shortest first, up to 10.",
        "stock on hand with reorder levels",
    ),
    Tile(
        "late_suppliers",
        "operations",
        "table",
        "Late suppliers",
        "Which suppliers deliver late? Return supplier, number of orders received, number "
        "received after the promised date, and average days late for those, the most late orders "
        "first.",
        "purchase orders with promised and received dates",
        follow=1,
    ),
)

_AS_AT = (
    "Measure age up to the day the data was read, if a column such as read_on gives it, or "
    "else up to the latest date in that table, never up to today."
)
_OPEN_LEADS = "Leave out leads already won or lost."

SERVICE: tuple[Tile, ...] = (
    Tile(
        "work_by_week",
        "work",
        "series",
        "Work finished by week",
        "How many pieces of work were finished in each week? Count merged pull requests or, if "
        "the data has none, tasks or tickets that were finished. Return the Monday the week "
        "starts on as YYYY-MM-DD and the number finished, oldest week first, for every week in "
        "the data.",
        "pull requests, tasks or tickets with the date each was finished",
        unit="count",
        every="week",
    ),
    Tile(
        "open_work",
        "work",
        "totals",
        "Open work and its age",
        "How many issues, tasks or tickets are open now, and how old are they? Do not count "
        f"pull requests. {_AS_AT} Return one row: number open, average age in days, age in days "
        "of the oldest.",
        "issues, tasks or tickets with the date each was opened",
        unit="count",
    ),
    Tile(
        "stuck_reviews",
        "work",
        "table",
        "Stuck reviews",
        "Which pull requests have been open for more than 7 days? Leave out drafts, and any "
        f"already merged or closed. {_AS_AT} Return title, repository, author, days open, and "
        "review state, the longest open first, up to 10, and on every row how many there are in "
        "all, counted before keeping 10.",
        "pull requests with the date each was opened",
        unit="count",
    ),
    Tile(
        "checks_now",
        "work",
        "table",
        "Checks passing now",
        "Are the automatic checks on the main branch of each repository passing now? Return "
        "repository, state, number of checks passed, and number of checks failed, the most "
        "failed first, for every repository that has checks.",
        "the check results of each repository",
        follow=1,
        unit="count",
    ),
    Tile(
        "work_by_person",
        "work",
        "rank",
        "Work finished by person, last 12 weeks",
        "Who finished the most work over the last 12 weeks? Count merged pull requests by "
        "author or, if the data has none, finished tasks or tickets by the person they were "
        f"given to. {_LATEST} Leave out bots if a column says who is one. Return person and "
        "number finished, the most first.",
        "pull requests, tasks or tickets with who did each",
        unit="count",
    ),
    Tile(
        "leads_by_stage",
        "leads",
        "rank",
        "Leads by stage",
        f"How many open leads are in each stage? {_OPEN_LEADS} Return stage, number of leads, "
        "and their total value if the data has one, the most leads first.",
        "a list of leads with a stage",
        unit="count",
    ),
    Tile(
        "leads_no_next_step",
        "leads",
        "table",
        "Leads with no next step",
        f"Which open leads have no next step written down? {_OPEN_LEADS} Return lead, stage, "
        "owner, and date of the last contact, the longest without contact first, up to 10.",
        "a list of leads with a next step",
    ),
    Tile(
        "money_in_by_month",
        "money",
        "series",
        "Money in by month",
        "How much money was received in each calendar month? Count payments received, not "
        "invoices that are still unpaid. Return the month as YYYY-MM and the amount received, "
        "oldest month first, for every month in the data.",
        "payments received, or paid invoices, with a date and an amount",
        unit="money",
    ),
    Tile(
        "spending_by_month",
        "money",
        "series",
        "Spending by month",
        "How much was spent in each calendar month? Return the month as YYYY-MM and the amount "
        "spent, oldest month first, for every month in the data.",
        "spending with a date and an amount",
        unit="money",
    ),
    Tile(
        "spending_by_supplier",
        "money",
        "rank",
        "Spending by supplier, last 12 months",
        f"Which suppliers did we spend the most with over the last 12 months? {_LATEST} Return "
        "supplier and amount spent, the largest first, up to 10.",
        "spending with a supplier",
        unit="money",
    ),
)

#: What to call each template, and its tiles. The first one is used when nothing says otherwise.
TRADING_ID, SERVICE_ID = "trading", "service"
TEMPLATES: dict[str, tuple[str, tuple[Tile, ...]]] = {
    TRADING_ID: ("Trading company", TEMPLATE),
    SERVICE_ID: ("Service or software company", SERVICE),
}
BY_ID = {tile.id: tile for _name, tiles in TEMPLATES.values() for tile in tiles}

#: The rule on column names, in ``template_for``.
_FINISHED = {"merged", "closed", "completed", "finished", "resolved"}
_WORK = {"repository", "repo", "issue", "ticket", "task", "sprint", "assignee", "assignees"}
_GOODS = {"sku", "barcode", "stock", "inventory", "reorder"}


def template_for(columns: Mapping[str, Sequence[str]]) -> str:
    """Which template fits tables with these columns. A fixed rule, no model:

    ``service`` when one table says when work was finished (a column such as ``merged_at`` or
    ``completed_on``, beside one such as ``repository``, ``task_id`` or ``assignee``) and no
    table keeps goods (a column such as ``sku`` or ``reorder_level``). Otherwise ``trading``.
    """
    words = [
        {w for name in names for w in re.findall(r"[a-z]+", str(name).lower())}
        for names in columns.values()
    ]
    if any(found & _GOODS for found in words):
        return TRADING_ID
    works = any(found & _FINISHED and found & _WORK for found in words)
    return SERVICE_ID if works else TRADING_ID


# ---------------------------------------------------------------- kept fits
def _store(warehouse: Path, space_id: str) -> Path:
    if not _SPACE_ID.fullmatch(space_id):
        raise ValueError("space_id")
    root = os.environ.get("DMS_BUSINESS_VIEW_DIR", "").strip()
    return (Path(root) if root else Path(warehouse).parent / "business_view") / f"{space_id}.json"


def _load(path: Path) -> dict[str, Any]:
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def _lock_file(handle: Any) -> None:
    """Hold ``handle`` against other processes until it is closed."""
    if sys.platform == "win32":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX)


@contextmanager
def _held(path: Path) -> Iterator[None]:
    """One writer of ``path`` at a time, over threads and over processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, path.with_suffix(".lock").open("a+b") as handle:
        _lock_file(handle)
        yield


def _edit(path: Path, change: Callable[[dict[str, Any]], Any]) -> Any:
    """Read, ``change`` and write the kept file as one step. Returns what ``change`` does.

    Anything decided from the file (is it already there, is it full) is decided inside
    ``change``: a decision made on an earlier read is about a file that may have moved.
    """
    with _held(path):
        body = _load(path)
        out = change(body)
        part = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.part")
        part.write_text(json.dumps(body, ensure_ascii=False, default=str), encoding="utf-8")
        part.replace(path)
        return out


def _save(path: Path, change: Mapping[str, Any]) -> None:
    def merge(body: dict[str, Any]) -> None:
        for key, value in change.items():
            if isinstance(value, dict) and isinstance(body.get(key), dict):
                body[key] = {**body[key], **value}
            else:
                body[key] = value

    _edit(path, merge)


# ---------------------------------------------------------------- shape
def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def shape_problem(kind: str, rows: Sequence[Mapping[str, Any]]) -> str | None:
    """Why ``rows`` cannot draw this kind of tile, or None."""
    if not rows:
        return "no_rows"
    names = list(rows[0])
    numeric = [n for n in names if any(_is_number(r.get(n)) for r in rows)]
    if kind == "totals":
        return None if len(rows) == 1 and numeric else "not_one_row_of_figures"
    if kind in {"series", "rank"}:
        if len(names) < 2 or not numeric:
            return "needs_a_name_and_a_figure"
        return None if any(n not in numeric for n in names) else "needs_a_name_and_a_figure"
    return None if len(names) >= 2 else "needs_two_columns"


# ---------------------------------------------------------------- fit
def fit_tile(
    tile_id: str,
    *,
    space_id: str,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    chat: pp.Chat | None = None,
) -> dict[str, Any]:
    """Ask one tile's question on this Space and keep the SQL that answered it."""
    tile = BY_ID[tile_id]
    if warehouse is None or not Path(warehouse).exists():
        return {"id": tile_id, "status": "missing", "needs": tile.needs}
    scope = _Scope.of(space_id, Path(warehouse), grantable, dialect)
    model = chat if chat is not None else pp._guarded_ov()
    broke: list[str] = []
    wrote: list[str] = []

    def call(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            reply = model(*args, **kwargs)
        except Exception as exc:
            broke.append(type(exc).__name__)
            raise
        calls = pp._tool_calls(reply)
        wrote.extend(str(c["args"].get("sql") or "") for c in calls if c["name"] == "run_sql")
        return reply

    out = pp.run_plain(
        tile.question,
        warehouse=Path(warehouse),
        grantable=grantable,
        dialect=dialect,
        space_id=space_id,
        session_id=None,
        chat=call,
    )
    kept: dict[str, Any] = {"fitted_at": int(time.time()), "asked": tile.question}
    shown = _template(_load(_store(Path(warehouse), space_id)), scope)
    if out.get("fall_through") or (broke and out.get("abstained")):
        # The model did not answer. That says nothing about the data: keep no fit.
        return {"id": tile_id, "status": "model_unavailable"}
    sql = str(out.get("sql") or "").strip()
    rows = out.get("rows") or []
    envelope = out.get("envelope")
    said: Mapping[str, Any] = envelope if isinstance(envelope, Mapping) else {}
    reason = str(next(iter(said.get("assumptions") or []), ""))
    last = wrote[-1].strip() if wrote else ""
    if out.get("abstained") and last and _nothing_to_show(tile, last, reason, scope):
        # The refusal's own SQL has its table names taken out, so the writer's last
        # statement is kept, and view checks it again on every read.
        kept.update(status="ok", sql=last, why="")
    elif out.get("abstained") or not sql:
        absent = not out.get("abstained") or reason.startswith(_NO_DATA)
        kept.update(status="missing" if absent else "misfit", sql="", why=reason[:300])
    else:
        problem = shape_problem(tile.kind, rows)
        kept.update(status="misfit" if problem else "ok", sql=sql, why=problem or "")

    def keep(body: dict[str, Any]) -> None:
        if not body.get("tiles") and not body.get("template"):
            # The first fit settles it: a table added later does not swap the page.
            body["template"] = {"id": shown["id"], "by": "data"}
        body["tiles"] = {**(body.get("tiles") or {}), tile_id: kept}

    _edit(_store(Path(warehouse), space_id), keep)
    return {"id": tile_id, "status": kept["status"], "needs": tile.needs}


# ---------------------------------------------------------------- which template
def _columns(scope: _Scope) -> dict[str, list[str]]:
    """The column names of each granted table. Empty when the file cannot be read."""
    from dms_executor.ai_floor_direct import Db

    try:
        with Db(scope.warehouse, scope.dialect) as db:
            grants = {g.removeprefix("main.") for g in scope.grants}
            held = [t for t in db.tables() if t.lower() in grants]
            return {t: [str(c[0]) for c in db.columns(t)] for t in held}
    except Exception:  # noqa: BLE001 - nothing is known, so the first template is shown
        return {}


def _template(kept: Mapping[str, Any], scope: _Scope) -> dict[str, str]:
    """``{id, by}``: the person's choice, else the one fitted, else ``template_for``."""
    said = kept.get("template")
    if isinstance(said, Mapping) and said.get("id") in TEMPLATES:
        return {"id": str(said["id"]), "by": "person" if said.get("by") == "person" else "data"}
    if kept.get("tiles"):
        # Fitted before there was a second template, so it is the first one.
        return {"id": TRADING_ID, "by": "data"}
    return {"id": template_for(_columns(scope)), "by": "data"}


def _said_template(chosen: Mapping[str, str]) -> dict[str, Any]:
    return {
        "id": chosen["id"],
        "title": TEMPLATES[chosen["id"]][0],
        "chosen_by": chosen["by"],
        "options": [{"id": i, "title": title} for i, (title, _tiles) in TEMPLATES.items()],
    }


def choose_template(
    template_id: str, *, space_id: str, warehouse: Path | None
) -> dict[str, Any] | None:
    """Keep the person's choice. None when there is no such template or no data yet. What was
    fitted for the other template stays, so choosing it again brings it back as it was."""
    if template_id not in TEMPLATES or warehouse is None or not Path(warehouse).exists():
        return None
    chosen = {"id": template_id, "by": "person"}
    _save(_store(Path(warehouse), space_id), {"template": chosen})
    return _said_template(chosen)


# ---------------------------------------------------------------- view
@dataclass(frozen=True)
class _Scope:
    """The file and grants a statement is checked and run on."""

    space_id: str
    warehouse: Path
    grants: frozenset[str]
    dialect: str

    @classmethod
    def of(
        cls, space_id: str, warehouse: Path, grantable: set[str], dialect: str | None
    ) -> _Scope:
        from dms_executor.demo_warehouse import SERVING_DIALECT

        grants = frozenset(str(g).lower() for g in grantable if str(g).strip())
        return cls(space_id, warehouse, grants, dialect or SERVING_DIALECT)


def _read(sql: str, scope: _Scope) -> tuple[str, dict[str, Any] | None]:
    """(statement that ran, its result), or None for a statement that may not be shown."""
    statement, why = pp.clear_kept_sql(
        sql,
        warehouse=scope.warehouse,
        grantable=set(scope.grants),
        dialect=scope.dialect,
        space_id=scope.space_id,
    )
    # A filter value the data does not hold (now) is the last check. No rows is then the
    # true reading, and any row that still comes back rests on a filter that missed.
    absent = bool(why) and str(why).startswith("value_not_found")
    if why and not absent:
        return sql, None
    result, err = pp._execute(scope.warehouse, scope.dialect, statement, store=False)
    if err or result is None:
        return sql, None
    if pp._no_data_total(statement, scope.dialect, result["rows"]):
        result = {**result, "rows": []}
    return statement, None if absent and result["rows"] else result


def _tables_read(sql: str, scope: _Scope) -> list[str]:
    """The stored tables ``sql`` reads, quoted."""
    import sqlglot
    from sqlglot import exp

    from dms_executor.ai_floor_direct import _reads_cte

    try:
        tree = sqlglot.parse_one(sql, read=scope.dialect)
    except Exception:  # noqa: BLE001 - a statement we cannot read names no table
        return []
    names = {
        ".".join('"' + part.replace('"', '""') + '"' for part in (t.db, t.name) if part)
        for t in tree.find_all(exp.Table)
        if isinstance(t.this, exp.Identifier) and not _reads_cte(t, scope.dialect)
    }
    return sorted(names)


_CURRENCY = {"rm": "MYR", "myr": "MYR", "sgd": "SGD", "usd": "USD"}


def _currency(sql: str, dialect: str) -> str:
    """The one currency the columns behind ``sql`` name (``amount_rm``), or ''."""
    import sqlglot
    from sqlglot import exp

    try:
        columns = sqlglot.parse_one(sql, read=dialect).find_all(exp.Column)
    except Exception:  # noqa: BLE001 - a statement we cannot read names no currency
        return ""
    seen = {_CURRENCY[w] for c in columns for w in c.name.lower().split("_") if w in _CURRENCY}
    return seen.pop() if len(seen) == 1 else ""


def _as_of(sql: str, scope: _Scope) -> str:
    """The day the rows behind ``sql`` were read, when each table with a ``read_on`` date gives
    one, else ''. A week or month that this day falls in is not finished."""
    said: list[str] = []
    for table in _tables_read(sql, scope):
        probe = f"SELECT CAST(MAX(read_on) AS VARCHAR) AS d FROM {table}"
        got, err = pp._execute(scope.warehouse, scope.dialect, probe, store=False)
        if err or got is None or not got["rows"]:
            continue  # no such column: this table does not say
        said.append(str(got["rows"][0]["d"] or "")[:10])
    days = [d for d in said if re.fullmatch(r"\d{4}-\d\d-\d\d", d)]
    return min(days) if days and len(days) == len(said) else ""


def _left_out(sql: str, scope: _Scope) -> list[str]:
    """Rows an inner join drops because the other table has no match for them.

    A sale with a blank customer code disappears from "best customers" and nothing in the
    result shows it. For each plain join between two stored tables this counts such rows in
    the table the select adds up, or in its first table when it adds nothing up.
    """
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql, read=scope.dialect)
    except Exception:  # noqa: BLE001 - a statement we cannot read is not described
        return []
    ctes = {c.alias_or_name for c in tree.find_all(exp.CTE)}
    said: list[str] = []
    for select in tree.find_all(exp.Select):
        first = select.args.get("from_") or select.args.get("from")
        joins = select.args.get("joins") or []
        if first is None or not joins:
            continue
        tables = {
            t.alias_or_name: t
            for t in [first.this, *(j.this for j in joins)]
            if isinstance(t, exp.Table) and t.name not in ctes
        }
        added = {c.table for f in select.find_all(exp.Sum) for c in f.find_all(exp.Column)}
        for join in joins:
            on = join.args.get("on")
            if on is None or join.side or join.kind not in ("", "INNER"):
                continue
            pair = {c.table for c in on.find_all(exp.Column)}
            other = join.this.alias_or_name if isinstance(join.this, exp.Table) else ""
            if len(pair) != 2 or not pair <= tables.keys() or other not in pair:
                continue
            for name in sorted(pair & (added or {first.this.alias_or_name})):
                match = next(iter(pair - {name}))
                kept_t, match_t = tables[name], tables[match]
                probe = (
                    f"SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE NOT EXISTS ("
                    f"SELECT 1 FROM {match_t.sql(dialect=scope.dialect)} "
                    f"WHERE {on.sql(dialect=scope.dialect)})) AS lost "
                    f"FROM {kept_t.sql(dialect=scope.dialect)}"
                )
                got, err = pp._execute(scope.warehouse, scope.dialect, probe, store=False)
                if err or got is None or not got["rows"]:
                    continue
                row = got["rows"][0]
                lost, n = int(row["lost"]), int(row["n"])
                if lost:
                    said.append(
                        f"{lost} of {n} rows in {_table_word(kept_t.name)} have no match in "
                        f"{_table_word(match_t.name)}, so this figure leaves them out."
                    )
    return list(dict.fromkeys(said))


def _table_word(table: str) -> str:
    """``customers_c321e68e`` is ``customers`` to a person."""
    return re.sub(r"_[0-9a-f]{8}$", "", table).replace("_", " ")


def _nothing_to_show(tile: Tile, sql: str, reason: str, scope: _Scope) -> bool:
    """True when ``sql`` is sound and the refusal is only that the data has no rows for it.

    A list may be empty: nobody is overdue. A figure or a chart that comes back empty is
    the writer's miss, unless a table it reads holds no rows at all.
    """
    if not reason.startswith(("empty_result", "value_not_found")):
        return False
    if tile.kind != "table" or reason != "empty_result":
        some = [
            pp._execute(scope.warehouse, scope.dialect, f"SELECT 1 FROM {t} LIMIT 1", store=False)
            for t in _tables_read(sql, scope)
        ]
        if not any(got is not None and not got["rows"] for got, _err in some):
            return False
    _statement, result = _read(sql, scope)
    return result is not None and not result["rows"]


def _status(tile: Tile, kept: Mapping[str, Any] | None) -> str:
    """A fit made for an older wording of the question is done again, not shown as the answer.

    A fit from before the wording was kept says nothing about it, so it stays.
    """
    if kept is None:
        return "unfitted"
    if kept.get("asked", tile.question) != tile.question:
        return "refit"
    return str(kept.get("status") or "missing")


def _tile_body(tile: Tile, kept: Mapping[str, Any] | None, scope: _Scope) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": tile.id,
        "group": tile.group,
        "kind": tile.kind,
        "title": tile.title,
        "question": tile.question,
        "needs": tile.needs,
        "status": _status(tile, kept),
        "columns": [],
        "rows": [],
        "sql": "",
    }
    body.update({k: v for k, v in (("unit", tile.unit), ("every", tile.every)) if v})
    if kept is None or body["status"] != "ok":
        return body
    sql, result = _read(str(kept.get("sql") or ""), scope)
    if result is None:
        body["status"] = "refit"
        return body
    rows = result["rows"]
    body.update(
        sql=sql,
        columns=result["columns"],
        rows=[dict(r) for r in rows[-TILE_ROWS:]]
        if tile.kind == "series"
        else [dict(r) for r in rows[:TILE_ROWS]],
        row_count=len(rows),
    )
    if rows:
        body["currency"] = _currency(sql, scope.dialect)
        body["left_out"] = _left_out(sql, scope)
        read_on = _as_of(sql, scope)
        if read_on:
            body["as_of"] = read_on
    problem = shape_problem(tile.kind, rows)
    if problem:
        body["status"] = "empty" if problem == "no_rows" else "refit"
    return body


def view(
    *, space_id: str, warehouse: Path | None, grantable: set[str], dialect: str | None
) -> dict[str, Any]:
    """The page. Every figure on it is read under one lease, so the file is opened once."""
    with hold_lake_reads():
        return _view(space_id, warehouse, grantable, dialect)


def _view(
    space_id: str, warehouse: Path | None, grantable: set[str], dialect: str | None
) -> dict[str, Any]:
    if warehouse is None or not Path(warehouse).exists():
        return {"space_id": space_id, "tiles": [], "insights": None, "tables": 0}
    scope = _Scope.of(space_id, Path(warehouse), grantable, dialect)
    kept = _load(_store(Path(warehouse), space_id))
    held = kept.get("tiles")
    fits: dict[str, Any] = held if isinstance(held, dict) else {}
    chosen = _template(kept, scope)
    tiles = [_tile_body(t, fits.get(t.id), scope) for t in TEMPLATES[chosen["id"]][1]]
    # Advice and actions name what a tile showed: they go when the caller loses the tile.
    readable = {t["id"]: t for t in tiles if t["status"] in {"ok", "empty"}}
    actions = [a for a in _actions(kept) if a["tile"] in readable]
    advice = kept.get("insights")
    if isinstance(advice, dict):
        points = [p for p in advice.get("points") or [] if p.get("tile") in readable]
        advice = {**advice, "points": _marked(points, actions)}
    return {
        "space_id": space_id,
        "tiles": tiles,
        "insights": advice,
        "actions": [{**a, **_figure_now(readable[a["tile"]], a, scope)} for a in actions],
        "tables": len(scope.grants),
        "template": _said_template(chosen),
    }


# ---------------------------------------------------------------- actions
def _actions(kept: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The actions being followed, newest first."""
    held = kept.get("actions")
    found = [a for a in held.values() if a] if isinstance(held, dict) else []
    return sorted(found, key=lambda a: int(a.get("started_at") or 0), reverse=True)


def _is_for(action: Mapping[str, Any], point: Mapping[str, Any]) -> bool:
    """An action is for a point when both say the same thing about the same subject."""
    return all(str(action.get(k) or "") == str(point.get(k) or "") for k in _POINT_KEY)


#: What makes two points one. The headline alone is wording: "Chase them" fits anyone.
_POINT_KEY = ("headline", "tile", "subject")


def _marked(
    points: Sequence[Mapping[str, Any]], actions: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The points, each saying whether the owner is already on it."""
    return [{**p, "taken": any(_is_for(a, p) for a in actions)} for p in points]


def _name_held(tile: Mapping[str, Any], subject: str, scope: _Scope) -> bool:
    """True when a table this tile reads still holds ``subject`` as a text value.

    A tile shows a customer by name and nothing else, so a name that is not on the list
    reads the same whether the customer paid or was renamed. The stored tables tell them
    apart: a customer who paid is still in them.
    """
    from dms_executor.ai_floor_direct import Db

    if not subject or tile["kind"] == "totals":
        return False
    db = Db(scope.warehouse, scope.dialect)
    try:
        for table in _tables_read(tile["sql"], scope):
            cur = db.con.execute(f"SELECT * FROM {table} LIMIT 0")
            names = [str(c[0]).replace('"', '""') for c in cur.description or []]
            match = " OR ".join(f'CAST("{n}" AS VARCHAR) = ?' for n in names)
            found = db.con.execute(
                f"SELECT 1 FROM {table} WHERE {match} LIMIT 1", [subject] * len(names)
            )
            if found.fetchone():
                return True
    except Exception:  # noqa: BLE001 - not shown to be there, so nothing is claimed
        return False
    finally:
        db.close()
    return False


def _followed(tile: Mapping[str, Any], subject: str) -> tuple[str, Any] | None:
    """The column and value an action on ``subject`` in this tile follows."""
    rows = tile["rows"]
    if tile["kind"] != "totals":
        rows = [r for r in rows if subject and subject in {str(v) for v in r.values()}]
    if not rows:
        return None
    figures = [c for c in tile["columns"] if any(_is_number(r.get(c)) for r in tile["rows"])]
    if not figures:
        return None
    column = figures[min(BY_ID[tile["id"]].follow, len(figures) - 1)]
    return column, _plain(rows[0].get(column))


def _figure_now(
    tile: Mapping[str, Any], action: Mapping[str, Any], scope: _Scope
) -> dict[str, Any]:
    """The action's figure now. ``gone``: the subject left the list and is still a name in
    the data. ``lost``: the figure cannot be read, for example after a rename, so nothing
    is known about it."""
    if action.get("before") is None:
        return {"now": None, "gone": False, "lost": False}
    subject = str(action.get("subject") or "")
    got = _followed(tile, subject)
    if got:
        return {"now": got[1], "gone": False, "lost": False}
    gone = _name_held(tile, subject, scope)
    return {"now": None, "gone": gone, "lost": not gone}


def follow(
    headline: str,
    *,
    space_id: str,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
) -> dict[str, Any] | None:
    """Take up one kept point. None when no such point is on the page now."""
    seen = view(space_id=space_id, warehouse=warehouse, grantable=grantable, dialect=dialect)
    points = (seen["insights"] or {}).get("points") or []
    point = next((p for p in points if p["headline"] == headline), None)
    if point is None or warehouse is None:
        return None
    tile = next(t for t in seen["tiles"] if t["id"] == point["tile"])
    readable = {t["id"] for t in seen["tiles"] if t["status"] in {"ok", "empty"}}
    got = _followed(tile, str(point.get("subject") or ""))
    action = {
        "id": uuid.uuid4().hex,
        "headline": point["headline"],
        "do_next": point["do_next"],
        "tile": point["tile"],
        "subject": str(point.get("subject") or ""),
        "column": got[0] if got else "",
        "before": got[1] if got else None,
        "started_at": int(time.time()),
    }

    def take(body: dict[str, Any]) -> dict[str, Any]:
        now = [a for a in _actions(body) if a["tile"] in readable]
        held = next((a for a in now if _is_for(a, action)), None)
        if held is not None:
            return held
        if len(now) >= MAX_ACTIONS:
            raise ValueError("too_many_actions")
        body["actions"] = {**(body.get("actions") or {}), str(action["id"]): action}
        return action

    kept = _edit(_store(Path(warehouse), space_id), take)
    scope = _Scope.of(space_id, Path(warehouse), grantable, dialect)
    return {**kept, **_figure_now(tile, kept, scope)}


def unfollow(action_id: str, *, space_id: str, warehouse: Path | None) -> bool:
    if warehouse is None:
        return False
    store = _store(Path(warehouse), space_id)
    if not store.exists():
        return False
    return bool(_edit(store, lambda body: (body.get("actions") or {}).pop(action_id, None)))


# ---------------------------------------------------------------- insights
_INSIGHT_PROMPT = (
    "You advise the owner of this business. Below are tiles from their dashboard, each with "
    "its rows. Call give_insights with up to {n} points, the one that matters most first. Each "
    "point: headline (under 12 words, plain words, says what is happening), because (one "
    "sentence with the figures that show it), do_next (one concrete action for this week), "
    "tile (the id of the tile the figures come from), tone (risk, chance or steady). Use only "
    "figures that appear in that tile's rows, written with the digits as they are in the rows "
    "or rounded to whole numbers. Write every number in digits with nothing joined to it: no "
    "number words, no k or m, no x for times, no 1st. Do not add, subtract or work out a "
    "percentage. A month or week that "
    "is still running is lower because it is not finished; do not call that a fall. Compare "
    "things only when both figures are in the rows. Say \"most\" or \"half\" only when the rows "
    "themselves show it for the whole, not for the top ten alone. Copy DMSMASK tokens exactly. "
    "Say nothing you cannot see in the rows. Set subject to the one customer, product, "
    "supplier or deal the point is about, copied exactly from the rows, or leave it empty. "
    "A tried block lists steps the owner has started, with the figure then and now. Do not "
    "repeat a step that is under way unless its figure got worse. When a figure moved the "
    "right way, you may suggest the same step for another name in the rows. When "
    "name_not_found is true the name is no longer in the data, often a rename, so nothing is "
    "known about its figure. Never quote a "
    "figure from the tried block and never say a step caused a change."
)


def _insight_tool() -> list[dict[str, Any]]:
    text = {"type": "string"}
    point = {
        "type": "object",
        "properties": {
            "headline": text,
            "because": text,
            "do_next": text,
            "tile": text,
            "tone": {"type": "string", "enum": ["risk", "chance", "steady"]},
            "subject": text,
        },
        "required": ["headline", "because", "do_next", "tile", "tone"],
        "additionalProperties": False,
    }
    return [
        pp._tool(
            "give_insights",
            "Return the points for the owner, the most important first.",
            {"insights": {"type": "array", "items": point}},
            ["insights"],
        )
    ]


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, float):
        return round(value, 2)
    return value


def insights(
    *,
    space_id: str,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    chat: pp.Chat | None = None,
) -> dict[str, Any]:
    from dms_core.pii import Masker

    from dms_executor import plain_figures as pf

    seen = view(space_id=space_id, warehouse=warehouse, grantable=grantable, dialect=dialect)
    tiles = {t["id"]: t for t in seen["tiles"] if t["status"] == "ok"}
    if warehouse is None or not tiles:
        return {"points": [], "dropped": 0, "failed": "no_tiles"}
    masker = Masker()
    masker.token_columns = {}  # type: ignore[attr-defined]
    parts, shown = [], {}
    for tile in tiles.values():
        rows = tile["rows"][-INSIGHT_ROWS:] if tile["kind"] == "series" else tile["rows"]
        rows = [{k: _plain(v) for k, v in r.items()} for r in rows[:INSIGHT_ROWS]]
        masked = [pp._mask_row(masker, r) for r in rows]
        shown[tile["id"]] = (rows, masked, str(tile.get("sql") or ""))
        body = json.dumps(masked, default=str, ensure_ascii=False)
        parts.append(f'<tile id="{tile["id"]}" title="{tile["title"]}">\n{pp._xml(body)}\n</tile>')
    tried = []
    for a in seen["actions"]:
        # The step's own wording stays here: it may hold a personal value in free text.
        item = {k: a[k] for k in ("tile", "before", "now")}
        name = pp._mask_row(masker, {"subject": a["subject"]})["subject"]
        days = max(0, int(time.time()) - int(a["started_at"])) // 86400
        item |= {"left_the_list": a["gone"], "name_not_found": a["lost"]}
        tried.append({**item, "subject": name, "days_ago": days})
    if tried:
        body = json.dumps(tried, default=str, ensure_ascii=False)
        parts.append(f"<tried>\n{pp._xml(body)}\n</tried>")
    messages = [
        {"role": "system", "content": _INSIGHT_PROMPT.format(n=MAX_INSIGHTS)},
        {"role": "user", "content": "\n".join(parts)},
    ]
    call = chat if chat is not None else pp._guarded_ov()
    try:
        reply = call(messages, tools=_insight_tool(), timeout=pp.STATEMENT_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - said on the page; the tiles still stand
        return {"points": [], "dropped": 0, "failed": type(exc).__name__}
    found = [c["args"].get("insights") for c in pp._tool_calls(reply)]
    raw = next((f for f in found if isinstance(f, list)), [])
    points: list[dict[str, Any]] = []
    dropped = unread = 0
    for item in raw[: MAX_INSIGHTS * 2]:
        if len(points) == MAX_INSIGHTS:
            break
        if not isinstance(item, Mapping) or item.get("tile") not in shown:
            dropped += 1
            continue
        rows, masked, sql = shown[str(item["tile"])]
        said = {k: str(item.get(k) or "").strip() for k in ("headline", "because", "do_next")}
        text = {k: str(masker.unmask(v)) for k, v in said.items()}
        whole = " ".join((text["headline"], text["because"]))
        if (
            not all(said.values())
            or "DMSMASK_" in json.dumps(text)
            or pf.first_unbacked_literal(whole, rows, masked_rows=masked, sql=sql) is not None
            or pf.first_unbacked_literal(
                text["do_next"], rows, _DAYS, masked_rows=masked, sql=sql
            )
            is not None
            or pf.unread_digit(f"{whole} {text['do_next']}", rows) is not None
        ):
            dropped += 1
            continue
        tone = item.get("tone") if item.get("tone") in {"risk", "chance", "steady"} else "steady"
        subject = str(masker.unmask(str(item.get("subject") or "").strip()))
        if subject not in {str(v) for r in rows for v in r.values()}:
            subject = ""
        heads = {p["headline"] for p in points}
        if text["headline"] in heads:
            # A point is taken up by its headline, so each one on the page is its own.
            text["headline"] += f": {subject or tiles[str(item['tile'])]['title']}"
        if text["headline"] in heads or len(text["headline"]) > MAX_HEADLINE:
            dropped += 1
            continue
        backed = _quantities_backed(said, rows, masked, call, sql=sql)
        if not backed:
            # As on the ask path, a point the check could not read is not served.
            unread += backed is None
            dropped += 1
            continue
        points.append({**text, "tile": item["tile"], "tone": tone, "subject": subject})
    if unread and not points:
        # Nothing was checked, so nothing was learned: the advice kept before stands.
        return {"points": [], "dropped": dropped, "failed": pf.CHECK_UNAVAILABLE}
    made: dict[str, Any] = {
        "points": points,
        "dropped": dropped,
        "failed": "",
        "made_at": int(time.time()),
    }
    _save(_store(Path(warehouse), space_id), {"insights": made})
    return {**made, "points": _marked(points, seen["actions"])}


def _quantities_backed(
    said: Mapping[str, str],
    rows: Sequence[Mapping[str, Any]],
    masked: Sequence[Mapping[str, Any]],
    call: pp.Chat,
    *,
    sql: str = "",
) -> bool | None:
    """Whether the rows back every quantity a model reads in this point, in digits or in
    words. None when the reader gave no list. It sees the masked text only."""
    from dms_executor import plain_figures as pf

    block = "\n".join(f"<{k}>\n{pp._xml(v)}\n</{k}>" for k, v in said.items())
    stated, _cost = pf._stated(block, call)
    if stated is None:
        return None
    # A step may name a few days or people, in digits, once for each time it does.
    small = pf.question_literals(_DAYS)
    for value in pf.question_literals(said["do_next"]):
        if value in small and value in stated:
            stated.remove(value)
    claims = f"{said['headline']} {said['because']}"
    return pf.unbacked_quantity(stated, claims, rows, masked_rows=masked, sql=sql) is None


#: Counts of days or people an action may name ("call the top 3 this week").
_DAYS = "1 2 3 5 7 10 14 30"
