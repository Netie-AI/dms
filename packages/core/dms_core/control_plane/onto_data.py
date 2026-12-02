"""Revocable ontology items (ONTO-DATA-01, ONTO-PG-01).

Rows match alembic ``0007_ontology_data`` (revision 0003 is already
``document_chunks``) plus ``approval_ref`` from ``0008_ontology_approval_ref``.
``Ontology.from_store`` reads ``ontology_data_store().approved_items``.

Swap: in-memory, or Postgres over ``dms.ontology_versions`` and
``dms.ontology_items``. Not a new port. ``DMS_ONTO_PG`` defaults off. On, and
only when ``DATABASE_URL`` is set, the factory returns
``PostgresOntologyDataStore``. Otherwise the in-memory store.

``DMS_ONTO_SPACE_SCOPE`` defaults off. On, ``approved_items(space_id)``
returns rows whose version ``space_id`` is the asking Space, plus a
version with ``space_id`` null only when a steward set provenance
``tenant_wide`` true. A missing ``space_id`` is not that mark.

ponytail: ``deny_steward`` is process-local on either store. Upgrade path: a
membership read.
"""

from __future__ import annotations

import json
import math
import os
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg

from dms_core.control_plane.session import set_tenant_context

KINDS = ("object", "link", "measure", "grain", "pii")
STATUSES = ("proposed", "approved", "revoked")
SCOPE_FLAG = "DMS_ONTO_SPACE_SCOPE"
#: FEAT-SEMANTIC-IMPORT-01. A file import uses ``import:<format>`` and the
#: existing kinds. It does not add a kind.
IMPORT_FORMATS = ("snowflake", "osi", "genie", "dbt", "wren")

_LOCK = threading.Lock()
#: Same default as ``Settings.dms_tenant_id``. Used only when the flag is on.
_DEFAULT_TENANT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
#: Same knob as ``cortex_client.compute.insights_timeout_s``. Core cannot import
#: that module. Unset is 8s. Above 60 clamps to 60. Not a fixed 3s connect.
_INSIGHTS_TIMEOUT_ENV = "DMS_INSIGHTS_TIMEOUT_S"
_INSIGHTS_TIMEOUT_DEFAULT_S = 8.0
_INSIGHTS_TIMEOUT_CEILING_S = 60.0

_ITEM_COLUMNS = (
    "id::text, tenant_id::text, version_id::text, kind, payload, status, "
    "source, provenance, created_by::text, approved_by, approval_ref, ts"
)


def store_connect_timeout_s(env: Mapping[str, str] | None = None) -> int:
    """Seconds for a Postgres connect. ``DMS_INSIGHTS_TIMEOUT_S``, whole seconds.

    A down or slow database raises. The ontology page names that
    ``store_unreadable`` instead of an empty ontology.
    """
    src = os.environ if env is None else env
    raw = str(src.get(_INSIGHTS_TIMEOUT_ENV) or "").strip()
    if not raw:
        seconds = _INSIGHTS_TIMEOUT_DEFAULT_S
    else:
        try:
            val = float(raw)
        except ValueError:
            val = math.nan
        if not math.isfinite(val) or val <= 0:
            seconds = _INSIGHTS_TIMEOUT_DEFAULT_S
        elif val > _INSIGHTS_TIMEOUT_CEILING_S:
            seconds = _INSIGHTS_TIMEOUT_CEILING_S
        else:
            seconds = val
    return max(1, math.ceil(seconds))


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _canon(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, default=str)


def _ident_name(value: Any) -> str | None:
    """One identifier, or None. A mechanical link name is used when this is None."""
    if not isinstance(value, str) or not value:
        return None
    first = value[0]
    if not first.isascii() or not (first.isalpha() or first == "_"):
        return None
    if all(ch.isascii() and (ch.isalnum() or ch == "_") for ch in value):
        return value
    return None


def item_identity(kind: str, payload: Mapping[str, Any]) -> str:
    name = payload.get("name")
    if isinstance(name, str) and name:
        return f"{kind}:{name}"
    return f"{kind}:{_canon(payload)}"


def _link_payload(
    row: Mapping[str, Any], *, origin: str, by_table: Mapping[str, str]
) -> dict[str, Any]:
    if "left_table" in row:
        src_t = str(row.get("left_table") or "")
        src_c = str(row.get("left_column") or "")
        dst_t = str(row.get("right_table") or "")
        dst_c = str(row.get("right_column") or "")
    else:
        src_t = str(row.get("source_table") or "")
        src_c = str(row.get("source_column") or "")
        dst_t = str(row.get("target_table") or "")
        dst_c = str(row.get("target_column") or "")
    explicit = _ident_name(row.get("name"))
    payload = {
        "name": explicit or f"{origin}:{src_t}.{src_c}->{dst_t}.{dst_c}",
        "from_object": by_table.get(src_t, src_t),
        "from_columns": [src_c] if src_c else [],
        "to_object": by_table.get(dst_t, dst_t),
        "to_columns": [dst_c] if dst_c else [],
        "one_to_one": bool(row.get("one_to_one")),
    }
    if row.get("status") == "unverified":
        payload["status"] = "unverified"
    space = row.get("space_id")
    if isinstance(space, str) and space:
        payload["space_id"] = space
    for key in ("coverage", "fanout"):
        val = row.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            continue
        payload[key] = val
    return payload


def items_from_proposal(body: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Map a ``compile_source`` JSON body onto item kinds. No invented measures."""
    terms = [dict(row) for row in body.get("terms") or [] if isinstance(row, dict)]
    by_table: dict[str, str] = {}
    for term in terms:
        table = str(term.get("table") or "")
        name = str(term.get("name") or table)
        if table and name:
            by_table[table] = name
    attrs_by_table: dict[str, list[dict[str, Any]]] = {}
    for attr in body.get("attributes") or []:
        if isinstance(attr, dict):
            attrs_by_table.setdefault(str(attr.get("table") or ""), []).append(dict(attr))
    rows: list[tuple[str, dict[str, Any]]] = []
    for term in terms:
        table = str(term.get("table") or "")
        nested = [dict(a) for a in (term.get("attributes") or []) if isinstance(a, dict)]
        seen = {(a.get("source_column"), a.get("display_name")) for a in nested}
        attributes = list(nested)
        for attr in attrs_by_table.get(table, []):
            mark = (attr.get("source_column"), attr.get("display_name"))
            if mark not in seen:
                attributes.append(attr)
                seen.add(mark)
        raw_key = term.get("key")
        key_cols = [str(c) for c in raw_key if str(c).strip()] if isinstance(raw_key, list) else []
        if not key_cols:
            continue
        rows.append(
            (
                "object",
                {
                    "name": str(term.get("name") or table),
                    "relation": table,
                    "key": key_cols,
                    "description": str(term.get("description") or ""),
                    "attributes": attributes,
                },
            )
        )
    for origin, field in (("inferred_fk", "inferred_fks"), ("declared_fk", "declared_fks")):
        for fk in body.get(field) or []:
            if isinstance(fk, dict):
                rows.append(("link", _link_payload(fk, origin=origin, by_table=by_table)))
    for join in body.get("joins") or []:
        if isinstance(join, dict):
            rows.append(("link", _link_payload(join, origin="join", by_table=by_table)))
    for kind, field in (("measure", "measures"), ("grain", "grains"), ("pii", "pii")):
        raw = body.get(field) or []
        if isinstance(raw, list):
            for row in raw:
                if isinstance(row, dict):
                    rows.append((kind, dict(row)))
    extra = body.get("import_items")
    if isinstance(extra, list):
        for item in extra:
            if not isinstance(item, dict):
                continue
            item_kind = item.get("kind")
            payload = item.get("payload")
            if item_kind in KINDS and isinstance(payload, dict):
                rows.append((str(item_kind), dict(payload)))
    return rows


def import_source(fmt: str) -> str:
    """``import:<format>`` for a semantic-model file. Other sources stay put."""
    name = str(fmt or "").strip().lower()
    if name not in IMPORT_FORMATS:
        raise ValueError("import_format")
    return f"import:{name}"


@dataclass
class VersionRow:
    id: str
    tenant_id: str
    space_id: str | None
    source: str
    provenance: dict[str, Any]
    created_by: str
    ts: str


@dataclass
class ItemRow:
    id: str
    tenant_id: str
    version_id: str
    kind: str
    payload: dict[str, Any]
    status: str
    source: str
    provenance: dict[str, Any]
    created_by: str
    approved_by: str | None
    ts: str
    approval_ref: str | None = None


def _public_item(row: ItemRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "version_id": row.version_id,
        "kind": row.kind,
        "payload": dict(row.payload),
        "status": row.status,
        "source": row.source,
        "provenance": dict(row.provenance),
        "created_by": row.created_by,
        "approved_by": row.approved_by,
        "approval_ref": row.approval_ref,
        "ts": row.ts,
    }


def _confirm_count(rows: list[ItemRow], kind: str, payload: Mapping[str, Any]) -> int:
    ident = item_identity(kind, payload)
    count = 0
    for row in rows:
        if "confirmed_by" not in row.provenance:
            continue
        if item_identity(row.kind, row.payload) == ident:
            count += 1
    return count


def _confirm_provenance(
    provenance: Mapping[str, Any],
    *,
    actor: str,
    ref: str,
    now: str,
    version_n: int,
) -> dict[str, Any]:
    return {
        **dict(provenance),
        **_approval_provenance(ref, actor),
        "confirmed_by": actor,
        "confirmed_at": now,
        "confirm_version": version_n,
    }


def _diff_rows(
    versions: Mapping[str, VersionRow],
    items: Mapping[str, ItemRow],
    version_id: str | None,
) -> dict[str, Any]:
    proposed = [row for row in items.values() if row.status == "proposed"]
    if version_id is None and versions:
        version_id = max(versions.values(), key=lambda row: (row.ts, row.id)).id
    if version_id is not None:
        proposed = [row for row in proposed if row.version_id == version_id]
    approved = [row for row in items.values() if row.status == "approved"]
    approved_by_id = {item_identity(row.kind, row.payload): row for row in approved}
    proposed_ids: set[str] = set()
    proposed_only: list[dict[str, Any]] = []
    changed: list[dict[str, Any]] = []
    same: list[dict[str, Any]] = []
    for row in proposed:
        ident = item_identity(row.kind, row.payload)
        proposed_ids.add(ident)
        other = approved_by_id.get(ident)
        public = _public_item(row)
        if other is None:
            proposed_only.append(public)
        elif _canon(other.payload) != _canon(row.payload):
            changed.append(public)
        else:
            same.append(public)
    approved_only = [
        _public_item(row)
        for row in approved
        if item_identity(row.kind, row.payload) not in proposed_ids
    ]
    return {
        "version_id": version_id,
        "proposed_only": proposed_only,
        "approved_only": approved_only,
        "changed": changed,
        "same": same,
    }


def _uuid_text(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        return str(UUID(raw))
    except ValueError:
        return None


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value:
        parsed = json.loads(value)
        if isinstance(parsed, dict):
            return parsed
    return {}


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()
    return str(value)


def _approval_ref(approval_ref: str | None) -> str:
    """The caller's text when it is non-empty, otherwise one generated id."""
    text = (approval_ref or "").strip()
    return text or str(uuid4())


def _approval_provenance(ref: str, actor: str) -> dict[str, str]:
    return {"approval_ref": ref, "approved_by": actor}


def onto_space_scope_enabled() -> bool:
    """True only when ``DMS_ONTO_SPACE_SCOPE`` is the digit 1. Unset is off."""
    return os.environ.get(SCOPE_FLAG, "0").strip() == "1"


def _space_key(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    return _uuid_text(raw) or raw


def _tenant_wide_version(version: VersionRow | None) -> bool:
    """Null ``space_id`` counts only when a steward set ``tenant_wide`` true."""
    if version is None or _space_key(version.space_id) is not None:
        return False
    return version.provenance.get("tenant_wide") is True


def _in_ask_space(version: VersionRow | None, space_id: str | None) -> bool:
    if _tenant_wide_version(version):
        return True
    key = _space_key(space_id)
    if version is None or key is None:
        return False
    return _space_key(version.space_id) == key


def _kept_in_scope(kind: str, version: VersionRow | None, space_id: str | None) -> bool:
    """Space scoping for an approved item. A ``pii`` mark is never scoped away.

    A pii mark names a physical ``relation.column``: it describes the data, not
    one Space's view of it. Dropping Space B's mark when Space A asks would let
    A's answers show a column a steward marked personal. Keeping every mark in
    the tenant can only over-mask, which fails closed (F-TBD-56, dms#523).
    """
    return kind == "pii" or _in_ask_space(version, space_id)


def _scope_maps(
    versions: Mapping[str, VersionRow],
    items: Mapping[str, ItemRow],
    space_id: str | None,
) -> tuple[dict[str, VersionRow], dict[str, ItemRow]]:
    kept_versions = {vid: ver for vid, ver in versions.items() if _in_ask_space(ver, space_id)}
    kept_items = {iid: row for iid, row in items.items() if row.version_id in kept_versions}
    return kept_versions, kept_items


def _version_provenance(
    body: Mapping[str, Any], *, tenant_wide: bool, space_id: str | None
) -> dict[str, Any]:
    """Version provenance. ``tenant_wide`` is set only with no Space id."""
    prov = proposal_provenance(body, version=True)
    if tenant_wide and _space_key(space_id) is None:
        prov["tenant_wide"] = True
    return prov


_ASK_SPACE: ContextVar[str | None] = ContextVar("dms_onto_ask_space", default=None)


def bind_ask_space(space_id: str | None) -> Token[str | None]:
    """Remember the Space this ask is for. The caller resets the token."""
    return _ASK_SPACE.set(_space_key(space_id))


def reset_ask_space(token: Token[str | None]) -> None:
    _ASK_SPACE.reset(token)


def ask_space_id() -> str | None:
    return _ASK_SPACE.get()


def process_tenant() -> str:
    """The tenant this process stores. ``DMS_TENANT_ID`` or the default row."""
    return os.environ.get("DMS_TENANT_ID", "").strip() or _DEFAULT_TENANT


def _same_tenant(left: str | None, right: str | None) -> bool:
    one = _uuid_text(left)
    other = _uuid_text(right)
    return one is not None and one == other


@contextmanager
def use_ask_space(space_id: str | None) -> Iterator[None]:
    """Bind ``space_id`` while the flag is on. Flag off does not touch the ask.

    None leaves a Space an outer ask already bound. The ask entry binds
    None itself so the next ask does not keep the previous Space.
    """
    if not onto_space_scope_enabled() or space_id is None:
        yield
        return
    token = bind_ask_space(space_id)
    try:
        yield
    finally:
        reset_ask_space(token)


_PROVENANCE_SKIP = frozenset({"question", "text", "rows", "samples", "sql"})


def _json_safe(value: Any) -> bool:
    if value is None or isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, list):
        return all(_json_safe(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _json_safe(item) for key, item in value.items())
    return False


def proposal_source(body: Mapping[str, Any]) -> str:
    """``ao-vendor`` unless the body names another source. Existing compiles omit it."""
    raw = body.get("source")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "ao-vendor"


def proposal_provenance(body: Mapping[str, Any], *, version: bool) -> dict[str, Any]:
    """Vendor sha, plus any JSON-safe ``provenance`` object on the body.

    Question text, row values, and samples are not copied. A version row
    always records ``served`` false.
    """
    out: dict[str, Any] = {"vendor_sha": str(body.get("vendor_sha") or "")}
    extra = body.get("provenance")
    if isinstance(extra, dict):
        for key, value in extra.items():
            if not isinstance(key, str) or key in _PROVENANCE_SKIP or key == "served":
                continue
            if _json_safe(value):
                out[key] = value
    if version:
        out["served"] = False
    return out


def ensure_tenant_row(conn: psycopg.Connection, tenant_id: str) -> str:
    """Insert ``dms.tenants`` when this uuid is missing. Return the uuid.

    The slug is the uuid with a prefix, so two tenants cannot share it.
    This writes the tenant row only. No user, space, or ontology payload.
    """
    tenant = str(UUID(str(tenant_id)))
    conn.execute(
        """
        INSERT INTO dms.tenants (id, slug, name)
        VALUES (%s, %s, %s)
        ON CONFLICT (id) DO NOTHING
        """,
        (tenant, "t-" + tenant, tenant),
    )
    return tenant


class OntologyDataStore:
    def __init__(self) -> None:
        self._versions: dict[str, VersionRow] = {}
        self._items: dict[str, ItemRow] = {}
        self._denied: set[str] = set()

    def deny_steward(self, actor_id: str) -> None:
        self._denied.add(actor_id)

    def holds_steward_grant(self, *, role: str, actor_id: str) -> bool:
        """Deployment steward is granted until ``deny_steward`` removes them."""
        if (role or "").strip().lower() != "steward":
            return False
        if not (actor_id or "").strip():
            return False
        return actor_id not in self._denied

    def store_proposal(
        self,
        body: Mapping[str, Any],
        *,
        created_by: str,
        space_id: str | None = None,
        tenant_id: str = "",
        tenant_wide: bool = False,
    ) -> dict[str, Any]:
        if body.get("served"):
            raise ValueError("an ontology proposal is never served")
        status = str(body.get("status") or "")
        if status not in {"proposed", "partial"}:
            return _attach_gaps(
                {
                    "status": status or "off",
                    "served": False,
                    "version_id": None,
                    "items": [],
                },
                body,
            )
        version = VersionRow(
            id=str(uuid4()),
            tenant_id=tenant_id,
            space_id=space_id,
            source=proposal_source(body),
            provenance=_version_provenance(body, tenant_wide=tenant_wide, space_id=space_id),
            created_by=created_by,
            ts=_now(),
        )
        self._versions[version.id] = version
        stored: list[dict[str, Any]] = []
        for kind, payload in items_from_proposal(body):
            if kind not in KINDS:
                continue
            row = ItemRow(
                id=str(uuid4()),
                tenant_id=tenant_id,
                version_id=version.id,
                kind=kind,
                payload=dict(payload),
                status="proposed",
                source=proposal_source(body),
                provenance=proposal_provenance(body, version=False),
                created_by=created_by,
                approved_by=None,
                ts=_now(),
            )
            self._items[row.id] = row
            stored.append(_public_item(row))
        return _attach_gaps(
            {
                "status": status,
                "served": False,
                "version_id": version.id,
                "items": stored,
            },
            body,
        )

    def get_item(self, item_id: str) -> ItemRow | None:
        return self._items.get(item_id)

    def item_for_caller(
        self, item_id: str, *, tenant_id: str, space_id: str
    ) -> ItemRow | None:
        """The item only when this tenant and this Space own it. Else None.

        A miss and a mismatch are the same result, so a caller cannot tell
        another Space's id from an unknown one.
        """
        row = self._items.get(item_id)
        if row is None or not _same_tenant(row.tenant_id, tenant_id):
            return None
        if not _in_ask_space(self._versions.get(row.version_id), space_id):
            return None
        return row

    def _rows_for_caller(
        self, status: str, space_id: str | None, tenant_id: str
    ) -> list[ItemRow]:
        """This Space only. ``DMS_ONTO_SPACE_SCOPE`` does not widen it."""
        rows = [
            row
            for row in self._items.values()
            if row.status == status
            and _same_tenant(row.tenant_id, tenant_id)
            and _in_ask_space(self._versions.get(row.version_id), space_id)
        ]
        rows.sort(key=lambda row: (row.ts, row.id))
        return rows

    def approved_for_space(
        self, space_id: str | None, *, tenant_id: str
    ) -> list[dict[str, Any]]:
        return [_public_item(row) for row in self._rows_for_caller("approved", space_id, tenant_id)]

    def proposed_for_space(
        self, space_id: str | None, *, tenant_id: str
    ) -> list[dict[str, Any]]:
        return [_public_item(row) for row in self._rows_for_caller("proposed", space_id, tenant_id)]

    def approve(self, item_id: str, *, actor: str) -> ItemRow | None:
        row = self._items.get(item_id)
        if row is None:
            return None
        row.status = "approved"
        row.approved_by = actor
        row.approval_ref = str(uuid4())
        row.ts = _now()
        return row

    def approve_version(
        self, version_id: str, actor: str, approval_ref: str | None = None
    ) -> int:
        """Approve every proposed item of one version. One in-memory pass.

        Unknown version raises ``KeyError``. A version with no proposed items
        returns 0. Every item written here shares one ``approval_ref``.
        A non-empty ``approval_ref`` is stored as given. Provenance records
        the same text and the actor.
        """
        if version_id not in self._versions:
            raise KeyError(version_id)
        ref = _approval_ref(approval_ref)
        now = _now()
        stamp = _approval_provenance(ref, actor)
        count = 0
        for row in self._items.values():
            if row.version_id == version_id and row.status == "proposed":
                row.status = "approved"
                row.approved_by = actor
                row.approval_ref = ref
                row.provenance = {**row.provenance, **stamp}
                row.ts = now
                count += 1
        return count

    def revoke(self, item_id: str, *, actor: str) -> ItemRow | None:
        row = self._items.get(item_id)
        if row is None:
            return None
        row.status = "revoked"
        row.provenance = {**row.provenance, "revoked_by": actor}
        row.ts = _now()
        return row

    def edit_item(
        self,
        item_id: str,
        *,
        actor: str,
        changes: Mapping[str, Any],
        tenant_id: str | None = None,
        space_id: str | None = None,
    ) -> ItemRow | None:
        """Write a new proposed version. A proposed source row is revoked.

        An approved source row stays approved until the new row is confirmed.
        When ``tenant_id`` or ``space_id`` is set, a mismatch writes nothing.
        """
        if tenant_id is not None or space_id is not None:
            if (
                self.item_for_caller(item_id, tenant_id=tenant_id or "", space_id=space_id or "")
                is None
            ):
                return None
        row = self._items.get(item_id)
        if row is None or row.status == "revoked":
            return None
        version = self._versions.get(row.version_id)
        now = _now()
        new_version = VersionRow(
            id=str(uuid4()),
            tenant_id=row.tenant_id,
            space_id=None if version is None else version.space_id,
            source="customer_edit",
            provenance={"edited_from_version": row.version_id, "edited_by": actor},
            created_by=actor,
            ts=now,
        )
        payload = dict(row.payload)
        payload.update(dict(changes))
        new = ItemRow(
            id=str(uuid4()),
            tenant_id=row.tenant_id,
            version_id=new_version.id,
            kind=row.kind,
            payload=payload,
            status="proposed",
            source=row.source,
            provenance={"edited_from": row.id, "edited_by": actor, "edited_at": now},
            created_by=actor,
            approved_by=None,
            ts=now,
        )
        self._versions[new_version.id] = new_version
        self._items[new.id] = new
        if row.status == "proposed":
            row.status = "revoked"
            row.provenance = {**row.provenance, "superseded_by": new.id, "edited_by": actor}
            row.ts = now
        return new

    def confirm_item(
        self,
        item_id: str,
        *,
        actor: str,
        tenant_id: str | None = None,
        space_id: str | None = None,
    ) -> ItemRow | None:
        """Approve one proposed item and record who, when, and the version.

        Another approved item with the same identity is revoked, so the prompt
        sees one confirmed definition. When ``tenant_id`` or ``space_id`` is
        set, a mismatch writes nothing.
        """
        if tenant_id is not None or space_id is not None:
            if (
                self.item_for_caller(item_id, tenant_id=tenant_id or "", space_id=space_id or "")
                is None
            ):
                return None
        row = self._items.get(item_id)
        if row is None or row.status != "proposed":
            return None
        now = _now()
        ref = str(uuid4())
        version_n = _confirm_count(list(self._items.values()), row.kind, row.payload) + 1
        row.status = "approved"
        row.approved_by = actor
        row.approval_ref = ref
        row.ts = now
        row.provenance = _confirm_provenance(
            row.provenance, actor=actor, ref=ref, now=now, version_n=version_n
        )
        ident = item_identity(row.kind, row.payload)
        for other in self._items.values():
            if other.id == row.id or other.status != "approved":
                continue
            if item_identity(other.kind, other.payload) != ident:
                continue
            other.status = "revoked"
            other.provenance = {**other.provenance, "superseded_by": row.id, "revoked_by": actor}
            other.ts = now
        return row

    def approved_items(self, space_id: str | None = None) -> list[dict[str, Any]]:
        rows = [row for row in self._items.values() if row.status == "approved"]
        if onto_space_scope_enabled():
            rows = [
                row
                for row in rows
                if _kept_in_scope(row.kind, self._versions.get(row.version_id), space_id)
            ]
        rows.sort(key=lambda row: (row.ts, row.id))
        return [_public_item(row) for row in rows]

    def revoked_items(self, space_id: str | None = None) -> list[dict[str, Any]]:
        rows = [row for row in self._items.values() if row.status == "revoked"]
        if onto_space_scope_enabled():
            rows = [
                row
                for row in rows
                if _kept_in_scope(row.kind, self._versions.get(row.version_id), space_id)
            ]
        rows.sort(key=lambda row: (row.ts, row.id))
        return [_public_item(row) for row in rows]

    def diff(
        self, version_id: str | None = None, *, space_id: str | None = None
    ) -> dict[str, Any]:
        versions: Mapping[str, VersionRow] = self._versions
        items: Mapping[str, ItemRow] = self._items
        if onto_space_scope_enabled():
            versions, items = _scope_maps(versions, items, space_id)
        return _diff_rows(versions, items, version_id)


class PostgresOntologyDataStore:
    """``dms.ontology_versions`` and ``dms.ontology_items`` under RLS.

    Each method opens its own connection, sets ``dms.tenant_id`` for that
    transaction, and commits. A proposal stored on one connection is visible
    to ``approve_version`` and ``approved_items`` on later connections.
    """

    def __init__(self, conninfo: str, *, tenant_id: UUID | str) -> None:
        self._conninfo = conninfo
        self._tenant_id = str(UUID(str(tenant_id)))
        self._denied: set[str] = set()

    def deny_steward(self, actor_id: str) -> None:
        self._denied.add(actor_id)

    def holds_steward_grant(self, *, role: str, actor_id: str) -> bool:
        if (role or "").strip().lower() != "steward":
            return False
        if not (actor_id or "").strip():
            return False
        return actor_id not in self._denied

    def _connect(self) -> psycopg.Connection:
        return psycopg.connect(self._conninfo, connect_timeout=store_connect_timeout_s())

    def _tenant(self, tenant_id: str | None) -> str:
        return _uuid_text(tenant_id) or self._tenant_id

    def store_proposal(
        self,
        body: Mapping[str, Any],
        *,
        created_by: str,
        space_id: str | None = None,
        tenant_id: str = "",
        tenant_wide: bool = False,
    ) -> dict[str, Any]:
        if body.get("served"):
            raise ValueError("an ontology proposal is never served")
        status = str(body.get("status") or "")
        if status not in {"proposed", "partial"}:
            return _attach_gaps(
                {
                    "status": status or "off",
                    "served": False,
                    "version_id": None,
                    "items": [],
                },
                body,
            )
        tenant = self._tenant(tenant_id)
        created = _uuid_text(created_by)
        space = _uuid_text(space_id)
        now = datetime.now(UTC)
        ts = _iso(now)
        version = VersionRow(
            id=str(uuid4()),
            tenant_id=tenant,
            space_id=space,
            source=proposal_source(body),
            provenance=_version_provenance(body, tenant_wide=tenant_wide, space_id=space),
            created_by=created_by,
            ts=ts,
        )
        rows: list[ItemRow] = []
        for kind, payload in items_from_proposal(body):
            if kind not in KINDS:
                continue
            rows.append(
                ItemRow(
                    id=str(uuid4()),
                    tenant_id=tenant,
                    version_id=version.id,
                    kind=kind,
                    payload=dict(payload),
                    status="proposed",
                    source=proposal_source(body),
                    provenance=proposal_provenance(body, version=False),
                    created_by=created_by,
                    approved_by=None,
                    ts=ts,
                )
            )
        conn = self._connect()
        try:
            ensure_tenant_row(conn, tenant)
            set_tenant_context(conn, tenant, role="steward")
            conn.execute(
                """
                INSERT INTO dms.ontology_versions (
                  id, tenant_id, space_id, source, provenance, created_by, ts
                ) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)
                """,
                (
                    version.id,
                    tenant,
                    space,
                    version.source,
                    json.dumps(version.provenance),
                    created,
                    now,
                ),
            )
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO dms.ontology_items (
                      id, tenant_id, version_id, kind, payload, status, source,
                      provenance, created_by, approved_by, approval_ref, ts
                    ) VALUES (
                      %s, %s, %s, %s, %s::jsonb, 'proposed', %s,
                      %s::jsonb, %s, NULL, NULL, %s
                    )
                    """,
                    (
                        row.id,
                        tenant,
                        row.version_id,
                        row.kind,
                        json.dumps(row.payload),
                        row.source,
                        json.dumps(row.provenance),
                        created,
                        now,
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return _attach_gaps(
            {
                "status": status,
                "served": False,
                "version_id": version.id,
                "items": [_public_item(row) for row in rows],
            },
            body,
        )

    def get_item(self, item_id: str) -> ItemRow | None:
        item = _uuid_text(item_id)
        if item is None:
            return None
        tenant = self._tenant(None)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            fetched = conn.execute(
                f"SELECT {_ITEM_COLUMNS} FROM dms.ontology_items WHERE id = %s",
                (item,),
            ).fetchone()
            conn.rollback()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if fetched is None:
            return None
        return _item_from_db(fetched)

    def _version_row(self, version_id: str) -> VersionRow | None:
        vid = _uuid_text(version_id)
        if vid is None:
            return None
        tenant = self._tenant(None)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            fetched = conn.execute(
                """
                SELECT id::text, tenant_id::text, space_id::text, source,
                       provenance, created_by::text, ts
                  FROM dms.ontology_versions
                 WHERE id = %s
                """,
                (vid,),
            ).fetchone()
            conn.rollback()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if fetched is None:
            return None
        return _version_from_db(fetched)

    def item_for_caller(
        self, item_id: str, *, tenant_id: str, space_id: str
    ) -> ItemRow | None:
        """The item only when this tenant and this Space own it. Else None."""
        row = self.get_item(item_id)
        if row is None or not _same_tenant(row.tenant_id, tenant_id):
            return None
        if not _in_ask_space(self._version_row(row.version_id), space_id):
            return None
        return row

    def _rows_in_space(self, status: str, space_id: str | None, tenant_id: str) -> list[ItemRow]:
        """This Space only. A pii mark in another Space is not included."""
        tenant = _uuid_text(tenant_id)
        if tenant is None:
            return []
        space = _uuid_text(space_id)
        wide = (
            "v.space_id IS NULL AND COALESCE(v.provenance, '{}'::jsonb) "
            "@> '{\"tenant_wide\": true}'::jsonb"
        )
        if space is None:
            where = wide
            params: tuple[Any, ...] = (status, tenant)
        else:
            where = f"v.space_id = %s::uuid OR ({wide})"
            params = (status, tenant, space)
        conn = self._connect()
        try:
            set_tenant_context(conn, self._tenant(tenant), role="steward")
            fetched = conn.execute(
                f"""
                SELECT i.id::text, i.tenant_id::text, i.version_id::text, i.kind,
                       i.payload, i.status, i.source, i.provenance,
                       i.created_by::text, i.approved_by, i.approval_ref, i.ts
                  FROM dms.ontology_items i
                  JOIN dms.ontology_versions v ON v.id = i.version_id
                 WHERE i.status = %s
                   AND i.tenant_id = %s::uuid
                   AND ({where})
                 ORDER BY i.ts, i.id
                """,
                params,
            ).fetchall()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return [_item_from_db(record) for record in fetched]

    def approved_for_space(
        self, space_id: str | None, *, tenant_id: str
    ) -> list[dict[str, Any]]:
        return [
            _public_item(row) for row in self._rows_in_space("approved", space_id, tenant_id)
        ]

    def proposed_for_space(
        self, space_id: str | None, *, tenant_id: str
    ) -> list[dict[str, Any]]:
        return [
            _public_item(row) for row in self._rows_in_space("proposed", space_id, tenant_id)
        ]

    def approve(self, item_id: str, *, actor: str) -> ItemRow | None:
        item = _uuid_text(item_id)
        if item is None:
            return None
        tenant = self._tenant(None)
        ref = str(uuid4())
        now = datetime.now(UTC)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            fetched = conn.execute(
                f"""
                UPDATE dms.ontology_items
                   SET status = 'approved',
                       approved_by = %s,
                       approval_ref = %s,
                       ts = %s
                 WHERE id = %s
                RETURNING {_ITEM_COLUMNS}
                """,
                (actor, ref, now, item),
            ).fetchone()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if fetched is None:
            return None
        return _item_from_db(fetched)

    def approve_version(
        self, version_id: str, actor: str, approval_ref: str | None = None
    ) -> int:
        """Approve every proposed item of one version in one transaction.

        Unknown version raises ``KeyError``. A version with no proposed items
        returns 0. The version row is locked, then every proposed item is
        updated with the same ``approved_by`` and ``approval_ref``.
        A non-empty ``approval_ref`` is stored as given. Provenance records
        the same text and the actor.
        """
        try:
            version = str(UUID(str(version_id)))
        except ValueError:
            raise KeyError(version_id) from None
        tenant = self._tenant(None)
        ref = _approval_ref(approval_ref)
        now = datetime.now(UTC)
        stamp = json.dumps(_approval_provenance(ref, actor))
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            found = conn.execute(
                """
                SELECT id FROM dms.ontology_versions
                 WHERE id = %s
                   FOR UPDATE
                """,
                (version,),
            ).fetchone()
            if found is None:
                raise KeyError(version_id)
            updated = conn.execute(
                """
                UPDATE dms.ontology_items
                   SET status = 'approved',
                       approved_by = %s,
                       approval_ref = %s,
                       provenance = COALESCE(provenance, '{}'::jsonb) || %s::jsonb,
                       ts = %s
                 WHERE version_id = %s
                   AND tenant_id = %s
                   AND status = 'proposed'
                """,
                (actor, ref, stamp, now, version, tenant),
            )
            count = int(updated.rowcount)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return count

    def revoke(self, item_id: str, *, actor: str) -> ItemRow | None:
        item = _uuid_text(item_id)
        if item is None:
            return None
        tenant = self._tenant(None)
        now = datetime.now(UTC)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            current = conn.execute(
                f"""
                SELECT {_ITEM_COLUMNS}
                  FROM dms.ontology_items
                 WHERE id = %s
                """,
                (item,),
            ).fetchone()
            if current is None:
                conn.rollback()
                return None
            row = _item_from_db(current)
            provenance = {**row.provenance, "revoked_by": actor}
            fetched = conn.execute(
                f"""
                UPDATE dms.ontology_items
                   SET status = 'revoked',
                       provenance = %s::jsonb,
                       ts = %s
                 WHERE id = %s
                RETURNING {_ITEM_COLUMNS}
                """,
                (json.dumps(provenance), now, row.id),
            ).fetchone()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if fetched is None:
            return None
        return _item_from_db(fetched)

    def edit_item(
        self,
        item_id: str,
        *,
        actor: str,
        changes: Mapping[str, Any],
        tenant_id: str | None = None,
        space_id: str | None = None,
    ) -> ItemRow | None:
        if tenant_id is not None or space_id is not None:
            if (
                self.item_for_caller(item_id, tenant_id=tenant_id or "", space_id=space_id or "")
                is None
            ):
                return None
        item = _uuid_text(item_id)
        if item is None:
            return None
        tenant = self._tenant(None)
        now_dt = datetime.now(UTC)
        now = _iso(now_dt)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            current = conn.execute(
                f"SELECT {_ITEM_COLUMNS} FROM dms.ontology_items WHERE id = %s",
                (item,),
            ).fetchone()
            if current is None:
                conn.rollback()
                return None
            row = _item_from_db(current)
            if row.status == "revoked":
                conn.rollback()
                return None
            version = conn.execute(
                """
                SELECT space_id::text FROM dms.ontology_versions WHERE id = %s
                """,
                (row.version_id,),
            ).fetchone()
            space = None if version is None else version[0]
            new_version = str(uuid4())
            new_id = str(uuid4())
            payload = dict(row.payload)
            payload.update(dict(changes))
            conn.execute(
                """
                INSERT INTO dms.ontology_versions (
                  id, tenant_id, space_id, source, provenance, created_by, ts
                ) VALUES (%s, %s, %s, 'customer_edit', %s::jsonb, %s, %s)
                """,
                (
                    new_version,
                    tenant,
                    space,
                    json.dumps({"edited_from_version": row.version_id, "edited_by": actor}),
                    _uuid_text(actor),
                    now_dt,
                ),
            )
            conn.execute(
                """
                INSERT INTO dms.ontology_items (
                  id, tenant_id, version_id, kind, payload, status, source,
                  provenance, created_by, approved_by, approval_ref, ts
                ) VALUES (
                  %s, %s, %s, %s, %s::jsonb, 'proposed', %s,
                  %s::jsonb, %s, NULL, NULL, %s
                )
                """,
                (
                    new_id,
                    tenant,
                    new_version,
                    row.kind,
                    json.dumps(payload),
                    row.source,
                    json.dumps({"edited_from": row.id, "edited_by": actor, "edited_at": now}),
                    _uuid_text(actor),
                    now_dt,
                ),
            )
            if row.status == "proposed":
                provenance = {**row.provenance, "superseded_by": new_id, "edited_by": actor}
                conn.execute(
                    """
                    UPDATE dms.ontology_items
                       SET status = 'revoked', provenance = %s::jsonb, ts = %s
                     WHERE id = %s
                    """,
                    (json.dumps(provenance), now_dt, row.id),
                )
            fetched = conn.execute(
                f"SELECT {_ITEM_COLUMNS} FROM dms.ontology_items WHERE id = %s",
                (new_id,),
            ).fetchone()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if fetched is None:
            return None
        return _item_from_db(fetched)

    def confirm_item(
        self,
        item_id: str,
        *,
        actor: str,
        tenant_id: str | None = None,
        space_id: str | None = None,
    ) -> ItemRow | None:
        if tenant_id is not None or space_id is not None:
            if (
                self.item_for_caller(item_id, tenant_id=tenant_id or "", space_id=space_id or "")
                is None
            ):
                return None
        item = _uuid_text(item_id)
        if item is None:
            return None
        tenant = self._tenant(None)
        now_dt = datetime.now(UTC)
        now = _iso(now_dt)
        ref = str(uuid4())
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            current = conn.execute(
                f"SELECT {_ITEM_COLUMNS} FROM dms.ontology_items WHERE id = %s FOR UPDATE",
                (item,),
            ).fetchone()
            if current is None:
                conn.rollback()
                return None
            row = _item_from_db(current)
            if row.status != "proposed":
                conn.rollback()
                return None
            others = [
                _item_from_db(record)
                for record in conn.execute(
                    f"""
                    SELECT {_ITEM_COLUMNS}
                      FROM dms.ontology_items
                     WHERE tenant_id = %s AND status = 'approved' AND kind = %s
                    """,
                    (tenant, row.kind),
                ).fetchall()
            ]
            version_n = _confirm_count(others, row.kind, row.payload) + 1
            provenance = _confirm_provenance(
                row.provenance, actor=actor, ref=ref, now=now, version_n=version_n
            )
            fetched = conn.execute(
                f"""
                UPDATE dms.ontology_items
                   SET status = 'approved',
                       approved_by = %s,
                       approval_ref = %s,
                       provenance = %s::jsonb,
                       ts = %s
                 WHERE id = %s
                RETURNING {_ITEM_COLUMNS}
                """,
                (actor, ref, json.dumps(provenance), now_dt, row.id),
            ).fetchone()
            ident = item_identity(row.kind, row.payload)
            for other in others:
                if item_identity(other.kind, other.payload) != ident:
                    continue
                other_prov = {**other.provenance, "superseded_by": row.id, "revoked_by": actor}
                conn.execute(
                    """
                    UPDATE dms.ontology_items
                       SET status = 'revoked', provenance = %s::jsonb, ts = %s
                     WHERE id = %s
                    """,
                    (json.dumps(other_prov), now_dt, other.id),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if fetched is None:
            return None
        return _item_from_db(fetched)

    def approved_items(self, space_id: str | None = None) -> list[dict[str, Any]]:
        if not onto_space_scope_enabled():
            return [_public_item(row) for row in self._items_by_status("approved")]
        return [_public_item(row) for row in self._scoped("approved", space_id)]

    def revoked_items(self, space_id: str | None = None) -> list[dict[str, Any]]:
        if not onto_space_scope_enabled():
            return [_public_item(row) for row in self._items_by_status("revoked")]
        return [_public_item(row) for row in self._scoped("revoked", space_id)]

    def diff(
        self, version_id: str | None = None, *, space_id: str | None = None
    ) -> dict[str, Any]:
        tenant = self._tenant(None)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            versions = {
                row.id: row
                for row in (
                    _version_from_db(record)
                    for record in conn.execute(
                        """
                        SELECT id::text, tenant_id::text, space_id::text, source,
                               provenance, created_by::text, ts
                          FROM dms.ontology_versions
                        """
                    ).fetchall()
                )
            }
            items = {
                row.id: row
                for row in (
                    _item_from_db(record)
                    for record in conn.execute(
                        f"SELECT {_ITEM_COLUMNS} FROM dms.ontology_items"
                    ).fetchall()
                )
            }
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        if onto_space_scope_enabled():
            versions, items = _scope_maps(versions, items, space_id)
        return _diff_rows(versions, items, version_id)

    def _scoped(self, status: str, space_id: str | None) -> list[ItemRow]:
        """Rows of ``status`` for one Space, plus steward-marked tenant-wide rows."""
        tenant = self._tenant(None)
        space = _uuid_text(space_id)
        wide = (
            "v.space_id IS NULL AND COALESCE(v.provenance, '{}'::jsonb) "
            "@> '{\"tenant_wide\": true}'::jsonb"
        )
        # A pii mark is kept from every Space in the tenant (``_kept_in_scope``).
        if space is None:
            where = f"(i.kind = 'pii' OR ({wide}))"
            params: tuple[Any, ...] = (status,)
        else:
            where = f"(i.kind = 'pii' OR v.space_id = %s::uuid OR ({wide}))"
            params = (status, space)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            fetched = conn.execute(
                f"""
                SELECT i.id::text, i.tenant_id::text, i.version_id::text, i.kind,
                       i.payload, i.status, i.source, i.provenance,
                       i.created_by::text, i.approved_by, i.approval_ref, i.ts
                  FROM dms.ontology_items i
                  JOIN dms.ontology_versions v ON v.id = i.version_id
                 WHERE i.status = %s
                   AND ({where})
                 ORDER BY i.ts, i.id
                """,
                params,
            ).fetchall()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return [_item_from_db(record) for record in fetched]

    def _items_by_status(self, status: str) -> list[ItemRow]:
        tenant = self._tenant(None)
        conn = self._connect()
        try:
            set_tenant_context(conn, tenant, role="steward")
            fetched = conn.execute(
                f"""
                SELECT {_ITEM_COLUMNS}
                  FROM dms.ontology_items
                 WHERE status = %s
                 ORDER BY ts, id
                """,
                (status,),
            ).fetchall()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return [_item_from_db(record) for record in fetched]


def _version_from_db(record: tuple[Any, ...]) -> VersionRow:
    return VersionRow(
        id=str(record[0]),
        tenant_id=str(record[1] or ""),
        space_id=None if record[2] is None else str(record[2]),
        source=str(record[3]),
        provenance=_as_dict(record[4]),
        created_by=str(record[5] or ""),
        ts=_iso(record[6]),
    )


def _item_from_db(record: tuple[Any, ...]) -> ItemRow:
    approved_by = record[9]
    approval_ref = record[10]
    return ItemRow(
        id=str(record[0]),
        tenant_id=str(record[1] or ""),
        version_id=str(record[2]),
        kind=str(record[3]),
        payload=_as_dict(record[4]),
        status=str(record[5]),
        source=str(record[6]),
        provenance=_as_dict(record[7]),
        created_by=str(record[8] or ""),
        approved_by=None if approved_by is None else str(approved_by),
        ts=_iso(record[11]),
        approval_ref=None if approval_ref is None else str(approval_ref),
    )


_MEMORY = OntologyDataStore()
_PG: PostgresOntologyDataStore | None = None
_PG_KEY: tuple[str, str] | None = None


def onto_pg_enabled() -> bool:
    """True only when ``DMS_ONTO_PG`` is the digit 1. Unset is off."""
    return os.environ.get("DMS_ONTO_PG", "0").strip() == "1"


def ontology_data_store() -> OntologyDataStore | PostgresOntologyDataStore:
    """In-memory store, or Postgres when the flag is on and a URL is bound.

    ``DMS_ONTO_PG`` defaults off. A set ``DATABASE_URL`` alone does not switch
    the store. With the flag on and no URL, the store stays in memory.
    """
    global _PG, _PG_KEY
    url = os.environ.get("DATABASE_URL", "").strip()
    if not onto_pg_enabled() or not url:
        return _MEMORY
    tenant = os.environ.get("DMS_TENANT_ID", "").strip() or _DEFAULT_TENANT
    key = (url, tenant)
    if _PG is None or _PG_KEY != key:
        _PG = PostgresOntologyDataStore(url, tenant_id=tenant)
        _PG_KEY = key
    return _PG


def _attach_gaps(result: dict[str, Any], body: Mapping[str, Any]) -> dict[str, Any]:
    """Copy a typed gap list onto the response. A proposal with no gaps is unchanged."""
    gaps = body.get("gaps")
    if not isinstance(gaps, list) or not gaps:
        return result
    result["gaps"] = [dict(item) for item in gaps if isinstance(item, dict)]
    return result


def reset_ontology_data_store() -> None:
    global _MEMORY, _PG, _PG_KEY
    with _LOCK:
        _MEMORY = OntologyDataStore()
        _PG = None
        _PG_KEY = None


def approved_items(space_id: str | None = None) -> list[dict[str, Any]]:
    store = ontology_data_store()
    if onto_space_scope_enabled():
        return store.approved_items(space_id)
    return store.approved_items()


def approved_for_space(space_id: str | None, *, tenant_id: str) -> list[dict[str, Any]]:
    """Approved items in one Space. ``DMS_ONTO_SPACE_SCOPE`` does not widen this."""
    return ontology_data_store().approved_for_space(space_id, tenant_id=tenant_id)


def proposed_for_space(space_id: str | None, *, tenant_id: str) -> list[dict[str, Any]]:
    """Proposed items in one Space. ``DMS_ONTO_SPACE_SCOPE`` does not widen this."""
    return ontology_data_store().proposed_for_space(space_id, tenant_id=tenant_id)


def revoked_items(space_id: str | None = None) -> list[dict[str, Any]]:
    """Revoked items. Under ``DMS_ONTO_SPACE_SCOPE`` only the asking Space's.

    ``space_id`` None reads the Space the ask bound (``bind_ask_space``). A
    revoke in Space A must not refuse, or be quoted in, Space B's answer
    (F-TBD-55, dms#523).
    """
    store = ontology_data_store()
    if onto_space_scope_enabled():
        return store.revoked_items(space_id if space_id is not None else ask_space_id())
    return store.revoked_items()


def store_proposal(
    body: Mapping[str, Any],
    *,
    created_by: str,
    space_id: str | None = None,
    tenant_id: str = "",
    tenant_wide: bool = False,
) -> dict[str, Any]:
    return ontology_data_store().store_proposal(
        body,
        created_by=created_by,
        space_id=space_id,
        tenant_id=tenant_id,
        tenant_wide=tenant_wide,
    )
