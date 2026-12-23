"""SILENT-CAPS-01 (dms#762, F-TBD-129 provisional), big-schema slice.

``DMS_BIG_SCHEMA`` (default off) keeps ``MAX_COLUMNS`` columns of a wide table
(keys first, then ranked) and, under a tight token budget, only key columns.
The rest left the prompt with no word. Now the ``big_schema`` meta on the
envelope carries ``columns_cut``: per sent table, the count and the first names
the prompt left out. No cap value changes. Flag off: no ``big_schema`` key at
all, as before. Flag on with nothing cut: the meta has no ``columns_cut``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from dms_executor.big_schema import COLUMNS_CUT_SHOWN, last_meta, reset, retrieve
from dms_executor.envelope import assert_envelope_valid
from test_big_schema_01 import AGG_SQL, FACT, JOIN_Q, NORTH, SOUTH, _catalog, _run, _seed, _totals


def _wide_catalog(extra: int) -> dict[str, Any]:
    cat = _catalog()
    for item in cat["datasets"]:
        if item["name"] == FACT:
            item["columns"] = list(item["columns"]) + [
                {"name": f"fx_{i:02d}", "type": "VARCHAR"} for i in range(extra)
            ]
    return cat


def _cut_for(meta: dict[str, Any], table: str) -> dict[str, Any]:
    found = [entry for entry in meta.get("columns_cut") or [] if entry["table"] == table]
    assert len(found) == 1, meta
    return found[0]


def test_nothing_cut_adds_no_field() -> None:
    reset()
    got = retrieve(JOIN_Q, _catalog())
    meta = last_meta()
    assert meta is not None
    assert FACT in got.picked
    assert "columns_cut" not in meta


def test_the_column_cap_names_the_columns_it_kept_out() -> None:
    reset()
    got = retrieve(JOIN_Q, _wide_catalog(20))
    meta = last_meta()
    assert meta is not None
    entry = _cut_for(meta, FACT)
    # 23 columns. The keep sends the key plus ranked columns (at most 12, and
    # columns with no score only up to a small pad). Every other one is named.
    block = got.prompt.split("table fact_revenue", 1)[1].split("\ntable ", 1)[0]
    shown = [line.split()[0] for line in block.splitlines()[1:] if line.startswith("  ")]
    assert 1 <= len(shown) <= 12
    assert entry["count"] == 23 - len(shown)
    assert len(entry["first"]) == COLUMNS_CUT_SHOWN
    for name in entry["first"]:
        assert name.startswith("fx_")
        assert f"{name} " not in got.prompt and f"{name}:" not in got.prompt
    assert "rev_id" in got.prompt


def test_the_keys_only_fallback_names_what_it_dropped() -> None:
    reset()
    got = retrieve(JOIN_Q, _catalog(), max_tokens=40)
    meta = last_meta()
    assert meta is not None
    assert "rev_id" in got.prompt
    entry = _cut_for(meta, FACT)
    assert set(entry["first"]) == {"revenue_month", "amount"}
    assert entry["count"] == 2


def test_served_answer_carries_the_cut_and_keeps_the_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.big_schema as bs

    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    monkeypatch.setenv("DMS_BIG_SCHEMA", "1")
    db = tmp_path / "big.duckdb"
    _seed(db)
    whole, _prompts, _sub = _run(db, JOIN_Q, [AGG_SQL])
    assert_envelope_valid(whole)
    assert "columns_cut" not in whole["big_schema"]

    monkeypatch.setattr(bs, "MAX_COLUMNS", 1)
    env, prompts, _sub = _run(db, JOIN_Q, [AGG_SQL])
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert _totals(env["rows"]) == {"north": NORTH, "south": SOUTH}
    assert env["rows"] == whole["rows"]
    cut = env["big_schema"]["columns_cut"]
    assert cut
    for entry in cut:
        assert entry["count"] >= 1
        assert entry["first"]
        assert entry["table"] in env["big_schema"]["tables"]
