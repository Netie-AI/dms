"""VALIDATE-SENTENCE-02: every ``validate:`` code a lane writes has a named sentence.

VALIDATE-SENTENCE-01 (#958) gave each code the SQL check returns its own
sentence, and its scan reads the checker's ``return`` codes. It does not read
the codes a lane writes under ``validate:`` itself. One of them,
``validate:keep_gt_empty`` (the query ran and no row was kept above the threshold), fell
through to the generic "I cannot certify an
ontology-grounded query for that question, so I am not executing one." That
sentence names no gap, and it says no query ran when one did.

The envelope tests go through ``POST /v1/chat/ask`` with ``assert_envelope_valid``
(CLAUDE.md rules 10 and 10a). The model's SQL or plan is planted; no model is called.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_ai_floor_01 import _minter
from test_ask_reconfirm_01 import OPS_SPACE, _armed_ask

_EXECUTOR = Path(__file__).resolve().parents[1] / "packages" / "executor" / "dms_executor"

#: The grant-miss sentence, spelled out so a reword shows up as a test change.
_GRANT_MISS = (
    "I cannot answer this: the data it needs has not been granted to this Space. "
    "Ask the steward who manages this Space to grant it in Studio, then ask again. "
    "No figure was returned."
)
_GENERIC = "I cannot certify an ontology-grounded query for that question"


def test_grant_miss_tells_the_asker_who_grants_it_and_names_no_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Warehouse Ops does not grant ``transactions``. The model SQL reads it."""
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    grants = Executor(
        warehouse_path=ensure_demo_warehouse(tmp_path / "grants.duckdb")
    ).grantable_tables(space_id=OPS_SPACE)
    assert "transactions" not in grants

    body, prompts = _armed_ask(
        monkeypatch,
        tmp_path,
        question="What did we spend in total last quarter?",
        space_id=OPS_SPACE,
        sql="SELECT SUM(amount) AS spend FROM transactions",
    )
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == [] and body["values"] == []
    assert body["sql_used"] is None
    assert "GEN-01: validate:ungranted" in body["assumptions"]
    assert body["text"] == _GRANT_MISS
    # No table name anywhere a viewer can read, assumptions included.
    assert "transactions" not in json.dumps(body)
    assert prompts == []


def _plan_ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    question: str,
    space_id: str,
    plan: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """POST /v1/chat/ask on the armed lane. The plan is planted; submit runs it.

    Not ``_armed_ask``: its stub returns ``query_sql`` (``keep_gt`` is read from a
    typed plan only) and its ``submit`` and ``ledger_append`` raise, while the
    threshold is checked after a submit that ran.
    """
    from cortex_client import CortexClient
    from cortex_client.models import LedgerAppendResponse
    from cortex_contract.execution import QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.demo_warehouse import connect_serving, ensure_demo_warehouse
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    ran: list[str] = []

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return {"query_plan": dict(plan), "plan_source": "ontology_plan"}

        def complete(self, _prompt: str) -> str:
            return "closest question"

        def ask(self, _req: Any) -> Any:
            raise AssertionError("contract ask")

        def submit(self, req: Any) -> QueryResult:
            kind = req.plan.get("kind") if isinstance(req.plan, dict) else None
            if kind != "sql":
                return QueryResult(ok=True, status="bound", run_id="run_vs02_bind")
            sql = str(req.body.get("sql") or "")
            ran.append(sql)
            con = connect_serving(db)
            try:
                cur = con.execute(sql)
                cols = [str(c[0]) for c in (cur.description or [])]
                rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
            finally:
                con.close()
            return QueryResult(ok=True, status="ok", run_id="run_vs02", output={"rows": rows})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led_vs02", hash="hash_vs02")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return "closest question"

    product = _Product("http://127.0.0.1:9")
    try:
        app = create_app()
        app.state.ask_service = Executor(cortex=product, minter=_minter(), warehouse_path=db)
        app.state.cortex = _RouteCortex()
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
        )
        response = TestClient(app).post(
            "/v1/chat/ask",
            json={"question": question, "session_id": "ses_vs02", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, ran


def test_no_row_above_the_bar_is_told_as_that_not_as_a_query_that_never_ran(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Must fail on main: the text was the generic sentence that says no query ran."""
    body, ran = _plan_ask(
        monkeypatch,
        tmp_path,
        question="Which locations are above 1000 percent capacity?",
        space_id=OPS_SPACE,
        plan={
            "measure": "utilisation_pct",
            "group_by": [["location", "location_code"]],
            "keep_gt": 1000.0,
        },
    )
    assert len(ran) == 1, "the query must run before the bar is checked"
    assert "GEN-01: validate:keep_gt_empty" in body["assumptions"]
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == [] and body["values"] == []
    assert body["sql_used"] is None
    text = body["text"]
    assert _GENERIC not in text, text
    assert "not executing" not in text, text
    assert "the query ran" in text, text
    assert "could not confirm that any row it returned is above the threshold" in text, text
    # Not "no row passed": a rewrite that renames the measure drops rows unread.
    assert "no row passed" not in text, text


def _literal(node: ast.AST) -> str | None:
    """The whole text of a string, or of a ``+`` chain of strings, else None."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left), _literal(node.right)
        return None if left is None or right is None else left + right
    return None


def _lead(node: ast.AST) -> str | None:
    """The literal text an expression starts with, or None.

    A string, the literal start of an f-string, or the literal start of a ``+``
    chain: ``"validate:" + "keep_gt_empty"`` reads as ``validate:keep_gt_empty``.
    """
    whole = _literal(node)
    if whole is not None:
        return whole
    if isinstance(node, ast.JoinedStr):
        return _lead(node.values[0]) if node.values else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _literal(node.left)
        if left is None:
            return _lead(node.left)
        return left + (_lead(node.right) or "")
    return None


_HEAD = re.compile(r"[A-Za-z0-9_-]+")


def _validate_literals(path: Path) -> set[str]:
    """Heads of every literal ``validate:<head>`` code written in ``path``.

    ``validate:{why}`` and ``"validate:" + why`` have no literal head;
    VALIDATE-SENTENCE-01 scans the codes ``why`` can hold. Any head made of
    letters, digits, ``_`` or ``-`` counts, in its written case: the renderers
    look a code up in lower case, so ``validate:MixedCase`` must fail here too.
    Not read: a code assembled with ``+=``, ``%``, ``.format`` or ``.join``.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # The left side of a ``+`` is read with its whole chain, never on its own:
    # ``"validate:keep" + "_gt"`` must not also count ``keep`` as a head.
    inner = {
        id(node.left)
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)
    }
    heads: set[str] = set()
    for node in ast.walk(tree):
        if id(node) in inner:
            continue
        text = _lead(node)
        if text is None or not text.startswith("validate:"):
            continue
        head = text[len("validate:") :].split(":", 1)[0].strip()
        if _HEAD.fullmatch(head):
            heads.add(head)
    return heads


def test_the_scan_reads_a_code_built_with_plus(tmp_path: Path) -> None:
    """A code split across a ``+`` chain is read whole, so it cannot pass unseen."""
    lane = tmp_path / "lane.py"
    lane.write_text(
        'a = "validate:" + "plus_code"\n'
        'b = "validate:chain" + "_code" + ":" + detail\n'
        'c = f"validate:fstr_code:{detail}"\n'
        'd = "validate:" + why\n'
        'e = f"validate:{why}"\n'
        'f = "validate:" + "MixedCase"\n'
        'g = "validate:hyphen-code"\n',
        encoding="utf-8",
    )
    assert _validate_literals(lane) == {
        "plus_code",
        "chain_code",
        "fstr_code",
        "MixedCase",
        "hyphen-code",
    }


def test_every_validate_code_a_lane_writes_has_a_named_sentence() -> None:
    """A new ``validate:<code>`` with no sentence fails here, on both renderers."""
    from dms_executor.ai_floor import _sentence
    from dms_executor.gen_path_refuse import VALIDATE_SENTENCES, customer_abstain_text

    written: dict[str, set[str]] = {}
    for path in sorted(_EXECUTOR.rglob("*.py")):
        for head in _validate_literals(path):
            written.setdefault(head, set()).add(path.name)
    # The scan must see a code it is guarding, or it proves nothing.
    assert "keep_gt_empty" in written, written

    missing = {
        head: sorted(files) for head, files in written.items() if head not in VALIDATE_SENTENCES
    }
    assert missing == {}, f"validate: codes with no named sentence: {missing}"

    generic_gen = customer_abstain_text("validate:no_such_code")
    generic_floor = _sentence("validate:no_such_code")
    for head in sorted(written):
        reason = f"validate:{head}"
        gen = customer_abstain_text(reason)
        assert gen == VALIDATE_SENTENCES[head] == _sentence(reason), reason
        assert gen != generic_gen and gen != generic_floor
