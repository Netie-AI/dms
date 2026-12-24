"""A live statement keeps the meaning DuckDB gives it, or it is not sent. No server needed.

``test_same_meaning_live.py`` compares answers with real servers. Here: which statements
are sent whole and which are computed in DMS, for each server; what the sent SQL must not
contain; and the figure, text and rows of one ask over a MySQL double.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import duckdb
import pytest
import sqlglot
from dms_core.people_map import InplaceSourceConfig, reset_space_maps, space_map_store
from dms_executor import same_meaning as sm
from dms_executor import source_push
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from fixtures import same_meaning_corpus as corpus
from fixtures.mysql_fake import FakeMySQLServer
from test_trading_company_ops import (  # noqa: F401
    _allow_gate,
    _AppRig,
    _clean_state,
    _list_quantities_reply,
    _LoopbackShim,
    _return_answer_reply,
    _tool_call_reply,
    rig,
    shim,
)

SERVERS = {
    "mysql": sm.mysql_server("8.0.46"),
    "postgresql": sm.Server(sm.POSTGRES, folds_case=True),
    "sqlserver": sm.sqlserver_server(16, 3),
}
PERSON = "lead_same"


def _columns(kind: str, table: str) -> list[dict[str, Any]]:
    if table == "tickets":
        named = [(c[0], c[corpus._AT[kind]]) for c in corpus.COLUMNS]
    elif table == "customers":
        text = {"postgresql": "text", "mysql": "varchar", "sqlserver": "nvarchar"}[kind]
        named = [("id", "int"), ("region", text)]
    else:
        named = [(c[0], c[1]) for c in corpus.EXTRAS[kind][0]]
    longer = {
        "timestamp": "timestamp without time zone",
        "timestamptz": "timestamp with time zone",
        "char": "character",
        "int": "integer",
        "mood": "USER-DEFINED",
    }
    out = []
    for name, declared in named:
        word = declared.lower().split("(")[0]
        word = word if word == "double precision" else word.split()[0]
        word = longer.get(word, word) if kind == "postgresql" else word
        out.append({"name": name, "type": word})
        if "(" in declared and word in {"decimal", "numeric"}:
            digits, scale = declared.split("(")[1].rstrip(")").split(",")
            out[-1].update(precision=int(digits), scale=int(scale))
    return out


def _translate(kind: str, sql: str) -> sm.Translated:
    return sm.translate(
        sqlglot.parse_one(sql, read="duckdb"),
        lambda node: (node.name, _columns(kind, node.name)),
        SERVERS[kind],
    )


@pytest.mark.parametrize("kind", list(SERVERS))
def test_where_each_idiom_runs(kind: str) -> None:
    """Common work stays at the source. The rest is computed in DuckDB, by name."""
    idioms = [*corpus.IDIOMS, *corpus.EXTRAS[kind][2]]
    assert len(idioms) >= 200
    moved = {}
    for idiom in idioms:
        try:
            _translate(kind, idiom.sql)
            did = corpus.PUSH
        except sm.NotSame as exc:
            did = f"{corpus.HERE}: {exc.why}"
        wanted = idiom.expected(kind).replace(corpus.STOP, corpus.PUSH)
        if did.split(":")[0] != wanted:
            moved[idiom.name] = did
    assert moved == {}


HOURS = "SELECT AVG(date_diff('hour', opened, closed)) AS v FROM erp.tickets"


def test_hours_are_not_days_and_dates_are_not_digits() -> None:
    made = _translate("mysql", HOURS).sql
    assert "* 24" in made and "HOUR(`closed`)" in made
    assert (
        "TIMESTAMPDIFF(MICROSECOND"
        in _translate("mysql", "SELECT epoch(closed - opened) FROM erp.tickets").sql
    )
    days = _translate("mysql", "SELECT paid - due FROM erp.tickets").sql
    assert "DATEDIFF(`paid`, `due`)" in days
    # PostgreSQL: boundaries, not a rounded quotient of seconds.
    pg = _translate("postgresql", HOURS).sql
    assert "EPOCH" not in pg and "EXTRACT(HOUR" in pg
    # SQL Server: an average of whole numbers is not a whole number.
    ms = _translate("sqlserver", "SELECT AVG(qty) FROM erp.tickets").sql
    assert "AVG(" not in ms and "AS float)" in ms


@pytest.mark.parametrize("kind", list(SERVERS))
@pytest.mark.parametrize(
    "what",
    [
        "soundex(city)",  # a function nobody has compared
        "opened - qty",
        "status + 1",
        "status = 5",
        "CAST(status AS INTEGER)",
        "status LIKE city",
        "city LIKE 'a\\_%'",
        "LOWER(city)",
        "LOWER(city) = 'ß'",
        "nowhere",
        "due = 'soon'",
        "strftime(due, '%U')",
        "list(status)",
        "date_diff('day', status, due)",
        "INTERVAL 1 DAY",
        "SUBSTR(city, -2)",
    ],
)
def test_what_nobody_proved_is_not_sent(kind: str, what: str) -> None:
    with pytest.raises(sm.NotSame):
        _translate(kind, f"SELECT {what} AS v FROM erp.tickets")


@pytest.mark.parametrize(
    "tail",
    [
        "TABLESAMPLE 10 PERCENT",
        "GROUP BY ROLLUP (status)",
        "GROUP BY 'x'",
        "LIMIT 10 PERCENT",
        "NATURAL JOIN erp.customers",
        "WINDOW w AS (ORDER BY id)",
    ],
)
def test_a_clause_nobody_proved_is_not_sent(tail: str) -> None:
    for kind in SERVERS:
        with pytest.raises(sm.NotSame):
            _translate(kind, f"SELECT COUNT(*) AS n FROM erp.tickets {tail}")


def test_an_old_server_gets_no_text_comparison() -> None:
    """MySQL 5.7 has no collation that compares bytes without padding."""
    old = sm.mysql_server("5.7.44-log")
    assert old.binary_collation is None
    assert sm.mysql_server("11.4.2-MariaDB-ubu2404").binary_collation == "utf8mb4_nopad_bin"
    assert sm.mysql_server("5.5.5-10.6.12-MariaDB").binary_collation == "utf8mb4_nopad_bin"
    assert sm.sqlserver_server(13, 3).recent is False  # 2016
    assert sm.sqlserver_server(12, 5).recent is True  # Azure SQL

    def go(sql: str) -> sm.Translated:
        return sm.translate(
            sqlglot.parse_one(sql, read="duckdb"),
            lambda node: (node.name, _columns("mysql", node.name)),
            old,
        )

    assert go(HOURS).sql
    with pytest.raises(sm.NotSame):
        go("SELECT COUNT(*) FROM erp.tickets WHERE status = 'Paid'")


def test_cells_come_back_as_duckdb_has_them() -> None:
    assert sm.python_value(1, sm.BOOL) is True
    whole = sm.python_value(Decimal("5"), sm.INT)
    assert (whole, type(whole)) == (5, int)
    assert sm.python_value(date(2024, 2, 29), sm.TS) == datetime(2024, 2, 29)
    assert sm.python_value("infinity", sm.DATE) == "infinity"


# ---------------------------------------------------------------- through execute_space_sql
ROWS = [
    # id, team, status, opened, closed, due, paid, zero
    (1, "Billing", "Closed", "2024-01-31 22:30:00", "2024-02-05 10:15:00", "2024-01-31"),
    (2, "Billing", "Closed", "2024-02-28 23:59:59", "2024-03-04 00:00:00", "2024-02-29"),
    (3, "billing", "Closed", "2024-03-01 00:00:00", "2024-03-01 00:59:59", "2024-03-01"),
    (4, "Billing", "open", "2024-03-02 08:00:00", None, "2024-03-31"),
    (5, "Repairs", "Closed", "2024-03-03 12:00:00", "2024-03-02 11:00:00", None),
]


def _server() -> FakeMySQLServer:
    return FakeMySQLServer(
        database="desk",
        tables={
            "tickets": (
                "id INTEGER PRIMARY KEY, team VARCHAR, status VARCHAR, opened DATETIME, "
                "closed DATETIME, due DATE",
                [tuple(r) for r in ROWS],
            )
        },
    )


def _register(server: FakeMySQLServer, space_id: str) -> dict[str, Any]:
    store = space_map_store()
    store.upsert_person(
        space_id=space_id, person_id=PERSON, name="Lead", job_role="Lead", team="QA", location="HQ"
    )
    store.register_inplace_source(
        InplaceSourceConfig(
            source_id="src_desk",
            space_id=space_id,
            alias="desk_db",
            name="Service desk",
            kind="mariadb",
            host="desk.test.internal",
            port=3306,
            database=server.database,
            opener=server.open_connection,
        ),
        owner_person_id=PERSON,
        query_person_ids=[PERSON],
        location="HQ",
        exposed_tables=["desk_db.tickets"],
    )
    reset_inplace_cache()
    return build_space_catalog(
        space_id=space_id, warehouse=None, lake_grantable=set(), caller_person_id=PERSON
    )


@pytest.fixture()
def desk(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FakeMySQLServer, dict[str, Any]]]:
    monkeypatch.delenv("DMS_MYSQL_DIALECT", raising=False)
    server = _server()
    yield server, _register(server, "sp_same_meaning")
    reset_space_maps()
    reset_inplace_cache()


def _truth(server: FakeMySQLServer, sql: str) -> list[tuple[Any, ...]]:
    return server.duck(sql.replace("desk_db.", "desk."))


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT AVG(date_diff('hour', opened, closed)) AS h FROM desk_db.tickets",
        "SELECT AVG(epoch(closed - opened)) / 3600 AS h FROM desk_db.tickets",
        "SELECT AVG(EXTRACT(EPOCH FROM (closed - opened)) / 3600.0) AS h FROM desk_db.tickets",
        "SELECT team, COUNT(*) AS n FROM desk_db.tickets GROUP BY team ORDER BY team",
        "SELECT id, due - DATE '2024-01-01' AS d FROM desk_db.tickets ORDER BY id",
        "SELECT id // 2 AS q, COUNT(*) FILTER (WHERE closed IS NULL) AS n "
        "FROM desk_db.tickets GROUP BY 1 ORDER BY 1",
    ],
)
def test_the_source_answers_what_duckdb_answers(
    desk: tuple[FakeMySQLServer, dict[str, Any]], sql: str
) -> None:
    server, catalog = desk
    server.statements.clear()
    res = execute_space_sql(sql, catalog)
    got = [tuple(r.values()) for r in res.rows]
    want = _truth(server, sql)
    assert len(got) == len(want)
    for g, w in zip(got, want, strict=True):
        assert g == pytest.approx(w) if all(isinstance(v, (int, float)) for v in w) else g == w
    assert res.computed_here == ""
    assert len(server.data_statements()) == 1


def test_a_median_reads_two_columns_with_the_filter_and_is_worked_out_here(
    desk: tuple[FakeMySQLServer, dict[str, Any]],
) -> None:
    server, catalog = desk
    server.statements.clear()
    sql = (
        "SELECT MEDIAN(date_diff('hour', opened, closed)) AS m FROM desk_db.tickets "
        "WHERE team = 'Billing'"
    )
    res = execute_space_sql(sql, catalog)
    assert [tuple(r.values()) for r in res.rows] == _truth(server, sql)
    assert res.computed_here == "median()"
    (read,) = [s for s in server.data_statements() if "COUNT(*)" not in s]
    assert "`status`" not in read and "`id`" not in read and "SELECT *" not in read
    assert "'Billing'" in read  # the filter runs at the source


def test_a_form_computed_here_over_too_many_rows_says_what_to_write(
    desk: tuple[FakeMySQLServer, dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor import inplace_query

    monkeypatch.setattr(inplace_query, "FETCH_CAP", 3)
    _server_, catalog = desk
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql("SELECT MEDIAN(id) AS m FROM desk_db.tickets", catalog)
    assert err.value.code == "too_many_rows"
    for word in ("median()", "desk_db.tickets", "Filter", "ROW_NUMBER"):
        assert word in err.value.detail
    # The same rows added up by the source are one row.
    assert execute_space_sql("SELECT SUM(id) AS s FROM desk_db.tickets", catalog).rows == [
        {"s": 15}
    ]


def test_a_zero_divisor_is_said_not_hidden(
    desk: tuple[FakeMySQLServer, dict[str, Any]],
) -> None:
    made = _translate("mysql", "SELECT amount / zero FROM erp.tickets").sql
    assert "EXP(999" in made  # what makes the server stop
    assert (
        "EXP(999" not in _translate("mysql", "SELECT amount / NULLIF(zero, 0) FROM erp.tickets").sql
    )
    stopped = source_push.plain_error(
        Exception(1690, "DOUBLE value is out of range in 'exp(999 + `t`.`y`)'")
    )
    assert isinstance(stopped, InplaceQueryError)
    assert stopped.code == "divides_by_zero" and "NULLIF" in stopped.detail
    assert source_push.plain_error(Exception(1054, "Unknown column")) is None


@pytest.mark.parametrize(
    "sql,said",
    [
        ("SELECT team, status, COUNT(*) FROM desk_db.tickets GROUP BY team", "status"),
        ("SELECT SUM(team) FROM desk_db.tickets", "sum(VARCHAR)"),
        ("SELECT AVG(TO_SECONDS(closed)) FROM desk_db.tickets", "date_diff('hour', a, b)"),
        ("SELECT DATE_FORMAT(opened, '%Y') FROM desk_db.tickets", "Write DuckDB SQL"),
        ("SELECT TO_CHAR(opened, 'YYYY') FROM desk_db.tickets", "Write DuckDB SQL"),
    ],
)
def test_what_duckdb_refuses_reaches_no_server(
    desk: tuple[FakeMySQLServer, dict[str, Any]], sql: str, said: str
) -> None:
    server, catalog = desk
    server.statements.clear()
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql(sql, catalog)
    assert said in err.value.detail
    assert server.data_statements() == []


def test_one_clock_for_a_statement_that_runs_in_two_places() -> None:
    at = datetime(2024, 2, 29, 23, 30)
    tree = sqlglot.parse_one("SELECT CURRENT_DATE AS d, now() AS t, today() AS u", read="duckdb")
    fixed = source_push.pin_clock(tree, at).sql(dialect="duckdb")
    assert duckdb.sql(fixed).fetchall() == [(date(2024, 2, 29), at, date(2024, 2, 29))]


# ---------------------------------------------------------------- the envelope (rule 10a)
def test_the_ask_serves_hours_not_days(
    rig: _AppRig,  # noqa: F811
    shim: _LoopbackShim,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DMS_MYSQL_DIALECT", raising=False)
    server = _server()
    made = rig.client.post("/v1/spaces", json={"name": "Service desk"})
    space_id = str(made.json()["space"]["id"])
    _register(server, space_id)
    rig.as_person(PERSON)
    sql = (
        "SELECT AVG(date_diff('hour', opened, closed)) AS avg_hours FROM desk_db.tickets "
        "WHERE team = 'Billing' AND closed IS NOT NULL"
    )
    # 108 hours from 22:30 on 31 January to 10:15 on 5 February, and 97 across the leap day.
    assert _truth(server, sql) == [(102.5,)]
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": sql}),
            _return_answer_reply("Billing takes {f1} hours to close a ticket.", [102.5]),
            _list_quantities_reply([102.5]),
        ]
    )
    env = rig.ask(space_id, "How many hours does Billing take to close a ticket on average?")

    assert env["abstained"] is False, env
    assert env["badge"] == "AI_SQL_RAN"
    assert [r["avg_hours"] for r in env["rows"]] == [102.5]
    assert "102.5" in env["text"]
    assert env["audit_id"]
    pushed = env["source_lineage"]["pushed_queries"][0]["pushed_sql"]
    assert "* 24" in pushed
    # The model is told which SQL to write.
    assert source_push.WRITE_DUCKDB in json.dumps(shim.requests[0]["messages"], ensure_ascii=False)
