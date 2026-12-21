"""CONNECT-TLS-01 (#412, F-TBD-71): a SQL landing verifies TLS by default and names its mode.

Journey audit 2026-12-02 (readiness section 6 item 5): the Postgres and MySQL
landing passed no TLS options, so libpq's ``prefer`` and pymysql's plain
socket could send the source password in clear. The landing now reuses the
two fields SQL Server already had (no new key):

- ``encrypt`` on, ``trust_server_certificate`` off (the default): verified.
- ``trust_server_certificate`` on: encrypted, certificate not checked.
- ``encrypt`` off: TLS not required.

The landing receipt names the mode. A verification failure is a named error
that never echoes the driver's text or the password.
"""

from __future__ import annotations

import ssl
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dms_executor import db_connector as dbc
from dms_executor.manifest import ManifestMinter
from test_db_connector import _FakeConnection, _install
from test_ingest_fixes_277 import DATA, FKS, PKS, TABLES, TYPES, _Rig
from test_onto_derive_01 import make_minter

SECRET = "pw-ZQ7-never-echoed"


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


class _Driver:
    """A stand-in driver module that records what ``connect`` was given."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    def connect(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.fail is not None:
            raise self.fail
        return SimpleNamespace(close=lambda: None)


def _cfg(kind: str, **flags: Any) -> dbc.SourceConfig:
    return dbc.SourceConfig(
        kind=kind,  # type: ignore[arg-type]
        host="db.example.net",
        database="sales",
        user="reader",
        password=SECRET,
        **flags,
    )


def _open(monkeypatch: pytest.MonkeyPatch, module: str, cfg: dbc.SourceConfig) -> dict[str, Any]:
    driver = _Driver()
    monkeypatch.setitem(sys.modules, module, driver)
    with dbc.connect(cfg):
        pass
    assert len(driver.calls) == 1
    return driver.calls[0]


@pytest.mark.parametrize(
    ("flags", "sslmode", "mode"),
    [
        ({}, "verify-full", "verified"),
        ({"trust_server_certificate": True}, "require", "unverified"),
        ({"encrypt": False}, "prefer", "not_required"),
    ],
)
def test_postgres_landing_passes_its_tls_mode_to_the_driver(
    monkeypatch: pytest.MonkeyPatch, flags: dict[str, Any], sslmode: str, mode: str
) -> None:
    cfg = _cfg("postgresql", **flags)
    kwargs = _open(monkeypatch, "psycopg", cfg)
    assert kwargs["sslmode"] == sslmode
    assert ("sslrootcert" in kwargs) is (mode == "verified")
    if mode == "verified":
        assert kwargs["sslrootcert"] == "system"
    assert dbc.tls_mode(cfg) == mode


@pytest.mark.parametrize(
    ("flags", "mode"),
    [
        ({}, "verified"),
        ({"trust_server_certificate": True}, "unverified"),
        ({"encrypt": False}, "not_required"),
    ],
)
def test_mysql_landing_passes_its_tls_mode_to_the_driver(
    monkeypatch: pytest.MonkeyPatch, flags: dict[str, Any], mode: str
) -> None:
    cfg = _cfg("mysql", **flags)
    kwargs = _open(monkeypatch, "pymysql", cfg)
    assert dbc.tls_mode(cfg) == mode
    if mode == "not_required":
        assert "ssl" not in kwargs
        return
    ctx = kwargs["ssl"]
    assert isinstance(ctx, ssl.SSLContext)
    if mode == "verified":
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    else:
        assert ctx.verify_mode == ssl.CERT_NONE and ctx.check_hostname is False


@pytest.mark.parametrize(("kind", "module"), [("postgresql", "psycopg"), ("mysql", "pymysql")])
def test_a_server_that_fails_verification_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, kind: str, module: str
) -> None:
    driver = _Driver(fail=Exception(f"SSL error: certificate verify failed for {SECRET}"))
    monkeypatch.setitem(sys.modules, module, driver)
    with pytest.raises(dbc.SourceConnectionError) as caught:
        with dbc.connect(_cfg(kind)):
            pass
    message = str(caught.value)
    assert "TLS verification failed" in message
    assert SECRET not in message and "certificate verify failed" not in message
    assert caught.value.__cause__ is None


def test_a_plain_connect_failure_stays_generic(monkeypatch: pytest.MonkeyPatch) -> None:
    driver = _Driver(fail=Exception(f"password authentication failed: {SECRET}"))
    monkeypatch.setitem(sys.modules, "psycopg", driver)
    with pytest.raises(dbc.SourceConnectionError) as caught:
        with dbc.connect(_cfg("postgresql")):
            pass
    assert str(caught.value) == "could not connect to postgresql://db.example.net:5432/sales"


def test_sql_server_keeps_its_mode_names() -> None:
    assert dbc.tls_mode(_cfg("sqlserver")) == "verified"
    assert dbc.tls_mode(_cfg("sqlserver", trust_server_certificate=True)) == "unverified"
    assert dbc.tls_mode(_cfg("sqlserver", encrypt=False)) == "not_required"


@pytest.mark.parametrize(
    ("extra", "mode"),
    [
        ({}, "verified"),
        ({"trust_server_certificate": True}, "unverified"),
        ({"encrypt": False}, "not_required"),
    ],
)
def test_the_landing_receipt_names_the_tls_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    extra: dict[str, Any],
    mode: str,
) -> None:
    rig = _Rig(tmp_path, monkeypatch, minter)
    space = rig.space("TLS schools")
    _install(monkeypatch, _FakeConnection(TABLES, DATA, pks=PKS, fks=FKS, column_types=TYPES))
    body = {
        "kind": "postgresql",
        "host": "db.example.net",
        "database": "schools",
        "user": "reader",
        "password": SECRET,
        "space_id": space,
        **extra,
    }
    r = rig.client.post("/v1/studio/sources/sql", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["tls"] == mode
    assert SECRET not in r.text
