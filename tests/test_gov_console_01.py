"""DMS-GOV-01. The flag is the digit 1. Off, the ask and the upload are unchanged."""

from __future__ import annotations

from datetime import UTC, datetime

from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_api.gov_ov import set_reader
from dms_api.settings import get_settings
from dms_core.control_plane.ask_audit import AskAuditRecord
from dms_core.governance import enabled
from dms_core.governance.enforce import KeyCap, UsageEvent, UsageRead
from dms_core.governance.store import Assignment, Policy, get_store, reset_store
from fastapi.testclient import TestClient

_SECRET = "k7Qm" + "2Lp9VxR4"
_EMAIL = "ada.lovelace" + "@" + "example.com"


def _allow(**_kwargs: object) -> ComplianceDecision:
    return ComplianceDecision(True, "ok", "test")


def _password_line() -> bytes:
    return f"password = {_SECRET}\n".encode()


def _aws_line() -> str:
    return "AKIA" + "IOSFODNN7EXAMPLE"


def _pat() -> str:
    return "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


def setup_function() -> None:
    reset_store()
    set_reader(None)


def teardown_function() -> None:
    reset_store()
    set_reader(None)


def test_only_the_digit_one_enables_it(monkeypatch) -> None:
    for value in ("", "0", "true", "yes", "on", " 1 ", "1 "):
        monkeypatch.setenv("DMS_GOV_CONSOLE", value)
        assert enabled() is False
    monkeypatch.setenv("DMS_GOV_CONSOLE", "1")
    assert enabled() is True


def test_flag_off_mounts_no_gov_route_and_keeps_the_upload(monkeypatch) -> None:
    monkeypatch.delenv("DMS_GOV_CONSOLE", raising=False)
    app = create_app()
    paths = {getattr(route, "path", "") for route in app.routes}
    assert not any(path.startswith("/v1/gov") for path in paths)
    seen: dict[str, bytes] = {}

    def fake_batch(payloads, space_id=None):  # noqa: ANN001
        item = payloads[0][1]
        seen["data"] = item.read_bytes() if hasattr(item, "read_bytes") else item
        return {
            "files_seen": 1,
            "ingested": 1,
            "need_attention": 0,
            "files": [],
            "ingest_id": "i1",
        }

    monkeypatch.setattr("dms_api.routes.studio.compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.studio.batch_ingest", fake_batch)
    client = TestClient(app)
    response = client.post(
        "/v1/studio/ingest",
        files={"file": ("notes.csv", _password_line(), "text/csv")},
    )
    assert response.status_code == 200
    assert seen["data"] == _password_line()
    assert get_store().findings(get_settings().dms_tenant_id) == []


def test_flag_off_ask_ignores_a_budget(monkeypatch) -> None:
    monkeypatch.delenv("DMS_GOV_CONSOLE", raising=False)
    called = {"n": 0}

    def fake_answer(*_args, **_kwargs):  # noqa: ANN002
        called["n"] += 1
        return {"badge": "ABSTAIN", "abstained": True, "answer": "held", "rows": [], "values": []}

    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.chat._answer_ask", fake_answer)
    settings = get_settings()
    get_store().upsert_assignment(
        Assignment(
            settings.dms_tenant_id,
            settings.dms_actor_user_id,
            "",
            "member",
            daily_usd=0,
            monthly_usd=0,
            daily_tokens=0,
            monthly_tokens=0,
            allow_ask=False,
        )
    )
    client = TestClient(create_app())
    response = client.post("/v1/chat/ask", json={"question": "how many pallets"})
    assert response.status_code == 200
    assert called["n"] == 1


def _app_on(monkeypatch) -> TestClient:
    monkeypatch.setenv("DMS_GOV_CONSOLE", "1")
    return TestClient(create_app())


def _cap(monkeypatch, **caps: object) -> TestClient:
    client = _app_on(monkeypatch)
    settings = get_settings()
    get_store().upsert_assignment(
        Assignment(
            tenant_id=settings.dms_tenant_id,
            user_id=settings.dms_actor_user_id,
            email="",
            role="member",
            daily_usd=caps.get("daily_usd"),  # type: ignore[arg-type]
            monthly_usd=None,
            daily_tokens=caps.get("daily_tokens"),  # type: ignore[arg-type]
            monthly_tokens=None,
            allow_ask=bool(caps.get("allow_ask", True)),
        )
    )
    return client


def _read(events: tuple[UsageEvent, ...] = (), keys: tuple[KeyCap, ...] = ()) -> UsageRead:
    return UsageRead(ok=True, events=events, keys=keys)


def _event(*, tokens: int, cost: float | None) -> UsageEvent:
    return UsageEvent("evt-1", datetime.now(UTC), tokens, cost, "claude")


def test_budget_stops_the_ask_before_the_model(monkeypatch) -> None:
    called = {"n": 0}

    def fake_answer(*_args, **_kwargs):  # noqa: ANN002
        called["n"] += 1
        return {"badge": "ABSTAIN", "abstained": True, "answer": "held"}

    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.chat._answer_ask", fake_answer)
    set_reader(lambda _user, _since: _read((_event(tokens=20, cost=4.0),)))
    client = _cap(monkeypatch, daily_usd=1.0, daily_tokens=100)
    blocked = client.post("/v1/chat/ask", json={"question": "how many pallets"})
    assert blocked.status_code == 429
    assert blocked.json()["detail"]["code"] == "gov_budget"
    assert "budget" in blocked.json()["detail"]["message"]
    assert called["n"] == 0

    reset_store()
    under = UsageEvent("evt-2", datetime.now(UTC), 2, 0.1, "claude")
    set_reader(lambda _user, _since: _read((under,)))
    client = _cap(monkeypatch, daily_usd=1.0, daily_tokens=100)
    allowed = client.post("/v1/chat/ask", json={"question": "how many pallets"})
    assert allowed.status_code == 200
    assert called["n"] == 1


def test_feature_off_message(monkeypatch) -> None:
    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", _allow)
    monkeypatch.setattr(
        "dms_api.routes.chat._answer_ask",
        lambda *_a, **_k: {"badge": "ABSTAIN", "abstained": True},
    )
    client = _cap(monkeypatch, allow_ask=False)
    response = client.post("/v1/chat/ask", json={"question": "how many"})
    assert response.status_code == 403
    body = response.json()["detail"]
    assert body["code"] == "gov_feature_off"
    assert "Ask is turned off" in body["message"]


def test_usd_only_unpriced_stops_and_token_cap_still_counts(monkeypatch) -> None:
    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", _allow)
    monkeypatch.setattr(
        "dms_api.routes.chat._answer_ask",
        lambda *_a, **_k: {"badge": "ABSTAIN", "abstained": True},
    )
    set_reader(lambda _user, _since: _read((_event(tokens=3, cost=None),)))
    client = _cap(monkeypatch, daily_usd=1.0)
    stopped = client.post("/v1/chat/ask", json={"question": "how many"})
    assert stopped.status_code == 429
    assert stopped.json()["detail"]["code"] == "gov_usd_unpriced"

    reset_store()
    set_reader(lambda _user, _since: _read((_event(tokens=3, cost=None),)))
    client = _cap(monkeypatch, daily_usd=1.0, daily_tokens=100)
    allowed = client.post("/v1/chat/ask", json={"question": "how many"})
    assert allowed.status_code == 200


def test_provider_key_cap_stops_the_ask(monkeypatch) -> None:
    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", _allow)
    monkeypatch.setattr(
        "dms_api.routes.chat._answer_ask",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("answer ran")),
    )
    set_reader(lambda _user, _since: _read((_event(tokens=1, cost=0.01),), (KeyCap(100, 100),)))
    client = _cap(monkeypatch, daily_tokens=1000)
    response = client.post("/v1/chat/ask", json={"question": "how many"})
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "gov_key_cap"


def test_upload_block_keeps_the_secret_out_of_the_record(monkeypatch) -> None:
    monkeypatch.setattr("dms_api.routes.studio.compliance_gate", _allow)
    monkeypatch.setattr(
        "dms_api.routes.studio.batch_ingest",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("ingest ran")),
    )
    client = _app_on(monkeypatch)
    secret = _password_line()
    response = client.post(
        "/v1/studio/ingest",
        files={"file": ("notes.csv", secret, "text/csv")},
    )
    assert response.status_code == 422
    assert _SECRET not in response.text
    tenant = get_settings().dms_tenant_id
    findings = get_store().findings(tenant)
    assert findings
    assert any(row.finding_type.startswith("secret:") for row in findings)
    alerts = get_store().alerts(tenant)
    assert alerts
    recorded = "".join(row.finding_type + row.filename + row.file_sha256 for row in findings)
    blob = response.text + recorded
    blob += "".join(row.summary for row in alerts)
    assert _SECRET not in blob
    assert "The value was not stored." in alerts[0].summary


def test_vetted_rules_match_a_key_a_token_and_a_private_key() -> None:
    from dms_core.governance.scan import scan_text

    kinds, redacted = scan_text("password = " + _SECRET)
    assert any(kind.startswith("secret:") for kind in kinds)
    assert _SECRET not in redacted
    _kinds, aws = scan_text("key " + _aws_line())
    assert "secret:aws-access-token" in _kinds
    assert _aws_line() not in aws
    _kinds, pat = scan_text("token " + _pat())
    assert "secret:github-pat" in _kinds
    assert _pat() not in pat
    pem = (
        "-----BEGIN "
        + "RSA PRIVATE KEY-----\n"
        + ("A" * 80)
        + "\n-----END "
        + "RSA PRIVATE KEY-----"
    )
    kinds, hidden = scan_text(pem)
    assert "secret:private-key" in kinds
    assert "PRIVATE KEY" not in hidden


def test_redact_and_warn(monkeypatch) -> None:
    monkeypatch.setenv("DMS_GOV_CONSOLE", "1")
    from dms_api.gov_guard import guard_bytes

    settings = get_settings()
    payload = _password_line()
    get_store().set_upload_rule(settings.dms_tenant_id, Policy("redact", False))
    redacted = guard_bytes(settings, filename="notes.csv", data=payload)
    assert _SECRET.encode() not in redacted
    assert b"[redacted]" in redacted

    reset_store()
    get_store().set_upload_rule(settings.dms_tenant_id, Policy("warn", False))
    warned = guard_bytes(settings, filename="notes.csv", data=payload)
    assert warned == payload
    findings = get_store().findings(settings.dms_tenant_id)
    assert findings and findings[0].action == "warn"
    assert _SECRET not in findings[0].finding_type


def test_manager_sees_the_question_and_a_member_does_not(monkeypatch) -> None:
    client = _app_on(monkeypatch)
    monkeypatch.setattr("dms_api.routes.gov.compliance_gate", _allow)
    question = "how many pallets moved for " + _EMAIL
    app = client.app
    app.state.ask_audit_store.record(
        AskAuditRecord(
            ask_id="ask-gov-1",
            asked_at=datetime.now(UTC),
            actor="person-1",
            actor_kind="person",
            space_id="",
            question=question,
            executed_sql="select 1",
            tables_read=(),
            badge="validated",
            badge_level="",
            abstain_reason="",
            row_count=3,
            cortex_entry_id="",
            ask_mode="live",
        )
    )
    seen = client.get("/v1/gov/audit")
    assert seen.status_code == 200
    body = seen.json()["rows"][0]
    assert body["question"] == question
    assert body["sql"] == "select 1"
    assert body["row_count"] == 3
    assert "email" in body["pii"]

    settings = get_settings()
    get_store().set_upload_rule(settings.dms_tenant_id, Policy("block", True))
    redacted = client.get("/v1/gov/audit")
    assert _EMAIL not in redacted.text
    assert "DMSMASK" in redacted.text

    get_store().upsert_assignment(
        Assignment(
            settings.dms_tenant_id,
            settings.dms_actor_user_id,
            "",
            "member",
            None,
            None,
            None,
            None,
        )
    )
    denied = client.get("/v1/gov/audit")
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "gov_manager_required"
    assert question not in denied.text
    assert _EMAIL not in denied.text


def test_spend_csv_has_tokens_cost_and_model(monkeypatch) -> None:
    client = _app_on(monkeypatch)
    monkeypatch.setattr("dms_api.routes.gov.compliance_gate", _allow)
    set_reader(lambda _user, _since: _read((_event(tokens=9, cost=0.2),)))
    response = client.get("/v1/gov/spend.csv")
    assert response.status_code == 200
    assert "tokens" in response.text
    assert "cost_usd" in response.text
    assert "model" in response.text
    assert "claude" in response.text
    assert "9" in response.text


# Claude family fix round. Each test below failed at f218e709.

_TENANT_B = "11111111-1111-4111-8111-111111111111"
_LOGIN_PASSWORD = "correct-horse-12"
_PAT_TWO = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"


def _login(client: TestClient, email: str, company: str) -> dict[str, str]:
    res = client.post(
        "/v1/auth/login",
        json={"email": email, "password": _LOGIN_PASSWORD, "company": company},
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['token']}"}


def test_two_tenants_keep_their_own_console(monkeypatch) -> None:
    """A tenant-B admin manages tenant B only. A tenant-A manager is not one in B."""
    import dms_api.routes.auth_sso as auth_routes
    from dms_api.auth_sso import provision_tenant, provision_user, reset_for_tests
    from dms_api.tenant_scope import clear_for_tests
    from dms_core.governance.store import Alert

    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_GOV_CONSOLE", "1")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", "gov-two-tenant-service")
    monkeypatch.setattr(auth_routes, "compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.gov.compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.studio.compliance_gate", _allow)
    monkeypatch.setattr(
        "dms_api.routes.studio.batch_ingest",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("ingest ran")),
    )
    set_reader(lambda _user, _since: _read())
    reset_for_tests()
    tenant_a = get_settings().dms_tenant_id
    try:
        provision_tenant(tenant_a, "Alpha")
        provision_tenant(_TENANT_B, "Beta")
        pw = _LOGIN_PASSWORD
        provision_user(email="stew-a@example.com", password=pw, role="steward", tenant_id=tenant_a)
        provision_user(email="adm-b@example.com", password=pw, role="admin", tenant_id=_TENANT_B)
        both = provision_user(
            email="both@example.com", password=pw, role="viewer", tenant_id=tenant_a
        )
        provision_user(email="both@example.com", password=pw, role="viewer", tenant_id=_TENANT_B)
        store = get_store()
        store.upsert_assignment(
            Assignment(tenant_a, both, "both@example.com", "manager", None, None, None, None)
        )
        store.upsert_assignment(
            Assignment(tenant_a, "a-person-41", _EMAIL, "member", 1.0, None, None, None)
        )
        store.add_alert(
            Alert("alert-a", tenant_a, "a-user-77", "upload", "block: x", datetime.now(UTC))
        )
        with TestClient(create_app()) as client:
            admin_b = _login(client, "adm-b@example.com", _TENANT_B)
            session = client.get("/v1/gov/session", headers=admin_b)
            assert session.status_code == 200
            assert session.json()["role"] == "manager"
            dash = client.get("/v1/gov/dashboard", headers=admin_b)
            assert dash.status_code == 200
            for leaked in (_EMAIL, "a-person-41", "a-user-77", "both@example.com"):
                assert leaked not in dash.text
            warned = client.put("/v1/gov/policy", json={"upload": "warn"}, headers=admin_b)
            assert warned.status_code == 200
            assert store.upload_rule(_TENANT_B) == Policy("warn", False)
            assert store.upload_rule(tenant_a) is None

            steward_a = _login(client, "stew-a@example.com", tenant_a)
            # SPACE-ACCESS-01: a person uploads into a Space they are a member of.
            space_a = "cccccccc-cccc-cccc-cccc-cccccccccccc"
            client.app.state.space_store.set_member(space_a, "stew-a@example.com", True)
            upload = client.post(
                "/v1/studio/ingest",
                data={"space_id": space_a},
                files={"file": ("notes.csv", _password_line(), "text/csv")},
                headers=steward_a,
            )
            assert upload.status_code == 422
            assert upload.json()["detail"]["code"] == "gov_upload_blocked"
            assert store.findings(tenant_a)
            assert store.findings(_TENANT_B) == []

            both_in_b = _login(client, "both@example.com", _TENANT_B)
            assert client.get("/v1/gov/session", headers=both_in_b).json()["role"] == "member"
            refused = client.get("/v1/gov/dashboard", headers=both_in_b)
            assert refused.status_code == 403
            assert refused.json()["detail"]["code"] == "gov_manager_required"
            assert _EMAIL not in refused.text

            both_in_a = _login(client, "both@example.com", tenant_a)
            own = client.get("/v1/gov/dashboard", headers=both_in_a)
            assert own.status_code == 200
            assert _EMAIL in own.text
    finally:
        clear_for_tests()
        reset_for_tests()


def test_redact_replaces_every_match_of_a_rule(monkeypatch) -> None:
    from dms_api.gov_guard import guard_bytes, guard_text
    from dms_core.governance.scan import scan_text
    from fastapi import HTTPException

    text = f"one {_pat()}\ntwo {_PAT_TWO}\nagain {_pat()}\n"
    kinds, redacted = scan_text(text)
    assert kinds.count("secret:github-pat") == 1
    assert _pat() not in redacted
    assert _PAT_TWO not in redacted
    assert redacted.count("[redacted]") == 3

    monkeypatch.setenv("DMS_GOV_CONSOLE", "1")
    settings = get_settings()
    get_store().set_upload_rule(settings.dms_tenant_id, Policy("redact", False))
    kept = guard_bytes(settings, filename="tokens.csv", data=text.encode())
    assert _pat().encode() not in kept
    assert _PAT_TWO.encode() not in kept
    assert guard_text(settings, text, source="ask").count("[redacted]") == 3

    # A secret past the scan window cannot be redacted, so redact refuses it.
    long_text = "x" * 1_000_001 + " " + _PAT_TWO
    try:
        guard_text(settings, long_text, source="paste")
    except HTTPException as exc:
        assert exc.status_code == 422
    else:
        raise AssertionError("an unscanned tail passed the redact rule")


def _xlsx_with(value: str) -> bytes:
    import io

    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.append(["sku", "note"])
    sheet.append(["RS622KK", value])
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def _docx_with(head: str, tail: str) -> bytes:
    """The token is split over two runs, as Word does after a spell check."""
    import io
    import zipfile

    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = (
        f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{ns}"><w:body>'
        f"<w:p><w:r><w:t>token {head}</w:t></w:r><w:r><w:t>{tail}</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", body)
    return buf.getvalue()


def _pdf_with(text: str) -> bytes:
    import zlib

    stream = zlib.compress(f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode())
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length "
        + str(len(stream)).encode()
        + b" /Filter /FlateDecode >>\nstream\n"
        + stream
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode()
    out += f"startxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_office_and_pdf_uploads_are_scanned_not_raw(monkeypatch) -> None:
    landed: list[str] = []

    def fake_batch(payloads, space_id=None):  # noqa: ANN001
        landed.extend(name for name, _data in payloads)
        return {"files_seen": 1, "ingested": 1, "need_attention": 0, "files": [], "ingest_id": "i"}

    monkeypatch.setattr("dms_api.routes.studio.compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.studio.batch_ingest", fake_batch)
    client = _app_on(monkeypatch)
    half = len(_pat()) // 2
    cases = {
        "book.xlsx": _xlsx_with("token " + _pat()),
        "memo.docx": _docx_with(_pat()[:half], _pat()[half:]),
        "scan.pdf": _pdf_with("token " + _pat()),
    }
    for name, data in cases.items():
        assert _pat().encode() not in data, name
        res = client.post("/v1/studio/ingest", files={"file": (name, data, "application/x")})
        assert res.status_code == 422, (name, res.text)
        assert "secret:github-pat" in res.json()["detail"]["message"], name
        assert _pat() not in res.text
    assert landed == []

    clean = client.post(
        "/v1/studio/ingest",
        files={"file": ("clean.xlsx", _xlsx_with("twelve pallets"), "application/x")},
    )
    assert clean.status_code == 200
    assert landed == ["clean.xlsx"]

    legacy = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(range(256)) * 4
    refused = client.post("/v1/studio/ingest", files={"file": ("old.xls", legacy, "x")})
    assert refused.status_code == 422
    assert "secret:unscanned_format" in refused.json()["detail"]["message"]
    assert landed == ["clean.xlsx"]

    get_store().set_upload_rule(get_settings().dms_tenant_id, Policy("warn", False))
    warned = client.post("/v1/studio/ingest", files={"file": ("old.xls", legacy, "x")})
    assert warned.status_code == 200
    kinds = {row.finding_type for row in get_store().findings(get_settings().dms_tenant_id)}
    assert "secret:unscanned_format" in kinds


def test_create_honours_the_create_switch(monkeypatch) -> None:
    monkeypatch.setenv("DMS_CREATE", "1")
    monkeypatch.setenv("DMS_CREATE_DOCS", "1")
    monkeypatch.setenv("DMS_API_KEYS", "admin:gov-create-secret")
    headers = {"Authorization": "Bearer gov-create-secret", "X-OpenVault-Key": "ov_gov_create"}

    def ran(*_a, **_k):  # noqa: ANN002
        raise AssertionError("create ran")

    monkeypatch.setattr("dms_api.routes.studio_create.compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.studio_create.create_start", ran)
    monkeypatch.setattr("dms_api.routes.studio_create.create_generate", ran)
    monkeypatch.setattr("dms_api.routes.create_docs.compliance_gate", _allow)
    monkeypatch.setattr("dms_api.routes.create_docs.new_run", ran)
    client = _cap(monkeypatch)
    settings = get_settings()
    row = get_store().assignment(settings.dms_tenant_id, settings.dms_actor_user_id)
    assert row is not None
    row.allow_create = False
    get_store().upsert_assignment(row)

    session = client.post(
        "/v1/studio/create/sessions",
        json={"space_id": "s1", "kind": "app", "goal": "Order trend", "audience": "Founder"},
        headers=headers,
    )
    assert session.status_code == 403, session.text
    assert session.json()["detail"]["code"] == "gov_feature_off"
    generate = client.post("/v1/studio/create/sessions/s1/generate", headers=headers)
    assert generate.status_code == 403
    docs = client.post(
        "/v1/create-docs/runs",
        json={"answers": [{"question": "Revenue", "text": "North was 1200."}]},
    )
    assert docs.status_code == 403
    assert docs.json()["detail"]["code"] == "gov_feature_off"
