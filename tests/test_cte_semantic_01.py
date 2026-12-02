"""A granted read-only CTE is not cte_over_join.

A filter, a window, and a second use pass when every table and column is
granted. An ungranted object and a write refuse. The JOIN_HOLE shapes still
return the wrong total and the checker still refuses them.

The live A/B rca.json files live on the Grok box under
``/workspace/nl61-live-ab/``. When that directory or ``NL61_RCA_DIR`` is
present, every recorded checker refusal is run again on this checker.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.space_ontology import (
    load_space_ontology,
    relation_columns,
    set_ontology_store,
    unverified_join_reason,
)
from test_onto_derive_01 import JOIN_HOLE_SHAPES, _oracle, _space, make_minter

_FILTERED = (
    "WITH x AS (SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
    "WHERE school_id IS NOT NULL GROUP BY district_id) "
    "SELECT d.name, x.n FROM bronze.public_districts d "
    "JOIN x ON x.district_id = d.district_id"
)
_FILTERED_PLAIN = (
    "SELECT d.name, x.n FROM bronze.public_districts d JOIN ("
    "SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
    "WHERE school_id IS NOT NULL GROUP BY district_id) x "
    "ON x.district_id = d.district_id"
)
_WINDOW = (
    "WITH c AS (SELECT district_id, ROW_NUMBER() OVER (PARTITION BY district_id "
    "ORDER BY school_id) AS rn FROM bronze.public_schools) "
    "SELECT d.name FROM c JOIN bronze.public_districts d "
    "ON c.district_id = d.district_id WHERE c.rn = 1"
)
_WINDOW_PLAIN = (
    "SELECT d.name FROM ("
    "SELECT district_id, ROW_NUMBER() OVER (PARTITION BY district_id "
    "ORDER BY school_id) AS rn FROM bronze.public_schools) c "
    "JOIN bronze.public_districts d ON c.district_id = d.district_id "
    "WHERE c.rn = 1"
)
_TWICE = (
    "WITH x AS (SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
    "GROUP BY district_id) "
    "SELECT a.district_id, a.n FROM x a JOIN x b ON a.district_id = b.district_id"
)
_TWICE_PLAIN = (
    "SELECT a.district_id, a.n FROM ("
    "SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
    "GROUP BY district_id) a JOIN ("
    "SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
    "GROUP BY district_id) b ON a.district_id = b.district_id"
)


def _why(rig: Any) -> Any:
    onto = load_space_ontology(rig.space_id)
    assert onto is not None
    con = duckdb.connect(str(rig.lake))
    try:
        violations = onto.verify(con)
    finally:
        con.close()
    cols = relation_columns(onto, rig.lake)

    def why(sql: str) -> str | None:
        return unverified_join_reason(sql, onto, violations, columns_of=cols)

    return why


def _rca_files() -> list[Path]:
    roots = [Path("/workspace/nl61-live-ab")]
    named = os.environ.get("NL61_RCA_DIR", "").strip()
    if named:
        roots.append(Path(named))
    found: list[Path] = []
    for root in roots:
        if root.is_dir():
            found.extend(sorted(root.rglob("rca.json")))
    return found


def _refusals(node: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(node, dict):
        sql = node.get("sql") or node.get("model_sql")
        reason = str(node.get("reason") or node.get("checker") or "")
        if isinstance(sql, str) and (
            "unverified_join" in reason or "cte_over_join" in reason
        ):
            out.append(node)
        for value in node.values():
            _refusals(value, out)
    elif isinstance(node, list):
        for value in node:
            _refusals(value, out)


def _matched_gold(row: dict[str, Any]) -> bool | None:
    for key in ("matches_gold", "sql_ok", "exec_eq_gold", "gold_match"):
        if isinstance(row.get(key), bool):
            return bool(row[key])
    return None


def _open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    minted = make_minter(monkeypatch)
    set_ontology_store(OntologyStore())
    return _space(tmp_path, monkeypatch, minted)


def test_granted_cte_shapes_match_the_plain_read_and_holes_stay_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = _open(tmp_path, monkeypatch)
    why = _why(rig)
    pairs = ((_FILTERED, _FILTERED_PLAIN), (_WINDOW, _WINDOW_PLAIN), (_TWICE, _TWICE_PLAIN))
    for cte, plain in pairs:
        assert why(cte) is None, (cte, why(cte))
        assert _oracle(rig.lake, cte) == _oracle(rig.lake, plain)
    derived = (
        "SELECT d.name, x.n FROM bronze.public_districts d JOIN ("
        "SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
        "WHERE school_id IS NOT NULL GROUP BY district_id) x "
        "ON x.district_id = d.district_id"
    )
    assert why(derived) == "unverified_join:derived_table_over_join"
    for name, shape in JOIN_HOLE_SHAPES.items():
        assert why(shape["sql"]) is not None, name
        assert _oracle(rig.lake, shape["sql"]) == [{"total": shape["wrong"]}]
        assert shape["wrong"] != shape["true"]


def test_live_rca_refusals_pass_only_when_the_recorded_exec_matches_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replay recorded checker refusals. A pass requires the file's own gold flag."""
    files = _rca_files()
    if not files:
        assert not Path("/workspace/nl61-live-ab").exists()
        pytest.skip("rca.json is on the Grok box, not this machine")
    rig = _open(tmp_path, monkeypatch)
    why = _why(rig)
    seen = 0
    for path in files:
        rows: list[dict[str, Any]] = []
        _refusals(json.loads(path.read_text()), rows)
        for row in rows:
            seen += 1
            verdict = why(str(row.get("sql") or row.get("model_sql")))
            matched = _matched_gold(row)
            if matched is True:
                assert verdict is None, (path, verdict)
            elif matched is False:
                assert verdict is not None, path
    assert seen, files
