"""DMS_MYSQL_DIALECT: prompt, execution, and guard for live MySQL / MariaDB sources.

The model is a scripted double (no provider call). The MySQL server is
``fixtures.mysql_fake``: it reads each statement as MySQL and refuses what
MySQL refuses. Live-server tests are in ``test_mysql_dialect_live.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
import sqlglot
from dms_core.people_map import InplaceSourceConfig, reset_space_maps, space_map_store
from dms_executor import inplace_query
from dms_executor import mysql_dialect as md
from dms_executor.inplace_ask import _format_prefix
from dms_executor.inplace_query import (
    FETCH_CAP,
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from fixtures.mysql_fake import FakeMySQLServer, big_server, shop_server

# The rig, the shim, and the scripted model replies are the trading-company ones.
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

SPACE = "sp_mysql_dialect"
PERSON = "ana_hq"
ALIAS = "shop_db"


@pytest.fixture(autouse=True)
def _flag_clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(md.FLAG_ENV, raising=False)
    reset_space_maps()
    reset_inplace_cache()
    yield
    reset_space_maps()
    reset_inplace_cache()


def _flag(monkeypatch: pytest.MonkeyPatch, value: str = "1") -> None:
    monkeypatch.setenv(md.FLAG_ENV, value)


def _register(
    server: FakeMySQLServer,
    *,
    space_id: str = SPACE,
    kind: str = "mysql",
    tables: tuple[str, ...] = ("orders",),
) -> None:
    store = space_map_store()
    if store.get_person(space_id, PERSON) is None:
        store.upsert_person(
            space_id=space_id,
            person_id=PERSON,
            name="Ana Analyst",
            job_role="Analyst",
            team="Ops",
            location="HQ",
        )
    cfg = InplaceSourceConfig(
        source_id="src_shop_mysql",
        space_id=space_id,
        alias=ALIAS,
        name="Shop MySQL",
        kind=kind,
        host="mysql.test.internal",
        port=3306,
        database=server.database,
        opener=server.open_connection,
    )
    store.register_inplace_source(
        cfg,
        owner_person_id=PERSON,
        query_person_ids=[PERSON],
        location="HQ",
        exposed_tables=[f"{ALIAS}.{t}" for t in tables],
    )


def _catalog(space_id: str = SPACE, warehouse: Any = None) -> dict[str, Any]:
    return build_space_catalog(
        space_id=space_id,
        warehouse=warehouse,
        lake_grantable=set(),
        caller_person_id=PERSON,
    )


def _num(value: Any) -> float:
    return float(value) if isinstance(value, (int, float, Decimal)) else float(str(value))


# ---------------------------------------------------------------- the flag itself


@pytest.mark.parametrize("raw,on", [("1", True), ("", False), ("0", False), ("true", False)])
def test_flag_is_the_digit_one_only(raw: str, on: bool) -> None:
    assert md.enabled({md.FLAG_ENV: raw}) is on
    assert md.enabled({}) is False


# ---------------------------------------------------------------- the text scan


def test_scan_skips_strings_backticks_and_comments() -> None:
    seen = md.scan(
        'SELECT \'a::b "no"\', `we"ird`, x -- "c" ::\n'
        'FROM t /* "d" :: */ WHERE y = "Shipped" AND z::INT > 1 # "e"'
    )
    assert seen.double_quoted == ("Shipped",)
    assert seen.cast_operator is True
    assert seen.executable_comment is False
    assert md.scan("SELECT 1 /*!50000 , SLEEP(1) */").executable_comment is True
    assert md.scan("SELECT '/*!' AS s").executable_comment is False
    assert md.scan(r"SELECT 'it\'s' AS s").double_quoted == ()


# ---------------------------------------------------------------- repair and refuse


def _check(sql: str, identifiers: tuple[str, ...] = ("orders", "amount", "region")) -> md.Checked:
    seen = md.precheck(sql)
    return md.check_tree(sqlglot.parse_one(sql, read="mysql"), seen, identifiers=identifiers)


@pytest.mark.parametrize(
    "sql,expect_sql,repair",
    [
        (
            "SELECT strftime(d, '%Y-%m') AS m FROM t",
            "SELECT DATE_FORMAT(d, '%Y-%m') AS m FROM t",
            "strftime->DATE_FORMAT",
        ),
        (
            "SELECT strftime(d, '%Y-%m-%d %H:%M') FROM t",
            "SELECT DATE_FORMAT(d, '%Y-%m-%d %H:%i') FROM t",
            "strftime->DATE_FORMAT",
        ),
        (
            "SELECT amount::DECIMAL(10,2) FROM t",
            "SELECT CAST(amount AS DECIMAL(10, 2)) FROM t",
            "::->CAST",
        ),
        ("SELECT n::INT FROM t", "SELECT CAST(n AS SIGNED) FROM t", "::->CAST"),
        (
            "SELECT * FROM t WHERE s ILIKE '%ab%'",
            "SELECT * FROM t WHERE LOWER(s) LIKE LOWER('%ab%')",
            "ILIKE->LOWER() LIKE LOWER()",
        ),
    ],
)
def test_mechanical_forms_are_repaired(sql: str, expect_sql: str, repair: str) -> None:
    checked = _check(sql)
    assert md.render(checked.tree) == expect_sql
    assert repair in checked.repairs


@pytest.mark.parametrize(
    "sql,why",
    [
        ('SELECT SUM("amount") FROM orders', "double_quoted_identifier"),
        ('SELECT "region", COUNT(*) FROM orders GROUP BY "region"', "double_quoted_identifier"),
        ('SELECT x FROM t GROUP BY "anything"', "double_quoted_identifier"),
        ('SELECT x FROM t ORDER BY "anything"', "double_quoted_identifier"),
        ('SELECT COUNT(DISTINCT "anything") FROM t', "double_quoted_identifier"),
        ("SELECT strftime('%Y', d) FROM t", "strftime_argument_order"),
        ("SELECT strftime(d) FROM t", "strftime_argument_order"),
        ("SELECT a FROM t QUALIFY ROW_NUMBER() OVER (ORDER BY a) = 1", "qualify"),
        ("SELECT DATE_TRUNC('month', d) FROM t", "date_trunc"),
        ("SELECT COUNT(*) FILTER (WHERE a > 1) FROM t", "aggregate_filter"),
        ("SELECT 1 /*!50000 , SLEEP(1) */", "executable_comment"),
        ("SELECT SLEEP(5)", "side_effect_function"),
        ("SELECT LOAD_FILE('/etc/passwd')", "side_effect_function"),
        ("SELECT BENCHMARK(1000000, MD5('x'))", "side_effect_function"),
        ("SELECT GET_LOCK('l', 10)", "side_effect_function"),
        ("SELECT @x := 1", "session_variable"),
        ("SELECT @@GLOBAL.secure_file_priv", "session_variable"),
    ],
)
def test_untranslatable_and_unsafe_forms_are_refused(sql: str, why: str) -> None:
    with pytest.raises(md.MysqlDialectError) as err:
        _check(sql)
    assert err.value.code == f"mysql_dialect:{why}"
    assert err.value.detail and err.value.detail != err.value.code


def test_double_quoted_text_value_stays_text() -> None:
    checked = _check(
        'SELECT region, SUM(amount) FROM orders WHERE status = "Shipped" GROUP BY region'
    )
    assert md.render(checked.tree) == (
        "SELECT region, SUM(amount) FROM orders WHERE status = 'Shipped' GROUP BY region"
    )
    assert checked.repairs == []
    sep = _check('SELECT GROUP_CONCAT(region SEPARATOR ", ") AS names FROM orders')
    assert md.render(sep.tree) == "SELECT GROUP_CONCAT(region SEPARATOR ', ') AS names FROM orders"


@pytest.mark.parametrize(
    "sql,read,expect",
    [
        ("SELECT a FROM t ORDER BY a DESC LIMIT 10", "mysql", "LIMIT 10"),
        ("SELECT a FROM t ORDER BY a LIMIT 2, 5", "mysql", "LIMIT 5 OFFSET 2"),
        ("SELECT a FROM t ORDER BY a LIMIT 5 OFFSET 2", "duckdb", "LIMIT 5 OFFSET 2"),
        ("SELECT a FROM t FETCH FIRST 7 ROWS ONLY", "duckdb", "LIMIT 7"),
        ("SELECT a FROM t", "duckdb", None),
    ],
)
def test_render_keeps_the_written_limit_and_adds_none(
    sql: str, read: str, expect: str | None
) -> None:
    out = md.render(sqlglot.parse_one(sql, read=read))
    if expect is None:
        assert "LIMIT" not in out.upper()
    else:
        assert out.endswith(expect)


def test_render_refuses_a_translation_that_changes_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = sqlglot.parse_one("SELECT a FROM t LIMIT 10", read="mysql")
    real = sqlglot.parse_one

    def _drop_limit(sql: str, read: str | None = None, **kw: Any) -> Any:
        return real(sql.replace(" LIMIT 10", ""), read=read, **kw)

    monkeypatch.setattr(md.sqlglot, "parse_one", _drop_limit)
    with pytest.raises(md.MysqlDialectError) as err:
        md.render(tree)
    assert err.value.code == "mysql_dialect:row_limit_changed"


@pytest.mark.parametrize(
    "sql,code",
    [
        ('SELECT SUM("amount") FROM shop.orders', "mysql_dialect:double_quoted_identifier"),
        ("SELECT amount::INT FROM shop.orders", "mysql_dialect:cast_operator"),
        ("SELECT * FROM shop.orders WHERE region ILIKE 'n%'", "mysql_dialect:ilike"),
        (
            "SELECT strftime(order_date, '%Y') FROM shop.orders",
            "mysql_dialect:strftime_argument_order",
        ),
        ("SELECT SLEEP(1) FROM shop.orders", "mysql_dialect:side_effect_function"),
        ("SELECT 1 /*!50000 , 2 */ FROM shop.orders", "mysql_dialect:executable_comment"),
        ('SELECT region FROM shop.orders WHERE status = "Shipped"', None),
        ("SELECT DATE_FORMAT(order_date, '%Y-%m') m FROM shop.orders GROUP BY m", None),
    ],
)
def test_native_lint_refuses_without_rewriting(sql: str, code: str | None) -> None:
    assert md.lint_native(sql) == code


# ---------------------------------------------------------------- read-only session


@pytest.mark.parametrize(
    "server_kw,ok",
    [({}, True), ({"ignore_read_only": True}, False), ({"refuse_read_only": True}, False)],
)
def test_read_only_session_is_read_back_or_refused(server_kw: dict[str, Any], ok: bool) -> None:
    server = shop_server(**server_kw)
    con = server.open_connection()
    if ok:
        md.lock_session_read_only(con)
        assert con.read_only is True
        cur = con.cursor()
        with pytest.raises(Exception) as err:
            cur.execute("UPDATE shop.orders SET amount = 0 WHERE 1 = 0")
        assert err.value.args[0] == 1792
    else:
        with pytest.raises(md.MysqlDialectError) as err2:
            md.lock_session_read_only(con)
        assert err2.value.code == "mysql_dialect:readonly_unverified"


def test_inplace_open_fails_closed_when_read_only_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = shop_server(ignore_read_only=True)
    _register(server)
    # Off: the old path does not read the setting back and the read goes ahead.
    reset_inplace_cache()
    off = execute_space_sql(f"SELECT COUNT(*) AS n FROM {ALIAS}.orders", _catalog())
    assert off.rows == [{"n": 6}]
    # On: the connection is refused before any table is read.
    _flag(monkeypatch)
    reset_inplace_cache()
    server.statements.clear()
    catalog = _catalog()
    # Introspection could not open the source: no MySQL table reaches the catalog.
    assert not [k for k in catalog["tables"] if k.startswith(ALIAS)]
    with pytest.raises(InplaceQueryError):
        execute_space_sql(f"SELECT COUNT(*) AS n FROM {ALIAS}.orders", catalog)
    assert server.data_statements() == []
    assert all(c.closed for c in server.sessions)


# ---------------------------------------------------------------- execution, MySQL-only Space


def test_flag_off_catalog_prompt_and_result_are_unchanged() -> None:
    server = shop_server()
    _register(server)
    catalog = _catalog()
    assert "mysql_dialect" not in catalog
    prefix = _format_prefix(catalog, None)["prefix"]
    assert "<sql_dialect>" not in prefix
    # Off, the SQL is DuckDB: "amount" is the column, and the total is right.
    res = execute_space_sql(f'SELECT SUM("amount") AS total FROM {ALIAS}.orders', catalog)
    assert res.dialect is None
    assert _num(res.rows[0]["total"]) == pytest.approx(850.5)
    assert any("SUM(`amount`)" in s for s in server.data_statements())


def test_flag_on_mysql_space_tells_the_model_mysql(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag(monkeypatch)
    _register(shop_server())
    catalog = _catalog()
    assert catalog["mysql_dialect"] == {"read": "mysql"}
    prefix = _format_prefix(catalog, None)["prefix"]
    assert "<sql_dialect>\n" + md.PROMPT_MYSQL + "\n</sql_dialect>" in prefix
    for form in ("backticks", "DATE_FORMAT(date_col, '%Y-%m')", "GROUP BY", "LIMIT 10", "QUALIFY"):
        assert form in prefix


def test_flag_on_repairs_duckdb_forms_and_the_figures_match_ground_truth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flag(monkeypatch)
    server = shop_server()
    _register(server)
    sql = (
        f"SELECT strftime(order_date, '%Y-%m') AS month, SUM(amount::DECIMAL(12,2)) AS total "
        f"FROM {ALIAS}.orders WHERE status ILIKE 'shipped' GROUP BY month ORDER BY month"
    )
    res = execute_space_sql(sql, _catalog())
    truth = server.duck(
        "SELECT strftime(order_date, '%Y-%m') AS month, SUM(amount) FROM shop.orders "
        "WHERE lower(status) = 'shipped' GROUP BY 1 ORDER BY 1"
    )
    assert [(r["month"], _num(r["total"])) for r in res.rows] == [
        (m, pytest.approx(float(t))) for m, t in truth
    ]
    assert [r["month"] for r in res.rows] == ["2024-01", "2024-02", "2024-03"]
    pushed = res.pushed_queries[0].pushed_sql
    assert "DATE_FORMAT(" in pushed and "CAST(" in pushed and "LOWER(" in pushed
    assert "::" not in pushed and "ILIKE" not in pushed.upper() and "STRFTIME" not in pushed.upper()
    assert res.dialect == {
        "target": "mysql",
        "written_as": "mysql",
        "repairs": ["strftime->DATE_FORMAT", "::->CAST", "ILIKE->LOWER() LIKE LOWER()"],
    }
    assert res.truncated is False


@pytest.mark.parametrize(
    "sql,why",
    [
        (f'SELECT SUM("amount") AS total FROM {ALIAS}.orders', "double_quoted_identifier"),
        (
            f'SELECT "region", COUNT(*) FROM {ALIAS}.orders GROUP BY "region"',
            "double_quoted_identifier",
        ),
        (f"SELECT strftime('%Y', order_date) AS y FROM {ALIAS}.orders", "strftime_argument_order"),
        (
            f"SELECT region, amount FROM {ALIAS}.orders "
            "QUALIFY ROW_NUMBER() OVER (PARTITION BY region ORDER BY amount DESC) = 1",
            "qualify",
        ),
        (f"SELECT DATE_TRUNC('month', order_date) AS m FROM {ALIAS}.orders", "date_trunc"),
        (f"SELECT COUNT(*) FILTER (WHERE amount > 100) FROM {ALIAS}.orders", "aggregate_filter"),
        (f"SELECT SLEEP(2) FROM {ALIAS}.orders", "side_effect_function"),
        (f"SELECT LOAD_FILE('/etc/passwd') FROM {ALIAS}.orders", "side_effect_function"),
        (f"SELECT @v := amount FROM {ALIAS}.orders", "session_variable"),
        (f"SELECT region /*!50000 , SLEEP(1) */ FROM {ALIAS}.orders", "executable_comment"),
    ],
)
def test_flag_on_refusal_runs_nothing_and_names_the_mysql_form(
    monkeypatch: pytest.MonkeyPatch, sql: str, why: str
) -> None:
    _flag(monkeypatch)
    server = shop_server()
    _register(server)
    catalog = _catalog()
    server.statements.clear()
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql(sql, catalog)
    assert err.value.code == f"mysql_dialect:{why}"
    hint = md.HINTS[why]
    assert err.value.detail == hint or ("{name}" in hint and "`" in err.value.detail)
    assert server.data_statements() == []


def test_flag_on_writes_and_ungranted_schemas_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag(monkeypatch)
    server = shop_server()
    _register(server)
    catalog = _catalog()
    server.statements.clear()
    for sql, code in [
        (f"DELETE FROM {ALIAS}.orders", "statement_not_allowed"),
        (f"UPDATE {ALIAS}.orders SET amount = 0", "statement_not_allowed"),
        (f"SELECT * FROM {ALIAS}.orders FOR UPDATE", "statement_not_allowed"),
        (f"SELECT amount INTO @x FROM {ALIAS}.orders", "statement_not_allowed"),
        ("SELECT user, authentication_string FROM mysql.user", "ungranted"),
        ("SELECT table_name FROM information_schema.tables", "ungranted"),
        ("SELECT * FROM other_db.orders", "ungranted"),
        (f"SELECT 1 FROM {ALIAS}.orders; DROP TABLE {ALIAS}.orders", "multi_statement"),
    ]:
        with pytest.raises(InplaceQueryError) as err:
            execute_space_sql(sql, catalog)
        assert err.value.code == code, (sql, err.value.code)
    assert server.data_statements() == []


def test_flag_on_whole_result_returns_with_no_row_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag(monkeypatch)
    server = big_server(1500)
    _register(server, tables=("events",))
    catalog = _catalog()
    res = execute_space_sql(f"SELECT event_id, val FROM {ALIAS}.events ORDER BY event_id", catalog)
    assert len(res.rows) == 1500
    assert res.rows[-1] == {"event_id": 1500, "val": 1500.0}
    assert res.truncated is False
    # FETCH-CAP-01: the one limit sent is the memory cap, past which it is refused, not cut.
    assert res.pushed_queries[0].pushed_sql.upper().split("LIMIT")[1:] == [f" {FETCH_CAP + 1}"]
    assert res.pushed_queries[0].row_count == 1500
    monkeypatch.setattr(inplace_query, "FETCH_CAP", 1499)
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql(f"SELECT event_id, val FROM {ALIAS}.events", catalog)
    assert err.value.code == "result_too_large"
    # A LIMIT the model wrote is kept exactly, and nothing is added.
    top = execute_space_sql(
        f"SELECT bucket, SUM(val) AS s FROM {ALIAS}.events "
        "GROUP BY bucket ORDER BY s DESC LIMIT 2, 3",
        catalog,
    )
    assert len(top.rows) == 3
    assert top.pushed_queries[0].pushed_sql.endswith("LIMIT 3 OFFSET 2")
    truth = server.duck(
        "SELECT bucket, SUM(val) s FROM shop.events GROUP BY 1 ORDER BY 2 DESC LIMIT 3 OFFSET 2"
    )
    assert [(r["bucket"], r["s"]) for r in top.rows] == truth


def test_mariadb_kind_is_mysql_dialect(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag(monkeypatch)
    _register(shop_server(), kind="mariadb")
    catalog = _catalog()
    assert catalog["mysql_dialect"] == {"read": "mysql"}
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql(f'SELECT SUM("amount") FROM {ALIAS}.orders', catalog)
    assert err.value.code == "mysql_dialect:double_quoted_identifier"


# ---------------------------------------------------------------- mixed Space (MySQL + DuckDB file)


def _register_duck_file(tmp_path: Any, space_id: str = SPACE) -> None:
    import duckdb

    path = tmp_path / "targets.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE regions (region_code VARCHAR PRIMARY KEY, target DOUBLE)")
    con.execute("INSERT INTO regions VALUES ('N', 250), ('S', 150), ('E', 400)")
    con.close()
    cfg = InplaceSourceConfig(
        source_id="src_targets",
        space_id=space_id,
        alias="plan_db",
        name="Targets",
        kind="duckdb",
        database=str(path),
    )
    space_map_store().register_inplace_source(
        cfg,
        owner_person_id=PERSON,
        query_person_ids=[PERSON],
        location="HQ",
        exposed_tables=["plan_db.regions"],
    )


def test_mixed_space_keeps_duckdb_sql_and_checks_what_mysql_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _flag(monkeypatch)
    server = shop_server()
    _register(server)
    _register_duck_file(tmp_path)
    catalog = _catalog()
    assert catalog["mysql_dialect"] == {"read": "duckdb"}
    prefix = _format_prefix(catalog, None)["prefix"]
    assert "<sql_dialect>\n" + md.PROMPT_MIXED + "\n</sql_dialect>" in prefix

    # DuckDB SQL on the MySQL table: strftime date-first is translated, and the figure is right.
    res = execute_space_sql(
        f"SELECT strftime(order_date, '%Y-%m') AS m, SUM(amount) AS s FROM {ALIAS}.orders "
        "GROUP BY m ORDER BY m",
        catalog,
    )
    assert [(r["m"], _num(r["s"])) for r in res.rows] == [
        ("2024-01", pytest.approx(200.5)),
        ("2024-02", pytest.approx(250.25)),
        ("2024-03", pytest.approx(399.75)),
    ]
    assert "DATE_FORMAT(" in res.pushed_queries[0].pushed_sql
    assert res.dialect == {
        "target": "mysql",
        "written_as": "duckdb",
        "repairs": ["strftime->DATE_FORMAT"],
    }
    # Format-first strftime would be DATE_FORMAT('%Y', date): refused, nothing runs.
    server.statements.clear()
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql(f"SELECT strftime('%Y', order_date) FROM {ALIAS}.orders", catalog)
    assert err.value.code == "mysql_dialect:strftime_argument_order"
    assert server.data_statements() == []

    # A cross-source join on the shared key: the MySQL side runs in MySQL, the rest in DuckDB.
    server.statements.clear()
    joined = execute_space_sql(
        f"SELECT r.region_code, SUM(o.amount) AS sales, r.target FROM {ALIAS}.orders o "
        "JOIN plan_db.regions r ON o.region_code = r.region_code "
        "GROUP BY r.region_code, r.target ORDER BY r.region_code",
        catalog,
    )
    assert [(r["region_code"], _num(r["sales"]), r["target"]) for r in joined.rows] == [
        ("E", pytest.approx(300.0), 400.0),
        ("N", pytest.approx(300.25), 250.0),
        ("S", pytest.approx(250.25), 150.0),
    ]
    assert joined.dialect is not None and joined.dialect["written_as"] == "duckdb"
    mysql_side = [s for s in server.data_statements() if "`orders`" in s]
    assert mysql_side and all("`" in s and '"' not in s for s in mysql_side)
    # A DuckDB-only query in the mixed Space is not touched by the MySQL check.
    only_duck = execute_space_sql(
        "SELECT region_code FROM plan_db.regions "
        "QUALIFY ROW_NUMBER() OVER (ORDER BY target DESC) = 1",
        catalog,
    )
    assert only_duck.rows == [{"region_code": "E"}]
    assert only_duck.dialect is None


# ---------------------------------------------------------------- the connector live path


def test_connector_guard_refuses_duckdb_forms_only_when_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.connectors import guarded_reason

    bad = 'SELECT SUM("amount") FROM shop.orders'
    good = "SELECT SUM(`amount`) FROM shop.orders"
    grant = {"shop.orders"}
    assert guarded_reason(bad, grantable=grant, kind="mysql") is None
    _flag(monkeypatch)
    assert guarded_reason(bad, grantable=grant, kind="mysql") == (
        "mysql_dialect:double_quoted_identifier"
    )
    assert guarded_reason(bad, grantable=grant, kind="mariadb") == (
        "mysql_dialect:double_quoted_identifier"
    )
    assert guarded_reason(good, grantable=grant, kind="mysql") is None
    assert guarded_reason("SELECT SLEEP(3) FROM shop.orders", grantable=grant, kind="mysql") == (
        "mysql_dialect:side_effect_function"
    )
    # Postgres keeps its own rules: double quotes are identifiers there.
    assert (
        guarded_reason('SELECT SUM("amount") FROM shop.orders', grantable=grant, kind="postgresql")
        is None
    )


def test_connector_and_landing_locks_read_back_when_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.connectors import ConnectProbeError, _lock_read_only
    from dms_executor.db_connector import SourceConfig, SourceConnectionError, _force_readonly

    cfg = SourceConfig(
        kind="mysql", host="mysql.test.internal", database="shop", user="u", password="p"
    )
    # Off: neither lock reads the setting back (the old behaviour).
    _lock_read_only(shop_server(ignore_read_only=True).open_connection(), "mysql")
    _force_readonly(shop_server(ignore_read_only=True).open_connection(), "mysql", cfg)
    _flag(monkeypatch)
    good = shop_server().open_connection()
    _lock_read_only(good, "mysql")
    assert good.read_only is True
    landing = shop_server().open_connection()
    _force_readonly(landing, "mysql", cfg)
    assert landing.read_only is True
    with pytest.raises(ConnectProbeError) as err:
        _lock_read_only(shop_server(ignore_read_only=True).open_connection(), "mysql")
    assert err.value.code == "permission"
    dropped = shop_server(ignore_read_only=True).open_connection()
    with pytest.raises(SourceConnectionError):
        _force_readonly(dropped, "mysql", cfg)
    assert dropped.closed is True


# ---------------------------------------------------------------- the envelope (rule 10a)


def _text(content: Any) -> str:
    """Message content as text: a string, or a list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
    return str(content)


def _ask_space(rig: _AppRig, server: FakeMySQLServer) -> str:  # noqa: F811
    created = rig.client.post("/v1/spaces", json={"name": "MySQL dialect Space"})
    assert created.status_code == 201, created.text
    space_id = str(created.json()["space"]["id"])
    _register(server, space_id=space_id)
    rig.as_person(PERSON)
    return space_id


def test_envelope_refusal_goes_back_to_the_model_then_the_answer_is_served(
    rig: _AppRig,  # noqa: F811
    shim: _LoopbackShim,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flag(monkeypatch)
    server = shop_server()
    space_id = _ask_space(rig, server)
    shim.set_script(
        [
            _tool_call_reply(
                "run_sql", {"sql": f'SELECT SUM("amount") AS total FROM {ALIAS}.orders'}
            ),
            _tool_call_reply(
                "run_sql",
                {"sql": f"SELECT SUM(`amount`) AS total FROM `{ALIAS}`.`orders`"},
                call_id="call_2",
            ),
            _return_answer_reply("Total order value is {f1}.", figures=[850.5]),
            _list_quantities_reply([850.5]),
        ]
    )
    env = rig.ask(space_id, "What is the total order value?")

    assert env["abstained"] is False, env
    assert env["badge"] == "AI_SQL_RAN"
    assert [_num(r["total"]) for r in env["rows"]] == [pytest.approx(850.5)]
    assert "850.5" in env["text"] or "850.50" in env["text"]
    lineage = env["source_lineage"]
    assert lineage["sql_dialect"] == {"target": "mysql", "written_as": "mysql", "repairs": []}
    assert "SUM(`amount`)" in lineage["pushed_queries"][0]["pushed_sql"]
    # The model was told MySQL, and saw the refusal with the MySQL form to use.
    system = _text(shim.requests[0]["messages"][0]["content"])
    assert "<sql_dialect>" in system and "backticks" in system
    tool_results = [m for m in shim.requests[1]["messages"] if m.get("role") == "tool"]
    assert "mysql_dialect:double_quoted_identifier" in _text(tool_results[-1]["content"])
    assert "`amount`" in _text(tool_results[-1]["content"])
    # SUM('amount') never reached MySQL.
    assert not any("SUM('amount')" in s for s in server.statements)


def test_envelope_abstains_with_the_dialect_reason_and_states_no_figure(
    rig: _AppRig,  # noqa: F811
    shim: _LoopbackShim,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flag(monkeypatch)
    server = shop_server()
    space_id = _ask_space(rig, server)
    shim.set_script(
        [
            _tool_call_reply(
                "run_sql", {"sql": f'SELECT SUM("amount") AS total FROM {ALIAS}.orders'}
            ),
            _tool_call_reply(
                "run_sql",
                {"sql": f"SELECT region FROM {ALIAS}.orders QUALIFY ROW_NUMBER() OVER () = 1"},
                call_id="call_2",
            ),
            _return_answer_reply("Total is {f1}.", figures=[0.0]),
        ]
    )
    env = rig.ask(space_id, "What is the total order value?")

    assert env["abstained"] is True, env
    assert env["rows"] == []
    assert env["values"] == []
    assert any("mysql_dialect:qualify" in str(a) for a in env.get("assumptions") or []), env
    assert "0" not in env["text"]
    assert server.data_statements() == []


def test_envelope_flag_off_prompt_has_no_dialect_block(
    rig: _AppRig,  # noqa: F811
    shim: _LoopbackShim,  # noqa: F811
) -> None:
    server = shop_server()
    space_id = _ask_space(rig, server)
    shim.set_script(
        [
            _tool_call_reply(
                "run_sql", {"sql": f"SELECT SUM(amount) AS total FROM {ALIAS}.orders"}
            ),
            _return_answer_reply("Total order value is {f1}.", figures=[850.5]),
            _list_quantities_reply([850.5]),
        ]
    )
    env = rig.ask(space_id, "What is the total order value?")
    assert env["abstained"] is False, env
    assert [_num(r["total"]) for r in env["rows"]] == [pytest.approx(850.5)]
    assert "sql_dialect" not in env["source_lineage"]
    assert "<sql_dialect>" not in _text(shim.requests[0]["messages"][0]["content"])
