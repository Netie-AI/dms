"""JUDGE-FIXED-SQL-01: the verifier's corrected SQL runs without a second generate call.

Live on the laptop stack, "Which SKU had the highest outbound cost?" took 90 s
and was not served. The verifier (Claude) found the SQL dropped tied SKUs and
wrote the fix. DMS ignored the fix and asked the generator for new SQL, a
second 30 to 60 s call that ran past the deadline. Now the verifier returns
``fixed_sql``. It passes the structural and grant checks, then a second
verdict, before it runs. The generator repair runs only when the verifier gave
no fix, or its fix fails those checks. Asserted on the customer envelope.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.generative_ask import _submit_validated
from dms_executor.ontology import NO_SILENT_PAD, Coverage
from dms_executor.qualifier_ai import (
    bind_qualifier_repair,
    bind_qualifier_transport,
    reset_qualifier_repair,
    reset_qualifier_transport,
)

ASKED = "Which SKU had the highest outbound cost?"
FIRST = (
    "SELECT sku, SUM(cost) AS total FROM sales GROUP BY sku "
    "ORDER BY total DESC LIMIT 1"
)
FIXED = (
    "SELECT sku, SUM(cost) AS total FROM sales GROUP BY sku "
    "QUALIFY RANK() OVER (ORDER BY SUM(cost) DESC) = 1 ORDER BY sku"
)
TIED = [{"sku": "SKU-A", "total": 50}, {"sku": "SKU-B", "total": 50}]


def _lake(path: Path) -> Path:
    db = path / "sales.duckdb"
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE TABLE sales (sku VARCHAR, cost INTEGER)")
        con.execute(
            "INSERT INTO sales VALUES ('SKU-A', 30), ('SKU-A', 20), ('SKU-B', 50), ('SKU-C', 10)"
        )
        con.execute("CREATE TABLE payroll (name VARCHAR, salary INTEGER)")
    finally:
        con.close()
    return db


def _ties(fixed: str | None) -> dict[str, Any]:
    return {
        "requirements": [
            {
                "requirement": "return every SKU tied for the highest cost",
                "verdict": "not_honored",
                "sql_fragment": "QUALIFY RANK() OVER (ORDER BY SUM(cost) DESC) = 1",
            }
        ],
        "suggested_question": None,
        "fixed_sql": fixed,
    }


HONORED: dict[str, Any] = {
    "requirements": [
        {"requirement": "return every SKU tied for the highest cost", "verdict": "honored"}
    ],
    "suggested_question": None,
}


def _ask(
    db: Path,
    verdicts: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    regenerated: str | None = None,
) -> tuple[dict[str, Any], list[str], list[str]]:
    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY", "OPENVAULT_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_QUALIFIER_AI", "1")
    submitted: list[str] = []
    judged: list[str] = []
    generated: list[str] = []
    replies: Iterator[dict[str, Any]] = iter(verdicts)

    def transport(body: dict[str, Any]) -> dict[str, Any]:
        judged.append(str(body))
        return next(replies)

    def repair(previous: str, _feedback: str) -> str | None:
        generated.append(previous)
        return regenerated

    def submit(statement: str) -> Any:
        submitted.append(statement)
        return SimpleNamespace(
            ok=True, status="ok", run_id="run_fix", output={"rows": TIED, "sql": statement}
        )

    t_token = bind_qualifier_transport(transport)
    r_token = bind_qualifier_repair(repair)
    try:
        env = _submit_validated(
            FIRST,
            question=ASKED,
            space_id="spc_fix",
            session_id="ses_fix",
            submit=submit,
            ledger_append=lambda _p: SimpleNamespace(entry_id="ent_fix", hash="hash_fix"),
            notes=(),
            plan_source="ontology_plan",
            coverage=Coverage(include=("total",), exclude=(NO_SILENT_PAD,), unsure=("none",)),
            warehouse=db,
            grantable={"sales"},
            served_route="model",
        )
    finally:
        reset_qualifier_repair(r_token)
        reset_qualifier_transport(t_token)
    assert_envelope_valid(env)
    return env, submitted, generated


def test_the_verifier_fix_runs_without_a_second_generate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, submitted, generated = _ask(_lake(tmp_path), [_ties(FIXED), HONORED], monkeypatch)
    assert env["abstained"] is False, (env.get("assumptions"), env.get("text"))
    assert env["badge"] == "L2_VALIDATED"
    assert submitted == [FIXED]
    assert generated == []
    assert env["rows"] == TIED
    text = str(env.get("text") or "")
    assert "sku=SKU-A, total=50" in text
    assert "sku=SKU-B, total=50" in text


def test_a_fix_outside_the_grant_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    leaked = "SELECT name, salary FROM payroll ORDER BY salary DESC"
    env, submitted, generated = _ask(_lake(tmp_path), [_ties(leaked)], monkeypatch)
    assert env["abstained"] is True
    assert submitted == []
    assert env["rows"] == []
    assert "salary" not in str(env.get("text") or "")
    assert generated == [FIRST]


def test_a_fix_the_second_verdict_rejects_is_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, submitted, _generated = _ask(
        _lake(tmp_path), [_ties(FIXED), _ties(None)], monkeypatch
    )
    assert env["abstained"] is True
    assert submitted == []
    assert env["rows"] == []


def test_no_fix_falls_back_to_the_generator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, submitted, generated = _ask(
        _lake(tmp_path), [_ties(None), HONORED], monkeypatch, regenerated=FIXED
    )
    assert env["abstained"] is False, (env.get("assumptions"), env.get("text"))
    assert generated == [FIRST]
    assert submitted == [FIXED]
    assert env["rows"] == TIED
