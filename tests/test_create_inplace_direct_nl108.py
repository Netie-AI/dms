"""Create + live apps on a connected in-place SQL Space.

Flag ``DMS_CREATE_INPLACE`` is off unless the exact digit 1. Off, Create still
reads ``DMS_CREATE_WAREHOUSE``. On, catalog and query use the Space's connected
database (any dialect) through the existing read-only AST guards. Direct hops
(``DMS_LLM_DIRECT=1`` on a demo tenant) do not need ``OPENVAULT_URL`` or an
``ov_`` key. A customer tenant still does.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import sqlglot
from dms_api.wiring import create_caller_key
from dms_core.create_app.flags import inplace_enabled
from dms_core.create_app.harness import CreateAppProblem
from dms_core.create_generator import GeneratorError, default_transport
from dms_core.ov_chat import DIRECT_FLAG, Egress
from dms_core.people_map import InplaceSourceConfig, reset_space_maps, space_map_store
from dms_executor.create_app_run import generate_app, query_app, schema_catalog
from dms_executor.inplace_query import reset_inplace_cache
from fastapi import HTTPException

FLAG = "DMS_CREATE_INPLACE"
APP_FLAG = "DMS_CREATE_APP"
DEMO_TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CUSTOMER_TENANT = "cccccccc-cccc-cccc-cccc-cccccccccccc"
SPACE = "space-create-inplace"
TABLE = "items"
TOKEN = "inplace-nl108-token"


def _off_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DIRECT_FLAG, raising=False)
    monkeypatch.delenv("DMS_TENANT_ID", raising=False)
    monkeypatch.delenv("OPENVAULT_URL", raising=False)


def _on_direct(monkeypatch: pytest.MonkeyPatch, *, tenant: str = DEMO_TENANT) -> None:
    monkeypatch.setenv(DIRECT_FLAG, "1")
    monkeypatch.setenv("DMS_TENANT_ID", tenant)
    monkeypatch.delenv("OPENVAULT_URL", raising=False)


@pytest.fixture(autouse=True)
def _maps() -> Any:
    reset_space_maps()
    reset_inplace_cache()
    yield
    reset_space_maps()
    reset_inplace_cache()


def _seed_sqlite(path: Path) -> Path:
    con = sqlite3.connect(str(path))
    con.execute(f"CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, label TEXT)")
    con.execute(f"INSERT INTO {TABLE} (id, label) VALUES (1, 'alpha'), (2, 'beta')")
    con.commit()
    con.close()
    return path


def _register_sqlite(path: Path, space_id: str = SPACE) -> None:
    space_map_store().register_inplace_source(
        InplaceSourceConfig(
            source_id="src_sqlite",
            space_id=space_id,
            alias="src",
            name="Connected SQLite",
            kind="sqlite",
            database=str(path),
        )
    )


def _app_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, inplace: str | None) -> None:
    if inplace is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, inplace)
    monkeypatch.setenv(APP_FLAG, "1")
    monkeypatch.setenv("DMS_CREATE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("DMS_CREATE_GRANTS", TABLE)
    monkeypatch.setenv("DMS_CREATE_GENERATOR", "claude_api")
    monkeypatch.delenv("DMS_CREATE_WAREHOUSE", raising=False)
    monkeypatch.delenv("DMS_SQLITE_SOURCE_ROOT", raising=False)
    monkeypatch.setattr("dms_core.create_app.sandbox.runtime_bin", lambda: None)


def _bundle() -> dict[str, Any]:
    sql = f"SELECT label FROM {TABLE}"
    return {
        "contract": "dms.app/1",
        "name": "connected-read",
        "frontend": [{"path": "index.html", "content": "<!doctype html><title>Read</title>"}],
        "backend": [
            {
                "path": "server.py",
                "content": (
                    "import dms_data\n"
                    f"rows = dms_data.query({sql!r})\n"
                    "print('DMS_APP_READY')\n"
                    "print(rows.get('ok'))\n"
                ),
            }
        ],
        "queries": [{"id": "list_items", "sql": sql}],
        "actions": [],
    }


def _transport(bundle: dict[str, Any] | None = None) -> Any:
    payload = {
        "content": bundle or _bundle(),
        "usage": {"total_tokens": 4, "cost": 0.01},
        "est_cost_usd": 0.01,
    }

    def send(body: dict[str, Any], api_key: str) -> dict[str, Any]:
        del body, api_key
        return payload

    return send


def _pass_judge(monkeypatch: pytest.MonkeyPatch, seen: list[dict[str, Any]]) -> None:
    def fake_judge(
        *_args: Any,
        query_fn: Any = None,
        queries: list[Any] | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        for item in queries or []:
            if not isinstance(item, dict):
                continue
            sql = item.get("sql")
            if isinstance(sql, str) and query_fn is not None:
                seen.append(query_fn(sql))
        return {"ok": True, "errors": []}

    monkeypatch.setattr("dms_core.create_app.harness.judge_backend", fake_judge)
    monkeypatch.setattr("dms_core.create_app.harness.secrets.token_urlsafe", lambda _n: TOKEN)


class _MysqlCursor:
    def __init__(self, conn: _FakeMysql) -> None:
        self._conn = conn
        self.description: list[tuple[str, ...]] | None = None
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: Any = None) -> _MysqlCursor:
        text = str(sql or "").strip()
        upper = text.upper()
        args = tuple(params) if params else ()
        self._conn.sqls.append(text)
        if upper.startswith("SET ") or upper.startswith("START TRANSACTION"):
            self.description = None
            self._rows = []
            return self
        if "INFORMATION_SCHEMA.TABLES" in upper:
            self.description = [("TABLE_SCHEMA",), ("TABLE_NAME",)]
            db = str(args[0] if args else self._conn.database)
            self._rows = [(db, name) for name in self._conn.tables]
            return self
        if "INFORMATION_SCHEMA.KEY_COLUMN_USAGE" in upper:
            if "PRIMARY" in upper:
                self.description = [
                    ("TABLE_SCHEMA",),
                    ("TABLE_NAME",),
                    ("COLUMN_NAME",),
                    ("ORDINAL_POSITION",),
                ]
            else:
                self.description = [
                    ("CONSTRAINT_NAME",),
                    ("TABLE_SCHEMA",),
                    ("TABLE_NAME",),
                    ("COLUMN_NAME",),
                    ("REFERENCED_TABLE_SCHEMA",),
                    ("REFERENCED_TABLE_NAME",),
                    ("REFERENCED_COLUMN_NAME",),
                    ("ORDINAL_POSITION",),
                ]
            self._rows = []
            return self
        if "INFORMATION_SCHEMA.COLUMNS" in upper:
            self.description = [("COLUMN_NAME",), ("DATA_TYPE",)]
            tbl = str(args[1] if len(args) > 1 else "")
            rows = self._conn.tables.get(tbl) or []
            cols = list(rows[0].keys()) if rows else []
            self._rows = [(col, "varchar") for col in cols]
            return self
        table = _table_from_sql(text)
        rows = self._conn.tables.get(table) or []
        cols = list(rows[0].keys()) if rows else ["label"]
        if "DISTINCT" in upper:
            col = cols[0]
            seen: list[Any] = []
            for row in rows:
                val = row.get(col)
                if val is not None and val not in seen:
                    seen.append(val)
            self.description = [(col,)]
            self._rows = [(val,) for val in seen[:3]]
            return self
        picked = text.partition(" FROM ")[0]
        cols = [col for col in cols if f"`{col}`" in picked] or cols
        self.description = [(col,) for col in cols]
        self._rows = [tuple(row.get(col) for col in cols) for row in rows]
        return self

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        return self._rows[:size]

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        return list(self._rows[:size])

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def close(self) -> None:
        return None


class _FakeMysql:
    def __init__(self, database: str, tables: dict[str, list[dict[str, Any]]]) -> None:
        self.database = database
        self.tables = tables
        self.sqls: list[str] = []

    def open_connection(self) -> _FakeMysql:
        return self

    def cursor(self) -> _MysqlCursor:
        return _MysqlCursor(self)

    def execute(self, sql: str, params: Any = None) -> _MysqlCursor:
        cur = self.cursor()
        cur.execute(sql, params)
        return cur

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _table_from_sql(sql: str) -> str:
    import re

    match = re.search(r"FROM\s+(?:`[^`]+`\.)?`?([A-Za-z_][A-Za-z0-9_]*)`?", sql, re.I)
    return match.group(1) if match else ""


# ------------------------------------------------------------------ flags / transport


@pytest.mark.parametrize("raw", [None, "", "0", "true", "yes", "2"])
def test_inplace_flag_off_is_inert(monkeypatch: pytest.MonkeyPatch, raw: str | None) -> None:
    if raw is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, raw)
    assert inplace_enabled() is False


def test_default_transport_requires_openvault_url_when_direct_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_direct(monkeypatch)
    with pytest.raises(GeneratorError) as info:
        default_transport({"role": "reason", "messages": []}, "ov_test_key")
    assert info.value.code == "openvault_url_missing"


def test_default_transport_direct_skips_openvault_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on_direct(monkeypatch)
    seen: dict[str, Any] = {}

    def fake_post(body: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        seen["url"] = kwargs.get("url")
        seen["egress"] = kwargs.get("egress")
        seen["api_key"] = kwargs.get("api_key")
        seen["body"] = body
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake_post)
    out = default_transport({"role": "reason", "messages": []}, "")
    assert out["choices"][0]["message"]["content"] == "{}"
    assert seen["url"] == ""
    assert seen["api_key"] == ""
    assert isinstance(seen["egress"], Egress)
    assert seen["egress"].role == "reason"


def test_default_transport_customer_tenant_still_needs_openvault_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on_direct(monkeypatch, tenant=CUSTOMER_TENANT)
    with pytest.raises(GeneratorError) as info:
        default_transport({"role": "reason", "messages": []}, "ov_test_key")
    assert info.value.code == "openvault_url_missing"


def test_create_caller_key_direct_allows_missing_ov(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _on_direct(monkeypatch)
    assert create_caller_key(None) == ""
    assert create_caller_key("ov_customer_test") == "ov_customer_test"


def test_studio_key_direct_demo_allows_missing_ov(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes.studio_apps import _key
    from dms_api.routes.studio_create import _key as create_key

    _on_direct(monkeypatch)
    req = MagicMock()
    req.headers.get.return_value = None
    assert _key(req) == ""
    assert create_key(req) == ""


def test_studio_key_customer_tenant_still_requires_ov(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_api.routes.studio_apps import _key
    from dms_api.routes.studio_create import _key as create_key

    _on_direct(monkeypatch, tenant=CUSTOMER_TENANT)
    req = MagicMock()
    req.headers.get.return_value = None
    with pytest.raises(HTTPException) as apps:
        _key(req)
    with pytest.raises(HTTPException) as create:
        create_key(req)
    assert apps.value.status_code == 401
    assert apps.value.detail == "ov_api_key_required"
    assert create.value.status_code == 401
    assert create.value.detail == "ov_api_key_required"


def test_studio_key_flag_off_still_requires_ov(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes.studio_apps import _key

    _off_direct(monkeypatch)
    req = MagicMock()
    req.headers.get.return_value = None
    with pytest.raises(HTTPException) as info:
        _key(req)
    assert info.value.status_code == 401
    assert info.value.detail == "ov_api_key_required"


# ------------------------------------------------------------------ inplace generate / query


def test_flag_off_ignores_connected_space_and_needs_warehouse(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app_env(monkeypatch, tmp_path, inplace=None)
    _register_sqlite(_seed_sqlite(tmp_path / "items.sqlite"))
    assert inplace_enabled() is False
    with pytest.raises(CreateAppProblem) as info:
        generate_app(
            space_id=SPACE,
            goal="List labels",
            actor="admin",
            api_key="ov_test_key",
            transport=_transport(),
        )
    assert info.value.code == "warehouse_missing"
    with pytest.raises(CreateAppProblem) as catalog:
        schema_catalog({TABLE})
    assert catalog.value.code == "warehouse_missing"


def test_generate_and_query_sqlite_inplace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _app_env(monkeypatch, tmp_path, inplace="1")
    _register_sqlite(_seed_sqlite(tmp_path / "items.sqlite"))
    judged: list[dict[str, Any]] = []
    _pass_judge(monkeypatch, judged)
    view = generate_app(
        space_id=SPACE,
        goal="List labels",
        actor="admin",
        api_key="",
        transport=_transport(),
    )
    assert view["ok"] is True
    assert view["space_id"] == SPACE
    assert TABLE in view["grants"]
    assert judged and judged[0]["ok"] is True
    assert {row["label"] for row in judged[0]["rows"]} == {"alpha", "beta"}
    listed = query_app(
        app_id=str(view["app_id"]),
        sql=f"SELECT label FROM {TABLE}",
        presented=TOKEN,
    )
    assert listed["ok"] is True
    assert {row["label"] for row in listed["rows"]} == {"alpha", "beta"}


def test_query_app_rejects_writes_on_inplace_sqlite(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _app_env(monkeypatch, tmp_path, inplace="1")
    db = _seed_sqlite(tmp_path / "items.sqlite")
    _register_sqlite(db)
    _pass_judge(monkeypatch, [])
    view = generate_app(
        space_id=SPACE,
        goal="List labels",
        actor="admin",
        api_key="",
        transport=_transport(),
    )
    app_id = str(view["app_id"])
    for sql in (
        f"DELETE FROM {TABLE}",
        f"DROP TABLE {TABLE}",
        f"UPDATE {TABLE} SET label = 'x'",
    ):
        refused = query_app(app_id=app_id, sql=sql, presented=TOKEN)
        assert refused["ok"] is False
        assert refused["rows"] == []
        assert refused["code"] in {"statement_not_allowed", "sql_not_analyzable", "sql_failed"}
    con = sqlite3.connect(str(db))
    remaining = con.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()
    con.close()
    assert remaining == (2,)


def test_mysql_dialect_path_and_readonly_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.create_app_run import governed_query_inplace
    from dms_executor.inplace_query import _quote_ident, _rewrite_for_single_source, _target_dialect

    _app_env(monkeypatch, tmp_path, inplace="1")
    fake = _FakeMysql(
        "appdb",
        {TABLE: [{"id": 1, "label": "alpha"}, {"id": 2, "label": "beta"}]},
    )
    space_id = "space-create-inplace-mysql"
    cfg = InplaceSourceConfig(
        source_id="src_mysql",
        space_id=space_id,
        alias="live",
        name="Connected MySQL",
        kind="mysql",
        host="127.0.0.1",
        port=3306,
        database="appdb",
        opener=fake.open_connection,
    )
    space_map_store().register_inplace_source(cfg)
    assert _quote_ident("mysql", TABLE) == f"`{TABLE}`"
    assert _target_dialect(cfg, fake) == "mysql"
    tree = sqlglot.parse_one(f"SELECT label FROM {TABLE}", read="duckdb")
    source_tables = {
        TABLE: {
            "name": f"live.{TABLE}",
            "bare_name": TABLE,
            "remote_schema": "appdb",
            "remote_table": TABLE,
        }
    }
    pushed, touched = _rewrite_for_single_source(tree, cfg, source_tables, "mysql")
    assert f"`{TABLE}`" in pushed
    assert "`appdb`" in pushed
    assert touched
    listed = governed_query_inplace(f"SELECT label FROM {TABLE}", space_id=space_id, grants={TABLE})
    assert listed["ok"] is True
    assert {row["label"] for row in listed["rows"]} == {"alpha", "beta"}
    assert any("`" in sql for sql in fake.sqls)
    for sql in (
        f"DELETE FROM {TABLE}",
        f"DROP TABLE {TABLE}",
        f"UPDATE {TABLE} SET label = 'x'",
    ):
        refused = governed_query_inplace(sql, space_id=space_id, grants={TABLE})
        assert refused["ok"] is False
        assert refused["rows"] == []
        assert refused["code"] in {"statement_not_allowed", "sql_not_analyzable", "sql_failed"}
