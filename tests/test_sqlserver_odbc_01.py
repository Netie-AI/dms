"""SQL Server ODBC path: connection string, TLS modes, inplace settings, errors.

No live SQL Server. Mocks stand in for pyodbc so CI stays hermetic.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from dms_core.people_map import InplaceSourceConfig
from dms_executor import db_connector as dbc
from dms_executor import inplace_query as iq


def _inplace(**over: Any) -> InplaceSourceConfig:
    base: dict[str, Any] = {
        "source_id": "src-ms",
        "space_id": "sp-1",
        "alias": "erp",
        "name": "ERP",
        "kind": "sqlserver",
        "host": "sql.example.net",
        "port": 1433,
        "database": "sales",
        "user": "reader",
        "password": "secret",
        "tls": False,
        "settings": {},
    }
    base.update(over)
    return InplaceSourceConfig(**base)


def test_sqlserver_tls_settings_match_connect_page() -> None:
    assert iq._sqlserver_tls(_inplace(settings={"tls": "verified"})) == (True, False)
    assert iq._sqlserver_tls(_inplace(settings={"tls": "encrypted"})) == (True, True)
    assert iq._sqlserver_tls(_inplace(settings={"tls": "off"})) == (False, False)


def test_sqlserver_tls_falls_back_to_bool_flag() -> None:
    # Legacy: tls True means verified encrypt; False means trust the cert.
    assert iq._sqlserver_tls(_inplace(tls=True)) == (True, False)
    assert iq._sqlserver_tls(_inplace(tls=False)) == (True, True)


def test_line_config_accepts_sqlserver() -> None:
    cfg = iq._line_config(_inplace(settings={"tls": "encrypted"}))
    assert cfg is not None
    assert cfg.kind == "sqlserver"
    assert cfg.encrypt is True
    assert cfg.trust_server_certificate is True


def test_odbc_driver_18_is_the_default() -> None:
    assert dbc.DEFAULT_ODBC_DRIVER == "ODBC Driver 18 for SQL Server"
    conn = dbc._sqlserver_connection_string(
        dbc.SourceConfig(
            kind="sqlserver",
            host="h",
            database="d",
            user="u",
            password="p",
        )
    )
    assert "DRIVER={ODBC Driver 18 for SQL Server}" in conn


def test_inplace_sqlserver_connect_uses_settings_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class _Pyodbc:
        Error = Exception

        @staticmethod
        def connect(conn_str: str, **kwargs: Any) -> Any:
            captured["conn_str"] = conn_str
            captured["kwargs"] = kwargs
            con = MagicMock()
            con.timeout = 0
            return con

    monkeypatch.setitem(__import__("sys").modules, "pyodbc", _Pyodbc)
    monkeypatch.setattr(iq, "_noted", lambda *_a, **_k: None)
    cfg = _inplace(settings={"tls": "encrypted"})
    with iq.open_readonly_source(cfg) as guard:
        assert guard is not None
    assert "TrustServerCertificate=yes" in captured["conn_str"]
    assert "Encrypt=yes" in captured["conn_str"]
    assert captured["kwargs"].get("readonly") is True


def test_inplace_sqlserver_driver_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def _no_drivers(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in {"pyodbc", "pymssql"} or name.startswith(("pyodbc.", "pymssql.")):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_drivers)
    with pytest.raises(iq.InplaceQueryError) as caught:
        with iq.open_readonly_source(_inplace()):
            pass
    assert caught.value.code == "driver_missing"
