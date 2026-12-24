"""The Create overview gives no one person's pay."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest
from dms_executor import create_surface


def test_overview_skips_personal_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE emp_mst (emp_nm VARCHAR, gross_pay INTEGER, leave_days INTEGER)")
    con.execute("INSERT INTO emp_mst VALUES ('Aina Lee', 4111, 3), ('Ivy Ng', 7407, 9)")
    con.close()
    monkeypatch.setattr(create_surface, "_warehouse", lambda: path)
    columns = [
        {"name": "emp_nm", "type": "VARCHAR"},
        {"name": "gross_pay", "type": "INTEGER"},
        {"name": "leave_days", "type": "INTEGER"},
    ]

    out = create_surface._overview({"name": "emp_mst", "columns": columns, "row_count": 2})

    shown = json.dumps(out, default=str)
    for secret in ("7407", "4111", "11518"):
        assert secret not in shown, shown
    assert [s["column"] for s in out["stats"]] == ["leave_days"]
    assert [g["column"] for g in out["groups"]] == ["emp_nm"]
