"""Typed records for governed write-back. Structural only; no domain rules."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

GENESIS_HASH = "0" * 64
SAMPLE_DIFF_CAP = 20
HOPS = ("shim", "claude_api", "cursor_shim")


class WritebackError(Exception):
    """A write-back call stopped. ``code`` is safe to return to the client."""

    def __init__(self, code: str, status: int = 400) -> None:
        self.code = code
        self.status = status
        super().__init__(code)

    def __repr__(self) -> str:
        return f"WritebackError(code={self.code!r}, status={self.status!r})"


class OperationKind(StrEnum):
    INSERT = "insert"
    UPDATE = "update"
    DELETE = "delete"
    UPSERT = "upsert"


class ActionState(StrEnum):
    DRAFT = "draft"
    DRY_RUN = "dry_run"
    SANDBOX_TESTED = "sandbox_tested"
    POLICY_CHECKED = "policy_checked"
    CONFIRMED = "confirmed"
    APPLIED = "applied"
    ROLLED_BACK = "rolled_back"


def canonical_dumps(value: Any) -> str:
    """Stable JSON for hashing. Keys sorted, no extra whitespace."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_json_default)


def sha256_hex(value: bytes | str) -> str:
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def _json_default(value: Any) -> Any:
    if isinstance(value, StrEnum):
        return str(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    raise TypeError(f"unserializable:{type(value).__name__}")


def record_key(pk_names: tuple[str, ...], record: Mapping[str, Any]) -> dict[str, Any]:
    return {name: record.get(name) for name in pk_names}


def key_tuple(pk_names: tuple[str, ...], record: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(record.get(name) for name in pk_names)


def matches(record: Mapping[str, Any], selector: Mapping[str, Any]) -> bool:
    return all(record.get(name) == value for name, value in selector.items())


@dataclass
class Column:
    name: str
    type: str
    primary_key: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Column:
        return cls(
            name=str(raw["name"]),
            type=str(raw.get("type") or "string"),
            primary_key=bool(raw.get("primary_key")),
        )


@dataclass
class TargetSchema:
    name: str
    columns: list[Column]

    @property
    def pk_names(self) -> tuple[str, ...]:
        names = tuple(col.name for col in self.columns if col.primary_key)
        if not names:
            raise WritebackError("schema_pk_missing", 422)
        return names

    @property
    def column_names(self) -> frozenset[str]:
        return frozenset(col.name for col in self.columns)

    def column(self, name: str) -> Column | None:
        for col in self.columns:
            if col.name == name:
                return col
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "columns": [col.to_dict() for col in self.columns]}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> TargetSchema:
        cols = [Column.from_dict(item) for item in list(raw.get("columns") or [])]
        return cls(name=str(raw.get("name") or ""), columns=cols)


@dataclass
class Operation:
    kind: OperationKind
    selector: dict[str, Any] = field(default_factory=dict)
    changes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": str(self.kind),
            "selector": dict(self.selector),
            "changes": dict(self.changes),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Operation:
        kind_raw = str(raw.get("kind") or "").strip().lower()
        try:
            kind = OperationKind(kind_raw)
        except ValueError:
            raise WritebackError("operation_kind_invalid", 422) from None
        selector = raw.get("selector") or {}
        changes = raw.get("changes") or {}
        if not isinstance(selector, dict) or not isinstance(changes, dict):
            raise WritebackError("operation_shape_invalid", 422)
        return cls(kind=kind, selector=dict(selector), changes=dict(changes))


@dataclass
class Provenance:
    provider: str
    model: str
    hop: str
    fallback_used: bool
    prompt_sha256: str
    response_sha256: str
    latency_ms: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any] | None) -> Provenance | None:
        if not raw:
            return None
        hop = str(raw.get("hop") or "")
        if hop not in HOPS:
            raise WritebackError("provenance_hop_invalid", 422)
        return cls(
            provider=str(raw.get("provider") or ""),
            model=str(raw.get("model") or ""),
            hop=hop,
            fallback_used=bool(raw.get("fallback_used")),
            prompt_sha256=str(raw.get("prompt_sha256") or ""),
            response_sha256=str(raw.get("response_sha256") or ""),
            latency_ms=float(raw.get("latency_ms") or 0.0),
        )


@dataclass
class RecordDiff:
    key: dict[str, Any]
    before: dict[str, Any] | None
    after: dict[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return {"key": dict(self.key), "before": self.before, "after": self.after}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> RecordDiff:
        return cls(
            key=dict(raw.get("key") or {}),
            before=_opt_dict(raw.get("before")),
            after=_opt_dict(raw.get("after")),
        )


def _opt_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise WritebackError("diff_shape_invalid", 422)
    return dict(value)


@dataclass
class DiffPreview:
    action_id: str
    affected_count: int
    sample_diffs: list[RecordDiff]
    diffs: list[RecordDiff]
    affected_fields: list[str]
    diff_sha256: str

    def to_dict(self, *, samples_only: bool = False) -> dict[str, Any]:
        body: dict[str, Any] = {
            "action_id": self.action_id,
            "affected_count": self.affected_count,
            "sample_diffs": [item.to_dict() for item in self.sample_diffs],
            "affected_fields": list(self.affected_fields),
            "diff_sha256": self.diff_sha256,
        }
        if not samples_only:
            body["diffs"] = [item.to_dict() for item in self.diffs]
        return body

    def public_dict(self) -> dict[str, Any]:
        return self.to_dict(samples_only=True)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> DiffPreview:
        diffs = [RecordDiff.from_dict(item) for item in list(raw.get("diffs") or [])]
        samples = [RecordDiff.from_dict(item) for item in list(raw.get("sample_diffs") or [])]
        if not diffs:
            diffs = list(samples)
        return cls(
            action_id=str(raw.get("action_id") or ""),
            affected_count=int(raw.get("affected_count") or 0),
            sample_diffs=samples,
            diffs=diffs,
            affected_fields=[str(name) for name in list(raw.get("affected_fields") or [])],
            diff_sha256=str(raw.get("diff_sha256") or ""),
        )


@dataclass
class Snapshot:
    snapshot_id: str
    action_id: str
    before: list[dict[str, Any]]
    inserted_keys: list[dict[str, Any]]
    versions: dict[str, str]
    snapshot_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "action_id": self.action_id,
            "before": [dict(row) for row in self.before],
            "inserted_keys": [dict(key) for key in self.inserted_keys],
            "versions": dict(self.versions),
            "snapshot_sha256": self.snapshot_sha256,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Snapshot:
        return cls(
            snapshot_id=str(raw.get("snapshot_id") or ""),
            action_id=str(raw.get("action_id") or ""),
            before=[dict(row) for row in list(raw.get("before") or [])],
            inserted_keys=[dict(key) for key in list(raw.get("inserted_keys") or [])],
            versions={str(k): str(v) for k, v in dict(raw.get("versions") or {}).items()},
            snapshot_sha256=str(raw.get("snapshot_sha256") or ""),
        )


@dataclass
class Confirmation:
    action_id: str
    token_sha256: str
    diff_sha256: str
    policy_sha256: str
    expires_at: str
    used: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Confirmation:
        return cls(
            action_id=str(raw.get("action_id") or ""),
            token_sha256=str(raw.get("token_sha256") or ""),
            diff_sha256=str(raw.get("diff_sha256") or ""),
            policy_sha256=str(raw.get("policy_sha256") or ""),
            expires_at=str(raw.get("expires_at") or ""),
            used=bool(raw.get("used")),
        )


@dataclass
class LedgerEntry:
    seq: int
    ts: str
    actor: str
    action_id: str
    event: str
    payload_sha256: str
    prev_hash: str
    entry_hash: str = ""

    def body_for_hash(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "actor": self.actor,
            "event": self.event,
            "payload_sha256": self.payload_sha256,
            "prev_hash": self.prev_hash,
            "seq": self.seq,
            "ts": self.ts,
        }

    def to_dict(self) -> dict[str, Any]:
        body = self.body_for_hash()
        body["entry_hash"] = self.entry_hash
        return body

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> LedgerEntry:
        return cls(
            seq=int(raw.get("seq") or 0),
            ts=str(raw.get("ts") or ""),
            actor=str(raw.get("actor") or ""),
            action_id=str(raw.get("action_id") or ""),
            event=str(raw.get("event") or ""),
            payload_sha256=str(raw.get("payload_sha256") or ""),
            prev_hash=str(raw.get("prev_hash") or ""),
            entry_hash=str(raw.get("entry_hash") or ""),
        )


@dataclass
class ActionSpec:
    action_id: str
    target: str
    operations: list[Operation]
    reason: str
    requested_by: str
    state: ActionState = ActionState.DRAFT
    provenance: Provenance | None = None
    created_at: str = ""
    updated_at: str = ""
    preview: DiffPreview | None = None
    sandbox: dict[str, Any] | None = None
    policy: dict[str, Any] | None = None
    snapshot_id: str = ""
    snapshot_sha256: str = ""
    applied_after_hash: str = ""
    last_event: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "applied_after_hash": self.applied_after_hash,
            "created_at": self.created_at,
            "last_event": self.last_event,
            "operations": [op.to_dict() for op in self.operations],
            "policy": self.policy,
            "preview": None if self.preview is None else self.preview.to_dict(),
            "provenance": None if self.provenance is None else self.provenance.to_dict(),
            "reason": self.reason,
            "requested_by": self.requested_by,
            "sandbox": self.sandbox,
            "snapshot_id": self.snapshot_id,
            "snapshot_sha256": self.snapshot_sha256,
            "state": str(self.state),
            "target": self.target,
            "updated_at": self.updated_at,
        }

    def public_dict(self) -> dict[str, Any]:
        body = self.to_dict()
        if self.preview is not None:
            body["preview"] = self.preview.public_dict()
        return body

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ActionSpec:
        state_raw = str(raw.get("state") or ActionState.DRAFT)
        try:
            state = ActionState(state_raw)
        except ValueError:
            raise WritebackError("action_state_invalid", 422) from None
        preview_raw = raw.get("preview")
        return cls(
            action_id=str(raw.get("action_id") or ""),
            target=str(raw.get("target") or ""),
            operations=[Operation.from_dict(item) for item in list(raw.get("operations") or [])],
            reason=str(raw.get("reason") or ""),
            requested_by=str(raw.get("requested_by") or ""),
            state=state,
            provenance=Provenance.from_dict(raw.get("provenance")),
            created_at=str(raw.get("created_at") or ""),
            updated_at=str(raw.get("updated_at") or ""),
            preview=None if not preview_raw else DiffPreview.from_dict(preview_raw),
            sandbox=raw.get("sandbox") if isinstance(raw.get("sandbox"), dict) else None,
            policy=raw.get("policy") if isinstance(raw.get("policy"), dict) else None,
            snapshot_id=str(raw.get("snapshot_id") or ""),
            snapshot_sha256=str(raw.get("snapshot_sha256") or ""),
            applied_after_hash=str(raw.get("applied_after_hash") or ""),
            last_event=str(raw.get("last_event") or ""),
        )
