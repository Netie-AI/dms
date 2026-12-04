"""SILENT-CAPS-01 (dms#762), value-index slice.

The background value-index build stops at its time or row budget. Before this
change the record still said ``ready`` and the ask stamped nothing, so a build
that read 36 of 3,602 columns looked complete. Now the build keeps what it never
reached, the ask stamps ``index_partial:<read>/<total>``, and the served
``/v1/chat/ask`` envelope carries ``index_skipped`` with the count and the first
column names. No cap value changes. Catalog names only, never cell values.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_executor import Executor
from dms_executor.demo_warehouse import connect_file
from dms_executor.envelope import assert_envelope_valid
from dms_executor.schema_context import (
    INDEX_SKIPPED_SHOWN,
    _forget_index,
    _load_record,
    build_space_index,
    index_coverage,
    lookup_schema,
)
from test_catalog_schema_01 import ONE_TABLE_SQL, _ask, _file_app

_SPACE = "space-silent-caps"


def _wide(path: Path, columns: int) -> Path:
    cols = ", ".join(f"'v{i}' AS c{i:02d}" for i in range(columns))
    con = connect_file(path)
    try:
        con.execute(f"CREATE TABLE wide AS SELECT {cols}")
    finally:
        con.close()
    return path


def test_a_budget_cut_build_names_the_columns_it_never_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.schema_context as sc

    db = _wide(tmp_path / "wide.duckdb", 30)
    # Each one-value text column spends two rows (count, then the value).
    monkeypatch.setattr(sc, "INDEX_ROW_BUDGET", 4)
    _forget_index(_SPACE)
    try:
        stamp = build_space_index(db, _SPACE, {"wide"}, "duckdb")
        assert stamp == "index_partial:2/30"
        cov = index_coverage(_SPACE)
        assert cov["read"] == 2
        assert cov["total"] == 30
        assert cov["skipped"] == 28
        assert len(cov["first_skipped"]) == INDEX_SKIPPED_SHOWN
        assert cov["first_skipped"][0] == "wide.c02"
        assert "v2" not in str(cov)  # names, never cells
        _schema, looked = lookup_schema(db, {"wide"}, "duckdb", _SPACE)
        assert looked == "index_partial:2/30"
        rec = _load_record(db, _SPACE)
        assert rec is not None
        assert rec["status"] == "ready"
        assert rec["coverage"]["skipped"] == 28
    finally:
        _forget_index(_SPACE)


def test_a_whole_build_stamps_nothing_and_clears_an_old_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.schema_context as sc

    db = _wide(tmp_path / "wide.duckdb", 6)
    _forget_index(_SPACE)
    try:
        monkeypatch.setattr(sc, "INDEX_ROW_BUDGET", 4)
        assert build_space_index(db, _SPACE, {"wide"}, "duckdb") == "index_partial:2/6"
        monkeypatch.setattr(sc, "INDEX_ROW_BUDGET", 8000)
        assert build_space_index(db, _SPACE, {"wide"}, "duckdb") == ""
        assert index_coverage(_SPACE) == {}
        _schema, looked = lookup_schema(db, {"wide"}, "duckdb", _SPACE)
        assert looked == ""
    finally:
        _forget_index(_SPACE)


def test_served_ask_names_the_unread_columns_and_keeps_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.schema_context as sc

    path = tmp_path / "file_space.duckdb"
    app, space_id = _file_app(path, monkeypatch)
    grants = set(Executor(cortex=None, warehouse_path=path).grantable_tables(space_id=space_id))
    sc.stop_index_builds()

    # Whole build: the answer, and no index_skipped.
    _forget_index(space_id)
    assert build_space_index(path, space_id, grants, "duckdb") == ""
    whole, _posts = _ask(app, path, ONE_TABLE_SQL, space_id, monkeypatch)
    assert_envelope_valid(whole)
    assert "index_skipped" not in whole
    assert not str(whole.get("index_stamp") or "").startswith("index_partial:")

    # Cut build: the same answer, and the unread columns are named.
    _forget_index(space_id)
    monkeypatch.setattr(sc, "INDEX_ROW_BUDGET", 1)
    cut_stamp = build_space_index(path, space_id, grants, "duckdb")
    assert cut_stamp.startswith("index_partial:")
    try:
        env, _posts = _ask(app, path, ONE_TABLE_SQL, space_id, monkeypatch)
    finally:
        _forget_index(space_id)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    rows = env.get("rows") or []
    assert len(rows) == 1
    assert int(rows[0]["total"]) == 250
    assert "250" in str(env.get("text") or "")
    assert env.get("text") == whole.get("text")
    assert env.get("rows") == whole.get("rows")
    assert env.get("badge") == whole.get("badge")
    assert cut_stamp in str(env.get("index_stamp") or "")
    skipped: dict[str, Any] = env["index_skipped"]
    read, total = (int(x) for x in cut_stamp.split(":", 1)[1].split("/"))
    assert skipped["read"] == read
    assert skipped["total"] == total
    assert skipped["skipped"] == total - read > 0
    named = skipped["first_skipped"]
    assert named
    assert len(named) == min(skipped["skipped"], INDEX_SKIPPED_SHOWN)
    assert all("." in name for name in named)
    assert any(name.startswith(("bronze.orders.", "bronze.customers.")) for name in named)
    # Names only: no cell value of either table reaches the field.
    for cell in ("Ada Lovelace", "ada@example.com", "Bob Stone"):
        assert cell not in str(skipped)
