"""DMS_MYSQL_DIALECT against a live MySQL or MariaDB server. Skipped when none is reachable.

Point it at a read-only login on any seeded database (for example the ticket 96
MySQL seed, or ``tests/fixtures/mysql_dialect_seed.sql``)::

    DMS_TEST_MYSQL_HOST=<host> DMS_TEST_MYSQL_PORT=3306 \\
    DMS_TEST_MYSQL_USER=<read-only user> DMS_TEST_MYSQL_PASSWORD=<from OpenVault> \\
    DMS_TEST_MYSQL_DATABASE=<database> [DMS_TEST_MYSQL_TABLE=<table>] \\
    pytest -m mysql tests/test_mysql_dialect_live.py -v

The tests know no table: they read the catalog DMS builds and pick a table
with a numeric column (or ``DMS_TEST_MYSQL_TABLE``). Every figure DMS returns
is compared with the same figure read straight from the server. Nothing is
written: the only write is an ``UPDATE ... WHERE 1 = 0`` that must be refused.
The model is a scripted double; no provider is called.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from dms_core.people_map import InplaceSourceConfig, reset_space_maps, space_map_store
from dms_executor import mysql_dialect as md
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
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

pytestmark = pytest.mark.mysql

ALIAS = "live_db"
PERSON = "lead_live"
NUMERIC = ("int", "decimal", "numeric", "double", "float", "real")
DATES = ("date", "datetime", "timestamp")
WHOLE_RESULT_MAX = 200_000


def _env() -> dict[str, Any] | None:
    host = os.environ.get("DMS_TEST_MYSQL_HOST", "").strip()
    if not host:
        return None
    return {
        "host": host,
        "port": int(os.environ.get("DMS_TEST_MYSQL_PORT") or 3306),
        "user": os.environ.get("DMS_TEST_MYSQL_USER", ""),
        "password": os.environ.get("DMS_TEST_MYSQL_PASSWORD", ""),
        "database": os.environ.get("DMS_TEST_MYSQL_DATABASE", ""),
        "tls": os.environ.get("DMS_TEST_MYSQL_TLS", "") == "1",
    }


def _connect(env: dict[str, Any]) -> Any:
    import pymysql

    kwargs: dict[str, Any] = {
        "host": env["host"],
        "port": env["port"],
        "user": env["user"],
        "password": env["password"],
        "database": env["database"],
        "connect_timeout": 5,
    }
    if env["tls"]:
        import ssl

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        kwargs["ssl"] = ctx
    return pymysql.connect(**kwargs)


@pytest.fixture(scope="module")
def live() -> Iterator[dict[str, Any]]:
    env = _env()
    if env is None:
        pytest.skip("no MySQL: set DMS_TEST_MYSQL_HOST (and _USER, _PASSWORD, _DATABASE)")
    try:
        import pymysql  # noqa: F401
    except ImportError:
        pytest.skip("pymysql is not installed")
    try:
        con = _connect(env)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"MySQL not reachable: {type(exc).__name__}")
    con.close()
    yield env


@pytest.fixture(autouse=True)
def _on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv(md.FLAG_ENV, "1")
    reset_space_maps()
    reset_inplace_cache()
    yield
    reset_space_maps()
    reset_inplace_cache()


def _direct(env: dict[str, Any], sql: str) -> list[tuple[Any, ...]]:
    con = _connect(env)
    try:
        cur = con.cursor()
        cur.execute(sql)
        return [tuple(r) for r in cur.fetchall()]
    finally:
        con.close()


def _register(env: dict[str, Any], space_id: str) -> None:
    store = space_map_store()
    if store.get_person(space_id, PERSON) is None:
        store.upsert_person(
            space_id=space_id,
            person_id=PERSON,
            name="Lead Live",
            job_role="Lead",
            team="QA",
            location="HQ",
        )
    cfg = InplaceSourceConfig(
        source_id="src_live_mysql",
        space_id=space_id,
        alias=ALIAS,
        name="Live MySQL",
        kind="mysql",
        host=env["host"],
        port=env["port"],
        database=env["database"],
        user=env["user"],
        password=env["password"],
        tls=env["tls"],
    )
    store.register_inplace_source(
        cfg, owner_person_id=PERSON, query_person_ids=[PERSON], location="HQ"
    )


def _catalog(space_id: str) -> dict[str, Any]:
    return build_space_catalog(
        space_id=space_id, warehouse=None, lake_grantable=set(), caller_person_id=PERSON
    )


def _pick(catalog: dict[str, Any]) -> tuple[dict[str, Any], str, str | None]:
    """A table with a numeric column, and a date column if it has one."""
    wanted = os.environ.get("DMS_TEST_MYSQL_TABLE", "").strip().casefold()
    for info in catalog["tables"].values():
        if not str(info["name"]).casefold().startswith(ALIAS + "."):
            continue
        if wanted and str(info["bare_name"]).casefold() != wanted:
            continue
        cols = info["columns"]
        num = next(
            (
                c["name"]
                for c in cols
                if any(t in str(c["type"]).lower() for t in NUMERIC) and not c.get("pk")
            ),
            None,
        ) or next(
            (c["name"] for c in cols if any(t in str(c["type"]).lower() for t in NUMERIC)), None
        )
        if num is None:
            continue
        day = next((c["name"] for c in cols if str(c["type"]).lower().split("(")[0] in DATES), None)
        return info, str(num), (str(day) if day else None)
    pytest.skip("no granted table with a numeric column")


def _q(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _f(value: Any) -> float | None:
    if value is None:
        return None
    return float(value) if isinstance(value, (int, float, Decimal)) else float(str(value))


def test_live_session_is_read_only_and_read_back(live: dict[str, Any]) -> None:
    con = _connect(live)
    try:
        md.lock_session_read_only(con)
        cur = con.cursor()
        cur.execute(
            "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE' LIMIT 1",
            (live["database"],),
        )
        row = cur.fetchone()
        if row is None:
            pytest.skip("database has no base table")
        cur.execute(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s ORDER BY ORDINAL_POSITION LIMIT 1",
            (live["database"], row[0]),
        )
        col = cur.fetchone()[0]
        with pytest.raises(Exception) as err:
            cur.execute(f"UPDATE {_q(row[0])} SET {_q(col)} = {_q(col)} WHERE 1 = 0")
        # 1792: read-only transaction. 1142/1044: the login has no write grant either.
        assert err.value.args[0] in {1792, 1142, 1044}, err.value.args
    finally:
        con.close()


def test_live_figures_match_the_server(live: dict[str, Any]) -> None:
    _register(live, "sp_mysql_live")
    catalog = _catalog("sp_mysql_live")
    assert catalog["mysql_dialect"] == {"read": "mysql"}
    info, num, _day = _pick(catalog)
    tbl = str(info["bare_name"])
    res = execute_space_sql(
        f"SELECT COUNT(*) AS n, SUM({_q(num)}) AS s FROM {ALIAS}.{_q(tbl)}", catalog
    )
    ((n, s),) = _direct(live, f"SELECT COUNT(*), SUM({_q(num)}) FROM {_q(tbl)}")
    assert res.rows[0]["n"] == n
    assert _f(res.rows[0]["s"]) == pytest.approx(_f(s))
    assert res.dialect == {"target": "mysql", "written_as": "mysql", "repairs": []}
    assert res.truncated is False


def test_live_duckdb_forms_are_repaired_and_match(live: dict[str, Any]) -> None:
    _register(live, "sp_mysql_live")
    catalog = _catalog("sp_mysql_live")
    info, num, day = _pick(catalog)
    tbl = str(info["bare_name"])
    # :: and ILIKE are repaired on any table.
    res = execute_space_sql(
        f"SELECT COUNT(*) AS n FROM {ALIAS}.{_q(tbl)} "
        f"WHERE {_q(num)}::DECIMAL(38,4) >= 0 OR CAST({_q(num)} AS CHAR) ILIKE '%'",
        catalog,
    )
    ((n,),) = _direct(
        live,
        f"SELECT COUNT(*) FROM {_q(tbl)} WHERE CAST({_q(num)} AS DECIMAL(38,4)) >= 0 "
        f"OR LOWER(CAST({_q(num)} AS CHAR)) LIKE LOWER('%')",
    )
    assert res.rows[0]["n"] == n
    assert "::->CAST" in res.dialect["repairs"]
    if day is None:
        return
    monthly = execute_space_sql(
        f"SELECT strftime({_q(day)}, '%Y-%m') AS m, COUNT(*) AS n FROM {ALIAS}.{_q(tbl)} "
        "GROUP BY m ORDER BY m",
        catalog,
    )
    truth = _direct(
        live,
        f"SELECT DATE_FORMAT({_q(day)}, '%Y-%m') AS m, COUNT(*) FROM {_q(tbl)} "
        "GROUP BY m ORDER BY m",
    )
    assert [(r["m"], r["n"]) for r in monthly.rows] == [(m, c) for m, c in truth]
    assert "strftime->DATE_FORMAT" in monthly.dialect["repairs"]


def test_live_double_quoted_column_is_refused_not_summed_as_text(live: dict[str, Any]) -> None:
    _register(live, "sp_mysql_live")
    catalog = _catalog("sp_mysql_live")
    info, num, _day = _pick(catalog)
    tbl = str(info["bare_name"])
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql(f'SELECT SUM("{num}") AS s FROM {ALIAS}.{_q(tbl)}', catalog)
    assert err.value.code == "mysql_dialect:double_quoted_identifier"
    # What the server would have served: the text summed, not the column.
    ((mode,),) = _direct(live, "SELECT @@SESSION.sql_mode")
    if "ANSI_QUOTES" not in str(mode):
        ((n, real),) = _direct(live, f"SELECT COUNT(*), SUM({_q(num)}) FROM {_q(tbl)}")
        ((as_text,),) = _direct(live, f'SELECT SUM("{num}") FROM {_q(tbl)}')
        if n and _f(real):
            assert _f(as_text) in (0.0, None)
            assert _f(as_text) != pytest.approx(_f(real))


def test_live_whole_result_is_returned(live: dict[str, Any]) -> None:
    _register(live, "sp_mysql_live")
    catalog = _catalog("sp_mysql_live")
    info, num, _day = _pick(catalog)
    tbl = str(info["bare_name"])
    ((n,),) = _direct(live, f"SELECT COUNT(*) FROM {_q(tbl)}")
    if n > WHOLE_RESULT_MAX:
        pytest.skip(f"{n} rows is more than this check reads into memory")
    res = execute_space_sql(f"SELECT {_q(num)} FROM {ALIAS}.{_q(tbl)}", catalog)
    assert len(res.rows) == n
    assert "LIMIT" not in res.pushed_queries[0].pushed_sql.upper()


def test_live_envelope_through_chat_ask(
    live: dict[str, Any],
    rig: _AppRig,  # noqa: F811
    shim: _LoopbackShim,  # noqa: F811
) -> None:
    created = rig.client.post("/v1/spaces", json={"name": "Live MySQL Space"})
    assert created.status_code == 201, created.text
    space_id = str(created.json()["space"]["id"])
    _register(live, space_id)
    rig.as_person(PERSON)
    info, _num, _day = _pick(_catalog(space_id))
    tbl = str(info["bare_name"])
    ((n,),) = _direct(live, f"SELECT COUNT(*) FROM {_q(tbl)}")
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": f"SELECT COUNT(*) AS n FROM {ALIAS}.{_q(tbl)}"}),
            _return_answer_reply("The table has {f1} rows.", figures=[float(n)]),
            _list_quantities_reply([float(n)]),
        ]
    )
    env = rig.ask(space_id, f"How many rows are in {tbl}?")
    assert env["abstained"] is False, env
    assert [r["n"] for r in env["rows"]] == [n]
    assert f"{n:,}" in env["text"] or str(n) in env["text"]
    assert env["source_lineage"]["sql_dialect"]["target"] == "mysql"
