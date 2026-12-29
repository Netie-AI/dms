"""Handover check through the real read-only connector (``dms_executor.db_connector``).

SQLite files stand in for the two live systems: the connector lists the tables,
lands each mapped table with its ``max_rows`` cap, and the kit compares the
landed copies. Both source files must be byte-identical afterwards.
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest
import yaml
from hv_fixture import APPROVAL, check, kinds, kit, rows

OLD = [
    "CREATE TABLE inv (id INTEGER PRIMARY KEY, status TEXT, amount NUMERIC(12,2), ccy TEXT)",
    "INSERT INTO inv VALUES (1, 'open', 10.50, 'MYR'), (2, 'open', 20.00, 'SGD'), "
    "(3, 'paid', 30.25, 'MYR')",
    "CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT)",
]
NEW = [
    "CREATE TABLE invoice (inv_no INTEGER PRIMARY KEY, state TEXT, total NUMERIC(12,2), "
    "currency TEXT)",
    "INSERT INTO invoice VALUES (1, 'open', 10.50, 'MYR'), (2, 'open', 20.00, 'SGD'), "
    "(3, 'paid', 30.25, 'MYR')",
]
MAPPING = {
    **APPROVAL,
    "tables": [
        {
            "old": "inv",
            "new": "invoice",
            "key": ["id"],
            "columns": {
                "id": "inv_no",
                "status": "state",
                "amount": {"new": "total", "unit": "ccy"},
                "ccy": "currency",
            },
        }
    ],
    "not_moved_tables": {"note": "free-text notes stay in the archive"},
}


def _sqlite(path: Path, statements: list[str]) -> None:
    con = sqlite3.connect(path)
    try:
        for sql in statements:
            con.execute(sql)
        con.commit()
    finally:
        con.close()


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(tmp: Path, monkeypatch: pytest.MonkeyPatch, new: list[str], **section: object):
    root = tmp / "sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    _sqlite(root / "old.sqlite", OLD)
    _sqlite(root / "new.sqlite", new)
    before = {p.name: _digest(p) for p in root.iterdir()}
    eng = tmp / "eng"
    eng.mkdir()
    (eng / "handover_map.yaml").write_text(yaml.safe_dump(MAPPING), encoding="utf-8")
    data = {
        "handover": {
            "old": {"kind": "sqlite", "database": str(root / "old.sqlite")},
            "new": {"kind": "sqlite", "database": str(root / "new.sqlite")},
            "memory_limit": "512MB",
            **section,
        }
    }
    out = eng / "runs" / "r"
    doc = kit.run(eng, data, out)
    # Read-only: neither system changed.
    assert {p.name: _digest(p) for p in root.iterdir()} == before
    return doc, out


def test_identical_live_sources_pass_through_the_connector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc, out = _run(tmp_path, monkeypatch, NEW)
    assert doc["status"] == "PASS", [(c["id"], c["status"], c["evidence"]) for c in doc["checks"]]
    assert rows(out) == []
    assert (out / "work" / "old.duckdb").is_file()
    assert check(doc, "K13.20.01")["status"] == "PASS"


def test_a_lost_row_in_a_live_source_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost = [
        NEW[0],
        "INSERT INTO invoice VALUES (1, 'open', 10.50, 'MYR'), (3, 'paid', 30.25, 'MYR')",
    ]
    doc, out = _run(tmp_path, monkeypatch, lost)
    assert doc["status"] == "FAIL"
    assert [(r["kind"], r["key"]) for r in rows(out)] == [("missing_row", ["2"])]


def test_a_read_cut_by_max_rows_is_blocked_and_claims_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The new side holds 3 rows; only 2 are read. Row 3 is unknown, not missing.
    doc, out = _run(tmp_path, monkeypatch, NEW, max_rows=2)
    assert doc["status"] == "BLOCKED"
    k3 = check(doc, "K13.03")
    assert k3["status"] == "BLOCKED"
    assert sorted(k3["evidence"]["truncated"]) == ["new:main.invoice", "old:main.inv"]
    k10 = check(doc, "K13.10.01")
    assert k10["status"] == "BLOCKED" and k10["evidence"]["findings"] == {}
    assert kinds(rows(out)) == {"blocked": 2}


def test_an_unmapped_live_table_is_refused_before_landing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc, out = _run(tmp_path, monkeypatch, [*NEW, "CREATE TABLE sessions (id INTEGER)"])
    assert doc["status"] == "BLOCKED"
    assert check(doc, "K13.02")["evidence"]["unmapped_new_tables"] == ["main.sessions"]
    assert not (out / "work").exists()
