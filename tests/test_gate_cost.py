"""AI-FLOOR-01 gate_cost harness: raw control and join, offline (no network, no key)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "verify"))
sys.path.insert(0, str(ROOT / "scripts"))

import gate_cost  # noqa: E402
from bench.bird.baseline import ModelKeyRefused  # noqa: E402


def test_raw_body_names_role_only() -> None:
    body = gate_cost.raw_body("How many SKUs?", "TABLE inventory (sku VARCHAR)")
    assert body["role"] == "sql"
    assert "model" not in body and "provider" not in body
    with pytest.raises(ModelKeyRefused):
        gate_cost.reject_model_keys({**body, "model": "x"})


@pytest.mark.parametrize(
    ("sql", "ok"),
    [
        ("SELECT 1", True),
        ("with a as (select 1) select * from a;", True),
        ("DROP TABLE inventory", False),
        ("SELECT 1; DROP TABLE inventory", False),
        ("The answer is 12.", False),
        ("", False),
    ],
)
def test_is_select(sql: str, ok: bool) -> None:
    assert gate_cost.is_select(sql) is ok


def _fake_post(sql_by_question: dict[str, str]):
    calls: list[dict] = []

    def post(url: str, body: dict, headers: dict) -> tuple[int, dict]:
        calls.append(body)
        assert url.endswith("/v1/chat/completions")
        assert headers == {"Authorization": "Bearer ov_test"}
        question = body["messages"][1]["content"].split("<question>")[1].split("</question>")[0]
        sql = sql_by_question.get(question, "I cannot answer that.")
        return 200, {"choices": [{"message": {"content": f"```sql\n{sql}\n```"}}]}

    return post, calls


def test_raw_grades_on_grade52_gold(tmp_path: Path) -> None:
    """Right SQL is CORRECT, a wrong count is WRONG, prose is ABSTAIN. Rows, not SQL text."""
    q_sku = "How many distinct SKUs do we hold?"
    post, calls = _fake_post(
        {
            q_sku: "SELECT COUNT(DISTINCT sku) AS n FROM inventory",
        }
    )
    pack = tmp_path / "pack"
    pack.mkdir()
    (pack / "questions.yaml").write_text(
        "spaces:\n  finance: cccccccc-cccc-cccc-cccc-cccccccccccc\n"
        "questions:\n"
        f"  - {{id: a, space: finance, expect: l0, question: '{q_sku}'}}\n"
        "  - {id: b, space: finance, expect: l0, question: 'Count SKUs twice'}\n"
        "  - {id: t, space: finance, expect: refuse, refusal_expected: true,\n"
        "     question: 'shipments?'}\n",
        encoding="utf-8",
    )
    (pack / "oracles.yaml").write_text(
        "oracles:\n"
        "  a: {sql: 'SELECT COUNT(DISTINCT sku) AS sku_count FROM inventory'}\n"
        "  b: {sql: 'SELECT COUNT(DISTINCT sku) AS sku_count FROM inventory'}\n",
        encoding="utf-8",
    )
    old = (gate_cost.grade52.PACK_PATH, gate_cost.grade52.ORACLE_PATH)
    gate_cost.grade52.PACK_PATH = pack / "questions.yaml"
    gate_cost.grade52.ORACLE_PATH = pack / "oracles.yaml"
    try:
        dest = gate_cost.run_raw(
            tmp_path / "out",
            ov_url="http://ov.invalid",
            headers={"Authorization": "Bearer ov_test"},
            post=post,
        )
    finally:
        gate_cost.grade52.PACK_PATH, gate_cost.grade52.ORACLE_PATH = old
    rows = {row["id"]: row for row in gate_cost.load_jsonl(dest)}
    assert rows["a"]["bucket"] == "CORRECT" and rows["a"]["n"] == 1
    assert rows["b"]["bucket"] == "ABSTAIN" and rows["b"]["reason"] == "not_a_select"
    assert rows["t"]["trap"] is True
    assert len(calls) == 3
    # The prompt carries only the Space's granted tables.
    prompt = calls[0]["messages"][1]["content"]
    assert "TABLE inventory" in prompt and "TABLE shipments" not in prompt


def test_join_counts_gate_cost_by_reason() -> None:
    raw = [
        {"id": "a", "bucket": "CORRECT", "sql": "SELECT 1", "n": 1},
        {"id": "b", "bucket": "CORRECT", "sql": "SELECT 2", "n": 1},
        {"id": "c", "bucket": "CORRECT", "sql": "SELECT 3", "n": 1},
        {"id": "d", "bucket": "WRONG", "sql": "SELECT 4", "n": 2},
        {"id": "e", "bucket": "CORRECT", "sql": "SELECT 5", "n": 1},
        {"id": "t", "bucket": "CORRECT", "trap": True, "sql": "SELECT 6", "n": 1},
    ]
    dms = {
        "dms_sha": "abc",
        "cases": [
            {"id": "a", "bucket": "RECONFIRM", "abstain_code": "unverified_join"},
            {"id": "b", "bucket": "RECONFIRM", "abstain_code": "unverified_join"},
            {"id": "c", "bucket": "ABSTAIN", "abstain_code": "serving_deadline"},
            {"id": "d", "bucket": "CORRECT", "abstain_code": None},
            {"id": "e", "bucket": "CORRECT", "abstain_code": None},
            {"id": "t", "bucket": "REFUSAL_OK", "abstain_code": "ungranted"},
        ],
    }
    capture = {"a": {"id": "a", "env": {"sql_used": "SELECT x", "route": "reconfirm"}}}
    table = gate_cost.join(raw, dms, capture, {"a": "Q a"})
    assert table["by_gate"] == {"unverified_join": 2, "serving_deadline": 1}
    assert table["raw_correct"] == 4 and table["dms_correct"] == 2 and table["both_correct"] == 1
    assert table["dms_only"] == ["d"]
    assert table["excluded_traps_or_gold_broken"] == ["t"]
    first = table["rows"][0]
    assert first["id"] == "a" and first["dms_sql"] == "SELECT x" and first["question"] == "Q a"
    md = gate_cost.render_md(table)
    assert "`unverified_join` | 2" in md and "dms_sha=abc" in md


def test_gate_reads_the_reconfirm_reason_from_the_capture() -> None:
    case = {"id": "a", "bucket": "RECONFIRM", "abstain_code": "generated"}
    record = {
        "env": {
            "route": "generated",
            "reconfirm": {"reason_code": "unknown_measure: no measure named 'x'"},
        }
    }
    assert gate_cost.gate_of(case, record) == "unknown_measure"
    assert gate_cost.gate_of(case, {"env": {"abstain_reason": "serving_deadline_exceeded"}}) == (
        "serving_deadline_exceeded"
    )
    # The route name is not a reason.
    assert gate_cost.gate_of(case) == "RECONFIRM"


def test_raw_refuses_without_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENVAULT_API_KEY", raising=False)
    monkeypatch.delenv("CORTEX_API_KEY", raising=False)
    monkeypatch.setenv("OPENVAULT_URL", "http://ov.invalid")
    assert gate_cost.main(["raw", "--out", str(tmp_path / "o")]) == gate_cost.EXIT_CONFIG
    assert not (tmp_path / "o").exists()


def test_join_cli_writes_artifacts(tmp_path: Path) -> None:
    raw = tmp_path / "raw.jsonl"
    raw.write_text(
        json.dumps({"id": "cq_sku_count", "bucket": "CORRECT", "sql": "s", "n": 1}) + "\n"
    )
    dms = tmp_path / "grade52.json"
    dms.write_text(
        json.dumps({"dms_sha": "z", "cases": [{"id": "cq_sku_count", "bucket": "ABSTAIN"}]})
    )
    assert (
        gate_cost.main(["join", "--raw", str(raw), "--dms", str(dms), "--out", str(tmp_path / "g")])
        == 0
    )
    table = json.loads((tmp_path / "g" / "gate_cost.json").read_text())
    assert table["by_gate"] == {"ABSTAIN": 1}


def test_join_records_served_model_cost_and_class() -> None:
    """MEASURE-ARMED-01: every gate row carries the served model, wall ms, cost status
    and a failure class. cost_unknown is never shown as 0. Unlike models are flagged."""
    raw = [
        {"id": "a", "bucket": "CORRECT", "sql": "SELECT 1", "n": 1, "served_model": "claude"},
        {"id": "b", "bucket": "CORRECT", "sql": "SELECT 2", "n": 1, "served_model": "claude"},
        {"id": "c", "bucket": "CORRECT", "sql": "SELECT 3", "n": 1, "served_model": "claude"},
    ]
    dms = {
        "dms_sha": "s",
        "cases": [
            {"id": "a", "bucket": "RECONFIRM"},
            {"id": "b", "bucket": "WRONG"},
            {"id": "c", "bucket": "ABSTAIN"},
        ],
    }
    leg = {"served_provider": "groq", "served_model": "gpt-oss"}
    capture = {
        "a": {
            "env": {
                "reconfirm": {"reason_code": "explain_binder_error: Binder Error x"},
                "generate_legs": {"legs": [leg]},
            },
            "timings": {"spans_ms": {"total": 10468.7}},
        },
        "b": {"env": {"rows": [{"total": None}], "cost_usd": 0.012}},
        "c": {"env": {"abstain_reason": "insights_timeout"}},
    }
    table = gate_cost.join(raw, dms, capture)
    rows = {row["id"]: row for row in table["rows"]}
    assert rows["a"]["class"] == "context_miss" and rows["a"]["dms_served"] == ["groq/gpt-oss"]
    assert rows["a"]["wall_ms"] == 10468.7
    assert rows["a"]["cost_usd"] is None and rows["a"]["cost_status"] == "cost_unknown"
    assert rows["b"]["class"] == "non_answer" and rows["b"]["cost_usd"] == 0.012
    assert rows["c"]["class"] == "timeout" and rows["c"]["dms_served"] == ["unattributed"]
    assert table["same_model"] is False and table["cost_unknown"] == 2
    assert table["by_class"] == {"context_miss": 1, "non_answer": 1, "timeout": 1}
    md = gate_cost.render_md(table)
    assert "NOT SAME MODEL" in md and "cost_unknown" in md and "| 0 |" not in md


def test_raw_role_is_an_openvault_role_and_recorded() -> None:
    assert gate_cost.raw_body("q", "s", "reason")["role"] == "reason"
    with pytest.raises(SystemExit):
        gate_cost.raw_body("q", "s", "claude-sonnet")
