"""DMS_FIGURE_DRILL. Default off. Paged drill-through, envelope pass-through.

Offline: a fake Cortex, no model call. Flag off is byte-identical to the
existing token-only dump. Not PASS.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from cortex_client.models import AskResponse, DrillthroughRequest, DrillthroughResponse
from dms_api.app import create_app
from dms_api.figure_drill import (
    FLAG,
    MAX_LIMIT,
    DrillthroughRefused,
    drop_ungranted,
    enabled,
    mint_permalink,
    page_drillthrough,
)
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_executor import map_ask_response_to_envelope
from dms_executor.envelope import assert_envelope_valid
from fastapi.testclient import TestClient

_SPACE_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_SPACE_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_CALLER_A = "11111111-1111-1111-1111-111111111111"
_CALLER_B = "22222222-2222-2222-2222-222222222222"
_TOKEN_A = "dt_space_a_token"
_ROWS = [
    {"warehouse_id": 1, "qty": 8, "secret_ssn": "900101-01-1234"},
    {"warehouse_id": 2, "qty": 4, "secret_ssn": "900101-01-5678"},
    {"warehouse_id": 3, "qty": 2, "secret_ssn": "900101-01-0000"},
]


def _allow(**kwargs: Any) -> ComplianceDecision:
    return ComplianceDecision(
        allowed=True, reason="ok", action=str(kwargs.get("action") or "chat.drillthrough")
    )


class FakeCortex:
    base_url = "http://cortex.test"
    api_key = "ov_test_figure_drill"

    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.payloads: list[dict[str, Any]] = []
        self.space_by_token = {_TOKEN_A: _SPACE_A}
        self.expired: set[str] = set()
        self.rows = [dict(r) for r in _ROWS]
        self.granted_columns = ["warehouse_id", "qty"]
        self.figure_pages: dict[str, list[dict[str, Any]]] = {}

    def _page(self, payload: dict[str, Any]) -> dict[str, Any]:
        token = str(payload.get("token") or "")
        if token in self.expired:
            raise DrillthroughRefused("token_expired", message="permalink expired")
        space = self.space_by_token.get(token, _SPACE_A)
        rows = self.figure_pages.get(str(payload.get("figure_ref") or ""), self.rows)
        return {
            "answer_id": "ans_dt",
            "session_id": "ses_dt",
            "sql_used": "SELECT warehouse_id, qty FROM stock",
            "row_count": len(rows),
            "rows": [dict(r) for r in rows],
            "space_id": space,
            "granted_columns": list(self.granted_columns),
        }

    def drillthrough(self, req: DrillthroughRequest) -> DrillthroughResponse:
        self.calls.append(req)
        raw = self._page({"token": req.token})
        return DrillthroughResponse.model_validate(
            {
                "answer_id": raw["answer_id"],
                "sql_used": raw["sql_used"],
                "rows": raw["rows"],
            }
        )

    def drillthrough_dict(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.payloads.append(dict(payload))
        return self._page(payload)


def _client(fake: FakeCortex, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("dms_api.routes.chat.compliance_gate", _allow)
    app = create_app()
    app.state.cortex = fake
    return TestClient(app)


def _flag_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    monkeypatch.setenv("DMS_ACTOR_USER_ID", _CALLER_A)
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("CORTEX_API_KEY", "ov_test_figure_drill")


def _flag_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")


@pytest.fixture(autouse=True)
def _reset_onto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORTEX_API_KEY", "ov_test_figure_drill")
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _seed_label_and_pii() -> None:
    data = ontology_data_store()
    stored = data.store_proposal(
        {
            "status": "proposed",
            "import_items": [
                {
                    "kind": "object",
                    "payload": {
                        "name": "warehouse",
                        "relation": "warehouses",
                        "key": ["warehouse_id"],
                        "label": "name",
                    },
                },
                {
                    "kind": "pii",
                    "payload": {"name": "warehouses.secret_ssn", "column": "secret_ssn"},
                },
            ],
        },
        created_by="steward",
        space_id=_SPACE_A,
    )
    for item in stored["items"]:
        assert data.approve(item["id"], actor="steward") is not None


def test_padded_flag_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, " 1 ")
    monkeypatch.setenv("DMS_ACTOR_USER_ID", _CALLER_A)
    assert enabled() is False
    fake = FakeCortex()
    client = _client(fake, monkeypatch)
    res = client.post(
        "/v1/chat/drillthrough",
        json={"token": _TOKEN_A, "offset": 0, "limit": 1},
    )
    assert res.status_code == 200
    assert "permalink_token" not in res.json()
    assert fake.payloads == []
    monkeypatch.setenv(FLAG, "1\n")
    assert enabled() is False


def test_hmac_unconfigured_refuses_mint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    monkeypatch.delenv("DMS_OV_SERVICE_TOKEN", raising=False)
    with pytest.raises(DrillthroughRefused) as exc:
        mint_permalink(
            inner=_TOKEN_A,
            space_id=_SPACE_A,
            caller=_CALLER_A,
            figure_ref=None,
        )
    assert exc.value.code == "hmac_unconfigured"
    assert exc.value.status == 503


def test_flag_off_response_is_byte_identical(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_off(monkeypatch)
    fake = FakeCortex()
    client = _client(fake, monkeypatch)
    only_token = client.post("/v1/chat/drillthrough", json={"token": _TOKEN_A})
    extra = client.post(
        "/v1/chat/drillthrough",
        json={
            "token": _TOKEN_A,
            "figure_ref": "qty:warehouse_id=1",
            "offset": 0,
            "limit": 1,
        },
    )
    assert only_token.status_code == 200
    assert extra.status_code == 200
    assert only_token.content == extra.content
    body = only_token.json()
    assert "permalink_token" not in body
    assert "label_columns" not in body
    assert "columns" not in body
    assert "total" not in body
    assert fake.payloads == []


def test_flag_words_keep_flag_off_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "true")
    fake = FakeCortex()
    client = _client(fake, monkeypatch)
    res = client.post("/v1/chat/drillthrough", json={"token": _TOKEN_A})
    assert res.status_code == 200
    assert "permalink_token" not in res.json()


def test_flag_on_pages_and_permalink(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_on(monkeypatch)
    _seed_label_and_pii()
    fake = FakeCortex()
    client = _client(fake, monkeypatch)
    res = client.post(
        "/v1/chat/drillthrough",
        json={"token": _TOKEN_A, "figure_ref": "qty:warehouse_id=1", "offset": 0, "limit": 2},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total"] == 3
    assert body["offset"] == 0
    assert body["limit"] == 2
    assert len(body["rows"]) == 2
    assert body["columns"] == ["warehouse_id", "qty"]
    assert body["label_columns"] == [
        {"column": "warehouse_id", "label": "name", "relation": "warehouses"}
    ]
    assert "secret_ssn" not in body["columns"]
    for row in body["rows"]:
        assert "secret_ssn" not in row
    token = body["permalink_token"]
    assert isinstance(token, str) and token.startswith("dth1.")
    again = client.post("/v1/chat/drillthrough", json={"token": token, "offset": 2, "limit": 2})
    assert again.status_code == 200, again.text
    page = again.json()
    assert page["total"] == 3
    assert len(page["rows"]) == 1
    assert page["rows"][0]["warehouse_id"] == 3


def test_space_a_token_cannot_read_space_b(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_on(monkeypatch)
    fake = FakeCortex()
    link = mint_permalink(
        inner=_TOKEN_A,
        space_id=_SPACE_A,
        caller=_CALLER_A,
        figure_ref="qty:warehouse_id=1",
        granted=["warehouse_id", "qty"],
    )
    monkeypatch.setenv("DMS_ACTOR_USER_ID", _CALLER_B)
    client = _client(fake, monkeypatch)
    res = client.post("/v1/chat/drillthrough", json={"token": link})
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "space_mismatch"
    assert fake.payloads == []


def test_forged_filter_on_masked_column_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_on(monkeypatch)
    _seed_label_and_pii()
    fake = FakeCortex()
    client = _client(fake, monkeypatch)
    res = client.post(
        "/v1/chat/drillthrough",
        json={
            "token": _TOKEN_A,
            "filter": {"column": "secret_ssn", "op": "eq", "value": "x"},
        },
    )
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "masked_column_filter"
    assert fake.payloads == []


def test_any_client_filter_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_on(monkeypatch)
    fake = FakeCortex()
    client = _client(fake, monkeypatch)
    res = client.post(
        "/v1/chat/drillthrough",
        json={"token": _TOKEN_A, "filter": {"column": "warehouse_id", "op": "eq", "value": 1}},
    )
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "forged_filter"


def test_offset_limit_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_on(monkeypatch)
    fake = FakeCortex()
    many = [{"warehouse_id": i, "qty": i} for i in range(250)]
    fake.rows = many
    client = _client(fake, monkeypatch)
    res = client.post(
        "/v1/chat/drillthrough",
        json={"token": _TOKEN_A, "offset": 0, "limit": 10_000},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["limit"] == MAX_LIMIT
    assert len(body["rows"]) == MAX_LIMIT
    assert body["total"] == 250


def test_tampered_permalink_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_on(monkeypatch)
    fake = FakeCortex()
    link = mint_permalink(
        inner=_TOKEN_A,
        space_id=_SPACE_A,
        caller=_CALLER_A,
        figure_ref=None,
    )
    # dth1.<body>.<sig>. SHA256 urlsafe b64 is 43 chars; the last char's
    # low 2 bits are padding, so a last-char swap can still verify.
    kind, body_b64, sig_b64 = link.split(".")
    assert kind == "dth1" and body_b64 and sig_b64
    flipped = "A" if body_b64[0] != "A" else "B"
    bad = f"{kind}.{flipped}{body_b64[1:]}.{sig_b64}"
    client = _client(fake, monkeypatch)
    res = client.post("/v1/chat/drillthrough", json={"token": bad})
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "token_invalid"
    assert fake.payloads == []


def test_replayed_token_after_expiry_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_on(monkeypatch)
    fake = FakeCortex()
    link = mint_permalink(
        inner=_TOKEN_A,
        space_id=_SPACE_A,
        caller=_CALLER_A,
        figure_ref=None,
        now=1_000_000.0,
        ttl_s=10,
    )
    monkeypatch.setattr("dms_api.figure_drill.time.time", lambda: 1_000_020.0)
    client = _client(fake, monkeypatch)
    res = client.post("/v1/chat/drillthrough", json={"token": link})
    assert res.status_code == 403
    assert res.json()["detail"]["code"] == "token_expired"
    assert fake.payloads == []


def test_page_never_returns_a_column_outside_the_grant() -> None:
    rows = drop_ungranted(
        [dict(r) for r in _ROWS],
        granted={"warehouse_id", "qty"},
    )
    assert rows[0] == {"warehouse_id": 1, "qty": 8}
    assert all("secret_ssn" not in r for r in rows)


def test_envelope_flag_off_drops_proof_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    _flag_off(monkeypatch)
    resp = AskResponse.model_validate(
        {
            "answer": "Total was 42.",
            "audit_id": "aud_dt",
            "route": "certified_metric",
            "provenance": {"badge": "certified_metric", "layer": "L0"},
            "sql_used": "SELECT 42",
            "rows": [{"n": 42.0}],
            "drillthrough_token": "dt_live_token",
            "contributing_sources": [{"ref_id": "src_1", "contribution_pct": 100}],
            "figure_drill": [
                {
                    "figure_ref": "n",
                    "token": "dt_fig_n",
                    "filter": {"column": "n", "op": "eq", "value": 42},
                    "row_count": 1,
                }
            ],
            "refusal_evidence": [
                {
                    "code": "missing_key",
                    "label": "2 of 10 rows point at missing locations",
                    "numerator": 2,
                    "denominator": 10,
                    "source_table": "stock",
                    "source_column": "location_id",
                }
            ],
        }
    )
    env = map_ask_response_to_envelope(resp, space_id="sp_x", session_id="ses_1")
    assert "figure_drill" not in env
    assert "refusal_evidence" not in env
    assert_envelope_valid(env)


def test_envelope_flag_on_passes_proof_fields_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flag_on(monkeypatch)
    figure_drill = [
        {
            "figure_ref": "n",
            "token": "dt_fig_n",
            "filter": {"column": "n", "op": "eq", "value": 42},
            "row_count": 1,
        }
    ]
    refusal = [
        {
            "code": "missing_key",
            "label": "2 of 10 rows point at missing locations",
            "numerator": 2,
            "denominator": 10,
            "source_table": "stock",
            "source_column": "location_id",
        }
    ]
    resp = AskResponse.model_validate(
        {
            "answer": "Total was 42.",
            "audit_id": "aud_dt",
            "route": "certified_metric",
            "provenance": {"badge": "certified_metric", "layer": "L0"},
            "sql_used": "SELECT 42",
            "rows": [{"n": 42.0}],
            "drillthrough_token": "dt_live_token",
            "contributing_sources": [{"ref_id": "src_1", "contribution_pct": 100}],
            "figure_drill": figure_drill,
            "refusal_evidence": refusal,
        }
    )
    env = map_ask_response_to_envelope(resp, space_id="sp_x", session_id="ses_1")
    assert env["figure_drill"] == figure_drill
    assert env["refusal_evidence"] == refusal
    assert_envelope_valid(env)


def test_flag_off_ask_mapping_bytes_match_without_proof_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _flag_off(monkeypatch)
    base = {
        "answer": "Total was 42.",
        "audit_id": "aud_dt",
        "route": "certified_metric",
        "provenance": {"badge": "certified_metric", "layer": "L0"},
        "sql_used": "SELECT 42",
        "rows": [{"n": 42.0}],
        "drillthrough_token": "dt_live_token",
        "contributing_sources": [{"ref_id": "src_1", "contribution_pct": 100}],
    }
    left = map_ask_response_to_envelope(
        AskResponse.model_validate(base), space_id="sp_x", session_id="ses_1"
    )
    right = map_ask_response_to_envelope(
        AskResponse.model_validate(
            {
                **base,
                "figure_drill": [
                    {"figure_ref": "n", "token": "dt_x", "filter": {}, "row_count": 1}
                ],
                "refusal_evidence": [
                    {
                        "code": "missing_key",
                        "label": "1 of 2 rows point at missing locations",
                        "numerator": 1,
                        "denominator": 2,
                        "source_table": "stock",
                        "source_column": "location_id",
                    }
                ],
            }
        ),
        space_id="sp_x",
        session_id="ses_1",
    )
    left.pop("as_of", None)
    right.pop("as_of", None)
    assert json.dumps(left, sort_keys=True, default=str) == json.dumps(
        right, sort_keys=True, default=str
    )


def test_page_drillthrough_forwards_figure_ref() -> None:
    fake = FakeCortex()
    fake.figure_pages["qty:warehouse_id=1"] = [_ROWS[0]]
    out = page_drillthrough(
        fake,
        token=_TOKEN_A,
        figure_ref="qty:warehouse_id=1",
        offset=0,
        limit=25,
        client_filter=None,
        granted={"warehouse_id", "qty"},
        space_id=_SPACE_A,
    )
    assert fake.payloads[0]["figure_ref"] == "qty:warehouse_id=1"
    assert out["total"] == 1
    assert out["rows"] == [{"warehouse_id": 1, "qty": 8}]
