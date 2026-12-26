"""Handover check against a real SQL Server, read through the connector.

Skipped unless a server is named::

    DMS_TEST_SQLSERVER_HOST=127.0.0.1 DMS_TEST_SQLSERVER_PORT=1433 \\
    DMS_TEST_SQLSERVER_USER=sa FDE_SOURCE_PASSWORD=... \\
    pytest tests/handover/test_handover_check_sqlserver.py

The login must be able to create two scratch databases (``hv_old``, ``hv_new``):
the test plants faults in them, runs the kit with both sides ``kind: sqlserver``
and drops them afterwards. The kit itself only reads. Needs ``pyodbc`` and
ODBC Driver 18, as the ``sqlserver`` job of ``fde-engines.yml`` installs.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
import yaml
from hv_fixture import APPROVAL, check, kit, rows

HOST = os.environ.get("DMS_TEST_SQLSERVER_HOST", "").strip()
PORT = int(os.environ.get("DMS_TEST_SQLSERVER_PORT", "1433") or 1433)
USER = os.environ.get("DMS_TEST_SQLSERVER_USER", "sa")
PW_ENV = "FDE_SOURCE_PASSWORD"

pytestmark = pytest.mark.skipif(
    not HOST or not os.environ.get(PW_ENV),
    reason="no SQL Server: set DMS_TEST_SQLSERVER_HOST and FDE_SOURCE_PASSWORD",
)

OLD = [
    "CREATE TABLE dbo.Customer (CustId INT PRIMARY KEY, Name NVARCHAR(200), "
    "Joined DATE, Balance DECIMAL(14,4), Ccy CHAR(3), Active CHAR(1))",
    "INSERT INTO dbo.Customer VALUES "
    "(1, N'Aina Rahman ', '2025-01-31', 10.5000, 'MYR', 'Y'), "
    "(2, N'Bala Kumar', '2025-02-01', 20.1250, 'SGD', 'N'), "
    "(3, N'陈美玲', '2025-03-15', 30.0000, 'MYR', 'Y'), "
    "(4, N'Devi Nair', '2025-04-01', 40.0000, 'MYR', 'Y')",
]
NEW = [
    "CREATE SCHEMA crm",
    "CREATE TABLE crm.party (party_no VARCHAR(10) PRIMARY KEY, display_name NVARCHAR(200), "
    "joined_on DATETIME2, balance DECIMAL(14,2), currency CHAR(3), status VARCHAR(10))",
    # 1 arrives trimmed, mapped and rounded; 2 is lost; 3 keeps its Unicode name;
    # 4 has a changed balance; 05 is a key the old system never had.
    "INSERT INTO crm.party VALUES "
    "('1', N'Aina Rahman', '2025-01-31T00:00:00', 10.50, 'MYR', 'Active'), "
    "('3', N'陈美玲', '2025-03-15T00:00:00', 30.00, 'MYR', 'Active'), "
    "('4', N'Devi Nair', '2025-04-01T00:00:00', 41.00, 'MYR', 'Active'), "
    "('05', N'Eusoff', '2025-05-01T00:00:00', 1.00, 'MYR', 'Active')",
]
MAPPING: dict[str, Any] = {
    **APPROVAL,
    "tables": [
        {
            "old": "dbo.Customer",
            "new": "crm.party",
            "key": ["CustId"],
            "columns": {
                "CustId": "party_no",
                "Name": {"new": "display_name", "rules": ["trim"]},
                "Joined": "joined_on",
                "Balance": {"new": "balance", "rules": [{"scale": 2}], "unit": "Ccy"},
                "Ccy": "currency",
                "Active": {
                    "new": "status",
                    "rules": [{"value_map": {"Y": "Active", "N": "Closed"}}],
                },
            },
        }
    ],
}


def _odbc(database: str) -> Any:
    import pyodbc

    cs = (
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER={HOST},{PORT};DATABASE={database};UID={USER};PWD={{{os.environ[PW_ENV]}}};"
        "Encrypt=no;TrustServerCertificate=yes;"
    )
    return pyodbc.connect(cs, autocommit=True, timeout=15)


@pytest.fixture()
def databases() -> Any:
    pytest.importorskip("pyodbc")
    master = _odbc("master")
    for name, statements in (("hv_old", OLD), ("hv_new", NEW)):
        master.execute(f"IF DB_ID('{name}') IS NOT NULL DROP DATABASE {name}")
        master.execute(f"CREATE DATABASE {name}")
        con = _odbc(name)
        for sql in statements:
            con.execute(sql)
        con.close()
    yield
    for name in ("hv_old", "hv_new"):
        master.execute(
            f"IF DB_ID('{name}') IS NOT NULL BEGIN "
            f"ALTER DATABASE {name} SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"DROP DATABASE {name} END"
        )
    master.close()


def _side(database: str) -> dict[str, Any]:
    return {
        "kind": "sqlserver",
        "host": HOST,
        "port": PORT,
        "database": database,
        "user": USER,
        "password_env": PW_ENV,
        "encrypt": False,
        "trust_server_certificate": True,
    }


def test_sql_server_pair_through_the_connector(databases: None, tmp_path: Path) -> None:
    eng = tmp_path / "eng"
    eng.mkdir()
    (eng / "handover_map.yaml").write_text(
        yaml.safe_dump(MAPPING, allow_unicode=True), encoding="utf-8"
    )
    data = {"handover": {"old": _side("hv_old"), "new": _side("hv_new"), "memory_limit": "512MB"}}
    out = eng / "runs" / "r"
    doc = kit.run(eng, data, out)
    assert check(doc, "K13.01")["status"] == "PASS"
    assert check(doc, "K13.02")["status"] == "PASS", check(doc, "K13.02")["evidence"]
    assert check(doc, "K13.03")["status"] == "PASS"
    found = {(r["kind"], tuple(r["key"]), r["column"]) for r in rows(out)}
    # INT 1 and VARCHAR '1' are the same key as text; '05' is not 5 without leading_zeros.
    assert found == {
        ("missing_row", ("2",), ""),
        ("extra_row", ("05",), ""),
        ("changed_value", ("4",), "Balance"),
    }
    k10 = check(doc, "K13.10.01")
    assert k10["status"] == "FAIL"
    assert k10["evidence"]["matched_by_rule"]["Name"] == 1
    assert k10["evidence"]["matched_by_rule"]["Active"] == 3
    totals = check(doc, "K13.20.01")
    assert totals["status"] == "FAIL"
    assert {t["unit"] for t in totals["evidence"]["totals"]} == {"MYR", "SGD"}
    # The password never reaches the report.
    import json

    assert os.environ[PW_ENV] not in json.dumps(doc)
