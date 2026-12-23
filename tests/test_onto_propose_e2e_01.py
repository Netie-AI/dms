"""ONTO-PROPOSE-02 + ONTO-CONFIRM-01 end to end (dms#282, dms#283).

A fresh CSV Space goes: ingest -> the model drafts its ontology (keys, names,
links, measures) -> DMS checks every drafted item against the data and stores
the survivors ``proposed`` -> a steward rejects one and confirms the version ->
``POST /v1/chat/ask`` answers a two-table question.

Asserted on what the user sees (CLAUDE.md rule 10 / 10a): the rendered answer
text and the returned rows, through ``assert_envelope_valid``. The same ask
before the steward confirms is not served, so the confirmed ontology is what
lets it through. The model is faked in-process at both seams (the OpenVault
ontology call and the Cortex insights call). No live stack, no network.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cortex_client.client import CortexClient
from cortex_client.models import LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import Executor
from dms_executor.demo_warehouse import connect_serving
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter, SessionAcl

_LOOPBACK = "http://127.0.0.1:9"
_KEY = "ov_test_onto_propose_e2e"
CANARY_EMAIL = "ada@example.com"
CANARY_NAME = "Ada Lovelace"
ORDERS = b"order_id,customer_id,amount\n1,1,100\n2,1,50\n3,2,70\n4,2,30\n"
CUSTOMERS = (
    b"customer_id,customer_name,email,region\n"
    b"1,Ada Lovelace,ada@example.com,North\n"
    b"2,Bob Stone,bob@example.com,South\n"
)
QUESTION = "What is total revenue, the order amount, by customer region?"
JOIN_SQL = (
    "SELECT c.region, SUM(o.amount) AS revenue FROM bronze.orders o "
    "JOIN bronze.customers c ON o.customer_id = c.customer_id "
    "GROUP BY c.region ORDER BY c.region"
)

#: What the fake model drafts. Three items must not survive DMS's checks.
DRAFT: dict[str, Any] = {
    "objects": [
        {
            "table": "bronze.orders",
            "key": ["order_id"],
            "label": "Order",
            "description": "one row per customer order",
        },
        {
            "table": "bronze.customers",
            "key": ["customer_id"],
            "label": "Customer",
            "description": "one row per customer",
        },
        # Not this Space's table: dropped table_not_granted.
        {"table": "bronze.secrets", "key": ["id"], "label": "Secret"},
    ],
    "links": [
        {
            "from_table": "bronze.orders",
            "from_column": "customer_id",
            "to_table": "bronze.customers",
            "to_column": "customer_id",
            "label": "placed by",
        },
        # Amounts are not customer ids: dropped coverage_below_floor.
        {
            "from_table": "bronze.orders",
            "from_column": "amount",
            "to_table": "bronze.customers",
            "to_column": "customer_id",
            "label": "bogus",
        },
    ],
    "measures": [
        {
            "name": "revenue",
            "table": "bronze.orders",
            "expression": "SUM(amount)",
            "description": "total revenue, the summed order amount",
            "unit": "currency",
        },
        {
            "name": "order_count",
            "table": "bronze.orders",
            "expression": "COUNT(*)",
            "description": "number of orders",
        },
        # A host function: dropped function_not_allowed before it runs.
        {
            "name": "home_dir",
            "table": "bronze.orders",
            "expression": "MAX(getenv('HOME'))",
            "description": "not a measure",
        },
        # No such column: dropped column_unknown.
        {
            "name": "margin",
            "table": "bronze.orders",
            "expression": "SUM(cost)",
            "description": "margin",
        },
    ],
}


@pytest.fixture(autouse=True)
def _reset_store() -> Iterator[None]:
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


class _Resp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.status_code = 200
        self._payload = payload
        self.text = ""
        self.content = b"{}"

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        return None


class _Insights:
    """Fake Cortex ``/v1/insights``: the model writes ``JOIN_SQL``. Records bodies."""

    def __init__(self) -> None:
        self.posts: list[dict[str, Any]] = []

    def client(self) -> type:
        stub = self

        class _Client:
            def __init__(self, *a: Any, **k: Any) -> None:
                pass

            def __enter__(self) -> _Client:
                return self

            def __exit__(self, *a: Any) -> None:
                return None

            def post(
                self,
                url: str,
                json: dict[str, Any] | None = None,
                headers: dict[str, str] | None = None,
            ) -> Any:
                if str(url).rstrip("/").endswith("/v1/insights"):
                    stub.posts.append(dict(json or {}))
                    return _Resp(
                        {
                            "ok": True,
                            "status": "ABSTAIN",
                            "phase": "generate",
                            "values": [],
                            "query_sql": JOIN_SQL,
                            "sql": JOIN_SQL,
                            "plan_origin": "generate_sql",
                            "model_called": True,
                            "generative": {"ok": True, "sql": JOIN_SQL},
                        }
                    )
                return _Resp({"ok": True, "status": "ABSTAIN", "values": []})

            def get(self, url: str, params: dict[str, Any] | None = None, **k: Any) -> Any:
                return _Resp({"ok": True, "phase": "ontology", "ontology": {}})

            def close(self) -> None:
                return None

        return _Client


class _Submit:
    def __init__(self, db: Path, inner: CortexClient) -> None:
        self._db = db
        self._inner = inner

    def compute_insights(self, question: str, **kwargs: Any) -> dict[str, Any] | None:
        return self._inner.compute_insights(question, **kwargs)

    def submit(self, req: Any) -> QueryResult:
        plan = getattr(req, "plan", None)
        if isinstance(plan, dict) and plan.get("kind") == "session_bind":
            return QueryResult(ok=True, status="bound", run_id="run_onto_bind")
        body = getattr(req, "body", None)
        sql = str(body.get("sql") or "") if isinstance(body, dict) else ""
        con = connect_serving(self._db)
        try:
            cur = con.execute(sql)
            cols = [str(c[0]) for c in (cur.description or [])]
            rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
        finally:
            con.close()
        return QueryResult(ok=True, status="ok", run_id="run_onto_sql", output={"rows": rows})

    def ledger_append(self, _req: LedgerAppendRequest) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_onto", hash="hash_onto")


def _minter() -> ManifestMinter:
    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-12-01T00:00:00+00:00",
            expires_at="2026-12-01T01:00:00+00:00",
            signature="dGVzdA",
        )

    minter.mint_manifest = _mint
    minter.fetch_intermediate = lambda: None
    minter.close = lambda: None
    minter.invalidate = lambda *_a, **_k: None
    return minter


def _gates(monkeypatch: pytest.MonkeyPatch, seen: list[str]) -> None:
    from cortex_client.gate import ComplianceDecision

    def allow(*, action: str, **_: Any) -> ComplianceDecision:
        seen.append(action)
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    for mod in ("studio", "spaces", "chat", "ontology"):
        monkeypatch.setattr(f"dms_api.routes.{mod}.compliance_gate", allow)


def _app(
    path: Path, monkeypatch: pytest.MonkeyPatch, seen: list[str], *, ingest: bool = True
) -> tuple[Any, str]:
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    for name in (
        "DMS_CLOOP_B",
        "DMS_LANE_ONTOLOGY_RANKED",
        "DMS_CCA_CASCADE",
        "DMS_AI_FIRST",
        "DMS_AI_FLOOR",
        "DMS_ASK_LADDER",
        "DMS_AI_CLARIFY",
        "DMS_SCHEMA_CONTEXT",
        "DMS_ONTO_PG",
        "DATABASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    monkeypatch.setenv("DMS_ONTO_PROPOSE_AI", "1")
    monkeypatch.setenv("DMS_ONTO_PROPOSE_SAMPLES", "1")
    monkeypatch.setenv("DMS_ONTO_CONFIRM", "1")
    monkeypatch.setenv("DMS_ONTO_FROM_DATA", "1")
    monkeypatch.setenv("DMS_ONTO_SPACE_SCOPE", "1")
    monkeypatch.setenv("DMS_GROUND_DEFS", "1")
    monkeypatch.setenv("OPENVAULT_URL", _LOOPBACK)
    monkeypatch.setenv("OPENVAULT_API_KEY", _KEY)
    _gates(monkeypatch, seen)
    get_settings.cache_clear()
    app = create_app()
    client = TestClient(app)
    made = client.post("/v1/spaces", json={"name": "Fresh orders"})
    assert made.status_code == 201, made.text
    space_id = str(made.json()["space"]["id"])
    if not ingest:
        return app, space_id
    other = client.post("/v1/spaces", json={"name": "Other"})
    assert other.status_code == 201, other.text
    got = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[
            ("files", ("orders.csv", ORDERS, "text/csv")),
            ("files", ("customers.csv", CUSTOMERS, "text/csv")),
        ],
    )
    assert got.status_code == 200, got.text
    assert got.json()["ingested"] == 2
    hidden = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": str(other.json()["space"]["id"])},
        files=[("files", ("secrets.csv", b"id,note\n1,hidden\n", "text/csv"))],
    )
    assert hidden.status_code == 200, hidden.text
    return app, space_id


def _ask(
    app: Any, path: Path, space_id: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from dms_api.settings import Settings, get_settings
    from fastapi.testclient import TestClient

    stub = _Insights()
    monkeypatch.setattr("cortex_client.compute.httpx.Client", stub.client())
    inner = CortexClient(_LOOPBACK, api_key=_KEY, timeout=5.0)
    app.state.ask_service = Executor(
        cortex=_Submit(path, inner), minter=_minter(), warehouse_path=path
    )
    app.state.cortex = inner
    app.dependency_overrides[get_settings] = lambda: Settings(
        dms_ask_mode="live", dms_demo_fallback=False, dms_harness_ask_paths=True
    )
    res = TestClient(app).post(
        "/v1/chat/ask",
        json={
            "question": QUESTION,
            "session_id": "ses_onto_propose_e2e",
            "space_id": space_id,
            "ask_path": "generative",
        },
    )
    app.dependency_overrides.pop(get_settings, None)
    assert res.status_code == 200, res.text
    return res.json(), stub.posts


def test_fresh_csv_to_model_ontology_to_confirmed_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    path = tmp_path / "fresh.duckdb"
    seen_gates: list[str] = []
    app, space_id = _app(path, monkeypatch, seen_gates)
    client = TestClient(app)

    # 1. The model drafts. Capture exactly what leaves DMS.
    sent: list[dict[str, Any]] = []

    def fake_ov(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        sent.append(body)
        return DRAFT

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", fake_ov)
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    proposal = res.json()
    assert proposal["status"] == "proposed", proposal
    assert proposal["served"] is False
    version_id = proposal["version_id"]
    assert "ontology.propose" in seen_gates

    # Masked samples only: no raw personal value is in anything sent.
    assert len(sent) == 1
    wire = json.dumps(sent)
    assert sent[0]["role"] == "ontology"
    assert "model" not in sent[0] and "provider" not in sent[0]
    for raw in (CANARY_EMAIL, CANARY_NAME, "bob@example.com", "Bob Stone", "hidden"):
        assert raw not in wire, raw
    assert "DMSMASK_" in wire  # the personal columns went as tokens
    assert "North" in wire  # a non-personal sample is real context
    assert "bronze.secrets" not in wire  # another Space's table is not context

    # Every drafted item that does not hold on the data is dropped, named.
    dropped = {(d["kind"], d["reason"]) for d in proposal["dropped"]}
    assert ("object", "table_not_granted") in dropped
    assert ("link", "coverage_below_floor") in dropped
    assert ("measure", "column_unknown") in dropped
    assert ("measure", "function_not_allowed") in dropped
    grains = {i["payload"]["name"]: i["payload"]["object"] for i in proposal["items"]
              if i["kind"] == "grain"}
    assert grains == {  # F-TBD-79: the names a question uses for each object
        "orders": "bronze.orders",
        "order": "bronze.orders",
        "customers": "bronze.customers",
        "customer": "bronze.customers",
    }, grains
    kept = {(i["kind"], i["payload"]["name"]) for i in proposal["items"] if i["kind"] != "grain"}
    assert kept == {
        ("object", "bronze.orders"),
        ("object", "bronze.customers"),
        ("link", "ai:bronze.orders.customer_id->bronze.customers.customer_id"),
        ("measure", "revenue"),
        ("measure", "order_count"),
        # ONTO-BUILD: personal columns are drafted by the classifier.
        ("pii", "bronze.customers.customer_name"),
        ("pii", "bronze.customers.email"),
    }
    assert all(i["status"] == "proposed" for i in proposal["items"])
    link = next(i for i in proposal["items"] if i["kind"] == "link")
    assert link["payload"]["evidence"]["coverage"] == 1.0
    assert ontology_data_store().approved_items() == []

    # 2. Before the steward confirms, the two-table answer is not served.
    before, _ = _ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(before)
    assert before.get("abstained") is True
    code = str((before.get("reconfirm") or {}).get("reason_code") or "")
    assert code.startswith("unverified_join:"), code
    assert not before.get("rows"), before
    assert "150" not in str(before.get("text") or "")

    # 3. The steward lists the proposals, rejects one, confirms the version.
    diff = client.get("/v1/ontology/data/diff", params={"version_id": version_id})
    assert diff.status_code == 200, diff.text
    unwanted = next(i for i in proposal["items"] if i["payload"]["name"] == "order_count")
    rej = client.post(f"/v1/ontology/data/items/{unwanted['id']}/revoke")
    assert rej.status_code == 200, rej.text
    ok = client.post(f"/v1/ontology/data/versions/{version_id}/approve")
    assert ok.status_code == 200, ok.text
    assert ok.json()["approved"] == len(proposal["items"]) - 1  # one revoked; grains included
    assert "ontology.approve_version" in seen_gates
    approved = {i["payload"]["name"] for i in ontology_data_store().approved_items(space_id)}
    assert "order_count" not in approved
    assert "revenue" in approved

    # 4. Ask: the confirmed ontology reaches the model, and the answer is right.
    env, posts = _ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    assert env.get("abstained") is not True, env.get("text")
    rows = env.get("rows") or []
    got = {str(r["region"]): int(r["revenue"]) for r in rows}
    assert got == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text
    assert CANARY_EMAIL not in text
    sent_to_model = json.dumps(posts)
    assert "SUM(amount)" in sent_to_model  # the confirmed measure definition
    assert "order_count" not in sent_to_model  # the rejected one never reaches it

    # 5. Advice: measured facts of the confirmed Space, ranked by the model.
    monkeypatch.setenv("DMS_FDE_ADVISOR", "1")
    advised: list[dict[str, Any]] = []

    def fake_reason(body: dict[str, Any]) -> Any:
        advised.append(body)
        return {
            "actions": [
                {
                    "kind": "ask_follow_up",
                    "title": "Ask revenue by month next",
                    "why": "a revenue measure is confirmed",
                    "evidence": ["F4"],
                },
                {"kind": "connect_source", "title": "Unfounded", "evidence": []},
            ]
        }

    monkeypatch.setattr("dms_executor.qualifier_ai.default_transport", fake_reason)
    adv = client.get("/v1/ontology/advice", params={"space_id": space_id})
    assert adv.status_code == 200, adv.text
    advice = adv.json()
    facts = {f["fact"]: f for f in advice["facts"]}
    assert facts["granted_tables"]["value"] == 2
    assert facts["tables_without_confirmed_key"]["value"] == 0
    assert (facts["tables_reached_by_a_confirmed_link"]["value"], 2) == (2, 2)
    assert facts["confirmed_measures"]["names"] == ["revenue"]
    assert [a["title"] for a in advice["actions"]] == ["Ask revenue by month next"]
    assert advice["dropped"] == [{"title": "Unfounded", "reason": "no_measured_evidence"}]
    assert "ontology.advice" in seen_gates
    assert QUESTION not in json.dumps(advised)  # question text never reaches the advisor


def test_flags_off_mount_nothing_and_call_no_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    path = tmp_path / "off.duckdb"
    app, space_id = _app(path, monkeypatch, [])
    monkeypatch.delenv("DMS_ONTO_PROPOSE_AI")
    monkeypatch.delenv("DMS_ONTO_CONFIRM")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("no model call when the flag is off")

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", boom)
    client = TestClient(app)
    res = client.post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 404
    res = client.post("/v1/ontology/data/versions/whatever/approve")
    assert res.status_code == 404
    res = client.get("/v1/ontology/advice", params={"space_id": space_id})
    assert res.status_code == 404  # DMS_FDE_ADVISOR unset
    monkeypatch.setenv("DMS_FDE_ADVISOR", "1")
    monkeypatch.delenv("DMS_ONTO_SPACE_SCOPE")
    res = client.get("/v1/ontology/advice", params={"space_id": space_id})
    assert res.status_code == 409  # unscoped facts would count other Spaces
    assert res.json()["detail"] == "onto_space_scope_required"
    from dms_executor.onto_propose import propose_space_ontology

    out = propose_space_ontology(path, ["bronze.orders"], space_id=space_id, actor="a")
    assert out["status"] == "off"
    assert ontology_data_store().approved_items() == []


def test_model_refusal_stores_nothing_and_names_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ao_vendor.llm.ov_client import AoLlmError
    from fastapi.testclient import TestClient

    path = tmp_path / "refused.duckdb"
    app, space_id = _app(path, monkeypatch, [])

    def unreachable(*_a: Any, **_k: Any) -> Any:
        raise AoLlmError("ao_ov_unreachable")

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", unreachable)
    res = TestClient(app).post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "refused"
    assert body["reason"] == "ao_ov_unreachable"
    assert body["items"] == [] and body["version_id"] is None


def test_without_samples_flag_no_value_leaves_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    path = tmp_path / "counts.duckdb"
    app, space_id = _app(path, monkeypatch, [])
    monkeypatch.delenv("DMS_ONTO_PROPOSE_SAMPLES")
    # CSV-HEADER-01 (dms#541): canary cells, and a headerless export whose first
    # row would otherwise land, and leave, as column names.
    canaries = json.loads(
        (Path(__file__).parent / "fixtures" / "fde_onboard_canaries.json").read_text("utf-8")
    )
    sheet = io.StringIO()
    writer = csv.writer(sheet, lineterminator="\n")
    writer.writerow(["ref", *(f"c{i}" for i in range(len(canaries)))])
    writer.writerow(["1", *canaries])
    headed = sheet.getvalue()
    headerless = f"{canaries[1]},{canaries[2]},{canaries[0]}\nb@example.test,+60123456789,X1\n"
    landed = TestClient(app).post(
        "/v1/studio/ingest-batch",
        data={"space_id": space_id},
        files=[
            ("files", ("canary_cells.csv", headed.encode(), "text/csv")),
            ("files", ("canary_export.csv", headerless.encode(), "text/csv")),
        ],
    )
    assert landed.status_code == 200, landed.text
    assert landed.json()["ingested"] == 2
    sent: list[dict[str, Any]] = []

    def fake_ov(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        sent.append(body)
        return DRAFT

    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", fake_ov)
    res = TestClient(app).post("/v1/ontology/data/propose", params={"space_id": space_id})
    assert res.status_code == 200, res.text
    wire = json.dumps(sent)
    for raw in (CANARY_EMAIL, CANARY_NAME, "North", "South", "DMSMASK_", *canaries):
        assert raw not in wire, raw
    for raw in ("CANARYJSON4417", "zeta@example", "60198877665", "QX7CANARY"):
        assert raw not in wire, raw
    context = json.loads(sent[0]["messages"][1]["content"])
    columns = [c for t in context["tables"] for c in t["columns"]]
    assert columns
    names = {c["name"] for c in columns}
    assert {"column0", "column1", "column2"} <= names, names
    assert all("samples" not in c for c in columns)
    assert all(set(c) == {"name", "type", "nulls", "distinct"} for c in columns)


def test_onboard_command_fresh_files_to_confirmed_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FDE-ONBOARD-01 (dms#541): one command ingests and drafts; the steward confirms."""
    import importlib.util

    from fastapi.testclient import TestClient

    spec = importlib.util.spec_from_file_location(
        "fde_onboard_cli", Path(__file__).resolve().parents[1] / "scripts" / "fde" / "onboard.py"
    )
    assert spec and spec.loader
    onboard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(onboard)

    path = tmp_path / "onboard.duckdb"
    app, space_id = _app(path, monkeypatch, [], ingest=False)
    source = tmp_path / "customer_files"
    source.mkdir()
    (source / "orders.csv").write_bytes(ORDERS)
    (source / "customers.csv").write_bytes(CUSTOMERS)
    (source / "notes.txt").write_text("not a data file", encoding="utf-8")
    out = tmp_path / "pack"
    monkeypatch.setenv("DMS_FDE_ADVISOR", "1")
    monkeypatch.setattr("ao_vendor.llm.ov_client.default_transport", lambda *_a: DRAFT)
    monkeypatch.setattr(
        "dms_executor.qualifier_ai.default_transport",
        lambda _b: {
            "actions": [
                {"kind": "confirm_proposals", "title": "Confirm the drafts", "evidence": ["F5"]}
            ]
        },
    )
    client = TestClient(app)
    argv = ["--source", str(source), "--space", space_id, "--out", str(out), "--advice"]

    monkeypatch.delenv("DMS_FDE_KIT", raising=False)
    assert onboard.main(argv, client=client) == 3  # the field kit is off
    monkeypatch.setenv("DMS_FDE_KIT", "1")
    assert onboard.main(argv, client=client) == 0

    proposal = json.loads((out / "proposal.json").read_text(encoding="utf-8"))
    assert proposal["status"] == "proposed"
    review = (out / "REVIEW.md").read_text(encoding="utf-8")
    assert "coverage_below_floor" in review and "column_unknown" in review
    assert f"/v1/ontology/data/versions/{proposal['version_id']}/approve" in review
    assert "Confirm the drafts (F5)" in review
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["files"]) == {"proposal.json", "advice.json", "REVIEW.md"}
    for raw in (CANARY_EMAIL, CANARY_NAME):
        assert raw not in review and raw not in json.dumps(proposal)
    assert ontology_data_store().approved_items() == []  # the command never approves

    ok = client.post(f"/v1/ontology/data/versions/{proposal['version_id']}/approve")
    assert ok.status_code == 200, ok.text
    env, _ = _ask(app, path, space_id, monkeypatch)
    assert_envelope_valid(env)
    rows = env.get("rows") or []
    assert {str(r["region"]): int(r["revenue"]) for r in rows} == {"North": 150, "South": 100}
    text = str(env.get("text") or "")
    assert "150" in text and "100" in text, text
