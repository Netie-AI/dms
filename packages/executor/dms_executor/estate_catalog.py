"""ESTATE-CATALOG-01 (dms#632): one catalog over every connected source.

Off unless ``DMS_ESTATE_CATALOG`` is the digit ``1``. Off, the API mounts no
route and nothing here runs.

On, the catalog is every source in the connect book, one page at a time, with
its object count, when it was connected, its last audit time and its owner.
There is no cap on how many sources or objects it lists.

Clusters are proposed by the model, never by a word list. One OpenVault call
(role ``ontology``, no model or provider named here) reads source kinds,
database names and granted table names. No cell value is sent. Every cluster
comes back ``proposed``. DMS checks each table against the catalog: a table
the model named that is not granted at its source is dropped and listed in
``dropped``, never kept. A steward confirms a cluster and the caller makes a
Space whose grants are exactly the confirmed tables.

Swap: the proposal book is process memory, like the connect grant book
(``connect_grants.py``). A restart drops proposals that were not confirmed;
the steward proposes again. A confirmed cluster survives as a Space with
its own source rows in the connect store. Upgrade path is a Postgres table
once proposals must outlive a restart.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

FLAG = "DMS_ESTATE_CATALOG"
EVIDENCE_KINDS = frozenset({"shared_key", "value_overlap", "naming"})
DEFAULT_PAGE = 100
#: Output tokens asked of OpenVault (F-TBD-89). With none sent it holds 1024,
#: which cuts a catalog's clusters at finish_reason=length.
CATALOG_MAX_TOKENS = 8192

SYSTEM_PROMPT = (
    "You group a company's data sources into business areas. You get a JSON "
    "list of sources; each has an id, a kind, a database name and the table "
    "names a steward granted. Return JSON clusters. Each cluster has a short "
    "name for the business area, the tables that belong to it as "
    "{source_id, table} pairs copied exactly from the input, and evidence: "
    "a list of {kind, detail} where kind is shared_key, value_overlap or "
    "naming and detail says what you saw. A table may sit in more than one "
    "cluster. Leave out any table you are not sure about. Do not invent "
    "tables or sources. Do not name a model or a provider."
)


class DraftTable(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source_id: str
    table: str


class DraftEvidence(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str
    detail: str = ""


class DraftCluster(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    tables: list[DraftTable] = Field(default_factory=list)
    evidence: list[DraftEvidence] = Field(default_factory=list)


class ClusterDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    clusters: list[DraftCluster] = Field(default_factory=list)


class EstateError(Exception):
    """The message is a code only."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def enabled() -> bool:
    return os.environ.get(FLAG, "").strip() == "1"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- the catalog ------------------------------------------------------------


def catalog_entry(row: Mapping[str, Any]) -> dict[str, Any]:
    """One source as the catalog shows it. No credential reference."""
    exposed = [str(t) for t in row.get("exposed_tables") or []]
    granted = {str(t) for t in row.get("granted_tables") or []}
    return {
        "source_id": str(row["source_id"]),
        "space_id": str(row.get("space_id") or ""),
        "connector_id": str(row.get("connector_id") or ""),
        "kind": str(row.get("kind") or ""),
        "host": str(row.get("host") or ""),
        "db": str(row.get("db") or ""),
        "mode": str(row.get("mode") or ""),
        "read_only": bool(row.get("read_only", True)),
        "object_count": len(exposed),
        "granted_count": sum(1 for t in exposed if t in granted),
        "objects": [{"name": t, "granted": t in granted} for t in exposed],
        "connected_at": row.get("connected_at"),
        "last_activity_at": row.get("last_activity_at"),
        "owner": row.get("owner"),
    }


def catalog_page(
    rows: Sequence[Mapping[str, Any]],
    *,
    offset: int = 0,
    limit: int = DEFAULT_PAGE,
    q: str = "",
) -> dict[str, Any]:
    """A page of the catalog. ``limit`` is the page size, not a cap on the total.

    ``q`` keeps a source when its kind, database, connector or any object name
    contains the text, ignoring case. It is a search box, not a classifier.
    """
    if isinstance(offset, bool) or offset < 0 or isinstance(limit, bool) or limit < 1:
        raise EstateError("bad_page")
    entries = [catalog_entry(r) for r in rows]
    needle = q.strip().casefold()
    if needle:
        entries = [e for e in entries if _matches(e, needle)]
    total = len(entries)
    page = entries[offset : offset + limit]
    nxt = offset + limit if offset + limit < total else None
    return {
        "sources": page,
        "total": total,
        "offset": offset,
        "limit": limit,
        "next_offset": nxt,
        "object_total": sum(e["object_count"] for e in entries),
    }


def _matches(entry: Mapping[str, Any], needle: str) -> bool:
    fields = [entry["kind"], entry["db"], entry["connector_id"], entry["host"]]
    fields.extend(o["name"] for o in entry["objects"])
    return any(needle in str(f).casefold() for f in fields)


def granted_index(rows: Sequence[Mapping[str, Any]]) -> dict[str, set[str]]:
    """source_id to the tables granted at that source today."""
    return {str(r["source_id"]): {str(t) for t in r.get("granted_tables") or []} for r in rows}


# --- cluster proposals ------------------------------------------------------


@dataclass
class Proposal:
    proposal_id: str
    name: str
    tables: list[tuple[str, str]]
    evidence: list[dict[str, str]]
    dropped: list[dict[str, str]]
    status: str = "proposed"
    proposed_by: str = ""
    proposed_at: str = ""
    decided_by: str | None = None
    decided_at: str | None = None
    space_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal_id,
            "name": self.name,
            "status": self.status,
            "tables": [{"source_id": s, "table": t} for s, t in self.tables],
            "evidence": list(self.evidence),
            "dropped": list(self.dropped),
            "proposed_by": self.proposed_by,
            "proposed_at": self.proposed_at,
            "decided_by": self.decided_by,
            "decided_at": self.decided_at,
            "space_id": self.space_id,
        }


_lock = Lock()
_book: dict[str, Proposal] = {}


def reset() -> None:
    with _lock:
        _book.clear()


def list_proposals() -> list[dict[str, Any]]:
    with _lock:
        return [p.as_dict() for p in _book.values()]


def get_proposal(proposal_id: str) -> Proposal | None:
    with _lock:
        return _book.get(proposal_id)


def model_context(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """What the model reads: names only, granted tables only, no values."""
    sources = []
    for r in rows:
        granted = sorted({str(t) for t in r.get("granted_tables") or []})
        if not granted:
            continue
        sources.append(
            {
                "source_id": str(r["source_id"]),
                "kind": str(r.get("kind") or ""),
                "db": str(r.get("db") or ""),
                "tables": granted,
            }
        )
    return {"sources": sources}


def _ask_model(context: Mapping[str, Any], client: Any) -> tuple[ClusterDraft | None, str]:
    from ao_vendor.llm.messages import HumanMessage, SystemMessage
    from ao_vendor.llm.ov_client import AoLlmError, get_llm_client
    from dms_core.ov_chat import output_budget

    llm = client or get_llm_client()
    messages = [
        SystemMessage(SYSTEM_PROMPT),
        HumanMessage(json.dumps(context, sort_keys=True, default=str)),
    ]
    try:
        with output_budget(CATALOG_MAX_TOKENS):
            return llm.complete_structured(messages, ClusterDraft), ""
    except AoLlmError as exc:
        return None, str(exc.code or "model_unavailable")
    except ValueError:
        return None, "output_invalid"
    except Exception as exc:  # noqa: BLE001 - a failed proposal stores nothing
        return None, type(exc).__name__


def check_draft(
    draft: ClusterDraft, granted: Mapping[str, set[str]]
) -> list[tuple[str, list[tuple[str, str]], list[dict[str, str]], list[dict[str, str]]]]:
    """Keep only tables granted at their source today; name what was dropped."""
    out = []
    for cluster in draft.clusters:
        name = " ".join(cluster.name.split())[:120]
        kept: list[tuple[str, str]] = []
        dropped: list[dict[str, str]] = []
        for item in cluster.tables:
            pair = (item.source_id.strip(), item.table.strip())
            if pair in kept:
                continue
            if pair[1] in granted.get(pair[0], set()):
                kept.append(pair)
            else:
                dropped.append(
                    {"source_id": pair[0], "table": pair[1], "reason": "not_granted_at_source"}
                )
        evidence = [
            {"kind": e.kind, "detail": " ".join(e.detail.split())[:300], "stated_by": "model"}
            for e in cluster.evidence
            if e.kind in EVIDENCE_KINDS
        ]
        if not name or not kept:
            continue
        out.append((name, kept, evidence, dropped))
    return out


def propose(rows: Sequence[Mapping[str, Any]], *, actor: str, client: Any = None) -> dict[str, Any]:
    """Ask the model for clusters over the catalog; store each as ``proposed``."""
    context = model_context(rows)
    if not context["sources"]:
        return {"ok": False, "reason": "no_granted_sources", "proposals": []}
    draft, reason = _ask_model(context, client)
    if draft is None:
        return {"ok": False, "reason": reason or "model_unavailable", "proposals": []}
    made = []
    now = _now()
    with _lock:
        for name, kept, evidence, dropped in check_draft(draft, granted_index(rows)):
            p = Proposal(
                proposal_id=str(uuid4()),
                name=name,
                tables=kept,
                evidence=evidence,
                dropped=dropped,
                proposed_by=actor,
                proposed_at=now,
            )
            _book[p.proposal_id] = p
            made.append(p.as_dict())
    if not made:
        return {"ok": False, "reason": "no_cluster_survived_check", "proposals": []}
    return {"ok": True, "reason": None, "proposals": made}


def confirm_plan(
    proposal_id: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    tables: Sequence[Mapping[str, str]] | None,
) -> tuple[Proposal, dict[str, list[str]]]:
    """The tables a confirm grants, grouped by source. Checked, not yet applied.

    ``tables`` may narrow the proposal; it can never add to it. Every table
    must still be granted at its source now, or the confirm is refused.
    """
    granted = granted_index(rows)
    with _lock:
        p = _book.get(proposal_id)
        if p is None:
            raise EstateError("proposal_not_found")
        if p.status != "proposed":
            raise EstateError("proposal_not_open")
        chosen = list(p.tables)
        if tables is not None:
            asked = [
                (str(t.get("source_id", "")).strip(), str(t.get("table", "")).strip())
                for t in tables
            ]
            if not asked or any(pair not in p.tables for pair in asked):
                raise EstateError("table_not_in_proposal")
            chosen = [pair for pair in p.tables if pair in asked]
        by_source: dict[str, list[str]] = {}
        for source_id, table in chosen:
            if table not in granted.get(source_id, set()):
                raise EstateError("table_not_granted")
            by_source.setdefault(source_id, []).append(table)
        # One confirm at a time: a second one sees proposal_not_open.
        p.status = "confirming"
    return p, by_source


def release(proposal_id: str) -> None:
    """A confirm that failed after the check puts the proposal back."""
    with _lock:
        p = _book.get(proposal_id)
        if p is not None and p.status == "confirming":
            p.status = "proposed"


def mark_confirmed(
    proposal_id: str, *, actor: str, space_id: str, granted: list[tuple[str, str]]
) -> dict[str, Any]:
    with _lock:
        p = _book[proposal_id]
        p.status = "confirmed"
        p.decided_by = actor
        p.decided_at = _now()
        p.space_id = space_id
        p.tables = list(granted)
        return p.as_dict()


def reject(proposal_id: str, *, actor: str) -> dict[str, Any]:
    with _lock:
        p = _book.get(proposal_id)
        if p is None:
            raise EstateError("proposal_not_found")
        if p.status != "proposed":
            raise EstateError("proposal_not_open")
        p.status = "rejected"
        p.decided_by = actor
        p.decided_at = _now()
        return p.as_dict()
