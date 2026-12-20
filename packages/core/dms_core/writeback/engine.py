"""Write-back state machine: draft through apply and rollback."""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_core.writeback import confirm as confirm_mod
from dms_core.writeback.dryrun import compute_preview
from dms_core.writeback.ledger import FileLedger, VerifyResult
from dms_core.writeback.models import (
    ActionSpec,
    ActionState,
    DiffPreview,
    Operation,
    Snapshot,
    WritebackError,
    key_tuple,
)
from dms_core.writeback.planner import Hop, draft_from_plain, validate_operation
from dms_core.writeback.policy import BlastPolicy
from dms_core.writeback.policy import check as policy_check
from dms_core.writeback.rollback import current_after_hash, expected_after_hash, restore
from dms_core.writeback.sandbox import run_sandbox
from dms_core.writeback.snapshot import capture, hash_affected
from dms_core.writeback.targets import WriteTarget

DIR_ENV = "DMS_WRITEBACK_DIR"
Clock = Callable[[], datetime]


class WritebackEngine:
    """File-backed engine. Persistence is under a caller-supplied directory."""

    def __init__(
        self,
        root: Path,
        *,
        targets: dict[str, WriteTarget] | None = None,
        policy: BlastPolicy | None = None,
        hops: Sequence[Hop] | None = None,
        token_ttl_s: int = 900,
        authorised_actors: frozenset[str] | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.targets = dict(targets or {})
        self.policy = policy or BlastPolicy()
        self.hops = list(hops) if hops is not None else None
        self.token_ttl_s = token_ttl_s
        self.authorised_actors = authorised_actors or frozenset()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.ledger = FileLedger(self.root / "ledger.jsonl")
        self._lock = threading.Lock()
        (self.root / "actions").mkdir(exist_ok=True)
        (self.root / "snapshots").mkdir(exist_ok=True)
        (self.root / "confirmations").mkdir(exist_ok=True)

    @classmethod
    def from_env(cls, **kwargs: Any) -> WritebackEngine:
        raw = os.environ.get(DIR_ENV, "").strip()
        if not raw:
            raise WritebackError("writeback_dir_missing", 500)
        return cls(Path(raw), **kwargs)

    def register(self, target: WriteTarget) -> None:
        self.targets[target.name] = target

    def draft(
        self,
        *,
        target: str,
        operations: Sequence[dict[str, Any] | Operation] | None = None,
        reason: str = "",
        requested_by: str = "",
        plain_text: str = "",
        include_samples: bool = False,
        actor: str = "",
    ) -> ActionSpec:
        tgt = self._target(target)
        provenance = None
        parsed: list[Operation]
        if operations:
            parsed = [
                item if isinstance(item, Operation) else Operation.from_dict(item)
                for item in operations
            ]
            for op in parsed:
                validate_operation(op, tgt.schema)
        elif plain_text.strip():
            samples = tgt.records()[:5] if include_samples else None
            parsed, drafted_reason, provenance = draft_from_plain(
                plain_text,
                tgt.schema,
                hops=self.hops,
                include_samples=include_samples,
                samples=samples,
            )
            reason = reason or drafted_reason
        else:
            raise WritebackError("action_empty", 422)
        now = _iso(self.clock())
        spec = ActionSpec(
            action_id=uuid.uuid4().hex,
            target=tgt.name,
            operations=parsed,
            reason=reason,
            requested_by=requested_by or actor or "user",
            state=ActionState.DRAFT,
            provenance=provenance,
            created_at=now,
            updated_at=now,
        )
        self._save(spec)
        self._log(spec, "drafted", actor or spec.requested_by, {"state": str(spec.state)})
        return spec

    def dry_run(self, action_id: str, *, actor: str = "") -> ActionSpec:
        with self._lock:
            spec = self._load(action_id)
            self._require(spec, {ActionState.DRAFT, ActionState.DRY_RUN})
            tgt = self._target(spec.target)
            before_hash = tgt.state_hash()
            writes = tgt.write_count
            preview = compute_preview(tgt, spec.operations, action_id=spec.action_id)
            if tgt.write_count != writes or tgt.state_hash() != before_hash:
                raise WritebackError("dry_run_wrote", 500)
            spec.preview = preview
            spec.state = ActionState.DRY_RUN
            spec.sandbox = None
            spec.policy = None
            self._touch(spec)
            self._save(spec)
            self._log(
                spec,
                "dry_run",
                actor or spec.requested_by,
                {
                    "affected_count": preview.affected_count,
                    "diff_sha256": preview.diff_sha256,
                },
            )
            return spec

    def sandbox(self, action_id: str, *, actor: str = "") -> ActionSpec:
        with self._lock:
            spec = self._load(action_id)
            self._require(spec, {ActionState.DRY_RUN, ActionState.SANDBOX_TESTED})
            if spec.preview is None:
                raise WritebackError("preview_missing", 409)
            tgt = self._target(spec.target)
            before_hash = tgt.state_hash()
            writes = tgt.write_count
            result = run_sandbox(tgt, spec.operations, spec.preview)
            if tgt.write_count != writes or tgt.state_hash() != before_hash:
                raise WritebackError("sandbox_wrote_target", 500)
            spec.sandbox = result
            if result.get("ok"):
                spec.state = ActionState.SANDBOX_TESTED
                event = "sandbox_tested"
            else:
                spec.state = ActionState.DRY_RUN
                event = "sandbox_failed"
            self._touch(spec)
            self._save(spec)
            self._log(spec, event, actor or spec.requested_by, dict(result))
            if not result.get("ok"):
                raise WritebackError(str(result.get("reason") or "sandbox_failed"), 409)
            return spec

    def policy_check(self, action_id: str, *, actor: str = "") -> ActionSpec:
        with self._lock:
            spec = self._load(action_id)
            self._require(spec, {ActionState.SANDBOX_TESTED, ActionState.POLICY_CHECKED})
            if spec.preview is None:
                raise WritebackError("preview_missing", 409)
            result = policy_check(spec.target, spec.operations, spec.preview, self.policy)
            spec.policy = result
            if result.get("allowed"):
                spec.state = ActionState.POLICY_CHECKED
                event = "policy_checked"
            else:
                spec.state = ActionState.SANDBOX_TESTED
                event = "policy_blocked"
            self._touch(spec)
            self._save(spec)
            self._log(
                spec,
                event,
                actor or spec.requested_by,
                {"allowed": result.get("allowed"), "reasons": result.get("reasons")},
            )
            if not result.get("allowed"):
                reasons = result.get("reasons") or ["policy_denied"]
                raise WritebackError(str(reasons[0]), 403)
            return spec

    def confirm(self, action_id: str, *, actor: str = "") -> tuple[str, str, ActionSpec]:
        with self._lock:
            spec = self._load(action_id)
            self._require(spec, {ActionState.POLICY_CHECKED, ActionState.CONFIRMED})
            if spec.preview is None or not spec.policy or not spec.policy.get("allowed"):
                raise WritebackError("policy_missing", 409)
            token, record = confirm_mod.issue(
                self._confirm_path(action_id),
                action_id=action_id,
                diff_sha256=spec.preview.diff_sha256,
                policy_sha256=str(spec.policy.get("result_sha256") or ""),
                now=self.clock(),
                ttl_s=self.token_ttl_s,
            )
            spec.state = ActionState.CONFIRMED
            self._touch(spec)
            self._save(spec)
            self._log(
                spec,
                "confirmed",
                actor or spec.requested_by,
                {"diff_sha256": spec.preview.diff_sha256, "token_issued": True},
            )
            return token, record.expires_at, spec

    def apply(self, action_id: str, *, token: str, actor: str = "") -> ActionSpec:
        with self._lock:
            spec = self._load(action_id)
            self._require(spec, {ActionState.CONFIRMED})
            if spec.preview is None or not spec.policy:
                raise WritebackError("preview_missing", 409)
            tgt = self._target(spec.target)
            live = compute_preview(tgt, spec.operations, action_id=spec.action_id)
            live_policy = policy_check(spec.target, spec.operations, live, self.policy)
            confirm_mod.consume(
                self._confirm_path(action_id),
                token=token,
                action_id=action_id,
                diff_sha256=live.diff_sha256,
                policy_sha256=str(live_policy.get("result_sha256") or ""),
                now=self.clock(),
            )
            if not live_policy.get("allowed"):
                reasons = live_policy.get("reasons") or ["policy_denied"]
                raise WritebackError(str(reasons[0]), 403)
            snap = capture(tgt, spec.operations, live, action_id=spec.action_id)
            self._save_snapshot(snap)
            spec.snapshot_id = snap.snapshot_id
            spec.snapshot_sha256 = snap.snapshot_sha256
            spec.preview = live
            spec.policy = live_policy
            self._log(
                spec,
                "snapshot",
                actor or spec.requested_by,
                {"snapshot_sha256": snap.snapshot_sha256},
            )
            try:
                tgt.apply(spec.operations)
            except WritebackError:
                restore(
                    tgt,
                    snap,
                    applied_after_hash="",
                    live_after_hash="",
                    force=True,
                    actor=actor or spec.requested_by,
                    authorised=frozenset({actor or spec.requested_by, *self.authorised_actors}),
                )
                raise
            if not _after_matches(tgt, live):
                restore(
                    tgt,
                    snap,
                    applied_after_hash="",
                    live_after_hash="",
                    force=True,
                    actor=actor or spec.requested_by,
                    authorised=frozenset({actor or spec.requested_by, *self.authorised_actors}),
                )
                self._log(
                    spec,
                    "apply_mismatch",
                    actor or spec.requested_by,
                    {"snapshot_sha256": snap.snapshot_sha256},
                )
                self._touch(spec)
                self._save(spec)
                raise WritebackError("apply_mismatch", 409)
            spec.applied_after_hash = expected_after_hash(
                [item.to_dict() for item in live.diffs], tgt.schema.pk_names
            )
            spec.state = ActionState.APPLIED
            self._touch(spec)
            self._save(spec)
            self._log(
                spec,
                "applied",
                actor or spec.requested_by,
                {
                    "after_hash": spec.applied_after_hash,
                    "snapshot_sha256": snap.snapshot_sha256,
                },
            )
            return spec

    def rollback(
        self,
        action_id: str,
        *,
        force: bool = False,
        actor: str = "",
    ) -> ActionSpec:
        with self._lock:
            spec = self._load(action_id)
            self._require(spec, {ActionState.APPLIED})
            if not spec.snapshot_id or spec.preview is None:
                raise WritebackError("snapshot_missing", 409)
            snap = self._load_snapshot(spec.snapshot_id)
            tgt = self._target(spec.target)
            live_hash = current_after_hash(tgt, [item.to_dict() for item in spec.preview.diffs])
            who = actor or spec.requested_by
            allowed = set(self.authorised_actors)
            if force:
                allowed.add(spec.requested_by)
            restore(
                tgt,
                snap,
                applied_after_hash=spec.applied_after_hash,
                live_after_hash=live_hash,
                force=force,
                actor=who,
                authorised=frozenset(allowed),
            )
            restored_hash = hash_affected(tgt, snap)
            if restored_hash != snap.snapshot_sha256:
                raise WritebackError("rollback_verify_failed", 409)
            spec.state = ActionState.ROLLED_BACK
            event = "rollback_forced" if force else "rolled_back"
            self._touch(spec)
            self._save(spec)
            self._log(
                spec,
                event,
                who,
                {
                    "forced": force,
                    "restored_hash": restored_hash,
                    "snapshot_sha256": snap.snapshot_sha256,
                },
            )
            return spec

    def get(self, action_id: str) -> ActionSpec:
        return self._load(action_id)

    def verify_ledger(self) -> VerifyResult:
        return self.ledger.verify()

    def _target(self, name: str) -> WriteTarget:
        tgt = self.targets.get(name)
        if tgt is None:
            raise WritebackError("target_unknown", 404)
        return tgt

    def _require(self, spec: ActionSpec, allowed: set[ActionState]) -> None:
        if spec.state not in allowed:
            raise WritebackError("invalid_state", 409)

    def _load(self, action_id: str) -> ActionSpec:
        path = self._action_path(action_id)
        if not path.is_file():
            raise WritebackError("action_not_found", 404)
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise WritebackError("action_corrupt", 500)
        return ActionSpec.from_dict(raw)

    def _save(self, spec: ActionSpec) -> None:
        path = self._action_path(spec.action_id)
        tmp = path.with_suffix(".tmp")
        payload = json.dumps(spec.to_dict(), indent=2, sort_keys=True) + "\n"
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)

    def _save_snapshot(self, snap: Snapshot) -> None:
        path = self.root / "snapshots" / f"{snap.snapshot_id}.json"
        tmp = path.with_suffix(".tmp")
        payload = json.dumps(snap.to_dict(), indent=2, sort_keys=True) + "\n"
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)

    def _load_snapshot(self, snapshot_id: str) -> Snapshot:
        path = self.root / "snapshots" / f"{snapshot_id}.json"
        if not path.is_file():
            raise WritebackError("snapshot_missing", 409)
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise WritebackError("snapshot_corrupt", 500)
        return Snapshot.from_dict(raw)

    def _action_path(self, action_id: str) -> Path:
        return self.root / "actions" / f"{action_id}.json"

    def _confirm_path(self, action_id: str) -> Path:
        return self.root / "confirmations" / f"{action_id}.json"

    def _touch(self, spec: ActionSpec) -> None:
        spec.updated_at = _iso(self.clock())

    def _log(self, spec: ActionSpec, event: str, actor: str, payload: dict[str, Any]) -> None:
        spec.last_event = event
        self.ledger.append(
            ts=_iso(self.clock()),
            actor=actor,
            action_id=spec.action_id,
            event=event,
            payload=payload,
        )


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _after_matches(target: WriteTarget, preview: DiffPreview) -> bool:
    pk_names = target.schema.pk_names
    now = {key_tuple(pk_names, row): dict(row) for row in target.records()}
    for diff in preview.diffs:
        key = key_tuple(pk_names, diff.key)
        live = now.get(key)
        if diff.after is None:
            if live is not None:
                return False
            continue
        if live != diff.after:
            return False
    return True
