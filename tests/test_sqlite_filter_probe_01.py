"""A SQLite warehouse is probed with stdlib sqlite3, not DuckDB's sqlite extension.

DuckDB serving connections lock enable_external_access=false, and the API image
cannot INSTALL sqlite into /.duckdb. Clause 1 on a .sqlite file used to end in
"I could not check". The probe opens the file with sqlite3 instead.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from dms_executor.stated_values import (
    REASON_VALUE_NOT_FOUND,
    REASON_VALUE_SPLIT,
    _open_value_con,
    missing_filter_value_reason,
)


def _sales(tmp_path: Path) -> Path:
    db = tmp_path / "sales.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table orders (region text, amount real, status text)")
    con.execute("insert into orders values ('North', 120.0, 'paid'), ('South', 50.0, 'paid')")
    con.commit()
    con.close()
    return db


def test_a_stored_filter_on_sqlite_is_not_unchecked(tmp_path: Path) -> None:
    db = _sales(tmp_path)
    sql = "select sum(amount) as sales from orders where status = 'paid'"
    assert missing_filter_value_reason(sql, db, grantable={"orders"}, dialect="sqlite") is None


def test_a_missing_filter_on_sqlite_names_the_stored_values(tmp_path: Path) -> None:
    db = _sales(tmp_path)
    sql = "select sum(amount) as sales from orders where status = 'void'"
    reason = missing_filter_value_reason(sql, db, grantable={"orders"}, dialect="sqlite")
    assert reason is not None
    assert reason.startswith(f"{REASON_VALUE_NOT_FOUND}:")
    assert "I could not check" not in reason
    assert "matches no row" in reason
    assert "paid" in reason


def _flags(tmp_path: Path) -> Path:
    db = tmp_path / "flags.sqlite"
    con = sqlite3.connect(db)
    con.execute("create table flags (is_open text)")
    con.executemany(
        "insert into flags values (?)",
        [("N",), ("No",), ("false",), ("0",), ("f",), ("Y",), ("TRUE",), ("Yes",)],
    )
    con.commit()
    con.close()
    return db


def test_sqlite_flag_spellings_split_like_the_engine_cast(tmp_path: Path) -> None:
    db = _flags(tmp_path)
    sql = "select count(*) as n from flags where is_open = 'N'"
    reason = missing_filter_value_reason(sql, db, grantable={"flags"}, dialect="sqlite")
    assert reason is not None
    assert reason.startswith(f"{REASON_VALUE_SPLIT}:")
    assert "I could not check" not in reason
    assert "mean false" in reason


def test_sqlite_ilike_filter_split_does_not_end_unchecked(tmp_path: Path) -> None:
    db = _flags(tmp_path)
    sql = "select count(*) as n from flags where is_open ILIKE 'n'"
    reason = missing_filter_value_reason(sql, db, grantable={"flags"}, dialect="sqlite")
    assert reason is not None
    assert "I could not check" not in reason
    assert reason.startswith(f"{REASON_VALUE_SPLIT}:")


def test_sqlite_probe_cannot_attach_and_create(tmp_path: Path) -> None:
    db = _sales(tmp_path)
    con = _open_value_con(db, "sqlite")
    err: sqlite3.Error | None = None
    try:
        try:
            con.execute("ATTACH ':memory:' AS extra")
            con.execute("CREATE TABLE extra.written (x INTEGER)")
        except sqlite3.Error as exc:
            err = exc
    finally:
        con.close()
    assert err is not None, "probe connection allowed ATTACH plus CREATE"
