"""SPACE-ACCESS-01 (dms#268, dms#287): a signed-in person reaches only their own Spaces.

With ``DMS_SSO=1`` the login said who a person is and nothing asked which Spaces
they belong to. Pinned here, on the response a person receives:

- rows, asks, exports, lists and changes of a Space need membership of it;
- an id that only leads to a Space (an answer, a drill-through token, a stored
  result, a proposal, a card) is resolved to that Space first;
- "not a member" and "no such Space" are one answer, byte for byte;
- every route has a stated rule, and a route without one is closed to people.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_api.settings import get_settings
from fastapi.testclient import TestClient

PASSWORD = "correct-horse-12"
SERVICE = {"Authorization": "Bearer space-access-service-bearer"}
SALARY = b"name,salary\nAda,91234\nGrace,95678\n"
STOCK = b"sku,qty\nA-1,7\nB-2,9\n"
SECRETS = ("91234", "95678", "Payroll")


def _allow(*, action: str, **_: Any) -> ComplianceDecision:
    return ComplianceDecision(allowed=True, reason="test_allow", action=action)


class Rig:
    """One company, two Spaces: Payroll and Stores. Nobody is a member yet."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.payroll = self._space("Payroll")
        self.stores = self._space("Stores")
        self.salary_table = self._land(self.payroll, "salary.csv", SALARY)
        self.stock_table = self._land(self.stores, "stock.csv", STOCK)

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

    def join(self, who: str, space_id: str, member: bool = True) -> None:
        res = self.client.post(
            "/v1/space-members",
            json={"space_id": space_id, "email": f"{who}@example.com", "member": member},
            headers=SERVICE,
        )
        assert res.status_code == 200, res.text

    def sign_in(self, who: str) -> dict[str, str]:
        res = self.client.post(
            "/v1/auth/login", json={"email": f"{who}@example.com", "password": PASSWORD}
        )
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['token']}"}


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Rig]:
    from dms_api.auth_sso import provision_tenant, provision_user, reset_for_tests
    from dms_api.tenant_scope import clear_for_tests

    for key in ("DATABASE_URL", "DMS_HARNESS_SEC", "DMS_CONNECT_AUTH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", SERVICE["Authorization"].split()[1])
    monkeypatch.setenv("DMS_ASK_MODE", "demo")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "lake.duckdb"))
    monkeypatch.setenv("DMS_RESULT_STORE", str(tmp_path / "results"))
    get_settings.cache_clear()
    import sys

    for name, module in list(sys.modules.items()):
        if name.startswith("dms_api.routes.") and hasattr(module, "compliance_gate"):
            monkeypatch.setattr(module, "compliance_gate", _allow)
    reset_for_tests()
    tenant = get_settings().dms_tenant_id
    provision_tenant(tenant, "Alpha")
    for who, role in (
        ("vic", "viewer"),
        ("ana", "analyst"),
        ("stu", "steward"),
        ("ada", "admin"),
    ):
        provision_user(
            email=f"{who}@example.com", password=PASSWORD, role=role, tenant_id=tenant
        )
    try:
        with TestClient(create_app()) as client:
            yield Rig(client)
    finally:
        clear_for_tests()
        reset_for_tests()
        get_settings.cache_clear()


def test_a_viewer_cannot_read_rows_of_a_space_they_are_not_in(rig: Rig) -> None:
    """The reported gap: any signed-in viewer could page another Space's rows."""
    vic = rig.sign_in("vic")
    for params in ({"space_id": rig.payroll}, {}):
        res = rig.client.get(
            f"/v1/library/bronze/{rig.salary_table}/preview", params=params, headers=vic
        )
        assert res.status_code in {403, 404, 422}, res.text
        assert not any(secret in res.text for secret in SECRETS), res.text


def test_not_a_member_and_no_such_space_are_one_answer(rig: Rig) -> None:
    """Every route kind, as a steward (who may change things) and a member of Stores."""
    rig.join("stu", rig.stores)
    stu = rig.sign_in("stu")
    nobody = "99999999-9999-4999-8999-999999999999"

    def calls(space: str) -> list[tuple[str, str, dict[str, Any]]]:
        q = {"params": {"space_id": space}}
        table = rig.salary_table
        return [
            ("GET", f"/v1/spaces/{space}", {}),
            ("GET", f"/v1/spaces/{space}/sources", {}),
            ("GET", f"/v1/spaces/{space}/ontology", {}),
            ("GET", f"/v1/spaces/{space}/people-map", {}),
            ("POST", f"/v1/spaces/{space}/inplace-query", {"json": {"sql": "SELECT 1"}}),
            ("GET", f"/v1/library/bronze/{table}/preview", q),
            ("GET", "/v1/library/warehouse/transactions/preview", q),
            ("GET", "/v1/library/tree", q),
            ("GET", "/v1/library/sources", q),
            ("GET", "/v1/library/data-map", q),
            ("GET", "/v1/library/warehouse/tables", q),
            ("GET", "/v1/library/chunks/search", {"params": {"space_id": space, "q": "pay"}}),
            ("GET", "/v1/studio/bronze", q),
            ("GET", "/v1/studio/chunks", q),
            ("GET", "/v1/studio/verified-queries", q),
            ("GET", "/v1/ontology", q),
            ("GET", "/v1/ontology/objects", q),
            ("GET", "/v1/ontology/review", q),
            ("GET", "/v1/runs", q),
            ("GET", "/v1/amend/proposals", q),
            ("POST", "/v1/amend/proposals", {"json": {"space_id": space}}),
            ("POST", "/v1/chat/ask", {"json": {"question": "Pay?", "space_id": space}}),
            ("POST", "/v1/chat/export.xlsx", {"json": {"envelope": {"space_id": space}}}),
            ("POST", "/v1/chat/export.bi", {"json": {"envelope": {"space_id": space}}}),
            (
                "POST",
                "/v1/studio/ingest",
                {"data": {"space_id": space}, "files": {"file": ("a.csv", STOCK, "text/csv")}},
            ),
            (
                "POST",
                "/v1/studio/verified-queries",
                {"json": {"space_id": space, "question": "q", "sql": "SELECT 1"}},
            ),
            (
                "POST",
                "/v1/space-members",
                {"json": {"space_id": space, "email": "stu@example.com", "member": True}},
            ),
        ]

    for theirs, unknown in zip(calls(rig.payroll), calls(nobody), strict=True):
        method, path, extra = theirs
        held = rig.client.request(method, path, headers=stu, **extra)
        gone = rig.client.request(unknown[0], unknown[1], headers=stu, **unknown[2])
        assert held.status_code == 404, f"{method} {path}: {held.status_code} {held.text}"
        assert (held.status_code, held.content) == (gone.status_code, gone.content), path
        assert not any(secret in held.text for secret in SECRETS), path


def test_no_space_is_not_every_space(rig: Rig) -> None:
    """The company-wide scope holds each Space's tables, so a person has to pick one."""
    rig.join("ana", rig.stores)
    ana = rig.sign_in("ana")
    for path in (
        f"/v1/library/bronze/{rig.salary_table}/preview",
        "/v1/library/tree",
        "/v1/library/sources",
        "/v1/library/data-map",
        "/v1/library/warehouse/tables",
        "/v1/studio/bronze",
        "/v1/runs",
    ):
        res = rig.client.get(path, headers=ana)
        assert res.status_code == 422, f"{path}: {res.text}"
        assert res.json()["detail"]["code"] == "space_required"
    ask = rig.client.post("/v1/chat/ask", json={"question": "What is pay?"}, headers=ana)
    assert ask.json()["detail"]["code"] == "space_required"
    onto = rig.client.get("/v1/ontology", headers=ana)
    assert onto.json()["reason"] == "space_required"


def test_a_member_still_works_in_their_space(rig: Rig) -> None:
    rig.join("stu", rig.stores)
    stu = rig.sign_in("stu")
    page = rig.client.get(
        f"/v1/library/bronze/{rig.stock_table}/preview",
        params={"space_id": rig.stores},
        headers=stu,
    )
    assert page.status_code == 200, page.text
    assert [r["qty"] for r in page.json()["rows"]] == [7, 9]
    # Their own Space does not open a table of another one.
    other = rig.client.get(
        f"/v1/library/bronze/{rig.salary_table}/preview",
        params={"space_id": rig.stores},
        headers=stu,
    )
    assert other.status_code == 403
    assert not any(secret in other.text for secret in SECRETS)
    landed = rig.client.post(
        "/v1/studio/ingest",
        data={"space_id": rig.stores},
        files={"file": ("more.csv", STOCK, "text/csv")},
        headers=stu,
    )
    assert landed.status_code == 200, landed.text


def test_the_space_list_names_only_your_spaces(rig: Rig) -> None:
    rig.join("vic", rig.stores)
    for who, want in (("vic", ["Stores"]), ("ana", []), ("ada", [])):
        res = rig.client.get("/v1/spaces", headers=rig.sign_in(who))
        assert [s["name"] for s in res.json()["spaces"]] == want, who


def test_a_space_named_twice_cannot_hide_the_one_that_is_read(rig: Rig) -> None:
    """The check reads the request the way the route does."""
    rig.join("stu", rig.stores)
    stu = rig.sign_in("stu")
    mine, theirs = rig.stores, rig.payroll
    preview = f"/v1/library/bronze/{rig.salary_table}/preview"
    tries = [
        rig.client.get(f"{preview}?space_id={mine}&space_id={theirs}", headers=stu),
        rig.client.get(f"{preview}?space_id={theirs}&space_id={mine}", headers=stu),
        rig.client.get(f"{preview}?space_id=%20{theirs}", headers=stu),
        rig.client.get(f"{preview}?space_id={theirs.upper()}", headers=stu),
        rig.client.post(
            f"/v1/chat/ask?space_id={mine}",
            content=f'{{"question":"Pay?","space_id":"{theirs}"}}',
            headers={**stu, "Content-Type": "application/json; x=form"},
        ),
        rig.client.post(
            f"/v1/chat/ask?space_id={mine}",
            content=f'{{"question":"Pay?","space_id":"{theirs}"}}',
            headers={**stu, "Content-Type": "multipart/form-data"},
        ),
        rig.client.post(f"/v1/chat/ask?space_id={mine}", json={"question": "Pay?"}, headers=stu),
        rig.client.post(
            "/v1/studio/ingest",
            files=[
                ("space_id", (None, mine)),
                ("space_id", (None, theirs)),
                ("file", ("a.csv", STOCK, "text/csv")),
            ],
            headers=stu,
        ),
    ]
    for i, res in enumerate(tries):
        assert res.status_code in {400, 404, 422}, f"{i}: {res.status_code} {res.text}"
        assert not any(secret in res.text for secret in SECRETS)


# --- ids an answer hands out -----------------------------------------------------


def _answering(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> str:
    """The ask service answers with a real stored result and a drill-through token."""
    from dms_executor.result_store import store_rows

    stored = store_rows(["name", "salary"], [["Ada", 91234]], sql="SELECT 1")

    def demo_ask(question: str, *, space_id: str | None = None, **_: Any) -> dict[str, Any]:
        return {
            "answer_id": "ans_1",
            "ask_mode": "live",
            "space_id": space_id,
            "text": question,
            "drillthrough_token": "dtinplace_unit",
            "result": stored.public(),
        }

    service = rig.client.app.state.ask_service  # type: ignore[attr-defined]
    monkeypatch.setattr(service, "demo_ask", demo_ask)
    monkeypatch.setattr(
        service, "offer_reconfirm", lambda env, **_: env, raising=False
    )
    monkeypatch.setattr(
        "dms_api.wiring.inplace_drillthrough", lambda token: {"rows": [{"salary": 91234}]}
    )
    return stored.result_id


def test_result_and_drillthrough_ids_open_only_for_the_member_who_asked(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    result_id = _answering(rig, monkeypatch)
    rig.join("ana", rig.payroll)
    rig.join("stu", rig.stores)
    ana, stu = rig.sign_in("ana"), rig.sign_in("stu")
    drill = {"token": "dtinplace_unit"}

    # Before any answer handed them out, the ids open nothing.
    assert rig.client.get(f"/v1/results/{result_id}", headers=ana).status_code == 404

    asked = rig.client.post(
        "/v1/chat/ask", json={"question": "Pay?", "space_id": rig.payroll}, headers=ana
    )
    assert asked.status_code == 200, asked.text
    for path in (f"/v1/results/{result_id}", f"/v1/results/{result_id}/download?format=csv"):
        assert "91234" in rig.client.get(path, headers=ana).text
        held, gone = (
            rig.client.get(path.replace(result_id, i), headers=stu) for i in (result_id, "resabc")
        )
        assert held.status_code == 404
        assert held.content == gone.content
    assert "91234" in rig.client.post("/v1/chat/drillthrough", json=drill, headers=ana).text
    held, gone = (
        rig.client.post("/v1/chat/drillthrough", json={"token": t}, headers=stu)
        for t in ("dtinplace_unit", "dtinplace_other")
    )
    assert held.status_code == 404
    assert held.content == gone.content

    # Taken out of the Space, the person's old ids close too, at once.
    rig.join("ana", rig.payroll, member=False)
    assert rig.client.get(f"/v1/results/{result_id}", headers=ana).status_code == 404
    assert rig.client.post("/v1/chat/drillthrough", json=drill, headers=ana).status_code == 404


def test_a_card_closes_when_its_owner_leaves_the_space(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The card store hides another person's card. Membership is asked again on use."""
    service = rig.client.app.state.ask_service  # type: ignore[attr-defined]
    card = {"space_id": rig.payroll, "question": "Pay?"}
    ran: list[str] = []
    monkeypatch.setattr(service, "reconfirm_pending", lambda token: card)
    monkeypatch.setattr(service, "clarify_pending", lambda clarify_id: card)
    monkeypatch.setattr(service, "confirm_reconfirm", lambda *a: ran.append("confirm"))
    monkeypatch.setattr(service, "clarify_pick", lambda *a, **k: ran.append("pick"))
    ana = rig.sign_in("ana")
    yes = rig.client.post(
        "/v1/chat/ask/confirm", json={"token": "t", "yes": True}, headers=ana
    )
    pick = rig.client.post(
        "/v1/chat/clarify/pick", json={"clarify_id": "c", "reading_id": "r1"}, headers=ana
    )
    assert (yes.status_code, yes.json()["detail"]["code"]) == (404, "reconfirm_unknown")
    assert (pick.status_code, pick.json()["detail"]["code"]) == (404, "clarify_unknown")
    assert ran == []


def test_the_audit_export_holds_only_your_spaces(rig: Rig) -> None:
    from datetime import UTC, datetime

    from dms_core.control_plane.ask_audit import AskAuditRecord

    store = rig.client.app.state.ask_audit_store  # type: ignore[attr-defined]
    for space, question in ((rig.payroll, "secret-pay-question"), (rig.stores, "stock-question")):
        store.record(
            AskAuditRecord(
                ask_id=f"ask-{question}",
                asked_at=datetime.now(UTC),
                actor="someone",
                actor_kind="person",
                space_id=space,
                question=question,
                executed_sql="select 1",
                tables_read=(),
                badge="abstain",
                badge_level="",
                abstain_reason="",
                row_count=0,
                cortex_entry_id="",
                ask_mode="live",
            )
        )
    rig.join("vic", rig.stores)
    mine = rig.client.get("/v1/audit/export", headers=rig.sign_in("vic")).text
    assert "stock-question" in mine
    assert "secret-pay-question" not in mine
    assert "secret-pay-question" in rig.client.get("/v1/audit/export", headers=SERVICE).text


# --- who may change membership ---------------------------------------------------


def _set(rig: Rig, headers: dict[str, str], space: str, who: str, member: bool = True) -> Any:
    return rig.client.post(
        "/v1/space-members",
        json={"space_id": space, "email": f"{who}@example.com", "member": member},
        headers=headers,
    )


def test_an_admin_lets_people_in_but_reads_rows_only_as_a_member(rig: Rig) -> None:
    ada = rig.sign_in("ada")
    preview = f"/v1/library/bronze/{rig.salary_table}/preview"
    params = {"space_id": rig.payroll}
    assert rig.client.get(preview, params=params, headers=ada).status_code == 404

    seen = rig.client.get("/v1/space-members", headers=ada).json()["spaces"]
    assert {"Payroll", "Stores"} <= {s["name"] for s in seen}
    assert _set(rig, ada, rig.payroll, "vic").json()["members"] == ["vic@example.com"]
    vic = rig.sign_in("vic")
    assert "91234" in rig.client.get(preview, params=params, headers=vic).text
    assert rig.client.get(preview, params=params, headers=ada).status_code == 404

    assert _set(rig, ada, rig.payroll, "vic", member=False).json()["members"] == []
    assert rig.client.get(preview, params=params, headers=vic).status_code == 404


def test_a_steward_manages_only_the_spaces_they_belong_to(rig: Rig) -> None:
    rig.join("stu", rig.stores)
    stu, ana = rig.sign_in("stu"), rig.sign_in("ana")
    assert _set(rig, stu, rig.payroll, "stu").status_code == 404
    assert _set(rig, stu, rig.stores, "ana").status_code == 200
    assert _set(rig, ana, rig.stores, "vic").status_code == 403
    listed = rig.client.get("/v1/space-members", headers=stu).json()["spaces"]
    assert [s["name"] for s in listed] == ["Stores"]


def test_the_maker_of_a_space_is_its_only_member(rig: Rig) -> None:
    stu = rig.sign_in("stu")
    made = rig.client.post("/v1/spaces", json={"name": "Mine"}, headers=stu)
    assert made.status_code == 201, made.text
    space = made.json()["space"]["id"]
    assert rig.client.get(f"/v1/spaces/{space}", headers=stu).status_code == 200
    assert rig.client.get(f"/v1/spaces/{space}", headers=rig.sign_in("ada")).status_code == 404


def test_the_people_directory_makes_nobody_a_member(rig: Rig) -> None:
    """PEOPLE-MAP-GRANT-01: who works here is not a grant."""
    res = rig.client.post(
        f"/v1/spaces/{rig.payroll}/people",
        json={
            "person_id": "vic@example.com",
            "name": "Vic",
            "job_role": "Clerk",
            "team": "Pay",
            "location": "KL",
        },
        headers=SERVICE,
    )
    assert res.status_code == 201, res.text
    vic = rig.sign_in("vic")
    assert rig.client.get(f"/v1/spaces/{rig.payroll}", headers=vic).status_code == 404


# --- closed routes, the layer below, and who is not a person ----------------------


def test_a_known_gap_is_closed_to_people_and_open_to_the_service(rig: Rig) -> None:
    ada = rig.sign_in("ada")
    for method, path in (
        ("GET", "/v1/pipelines/receipts?target=gold.sales"),
        ("GET", "/v1/admin/overview"),
        ("GET", "/v1/ontology/data/diff"),
        ("POST", "/v1/library/reveal"),
        ("GET", "/mcp"),
    ):
        res = rig.client.request(method, path, headers=ada)
        assert res.status_code == 403, f"{path}: {res.text}"
        assert res.json()["detail"]["code"] == "not_open_to_people"
        kept = rig.client.request(method, path, headers=SERVICE)
        assert "not_open_to_people" not in kept.text, path


def test_the_executor_refuses_even_when_a_route_does_not_ask(rig: Rig) -> None:
    """The last check before a manifest: no membership, no table."""
    from dms_core.request_owner import bind_space_check, reset_space_check

    service = rig.client.app.state.ask_service  # type: ignore[attr-defined]
    assert service.grantable_tables(space_id=rig.payroll)
    bound = bind_space_check(lambda space: space == rig.stores)
    try:
        assert service.grantable_tables(space_id=rig.payroll) == []
        assert service.grantable_tables(space_id=None) == []
        assert service.grantable_tables(space_id=rig.stores)
        assert not service._session_store.is_space_member(rig.payroll, "anyone")
    finally:
        reset_space_check(bound)


def test_naming_another_spaces_table_grants_nothing(rig: Rig, tmp_path: Path) -> None:
    """A steward types table names into their own Space. Names are not grants."""
    rig.join("stu", rig.stores)
    stu = rig.sign_in("stu")
    base = f"/v1/spaces/{rig.stores}"
    bare = rig.salary_table.rsplit(".", 1)[-1]
    mapped = rig.client.post(
        f"{base}/data-sources",
        json={
            "source_id": "typed",
            "name": "Typed",
            "kind": "xlsx",
            "owner_person_id": "stu@example.com",
            "location": "KL",
            "tables": [rig.salary_table, bare, f"main.{bare}"],
        },
        headers=stu,
    )
    assert mapped.status_code == 201, mapped.text
    posing = rig.client.post(
        f"{base}/inplace-sources",
        json={
            "alias": "bronze",
            "name": "Posing as the lake",
            "kind": "postgresql",
            "host": "db.example.test",
            "database": "x",
            "tables": [bare, rig.salary_table],
            "verify_connection": False,
        },
        headers=stu,
    )
    assert posing.status_code == 201, posing.text

    def read(sql: str) -> Any:
        return rig.client.post(f"{base}/inplace-query", json={"sql": sql}, headers=stu)

    for name in (rig.salary_table, bare, f"main.{bare}"):
        res = read(f"SELECT * FROM {name}")
        assert res.status_code != 200, res.text
        assert not any(secret in res.text for secret in SECRETS)
    own = read(f"SELECT SUM(qty) AS total FROM {rig.stock_table}")
    assert own.status_code == 200, own.text
    assert own.json()["rows"] == [{"total": 16}]


def test_a_person_cannot_connect_the_server_file_that_holds_every_space(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.join("stu", rig.stores)
    stu = rig.sign_in("stu")
    lake = tmp_path / "lake.duckdb"
    (tmp_path / "ok").mkdir()
    (tmp_path / "ok" / "link.duckdb").symlink_to(lake)

    def connect(kind: str, database: str) -> Any:
        return rig.client.post(
            f"/v1/spaces/{rig.stores}/inplace-sources",
            json={"alias": "f", "name": "File", "kind": kind, "database": database},
            headers=stu,
        )

    for root in ("", str(tmp_path), str(tmp_path / "ok")):
        monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", root)
        for kind, path in (
            ("duckdb", str(lake)),
            ("duckdb", str(tmp_path / "ok" / "link.duckdb")),
            ("duckdb", f"{tmp_path}/ok/../lake.duckdb"),
            ("sqlite", f"{lake}.people_map.sqlite3"),
            ("duckdb", "lake.duckdb"),
        ):
            res = connect(kind, path)
            assert res.status_code == 403, f"{root} {path}: {res.text}"
            assert res.json()["detail"]["code"] == "source_file_not_allowed"


def test_the_tag_preview_shows_no_value_of_another_space(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    monkeypatch.setenv("DMS_ONTO_REVIEW_UI", "1")
    service = rig.client.app.state.ask_service  # type: ignore[attr-defined]
    monkeypatch.setattr(
        service,
        "non_personal_tag_check",
        lambda table, column: SimpleNamespace(ok=True, samples=(("91234",),)),
    )
    rig.join("stu", rig.stores)
    stu = rig.sign_in("stu")

    def preview(table: str) -> Any:
        return rig.client.get(
            "/v1/ontology/data/tags/non-personal/preview",
            params={"space_id": rig.stores, "table": table, "column": "c"},
            headers=stu,
        )

    for table in (rig.salary_table, rig.salary_table.rsplit(".", 1)[-1], "no_such_table"):
        res = preview(table)
        assert (res.status_code, res.json()["detail"]["code"]) == (409, "tag_unchecked")
        assert "91234" not in res.text
    assert preview(rig.stock_table).status_code == 200


def test_unreadable_membership_refuses(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.join("vic", rig.stores)
    vic = rig.sign_in("vic")

    def broken(*_: Any) -> bool:
        raise OSError("db down")

    monkeypatch.setattr(rig.client.app.state.space_store, "is_member", broken)  # type: ignore[attr-defined]
    res = rig.client.get(f"/v1/spaces/{rig.stores}", headers=vic)
    assert res.status_code == 503
    assert "db down" not in res.text


def test_an_unverified_provider_email_names_nobody() -> None:
    from dms_api.auth_sso import AuthError, _email_from_claims

    assert _email_from_claims({"email": "Ada@Example.com"}) == "ada@example.com"
    with pytest.raises(AuthError):
        _email_from_claims({"email": "ada@example.com", "email_verified": False})


def test_no_login_warns_when_it_is_not_local(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.auth_sso import NO_LOGIN_WARNING, open_to_the_network

    monkeypatch.delenv("DMS_SSO", raising=False)
    monkeypatch.delenv("UVICORN_HOST", raising=False)
    served = ["uvicorn", "dms_api.app:app", "--host"]
    assert open_to_the_network([*served, "0.0.0.0"])
    assert open_to_the_network(["uvicorn", "--host=192.168.1.5"])
    assert not open_to_the_network([*served, "127.0.0.1"])
    assert not open_to_the_network(["uvicorn", "dms_api.app:app"])
    monkeypatch.setenv("DMS_SSO", "1")
    assert not open_to_the_network([*served, "0.0.0.0"])
    assert "NO SIGN-IN" in NO_LOGIN_WARNING
