"""ONTO-AUTODRAFT-01 invariant: a machine draft is stored ``proposed``, never served.

The model drafts and DMS checks; only a steward makes an item servable
(DR-0012). Two holds:

1. The drafting modules never call an approve path and never write an
   ``approved`` status.
2. A draft that passes every check is stored with every item ``proposed`` and
   ``served`` false, and ``approved_items`` stays empty.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store

ROOT = Path(__file__).resolve().parents[2]
DRAFTERS = (
    ROOT / "packages/executor/dms_executor/auto_onto.py",
    ROOT / "packages/executor/dms_executor/onto_propose.py",
)
_APPROVE_CALLS = {"approve", "approve_version", "approve_item", "set_status"}


@pytest.mark.parametrize("path", DRAFTERS, ids=lambda p: p.name)
def test_drafting_code_has_no_approve_path(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            assert name not in _APPROVE_CALLS, f"{path.name}:{node.lineno} calls {name}"
        if isinstance(node, ast.Constant) and node.value == "approved":
            raise AssertionError(f"{path.name}:{node.lineno} writes an approved status")


class _Client:
    def complete_structured(self, _messages: Any, schema: Any) -> Any:
        return schema.model_validate(
            {
                "objects": [{"table": "t", "key": ["id"], "label": "T"}],
                "measures": [{"name": "n", "table": "t", "expression": "COUNT(*)"}],
            }
        )


def test_a_checked_draft_is_stored_proposed_and_not_served(tmp_path: Path) -> None:
    from dms_executor.onto_propose import draft_space_ontology

    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE t AS SELECT * FROM (VALUES (1), (2)) v(id)")
    con.close()
    reset_ontology_data_store()
    try:
        out = draft_space_ontology(
            path, ["t"], space_id="s", actor="system:auto-onto", client=_Client(), trigger="upload"
        )
        assert out["status"] == "proposed", out
        assert out["served"] is False
        assert out["items"] and all(i["status"] == "proposed" for i in out["items"])
        assert ontology_data_store().approved_items("s") == []
        assert ontology_data_store().approved_items() == []
    finally:
        reset_ontology_data_store()
