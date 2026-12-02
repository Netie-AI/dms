"""Pydantic request/response shapes for cortex-contract 1.9.0 wire calls.

Manifest / SubmitRequest / QueryResult live in ``cortex_contract`` — import those
from the pinned package, do not duplicate.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AskRequest(BaseModel):
    question: str
    space_id: str | None = None
    tenant_id: str | None = None
    session_id: str | None = None
    #: 1.5.0: the tables, columns and joins this question may use (AskPayload).
    #: Cortex runs its plan and SQL ladder only when this is set. Not sent when None.
    dms_payload: dict[str, Any] | None = None
    #: 1.5.0: the answer to a prior reconfirm. Not sent when None.
    plan_sql_confirm: Literal["yes", "no"] | None = None


class AskResponse(BaseModel):
    """Facade over contract Answer — accepts both flat and nested shapes."""

    model_config = ConfigDict(extra="ignore")

    answer: str | None = None
    abstained: bool = False
    receipt_id: str | None = None
    badge: str | None = None
    values: list[dict[str, Any]] = Field(default_factory=list)
    sql_used: str | None = None
    assumptions: str | list[str] | None = None
    rows: list[dict[str, Any]] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    route: str | None = None
    contributing_sources: list[dict[str, Any]] = Field(default_factory=list)
    audit_id: str | None = None
    drillthrough_token: str | None = None
    #: Cortex INS-02 presentation — mapped to envelope.chart in live_ask.
    chart_spec: dict[str, Any] | None = None
    #: Optional engine exclude list. Missing means DMS derives from SQL.
    exclude_reasons: list[Any] | None = None
    #: Engine unsure flag. True demotes to ABSTAIN; False/None is not a badge.
    unsure: bool | None = None
    #: 1.5.0 plan and SQL ladder: the rung that produced the answer, the
    #: model calls per step, and the closest runnable question when it would
    #: abstain. ``reconfirm`` becomes the envelope's Yes/No offer (WIRE-19).
    plan_sql_rung: str | None = None
    model_calls: dict[str, int] | None = None
    reconfirm: dict[str, Any] | None = None
    served_provider: str | None = None
    served_model: str | None = None
    served_local: bool | None = None
    #: Contract ``provenance.layer`` (certified, governed_metric, query_skill,
    #: session, generated, ...). ``route`` is ``sql`` for every SQL layer.
    provenance_layer: str | None = None
    #: Contract ``provenance.metric_id``.
    metric_id: str | None = None
    #: Set when Cortex hands a Space with no approved measure to DMS SQL
    #: generation. Absent on every flag-off answer.
    space_catalog_handoff: str | None = None
    #: Contract figure_drill (optional). Absent when the engine omits it.
    figure_drill: list[dict[str, Any]] | None = None
    #: Contract refusal_evidence (optional). Counts only, never a row value.
    refusal_evidence: list[dict[str, Any]] | None = None

    @classmethod
    def model_validate(cls, obj: Any, **kwargs: Any) -> AskResponse:  # type: ignore[override]
        if not isinstance(obj, dict):
            return super().model_validate(obj, **kwargs)
        data = dict(obj)
        # Contract Answer: answer/audit_id/provenance/route/rows/sql_used/suggestions
        prov = data.get("provenance")
        if isinstance(prov, dict):
            data.setdefault("badge", prov.get("badge"))
            data.setdefault("provenance_layer", prov.get("layer"))
            data.setdefault("metric_id", prov.get("metric_id"))
            assumptions = prov.get("assumptions")
            if assumptions is not None:
                data.setdefault("assumptions", assumptions)
            if data.get("unsure") is None and prov.get("unsure") is True:
                data["unsure"] = True
            if data.get("exclude_reasons") is None and isinstance(
                prov.get("exclude_reasons"), list
            ):
                data["exclude_reasons"] = prov["exclude_reasons"]
        if data.get("audit_id") and not data.get("receipt_id"):
            data["receipt_id"] = data["audit_id"]
        # Flatten row items that may be {additional_properties: ...}
        rows = data.get("rows")
        if isinstance(rows, list):
            flat: list[dict[str, Any]] = []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                if "additional_properties" in r and isinstance(r["additional_properties"], dict):
                    flat.append(dict(r["additional_properties"]))
                else:
                    # strip unset metadata keys
                    flat.append({k: v for k, v in r.items() if k != "additional_properties"})
            data["rows"] = flat
        route = data.get("route")
        badge = data.get("badge")
        badge_l = badge.lower() if isinstance(badge, str) else ""
        if (
            route in ("abstain", "blocked", "needs_clarification")
            # A reconfirm is a question back to the user, never an answer.
            or badge_l in ("abstain", "blocked", "reconfirm")
            or data.get("unsure") is True
        ):
            data["abstained"] = True
        return super().model_validate(data, **kwargs)


class LedgerAppendRequest(BaseModel):
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    actor: str | None = None


class LedgerAppendResponse(BaseModel):
    entry_id: str
    hash: str
    #: The entry's position in the chain (contract LedgerEntry.seq), when the engine says.
    seq: int | None = None


class LedgerVerifyResponse(BaseModel):
    ok: bool = False
    #: Contract ChainVerification.broken_at (a seq), as text; None when intact.
    first_break: str | None = None
    #: Entries verified. Contract 1.2.0 does not report it, so None means "unknown",
    #: not zero; only an engine that sends a count gives an int.
    checked: int | None = None


class ToolRegistryResponse(BaseModel):
    tools: list[dict[str, Any]] = Field(default_factory=list)


class DrillthroughRequest(BaseModel):
    token: str


class DrillthroughResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    rows: list[dict[str, Any]] = Field(default_factory=list)
    sql_used: str | None = None
    source_table: str | None = None
    answer_id: str | None = None


# Deprecated aliases kept for packages/ledger until call sites migrate
AnswerRequest = AskRequest
AnswerResponse = AskResponse
HealthResponse = AskResponse  # unused; prefer Cortex /health outside contract
