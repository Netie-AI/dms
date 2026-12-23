"""Dry-run diff preview. Reads the target; never writes."""

from __future__ import annotations

from collections.abc import Sequence

from dms_core.writeback.models import (
    SAMPLE_DIFF_CAP,
    DiffPreview,
    Operation,
    RecordDiff,
    canonical_dumps,
    key_tuple,
    record_key,
    sha256_hex,
)
from dms_core.writeback.targets import WriteTarget, apply_operations


def compute_preview(
    target: WriteTarget,
    operations: Sequence[Operation],
    *,
    action_id: str = "",
) -> DiffPreview:
    pk_names = target.schema.pk_names
    before_rows = target.records()
    after_rows = apply_operations(before_rows, operations, pk_names)
    before_map = {key_tuple(pk_names, row): dict(row) for row in before_rows}
    after_map = {key_tuple(pk_names, row): dict(row) for row in after_rows}
    keys = list(dict.fromkeys([*before_map, *after_map]))
    diffs: list[RecordDiff] = []
    fields: set[str] = set()
    for key in keys:
        before = before_map.get(key)
        after = after_map.get(key)
        if before == after:
            continue
        sample = after or before or {}
        diffs.append(
            RecordDiff(
                key=record_key(pk_names, sample),
                before=None if before is None else dict(before),
                after=None if after is None else dict(after),
            )
        )
        if before is None and after is not None:
            fields.update(after.keys())
        elif after is None and before is not None:
            fields.update(before.keys())
        else:
            assert before is not None and after is not None
            changed = set(before) | set(after)
            fields.update(name for name in changed if before.get(name) != after.get(name))
    digest = sha256_hex(
        canonical_dumps(
            {
                "affected_fields": sorted(fields),
                "diffs": [item.to_dict() for item in diffs],
            }
        )
    )
    return DiffPreview(
        action_id=action_id,
        affected_count=len(diffs),
        sample_diffs=diffs[:SAMPLE_DIFF_CAP],
        diffs=diffs,
        affected_fields=sorted(fields),
        diff_sha256=digest,
    )
