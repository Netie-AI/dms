"""Pre-write snapshot of affected records and versions/etags."""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from dms_core.writeback.models import (
    DiffPreview,
    Operation,
    Snapshot,
    canonical_dumps,
    record_key,
    sha256_hex,
)
from dms_core.writeback.targets import WriteTarget


def capture(
    target: WriteTarget,
    operations: Sequence[Operation],
    preview: DiffPreview,
    *,
    action_id: str,
) -> Snapshot:
    del operations
    pk_names = target.schema.pk_names
    before: list[dict] = []
    inserted_keys: list[dict] = []
    versions: dict[str, str] = {}
    for diff in preview.diffs:
        if diff.before is None:
            inserted_keys.append(dict(diff.key))
            continue
        row = dict(diff.before)
        before.append(row)
        versions[_key_id(pk_names, row)] = target.etag(row)
    before.sort(key=lambda row: _key_id(pk_names, row))
    inserted_keys.sort(key=lambda key: canonical_dumps(key))
    body = _body(before, inserted_keys, versions)
    return Snapshot(
        snapshot_id=uuid.uuid4().hex,
        action_id=action_id,
        before=before,
        inserted_keys=inserted_keys,
        versions=versions,
        snapshot_sha256=sha256_hex(canonical_dumps(body)),
    )


def hash_affected(target: WriteTarget, snapshot: Snapshot) -> str:
    """Hash the restored before-rows the snapshot named."""
    pk_names = target.schema.pk_names
    wanted = {_key_id(pk_names, row) for row in snapshot.before}
    current = []
    for row in target.records():
        if _key_id(pk_names, row) in wanted:
            current.append(dict(row))
    current.sort(key=lambda row: _key_id(pk_names, row))
    versions = {_key_id(pk_names, row): target.etag(row) for row in current}
    inserted = sorted(snapshot.inserted_keys, key=lambda key: canonical_dumps(key))
    return sha256_hex(canonical_dumps(_body(current, inserted, versions)))


def _body(
    before: list[dict],
    inserted_keys: list[dict],
    versions: dict[str, str],
) -> dict:
    return {
        "before": before,
        "inserted_keys": inserted_keys,
        "versions": versions,
    }


def _key_id(pk_names: tuple[str, ...], row: dict) -> str:
    return sha256_hex(canonical_dumps(record_key(pk_names, row)))
