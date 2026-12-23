"""Sandbox test execution. Applies to a clone; never touches the real target."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from dms_core.writeback.models import DiffPreview, Operation, WritebackError, key_tuple
from dms_core.writeback.targets import WriteTarget, hash_records


def run_sandbox(
    target: WriteTarget,
    operations: Sequence[Operation],
    preview: DiffPreview,
) -> dict[str, Any]:
    clone = target.clone()
    try:
        clone.apply(operations)
    except WritebackError as exc:
        return {
            "ok": False,
            "reason": exc.code,
            "affected_count": 0,
            "post_hash": clone.state_hash(),
        }
    pk_names = target.schema.pk_names
    after_rows = clone.records()
    after_map = {key_tuple(pk_names, row): dict(row) for row in after_rows}
    for diff in preview.diffs:
        key = key_tuple(pk_names, diff.key)
        current = after_map.get(key)
        if diff.after is None:
            if current is not None:
                return _fail(clone, "sandbox_postcondition")
            continue
        if current != diff.after:
            return _fail(clone, "sandbox_postcondition")
    return {
        "ok": True,
        "reason": "sandbox_ok",
        "affected_count": preview.affected_count,
        "post_hash": hash_records(after_rows, pk_names),
    }


def _fail(clone: WriteTarget, reason: str) -> dict[str, Any]:
    return {
        "ok": False,
        "reason": reason,
        "affected_count": 0,
        "post_hash": clone.state_hash(),
    }
