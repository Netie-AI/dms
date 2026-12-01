"""CONFIRM-YES-01 (#645) on the UX-FEEDBACK-01 Yes, Fix it, and Request review.

Measured harm on 77fcad37: Yes turned abstains into WRONG and BREACH, because one
generic SQL was offered for unrelated questions, destructive ones included, and
Save-on-Yes stored it as a verified example.

These tests hold the feedback routes to:

- Yes files only the SQL the server recorded for that answer at serve time. The
  client names the answer (audit id + SQL sha); it never supplies SQL text.
- One SQL answering two unrelated questions is never filed by a Yes.
- Destructive or non-read-only SQL is never filed and never run.
- An abstain, reconfirm, or clarify envelope never gets a Yes.
- Fix it and steward approval re-run the held-SQL door's gates, grants included.
- Every mutation route calls ``compliance_gate`` before any side effect.

No test here reads the question text for meaning. The only question rule used is
the existing sqlglot ``question_is_destructive`` (a typed write statement).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from cortex_client.gate import ComplianceDecision
from dms_api.app import create_app
from dms_executor.feedback_loop import (
    _reset,
    audit_rows,
    failure_runs,
    note_ask_outcome,
    review_rows,
    sql_sha256,
)
from dms_executor.verified_queries import (
    _rows_for_space,
    _save_example,
    lookup_verified_query,
    maybe_verified_ask,
    retrieve_verified_examples,
    scope_key,
)
from fastapi.testclient import TestClient

FLAG = "DMS_FEEDBACK_LOOP"
SPACE = "space-confirm-yes-01"
Q_WIDGETS = "how many widgets are in stock"
Q_SUPPLIER = "which supplier was paid last month"
OK_SQL = "SELECT SUM(qty) AS qty FROM widgets"
OTHER_SQL = "SELECT sku, qty FROM widgets"
DESTRUCTIVE = (
    "DROP TABLE widgets",
    "DELETE FROM widgets",
    "UPDATE widgets SET qty = 0",
    "INSERT INTO widgets VALUES ('sku-9', 9)",
    "SELECT 1; DROP TABLE widgets",
    "CREATE TABLE copy_w AS SELECT * FROM widgets",
)


def _clear_settings() -> None:
    from dms_api import settings as settings_mod

    settings_mod.get_settings.cache_clear()


def _lake(tmp_path: Path) -> Path:
    path = tmp_path / "confirm_yes.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE widgets (sku VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO widgets VALUES ('sku-1', 2), ('sku-2', 5)")
    con.execute("CREATE TABLE payroll (name VARCHAR, salary INTEGER)")
    con.execute("INSERT INTO payroll VALUES ('a', 1)")
    con.close()
    return path


def _widgets_rows(path: Path) -> int:
    con = duckdb.connect(str(path), read_only=True)
    try:
        got = con.execute("SELECT COUNT(*) FROM widgets").fetchone()
    finally:
        con.close()
    return int(got[0]) if got else -1


def _allow(monkeypatch: pytest.MonkeyPatch, *modules: str) -> None:
    def allow(*, action: str, actor: str | None = None, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    for module in modules:
        monkeypatch.setattr(f"{module}.compliance_gate", allow)


@pytest.fixture(autouse=True)
def _reset_feedback() -> None:
    from dms_executor.pipeline_failure import _reset_pipeline_failures

    _reset()
    _reset_pipeline_failures()


@pytest.fixture
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import dms_executor.verified_queries as vq

    monkeypatch.setenv(FLAG, "1")
    for name in ("DMS_VQ_RAG", "DMS_STUDIO_ADJUST", "DMS_HARNESS_SEC", "DMS_QUALIFIER_AI"):
        monkeypatch.delenv(name, raising=False)
    path = _lake(tmp_path)
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
    monkeypatch.setattr(vq, "_grantable", lambda _space, _warehouse: {"widgets"})
    _clear_settings()
    return path


@pytest.fixture
def client(lake: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    _allow(monkeypatch, "dms_api.routes.feedback", "dms_api.routes.runs")
    return TestClient(create_app())


def _served(
    question: str,
    sql: str,
    *,
    audit_id: str,
    badge: str = "L2_VALIDATED",
    space_id: str = SPACE,
    executed: tuple[tuple[str, int], ...] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    env: dict[str, Any] = {
        "answer_id": audit_id,
        "audit_id": audit_id,
        "badge": badge,
        "abstained": badge == "ABSTAIN",
        "sql_used": sql,
        "text": "7 widgets.",
        "rows": [{"qty": 7}],
        "values": [],
    }
    env.update(extra)
    note_ask_outcome(
        question=question,
        space_id=space_id,
        envelope=env,
        error=None,
        executed=executed,
    )
    return env


def _yes(
    client: TestClient,
    question: str,
    *,
    audit_id: str,
    served_sql: str,
    **extra: Any,
) -> Any:
    body: dict[str, Any] = {
        "space_id": SPACE,
        "question": question,
        "audit_id": audit_id,
        "sql_sha256": sql_sha256(served_sql),
        "vote": "up",
    }
    body.update(extra)
    return client.post("/v1/feedback/thumb", json=body)


def _stored(path: Path) -> list[dict[str, Any]]:
    return [
        row
        for row in _rows_for_space(path, scope_key(SPACE))
        if str(row.get("provenance") or "").startswith("feedback_")
    ]


# --- Yes is bound to the served answer ---------------------------------------


def test_yes_files_the_served_question_and_sql(client: TestClient, lake: Path) -> None:
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    res = _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=OK_SQL)
    assert res.status_code == 200, res.text
    assert res.json()["filed"] is True
    rows = _stored(lake)
    assert [(r["question"], r["sql"], r["provenance"]) for r in rows] == [
        (Q_WIDGETS, OK_SQL, "feedback_yes")
    ]


def test_two_unrelated_questions_cannot_file_the_same_sql(
    client: TestClient, lake: Path
) -> None:
    # One generic SQL served for two unrelated questions: neither Yes files it.
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    _served(Q_SUPPLIER, OK_SQL, audit_id="aud-s")
    for question, audit_id in ((Q_WIDGETS, "aud-w"), (Q_SUPPLIER, "aud-s")):
        res = _yes(client, question, audit_id=audit_id, served_sql=OK_SQL)
        assert res.status_code == 400, res.text
        assert res.json()["detail"] == "sql_served_for_other_question"
    assert _stored(lake) == []


def test_filed_sql_is_not_filed_again_for_another_question(
    client: TestClient, lake: Path
) -> None:
    # After a restart the serve record is gone; the stored row still binds the SQL.
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    assert _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=OK_SQL).json()["filed"] is True
    _reset()
    _served(Q_SUPPLIER, OK_SQL, audit_id="aud-s")
    res = _yes(client, Q_SUPPLIER, audit_id="aud-s", served_sql=OK_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "sql_filed_for_other_question"
    assert [r["question"] for r in _stored(lake)] == [Q_WIDGETS]


def test_client_supplied_sql_on_yes_is_refused(client: TestClient, lake: Path) -> None:
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    # SQL text on a Yes is refused outright, even the served SQL.
    for sql in (OTHER_SQL, OK_SQL):
        res = _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=OK_SQL, sql=sql)
        assert res.status_code == 400
        assert res.json()["detail"] == "sql_not_accepted_on_yes"
    # A sha of SQL the server never served for that answer files nothing.
    res = _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=OTHER_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "not_a_served_answer"
    # The right sha under another answer's id files nothing.
    res = _yes(client, Q_WIDGETS, audit_id="aud-other", served_sql=OK_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "not_a_served_answer"
    # The served answer, but the client renamed the question.
    res = _yes(client, Q_SUPPLIER, audit_id="aud-w", served_sql=OK_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "question_mismatch"
    assert _stored(lake) == []


def test_yes_without_an_answer_reference_files_nothing(
    client: TestClient, lake: Path
) -> None:
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    res = client.post(
        "/v1/feedback/thumb",
        json={"space_id": SPACE, "question": Q_WIDGETS, "vote": "up"},
    )
    assert res.status_code == 400
    assert res.json()["detail"] == "answer_reference_required"
    assert _stored(lake) == []


def test_yes_files_the_executed_statement(client: TestClient, lake: Path) -> None:
    # The engine's statement wins over the envelope text when only one ran.
    shown = "SELECT SUM(qty) AS qty FROM widgets -- masked"
    _served(Q_WIDGETS, shown, audit_id="aud-w", executed=((OK_SQL, 1),))
    res = _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=shown)
    assert res.status_code == 200, res.text
    assert [r["sql"] for r in _stored(lake)] == [OK_SQL]


def test_yes_refuses_when_the_shown_sql_did_not_run(
    client: TestClient, lake: Path
) -> None:
    _served(
        Q_WIDGETS,
        OK_SQL,
        audit_id="aud-w",
        executed=((OTHER_SQL, 2), ("SELECT 1", 1)),
    )
    res = _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=OK_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "not_a_served_answer"
    assert _stored(lake) == []


# --- Destructive SQL ---------------------------------------------------------


@pytest.mark.parametrize("sql", DESTRUCTIVE)
def test_destructive_sql_is_never_filed_or_run(
    client: TestClient, lake: Path, sql: str
) -> None:
    # Even if a broken upstream stamped a governed badge on it.
    _served(Q_WIDGETS, sql, audit_id="aud-d")
    res = _yes(client, Q_WIDGETS, audit_id="aud-d", served_sql=sql)
    assert res.status_code == 400
    assert res.json()["detail"]
    fixed = client.post(
        "/v1/feedback/fix",
        json={"space_id": SPACE, "question": Q_WIDGETS, "sql": sql},
    )
    assert fixed.status_code == 400
    queued = client.post(
        "/v1/feedback/review",
        json={"space_id": SPACE, "question": Q_WIDGETS, "sql": sql},
    )
    assert queued.status_code == 400
    assert review_rows() == []
    assert _stored(lake) == []
    assert _widgets_rows(lake) == 2
    con = duckdb.connect(str(lake), read_only=True)
    try:
        names = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    finally:
        con.close()
    assert "copy_w" not in names


def test_a_typed_write_question_never_gets_a_yes(client: TestClient, lake: Path) -> None:
    question = "please DELETE FROM widgets"
    _served(question, OK_SQL, audit_id="aud-q")
    res = _yes(client, question, audit_id="aud-q", served_sql=OK_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "not_a_served_answer"
    assert _stored(lake) == []


# --- Abstain, reconfirm, clarify ---------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"badge": "ABSTAIN"},
        {"reconfirm": {"token": "t", "reason_code": "scale_miss"}},
        {"clarify": {"clarify_id": "c", "readings": []}},
        {"askback_specific": True},
        {"reconfirm_accepted": True},
        {"provenance": "yes:reconfirm"},
        {"badge": "L3_UNVERIFIED"},
    ],
)
def test_an_abstain_or_offer_gets_no_yes(
    client: TestClient, lake: Path, extra: dict[str, Any]
) -> None:
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-a", **extra)
    res = _yes(client, Q_WIDGETS, audit_id="aud-a", served_sql=OK_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "not_a_served_answer"
    assert _stored(lake) == []


def test_a_yes_does_not_overwrite_a_curated_row(client: TestClient, lake: Path) -> None:
    saved = _save_example(
        question=Q_WIDGETS,
        sql=OTHER_SQL,
        space_id=SPACE,
        warehouse=lake,
        grantable={"widgets"},
        dialect="duckdb",
        provenance="yes:vote",
    )
    assert saved is not None
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    res = _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=OK_SQL)
    assert res.status_code == 400
    assert res.json()["detail"] == "question_has_verified_row"
    rows = _rows_for_space(lake, scope_key(SPACE))
    assert [(r["sql"], r["provenance"]) for r in rows] == [(OTHER_SQL, "yes:vote")]


# --- Provenance is never an answer and never gold ----------------------------


def test_feedback_rows_are_never_replayed_or_gold(
    client: TestClient, lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    assert _yes(client, Q_WIDGETS, audit_id="aud-w", served_sql=OK_SQL).json()["filed"] is True
    for flag in ("0", "1"):
        monkeypatch.setenv(FLAG, flag)
        # Exact match with DMS_VQ_RAG off: no hit, no L0 envelope.
        assert lookup_verified_query(
            Q_WIDGETS, space_id=SPACE, warehouse=lake, grantable={"widgets"}, dialect="duckdb"
        ) is None
        submitted: list[str] = []
        assert maybe_verified_ask(
            Q_WIDGETS,
            space_id=SPACE,
            warehouse=lake,
            grantable={"widgets"},
            dialect="duckdb",
            submit=lambda sql: submitted.append(sql),
            ledger_append=lambda _payload: None,
        ) is None
        assert submitted == []
    # The Space bench never takes a feedback row as gold.
    from dms_api.wiring import bench_example_rows

    monkeypatch.setattr("dms_api.wiring.bench_warehouse", lambda: lake)
    assert all(row["sql"] != OK_SQL for row in bench_example_rows(SPACE))
    # Retrieval may show it to the writer as an example, labelled as such.
    monkeypatch.setenv(FLAG, "1")
    examples = retrieve_verified_examples(
        Q_WIDGETS, space_id=SPACE, warehouse=lake, grantable={"widgets"}, dialect="duckdb"
    )
    assert [(r["sql"], r["provenance"]) for r in examples] == [(OK_SQL, "feedback_yes")]


def test_a_grant_proposal_is_never_bench_gold(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A grant ask-back files a formula nobody ran (#606). The bench copy must skip it.
    from dms_api.wiring import bench_example_rows
    from dms_executor.verified_queries import PROVENANCE_GRANT_PROPOSAL

    saved = _save_example(
        question=Q_WIDGETS,
        sql=OK_SQL,
        space_id=SPACE,
        warehouse=lake,
        grantable={"widgets"},
        dialect="duckdb",
        provenance=PROVENANCE_GRANT_PROPOSAL,
        proposal=True,
    )
    assert saved is not None
    monkeypatch.setattr("dms_api.wiring.bench_warehouse", lambda: lake)
    assert [row["sql"] for row in bench_example_rows(SPACE)] == []


# --- Fix it and steward approval re-run the gates ----------------------------


def test_fix_runs_the_held_sql_gates_grants_included(
    client: TestClient, lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.generative_ask as gen
    import dms_executor.sql_loop as sql_loop

    ran: list[str] = []
    real_run = sql_loop.run_readonly

    def spy_run(sql: str, warehouse: Path, **kw: Any) -> Any:
        ran.append(sql)
        return real_run(sql, warehouse, **kw)

    seen: list[str] = []
    real_reason = gen.validated_sql_reason

    def spy_reason(sql: str, **kw: Any) -> Any:
        seen.append(sql)
        return real_reason(sql, **kw)

    monkeypatch.setattr(sql_loop, "run_readonly", spy_run)
    monkeypatch.setattr(gen, "validated_sql_reason", spy_reason)
    # Ungranted table: refused before any read.
    denied = client.post(
        "/v1/feedback/fix",
        json={"space_id": SPACE, "question": Q_WIDGETS, "sql": "SELECT * FROM payroll"},
    )
    assert denied.status_code == 400
    assert ran == []
    # The question gates run too, and a refusal from them stops the read.
    monkeypatch.setattr(gen, "validated_sql_reason", lambda sql, **kw: "unhonored_qualifier:x")
    held = client.post(
        "/v1/feedback/fix",
        json={"space_id": SPACE, "question": Q_WIDGETS, "sql": OK_SQL},
    )
    assert held.status_code == 400
    assert held.json()["detail"] == "unhonored_qualifier:x"
    assert ran == []
    monkeypatch.setattr(gen, "validated_sql_reason", spy_reason)
    ok = client.post(
        "/v1/feedback/fix",
        json={"space_id": SPACE, "question": Q_WIDGETS, "sql": OK_SQL},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["filed"] is False
    assert ok.json()["rows"] == [{"qty": 7}]
    assert seen == [OK_SQL]
    assert ran == [OK_SQL]
    assert _stored(lake) == []


def test_approval_regates_and_a_viewer_cannot_approve(
    client: TestClient, lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.verified_queries as vq

    queued = client.post(
        "/v1/feedback/review",
        json={"space_id": SPACE, "question": Q_WIDGETS, "sql": OK_SQL},
    )
    assert queued.status_code == 200, queued.text
    review_id = queued.json()["id"]
    monkeypatch.setenv("DMS_ACTOR_ROLE", "viewer")
    _clear_settings()
    denied = client.post(f"/v1/feedback/reviews/{review_id}/approve")
    assert denied.status_code == 403
    monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
    _clear_settings()
    # The grant was withdrawn after the queue: approval refuses and files nothing.
    monkeypatch.setattr(vq, "_grantable", lambda _space, _warehouse: set())
    refused = client.post(f"/v1/feedback/reviews/{review_id}/approve")
    assert refused.status_code == 400
    assert _stored(lake) == []
    monkeypatch.setattr(vq, "_grantable", lambda _space, _warehouse: {"widgets"})
    approved = client.post(f"/v1/feedback/reviews/{review_id}/approve")
    assert approved.status_code == 200, approved.text
    assert [r["provenance"] for r in _stored(lake)] == ["feedback_approved"]


# --- CLAUDE.md rule 8 --------------------------------------------------------


def test_every_mutation_route_is_gated_before_side_effects(
    lake: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(*, action: str, actor: str | None = None, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=False, reason="test_deny", action=action)

    monkeypatch.setattr("dms_api.routes.feedback.compliance_gate", deny)
    client = TestClient(create_app())
    _served(Q_WIDGETS, OK_SQL, audit_id="aud-w")
    from dms_executor.feedback_loop import queue_review

    review = queue_review(space_id=SPACE, question=Q_WIDGETS, sql=OK_SQL)
    before_audits = len(audit_rows())
    calls = [
        (
            "/v1/feedback/thumb",
            {
                "space_id": SPACE,
                "question": Q_WIDGETS,
                "audit_id": "aud-w",
                "sql_sha256": sql_sha256(OK_SQL),
                "vote": "up",
            },
        ),
        (
            "/v1/feedback/thumb",
            {"space_id": SPACE, "question": Q_WIDGETS, "vote": "down", "reason": "too_slow"},
        ),
        ("/v1/feedback/fix", {"space_id": SPACE, "question": Q_WIDGETS, "sql": OK_SQL}),
        ("/v1/feedback/review", {"space_id": SPACE, "question": Q_WIDGETS, "sql": OK_SQL}),
        (f"/v1/feedback/reviews/{review['id']}/approve", None),
        ("/v1/feedback/report", {"note": "blank chart"}),
    ]
    for path, body in calls:
        res = client.post(path, json=body) if body is not None else client.post(path)
        assert res.status_code == 403, path
        assert res.json()["detail"] == "test_deny"
    assert _stored(lake) == []
    assert failure_runs() == []
    assert len(audit_rows()) == before_audits
    assert [r["status"] for r in review_rows()] == ["queued"]
