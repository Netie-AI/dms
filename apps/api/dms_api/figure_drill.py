"""Paged figure drill-through. Flag ``DMS_FIGURE_DRILL``, digit 1 only.

Flag off: POST /v1/chat/drillthrough is the Cortex dump it already returned.
Flag on: one page, grant-clipped columns, declared label columns, a permalink.

Contract shapes (Cortex writer, additive, absent when the engine omits them):

figure_drill: [{figure_ref, token, filter, row_count}]
  filter is a structured predicate over declared columns, never SQL text.
refusal_evidence: [{code, label, numerator, denominator, source_table, source_column}]
  a count only, never a row value.

Swap: Cortex HTTP drillthrough grows figure_ref/offset/limit; this module
pages locally until that pin lands. HMAC pepper is CORTEX_API_KEY (or the
OpenVault service token). Mint and verify refuse when both are empty.
Dedicated permalink HMAC in OpenVault is the upgrade.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from collections.abc import Mapping
from typing import Any

FLAG = "DMS_FIGURE_DRILL"
MAX_LIMIT = 100
MAX_OFFSET = 100_000
DEFAULT_LIMIT = 25
TTL_S = 3600
_PREFIX = "dth1."
_LABEL_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def enabled() -> bool:
    return os.environ.get(FLAG, "0") == "1"


class DrillthroughRefused(Exception):
    """Caller-facing drill-through refusal. The route maps this to HTTP."""

    def __init__(self, code: str, *, status: int = 403, message: str = "") -> None:
        self.code = code
        self.status = status
        self.message = message or code
        super().__init__(self.message)


def caller_id() -> str:
    return os.environ.get("DMS_ACTOR_USER_ID", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb").strip()


def cap_page(offset: int | None, limit: int | None) -> tuple[int, int]:
    """Clamp to the documented caps. Negative values refuse."""
    off = 0 if offset is None else int(offset)
    lim = DEFAULT_LIMIT if limit is None else int(limit)
    if off < 0 or lim < 1:
        raise DrillthroughRefused("page_invalid", status=400, message="offset/limit out of range")
    if off > MAX_OFFSET:
        off = MAX_OFFSET
    if lim > MAX_LIMIT:
        lim = MAX_LIMIT
    return off, lim


def refuse_client_filter(blob: Any, *, masked: set[str]) -> None:
    """The client never sends the predicate. A forged filter is refused."""
    if blob is None:
        return
    named = _filter_columns(blob)
    if named & masked:
        raise DrillthroughRefused("masked_column_filter", message="filter names a masked column")
    raise DrillthroughRefused("forged_filter", message="client filter is not allowed")


def _filter_columns(blob: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(blob, dict):
        for key in ("column", "source_column", "col"):
            val = blob.get(key)
            if isinstance(val, str) and val.strip():
                out.add(val.strip().casefold())
        for val in blob.values():
            out.update(_filter_columns(val))
    elif isinstance(blob, list):
        for item in blob:
            out.update(_filter_columns(item))
    return out


def _pepper() -> bytes:
    raw = (os.environ.get("CORTEX_API_KEY") or os.environ.get("DMS_OV_SERVICE_TOKEN") or "").strip()
    if not raw:
        raise DrillthroughRefused(
            "hmac_unconfigured",
            status=503,
            message="permalink HMAC is not configured",
        )
    return hashlib.sha256(raw.encode("utf-8")).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def mint_permalink(
    *,
    inner: str,
    space_id: str | None,
    caller: str,
    figure_ref: str | None,
    granted: list[str] | None = None,
    now: float | None = None,
    ttl_s: int = TTL_S,
) -> str:
    payload = {
        "v": 1,
        "inner": inner,
        "space_id": space_id or "",
        "caller": caller,
        "figure_ref": figure_ref or "",
        "granted": list(granted or []),
        "exp": int((now if now is not None else time.time()) + ttl_s),
    }
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    sig = hmac.new(_pepper(), body, hashlib.sha256).digest()
    return _PREFIX + _b64(body) + "." + _b64(sig)


def read_permalink(token: str) -> dict[str, Any] | None:
    """Return the payload when ``token`` is a DMS permalink, else None."""
    if not token.startswith(_PREFIX):
        return None
    rest = token[len(_PREFIX) :]
    if rest.count(".") != 1:
        raise DrillthroughRefused("token_invalid", message="permalink is malformed")
    raw_body, raw_sig = rest.split(".", 1)
    try:
        body = _unb64(raw_body)
        sig = _unb64(raw_sig)
    except Exception as exc:
        raise DrillthroughRefused("token_invalid", message="permalink is malformed") from exc
    expect = hmac.new(_pepper(), body, hashlib.sha256).digest()
    if not hmac.compare_digest(sig, expect):
        raise DrillthroughRefused("token_invalid", message="permalink is malformed")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise DrillthroughRefused("token_invalid", message="permalink is malformed") from exc
    if not isinstance(payload, dict):
        raise DrillthroughRefused("token_invalid", message="permalink is malformed")
    return payload


def verify_permalink(payload: Mapping[str, Any], *, caller: str, now: float | None = None) -> None:
    exp = payload.get("exp")
    stamp = now if now is not None else time.time()
    if not isinstance(exp, int) or exp <= int(stamp):
        raise DrillthroughRefused("token_expired", message="permalink expired")
    bound = str(payload.get("caller") or "")
    if not bound or len(bound) != len(caller) or not hmac.compare_digest(bound, caller):
        raise DrillthroughRefused("space_mismatch", message="token is bound to another Space")


def masked_columns(space_id: str | None) -> set[str]:
    """Steward PII marks. A forged filter on one of these is refused."""
    from dms_core.control_plane.onto_data import approved_items

    names: set[str] = set()
    try:
        items = approved_items(space_id)
    except Exception:
        return names
    for row in items:
        if str(row.get("kind") or "") != "pii":
            continue
        raw_payload = row.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        for key in ("name", "column"):
            val = payload.get(key)
            if not isinstance(val, str) or not val.strip():
                continue
            names.add(val.strip().rsplit(".", 1)[-1].casefold())
    return names


def label_columns(space_id: str | None, present: list[str]) -> list[dict[str, str]]:
    """ID-LABEL-01: declared label beside an id that this page already shows."""
    from dms_core.control_plane.onto_data import approved_items

    have = {c.casefold(): c for c in present if c}
    out: list[dict[str, str]] = []
    try:
        items = approved_items(space_id)
    except Exception:
        return out
    for row in items:
        if str(row.get("kind") or "") != "object":
            continue
        raw_payload = row.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        raw_label = payload.get("label")
        if not isinstance(raw_label, str) or not _LABEL_IDENT.fullmatch(raw_label.strip()):
            continue
        key = payload.get("key")
        if not isinstance(key, list) or len(key) != 1:
            continue
        key_col = str(key[0] or "").strip()
        shown = have.get(key_col.casefold())
        if not shown:
            continue
        relation = str(payload.get("relation") or "")
        out.append({"column": shown, "label": raw_label.strip(), "relation": relation})
    return out


def drop_ungranted(
    rows: list[dict[str, Any]],
    *,
    granted: set[str] | None,
) -> list[dict[str, Any]]:
    """Drop any cell whose column is not in the grant set. None means Cortex scoped it."""
    if granted is None:
        return rows
    allow = {g.rsplit(".", 1)[-1].casefold() for g in granted if g}
    if not allow:
        return [{} for _ in rows]
    cleaned: list[dict[str, Any]] = []
    for row in rows:
        cleaned.append({k: v for k, v in row.items() if str(k).casefold() in allow})
    return cleaned


def _rows_of(raw: dict[str, Any]) -> list[dict[str, Any]]:
    rows = raw.get("rows")
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for item in rows:
        if isinstance(item, dict):
            extra = item.get("additional_properties")
            out.append(dict(extra) if isinstance(extra, dict) else dict(item))
    return out


def _cortex_call(cortex: Any, payload: dict[str, Any]) -> dict[str, Any]:
    raw_fn = getattr(cortex, "drillthrough_dict", None)
    if callable(raw_fn):
        got = raw_fn(payload)
        if isinstance(got, dict):
            return got
        raise DrillthroughRefused("drillthrough_failed", status=502, message="empty page")
    from cortex_client.models import DrillthroughRequest

    resp = cortex.drillthrough(DrillthroughRequest(token=str(payload["token"])))
    if hasattr(resp, "to_dict"):
        data = resp.to_dict()
        return data if isinstance(data, dict) else {}
    return resp.model_dump(mode="json")


def page_drillthrough(
    cortex: Any,
    *,
    token: str,
    figure_ref: str | None,
    offset: int | None,
    limit: int | None,
    client_filter: Any,
    granted: set[str] | None,
    space_id: str | None,
) -> dict[str, Any]:
    """Flag-on path. Flag off never calls this."""
    caller = caller_id()
    masked = masked_columns(space_id)
    refuse_client_filter(client_filter, masked=masked)
    off, lim = cap_page(offset, limit)

    inner = token
    bound_space = space_id
    bound_ref = figure_ref
    bound_grant = granted
    permalink = read_permalink(token)
    if permalink is not None:
        verify_permalink(permalink, caller=caller)
        inner = str(permalink.get("inner") or "")
        if not inner:
            raise DrillthroughRefused("token_invalid", message="permalink is malformed")
        bound_space = str(permalink.get("space_id") or "") or bound_space
        if bound_space and space_id and bound_space != space_id:
            raise DrillthroughRefused("space_mismatch", message="token is bound to another Space")
        stored_ref = str(permalink.get("figure_ref") or "") or None
        if figure_ref and stored_ref and figure_ref != stored_ref:
            raise DrillthroughRefused(
                "figure_mismatch", message="figure_ref does not match the token"
            )
        bound_ref = figure_ref or stored_ref
        stored_grant = permalink.get("granted")
        if isinstance(stored_grant, list) and stored_grant:
            bound_grant = {str(g) for g in stored_grant if g}

    payload: dict[str, Any] = {"token": inner}
    if bound_ref:
        payload["figure_ref"] = bound_ref
    payload["offset"] = off
    payload["limit"] = lim

    try:
        raw = _cortex_call(cortex, payload)
    except DrillthroughRefused:
        raise
    except Exception as exc:
        raise DrillthroughRefused(
            "drillthrough_failed", status=502, message=str(exc)[:400]
        ) from exc

    rows = _rows_of(raw)
    raw_granted = raw.get("granted_columns")
    if bound_grant is None and isinstance(raw_granted, list):
        bound_grant = {str(g) for g in raw_granted if g}
    cortex_space = raw.get("space_id")
    if isinstance(cortex_space, str) and cortex_space.strip():
        if bound_space and bound_space != cortex_space:
            raise DrillthroughRefused("space_mismatch", message="token is bound to another Space")
        bound_space = cortex_space
    cortex_total = raw.get("total_count")
    if isinstance(cortex_total, int) and cortex_total > len(rows):
        total = cortex_total
        page = rows
    else:
        total = len(rows)
        page = rows[off : off + lim]
    page = drop_ungranted(page, granted=bound_grant)
    columns = list(page[0].keys()) if page else list(raw.get("columns") or [])
    if not columns and rows:
        columns = list(rows[0].keys())
    labels = label_columns(bound_space, columns)
    grant_snap = sorted(bound_grant) if bound_grant is not None else None
    link = mint_permalink(
        inner=inner,
        space_id=bound_space,
        caller=caller,
        figure_ref=bound_ref,
        granted=grant_snap,
    )
    out = dict(raw)
    out["rows"] = page
    out["row_count"] = len(page)
    out["total"] = total
    out["total_count"] = total
    out["columns"] = columns
    out["label_columns"] = labels
    out["permalink_token"] = link
    out["offset"] = off
    out["limit"] = lim
    return out
