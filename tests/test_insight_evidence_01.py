"""Insight evidence pack (flag ``DMS_INSIGHT_EVIDENCE``, default off).

The pack is the hand-off from DMS answers to the deck and app generators. These
tests pin the four Accept criteria:

* schema: every pack validates against ``PACK_SCHEMA`` with the reference
  ``jsonschema`` validator and with the in-product checker, and the schema in
  ``docs/INSIGHT_EVIDENCE_PACK.md`` is byte-for-byte the one in code;
* full result: a 2,500-row result is in the pack in full (no 1000-row or
  50-row cut), with the 50-row display preview marked as a preview;
* checksum stability: the same result gives the same checksums across builds and
  re-executions, a consumer can recompute them from the pack alone, and one
  changed cell changes them;
* the route: off is a 404, on runs each question through the chat ask ladder
  with its own gate and audit row, a gate deny runs nothing.

Assertions are on the answer text and the rows the pack carries (rule 10). The
fake ask service runs real SQL on a tmp DuckDB file through the real result
store; it stands in for the model, nothing here calls a provider.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import jsonschema
import pytest
from cortex_client.gate import ComplianceDecision
from dms_core.control_plane.ask_audit import InMemoryAskAuditStore
from dms_executor import insight_evidence as ie
from dms_executor import result_store
from dms_executor.insight_evidence import AskedQuestion, build_pack, schema_errors
from fastapi.testclient import TestClient

N_ROWS = 2_500
SQL_ALL = "SELECT id, region, amount, contact_email FROM sales ORDER BY id"
SQL_TOTAL = "SELECT region, SUM(amount) AS total_amount FROM sales GROUP BY region ORDER BY region"
DOC = Path(__file__).resolve().parents[1] / "docs" / "INSIGHT_EVIDENCE_PACK.md"


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


_ALL_ROWS: dict[str, dict[str, Any]] = {}


@pytest.fixture(scope="module")
def lake(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """One lake and one result store per module: storing 2,500 rows is the slow step."""
    root = tmp_path_factory.mktemp("insight_evidence")
    before = os.environ.get("DMS_RESULT_STORE")
    result_store.reset(root / "results")
    path = root / "lake.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE sales (id INTEGER, region VARCHAR, amount DOUBLE, contact_email VARCHAR)"
    )
    con.execute(
        "INSERT INTO sales SELECT i, 'R' || (i % 4), (i % 97) * 1.25, "
        f"'person' || i || '@example.com' FROM generate_series(1, {N_ROWS}) t(i)"
    )
    con.close()
    yield path
    _ALL_ROWS.clear()
    if before is None:
        os.environ.pop("DMS_RESULT_STORE", None)
    else:
        os.environ["DMS_RESULT_STORE"] = before
    result_store.reset()


def _run(path: Path, sql: str) -> tuple[result_store.StoredResult, list[dict[str, Any]]]:
    con = duckdb.connect(str(path), read_only=True)
    try:
        stored, rows, err = result_store.execute_and_store(con, sql)
    finally:
        con.close()
    assert err is None and stored is not None and rows is not None
    return stored, rows


def _envelope(
    stored: result_store.StoredResult,
    rows: list[dict[str, Any]],
    *,
    text: str,
    values: list[dict[str, Any]],
    preview_only: bool = True,
) -> dict[str, Any]:
    """The shape the plain path serves: rows, values, sql_used and ``result``."""
    return {
        "answer_id": "ans_test",
        "audit_id": "aud_test",
        "badge": "AI_SQL_RAN",
        "abstained": False,
        "ask_mode": "live",
        "text": text,
        "sql_used": stored.sql,
        "rows": [dict(r) for r in (rows[: result_store.PREVIEW_ROWS] if preview_only else rows)],
        "values": values,
        "result": stored.public(),
    }


def _all_rows_env(path: Path) -> dict[str, Any]:
    """Executed and stored once per module; each caller gets its own copy."""
    if "env" not in _ALL_ROWS:
        _ALL_ROWS["env"] = _build_all_rows_env(path)
    return copy.deepcopy(_ALL_ROWS["env"])


def _build_all_rows_env(path: Path) -> dict[str, Any]:
    stored, rows = _run(path, SQL_ALL)
    return _envelope(
        stored,
        rows,
        text=f"There are {len(rows):,} sales rows.",
        values=[{"id": "v_count", "value": float(len(rows)), "label": "row_count"}],
    )


def _total_env(path: Path) -> dict[str, Any]:
    stored, rows = _run(path, SQL_TOTAL)
    top = max(rows, key=lambda r: r["total_amount"])
    return _envelope(
        stored,
        rows,
        text=f"Region {top['region']} has the highest total amount, {top['total_amount']}.",
        values=[{"id": "f1", "value": top["total_amount"], "label": "total_amount", "unit": "MYR"}],
        preview_only=False,
    )


def _pack(*asked: AskedQuestion, **kw: Any) -> dict[str, Any]:
    return build_pack(space_id="space-1", space_name="Sales", asked=list(asked), **kw)


def _recompute(columns: list[str], rows: list[dict[str, Any]]) -> str:
    """The documented algorithm, written out independently of the product code."""
    digest = hashlib.sha256()
    digest.update(json.dumps(columns, separators=(",", ":")).encode("utf-8"))
    for row in rows:
        digest.update(b"\n")
        digest.update(
            json.dumps(
                [row.get(c) for c in columns],
                default=str,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
        )
    return digest.hexdigest()


# --------------------------------------------------------------------------
# schema
# --------------------------------------------------------------------------


def _doc_schema() -> dict[str, Any]:
    text = DOC.read_text(encoding="utf-8")
    block = re.search(
        r"<!-- schema:begin -->\s*```json\n(.*?)```\s*<!-- schema:end -->", text, re.S
    )
    assert block, "docs/INSIGHT_EVIDENCE_PACK.md has no schema block"
    return json.loads(block.group(1))


def test_doc_schema_is_the_code_schema() -> None:
    assert _doc_schema() == json.loads(json.dumps(ie.PACK_SCHEMA))


def test_schema_is_a_valid_json_schema() -> None:
    jsonschema.Draft202012Validator.check_schema(ie.PACK_SCHEMA)


def test_pack_validates_against_schema(lake: Path) -> None:
    pack = _pack(
        AskedQuestion("How many sales rows are there?", _all_rows_env(lake)),
        AskedQuestion("Which region sells the most?", _total_env(lake)),
        AskedQuestion("Why did it fail?", None, "live_ask_timeout"),
        AskedQuestion(
            "Who is the CEO?",
            {
                "abstained": True,
                "badge": "ABSTAINED",
                "text": "I cannot answer that.",
                "abstain_reason": "no_declared_measure",
                "rows": [],
                "values": [],
            },
        ),
    )
    jsonschema.Draft202012Validator(ie.PACK_SCHEMA).validate(pack)
    assert schema_errors(pack) == []
    assert pack["summary"] == {
        "questions": 4,
        "verified": 2,
        "unverified": 0,
        "abstained": 1,
        "errors": 1,
        "predictions": 0,
    }
    # The pack is JSON as-is.
    assert json.loads(json.dumps(pack)) == pack


def test_schema_rejects_broken_packs(lake: Path) -> None:
    pack = _pack(AskedQuestion("Which region sells the most?", _total_env(lake)))
    validator = jsonschema.Draft202012Validator(ie.PACK_SCHEMA)
    broken = [
        lambda p: p.pop("content_sha256"),
        lambda p: p["answers"][0]["verification"]["judge"].update(verdict="looks_fine"),
        lambda p: p["answers"][0]["result"]["display_preview"].update(is_preview=False),
        lambda p: p["answers"][0].update(secret_note="x"),
        lambda p: p["answers"][0]["verification"].update(pack_rows_sha256="abc"),
        lambda p: p.update(schema_version="0.9"),
    ]
    for breaker in broken:
        bad = copy.deepcopy(pack)
        breaker(bad)
        assert schema_errors(bad), breaker
        assert list(validator.iter_errors(bad)), breaker


# --------------------------------------------------------------------------
# full-result guarantee
# --------------------------------------------------------------------------


def test_full_result_is_every_row_no_cut(lake: Path) -> None:
    env = _all_rows_env(lake)
    assert len(env["rows"]) == result_store.PREVIEW_ROWS  # what chat displayed
    pack = _pack(AskedQuestion("How many sales rows are there?", env))
    ans = pack["answers"][0]
    full = ans["result"]["full"]
    assert full["complete"] is True and full["inline"] is True
    assert full["source"] == "result_store"
    assert len(full["rows"]) == N_ROWS > 1000
    assert ans["result"]["row_count"] == N_ROWS
    assert [r["id"] for r in full["rows"]] == list(range(1, N_ROWS + 1))
    assert full["rows"][-1]["amount"] == (N_ROWS % 97) * 1.25
    preview = ans["result"]["display_preview"]
    assert preview["is_preview"] is True
    assert preview["rows_shown"] == len(preview["rows"]) == result_store.PREVIEW_ROWS
    assert preview["of_row_count"] == N_ROWS
    assert preview["rows"] == full["rows"][: result_store.PREVIEW_ROWS]
    ver = ans["verification"]
    assert ver["row_count"] == N_ROWS and ver["row_count_verified"] is True
    assert ver["file_sha256_verified"] is True and ver["full_result_inline"] is True
    assert ver["judge"]["verdict"] == "verified", ver["judge"]
    assert ans["answer_text"] == "There are 2,500 sales rows."
    fig = ans["figures"][0]
    assert fig["traced"] is True and fig["match"] == "row_count" and fig["unit"] == "rows"


def test_large_result_by_reference_is_not_a_silent_cut(lake: Path) -> None:
    pack = _pack(
        AskedQuestion("How many sales rows are there?", _all_rows_env(lake)),
        inline_full_rows=False,
    )
    ans = pack["answers"][0]
    full = ans["result"]["full"]
    assert full["inline"] is False and full["rows"] is None
    assert full["download"] == f"/v1/results/{ans['result']['result_id']}/download?format=parquet"
    assert ans["result"]["row_count"] == N_ROWS
    ver = ans["verification"]
    assert ver["full_result_inline"] is False and ver["pack_rows_sha256"] is None
    # The stored file and its count still describe every row, not the preview.
    assert ver["row_count"] == N_ROWS and ver["row_count_verified"] is True
    assert ver["file_sha256_verified"] is True and len(ver["file_sha256"]) == 64
    assert ans["result"]["display_preview"]["rows_shown"] == result_store.PREVIEW_ROWS
    assert ans["result"]["display_preview"]["of_row_count"] == N_ROWS
    assert ver["judge"]["verdict"] == "verified"
    assert schema_errors(pack) == []


def test_envelope_rows_without_a_stored_result_are_not_called_complete(lake: Path) -> None:
    env = _total_env(lake)
    env.pop("result")
    ans = _pack(AskedQuestion("Which region sells the most?", env))["answers"][0]
    assert ans["result"]["full"]["complete"] is False
    assert ans["result"]["full"]["source"] == "envelope"
    assert ans["verification"]["judge"]["verdict"] == "unverified"
    assert "no_stored_result" in ans["verification"]["judge"]["reasons"]


# --------------------------------------------------------------------------
# checksum stability
# --------------------------------------------------------------------------


def test_checksums_are_stable_and_recomputable(lake: Path) -> None:
    env_a = _total_env(lake)
    env_b = _total_env(lake)  # the same SQL executed and stored again
    assert env_a["result"]["id"] != env_b["result"]["id"]
    p1 = _pack(AskedQuestion("Which region sells the most?", env_a))
    p2 = _pack(AskedQuestion("Which region sells the most?", env_a))
    p3 = _pack(AskedQuestion("Which region sells the most?", env_b))
    assert p1["pack_id"] != p2["pack_id"]
    assert p1["content_sha256"] == p2["content_sha256"] == ie.content_sha256(p1)
    v1, v3 = p1["answers"][0]["verification"], p3["answers"][0]["verification"]
    assert v1["pack_rows_sha256"] == v3["pack_rows_sha256"]
    assert v1["stored_sha256"] == v3["stored_sha256"]
    res = p1["answers"][0]["result"]
    assert v1["pack_rows_sha256"] == _recompute(res["columns"], res["full"]["rows"])
    # One changed cell changes the checksum.
    rows = copy.deepcopy(res["full"]["rows"])
    rows[0]["total_amount"] = rows[0]["total_amount"] + 0.01
    assert _recompute(res["columns"], rows) != v1["pack_rows_sha256"]


def test_tampered_stored_file_is_not_verified(lake: Path) -> None:
    env = _total_env(lake)
    stored = result_store.get(env["result"]["id"])
    blob = stored.parquet_path.read_bytes()
    # Uncompressed Parquet: edit one stored cell in place, the file stays readable.
    assert blob.count(b"R1") >= 1
    stored.parquet_path.write_bytes(blob.replace(b"R1", b"R9", 1))
    ans = _pack(AskedQuestion("Which region sells the most?", env))["answers"][0]
    assert ans["verification"]["file_sha256_verified"] is False
    assert ans["verification"]["judge"]["verdict"] == "unverified"
    assert "file_checksum_mismatch" in ans["verification"]["judge"]["reasons"]


# --------------------------------------------------------------------------
# figures, judge, masking, secrets
# --------------------------------------------------------------------------


def test_figures_carry_units_and_the_backing_cell(lake: Path) -> None:
    env = _total_env(lake)
    ans = _pack(AskedQuestion("Which region sells the most?", env))["answers"][0]
    fig = ans["figures"][0]
    assert fig["unit"] == "MYR" and fig["unit_source"] == "envelope"
    assert fig["column"] == "total_amount" and fig["match"] == "exact"
    row = ans["result"]["full"]["rows"][fig["row_index"]]
    assert row["total_amount"] == fig["value"]
    assert str(fig["value"]) in ans["answer_text"]
    assert ans["sql"] == SQL_TOTAL and ans["served_sql"] == SQL_TOTAL


def test_untraced_figure_is_unverified(lake: Path) -> None:
    env = _total_env(lake)
    env["values"] = [{"id": "f1", "value": 123456789.5, "label": "invented"}]
    ans = _pack(AskedQuestion("Which region sells the most?", env))["answers"][0]
    assert ans["figures"][0]["traced"] is False
    assert ans["verification"]["judge"]["verdict"] == "unverified"
    assert "figure_not_traced:f1" in ans["verification"]["judge"]["reasons"]


def test_demo_fallback_is_never_verified(lake: Path) -> None:
    env = _total_env(lake)
    env["ask_mode"] = "demo"
    env["demo_fallback_banner"] = "fallback"
    ans = _pack(AskedQuestion("Which region sells the most?", env))["answers"][0]
    assert ans["verification"]["judge"]["verdict"] == "unverified"
    assert "demo_fallback" in ans["verification"]["judge"]["reasons"]


def test_sql_that_did_not_produce_the_rows_is_unverified(lake: Path) -> None:
    env = _total_env(lake)
    env["sql_used"] = "SELECT 1"
    ans = _pack(AskedQuestion("Which region sells the most?", env))["answers"][0]
    assert ans["sql"] == SQL_TOTAL  # the statement that produced the stored rows
    assert "sql_differs_from_served" in ans["verification"]["judge"]["reasons"]


def test_pii_is_masked_in_full_rows_and_preview(lake: Path) -> None:
    pack = _pack(AskedQuestion("How many sales rows are there?", _all_rows_env(lake)))
    ans = pack["answers"][0]
    assert "contact_email" in ans["result"]["masked_columns"]
    blob = json.dumps(pack)
    assert "@example.com" not in blob
    for row in ans["result"]["full"]["rows"] + ans["result"]["display_preview"]["rows"]:
        assert str(row["contact_email"]).startswith("DMSMASK_")
    # Masking is deterministic, so the masked checksum is stable too.
    again = _pack(AskedQuestion("How many sales rows are there?", _all_rows_env(lake)))
    assert (
        again["answers"][0]["verification"]["pack_rows_sha256"]
        == ans["verification"]["pack_rows_sha256"]
    )


def test_column_the_envelope_masked_stays_masked(lake: Path) -> None:
    env = _total_env(lake)
    for row in env["rows"]:
        row["region"] = "DMSMASK_unknown_01"
    ans = _pack(AskedQuestion("Which region sells the most?", env))["answers"][0]
    assert "region" in ans["result"]["masked_columns"]
    assert all(r["region"].startswith("DMSMASK_") for r in ans["result"]["full"]["rows"])


def test_no_secret_reaches_the_pack(lake: Path) -> None:
    env = _total_env(lake)
    env["text"] = env["text"] + " key ov_live_ABCDEFGH12345678 Bearer sk-abcdefgh12345678"
    pack = _pack(AskedQuestion("Which region sells the most? ov_question_ABCDEFGH1234", env))
    blob = json.dumps(pack)
    assert "ov_live_ABCDEFGH12345678" not in blob
    assert "sk-abcdefgh12345678" not in blob
    assert "ov_question_ABCDEFGH1234" not in blob
    assert "[redacted]" in pack["answers"][0]["answer_text"]


def test_abstained_answer_has_no_figures() -> None:
    env = {
        "abstained": True,
        "badge": "ABSTAINED",
        "text": "I could not answer.",
        "abstain_reason": "unverified_join:fanout",
        "rows": [],
        "values": [{"id": "v0", "value": 5.0, "label": "x"}],
    }
    ans = _pack(AskedQuestion("Q", env))["answers"][0]
    assert ans["status"] == "abstained" and ans["figures"] == []
    judge = ans["verification"]["judge"]
    assert judge["verdict"] == "abstained" and judge["abstain_reason"] == "unverified_join:fanout"


def test_predictions_are_attached_without_rows() -> None:
    doc = {
        "run_id": "a" * 32,
        "status": "succeeded",
        "question": "Forecast monthly amount",
        "space_id": "space-1",
        "actor": "x",
        "card": {
            "task": "forecast",
            "proven_solution": True,
            "winner": "seasonal_naive",
            "baseline": "naive",
            "result_metric": {"name": "rmse", "value": 1.5, "split": "held_out"},
            "baseline_metric": {"name": "rmse", "value": 2.0, "split": "held_out"},
            "row_count": 36,
            "forward": {"horizon": 2, "predicted": [10.0, 11.0], "low": [9.0, 10.0]},
            "models": [{"name": "seasonal_naive", "held_out": 1.5, "selection": 1.4}],
            "audit": {"sql_sha256": "f" * 64},
            "insights": "Amount should rise.",
        },
    }
    pack = _pack(ml_runs=[doc])
    pred = pack["predictions"][0]
    assert pred["forward"]["predicted"] == [10.0, 11.0]
    assert pred["proven_solution"] is True and pred["sql_sha256"] == "f" * 64
    assert pred["models"] == [{"name": "seasonal_naive", "held_out": 1.5}]
    assert "actor" not in pred
    assert pack["summary"]["predictions"] == 1
    jsonschema.Draft202012Validator(ie.PACK_SCHEMA).validate(pack)


# --------------------------------------------------------------------------
# the route
# --------------------------------------------------------------------------


class _Space:
    def __init__(self, space_id: str) -> None:
        self.id = space_id
        self.name = "Sales"


class _Spaces:
    def get(self, space_id: str) -> _Space | None:
        return _Space(space_id) if space_id == "space-1" else None


class _FakeAsk:
    """Runs the SQL a test assigns to each question; stands in for the model."""

    def __init__(self, lake: Path) -> None:
        self.lake = lake
        self.calls: list[str] = []

    def demo_ask(self, question: str, **_: Any) -> None:
        return None

    def live_ask(self, question: str, **kw: Any) -> dict[str, Any]:
        self.calls.append(question)
        if "total" in question:
            return _total_env(self.lake)
        if "rows" in question:
            return _all_rows_env(self.lake)
        raise RuntimeError("engine down")

    def close(self) -> None:
        return None


def _allow(**_: Any) -> ComplianceDecision:
    return ComplianceDecision(allowed=True, reason="ok", action="x", event_id="evt-1")


def _client(
    monkeypatch: pytest.MonkeyPatch, lake: Path, *, on: bool, gate: Any = _allow
) -> tuple[TestClient, _FakeAsk, InMemoryAskAuditStore, list[dict[str, Any]]]:
    from dms_api import deps
    from dms_api.app import create_app

    if on:
        monkeypatch.setenv("DMS_INSIGHT_EVIDENCE", "1")
    else:
        monkeypatch.delenv("DMS_INSIGHT_EVIDENCE", raising=False)
    seen: list[dict[str, Any]] = []

    def _gate(**kw: Any) -> ComplianceDecision:
        seen.append(kw)
        return gate(**kw)

    monkeypatch.setattr("dms_api.routes.insight_evidence.compliance_gate", _gate)
    app = create_app()
    fake = _FakeAsk(lake)
    audit = InMemoryAskAuditStore()
    cortex = object()

    def _cortex() -> Any:
        yield cortex

    app.dependency_overrides[deps.get_ask_service] = lambda: fake
    app.dependency_overrides[deps.get_space_store] = lambda: _Spaces()
    app.dependency_overrides[deps.get_cortex_client] = _cortex
    app.dependency_overrides[deps.get_ask_audit_store] = lambda: audit
    return TestClient(app), fake, audit, seen


_BODY = {
    "space_id": "space-1",
    "questions": ["What is the total by region?", "How many rows are there?", "Why?"],
}


def test_route_absent_when_flag_off(monkeypatch: pytest.MonkeyPatch, lake: Path) -> None:
    client, fake, _, seen = _client(monkeypatch, lake, on=False)
    resp = client.post("/v1/insight-evidence/pack", json=_BODY)
    assert resp.status_code == 404
    assert fake.calls == [] and seen == []
    assert "/v1/insight-evidence/pack" not in client.get("/openapi.json").text


def test_route_builds_a_pack(monkeypatch: pytest.MonkeyPatch, lake: Path) -> None:
    client, fake, audit, seen = _client(monkeypatch, lake, on=True)
    resp = client.post("/v1/insight-evidence/pack", json=_BODY)
    assert resp.status_code == 200, resp.text
    pack = resp.json()
    jsonschema.Draft202012Validator(ie.PACK_SCHEMA).validate(pack)
    assert fake.calls == _BODY["questions"]
    # One pack gate, then one chat.ask gate per question.
    assert [g["action"] for g in seen] == ["insight_evidence.pack"] + ["chat.ask"] * 3
    assert len(audit.list_between(since=None, until=None, limit=100)) == 3
    totals, listing, failed = pack["answers"]
    assert totals["verification"]["judge"]["verdict"] == "verified"
    assert totals["answer_text"].startswith("Region ")
    assert len(listing["result"]["full"]["rows"]) == N_ROWS
    assert listing["result"]["display_preview"]["rows_shown"] == result_store.PREVIEW_ROWS
    assert failed["status"] == "error" and failed["result"] is None
    assert pack["space"] == {"id": "space-1", "name": "Sales"}
    assert pack["summary"]["verified"] == 2 and pack["summary"]["errors"] == 1


def test_route_gate_deny_runs_nothing(monkeypatch: pytest.MonkeyPatch, lake: Path) -> None:
    def deny(**_: Any) -> ComplianceDecision:
        return ComplianceDecision(
            allowed=False, reason="policy_denied", action="x", event_id="evt-2"
        )

    client, fake, audit, _ = _client(monkeypatch, lake, on=True, gate=deny)
    resp = client.post("/v1/insight-evidence/pack", json=_BODY)
    assert resp.status_code == 403
    assert fake.calls == [] and audit.list_between(since=None, until=None, limit=100) == []


def test_route_unknown_space_and_bad_body(monkeypatch: pytest.MonkeyPatch, lake: Path) -> None:
    client, fake, _, _ = _client(monkeypatch, lake, on=True)
    assert (
        client.post("/v1/insight-evidence/pack", json={**_BODY, "space_id": "nope"}).status_code
        == 404
    )
    assert (
        client.post(
            "/v1/insight-evidence/pack", json={"space_id": "space-1", "questions": []}
        ).status_code
        == 422
    )
    assert client.post("/v1/insight-evidence/pack", json={**_BODY, "extra": 1}).status_code == 422
    assert (
        client.post(
            "/v1/insight-evidence/pack", json={**_BODY, "ml_run_ids": ["b" * 32]}
        ).status_code
        == 404
    )
    assert fake.calls == []
