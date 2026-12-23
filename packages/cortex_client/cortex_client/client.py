"""HTTP facade over openapi-python-client output in ``cortex_client.generated``.

Regenerate with ``just sync-contract``. Do not hand-edit ``generated/``.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
from cortex_contract.execution import Manifest as ContractManifest
from cortex_contract.execution import QueryResult as ContractQueryResult
from cortex_contract.execution import SubmitRequest as ContractSubmitRequest

from cortex_client.compute import (
    compute_insights as post_compute_insights,
)
from cortex_client.compute import (
    compute_query as post_compute_query,
)
from cortex_client.compute import (
    insights_timeout_s,
)
from cortex_client.generated import Client as GeneratedClient
from cortex_client.generated.api.contract import (
    ask as ask_api,
)
from cortex_client.generated.api.contract import (
    drillthrough as drillthrough_api,
)
from cortex_client.generated.api.contract import (
    ledger_append as ledger_append_api,
)
from cortex_client.generated.api.contract import (
    ledger_verify as ledger_verify_api,
)
from cortex_client.generated.api.contract import (
    submit as submit_api,
)
from cortex_client.generated.api.contract import (
    tool_registry as tool_registry_api,
)
from cortex_client.generated.errors import UnexpectedStatus
from cortex_client.generated.models.ask_request import AskRequest as GenAskRequest
from cortex_client.generated.models.drillthrough_request import (
    DrillthroughRequest as GenDrillthroughRequest,
)
from cortex_client.generated.models.ledger_append_request import (
    LedgerAppendRequest as GenLedgerAppendRequest,
)
from cortex_client.generated.models.ledger_verify_request import LedgerVerifyRequest
from cortex_client.generated.models.manifest import Manifest as GenManifest
from cortex_client.generated.models.pool_spec import PoolSpec as GenPoolSpec
from cortex_client.generated.models.submit_request import SubmitRequest as GenSubmitRequest
from cortex_client.generated.models.submit_request_body import SubmitRequestBody
from cortex_client.generated.models.submit_request_plan import SubmitRequestPlan
from cortex_client.insights import insights_get, insights_post
from cortex_client.models import (
    AskRequest,
    AskResponse,
    DrillthroughRequest,
    DrillthroughResponse,
    LedgerAppendRequest,
    LedgerAppendResponse,
    LedgerVerifyResponse,
    ToolRegistryResponse,
)

CONTRACT_MAJOR = 1

# Not AskPayload wire fields. A sample list must not ride out beside masked.
_SAMPLE_KEYS = frozenset({"values", "samples"})


def _bool_mask_flags(payload: Any) -> Any:
    """``AskPayloadColumn.masked`` leaves as a JSON bool.

    A missing flag, or any value that is not a bool, is true. The string
    ``"false"`` and the number ``0`` are not false. Bools already set by
    ``stamp_ask_payload`` are kept. Sample keys are dropped.
    """
    if not isinstance(payload, dict):
        return payload
    tables = payload.get("tables")
    if not isinstance(tables, list):
        return payload
    out = dict(payload)
    stamped: list[Any] = []
    for table in tables:
        if not isinstance(table, dict):
            stamped.append(table)
            continue
        copied = dict(table)
        columns = copied.get("columns")
        if isinstance(columns, list):
            new_columns: list[Any] = []
            for column in columns:
                if not isinstance(column, dict):
                    new_columns.append(column)
                    continue
                flag = column.get("masked", True)
                cleaned = {
                    key: value
                    for key, value in column.items()
                    if key not in _SAMPLE_KEYS and key != "masked"
                }
                cleaned["masked"] = flag if isinstance(flag, bool) else True
                new_columns.append(cleaned)
            copied["columns"] = new_columns
        stamped.append(copied)
    out["tables"] = stamped
    return out


def _to_gen_manifest(m: ContractManifest) -> GenManifest:
    dumped = m.model_dump(mode="json")
    # Contract 1.12 dumps these as null when unset. The generated client
    # keeps unknown keys, so a null would appear on a flag-off wire.
    if dumped.get("space_catalog") is None:
        dumped.pop("space_catalog", None)
    if not dumped.get("space_catalog_sig"):
        dumped.pop("space_catalog_sig", None)
    gen = GenManifest.from_dict(dumped)
    # FDE-CORTEX-SPACE-CATALOG-01. Catalog and signature are not signed
    # manifest fields. Flag off never sets the attrs. An unsigned catalog
    # is not sent.
    catalog = getattr(m, "_dms_space_catalog", None)
    signature = getattr(m, "_dms_space_catalog_sig", None)
    if isinstance(catalog, dict) and isinstance(signature, str) and signature:
        gen.additional_properties["space_catalog"] = catalog
        gen.additional_properties["space_catalog_sig"] = signature
    return gen


def _is_cortex_refusal(content: bytes) -> bool:
    """Cortex's named refusal, ``{"detail": {"code": ...}}``, not FastAPI's list."""
    try:
        data = json.loads(content)
    except (ValueError, UnicodeDecodeError):
        return False
    detail = data.get("detail") if isinstance(data, dict) else None
    return isinstance(detail, dict) and isinstance(detail.get("code"), str)


def _to_gen_submit(req: ContractSubmitRequest) -> GenSubmitRequest:
    body = GenSubmitRequest(
        pool=GenPoolSpec.from_dict(req.pool.model_dump(mode="json")),
        plan=SubmitRequestPlan.from_dict(req.plan),
        body=SubmitRequestBody.from_dict(req.body),
        manifest=_to_gen_manifest(req.manifest),
    )
    return body


class CortexClient:
    """Pin base_url to a Cortex image/tag via compose; contract major must be 1."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        api_key: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        # Viewer/mutation key for off-contract F5. Never invent one when unset.
        self.api_key = api_key
        self.timeout = timeout
        self._client = GeneratedClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            raise_on_unexpected_status=True,
        )

    def close(self) -> None:
        self._client.get_httpx_client().close()

    def __enter__(self) -> CortexClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def ask(self, req: AskRequest) -> AskResponse:
        data = req.model_dump(mode="json")
        # 1.5.0 keys go on the wire only when set, so an ask without them is
        # the same body a 1.2.0 client sent.
        for key in ("dms_payload", "plan_sql_confirm"):
            if data.get(key) is None:
                data.pop(key, None)
        if "dms_payload" in data:
            data["dms_payload"] = _bool_mask_flags(data["dms_payload"])
        body = GenAskRequest.from_dict(data)
        parsed = ask_api.sync(client=self._client, body=body)
        if parsed is None:
            raise RuntimeError("ask: empty response")
        if hasattr(parsed, "to_dict"):
            return AskResponse.model_validate(parsed.to_dict())
        raise RuntimeError(f"ask failed: {parsed!r}")

    def submit(self, req: ContractSubmitRequest) -> ContractQueryResult:
        body = _to_gen_submit(req)
        response = self._client.get_httpx_client().request(
            **submit_api._get_kwargs(body=body)
        )
        if response.status_code == 422 and _is_cortex_refusal(response.content):
            # SUBMIT-422-01: the generated parser reads every 422 as FastAPI's
            # validation list and dies on Cortex's {code, message} refusal with
            # a bare ValueError. Raise what any other refusal status raises.
            raise UnexpectedStatus(response.status_code, response.content)
        parsed = submit_api._build_response(client=self._client, response=response).parsed
        if parsed is None:
            raise RuntimeError("submit: empty response")
        if hasattr(parsed, "to_dict"):
            return ContractQueryResult.model_validate(parsed.to_dict())
        raise RuntimeError(f"submit failed: {parsed!r}")

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        body = GenLedgerAppendRequest.from_dict(req.model_dump(mode="json"))
        parsed = ledger_append_api.sync(client=self._client, body=body)
        if parsed is None:
            raise RuntimeError("ledger_append: empty response")
        data = parsed.to_dict() if hasattr(parsed, "to_dict") else {}
        raw_seq = data.get("seq")
        seq = raw_seq if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else None
        return LedgerAppendResponse.model_validate(
            {
                "entry_id": data.get("id") or data.get("entry_id") or "",
                "hash": data.get("hash") or data.get("entry_hash") or "",
                "seq": seq,
            }
        )

    def verify_ledger(self) -> LedgerVerifyResponse:
        body = LedgerVerifyRequest()
        parsed = ledger_verify_api.sync(client=self._client, body=body)
        if parsed is None:
            raise RuntimeError("verify_ledger: empty response")
        data = parsed.to_dict() if hasattr(parsed, "to_dict") else {}
        # Contract 1.2.0 ChainVerification is {ok, broken_at}: no entry count. A count
        # is read only when Cortex sends one, and its absence stays None ("unknown"),
        # never 0: an engine that reports nothing has not said it checked nothing.
        broken = data.get("first_break")
        if broken is None:
            broken = data.get("broken_at", data.get("break_at"))
        count = data.get("checked", data.get("entries_checked"))
        if not isinstance(count, int) or isinstance(count, bool):
            count = None
        # ``ok`` must be a real boolean. A 422 body, an error object or {"ok": "yes"} is
        # not a verification result: it must not read as a break (it is not one) or as a
        # pass. The caller reports "unavailable" for a raise.
        ok = data.get("ok", data.get("valid"))
        if not isinstance(ok, bool):
            raise RuntimeError("verify_ledger: not a ChainVerification result")
        return LedgerVerifyResponse.model_validate(
            {
                "ok": ok,
                "first_break": None if broken is None else str(broken),
                "checked": count,
            }
        )

    def tool_registry(self) -> ToolRegistryResponse:
        parsed = tool_registry_api.sync(client=self._client)
        if parsed is None:
            raise RuntimeError("tool_registry: empty response")
        data = parsed.to_dict() if hasattr(parsed, "to_dict") else {"tools": []}
        return ToolRegistryResponse.model_validate(data)

    def compute_query(
        self,
        question: str,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        ontology: dict[str, Any] | None = None,
        dms_query: bool = True,
    ) -> dict[str, Any] | None:
        """Off-contract Insights generate then leftover POST /dms/query.

        Not Cortex's generate+validate path (KB F-0055): ``/dms/query`` ignores
        ``mode``/``ontology`` and does not return ``query_plan.measure``. Ask
        lanes must pass ``dms_query=False`` or call ``compute_insights``.
        Deletion is CONTRACT-FAKE-01. None on miss.

        OpenVault keys stay in Cortex. This client forwards ``api_key`` when
        already configured and never invents one.
        """
        return post_compute_query(
            self.base_url,
            question=question,
            session_id=session_id,
            space_id=space_id,
            ontology=ontology,
            api_key=self.api_key,
            timeout=self.timeout,
            dms_query=dms_query,
        )

    def compute_insights(
        self,
        question: str,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        ontology: dict[str, Any] | None = None,
        sql_feedback: dict[str, Any] | None = None,
        schema_context: str | None = None,
        route_hint: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any] | None:
        """Ask-lane Insights planner. Never POST /dms/query.

        Timeout is min(insights_timeout_s(), this client's timeout) so the
        product lane cannot stall on a 45s leftover /dms/query or the 120s
        contract timeout. OpenVault keys stay in Cortex.

        ``schema_context`` is the granted-schema prompt. It is sent only when
        ``DMS_SCHEMA_CONTEXT`` is on (Cortex pin 279cbd85 does not read it).
        """
        from cortex_client.insights import SCHEMA_CONTEXT_FIELD

        onto = ontology
        if schema_context:
            onto = dict(ontology or {})
            onto[SCHEMA_CONTEXT_FIELD] = schema_context
        bound = min(insights_timeout_s(), float(self.timeout))
        if timeout is not None:
            bound = min(bound, max(float(timeout), 0.0))
        from cortex_client.ask_clock import model_leg_budget_s

        left = model_leg_budget_s()
        if left is not None:
            bound = min(bound, left) if left > 0 else 0.0
        return post_compute_insights(
            self.base_url,
            question=question,
            session_id=session_id,
            space_id=space_id,
            ontology=onto,
            api_key=self.api_key,
            timeout=bound,
            sql_feedback=sql_feedback,
            route_hint=route_hint,
        )

    def complete(self, prompt: str) -> str:
        """One generate completion for a suggested question. Not the answer ladder.

        A dead engine or a refused generate returns ``""``. Nothing is filled in.
        Skipped when this ask already used ``insights_call_cap`` generate posts,
        so the suggestion cannot take a call the answer still needs.
        ``DMS_DEADLINE_ASKBACK=1`` allows this one call once only the reserve
        remains. The flag off path does not.

        The body is ``InsightsAskIn`` only. No ``max_tokens``: contract 1.9.0
        does not declare it, and Cortex answers an undeclared field with 422
        ``unknown_request_fields`` (WIRE-CONFORM-01, #276).
        """
        from cortex_client.ask_clock import (
            askback_window_open,
            current_clock,
            scale_budget_left_s,
        )
        from cortex_client.compute import insights_call_cap, note_model_call, recorded_model_calls

        if recorded_model_calls() >= insights_call_cap() and not askback_window_open():
            return ""
        # The ask deadline is already spent. Do not start the fixed 2s call.
        scale_left = scale_budget_left_s()
        if scale_left is not None and scale_left <= 0:
            return ""
        note_model_call()
        timeout = min(2.0, float(self.timeout))
        if scale_left is not None:
            timeout = min(timeout, scale_left)
        clock = current_clock()
        if askback_window_open() and clock is not None and clock.deadline is not None:
            left = clock.deadline - time.monotonic()
            if left <= 0:
                return ""
            timeout = min(timeout, left)
        try:
            payload = insights_post(
                self.base_url,
                question=prompt,
                ask=False,
                generate=True,
                api_key=self.api_key,
                timeout=timeout,
            )
        except Exception:
            return ""
        if not isinstance(payload, dict):
            return ""
        if payload.get("ok") is False:
            # A refusal's answer is the reason, not a question to offer.
            return ""
        for key in ("suggested_question", "answer", "text"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip().splitlines()[0].strip()
        return ""

    def engine_osr(self, text: str) -> dict[str, Any]:
        """CHEAP-PATH-01: the OSR band (known / near / open) for a request.

        ``POST /api/engine/osr`` is a pure read on the Cortex scoreboard. A
        Cortex without the agentic profile answers an error, which the caller
        treats as no band.
        """
        from cortex_client.insights import _request

        return _request(
            "POST",
            self.base_url,
            "/api/engine/osr",
            api_key=self.api_key,
            json_body={"text": text},
            timeout=min(4.0, self.timeout),
        )

    def insights_law(self) -> dict[str, Any]:
        return insights_get(self.base_url, api_key=self.api_key, timeout=min(8.0, self.timeout))

    def insights_keys(self) -> dict[str, Any]:
        return insights_get(
            self.base_url, "/keys", api_key=self.api_key, timeout=min(8.0, self.timeout)
        )

    def insights_identity(self) -> dict[str, Any]:
        return insights_get(
            self.base_url, "/identity", api_key=self.api_key, timeout=min(8.0, self.timeout)
        )

    def insights_ontology(self, q: str) -> dict[str, Any]:
        return insights_get(
            self.base_url,
            "/ontology",
            api_key=self.api_key,
            params={"q": q},
            timeout=min(insights_timeout_s(), self.timeout),
        )

    def insights_ask(
        self,
        *,
        intent: str = "",
        question: str = "",
        ask: bool = True,
        generate: bool = False,
        session_id: str = "demo",
        space_id: str | None = None,
        consumer: str = "dms",
        schema_context: str | None = None,
    ) -> dict[str, Any]:
        """Off-contract POST /v1/insights. Fail closed — no invented values.

        ``schema_context`` is attached only when ``DMS_SCHEMA_CONTEXT`` is on.
        """
        return insights_post(
            self.base_url,
            intent=intent,
            question=question,
            ask=ask,
            generate=generate,
            session_id=session_id,
            space_id=space_id,
            consumer=consumer,
            api_key=self.api_key,
            timeout=self.timeout,
            schema_context=schema_context,
        )

    def drillthrough(self, req: DrillthroughRequest) -> DrillthroughResponse:
        body = GenDrillthroughRequest.from_dict(req.model_dump(mode="json"))
        parsed = drillthrough_api.sync(client=self._client, body=body)
        if parsed is None:
            raise RuntimeError("drillthrough: empty response")
        if hasattr(parsed, "to_dict"):
            return DrillthroughResponse.model_validate(parsed.to_dict())
        raise RuntimeError(f"drillthrough failed: {parsed!r}")

    def drillthrough_dict(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Flag-on page: extra keys (figure_ref, offset, limit) ride as additionalProperties.

        Flag off never calls this. The generated request keeps unknown fields.
        """
        body = GenDrillthroughRequest.from_dict(payload)
        parsed = drillthrough_api.sync(client=self._client, body=body)
        if parsed is None:
            raise RuntimeError("drillthrough: empty response")
        if hasattr(parsed, "to_dict"):
            return parsed.to_dict()
        raise RuntimeError(f"drillthrough failed: {parsed!r}")
