"""Customer confirm of proposed ontology items (NL61).

``DMS_ONTO_CUSTOMER_CONFIRM`` defaults off. Only the exact digit ``1`` turns
it on. ``true``, ``yes``, ``on``, and a padded `` 1 `` stay off.

On, a steward edits or confirms each proposed object, link, and measure.
An edit writes a new version and leaves the item proposed. A confirm records
who, when, and the version. Confirmed items are context in the SQL prompt.
The model still writes the SQL. This module does not write an answer.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

FLAG = "DMS_ONTO_CUSTOMER_CONFIRM"
CUSTOMER_KINDS = frozenset({"object", "link", "measure"})
_FIELDS = {
    "object": frozenset({"name", "description", "relation"}),
    "link": frozenset({"name", "description", "from_object", "to_object"}),
    "measure": frozenset({"name", "description", "expression", "grain"}),
}
_IDENT = frozenset({"name", "relation", "from_object", "to_object", "grain"})
HEADER = "confirmed ontology; write the SQL from these definitions and the granted schema"


def enabled() -> bool:
    """True only when the flag is the digit ``1``. Unset is off."""
    return os.environ.get(FLAG, "") == "1"


def _ident(value: str) -> bool:
    if not value or not value.isascii():
        return False
    first = value[0]
    if not (first.isalpha() or first == "_"):
        return False
    return all(ch.isalnum() or ch == "_" for ch in value)


def clean_changes(kind: str, fields: Mapping[str, Any]) -> dict[str, str]:
    """The editable fields of one proposed item. Raises ``ValueError`` with a code."""
    if kind not in CUSTOMER_KINDS:
        raise ValueError("kind_not_customer")
    if not isinstance(fields, Mapping) or not fields:
        raise ValueError("empty_edit")
    allowed = _FIELDS[kind]
    out: dict[str, str] = {}
    for key, value in fields.items():
        if key not in allowed:
            raise ValueError("field_not_editable")
        if not isinstance(value, str):
            raise ValueError("field_invalid")
        text = " ".join(value.split())
        if not text or len(text) > 400:
            raise ValueError("field_invalid")
        if key in _IDENT and not _ident(text):
            raise ValueError("field_invalid")
        if key == "expression" and (";" in text or "--" in text):
            raise ValueError("field_invalid")
        out[key] = text
    return out


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _stamp(row: Mapping[str, Any]) -> str:
    provenance = _mapping(row.get("provenance"))
    who = str(provenance.get("confirmed_by") or row.get("approved_by") or "")
    when = str(provenance.get("confirmed_at") or row.get("ts") or "")
    version = str(row.get("version_id") or "")
    line = f"confirmed_by {who} at {when} version {version}"
    number = provenance.get("confirm_version")
    if isinstance(number, int):
        line += f" confirm_version {number}"
    return line


def _line(row: Mapping[str, Any]) -> str:
    payload = _mapping(row.get("payload"))
    kind = str(row.get("kind") or "")
    stamp = _stamp(row)
    if kind == "object":
        return (
            f"object {payload.get('name', '')} relation {payload.get('relation', '')} "
            f"{stamp} description {payload.get('description', '')}"
        )
    if kind == "link":
        return (
            f"link {payload.get('name', '')} {payload.get('from_object', '')} -> "
            f"{payload.get('to_object', '')} {stamp} description {payload.get('description', '')}"
        )
    return (
        f"measure {payload.get('name', '')} grain {payload.get('grain', '')} "
        f"expression {payload.get('expression', '')} {stamp} "
        f"description {payload.get('description', '')}"
    )


def confirmed_ontology_block(space_id: str | None) -> str:
    """Prompt context. Empty when the flag is off, before any store read.

    Approved objects, links, and measures in the caller's Space only. The
    scope flag does not widen this. No Space means an empty block. The header
    tells the model to write SQL. It is not SQL and it is not an answer.
    """
    if not enabled():
        return ""
    if not (space_id or "").strip():
        return ""
    from dms_core.control_plane.onto_data import approved_for_space, process_tenant

    lines: list[str] = []
    for row in approved_for_space(space_id, tenant_id=process_tenant()):
        if not isinstance(row, dict) or row.get("kind") not in CUSTOMER_KINDS:
            continue
        if row.get("status") != "approved":
            continue
        lines.append(_line(row))
    if not lines:
        return ""
    return HEADER + "\n" + "\n".join(lines)


def public_customer(row: Mapping[str, Any]) -> dict[str, Any]:
    """The item plus the confirm fields Studio shows."""
    provenance = _mapping(row.get("provenance"))
    out = dict(row)
    out["confirmed_by"] = str(provenance.get("confirmed_by") or row.get("approved_by") or "")
    out["confirmed_at"] = str(provenance.get("confirmed_at") or "")
    out["confirm_version"] = provenance.get("confirm_version")
    return out
