"""Flag-off hooks return without reading a store or calling OpenVault.

On, they enforce the manager assignment and the upload policy. A finding
records the type and a hash, never the secret or the personal value.
"""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from dms_api.settings import Settings

_TEXT_SUFFIXES = (
    ".csv",
    ".txt",
    ".md",
    ".json",
    ".sql",
    ".tsv",
    ".log",
    ".xml",
    ".yaml",
    ".yml",
    ".env",
)

#: A file whose text the scanner could not read. The upload rule applies to it
#: as to a found secret, so block refuses it and warn records it.
_UNREADABLE = "secret:unscanned_format"
_TAIL = "secret:unscanned_tail"
#: Decompressed bytes read from one zip-based file (xlsx, docx, pptx).
_ZIP_BUDGET = 64 * 1024 * 1024
#: Elements that end a paragraph, a shared string, a cell, or a row in OOXML and
#: ODF. Runs inside one of them are joined with no gap, so a split token stays whole.
_XML_BREAKS = frozenset({"p", "si", "c", "row", "tc", "tr", "br", "cr", "tab", "is"})


def _local(tag: object) -> str:
    return str(tag).rsplit("}", 1)[-1]


def _xml_text(raw: bytes) -> str:
    import xml.etree.ElementTree as ET  # noqa: N817 - stdlib alias

    root = ET.fromstring(raw)  # noqa: S314 - expat refuses entity expansion bombs
    out: list[str] = []
    stack: list[tuple[Any, bool]] = [(root, False)]
    while stack:
        elem, closing = stack.pop()
        if closing:
            if _local(elem.tag) in _XML_BREAKS:
                out.append("\n")
            if elem.tail:
                out.append(elem.tail)
            continue
        if elem.text:
            out.append(elem.text)
        stack.append((elem, True))
        stack.extend((child, False) for child in reversed(list(elem)))
    return "".join(out)


def _zip_text_source(source: Any) -> str | None:
    """Text of every XML or text part of an xlsx, docx, pptx, or other zip."""
    import zipfile

    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, ValueError):
        return None
    budget = _ZIP_BUDGET
    parts: list[str] = []
    try:
        with archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                if info.file_size > budget:
                    return None
                with archive.open(info) as handle:
                    raw = handle.read(budget + 1)
                if len(raw) > budget:
                    return None
                budget -= len(raw)
                name = info.filename.lower()
                if name.endswith((".xml", ".rels", ".vml")):
                    try:
                        parts.append(_xml_text(raw))
                        continue
                    except Exception:  # noqa: BLE001 - a broken part is read as text below
                        pass
                try:
                    parts.append(raw.decode("utf-8"))
                except UnicodeDecodeError:
                    # ponytail: an embedded image or OLE object is not read.
                    continue
    except Exception:  # noqa: BLE001 - encrypted, truncated, or a bad member
        return None
    return "\n".join(parts)


def _zip_text(data: bytes) -> str | None:
    import io

    return _zip_text_source(io.BytesIO(data))


def _pdf_text(data: bytes) -> str | None:
    import io

    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            return None
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:  # noqa: BLE001 - unreadable is reported, not raised
        return None


def _scannable_text(filename: str, data: bytes) -> tuple[str | None, bool]:
    """The text the scanner reads and whether the bytes are binary.

    Raw bytes of a compressed file never match a secret shape, so xlsx, docx,
    and pptx are read part by part and a pdf page by page. ``None`` means the
    scanner could not read the file. Binary means redact cannot rewrite it.
    """
    lower = filename.lower()
    if data[:4] == b"PK\x03\x04":
        return _zip_text(data), True
    if data[:5] == b"%PDF-" or lower.endswith(".pdf"):
        return _pdf_text(data), True
    try:
        return data.decode("utf-8"), not lower.endswith(_TEXT_SUFFIXES)
    except UnicodeDecodeError:
        if lower.endswith(_TEXT_SUFFIXES):
            # A cp1252 csv: every secret shape is ASCII and survives the decode.
            return data.decode("utf-8", errors="replace"), True
        return None, True


def _enabled() -> bool:
    from dms_core.governance import enabled

    return enabled()


def bind_store(settings: Settings) -> None:
    if not _enabled():
        return
    from dms_core.governance.store import get_store

    get_store().bind(settings.database_url, settings.dms_tenant_id)


def tenant_of(settings: Settings) -> str:
    """The company every gov read and write is keyed on.

    With ``DMS_SSO`` on and a principal bound, that is the principal's tenant.
    Flag off, or no principal, it is the deployment tenant, as before.
    """
    from dms_api.auth_sso import bound_tenant_id

    return bound_tenant_id(settings.dms_tenant_id)


def current_subject(settings: Settings) -> Any:
    from dms_api.auth_sso import current_principal
    from dms_api.auth_sso import enabled as sso_on

    tenant = tenant_of(settings)
    if sso_on():
        principal = current_principal()
        if principal is not None and principal.kind == "user":
            role = "viewer" if principal.guest_demo else principal.role
            return _subject(
                principal.user_id, principal.email, role, "user", principal.tenant_id
            )
    role = (settings.dms_actor_role or "steward").strip().lower()
    return _subject(settings.dms_actor_user_id, "", role, "deployment", tenant)


def _subject(user_id: str, email: str, role: str, kind: str, tenant_id: str) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        user_id=user_id, email=email, sso_role=role, kind=kind, tenant_id=tenant_id
    )


def _raise(decision: Any) -> None:
    if decision.allowed:
        return
    raise HTTPException(
        status_code=decision.status,
        detail={"code": decision.code, "message": decision.message},
    )


def guard_feature(settings: Settings, feature: str) -> None:
    """No-op unless the flag is exactly ``1``."""
    if not _enabled():
        return
    from dms_core.governance.enforce import feature_decision
    from dms_core.governance.store import get_store

    subject = current_subject(settings)
    row = get_store().assignment(tenant_of(settings), subject.user_id)
    _raise(feature_decision(row, feature))
    _raise(
        _budget(settings, subject.user_id, row),
    )


def _budget(settings: Settings, user_id: str, row: Any) -> Any:
    from dms_core.governance.enforce import budget_decision
    from dms_core.governance.store import get_store

    from dms_api.gov_ov import get_reader

    return budget_decision(
        get_store(),
        tenant_id=tenant_of(settings),
        user_id=user_id,
        assignment=row,
        reader=get_reader(settings.openvault_url),
    )


def guard_text(settings: Settings, text: str, *, source: str) -> str:
    """Return the text to keep. Flag off returns ``text`` unchanged."""
    if not _enabled():
        return text
    from dms_core.governance.scan import scan_text

    findings, redacted = scan_text(text or "")
    if not findings:
        return text
    return _apply_upload_rule(
        settings,
        findings,
        redacted,
        original=text,
        source=source,
        filename="",
    )


def guard_bytes(settings: Settings, *, filename: str, data: bytes) -> bytes:
    """Return the bytes to ingest. Flag off returns ``data`` unchanged."""
    if not _enabled():
        return data
    from dms_core.governance.scan import scan_text

    text, binary = _scannable_text(filename, data)
    if text is None:
        # The scanner cannot read this format. That is a finding, not a pass.
        findings: tuple[str, ...] = (_UNREADABLE,)
        text = ""
        redacted = ""
    else:
        findings, redacted = scan_text(text)
    if not findings:
        return data
    kept = _apply_upload_rule(
        settings,
        findings,
        redacted,
        original=text,
        source="upload",
        filename=filename,
        file_sha=hashlib.sha256(data).hexdigest(),
        binary=binary,
    )
    if kept == text:
        return data
    return kept.encode("utf-8")


_STREAM_SCAN_BYTES = 4_000_004


def guard_upload_path(settings: Settings, *, filename: str, path: Path) -> Path:
    """Scan a staged upload on disk without loading large files into memory."""
    if not _enabled():
        return path
    size = path.stat().st_size
    if size <= _STREAM_SCAN_BYTES:
        raw = path.read_bytes()
        kept = guard_bytes(settings, filename=filename, data=raw)
        if kept != raw:
            path.write_bytes(kept)
        return path

    from dms_core.governance.scan import scan_text

    with path.open("rb") as handle:
        file_sha = hashlib.file_digest(handle, "sha256").hexdigest()
        handle.seek(0)
        head = handle.read(_STREAM_SCAN_BYTES)

    lower = filename.lower()
    if head[:4] == b"PK\x03\x04":
        text = _zip_text_source(path)
        binary = True
    elif head[:5] == b"%PDF-" or lower.endswith(".pdf"):
        text = _pdf_text(path.read_bytes()) if size <= _ZIP_BUDGET else None
        binary = True
    else:
        try:
            text = head.decode("utf-8")
            binary = not lower.endswith(_TEXT_SUFFIXES)
        except UnicodeDecodeError:
            if lower.endswith(_TEXT_SUFFIXES):
                text = head.decode("utf-8", errors="replace")
                binary = True
            else:
                text = None
                binary = True

    if text is None:
        findings: tuple[str, ...] = (_UNREADABLE,)
        text = ""
        redacted = ""
    else:
        findings, redacted = scan_text(text)
        if not binary and _TAIL not in findings:
            findings = (*findings, _TAIL)
    if not findings:
        return path
    _apply_upload_rule(
        settings,
        findings,
        redacted,
        original=text,
        source="upload",
        filename=filename,
        file_sha=file_sha,
        binary=binary,
    )
    return path


def _upload_rule(settings: Settings) -> Any:
    from dms_core.governance.store import Policy, get_store

    saved = get_store().upload_rule(tenant_of(settings))
    if saved is not None:
        return saved
    raw = os.environ.get("DMS_GOV_UPLOAD_POLICY", "block")
    upload = raw if raw in {"block", "redact", "warn"} else "block"
    redact = os.environ.get("DMS_GOV_REDACT", "0") == "1"
    return Policy(upload, redact)


def _apply_upload_rule(
    settings: Settings,
    findings: tuple[str, ...],
    redacted: str,
    *,
    original: str,
    source: str,
    filename: str,
    file_sha: str = "",
    binary: bool = False,
) -> str:
    from dms_core.governance.store import Alert, Finding, get_store

    policy = _upload_rule(settings)
    action = policy.upload
    if action == "redact" and (binary or _TAIL in findings):
        # Redact rewrites only text it read. A binary file, or a text past the
        # scan window, cannot be rewritten whole, so it is refused instead.
        action = "block"
    subject = current_subject(settings)
    tenant = tenant_of(settings)
    digest = file_sha or hashlib.sha256(original.encode("utf-8", errors="replace")).hexdigest()
    store = get_store()
    now = datetime.now(UTC)
    for finding in findings:
        store.add_finding(
            Finding(
                finding_id=str(uuid4()),
                tenant_id=tenant,
                user_id=subject.user_id,
                file_sha256=digest,
                filename=(filename or source)[:200],
                finding_type=finding,
                action=action,
                at=now,
            )
        )
    shown = ", ".join(findings)
    store.add_alert(
        Alert(
            alert_id=str(uuid4()),
            tenant_id=tenant,
            user_id=subject.user_id,
            kind="upload" if action == "block" else "upload_notice",
            summary=(f"{action}: {shown}. sha256 {digest[:16]}. The value was not stored."),
            at=now,
        )
    )
    if action == "block":
        raise HTTPException(
            status_code=422,
            detail={
                "code": "gov_upload_blocked",
                "message": (
                    f"This was blocked because the scan found {shown}. "
                    "The secret or personal value was not stored. A manager has been alerted."
                ),
            },
        )
    if action == "redact":
        return redacted
    return original


def note_recorded_ask(settings: Settings, rec: Any, envelope: dict[str, Any] | None) -> None:
    """Copy a cost from the envelope when the flag is on. No second question store."""
    if not _enabled():
        return
    from dms_core.governance.store import AskCost, get_store

    usage = envelope.get("usage") if isinstance(envelope, dict) else None
    if not isinstance(usage, dict):
        return
    cost = usage.get("est_cost_usd", usage.get("cost_usd"))
    if isinstance(cost, bool) or not isinstance(cost, int | float):
        cost_usd = None
    else:
        cost_usd = float(cost)
    model = usage.get("model") or usage.get("model_served") or ""
    tokens = usage.get("total_tokens")
    if isinstance(tokens, bool) or not isinstance(tokens, int | float):
        tokens = 0
    get_store().remember_cost(
        AskCost(
            ask_id=str(rec.ask_id),
            cost_usd=cost_usd,
            model=str(model).replace("\n", " ")[:120],
            tokens=max(0, int(tokens)),
        )
    )


def refresh_usage(settings: Settings, user_ids: list[str]) -> dict[str, bool]:
    """Fold OpenVault events into the spend log. One call per user, capped at 50."""
    from dms_core.governance.store import Spend, get_store

    from dms_api.gov_ov import get_reader

    store = get_store()
    tenant = tenant_of(settings)
    reader = get_reader(settings.openvault_url)
    month = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    priced = True
    ok = True
    seen: list[str] = []
    for user_id in user_ids:
        if user_id in seen:
            continue
        seen.append(user_id)
        if len(seen) > 50:
            break
        read = reader(user_id, month.timestamp())
        if not read.ok:
            ok = False
            continue
        if read.truncated:
            ok = False
        for event in read.events:
            if event.cost_usd is None:
                priced = False
            store.add_spend(
                Spend(
                    event_id=event.event_id,
                    tenant_id=tenant,
                    user_id=user_id,
                    at=event.at,
                    tokens=event.tokens,
                    cost_usd=event.cost_usd,
                    model=event.model,
                    source="ov",
                )
            )
        store.mark_readback(tenant, user_id, True)
    if not seen:
        priced = False
    return {"ok": ok, "priced": priced}


def is_manager(settings: Settings) -> bool:
    """Manager of the bound company only. Another company's role does not count."""
    from dms_core.governance.store import get_store

    subject = current_subject(settings)
    tenant = tenant_of(settings)
    if subject.tenant_id != tenant:
        return False
    from dms_api.auth_sso import current_principal

    bound = current_principal()
    if bound is not None and bound.guest_demo:
        return False
    row = get_store().assignment(tenant, subject.user_id)
    if row is not None:
        return row.role == "manager"
    return subject.sso_role in {"admin", "steward", "manager"}
