"""Restore a snapshot exactly. Conflict unless force from an authorised actor."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from dms_core.writeback.models import (
    Snapshot,
    WritebackError,
    canonical_dumps,
    key_tuple,
    record_key,
)
from dms_core.writeback.snapshot import hash_affected
from dms_core.writeback.targets import WriteTarget, hash_records


def expected_after_hash(
    preview_diffs: Sequence[Mapping[str, Any]], pk_names: tuple[str, ...]
) -> str:
    rows = []
    for raw in preview_diffs:
        after = raw.get("after") if isinstance(raw, Mapping) else None
        if after is None:
            continue
        rows.append(dict(after))
    return hash_records(rows, pk_names)


def current_after_hash(target: WriteTarget, preview_diffs: Sequence[Mapping[str, Any]]) -> str:
    pk_names = target.schema.pk_names
    keys = set()
    for raw in preview_diffs:
        key = raw.get("key") if isinstance(raw, Mapping) else None
        if isinstance(key, Mapping):
            keys.add(key_tuple(pk_names, key))
    rows = [row for row in target.records() if key_tuple(pk_names, row) in keys]
    return hash_records(rows, pk_names)


def restore(
    target: WriteTarget,
    snapshot: Snapshot,
    *,
    applied_after_hash: str,
    live_after_hash: str,
    force: bool,
    actor: str,
    authorised: frozenset[str],
) -> str:
    if live_after_hash != applied_after_hash:
        if not force:
            raise WritebackError("rollback_conflict", 409)
        if actor not in authorised:
            raise WritebackError("rollback_force_denied", 403)
    pk_names = target.schema.pk_names
    by_key = {key_tuple(pk_names, row): dict(row) for row in target.records()}
    for raw_key in snapshot.inserted_keys:
        by_key.pop(key_tuple(pk_names, raw_key), None)
    for row in snapshot.before:
        by_key[key_tuple(pk_names, row)] = dict(row)
    target.replace_all(list(by_key.values()))
    restored = hash_affected(target, snapshot)
    if restored != snapshot.snapshot_sha256 and not _same_before(target, snapshot):
        raise WritebackError("rollback_verify_failed", 409)
    return snapshot.snapshot_sha256


def _same_before(target: WriteTarget, snapshot: Snapshot) -> bool:
    pk_names = target.schema.pk_names
    current = {
        canonical_dumps(record_key(pk_names, row)): dict(row)
        for row in target.records()
    }
    for row in snapshot.before:
        digest = canonical_dumps(record_key(pk_names, row))
        if current.get(digest) != dict(row):
            return False
    for raw_key in snapshot.inserted_keys:
        if canonical_dumps(dict(raw_key)) in current:
            # inserted key may collide with a dict dump of a full row; check tuple
            key = key_tuple(pk_names, raw_key)
            if any(key_tuple(pk_names, row) == key for row in target.records()):
                return False
    return True
