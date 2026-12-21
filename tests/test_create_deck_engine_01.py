"""CREATE-DECK-ENGINE-01. The model designs the deck, DMS and the engine govern it.

Flag off is inert: no engine call, no design turn, the view and the files are what they were.
On, a governed slides draft becomes deck-engine evidence; one model turn through OpenVault writes
a spec; DMS traces every figure and refuses secrets and PII; the engine checks it; one repair;
otherwise the engine's own composition of the same evidence ships.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest
from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_api.settings import get_settings
from dms_core import deck_design, deck_engine
from dms_executor.lake_registry import close_lakes
from fastapi.testclient import TestClient

FLAG = "DMS_CREATE_DECK_ENGINE"
SPACE = "space-deck-01"
DMS_SECRET = "dms-test-secret"
OV_KEY = "ov_customer_test"
HEADERS = {"Authorization": f"Bearer {DMS_SECRET}", "X-OpenVault-Key": OV_KEY}
ENGINE = "http://engine.test"
MONTHS = ["2024-01", "2024-02", "2024-03", "2024-04", "2024-05", "2024-06"]
AMOUNTS = [15, 18, 21, 24, 27, 30]
SQL = "SELECT month, amount FROM orders ORDER BY month"

BASELINE: dict[str, Any] = {
    "kind": "deck",
    "meta": {"title": "Orders deck", "lang": "en", "source": "Netie DMS, governed query results"},
    "style": {"pack": "consult"},
    "slides": [
        {"layout": "cover", "title": "Orders deck"},
        {"layout": "content", "title": "Orders rose from 15 to 30.", "bullets": ["Orders moved."]},
    ],
}


def _good() -> dict[str, Any]:
    return {
        "kind": "deck",
        "meta": {"title": "Orders rose from 15 to 30", "lang": "en"},
        "style": {"pack": "consult", "seed": 3},
        "slides": [
            {"layout": "cover", "title": "Orders rose from 15 to 30", "subtitle": "Six months"},
            {
                "layout": "dashboard",
                "title": "Orders doubled from 15 to 30 in six months",
                "source": "Netie DMS, governed query results",
                "blocks": [
                    {
                        "type": "chart",
                        "chart": "line",
                        "title": "Amount by month",
                        "categories": MONTHS,
                        "values": AMOUNTS,
                    }
                ],
            },
        ],
    }


def _bad() -> dict[str, Any]:
    spec = _good()
    spec["slides"][1]["title"] = "Orders reached 31 in June"
    return spec


def _kpi_bad() -> dict[str, Any]:
    spec = _good()
    spec["slides"][1]["blocks"].append(
        {"type": "kpis", "items": [{"label": "Orders", "value": 31, "unit": "orders"}]}
    )
    return spec


def _reply(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": json.dumps(spec)}}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 300, "total_tokens": 1200},
        "est_cost_usd": 0.01,
    }


def _draft() -> dict[str, Any]:
    return {
        "kind": "slides",
        "title": "Orders deck",
        "parts": [
            {
                "id": "s1",
                "title": "Trend",
                "body": "Orders rose from 15 to 30.",
                "sql": SQL,
                "charts": [{"label": "Amount by month", "sql": SQL}],
            }
        ],
    }


class _Model:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.bodies: list[dict[str, Any]] = []
        self.keys: list[str] = []

    def __call__(self, body: dict[str, Any], api_key: str) -> Any:
        self.bodies.append(body)
        self.keys.append(api_key)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _Engine:
    """A fake deck engine on the four routes DMS uses."""

    def __init__(
        self,
        *,
        fails: list[int] | None = None,
        down: bool = False,
        render_status: int = 200,
    ) -> None:
        self.fails = list(fails or [])
        self.down = down
        self.render_status = render_status
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        if self.down:
            raise httpx.ConnectError("down", request=request)
        path = request.url.path
        if path == "/skills":
            return httpx.Response(
                200,
                json={
                    "name": "deck-director",
                    "kind": request.url.params.get("kind"),
                    "prompt": "DIRECTOR GUIDE: answer first, one claim per slide.",
                    "version": "abc123def456",
                    "catalog": {"packs": [{"name": "consult"}, {"name": "huawei-red"}]},
                },
            )
        if path == "/compose":
            return httpx.Response(200, json={"spec": BASELINE, "notes": ["one chart per slide"]})
        if path == "/check":
            failed = self.fails.pop(0) if self.fails else 0
            return httpx.Response(
                200,
                json={
                    "fails": failed,
                    "warns": 1,
                    "score": 91,
                    "repair": ["slide 2: title runs to 3 lines; shorten it"] if failed else [],
                    "ghost_deck": ["Orders rose from 15 to 30"],
                },
            )
        if path == "/render":
            if self.render_status != 200:
                return httpx.Response(
                    self.render_status,
                    json={"error": "governance", "report": {"repair": ["slide 2 overflows"]}},
                )
            return httpx.Response(
                200,
                content=_zip(),
                headers={"X-Deck-Score": "91", "X-Deck-Fails": "0", "X-Deck-Warns": "1"},
            )
        return httpx.Response(404, json={"error": "not_found"})

    def paths(self) -> list[str]:
        return [f"{method} {path}" for method, path, _ in self.calls]


def _zip() -> bytes:
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as bundle:
        bundle.writestr("deck.pptx", b"PK-engine-pptx")
        bundle.writestr("deck.pdf", b"%PDF-engine")
        bundle.writestr("deck.html", "<html>engine</html>")
        bundle.writestr("contact.png", b"\x89PNG-contact")
        bundle.writestr("slides/01.png", b"\x89PNG-1")
        bundle.writestr("slides/02.png", b"\x89PNG-2")
        bundle.writestr("report.json", json.dumps({"fails": 0}))
        bundle.writestr("../escape.txt", b"never written")
    return bio.getvalue()


def _lake(tmp_path: Path) -> Path:
    path = tmp_path / "orders.duckdb"
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE orders (month VARCHAR, amount INTEGER)")
    rows = ", ".join(f"('{m}', {a})" for m, a in zip(MONTHS, AMOUNTS, strict=True))
    con.execute(f"INSERT INTO orders VALUES {rows}")
    con.close()
    return path


def _client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    flag: str | None,
    engine: _Engine,
    script: list[Any],
) -> tuple[TestClient, _Model]:
    monkeypatch.setenv("DMS_CREATE", "1")
    if flag is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, flag)
    monkeypatch.setenv("DECK_ENGINE_URL", ENGINE)
    monkeypatch.setenv("DMS_API_KEYS", f"admin:{DMS_SECRET}")
    monkeypatch.setenv("DMS_CREATE_WAREHOUSE", str(_lake(tmp_path)))
    monkeypatch.setenv("DMS_CREATE_GRANTS", "orders")
    monkeypatch.setenv("DMS_CREATE_STORE", str(tmp_path / "store"))
    for name in (
        "DMS_CREATE_GENERATOR",
        "DMS_CREATE_OV_ROLE",
        "DMS_CREATE_OV_TOOLS",
        "DMS_CREATE_MAX_TOKENS",
        "OPENVAULT_API_KEY",
        "CORTEX_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()

    def allow(*, action: str, actor: str | None = None, **_: Any) -> ComplianceDecision:
        del action, actor
        return ComplianceDecision(allowed=True, reason="test_allow", action="studio.create")

    monkeypatch.setattr("dms_api.routes.studio_create.compliance_gate", allow)
    monkeypatch.setattr(deck_engine, "_TRANSPORT", httpx.MockTransport(engine))
    monkeypatch.setattr(deck_engine, "_CACHE", {})
    model = _Model(script)
    monkeypatch.setattr("dms_core.create_generator.default_transport", model)
    return TestClient(create_app()), model


def _generate(client: TestClient) -> tuple[str, dict[str, Any]]:
    opened = client.post(
        "/v1/studio/create/sessions",
        json={
            "space_id": SPACE,
            "kind": "slides",
            "goal": "See order trend",
            "audience": "Founder",
        },
        headers=HEADERS,
    )
    assert opened.status_code == 200, opened.text
    session_id = str(opened.json()["session_id"])
    generated = client.post(f"/v1/studio/create/sessions/{session_id}/generate", headers=HEADERS)
    assert generated.status_code == 200, generated.text
    view = generated.json()
    assert view["shown"] is True, view["issues"]
    return session_id, view


def _confirm(client: TestClient, session_id: str) -> dict[str, Any]:
    close_lakes()
    confirmed = client.post(f"/v1/studio/create/sessions/{session_id}/confirm", headers=HEADERS)
    assert confirmed.status_code == 200, confirmed.text
    return dict(confirmed.json())


def _stored(tmp_path: Path, session_id: str) -> dict[str, Any]:
    loaded = json.loads((tmp_path / "store" / f"{session_id}.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_engine_flag_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DECK_ENGINE_URL", ENGINE)
    for raw in (None, "0", "true", "yes", "01", "", " 1 ", "1 ", " 1"):
        if raw is None:
            monkeypatch.delenv(FLAG, raising=False)
        else:
            monkeypatch.setenv(FLAG, raw)
        assert deck_engine.deck_engine_enabled() is False, raw
    monkeypatch.setenv(FLAG, "1")
    assert deck_engine.deck_engine_enabled() is True
    monkeypatch.setenv("DECK_ENGINE_URL", "  ")
    assert deck_engine.deck_engine_enabled() is False


@pytest.mark.parametrize("flag", [None, "0", "true"])
def test_flag_off_calls_no_engine_and_keeps_the_view(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str | None
) -> None:
    engine = _Engine()
    client, model = _client(monkeypatch, tmp_path, flag=flag, engine=engine, script=[_draft()])
    session_id, view = _generate(client)
    assert "deck" not in view
    assert len(model.bodies) == 1
    assert view["attempts"] == 1
    _confirm(client, session_id)
    folder = tmp_path / "store" / session_id
    assert (folder / "slides.pptx").read_bytes().startswith(b"PK")
    assert not (folder / "deck-spec.json").exists()
    assert "deck" not in _stored(tmp_path, session_id)
    assert engine.calls == []


def test_model_spec_ships_and_confirm_writes_the_engine_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine()
    client, model = _client(
        monkeypatch, tmp_path, flag="1", engine=engine, script=[_draft(), _reply(_good())]
    )
    session_id, view = _generate(client)
    deck = view["deck"]
    assert deck["status"] == "ready"
    assert deck["source"] == "model"
    assert deck["kind"] == "deck"
    assert deck["skill_version"] == "abc123def456"
    assert deck["pages"] == 2
    assert deck["fails"] == 0
    assert deck["replaced_because"] == []
    assert "spec" not in deck
    assert engine.paths() == ["GET /skills", "POST /compose", "POST /check"]
    evidence = engine.calls[1][2]["evidence"]
    assert evidence["kind"] == "deck"
    assert evidence["sections"][0]["charts"][0]["rows"][-1] == {"month": "2024-06", "amount": 30}
    design = model.bodies[1]
    assert model.keys == [OV_KEY, OV_KEY]
    assert design["role"] == "reason"
    assert design["max_tokens"] == deck_design.MAX_TOKENS
    for key in ("model", "provider", "tools"):
        assert key not in design
    assert design["messages"][0]["content"].startswith("DIRECTOR GUIDE")
    user = design["messages"][1]["content"]
    for tag in ("<evidence>", "<baseline>", "<task>"):
        assert tag in user
    assert "<judge>" not in user
    assert "2024-06" in user
    assert view["attempts"] == 2

    _confirm(client, session_id)
    render = engine.calls[-1]
    assert render[:2] == ("POST", "/render")
    assert render[2]["format"] == "zip"
    assert render[2]["strict"] is True
    assert render[2]["spec"]["slides"][1]["title"].startswith("Orders doubled")
    folder = tmp_path / "store" / session_id
    assert (folder / "slides.pptx").read_bytes() == b"PK-engine-pptx"
    assert (folder / "slides.pdf").read_bytes() == b"%PDF-engine"
    assert (folder / "slide-01.png").is_file()
    assert (folder / "slide-02.png").is_file()
    assert not (tmp_path / "store" / "escape.txt").exists()
    written = json.loads((folder / "deck-spec.json").read_text(encoding="utf-8"))
    assert written["style"]["pack"] == "consult"
    assert written["meta"]["source"] == "Netie DMS, governed query results"
    stored = _stored(tmp_path, session_id)
    assert "slides.pptx" in stored["files"]
    assert "deck-spec.json" in stored["files"]
    assert stored["deck"]["rendered"]["x-deck-fails"] == "0"


def test_unsupported_number_goes_back_once_then_the_engine_layout_ships(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine()
    client, model = _client(
        monkeypatch,
        tmp_path,
        flag="1",
        engine=engine,
        script=[_draft(), _reply(_bad()), _reply(_bad())],
    )
    _session_id, view = _generate(client)
    deck = view["deck"]
    assert deck["status"] == "ready"
    assert deck["source"] == "engine"
    assert deck["replaced_because"] == ["deck:unsupported_number:31"]
    assert len(model.bodies) == 3
    repair = model.bodies[2]["messages"][1]["content"]
    assert "<judge>" in repair
    assert "deck:unsupported_number:31" in repair
    # A spec with an untraced figure never reaches the engine checker: only the baseline does.
    checked = [body["spec"] for method, path, body in engine.calls if path == "/check"]
    assert checked == [BASELINE]


def test_numeric_kpi_invented_figure_never_reaches_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine()
    client, model = _client(
        monkeypatch,
        tmp_path,
        flag="1",
        engine=engine,
        script=[_draft(), _reply(_kpi_bad()), _reply(_kpi_bad())],
    )
    _session_id, view = _generate(client)
    deck = view["deck"]
    assert deck["status"] == "ready"
    assert deck["source"] == "engine"
    assert deck["replaced_because"] == ["deck:unsupported_number:31"]
    assert len(model.bodies) == 3
    checked = [body["spec"] for method, path, body in engine.calls if path == "/check"]
    assert checked == [BASELINE]


def test_the_repair_turn_can_fix_the_number(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine()
    client, model = _client(
        monkeypatch,
        tmp_path,
        flag="1",
        engine=engine,
        script=[_draft(), _reply(_bad()), _reply(_good())],
    )
    _session_id, view = _generate(client)
    assert view["deck"]["source"] == "model"
    assert len(model.bodies) == 3


def test_engine_failure_sends_its_repair_lines_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine(fails=[1, 0])
    client, model = _client(
        monkeypatch,
        tmp_path,
        flag="1",
        engine=engine,
        script=[_draft(), _reply(_good()), _reply(_good())],
    )
    _session_id, view = _generate(client)
    assert view["deck"]["source"] == "model"
    assert "title runs to 3 lines" in model.bodies[2]["messages"][1]["content"]
    assert [path for _, path, _ in engine.calls].count("/check") == 2


def test_unreadable_reply_falls_back_to_the_engine_layout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine()
    garbled = {"choices": [{"message": {"content": "Here is a lovely deck."}}]}
    client, _model = _client(
        monkeypatch, tmp_path, flag="1", engine=engine, script=[_draft(), garbled, garbled]
    )
    _session_id, view = _generate(client)
    assert view["deck"]["source"] == "engine"
    assert view["deck"]["replaced_because"] == ["deck:unreadable"]


def test_engine_down_keeps_the_built_in_renderer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine(down=True)
    client, model = _client(monkeypatch, tmp_path, flag="1", engine=engine, script=[_draft()])
    session_id, view = _generate(client)
    assert view["deck"] == {"status": "unavailable", "code": "engine_unreachable", "version": 1}
    assert len(model.bodies) == 1
    _confirm(client, session_id)
    folder = tmp_path / "store" / session_id
    assert (folder / "slides.pptx").read_bytes().startswith(b"PK")
    assert not (folder / "deck-spec.json").exists()


def test_render_refusal_falls_back_to_the_built_in_renderer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine(render_status=422)
    client, _model = _client(
        monkeypatch, tmp_path, flag="1", engine=engine, script=[_draft(), _reply(_good())]
    )
    session_id, _view = _generate(client)
    _confirm(client, session_id)
    folder = tmp_path / "store" / session_id
    assert (folder / "slides.pptx").read_bytes().startswith(b"PK")
    assert (folder / "slides.pptx").read_bytes() != b"PK-engine-pptx"
    stored = _stored(tmp_path, session_id)
    assert stored["deck"]["status"] == "render_failed"
    assert stored["deck"]["code"] == "engine_governance"


def test_a_restored_version_does_not_ship_the_old_design(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    engine = _Engine()
    client, _model = _client(
        monkeypatch, tmp_path, flag="1", engine=engine, script=[_draft(), _reply(_good())]
    )
    session_id, _view = _generate(client)
    restored = client.post(
        f"/v1/studio/create/sessions/{session_id}/restore",
        json={"version_id": 1},
        headers=HEADERS,
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["current_version"] == 2
    _confirm(client, session_id)
    assert "POST /render" not in engine.paths()
    assert not (tmp_path / "store" / session_id / "deck-spec.json").exists()


def test_numeric_kpi_value_is_a_claim() -> None:
    evidence = {
        "kind": "deck",
        "title": "Orders",
        "sections": [
            {
                "id": "a",
                "title": "Orders",
                "body": "",
                "rows": [{"month": "2024-01", "amount": 15}, {"month": "2024-06", "amount": 30}],
            }
        ],
    }

    def deck(block: dict[str, Any]) -> dict[str, Any]:
        return {
            "kind": "deck",
            "slides": [{"layout": "dashboard", "title": "Orders", "blocks": [block]}],
        }

    good = {"type": "kpis", "items": [{"label": "June", "value": 30, "unit": "orders"}]}
    assert deck_design.spec_issues(deck(good), evidence) == []
    bad = {"type": "kpis", "items": [{"label": "June", "value": 31, "unit": "orders"}]}
    issues = deck_design.spec_issues(deck(bad), evidence)
    assert issues == ["deck:unsupported_number:31"]


def test_secret_and_pii_in_a_spec_are_refused() -> None:
    evidence = {"kind": "deck", "title": "Orders", "sections": []}
    planted = "sk-" + "abcdefgh" + "12345678"
    secret = {"kind": "deck", "slides": [{"layout": "cover", "title": "key " + planted}]}
    assert "secret_present" in deck_design.spec_issues(secret, evidence)
    in_key = {
        "kind": "deck",
        "slides": [
            {
                "layout": "cover",
                "title": "Orders",
                "blocks": [
                    {
                        "type": "table",
                        "columns": [{"key": planted, "label": "K"}],
                        "rows": [],
                    }
                ],
            }
        ],
    }
    assert "secret_present" in deck_design.spec_issues(in_key, evidence)
    pii = {"kind": "deck", "slides": [{"layout": "cover", "title": "Ask jane.doe@example.com"}]}
    assert "pii_present" in deck_design.spec_issues(pii, evidence)
    clean = {"kind": "deck", "slides": [{"layout": "cover", "title": "Orders"}]}
    assert deck_design.spec_issues(clean, evidence) == []
    wrong = {"kind": "doc", "body": [{"type": "p", "text": "Orders"}]}
    assert "deck:kind" in deck_design.spec_issues(wrong, evidence)


def test_figures_glued_to_chinese_text_still_trace() -> None:
    evidence = {
        "kind": "deck",
        "title": "经营洞察",
        "sections": [
            {
                "id": "a",
                "title": "收入",
                "body": "",
                "rows": [{"month": "2026-10", "revenue_wan": 412.5, "growth_pct": 41.5}],
            }
        ],
    }

    def deck(title: str) -> dict[str, Any]:
        return {"kind": "deck", "slides": [{"layout": "cover", "title": title}]}

    assert deck_design.spec_issues(deck("10月收入412.5万元，海外增速41.5％"), evidence) == []
    for invented in ("累计收入9999万元", "增速52.0%领跑", "收入412.5万元，利润88万元"):
        issues = deck_design.spec_issues(deck(invented), evidence)
        assert any(item.startswith("deck:unsupported_number:") for item in issues), invented


def test_scatter_points_trace_like_any_other_figure() -> None:
    evidence = {
        "kind": "deck",
        "title": "Regions",
        "sections": [
            {
                "id": "a",
                "title": "Regions",
                "body": "",
                "rows": [
                    {"region": "West", "revenue": 398.6, "growth": 19.8},
                    {"region": "East", "revenue": 812.7, "growth": 15.1},
                ],
            }
        ],
    }

    def deck(points: list[dict[str, Any]]) -> dict[str, Any]:
        chart = {"type": "chart", "chart": "scatter", "points": points, "quadrants": True}
        return {
            "kind": "deck",
            "slides": [{"layout": "auto", "title": "Regions", "blocks": [chart]}],
        }

    traced = [
        {"label": "West", "x": 398.6, "y": 19.8},
        {"label": "East", "x": 812.7, "y": 15.1},
    ]
    assert deck_design.spec_issues(deck(traced), evidence) == []
    moved = [dict(traced[0], y=27.5), traced[1]]
    assert any("27.5" in item for item in deck_design.spec_issues(deck(moved), evidence))


def test_the_model_copy_of_the_evidence_is_masked() -> None:
    artifact = {
        "title": "Accounts",
        "parts": [
            {
                "id": "a",
                "title": "Top accounts",
                "body": "Two accounts.",
                "rows": [
                    {"email": "jane.doe@example.com", "amount": 5},
                    {"email": "li.wei@example.com", "amount": 7},
                ],
            }
        ],
    }
    local = deck_design.evidence_from(artifact, kind="deck", goal="", audience="")
    shared = deck_design.evidence_from(artifact, kind="deck", goal="", audience="", mask=True)
    assert "jane.doe@example.com" in json.dumps(local)
    assert "jane.doe@example.com" not in json.dumps(shared)
    assert shared["sections"][0]["rows"][1]["amount"] == 7


def test_tidy_keeps_the_words_and_drops_what_the_engine_must_not_take() -> None:
    skills = {"catalog": {"packs": [{"name": "consult"}]}}
    spec = {
        "kind": "doc",
        "model": "some-model",
        "provider": "some-provider",
        "style": {"pack": "made-up"},
        "slides": [
            {
                "layout": "image",
                "title": "Orders",
                "image": {"src": "https://example.com/a.jpg", "licence": "?"},
            }
        ],
    }
    out = deck_design.tidy(spec, BASELINE, skills)
    assert out["kind"] == "deck"
    assert "model" not in out
    assert "provider" not in out
    assert out["style"]["pack"] == "consult"
    assert out["slides"][0]["image"] == {"art": "gradient"}
    assert out["slides"][0]["title"] == "Orders"
    assert out["meta"]["source"] == "Netie DMS, governed query results"


def test_engine_refusals_keep_the_engine_words(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(422, json={"error": "spec", "errors": ["slide 1: layout unknown"]})

    monkeypatch.setenv("DECK_ENGINE_URL", ENGINE)
    monkeypatch.setattr(deck_engine, "_TRANSPORT", httpx.MockTransport(refuse))
    with pytest.raises(deck_engine.DeckEngineError) as exc:
        deck_engine.check({"kind": "deck", "slides": []})
    assert exc.value.code == "engine_spec"
    assert exc.value.errors == ["slide 1: layout unknown"]
    monkeypatch.delenv("DECK_ENGINE_URL")
    with pytest.raises(deck_engine.DeckEngineError) as missing:
        deck_engine.check({"kind": "deck", "slides": []})
    assert missing.value.code == "engine_url_missing"
