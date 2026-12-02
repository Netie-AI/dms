"""Tenant compliance region (NL61, Singapore pack).

``DMS_COMPLIANCE_REGION`` defaults off. Only the exact digit ``1`` turns it
on. Off, nothing here runs, and an answer dict is returned as the same object.

On, a tenant stores ``compliance_region``. The value ``SG`` is the only one
that tags PII columns, masks PII in answers, and defaults data residency to
Singapore. Every save logs consent and purpose. There is no industry branch.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

FLAG = "DMS_COMPLIANCE_REGION"
SG = "SG"
DEFAULT_RESIDENCY = "Singapore"

_LOCK = threading.Lock()


def enabled() -> bool:
    """True only when the flag is the digit ``1``. Unset is off."""
    return os.environ.get(FLAG, "") == "1"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _tenant(tenant_id: str) -> str:
    return (tenant_id or "").strip()


@dataclass
class RegionSetting:
    tenant_id: str
    region: str = ""
    residency: str = ""
    updated_by: str = ""
    updated_at: str = ""


@dataclass
class ConsentLog:
    log_id: str
    tenant_id: str
    actor: str
    purpose: str
    consent: bool
    region: str
    residency: str
    ts: str


@dataclass
class PiiTag:
    tenant_id: str
    table: str
    column: str
    kind: str
    tagged_by: str
    ts: str


@dataclass
class _Memory:
    settings: dict[str, RegionSetting] = field(default_factory=dict)
    logs: list[ConsentLog] = field(default_factory=list)
    tags: dict[tuple[str, str, str], PiiTag] = field(default_factory=dict)


_MEMORY = _Memory()


def reset_compliance() -> None:
    """Test hook. Drops the process memory. Does not touch Postgres."""
    global _MEMORY
    with _LOCK:
        _MEMORY = _Memory()


def _region_code(value: str) -> str:
    code = value.strip().upper()
    if not code:
        return ""
    if len(code) != 2 or not code.isascii() or not code.isalpha():
        raise ValueError("region_invalid")
    return code


def _purpose(value: str) -> str:
    text = " ".join(str(value or "").split())
    if not text or len(text) > 400:
        raise ValueError("purpose_required")
    return text


def _residency(region: str, value: str | None) -> str:
    if value is None or not str(value).strip():
        return DEFAULT_RESIDENCY if region == SG else ""
    text = " ".join(str(value).split())
    if not text or len(text) > 80:
        raise ValueError("residency_invalid")
    return text


def _ident(value: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 120 or not text.isascii():
        raise ValueError("name_invalid")
    first = text[0]
    if not (first.isalpha() or first == "_"):
        raise ValueError("name_invalid")
    if not all(ch.isalnum() or ch == "_" for ch in text):
        raise ValueError("name_invalid")
    return text


def get_setting(tenant_id: str) -> RegionSetting:
    key = _tenant(tenant_id)
    with _LOCK:
        found = _MEMORY.settings.get(key)
    if found is not None:
        return found
    loaded = _load_setting(key)
    if loaded is None:
        return RegionSetting(tenant_id=key)
    with _LOCK:
        return _MEMORY.settings.setdefault(key, loaded)


def save_setting(
    *,
    tenant_id: str,
    actor: str,
    region: str,
    purpose: str,
    consent: bool,
    residency: str | None = None,
) -> RegionSetting:
    """Store the region and append one consent log row."""
    if not isinstance(consent, bool):
        raise ValueError("consent_required")
    code = _region_code(region)
    purpose_text = _purpose(purpose)
    who = (actor or "").strip()
    if not who:
        raise ValueError("actor_required")
    residency_text = _residency(code, residency)
    now = _now()
    key = _tenant(tenant_id)
    setting = RegionSetting(
        tenant_id=key,
        region=code,
        residency=residency_text,
        updated_by=who,
        updated_at=now,
    )
    log = ConsentLog(
        log_id=str(uuid4()),
        tenant_id=key,
        actor=who,
        purpose=purpose_text,
        consent=consent,
        region=code,
        residency=residency_text,
        ts=now,
    )
    with _LOCK:
        _MEMORY.settings[key] = setting
        _MEMORY.logs.append(log)
    _persist(setting, log)
    return setting


def consent_log(tenant_id: str) -> list[dict[str, Any]]:
    key = _tenant(tenant_id)
    with _LOCK:
        rows = [row for row in _MEMORY.logs if row.tenant_id == key]
    return [
        {
            "log_id": row.log_id,
            "actor": row.actor,
            "purpose": row.purpose,
            "consent": row.consent,
            "region": row.region,
            "residency": row.residency,
            "ts": row.ts,
        }
        for row in rows
    ]


def tag_columns(
    *,
    tenant_id: str,
    actor: str,
    table: str,
    columns: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Tag columns the existing classifier marks as PII. SG only.

    A column it does not mark is left untagged. Samples are not stored.
    """
    if get_setting(tenant_id).region != SG:
        raise ValueError("compliance_region_required")
    who = (actor or "").strip()
    if not who:
        raise ValueError("actor_required")
    table_name = _ident(table)
    if not isinstance(columns, Sequence) or isinstance(columns, (str, bytes)):
        raise ValueError("columns_invalid")
    from dms_core.pii import classify_column

    now = _now()
    key = _tenant(tenant_id)
    tagged: list[PiiTag] = []
    for column in columns:
        if not isinstance(column, Mapping):
            raise ValueError("column_invalid")
        name = _ident(str(column.get("name") or ""))
        samples = column.get("samples") or []
        if not isinstance(samples, list) or len(samples) > 20:
            raise ValueError("samples_invalid")
        clean_samples: list[str] = []
        for sample in samples:
            if not isinstance(sample, str) or len(sample) > 200:
                raise ValueError("samples_invalid")
            clean_samples.append(sample)
        kind = classify_column(name, clean_samples, table=table_name)
        if kind is None:
            continue
        tagged.append(
            PiiTag(
                tenant_id=key,
                table=table_name,
                column=name,
                kind=str(kind),
                tagged_by=who,
                ts=now,
            )
        )
    with _LOCK:
        for row in tagged:
            _MEMORY.tags[(key, row.table, row.column)] = row
    _persist_tags(tagged)
    return [
        {
            "table": row.table,
            "column": row.column,
            "kind": row.kind,
            "tagged_by": row.tagged_by,
            "ts": row.ts,
        }
        for row in tagged
    ]


def pii_tags(tenant_id: str) -> list[dict[str, Any]]:
    key = _tenant(tenant_id)
    with _LOCK:
        rows = [row for row in _MEMORY.tags.values() if row.tenant_id == key]
    rows.sort(key=lambda row: (row.table, row.column))
    return [
        {"table": row.table, "column": row.column, "kind": row.kind, "tagged_by": row.tagged_by}
        for row in rows
    ]


def remember_tag(
    *,
    tenant_id: str,
    actor: str,
    table: str,
    column: str,
    kind: str,
) -> dict[str, Any]:
    """Store one column tag the answer mask will read.

    ``tag_columns`` calls this after the classifier. A test can store a tag
    whose cell text the scanner does not recognise.
    """
    who = (actor or "").strip()
    if not who:
        raise ValueError("actor_required")
    table_name = _ident(table)
    column_name = _ident(column)
    label = str(kind or "").strip()
    if not label or len(label) > 40 or not label.isascii() or not label.isalpha():
        raise ValueError("kind_invalid")
    row = PiiTag(
        tenant_id=_tenant(tenant_id),
        table=table_name,
        column=column_name,
        kind=label,
        tagged_by=who,
        ts=_now(),
    )
    with _LOCK:
        _MEMORY.tags[(row.tenant_id, row.table, row.column)] = row
    _persist_tags([row])
    return {
        "table": row.table,
        "column": row.column,
        "kind": row.kind,
        "tagged_by": row.tagged_by,
        "ts": row.ts,
    }


def _column_name(key: object) -> str:
    text = str(key or "")
    return text.rsplit(".", 1)[-1].casefold()


def _mask_tagged_rows(
    rows: object,
    tags: Mapping[str, str],
    masker: Any,
    pairs: list[tuple[str, str]],
) -> object:
    from dms_core.pii import is_mask_token

    if not isinstance(rows, list):
        return rows
    out: list[Any] = []
    for row in rows:
        if not isinstance(row, dict):
            out.append(row)
            continue
        masked: dict[Any, Any] = {}
        for key, value in row.items():
            kind = tags.get(_column_name(key))
            if kind is None or value is None or isinstance(value, bool) or is_mask_token(value):
                masked[key] = value
                continue
            token = masker.token(kind, value)
            raw = str(value)
            if raw and raw != token and len(raw) >= 4 and not raw.isdigit():
                pairs.append((raw, token))
            masked[key] = token
        out.append(masked)
    return out


def _mask_tagged_columns(envelope: Mapping[str, Any], tenant_id: str) -> dict[str, Any]:
    """Mask result cells whose column is tagged, even when the scanner misses them."""
    tags = {
        str(row["column"]).casefold(): str(row["kind"])
        for row in pii_tags(tenant_id)
        if row.get("column") and row.get("kind")
    }
    if not tags:
        return dict(envelope)
    from dms_core.pii import Masker

    masker = Masker()
    pairs: list[tuple[str, str]] = []
    env = dict(envelope)
    env["rows"] = _mask_tagged_rows(env.get("rows"), tags, masker, pairs)
    receipt = env.get("audit_receipt")
    if isinstance(receipt, dict):
        rec = dict(receipt)
        include = rec.get("include")
        if isinstance(include, dict):
            inc = dict(include)
            inc["rows"] = _mask_tagged_rows(include.get("rows"), tags, masker, pairs)
            rec["include"] = inc
        env["audit_receipt"] = rec
    if pairs:

        def apply(value: object) -> object:
            if not isinstance(value, str):
                return value
            out = value
            for raw, token in sorted(pairs, key=lambda item: len(item[0]), reverse=True):
                if raw in out:
                    out = out.replace(raw, token)
            return out

        env["text"] = apply(env.get("text"))
        if "sql_used" in env:
            env["sql_used"] = apply(env.get("sql_used"))
        values = env.get("values")
        if isinstance(values, list):
            env["values"] = [apply(item) for item in values]
    return env


def apply_answer_mask(envelope: Mapping[str, Any], *, tenant_id: str) -> Mapping[str, Any]:
    """Mask PII in an answer when the flag is on and the region is SG.

    The existing scanner runs first. Tagged columns are then masked in the
    result rows even when the cell text is not a scanner hit. Flag off, or
    any other region, returns the same object.
    """
    if not enabled():
        return envelope
    if get_setting(tenant_id).region != SG:
        return envelope
    from dms_core.pii import fail_closed_mask_envelope

    scanned = fail_closed_mask_envelope(envelope)
    if not isinstance(scanned, dict):
        return envelope
    return _mask_tagged_columns(scanned, tenant_id)


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "").strip()


def _connect():
    import psycopg

    return psycopg.connect(_database_url(), connect_timeout=3)


def _load_setting(tenant_id: str) -> RegionSetting | None:
    if not tenant_id or not _database_url():
        return None
    try:
        from dms_core.control_plane.session import set_tenant_context

        conn = _connect()
    except Exception:
        return None
    try:
        set_tenant_context(conn, tenant_id, role="steward")
        fetched = conn.execute(
            """
            SELECT compliance_region, data_residency, updated_by, updated_at
              FROM dms.tenant_compliance
             WHERE tenant_id = %s
            """,
            (tenant_id,),
        ).fetchone()
        conn.rollback()
    except Exception:
        return None
    finally:
        conn.close()
    if fetched is None:
        return None
    return RegionSetting(
        tenant_id=tenant_id,
        region=str(fetched[0] or ""),
        residency=str(fetched[1] or ""),
        updated_by=str(fetched[2] or ""),
        updated_at=str(fetched[3] or ""),
    )


def _persist(setting: RegionSetting, log: ConsentLog) -> None:
    """Best-effort write. A missing table or database leaves memory in place."""
    if not setting.tenant_id or not _database_url():
        return
    try:
        from dms_core.control_plane.onto_data import ensure_tenant_row
        from dms_core.control_plane.session import set_tenant_context

        conn = _connect()
    except Exception:
        return
    try:
        ensure_tenant_row(conn, setting.tenant_id)
        set_tenant_context(conn, setting.tenant_id, role="steward")
        conn.execute(
            """
            INSERT INTO dms.tenant_compliance (
              tenant_id, compliance_region, data_residency, updated_at, updated_by
            ) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (tenant_id) DO UPDATE
              SET compliance_region = EXCLUDED.compliance_region,
                  data_residency = EXCLUDED.data_residency,
                  updated_at = EXCLUDED.updated_at,
                  updated_by = EXCLUDED.updated_by
            """,
            (
                setting.tenant_id,
                setting.region,
                setting.residency,
                setting.updated_at,
                setting.updated_by,
            ),
        )
        conn.execute(
            """
            INSERT INTO dms.compliance_consent_log (
              id, tenant_id, actor, purpose, consent, region, residency, ts
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                log.log_id,
                log.tenant_id,
                log.actor,
                log.purpose,
                log.consent,
                log.region,
                log.residency,
                log.ts,
            ),
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            return
    finally:
        conn.close()


def _persist_tags(rows: Sequence[PiiTag]) -> None:
    if not rows or not _database_url():
        return
    try:
        from dms_core.control_plane.session import set_tenant_context

        conn = _connect()
    except Exception:
        return
    try:
        set_tenant_context(conn, rows[0].tenant_id, role="steward")
        for row in rows:
            conn.execute(
                """
                INSERT INTO dms.compliance_pii_tag (
                  tenant_id, table_name, column_name, kind, tagged_by, ts
                ) VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, table_name, column_name) DO UPDATE
                  SET kind = EXCLUDED.kind,
                      tagged_by = EXCLUDED.tagged_by,
                      ts = EXCLUDED.ts
                """,
                (row.tenant_id, row.table, row.column, row.kind, row.tagged_by, row.ts),
            )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            return
    finally:
        conn.close()
