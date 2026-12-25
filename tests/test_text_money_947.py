"""TEXT-MONEY-01 (dms#947): a total over money typed as text is whole, or it is not served.

A customer uploads a sheet where some amounts are text (``1,200``, ``RM 5000``, ``TBC``) and
asks for the total. The writer's ``SUM(TRY_CAST(cost AS DOUBLE))`` turned every cell it could
not read into NULL, and DMS served 300 where the sheet says 6,500, with nothing beside it.

Every case uploads through ``POST /v1/studio/ingest-batch`` and asks through
``POST /v1/chat/ask`` with a scripted model, then asserts the envelope, the rendered text
and the returned rows (rules 10 and 10a). Every expected figure is worked out by hand in a
comment. No live model.
"""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor import parse_coverage, plain_path
from dms_executor.envelope import assert_envelope_valid
from dms_executor.text_numbers import read_cell
from onto_rig import Model, Rig, _call

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
Q = "What is the total cost?"
NAIVE = "TRY_CAST(cost AS DOUBLE)"
#: Reads separators and the RM mark, not TBC.
READS = "TRY_CAST(TRIM(REPLACE(REPLACE(cost, 'RM', ''), ',', '')) AS DOUBLE)"
#: Strips every letter and symbol: the blunt repair a model reaches for.
BLUNT = "TRY_CAST(REGEXP_REPLACE(cost, '[^0-9.]', '', 'g') AS DOUBLE)"

JOBS = [("A", "North", "1,200"), ("B", "North", "RM 5000"), ("C", "South", 300)]


class _Writer(Model):
    """Runs the planted statements in order, then words the first figure of the rows."""

    def __init__(self) -> None:
        super().__init__()
        self.plan: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **kw: Any) -> Any:
        names = {t["function"]["name"] for t in tools or []}
        if "return_answer" in names or "list_quantities" in names:
            return super().__call__(messages, tools=tools, **kw)
        self.sent.append({"messages": json.loads(json.dumps(messages, default=str))})
        return _call("run_sql", {"sql": self.plan.pop(0) if len(self.plan) > 1 else self.plan[0]})

    @property
    def told(self) -> str:
        """Every tool reply the model has been shown."""
        return "\n".join(
            str(m.get("content"))
            for sent in self.sent
            for m in sent["messages"]
            if m.get("role") == "tool"
        )


class _Desk:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rig = Rig(tmp_path, monkeypatch)
        monkeypatch.delenv("DMS_ONTO_ASK", raising=False)
        monkeypatch.setenv(plain_path.FLAG, "1")
        self.model = _Writer()
        monkeypatch.setattr(plain_path, "_guarded_ov", lambda: self.model)
        plain_path.reset_cache()
        self.space = self.rig.first_space

    def upload(self, name: str, body: bytes, kind: str = "text/csv") -> None:
        got = self.rig.client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": self.space},
            files=[("files", (name, body, kind))],
        )
        assert got.status_code == 200 and got.json()["ingested"] == 1, got.text

    def csv(self, rows: list[tuple[Any, ...]], head: str = "item,region,cost") -> None:
        lines = [head, *(",".join(f'"{v}"' for v in row) for row in rows)]
        self.upload("jobs.csv", "\n".join(lines).encode() + b"\n")

    def ask(self, *plan: str, question: str = Q) -> dict[str, Any]:
        self.model.plan = list(plan)
        self.model.sent.clear()
        env = self.rig.ask(question, self.space)
        assert_envelope_valid(env)
        return env

    def pick(self, env: dict[str, Any], n: int) -> dict[str, Any]:
        card = env["clarify"]
        res = self.rig.client.post(
            "/v1/chat/clarify/pick",
            json={"clarify_id": card["clarify_id"], "reading_id": card["readings"][n]["id"]},
        )
        assert res.status_code == 200, res.text
        picked = res.json()
        assert_envelope_valid(picked)
        return dict(picked)


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    monkeypatch.delenv(parse_coverage.FLAG, raising=False)
    monkeypatch.delenv("DMS_PLAIN_REASONS", raising=False)
    return _Desk(tmp_path, monkeypatch)


def _total(expr: str, where: str = "", agg: str = "SUM") -> str:
    return f"SELECT {agg}({expr}) AS total FROM bronze.jobs{where}"


def _served(env: dict[str, Any], rows: list[dict[str, Any]], *said: str) -> None:
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["badge"] == plain_path.PLAIN_BADGE
    assert env["rows"] == rows, env["rows"]
    for figure in said:
        assert figure in env["text"].replace(",", ""), env["text"]


def _held(env: dict[str, Any], *said: str) -> str:
    """No figure anywhere on the envelope, and the text says why."""
    assert env["abstained"] is True, (env["rows"], env["text"])
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env["text"])
    assert text.startswith(("I did not give a figure", "The column")), text
    assert "no_parseable_value" not in text and "gap:" not in text, text
    for part in said:
        assert part in text, text
    return text


# -- the reported case --------------------------------------------------------------------


def _xlsx(rows: list[tuple[Any, ...]]) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.active.append(["item", "region", "cost"])
    for row in rows:
        book.active.append(list(row))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_300_is_never_served_for_6500(desk: _Desk, kind: str) -> None:
    """The writer never learns: the count, the cells and the choice, not 300."""
    table = "bronze.jobs"
    if kind == "csv":
        desk.csv(JOBS)
    else:
        desk.upload("jobs.xlsx", _xlsx(JOBS), XLSX)
        found = desk.rig.sql(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'bronze' "
            "AND table_name ILIKE 'jobs%'"
        )
        table = f"bronze.{found[0][0]}"
    sql = f"SELECT SUM({NAIVE}) AS total FROM {table}"
    assert desk.rig.sql(sql) == [(300.0,)], "the wrong figure the defect served"
    env = desk.ask(sql)
    text = _held(env, "2 of the 3 filled cells in cost", "'1,200'", "'RM 5000'")
    assert "300" not in text
    # The cells do state numbers, so a figure without them is not a choice either.
    offered = [r["text"] for r in env["clarify"]["readings"]]
    assert offered == ["Show me the rows where cost could not be read"]


def test_the_writer_is_told_once_and_its_whole_total_is_served(desk: _Desk) -> None:
    desk.csv(JOBS)
    env = desk.ask(_total(NAIVE), _total(READS))
    _served(env, [{"total": 6500.0}], "6500")  # 1200 + 5000 + 300
    assert "2 of its 3 filled cells" in desk.model.told and "'RM 5000'" in desk.model.told
    assert "Left out" not in env["text"]


def test_the_schema_the_writer_reads_says_how_the_cells_are_written(desk: _Desk) -> None:
    desk.csv([*JOBS, ("D", "South", "TBC")])
    desk.ask(_total(READS))
    system = json.dumps(desk.model.sent[0]["messages"][0], default=str)
    assert "1 of 4 filled cells are plain numbers" in system
    assert "2 are numbers written another way" in system and "1 hold no number" in system
    # The original text is what is stored: nothing was changed on the way in.
    stored = {r[0] for r in desk.rig.sql("SELECT cost FROM bronze.jobs")}
    assert stored == {"1,200", "RM 5000", "300", "TBC"}


# -- how a cell can be written ------------------------------------------------------------


@pytest.mark.parametrize(
    ("cells", "expr", "total"),
    [
        (("1,200", "2,300,000", "50"), READS, 2301250.0),  # 1200 + 2300000 + 50
        (("RM 5000", "RM1,000", "20"), READS, 6020.0),  # 5000 + 1000 + 20
        (("5000 RM", "1,000RM", "20"), READS, 6020.0),
        (
            ("(500)", "1,200", "RM (100)"),
            "CASE WHEN cost LIKE '%(%' THEN -1 ELSE 1 END * " + BLUNT,
            600.0,  # -500 + 1200 - 100
        ),
        (("10%", "20%", "30%"), BLUNT, 60.0),  # 10 + 20 + 30
        (
            ("1.200,50", "300,25", "1.000.000,00"),
            "TRY_CAST(REPLACE(REPLACE(cost, '.', ''), ',', '.') AS DOUBLE)",
            1001500.75,  # 1200.50 + 300.25 + 1000000
        ),
    ],
    ids=["thousands", "prefix", "suffix", "brackets", "percent", "decimal_comma"],
)
def test_a_statement_that_reads_every_cell_is_served(
    desk: _Desk, cells: tuple[str, ...], expr: str, total: float
) -> None:
    desk.csv([(f"i{n}", "North", c) for n, c in enumerate(cells)])
    env = desk.ask(_total(expr))
    _served(env, [{"total": pytest.approx(total)}])
    assert "Left out" not in env["text"]


@pytest.mark.parametrize(
    ("cells", "expr", "said"),
    [
        # Parsed, and wrong: 1.2005 for 1200.50, 500 for -500, 1.2 for 1200.
        (("1.200,50", "300"), "TRY_CAST(REPLACE(cost, ',', '') AS DOUBLE)", "'1.200,50'"),
        (("(500)", "1200"), BLUNT, "'(500)'"),
        (("500-", "1200"), BLUNT, "'500-'"),
        (("1.200", "300,50"), "TRY_CAST(REPLACE(cost, ',', '.') AS DOUBLE)", "'1.200'"),
    ],
    ids=["decimal_comma", "brackets", "trailing_minus", "dot_thousands"],
)
def test_a_cell_read_as_another_number_is_not_served(
    desk: _Desk, cells: tuple[str, ...], expr: str, said: str
) -> None:
    desk.csv([(f"i{n}", "North", c) for n, c in enumerate(cells)])
    env = desk.ask(_total(expr))
    _held(env, "could not be read correctly as a number", said)
    # A misread cell is in the figure already, so "without it" is not on offer.
    offered = [r["text"] for r in (env.get("clarify") or {}).get("readings", [])]
    assert not any(t.startswith("Give the figure") for t in offered), offered


@pytest.mark.parametrize(
    "cells",
    [("RM 5000", "USD 200"), ("S$100", "$100"), ("€50", "£50"), ("10%", "5")],
)
def test_two_currencies_are_never_added(desk: _Desk, cells: tuple[str, ...]) -> None:
    desk.csv([(f"i{n}", "North", c) for n, c in enumerate(cells)])
    env = desk.ask(_total(BLUNT))
    _held(env, "cannot be added together")
    assert not env.get("clarify")


def test_two_currencies_in_two_groups_are_served(desk: _Desk) -> None:
    desk.csv([("a", "MY", "RM 5000"), ("b", "US", "USD 200"), ("c", "MY", "RM 1,000")])
    env = desk.ask(
        f"SELECT region, SUM({BLUNT}) AS total FROM bronze.jobs GROUP BY region ORDER BY region",
        question="What is the total cost by region?",
    )
    _served(env, [{"region": "MY", "total": 6000.0}, {"region": "US", "total": 200.0}])


# -- cells that hold no number ------------------------------------------------------------

WITH_TBC = [*JOBS, ("D", "South", "TBC"), ("E", "East", "-")]


def test_tbc_and_dash_are_counted_and_the_person_chooses(desk: _Desk) -> None:
    desk.csv(WITH_TBC)
    env = desk.ask(_total(READS))
    _held(env, "2 of the 5 filled cells in cost", "'-'", "'TBC'")
    assert env["route"] == "needs_clarification"
    first, second = env["clarify"]["readings"]
    assert first["text"] == "Give the figure without the 2 cells in cost that could not be read"
    assert "sql" not in first, "the statement stays server side"

    taken = desk.pick(env, 0)
    _served(taken, [{"total": 6500.0}], "6500")  # 1200 + 5000 + 300
    assert (
        "Left out: 2 of the 5 filled cells in cost, because the cells could not be read as a "
        "number ('-', 'TBC')." in taken["text"]
    ), taken["text"]

    env = desk.ask(_total(READS))
    shown = desk.pick(env, 1)
    assert shown["abstained"] is False, shown["text"]
    assert sorted(r["cost"] for r in shown["rows"]) == ["-", "TBC"]


@pytest.mark.parametrize(
    "where",
    [
        f" WHERE {READS} IS NOT NULL",
        " WHERE cost <> 'TBC' AND cost <> '-'",
        " WHERE regexp_matches(cost, '[0-9]')",
    ],
    ids=["not_null", "by_name", "by_pattern"],
)
def test_the_writer_cannot_answer_the_refusal_by_dropping_the_rows(
    desk: _Desk, where: str
) -> None:
    desk.csv(WITH_TBC)
    env = desk.ask(_total(READS), _total(READS, where))
    _held(env, "2 of the 5 filled cells in cost")


def test_a_cte_or_a_zero_cannot_hide_the_cells(desk: _Desk) -> None:
    desk.csv(WITH_TBC)
    for sql in (
        f"WITH n AS (SELECT region, {READS} AS c FROM bronze.jobs) "
        "SELECT SUM(c) AS total FROM n WHERE c IS NOT NULL",
        f"SELECT COALESCE(SUM(COALESCE({READS}, 0)), 0) AS total FROM bronze.jobs",
        f"SELECT SUM(CASE WHEN cost IN ('TBC', '-') THEN 0 ELSE {READS} END) AS total "
        "FROM bronze.jobs",
    ):
        _held(desk.ask(sql), "2 of the 5 filled cells in cost")


@pytest.mark.parametrize(
    ("counted", "rows"),
    [
        ("(region = 'North')::INT", 2),
        ("(region LIKE 'N%' AND item <> 'Z')::INT", 2),
        ("(CASE WHEN region = 'North' THEN 1 ELSE 0 END)::INT", 2),
        ("COALESCE(region = 'North', FALSE)::INT", 2),
        ("starts_with(region, 'N')::DOUBLE", 2),
        ("(length(region) = 5)::INT", 3),
    ],
)
def test_a_count_made_from_a_text_column_is_not_a_number_read_from_it(
    desk: _Desk, counted: str, rows: int
) -> None:
    # Casting a yes or no to 1 or 0 is the usual way to count. It was refused as text.
    desk.csv(JOBS)
    env = desk.ask(f"SELECT SUM({counted}) AS jobs FROM bronze.jobs", question="How many jobs?")
    _served(env, [{"jobs": rows}], str(rows))


@pytest.mark.parametrize(
    "hidden",
    [
        "TRY_CAST(CASE WHEN region = 'South' THEN '0' ELSE cost END AS DOUBLE)",
        "TRY_CAST(COALESCE(cost, '0') AS DOUBLE)",
        "TRY_CAST(IF(item = 'C', '0', cost) AS DOUBLE)",
    ],
)
def test_text_handed_through_a_branch_is_still_read(desk: _Desk, hidden: str) -> None:
    desk.csv(JOBS)
    _held(desk.ask(_total(hidden)))


def test_nothing_to_read_at_all(desk: _Desk) -> None:
    desk.csv(WITH_TBC)
    where = " WHERE region = 'East'"
    env = desk.ask(f"SELECT COALESCE(SUM({READS}), 0) AS total FROM bronze.jobs{where}")
    _held(env, "the only filled cell in cost", "'-'")


# -- the other aggregates, groups and filters -----------------------------------------------


@pytest.mark.parametrize(
    ("agg", "value"),
    [("AVG", 2166.6666666666665), ("MAX", 5000.0), ("MIN", 300.0)],  # 6500 / 3
)
def test_every_aggregate_is_held_and_served_alike(desk: _Desk, agg: str, value: float) -> None:
    desk.csv(JOBS)
    _held(desk.ask(_total(NAIVE, agg=agg)), "2 of the 3 filled cells in cost")
    _served(desk.ask(_total(READS, agg=agg)), [{"total": pytest.approx(value)}])


def test_a_grouped_total(desk: _Desk) -> None:
    desk.csv([*JOBS, ("D", "South", "TBC")])
    by = "SELECT region, SUM({}) AS total FROM bronze.jobs{} GROUP BY region ORDER BY region"
    asked = "What is the total cost by region?"
    _held(desk.ask(by.format(READS, ""), question=asked), "1 of the 4 filled cells", "'TBC'")
    env = desk.ask(by.format(READS, " WHERE item <> 'D'"), question=asked)
    # North 1200 + 5000, South 300.
    _served(env, [{"region": "North", "total": 6200.0}, {"region": "South", "total": 300.0}])


def test_a_filter_that_leaves_the_bad_cells_out_is_served(desk: _Desk) -> None:
    desk.csv(WITH_TBC)
    env = desk.ask(_total(READS, " WHERE region = 'North'"), question="Total cost in North?")
    _served(env, [{"total": 6200.0}], "6200")  # 1200 + 5000
    assert "Left out" not in env["text"]
    env = desk.ask(_total(READS, " WHERE cost <> 'TBC' AND region = 'South'"))
    _served(env, [{"total": 300.0}])


def test_a_count_over_a_cast_filter_that_cannot_compare(desk: _Desk) -> None:
    """Two jobs cost more than 1,000 and the filter saw neither."""
    desk.csv([*JOBS, ("D", "South", "TBC")])
    count = "SELECT COUNT(*) AS jobs FROM bronze.jobs WHERE {} > 1000"
    asked = "How many jobs cost more than 1000?"
    _held(desk.ask(count.format(NAIVE), question=asked), "2 cells there could not be read")
    _served(desk.ask(count.format(READS), question=asked), [{"jobs": 2}])  # 1200, 5000


# -- controls: nothing changes ------------------------------------------------------------


@pytest.mark.parametrize("cells", [("100", "200.5", "-50"), ("100", "", "200.5", " ", "-50")])
def test_plain_numbers_and_empty_cells_answer_as_before_with_one_query(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, cells: tuple[str, ...]
) -> None:
    desk.csv([(f"i{n}", "North", c) for n, c in enumerate([*cells])])
    desk.rig.sql("SELECT 1")
    probes: list[str] = []
    real = parse_coverage._probe_sql

    def counted(*args: Any, **kwargs: Any) -> str:
        probes.append(real(*args, **kwargs))
        return probes[-1]

    monkeypatch.setattr(parse_coverage, "_probe_sql", counted)
    kind = desk.rig.sql("SELECT typeof(cost) FROM bronze.jobs LIMIT 1")[0][0]
    on = desk.ask(_total(NAIVE))
    _served(on, [{"total": 250.5}], "250.5")  # 100 + 200.5 - 50
    assert len(probes) == (1 if kind == "VARCHAR" else 0), (kind, probes)
    monkeypatch.setenv(parse_coverage.FLAG, "0")
    plain_path.reset_cache()
    off = desk.ask(_total(NAIVE))
    for key in ("text", "rows", "values", "badge", "sql_used", "assumptions"):
        assert on[key] == off[key], key


def test_the_flag_at_zero_turns_the_check_off(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(parse_coverage.FLAG, "0")
    desk.csv(JOBS)
    env = desk.ask(_total(NAIVE))
    assert env["rows"] == [{"total": 300.0}], "the defect, kept visible"


def test_no_example_is_quoted_from_a_pay_column(desk: _Desk) -> None:
    desk.csv([("Ali", "1,200"), ("Mei", "RM 5000"), ("Tan", "300")], head="staff,salary")
    env = desk.ask("SELECT SUM(TRY_CAST(salary AS DOUBLE)) AS total FROM bronze.jobs")
    text = _held(env, "2 of the 3 filled cells in salary")
    said = text + json.dumps(env.get("assumptions")) + desk.model.told
    for cell in ("1,200", "RM 5000"):
        assert cell not in said, said


# -- a connected database -----------------------------------------------------------------


def test_a_text_column_in_a_database_that_casts_in_silence(tmp_path: Path) -> None:
    """SQLite reads 'RM 5000' as 0 and '1,200' as 1: no NULL, and 301 for 6,500."""
    db = tmp_path / "shop.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE jobs (item TEXT, cost TEXT)")
    con.executemany("INSERT INTO jobs VALUES (?, ?)", [(i, str(c)) for i, _r, c in JOBS])
    con.commit()
    wrong = "SELECT SUM(CAST(cost AS REAL)) AS total FROM jobs"
    assert con.execute(wrong).fetchone() == (301.0,)
    con.close()
    reads = "CAST(REPLACE(REPLACE(cost, 'RM ', ''), ',', '') AS REAL)"
    whole = f"SELECT SUM({reads}) AS total FROM jobs"

    def ask(*plan: str) -> dict[str, Any]:
        plain_path.reset_cache()
        model = _Writer()
        model.plan = list(plan)
        out = plain_path.run_plain(
            Q, warehouse=db, grantable={"jobs"}, dialect="sqlite", chat=model
        )
        assert_envelope_valid(out["envelope"])
        return dict(out["envelope"])

    for sql in (wrong, "SELECT SUM(cost) AS total FROM jobs"):
        _held(ask(sql), "2 of the 3 filled cells in cost", "'RM 5000'")
    _served(ask(wrong, whole), [{"total": 6500.0}], "6500")


# -- the second reading --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cell", "value", "mark"),
    [
        ("1,200.50", 1200.5, None),
        ("1.200,50", 1200.5, None),
        ("1 200,50", 1200.5, None),
        ("1'200", 1200.0, None),
        ("12,34,567", 1234567.0, None),
        ("RM 5000", 5000.0, "MYR"),
        ("5000 MYR", 5000.0, "MYR"),
        ("RM -500", -500.0, "MYR"),
        ("(RM 500)", -500.0, "MYR"),
        ("500-", -500.0, None),
        ("500.-", 500.0, None),
        ("RM500/-", 500.0, "MYR"),
        ("S$12", 12.0, "SGD"),
        ("5k", 5000.0, None),
        ("15%", 15.0, "%"),
        (".50", 0.5, None),
    ],
)
def test_read_cell(cell: str, value: float, mark: str | None) -> None:
    got = read_cell(cell)
    assert got is not None and got.values[0] == pytest.approx(value) and got.mark == mark


@pytest.mark.parametrize("cell", ["TBC", "-", "", "N/A", "2026-01-02", "10-20", "3/4", "1,2,3"])
def test_a_cell_that_states_no_number(cell: str) -> None:
    assert read_cell(cell) is None
