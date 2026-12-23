"""One DMS app with a made-up company in a Space, and a scripted model (dms#284, dms#280).

The model is a script, not a model: it returns what the pack says for the question it is
shown. Nothing it returns is a live score. Everything else is the real path: upload,
grants, ``POST /v1/chat/ask``, the checks, DuckDB.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import test_onto_propose_e2e_01 as e2e
from cortex_client.client import CortexClient
from cortex_client.gate import ComplianceDecision
from cortex_client.models import LedgerAppendResponse
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import Executor
from dms_executor.demo_warehouse import connect_serving
from onto_companies import Company

ACTOR = "11111111-2222-3333-4444-555555555555"


class Model:
    """Answers by which tool it is offered. ``plans`` and ``sqls`` are keyed by question."""

    def __init__(self) -> None:
        self.plans: dict[str, list[dict[str, Any]]] = {}
        self.sqls: dict[str, str] = {}
        self.sent: list[dict[str, Any]] = []

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **_: Any) -> Any:
        self.sent.append(
            {"messages": json.loads(json.dumps(messages, default=str)), "tools": tools}
        )
        names = {t["function"]["name"] for t in tools or []}
        body = "\n".join(str(m.get("content")) for m in messages)
        if "list_quantities" in names:
            text = str(messages[-1].get("content"))
            found = re.findall(r"-?\d[\d,]*(?:\.\d+)?", re.sub(r"[A-Za-z_]\w*\d+\w*", " ", text))
            return _call(
                "list_quantities", {"quantities": [float(f.replace(",", "")) for f in found]}
            )
        if "return_answer" in names:
            shown = re.findall(r"<rows>\n(.*?)\n</rows>", body, re.S)[-1]
            rows = json.loads(html.unescape(shown))
            figure = next(
                (v for v in rows[0].values() if isinstance(v, (int, float)) and v is not True), None
            )
            if figure is None:
                return _call(
                    "return_answer", {"direct_answer": "These are the ones.", "figures": []}
                )
            return _call("return_answer", {"direct_answer": "It is {f1}.", "figures": [figure]})
        question = _between(body, "<question>", "</question>").strip().replace("&amp;", "&")
        if "plan_answer" in names:
            tries = sum(1 for m in messages if m.get("role") == "tool")
            plans = self.plans[question]
            return _call("plan_answer", plans[min(tries, len(plans) - 1)])
        return _call("run_sql", {"sql": self.sqls[question]})


def _between(text: str, a: str, b: str) -> str:
    return text.rsplit(a, 1)[1].split(b, 1)[0]


def _call(name: str, args: Mapping[str, Any]) -> dict[str, Any]:
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}


class Rig:
    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from fastapi.testclient import TestClient

        reset_ontology_data_store()
        self.path = tmp / "lake.duckdb"
        self.monkeypatch = monkeypatch
        self.gates: list[str] = []
        self.app, self.first_space = e2e._app(self.path, monkeypatch, self.gates, ingest=False)
        for flag in (
            "DMS_ONTO_FROM_DATA",
            "DMS_GROUND_DEFS",
            "DMS_ONTO_SPACE_SCOPE",
            "DMS_ONTO_PROPOSE_AI",
            "DMS_ONTO_CONFIRM",
            "DMS_ONTO_PROPOSE_SAMPLES",
        ):
            monkeypatch.delenv(flag, raising=False)
        monkeypatch.setenv("DMS_ONTO_ASK", "1")
        monkeypatch.setenv("DMS_RESULT_STORE_DIR", str(tmp / "results"))
        self.client = TestClient(self.app)
        from dms_api.settings import Settings, get_settings

        self.app.dependency_overrides[get_settings] = lambda: Settings(
            dms_ask_mode="live", dms_demo_fallback=False, dms_actor_user_id=ACTOR
        )

        def allow(*, action: str, **_: Any) -> ComplianceDecision:
            self.gates.append(action)
            ok = action not in self.denied
            return ComplianceDecision(allowed=ok, reason="test", action=action)

        self.denied: set[str] = set()
        monkeypatch.setattr("dms_api.routes.onto_review.compliance_gate", allow)
        self.model = Model()
        monkeypatch.setattr("dms_executor.plain_path.ov_chat", self.model)
        inner = CortexClient(e2e._LOOPBACK, api_key=e2e._KEY, timeout=5.0)
        self.cortex = e2e._Submit(self.path, inner)
        self.ledger: list[Any] = []
        self.cortex.ledger_append = self._append  # type: ignore[method-assign]
        self.app.state.cortex = self.cortex
        self.app.state.ask_service = Executor(
            cortex=self.cortex,
            minter=e2e._minter(),
            warehouse_path=self.path,  # type: ignore[arg-type]
        )

    def land(self, company: Company) -> str:
        made = self.client.post("/v1/spaces", json={"name": company.name})
        assert made.status_code == 201, made.text
        space = str(made.json()["space"]["id"])
        got = self.client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": space},
            files=[("files", (name, body, "text/csv")) for name, body in company.csvs()],
        )
        assert got.status_code == 200, got.text
        assert got.json()["ingested"] == len(company.tables), got.text
        return space

    def seed(self, company: Company, space: str) -> dict[str, str]:
        """Store the pack's items as a steward left them. ``{name: item id}``."""
        ids: dict[str, str] = {}
        store = ontology_data_store()
        for status, items in (
            ("approved", company.confirmed),
            ("proposed", company.waiting),
            ("revoked", company.refused),
        ):
            got = store.store_proposal(
                {
                    "status": "proposed",
                    "source": "pack",
                    "import_items": [{"kind": k, "payload": p} for k, p in items],
                },
                created_by=ACTOR,
                space_id=space,
            )
            for row in got["items"]:
                ids[row["payload"]["name"]] = row["id"]
                if status == "approved":
                    store.approve(row["id"], actor=ACTOR)
                elif status == "revoked":
                    store.revoke(row["id"], actor=ACTOR)
        return ids

    def _append(self, req: Any) -> LedgerAppendResponse:
        self.ledger.append(req)
        return LedgerAppendResponse(entry_id=f"led_{len(self.ledger)}", hash="h")

    def ask(self, question: str, space: str | None) -> dict[str, Any]:
        body = {"question": question, "session_id": "ses_pack", "space_id": space}
        res = self.client.post("/v1/chat/ask", json=body)
        assert res.status_code == 200, res.text
        env = res.json()
        assert isinstance(env, dict)
        return env

    def get(self, path: str, status: int = 200, **params: Any) -> Any:
        res = self.client.get(f"/v1/ontology{path}", params=params)
        assert res.status_code == status, res.text
        return res.json()

    def post(self, path: str, status: int = 200, **body: Any) -> Any:
        res = self.client.post(f"/v1/ontology{path}", json=body)
        assert res.status_code == status, res.text
        return res.json()

    def sql(self, text: str) -> list[tuple[Any, ...]]:
        con = connect_serving(self.path)
        try:
            return [tuple(r) for r in con.execute(text).fetchall()]
        finally:
            con.close()


def norm(rows: list[tuple[Any, ...]]) -> list[tuple[str, ...]]:
    """Rows as comparable text: any order, numbers to six decimals, dates as days."""

    def cell(v: Any) -> str:
        if isinstance(v, bool) or v is None:
            return str(v)
        text = str(v)
        if re.fullmatch(r"-?\d+(\.\d+)?([eE][+-]?\d+)?", text):
            return f"{Decimal(text):.6f}"
        return re.sub(r"[T ]00:00:00$", "", text)

    return sorted(tuple(cell(v) for v in r) for r in rows)


def grade(env: Mapping[str, Any], truth: list[tuple[Any, ...]] | None) -> str:
    """``right``, ``wrong`` or ``not answered``. A served answer with no truth is wrong."""
    if env.get("abstained") is True:
        return "not answered"
    rows = [tuple(r.values()) for r in env.get("rows") or []]
    return "right" if truth is not None and norm(rows) == norm(truth) else "wrong"


Mutate = Callable[[dict[str, Any]], dict[str, Any]]
