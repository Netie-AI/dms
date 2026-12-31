"""COMPANY-RULES-02, part A: company rules work on a real installation.

The review of PR 1137 ran these on a live image and each one failed:

1. with sign-in on (``DMS_SSO=1``) nobody could approve, withdraw or revise;
2. the API image had no PDF reader;
3. one upload froze every other request, with no limit on passages or time;
4. a Space with a connected database never sent its rules, and did not say so;
5. a file where no rule was found was a server error.

Each test here asserts what the person sees: the status, the sentence, the rows.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import sqlite3
import subprocess
import sys
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_core.control_plane.onto_data import reset_ontology_data_store
from dms_core.skills import documents
from dms_executor import company_rules
from dms_executor.company_rules import (
    RuleDocError,
    approve_rule,
    list_rules,
    propose_from_document,
)
from test_company_rules_01 import _docx, _pdf, _scanned_pdf

ROOT = Path(__file__).resolve().parents[1]
RULE_LINE = "Refunded orders do not count as sales."
PASSWORD = "correct-horse-12"
SERVICE = {"Authorization": "Bearer rules-sso-service-bearer"}
KEY = {"X-OpenVault-Key": "ov_unit_rules"}
PEOPLE = (("maya", "steward"), ("ana", "analyst"), ("stu", "steward"))
STEWARD_ONLY = "Only a steward can change company rules. Ask a steward of this Space to do it."


def _allow(*, action: str, **_: Any) -> ComplianceDecision:
    return ComplianceDecision(allowed=True, reason="test_allow", action=action)


def _handbook(line: str = RULE_LINE) -> bytes:
    return _docx([("h", "Sales"), ("p", line), ("p", "Sales are counted in ringgit.")])


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(tmp_path / "rules_store.duckdb"))
    monkeypatch.setenv("DMS_COMPANY_RULES", "1")
    monkeypatch.delenv("OPENVAULT_URL", raising=False)
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


# ----------------------------------------------------------------- 1. sign-in


class SignedIn:
    """Maya (steward) and Ana (analyst) are in Payroll. Stu is a steward of Stores only."""

    def __init__(self) -> None:
        from dms_api.app import create_app
        from fastapi.testclient import TestClient

        self.client = TestClient(create_app())
        self.client.__enter__()
        self.payroll = self._space("Payroll")
        self.stores = self._space("Stores")
        store = self.client.app.state.space_store  # type: ignore[attr-defined]
        for who in ("maya", "ana"):
            store.set_member(self.payroll, f"{who}@example.com", True)
        store.set_member(self.stores, "stu@example.com", True)

    def _space(self, name: str) -> str:
        res = self.client.post("/v1/spaces", json={"name": name}, headers=SERVICE)
        assert res.status_code == 201, res.text
        return str(res.json()["space"]["id"])

    def sign_in(self, who: str) -> dict[str, str]:
        res = self.client.post(
            "/v1/auth/login", json={"email": f"{who}@example.com", "password": PASSWORD}
        )
        assert res.status_code == 200, res.text
        return {"Authorization": f"Bearer {res.json()['token']}", **KEY}


@pytest.fixture
def signed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[SignedIn]:
    from dms_api.app import create_app
    from dms_api.auth_sso import provision_tenant, provision_user, reset_for_tests
    from dms_api.settings import get_settings
    from dms_api.tenant_scope import clear_for_tests

    for key in ("DATABASE_URL", "DMS_HARNESS_SEC", "DMS_CONNECT_AUTH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DMS_SSO", "1")
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", SERVICE["Authorization"].split()[1])
    monkeypatch.setenv("DMS_ASK_MODE", "demo")
    get_settings.cache_clear()
    reset_for_tests()
    tenant = get_settings().dms_tenant_id
    provision_tenant(tenant, "Alpha")
    for who, role in PEOPLE:
        provision_user(email=f"{who}@example.com", password=PASSWORD, role=role, tenant_id=tenant)
    create_app()
    for name, module in list(sys.modules.items()):
        if name.startswith("dms_api.routes.") and hasattr(module, "compliance_gate"):
            monkeypatch.setattr(module, "compliance_gate", _allow)
    made = SignedIn()
    try:
        yield made
    finally:
        made.client.__exit__(None, None, None)
        clear_for_tests()
        reset_for_tests()
        get_settings.cache_clear()


def _upload_http(client: Any, space: str, headers: dict[str, str], name: str, data: bytes) -> Any:
    return client.post(
        "/v1/studio/rules/documents",
        params={"space_id": space},
        files={"file": (name, data, "application/octet-stream")},
        headers=headers,
    )


def test_with_sign_in_a_steward_uploads_approves_revises_and_withdraws(
    signed: SignedIn,
) -> None:
    maya = signed.sign_in("maya")
    up = _upload_http(
        signed.client, signed.payroll, maya, "handbook.docx", _handbook(f"{RULE_LINE} Notes.")
    )
    assert up.status_code == 200, up.text
    assert up.json()["message"].startswith("handbook.docx version 1: 3 proposed rules")
    listed = signed.client.get(
        "/v1/studio/rules", params={"space_id": signed.payroll}, headers=maya
    )
    assert listed.status_code == 200
    rule = next(r for r in listed.json()["rules"] if r["quote"].startswith(RULE_LINE))

    approved = signed.client.post(f"/v1/studio/rules/{rule['rule_id']}/approve", headers=maya)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    # "Approved by" names the person signed in, not the deployment's id.
    assert approved.json()["approved_by"] == "maya@example.com"

    revised = signed.client.post(
        f"/v1/studio/rules/{rule['rule_id']}/revise", json={"quote": RULE_LINE}, headers=maya
    )
    assert revised.status_code == 200, revised.text
    assert revised.json()["status"] == "proposed" and revised.json()["quote"] == RULE_LINE
    assert revised.json()["actor"] == "maya@example.com"

    gone = signed.client.post(f"/v1/studio/rules/{rule['rule_id']}/withdraw", headers=maya)
    assert gone.status_code == 200, gone.text
    assert gone.json()["status"] == "withdrawn"


def test_with_sign_in_a_member_who_is_no_steward_is_told_why(signed: SignedIn) -> None:
    maya, ana = signed.sign_in("maya"), signed.sign_in("ana")
    assert (
        _upload_http(signed.client, signed.payroll, maya, "h.docx", _handbook()).status_code == 200
    )
    rule = list_rules(space_id=signed.payroll)["rules"][0]

    # The sign-in layer refuses an analyst's change before the route runs
    # (``role_forbidden``); the rules page turns that code into STEWARD_ONLY
    # (apps/ui/src/lib/companyRules.test.ts). A read reaches the route, which says it.
    up = _upload_http(signed.client, signed.payroll, ana, "mine.docx", _handbook("Other line."))
    assert up.status_code == 403
    assert up.json()["detail"]["code"] == "role_forbidden"
    for action, extra in (
        ("approve", {}),
        ("withdraw", {}),
        ("revise", {"json": {"quote": RULE_LINE}}),
    ):
        res = signed.client.post(
            f"/v1/studio/rules/{rule['rule_id']}/{action}", headers=ana, **extra
        )
        assert res.status_code == 403, (action, res.text)
        assert res.json()["detail"]["code"] in {"role_forbidden", "steward_grant_required"}
    listed = signed.client.get("/v1/studio/rules", params={"space_id": signed.payroll}, headers=ana)
    assert listed.status_code == 403
    assert listed.json()["detail"]["message"] == STEWARD_ONLY
    # Nothing changed: the rule still waits, and Ana's file was not stored.
    after = list_rules(space_id=signed.payroll)["rules"]
    assert [(r["rule_id"], r["status"]) for r in after if r["rule_id"] == rule["rule_id"]] == [
        (rule["rule_id"], "proposed")
    ]
    assert {r["file"] for r in after} == {"h.docx"}


def test_with_sign_in_a_steward_of_another_space_cannot_touch_the_rule(signed: SignedIn) -> None:
    maya, stu = signed.sign_in("maya"), signed.sign_in("stu")
    assert (
        _upload_http(signed.client, signed.payroll, maya, "h.docx", _handbook()).status_code == 200
    )
    rule = list_rules(space_id=signed.payroll)["rules"][0]
    for action in ("approve", "withdraw"):
        res = signed.client.post(f"/v1/studio/rules/{rule['rule_id']}/{action}", headers=stu)
        # The same answer as a rule that does not exist: nothing about Payroll leaks.
        assert res.status_code == 404, res.text
        assert res.json()["detail"]["code"] == "rule_not_found"
    unknown = signed.client.post("/v1/studio/rules/cr_nosuchrule/approve", headers=stu)
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == res.json()["detail"]
    assert list_rules(space_id=signed.payroll)["rules"][0]["status"] == "proposed"


# ----------------------------------------------------------------- 2. the image reads a PDF


def _dockerfile() -> str:
    return (ROOT / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8")


def test_the_api_image_installs_the_pdf_reader_with_the_project_pin() -> None:
    text = _dockerfile()
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    pin = re.search(r'"(pypdf[^"]*)"', pyproject)
    assert pin is not None
    install = next(
        block for block in text.split("\nRUN ") if "pip install --no-cache-dir -c" in block
    )
    assert f'"{pin.group(1)}"' in install, "the image pip install has no pypdf, or another pin"


def test_the_image_build_stops_unless_it_can_open_a_pdf() -> None:
    """The build step itself, run here: the same command the image runs after its install."""
    text = _dockerfile()
    install_at = text.index("pip install --no-cache-dir -c")
    line = next(x for x in text.splitlines() if x.startswith('RUN python -c "') and "pypdf" in x)
    assert text.index(line) > install_at, "the check must run after the install"
    command = line[len('RUN python -c "') : -1]
    done = subprocess.run(
        [sys.executable, "-c", command], capture_output=True, text=True, timeout=60, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("pypdf ")


# ----------------------------------------------------------------- 3. one upload holds up nobody


def _big_docx(megabytes: int) -> bytes:
    """A real Word file of about ``megabytes`` MB: its text, and a picture-sized blob."""
    import os

    plain = _handbook()
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(plain)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            dst.writestr(info, src.read(info))
        dst.writestr("word/media/image1.bin", os.urandom(megabytes * 1_000_000))
    return out.getvalue()


def test_while_a_20_mb_file_is_read_another_request_is_answered_in_under_a_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from dms_api.app import create_app
    from dms_api.settings import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr("dms_api.routes.studio_rules.compliance_gate", _allow)

    busy: list[float] = []

    def slow_model(passages: list[dict[str, Any]]) -> Any:
        busy.append(time.perf_counter())
        time.sleep(3.0)  # a model that takes 3 s to pick the rule lines
        return {"rules": [{"passage": 1, "quote": RULE_LINE}]}

    monkeypatch.setattr(company_rules, "_default_extractor", lambda: slow_model)
    data = _big_docx(20)
    assert len(data) > 20_000_000
    app = create_app()

    async def run() -> tuple[Any, Any, float]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://dms") as client:
            upload = asyncio.create_task(
                client.post(
                    "/v1/studio/rules/documents",
                    params={"space_id": "space-big"},
                    files={"file": ("big.docx", data, "application/octet-stream")},
                    timeout=60,
                )
            )
            # Wait until the upload is inside the model call. A frozen server only
            # gets here once that call has ended.
            while not busy and not upload.done():
                await asyncio.sleep(0.02)
            other = await client.get("/v1/features", timeout=60)
            waited = time.perf_counter() - busy[0]
            return await upload, other, waited

    up, other, waited = asyncio.run(run())
    assert other.status_code == 200
    assert waited < 1.0, f"another request waited {waited:.2f} s behind the upload"
    assert up.status_code == 200, up.text
    assert up.json()["message"] == "big.docx version 1: 1 proposed rule waits for a steward."


def test_a_file_over_each_limit_is_refused_with_its_own_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(documents, "RULE_PAGES_MAX", 3)
    with pytest.raises(RuleDocError) as pages:
        _propose("long.pdf", _pdf([[f"Line {n}."] for n in range(4)]))
    assert pages.value.sentence == (
        "long.pdf has more than 3 pages. Split it into smaller files and upload each one."
    )
    monkeypatch.setattr(documents, "RULE_PASSAGES_MAX", 5)
    with pytest.raises(RuleDocError) as many:
        _propose("many.docx", _docx([("p", f"Rule number {n}.") for n in range(6)]))
    assert many.value.sentence == (
        "many.docx has more than 5 paragraphs and table rows. "
        "Split it into smaller files and upload each one."
    )
    monkeypatch.setattr(documents, "RULE_DOC_MAX", 1_000_000)
    with pytest.raises(RuleDocError) as big:
        _propose("big.docx", _big_docx(2))
    assert big.value.sentence == (
        "big.docx is larger than 1 MB. Split it into smaller files and upload each one."
    )
    monkeypatch.setattr(company_rules, "READ_SECONDS", 1)
    calls: list[int] = []

    def slow(passages: list[dict[str, Any]]) -> Any:
        calls.append(len(passages))
        time.sleep(1.2)
        return {"rules": []}

    with pytest.raises(RuleDocError) as slow_read:
        _propose("slow.docx", _docx([("p", f"Rule {n}.") for n in range(5)]), extractor=slow)
    assert slow_read.value.sentence == (
        "Reading slow.docx took longer than 1 second, so it was stopped and nothing was "
        "saved. Split it into smaller files and upload each one."
    )
    assert list_rules(space_id="space-limits", include_ended=True)["rules"] == []


def test_a_word_file_that_unpacks_to_millions_of_paragraphs_stops_early() -> None:
    """179 KB that unpacks to 1.85 million passages took 101 s and 1.1 GB to read."""
    para = "<w:p><w:r><w:t>x</w:t></w:r></w:p>"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w='
        '"http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        + para * 1_000_000
        + "</w:body></w:document>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    data = out.getvalue()
    assert len(data) < 500_000
    started = time.perf_counter()
    with pytest.raises(RuleDocError) as caught:
        _propose("bomb.docx", data)
    assert caught.value.code == "document_too_many_passages"
    assert time.perf_counter() - started < 5.0


def _propose(name: str, data: bytes, **kw: Any) -> dict[str, Any]:
    kw.setdefault("extractor", None)
    return propose_from_document(space_id="space-limits", filename=name, data=data, actor="s", **kw)


def test_broken_locked_and_textless_files_end_the_same_way_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    get_settings.cache_clear()
    monkeypatch.setattr("dms_api.routes.studio_rules.compliance_gate", _allow)
    asked: list[Any] = []
    monkeypatch.setattr(company_rules, "_default_extractor", lambda: asked.append)
    client = TestClient(create_app())
    cases = {
        "broken.pdf": (b"%PDF-1.4 this is not a pdf", "We could not open broken.pdf."),
        "broken.docx": (b"PK\x03\x04 not a zip", "We could not open broken.docx."),
        "locked.pdf": (_pdf([[RULE_LINE]], password="s3cret"), "locked.pdf is password-protected."),
        "scan.pdf": (_scanned_pdf(), "We could not read any text in scan.pdf"),
    }
    for name, (data, start) in cases.items():
        res = client.post(
            "/v1/studio/rules/documents",
            params={"space_id": "space-bad"},
            files={"file": (name, data, "application/octet-stream")},
        )
        assert res.status_code == 422, (name, res.text)
        detail = res.json()["detail"]
        assert set(detail) == {"code", "message"}
        assert detail["message"].startswith(start), detail
        assert detail["message"].count(". ") <= 2 and detail["message"].endswith(".")
    assert asked == []  # no file went to a model
    assert client.get("/v1/studio/rules", params={"space_id": "space-bad"}).json() == {
        "rules": [],
        "total": 0,
        "files": [],
        "disputes": [],
        "today": company_rules.company_today().isoformat(),
    }


# ----------------------------------------------------------------- 5. no rule in the file


def test_a_file_with_no_rule_in_it_says_so_and_keeps_the_earlier_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    get_settings.cache_clear()
    monkeypatch.setattr("dms_api.routes.studio_rules.compliance_gate", _allow)
    first = propose_from_document(
        space_id="space-menu", filename="policy.docx", data=_handbook(), actor="s", extractor=None
    )
    rule = next(r for r in list_rules(space_id="space-menu")["rules"] if r["quote"] == RULE_LINE)
    approve_rule(rule_id=rule["rule_id"], actor="s")
    monkeypatch.setattr(company_rules, "_default_extractor", lambda: lambda _p: {"rules": []})
    client = TestClient(create_app())
    menu = _docx([("p", "Monday: chicken rice."), ("p", "Tuesday: laksa.")])
    res = client.post(
        "/v1/studio/rules/documents",
        params={"space_id": "space-menu"},
        files={"file": ("policy.docx", menu, "application/octet-stream")},
    )
    assert res.status_code == 200, res.text
    assert res.json()["message"] == (
        "We found no rules in policy.docx. Nothing was saved. If it does hold rules, "
        "upload the file that states them."
    )
    live = company_rules.approved_rules("space-menu")
    assert [(r["quote"], r["doc_id"]) for r in live] == [(RULE_LINE, first["doc_id"])]


# ----------------------------------------------------------------- 4. connected databases


def test_a_connected_database_space_sends_and_cites_its_approved_rule(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dms_executor.inplace_ask import run_inplace_ask
    from fixtures.trading_company import build_trading_company_space

    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "shop.sqlite")
    con.execute("create table orders (amount real, status text)")
    con.executemany(
        "insert into orders values (?, ?)", [(120.0, "paid"), (80.0, "refunded"), (50.0, "paid")]
    )
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_shop",
            "alias": "shop_db",
            "name": "Shop",
            "kind": "sqlite",
            "database": "shop.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    propose_from_document(
        space_id=fx.space_id, filename="policy.docx", data=_handbook(), actor="s", extractor=None
    )
    rule = next(r for r in list_rules(space_id=fx.space_id)["rules"] if r["quote"] == RULE_LINE)
    approve_rule(rule_id=rule["rule_id"], actor="s")

    sql = "SELECT SUM(amount) AS sales FROM shop_db.orders WHERE status <> 'refunded'"
    seen: list[list[dict[str, Any]]] = []

    def chat(messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        seen.append(json.loads(json.dumps(messages, default=str)))
        names = [t["function"]["name"] for t in kwargs.get("tools") or []]
        return _inplace_reply(names, sql)

    out = run_inplace_ask(
        "what were total sales",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=chat,
    )
    env = out["envelope"]
    first_prompt = json.dumps(seen[0], ensure_ascii=False)
    assert f">{RULE_LINE}</rule>" in first_prompt
    assert env["abstained"] is False
    assert out["rows"] == [{"sales": 170.0}]
    assert "170" in env["text"]
    # The run_sql sentence is served without return_answer; the citation comes from
    # the separate check of the executed SQL, as on the plain path.
    assert [c["quote"] for c in env["rules"]] == [RULE_LINE]
    assert "rules_note" not in env


def _inplace_reply(names: list[str], sql: str) -> dict[str, Any]:
    def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        tool = {"id": f"c_{name}", "type": "function"}
        tool["function"] = {"name": name, "arguments": json.dumps(args)}  # type: ignore[assignment]
        return {
            "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [tool]}}]
        }

    if "rules_applied" in names:
        return call(
            "rules_applied",
            {
                "applied": [
                    {
                        "rule_id": "R1",
                        "sql_part": "status <> 'refunded'",
                        "rule_condition": "status <> 'refunded'",
                    }
                ]
            },
        )
    if "run_sql" in names:
        return call(
            "run_sql",
            {
                "sql": sql,
                "measures": "sales without refunded orders",
                "answers_question": True,
                "sentence": "Sales were {f1}.",
            },
        )
    return call(
        "return_answer",
        {"direct_answer": "Sales were {f1}.", "figures": [170], "rules_used": ["R1"]},
    )


from test_trading_company_ops import rig, shim  # noqa: E402, F401 - pytest fixtures
