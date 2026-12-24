"""SPACE-ACCESS-02 (dms#268): Create, signing and steward work belong to a Space.

A draft, a document or a signed file records its Space and its maker where it is
stored. Pinned here, on the response a person receives, before and after a restart:

- any member of the Space reads it; the maker or a steward changes it;
- a person of another Space gets the unknown-id answer, byte for byte, on every route
  that takes the id;
- a draft with no Space on record stays closed;
- a draft reads only the tables its Space holds.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

PASSWORD = "correct-horse-12"
SERVICE = {"Authorization": "Bearer space-create-service-bearer"}
KEY = {"X-OpenVault-Key": "ov_unit_create"}
SALARY = b"name,salary\nAda,91234\nGrace,95678\n"
STOCK = b"sku,qty\nA-1,7\nB-2,9\n"
UNKNOWN = "0" * 32
NO_UUID = "99999999-9999-4999-8999-999999999999"
PEOPLE = (
    ("maya", "steward"),
    ("sam", "steward"),
    ("stu", "steward"),
    ("ana", "analyst"),
    ("ben", "analyst"),
    ("vic", "viewer"),
)
Call = tuple[str, str, dict[str, Any]]


def _allow(*, action: str, **_: Any) -> ComplianceDecision:
    return ComplianceDecision(allowed=True, reason="test_allow", action=action)


class Rig:
    """Maya, Sam, Ana, Ben and Vic are in Payroll. Stu is in Stores only."""

    def __init__(self) -> None:
        self.client = TestClient(create_app())
        self.client.__enter__()
        self.payroll, self.stores = self._space("Payroll"), self._space("Stores")
        self.salary = self._land(self.payroll, "salary.csv", SALARY)
        self.stock = self._land(self.stores, "stock.csv", STOCK)
        for who in ("maya", "sam", "ana", "ben", "vic"):
            self.join(who, self.payroll)
        self.join("stu", self.stores)

    @property
    def app(self) -> Any:
        return self.client.app

    def _space(self, name: str) -> str:
        res = self.client.post("/v1/spaces", json={"name": name}, headers=SERVICE)
        assert res.status_code == 201, res.text
        return str(res.json()["space"]["id"])

    def _land(self, space_id: str, name: str, data: bytes) -> str:
        res = self.client.post(
            "/v1/studio/ingest",
            data={"space_id": space_id},
            files={"file": (name, data, "text/csv")},
            headers=SERVICE,
        )
        assert res.status_code == 200, res.text
        return str(res.json()["table"])

    def join(self, who: str, space_id: str) -> None:
        self.app.state.space_store.set_member(space_id, f"{who}@example.com", True)

    def sign_in(self, who: str) -> dict[str, str]:
        res = self.client.post(
            "/v1/auth/login", json={"email": f"{who}@example.com", "password": PASSWORD}
        )
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['token']}", **KEY}

    def restart(self) -> None:
        """A new process: nothing in memory but what Postgres or a file holds."""
        from dms_api.routes import create_docs
        from dms_core.studio_workflows import deck

        spaces, signed = self.app.state.space_store, getattr(self.app.state, "sign_store", None)
        self.client.__exit__(None, None, None)
        for memory in (create_docs._RUNS, create_docs._ORDER, deck._RUNS, deck._ORDER):
            memory.clear()
        _people()
        self.client = TestClient(create_app())
        self.client.__enter__()
        # These two live in Postgres on an install (tests/control_plane).
        self.app.state.space_store = spaces
        self.app.state.sign_store = signed

    def call(self, headers: dict[str, str], call: Call) -> Any:
        method, path, extra = call
        return self.client.request(method, path, headers=headers, **extra)


def _people() -> None:
    from dms_api.auth_sso import provision_tenant, provision_user, reset_for_tests

    reset_for_tests()
    tenant = get_settings().dms_tenant_id
    provision_tenant(tenant, "Alpha")
    for who, role in PEOPLE:
        provision_user(
            email=f"{who}@example.com", password=PASSWORD, role=role, tenant_id=tenant
        )


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Rig]:
    from dms_api.auth_sso import reset_for_tests
    from dms_api.tenant_scope import clear_for_tests
    from dms_core.signing.store import MemorySignStore

    for key in ("DATABASE_URL", "DMS_HARNESS_SEC", "DMS_CONNECT_AUTH", "DMS_CREATE_GRANTS"):
        monkeypatch.delenv(key, raising=False)
    lake = str(tmp_path / "lake.duckdb")
    for name, value in {
        "DMS_SSO": "1",
        "DMS_OV_SERVICE_TOKEN": SERVICE["Authorization"].split()[1],
        "DMS_ASK_MODE": "demo",
        "DMS_WAREHOUSE_DB": lake,
        "DMS_CREATE_WAREHOUSE": lake,
        "DMS_CREATE_STORE": str(tmp_path / "create"),
        **dict.fromkeys(
            (
                "DMS_CREATE",
                "DMS_CREATE_DOCS",
                "DMS_CREATE_APP",
                "DMS_CREATE_CONTEXT",
                "DMS_STUDIO_WORKFLOWS",
                "DMS_SIGN",
                "DMS_FEEDBACK_LOOP",
                "DMS_INSIGHT_PROOF",
                "DMS_ACTIONS",
            ),
            "1",
        ),
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    _people()
    create_app()  # imports every route module the flags mount, so the gate can be stubbed
    for name, module in list(sys.modules.items()):
        if name.startswith("dms_api.routes.") and hasattr(module, "compliance_gate"):
            monkeypatch.setattr(module, "compliance_gate", _allow)
    made = Rig()
    made.app.state.sign_store = MemorySignStore()
    try:
        yield made
    finally:
        made.client.__exit__(None, None, None)
        clear_for_tests()
        reset_for_tests()
        get_settings.cache_clear()


# --- one draft of each kind, made by Maya in Payroll ------------------------------


def _session(rig: Rig, headers: dict[str, str]) -> str:
    res = rig.client.post(
        "/v1/studio/create/sessions",
        json={"space_id": rig.payroll, "kind": "doc", "goal": "Pay", "audience": "Board"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    return str(res.json()["session_id"])


def _app(rig: Rig, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> str:
    """The stored record a generate writes. The model call itself is stubbed."""
    from dms_core.create_app.harness import save_app, store_dir, token_hash

    app_id = "a" * 32

    def generate(**kwargs: Any) -> dict[str, Any]:
        save_app(
            {
                "app_id": app_id,
                "space_id": kwargs["space_id"],
                "actor": kwargs["actor"],
                "grants": [rig.salary, rig.stock],
                "bundle": {"name": "Pay app", "actions": []},
                "ok": True,
                "code": "ok",
                "token_hash": token_hash("app-token"),
            }
        )
        page = store_dir() / app_id / "src"
        page.mkdir(parents=True)
        (page / "index.html").write_text("<h1>Pay app</h1>", encoding="utf-8")
        return {"app_id": app_id}

    monkeypatch.setattr("dms_api.routes.studio_apps.create_app_generate", generate)
    res = rig.client.post(
        "/v1/studio/apps", json={"space_id": rig.payroll, "goal": "Pay"}, headers=headers
    )
    assert res.status_code == 200, res.text
    return app_id


def _doc(rig: Rig, headers: dict[str, str]) -> str:
    answers = [
        {"question": "Pay?", "text": "Ada 91234", "space_id": rig.payroll, "rows": [{"n": 1}]}
    ]
    res = rig.client.post("/v1/create-docs/runs", json={"answers": answers}, headers=headers)
    assert res.status_code == 200, res.text
    return str(res.json()["run_id"])


def _deck(rig: Rig, headers: dict[str, str]) -> str:
    res = rig.client.post(
        "/v1/studio/create/docs/runs",
        json={
            "space_id": rig.payroll,
            "generate": False,
            "answers": [
                {
                    "question": "Pay?",
                    "text": "Pay by name",
                    "sql": f"SELECT name, salary FROM {rig.salary}",
                    "rows": [{"name": "Ada", "salary": 91234}, {"name": "Grace", "salary": 95678}],
                }
            ],
        },
        headers=headers,
    )
    assert res.status_code == 200, res.text
    return str(res.json()["run_id"])


def _envelope(rig: Rig, headers: dict[str, str]) -> dict[str, str]:
    made = rig.client.post(
        "/v1/sign/envelopes",
        json={"title": "Pay letter", "body": "Ada 91234", "space_id": rig.payroll},
        headers=headers,
    )
    assert made.status_code == 200, made.text
    ids = {k: str(made.json()[k]) for k in ("document_id", "envelope_id")}
    signer = rig.client.post(
        f"/v1/sign/envelopes/{ids['envelope_id']}/signers",
        json={"email": "x@example.com", "auth_method": "email_otp", "position": 1},
        headers=headers,
    )
    assert signer.status_code == 200, signer.text
    shared = rig.client.post(
        f"/v1/sign/documents/{ids['document_id']}/disclose", json={}, headers=headers
    )
    assert shared.status_code == 200, shared.text
    return {
        **ids,
        "signer_id": signer.json()["signer_id"],
        "disclosure_id": shared.json()["disclosure_id"],
        "share": shared.json()["token"],
    }


def _session_calls(i: str) -> list[Call]:
    at = f"/v1/studio/create/sessions/{i}"
    return [
        ("GET", at, {}),
        ("POST", f"{at}/generate", {"json": {}}),
        ("POST", f"{at}/run", {}),
        ("POST", f"{at}/edit", {"json": {"section_id": "s", "instruction": "shorter"}}),
        ("POST", f"{at}/restore", {"json": {"version_id": 1}}),
        ("POST", f"{at}/confirm", {}),
    ]


def _app_calls(i: str) -> list[Call]:
    at, act = f"/v1/studio/apps/{i}", {"json": {"action_id": "x"}}
    token = {"X-DMS-App-Token": "app-token"}
    return [
        ("GET", at, {}),
        ("GET", f"{at}/preview", {}),
        ("POST", f"{at}/publish", {}),
        ("POST", f"{at}/query", {"json": {"sql": "SELECT 1"}, "extra": token}),
        ("POST", f"{at}/actions/dry-run", act),
        ("POST", f"{at}/actions/confirm", act),
        ("POST", f"{at}/chain", {"json": {"kind": "doc", "goal": "x"}}),
    ]


def _doc_calls(i: str) -> list[Call]:
    at = f"/v1/create-docs/runs/{i}"
    return [
        ("POST", f"{at}/generate", {"json": {}}),
        ("POST", f"{at}/edit", {"json": {"target": "s", "instruction": "shorter"}}),
    ]


def _deck_calls(i: str) -> list[Call]:
    return [("GET", f"/v1/studio/workflows/decks/{i}/{k}", {}) for k in ("pptx", "pdf", "web")]


def _sign_calls(ids: dict[str, str]) -> list[Call]:
    sign = {
        "json": {
            "signer_id": ids["signer_id"],
            "token": "t",
            "otp": "1",
            "consent_text": "I agree",
            "intent": "I agree",
            "capture": {"kind": "typed", "text": "X"},
        }
    }
    doc = f"/v1/sign/documents/{ids['document_id']}"
    env = f"/v1/sign/envelopes/{ids['envelope_id']}"
    signer = {"email": "y@example.com", "auth_method": "email_otp", "position": 2}
    return [
        ("GET", f"{doc}/file", {}),
        ("GET", f"{doc}/audit", {}),
        ("POST", f"{doc}/disclose", {"json": {}}),
        ("POST", f"{env}/signers", {"json": signer}),
        ("POST", f"{env}/sign", sign),
        ("POST", "/v1/sign/links/tok/sign", sign),
        ("GET", f"/v1/sign/disclosures/{ids['disclosure_id']}/access", {}),
        ("POST", f"/v1/sign/disclosures/{ids['disclosure_id']}/revoke", {}),
        ("GET", f"/v1/sign/share/{ids['share']}", {}),
    ]


def _same_as_unknown(rig: Rig, who: str, real: list[Call], unknown: list[Call]) -> None:
    headers = rig.sign_in(who)
    for one, other in zip(real, unknown, strict=True):
        answers = []
        for method, path, extra in (one, other):
            sent = dict(extra)
            more = sent.pop("extra", {})
            answers.append(
                rig.client.request(method, path, headers={**headers, **more}, **sent)
            )
        held, gone = answers
        assert held.status_code == 404, f"{one[:2]}: {held.status_code} {held.text}"
        assert (held.status_code, held.content) == (gone.status_code, gone.content), one[:2]


def test_a_person_of_another_space_gets_the_unknown_id_answer_everywhere(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    maya = rig.sign_in("maya")
    ids = _envelope(rig, maya)
    gone = dict.fromkeys(ids, NO_UUID)
    pairs = [
        (_session_calls(_session(rig, maya)), _session_calls(UNKNOWN)),
        (_app_calls(_app(rig, maya, monkeypatch)), _app_calls(UNKNOWN)),
        (_doc_calls(_doc(rig, maya)), _doc_calls(UNKNOWN)),
        (_deck_calls(_deck(rig, maya)), _deck_calls(UNKNOWN)),
        (_sign_calls(ids), _sign_calls(gone)),
    ]
    for real, unknown in pairs:
        _same_as_unknown(rig, "stu", real, unknown)
    rig.restart()
    for real, unknown in pairs:
        _same_as_unknown(rig, "stu", real, unknown)

    # And still open to the people it belongs to, the same day after the restart.
    for who in ("maya", "sam", "vic"):
        headers = rig.sign_in(who)
        for real, _ in (pairs[0], pairs[1], pairs[3], pairs[4]):
            res = rig.call(headers, real[0])
            assert res.status_code == 200, f"{who} {real[0][:2]}: {res.text}"
    docs = rig.call(rig.sign_in("maya"), pairs[2][0][1])
    assert docs.json()["detail"] == "generate_first", "the document run outlived the restart"


def test_changing_is_for_the_maker_or_a_steward(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Today only a steward may post here at all, so that check is lifted to reach this one."""
    monkeypatch.setattr("dms_api.auth_sso.role_allows", lambda *_: True)
    ana = rig.sign_in("ana")
    ids = _envelope(rig, ana)
    calls = [
        _session_calls(_session(rig, ana))[5],
        _app_calls(_app(rig, ana, monkeypatch))[2],
        _doc_calls(_doc(rig, ana))[1],
        _sign_calls(ids)[2],
    ]
    rig.restart()
    for who, may in (("ana", True), ("sam", True), ("ben", False)):
        headers = rig.sign_in(who)
        for call in calls:
            res = rig.call(headers, call)
            assert ("maker_only" in res.text) is not may, f"{who} {call[:2]}: {res.text}"
            assert (res.status_code == 403) is not may, f"{who} {call[:2]}: {res.text}"
    assert rig.call(rig.sign_in("ben"), _session_calls(UNKNOWN)[0]).status_code == 404


def test_a_draft_with_no_space_on_record_stays_closed(rig: Rig, tmp_path: Path) -> None:
    maya = rig.sign_in("maya")
    draft = _session(rig, maya)
    path = tmp_path / "create" / f"{draft}.json"
    held = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**held, "space_id": ""}), encoding="utf-8")
    _same_as_unknown(rig, "maya", _session_calls(draft), _session_calls(UNKNOWN))
    # Signed before Spaces were recorded: the row has neither field.
    ids = _envelope(rig, maya)
    for row in rig.app.state.sign_store.documents.values():
        row.pop("space_id")
        row.pop("maker")
    _same_as_unknown(rig, "maya", _sign_calls(ids), _sign_calls(dict.fromkeys(ids, NO_UUID)))


def test_a_draft_names_its_maker_and_cannot_be_made_in_another_space(rig: Rig) -> None:
    from dms_core.signing.store import document_owner
    from dms_executor.create_surface import draft_owner

    maya, stu = rig.sign_in("maya"), rig.sign_in("stu")
    assert draft_owner(_session(rig, maya)) == (rig.payroll, "maya@example.com")
    ids = _envelope(rig, maya)
    assert document_owner(
        rig.app.state.sign_store, get_settings().dms_tenant_id, document_id=ids["document_id"]
    ) == (rig.payroll, "maya@example.com")
    trail = rig.client.get(f"/v1/sign/documents/{ids['document_id']}/audit", headers=maya).json()
    assert {e["identity"] for e in trail["events"]} == {"maya@example.com"}

    body = {"space_id": rig.payroll, "goal": "x"}
    mixed = [{"question": "a", "space_id": rig.stores}, {"question": "b", "space_id": rig.payroll}]
    for path, sent in (
        ("/v1/studio/create/sessions", {**body, "kind": "doc", "audience": "x"}),
        ("/v1/studio/apps", body),
        ("/v1/studio/apps/from-answer", {**body, "kind": "doc", "source_ref": "a", "grants": []}),
        ("/v1/create-docs/runs", {"answers": [{"question": "x", "space_id": rig.payroll}]}),
        ("/v1/create-docs/runs", {"answers": mixed}),
        ("/v1/create-docs/runs", {"answers": [{"question": "x"}]}),
        ("/v1/studio/create/docs/runs", {"space_id": rig.payroll, "answers": []}),
        ("/v1/sign/envelopes", {"title": "x", "space_id": rig.payroll}),
        ("/v1/sign/drafts", {"title": "x", "space_id": rig.payroll}),
    ):
        assert rig.client.post(path, json=sent, headers=stu).status_code == 404, path


def test_a_draft_reads_only_the_tables_of_its_space(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator's list covers the whole install. A person gets their Space's part."""
    from dms_core.create_app.harness import CreateAppProblem
    from dms_core.request_owner import bind_space_check, reset_space_check
    from dms_executor import create_app_run

    finance = "cccccccc-cccc-cccc-cccc-cccccccccccc"  # holds suppliers, never shipments
    monkeypatch.setenv("DMS_CREATE_GRANTS", "shipments,suppliers")
    rig.join("maya", finance)
    made = rig.client.post(
        "/v1/studio/create/sessions",
        json={"space_id": finance, "kind": "doc", "goal": "x", "audience": "y"},
        headers=rig.sign_in("maya"),
    )
    assert made.status_code == 200, made.text
    assert [row["name"] for row in made.json()["catalog"]] == ["suppliers"]

    ran: list[set[str]] = []
    record = {"space_id": finance, "grants": ["shipments", "suppliers"], "token_hash": ""}
    monkeypatch.setattr(create_app_run, "load_app", lambda _id: record)
    monkeypatch.setattr(create_app_run, "token_matches", lambda *_: True)
    monkeypatch.setattr(
        create_app_run, "governed_query", lambda _sql, *, grants: ran.append(set(grants))
    )
    bound = bind_space_check(lambda space: space == finance)
    try:
        create_app_run.query_app(app_id="a", sql="SELECT 1", presented="t")
        with pytest.raises(CreateAppProblem, match="grants_required"):
            create_app_run.generate_app(
                space_id=rig.payroll, goal="x", actor="maya@example.com", api_key="ov_x"
            )
    finally:
        reset_space_check(bound)
    assert ran == [{"suppliers"}]


def test_saved_context_stays_in_its_space(rig: Rig) -> None:
    rig.join("maya", rig.stores)
    maya, stu = rig.sign_in("maya"), rig.sign_in("stu")
    base = "/v1/studio/create/context"
    chat = {"title": "Pay", "summary": "Ada 91234", "space_id": rig.payroll}
    saved = rig.client.post(f"{base}/chats", json=chat, headers=maya)
    assert saved.status_code == 200, saved.text
    item = saved.json()["id"]
    shared = rig.client.post(
        f"{base}/chat/{item}/share", json={"share_with": "stu@example.com"}, headers=maya
    )
    assert shared.status_code == 200, shared.text
    assert "91234" in rig.client.get(base, headers=maya).text
    assert rig.client.get(base, headers=stu).json() == {"chats": [], "projects": []}
    # Maya is in both Spaces. A draft in Stores is read by all of Stores.
    draft = {
        "space_id": rig.stores,
        "kind": "doc",
        "goal": "x",
        "audience": "y",
        "context": {"chat_ids": [item]},
    }
    mixed = rig.client.post("/v1/studio/create/sessions", json=draft, headers=maya)
    assert (mixed.status_code, mixed.json()["detail"]) == (403, "context_forbidden")


def test_verify_names_a_document_only_to_its_space(rig: Rig) -> None:
    import base64

    maya, stu = rig.sign_in("maya"), rig.sign_in("stu")
    ids = _envelope(rig, maya)
    pdf = rig.client.get(f"/v1/sign/documents/{ids['document_id']}/file", headers=maya).content
    body = {"pdf_b64": base64.b64encode(pdf).decode("ascii")}
    seen = [rig.client.post("/v1/sign/verify", json=body, headers=h).json() for h in (maya, stu)]
    assert [s["document_id"] for s in seen] == [ids["document_id"], None]


# --- steward work by id -----------------------------------------------------------


def test_feedback_is_seen_and_approved_only_in_its_space(rig: Rig) -> None:
    from dms_executor import feedback_loop

    feedback_loop._reset()
    maya, stu, vic = rig.sign_in("maya"), rig.sign_in("stu"), rig.sign_in("vic")
    sql = f"SELECT name FROM {rig.salary}"
    queued = rig.client.post(
        "/v1/feedback/review",
        json={"space_id": rig.payroll, "question": "secret-pay-question", "sql": sql},
        headers=maya,
    )
    assert queued.status_code == 200, queued.text
    report = {"space_id": rig.payroll, "question": "secret-pay-question", "note": "wrong"}
    assert rig.client.post("/v1/feedback/report", json=report, headers=maya).status_code == 200
    runs = [f"/v1/runs?space_id={s}" for s in (rig.payroll, rig.stores)]
    for path, mine in (("/v1/feedback/reviews", maya), ("/v1/feedback/audit", maya)):
        assert "secret-pay-question" in rig.client.get(path, headers=mine).text, path
        assert "secret-pay-question" not in rig.client.get(path, headers=stu).text, path
    assert "secret-pay-question" in rig.client.get(runs[0], headers=maya).text
    assert "secret-pay-question" not in rig.client.get(runs[1], headers=stu).text
    assert rig.client.get("/v1/feedback/reviews", headers=vic).status_code == 403

    def approve(i: str) -> list[Call]:
        return [("POST", f"/v1/feedback/reviews/{i}/approve", {})]

    _same_as_unknown(rig, "stu", approve(queued.json()["id"]), approve("fbr_none"))
    assert rig.call(maya, approve(queued.json()["id"])[0]).status_code != 404


def test_pins_and_decisions_resolve_to_their_space_first(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "dms_api.wiring.pin_owner_space",
        lambda _ask, *, token=None, asset_id=None: rig.payroll
        if "real" in (token, asset_id)
        else None,
    )
    monkeypatch.setattr(
        "dms_api.routes.actions._peek_decision",
        lambda _settings, i: {"space_id": rig.payroll} if i == "real" else None,
    )

    def calls(i: str) -> list[Call]:
        pins = "/v1/insight-proof/pins"
        return [
            ("POST", f"{pins}/confirm", {"json": {"token": i}}),
            ("POST", f"{pins}/{i}/replay", {}),
            ("POST", f"{pins}/{i}/revoke", {}),
            ("POST", f"/v1/amend/actions/decisions/{i}/revert", {"json": {}}),
        ]

    _same_as_unknown(rig, "stu", calls("real"), calls("other"))
    maya = rig.sign_in("maya")
    for call in calls("real"):
        res = rig.call(maya, call)
        assert res.status_code != 404, f"{call[:2]}: {res.text}"
