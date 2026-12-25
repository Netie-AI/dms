"""PLAIN-REASONS-01 (dms#980): a refusal tells a business user why, in plain words.

Before this ticket the founder saw internal codes in user text on the NAS
(``gap: insights_refused``), and an empty result read as a bare refusal. The
sentences lived in several places and no test failed when a reachable reason
code rendered a code into ``envelope.text``.

``DMS_PLAIN_REASONS`` is on unless it is ``0`` (default flipped for dms#980, once the
plain path's own cases below were read as a person would). On, every refusal
render point reads one table (``dms_executor.plain_reasons``): one plain
sentence and the next step. The code stays in ``assumptions`` and on the
reconfirm block. Off, every sentence is byte for byte what it was.

The envelope tests go through ``POST /v1/chat/ask`` with
``assert_envelope_valid`` and assert the rendered text and the returned rows
(CLAUDE.md rules 10 and 10a). The model SQL is planted; nothing is live.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_ask_reconfirm_01 import _UNGRANTED_CASES, _armed_ask
from test_bronze_grant_01 import _point_warehouse, _question, _seed
from test_floor_grant_retry_01 import _SUPPLIER_JOIN, _SWAPPED
from test_floor_grant_retry_01 import _ask as _floor_ask
from test_ux_plain_01 import _add, emitted_reason_codes
from test_validate_sentence_01 import _returned_heads

FLAG = "DMS_PLAIN_REASONS"
_EXECUTOR = Path(__file__).resolve().parents[1] / "packages" / "executor" / "dms_executor"
_OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"

#: Words that belong to the engine, a flag, a ticket or a gate, never to user text.
_INTERNAL = (
    "gap:",
    "gap ",
    "GEN-01",
    "DMS_",
    "dms#",
    "F-TBD",
    "PLAIN-REASONS",
    "metric chooser",
    "not armed",
    "unarmed",
    "Yes runs",
    "ontology",
    "Ontology",
    "Cortex",
    "Insights",
    "insights",
    "validate:",
    "checker:",
    "certify",
    "SQL",
    "harness",
    chr(0x2014),  # the em dash
)
#: A reason code is a lower-case word joined by underscores.
_CODE_TOKEN = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")
#: The closing sentence is an instruction to the reader, or says none is needed.
_NEXT = re.compile(r"(?:^|[.?] )(?:Ask|Try|Check|Pick|Nothing more)\b[^.?]*\.$")

#: The sentences the default lane rendered before this ticket. Flag off keeps them.
_OFF_REFUSED = (
    "I cannot certify an ontology-grounded query for that question "
    "(gap: insights_refused), so I am not executing one."
)
_OFF_EMPTY = (
    "No matching rows for that filter. Stored encodings may differ "
    "(e.g. BETA vs SKU-BETA, KL vs Kuala Lumpur). Use the exact value "
    "from the data, or ask without that filter."
)
_OFF_PLAIN_PATH = "I could not complete a query for this question."
_OFF_FLOOR = "I don't have a checked answer for that yet, so I am not stating a figure."
_OFF_UNGRANTED = (
    "I cannot answer this: the data it needs has not been granted to this Space. "
    "Ask the steward who manages this Space to grant it in Studio, then ask again. "
    "No figure was returned."
)
_VNF_BODY = (
    "The filter on inventory.category matches no row, so any figure from it would be "
    "empty. Stored values of category: CHEMICALS, PACKAGING, PARTS, RAW. "
    "Which value did you mean? No figure was returned."
)

#: Several codes the generative lane renders, and the exact flag-off sentence.
_OFF_GENERATIVE: dict[str, str] = {
    "insights_refused": _OFF_REFUSED,
    "empty_result_unverified:value_exists_pending": (
        "I cannot certify an ontology-grounded query for that question "
        "(gap: empty_result_unverified:value_exists_pending), so I am not executing one."
    ),
    "no_declared_measure:revenue": (
        "I cannot certify an ontology-grounded query for that question "
        "(gap: no_declared_measure), so I am not executing one."
    ),
    "grant_unreadable": (
        "I could not read which tables this Space may use (gap: grant_unreadable), "
        "so I am not answering. No query ran and nothing was sent to a model. "
        "Check the Space's sources in Studio, then ask again."
    ),
    f"value_not_found:{_VNF_BODY}": f"{_VNF_BODY} (gap: value_not_found)",
    "validate:ungranted:suppliers": _OFF_UNGRANTED,
    "validate:hostile_sql": (
        "I cannot answer this: the safety check refused the query. No figure was returned."
    ),
    "validate:ungranted:unparsed": (
        "I cannot answer this: I could not read which table the query uses, "
        "so I did not run it. No figure was returned."
    ),
    "currency_mismatch: question names MYR and USD; no conversion is certified": (
        "question names MYR and USD; no conversion is certified"
    ),
    "not a named code at all": (
        "I cannot certify an ontology-grounded query for that question, so I am not executing one."
    ),
}
#: The same for the AI floor's sentence.
_OFF_FLOOR_SENTENCES: dict[str, str] = {
    "no_sql": _OFF_FLOOR,
    "ungranted": _OFF_UNGRANTED,
    "hostile_sql": (
        "I can't answer this: that statement is not a read-only query. No figure was returned."
    ),
    "ov_busy:7": "The AI service is busy, retry in 7 s. No figure was returned.",
}
#: The one value that turns the flag off, and values that leave it on.
_OFF_VALUES = ("0", " 0 ")
_ON_VALUES = (None, "", "1", "true", "on")


def _set_flag(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(FLAG, raising=False)
    else:
        monkeypatch.setenv(FLAG, value)


def _assert_plain(text: str, *, codes: set[str] | None = None) -> None:
    """One plain sentence and a next step: no code, flag, ticket or engine word."""
    for word in _INTERNAL:
        assert word not in text, (word, text)
    assert "'" not in text, text
    for code in codes or set():
        # A one-word code ("other", "retry") is an English word; a joined one is not.
        if "_" in code:
            assert code not in text, (code, text)
    # The last sentence tells the reader what to do next.
    assert _NEXT.search(text), f"no next step at the end: {text}"
    from dms_executor.plain_reasons import NEXT_STEPS

    assert any(text.endswith(step) for step in NEXT_STEPS), text


# --- the flag --------------------------------------------------------------------------


def test_only_zero_turns_the_flag_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.plain_reasons import enabled

    for value in _OFF_VALUES:
        _set_flag(monkeypatch, value)
        assert enabled() is False, value
    for value in _ON_VALUES:
        _set_flag(monkeypatch, value)
        assert enabled() is True, value
    assert enabled(env={FLAG: "0"}) is False
    assert enabled(env={}) is True
    assert enabled(False) is False and enabled(True) is True


# --- one table, and a check that fails when a reachable code has no sentence -----------


#: Local stop helpers whose first or second argument (or ``reason=``) is the code.
_STOPS = {"_abstain", "_abstain_env", "_no", "_stop", "path_miss_envelope"}


def _lead(node: ast.AST, consts: dict[str, str] | None = None) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and consts:
        # ``state.failed = CHECK_UNAVAILABLE``: a module-level string constant.
        return consts.get(node.id)
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        return first.value if isinstance(first, ast.Constant) else None
    return None


def _add_code(found: set[str], raw: object) -> None:
    """The head of a code, after any ``validate:`` or ``checker:`` stage prefix."""
    if not isinstance(raw, str):
        return
    text = raw.strip()
    while text.startswith(("validate:", "checker:")):
        text = text.split(":", 1)[1].strip()
    _add(found, text)


def _stop_codes(path: Path) -> set[str]:
    """Literal codes a stop in ``path`` can carry.

    ``state.failed = "<code>"`` and ``state.failed or "<code>"`` (the plain
    path), and the literal reason handed to a local stop helper (``_STOPS``),
    a ``x or "<code>"`` fallback included. A module-level string constant
    (``state.failed = CHECK_UNAVAILABLE`` in ``plain_figures``) counts as its
    literal, so a code named once and assigned by name is still seen.
    """
    found: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    consts = {
        target.id: stmt.value.value
        for stmt in tree.body
        if isinstance(stmt, ast.Assign)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
        for target in stmt.targets
        if isinstance(target, ast.Name)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Attribute) and t.attr == "failed" for t in node.targets):
                for part in ast.walk(node.value):
                    _add_code(found, _lead(part, consts))
        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            if any(isinstance(v, ast.Attribute) and v.attr == "failed" for v in node.values):
                for value in node.values:
                    _add_code(found, _lead(value, consts))
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name not in _STOPS:
                continue
            args = list(node.args[:2]) + [kw.value for kw in node.keywords if kw.arg == "reason"]
            for arg in args:
                parts = arg.values if isinstance(arg, ast.BoolOp) else [arg]
                for part in parts:
                    _add_code(found, _lead(part, consts))
    return found


def reachable_reason_codes() -> set[str]:
    """Every reason head a refusal on the ask path can carry, read from the source.

    The envelope builders' abstain reasons and GAP_REASONS (UX-PLAIN-01's scan),
    every SQL-check head (VALIDATE-SENTENCE-01's scan), the AI floor's heads,
    and the literal codes of the local stop helpers (the generative lane's
    ``_abstain``, the floor's ``_stop``, the plain path's stop codes).
    """
    from dms_core.ov_chat import CODE_BUSY
    from dms_executor import ai_floor
    from dms_executor.gen_path_refuse import GAP_REASONS, GRANT_UNREADABLE, VALIDATE_SENTENCES
    from dms_executor.plain_reasons import EMPTY_RESULT

    found = emitted_reason_codes() | set(GAP_REASONS) | set(VALIDATE_SENTENCES)
    found |= {GRANT_UNREADABLE, EMPTY_RESULT, CODE_BUSY, ai_floor._CURRENCY_HEAD}
    found |= set(ai_floor._READ_ONLY_HEADS | ai_floor._GRANT_HEADS | ai_floor._DECLINE_HEADS)
    found |= _returned_heads(_EXECUTOR / "grant_struct.py")
    found |= _returned_heads(_EXECUTOR / "ai_floor_direct.py")
    found |= _returned_heads(_EXECUTOR / "ai_floor.py", {"_public_reason"})
    found |= _returned_heads(
        _EXECUTOR / "generative_ask.py", {"_validate_compiled_sql", "_refusal_before_explain"}
    )
    for path in _EXECUTOR.rglob("*.py"):
        found |= _stop_codes(path)
    return found


def test_every_reachable_reason_code_has_a_plain_sentence() -> None:
    """Must fail on main: there was no server table, so every code here is missing."""
    from dms_executor.plain_reasons import REASON_SENTENCES

    found = reachable_reason_codes()
    # The scan must see the codes it guards, or it proves nothing.
    assert {
        "insights_refused",
        "empty_result",
        "empty_result_unverified",
        "unverified_join",
        "hostile_sql",
        "ungranted",
        "identical_sql",
        "no_database",
        "ov_busy",
        "explain_binder_error",
        "model_cannot",
        "keep_gt_empty",
        "submit_failed",
        # Added on main since this test was written: the figure check (#996, #1004)
        # and the plain path's own stops (DMS_PLAIN_PATH, on by default).
        "figure_check_unavailable",
        "figure_not_in_rows",
        "placeholder_answer",
        "mask_token_leak",
        "no_sql",
        "tool_cap",
        "repeated_tool",
        "execute_failed",
        "source_permission_denied",
    } <= found
    missing = sorted(found - set(REASON_SENTENCES))
    assert missing == [], f"reason codes with no plain sentence: {missing}"


def test_every_plain_sentence_is_plain_and_names_the_next_step() -> None:
    from dms_executor.plain_reasons import GENERIC, NEXT_STEPS, REASON_SENTENCES

    codes = set(REASON_SENTENCES)
    for code, text in [*REASON_SENTENCES.items(), ("generic", GENERIC)]:
        _assert_plain(text, codes=codes)
        assert not _CODE_TOKEN.search(text), (code, text)
        why = next(text[: -len(step)] for step in NEXT_STEPS if text.endswith(step))
        assert why.strip().endswith("."), (code, text)


def test_flag_on_every_render_point_reads_the_one_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """Must fail on main: the generative lane rendered ``(gap: <code>)``."""
    from dms_executor.ai_floor import _sentence
    from dms_executor.gen_path_refuse import customer_abstain_text
    from dms_executor.plain_reasons import REASON_SENTENCES

    _set_flag(monkeypatch, "1")
    found = reachable_reason_codes()
    # no_parseable_value joined them with dms#947: it says how many cells and which.
    detail = {"value_not_found", "value_split", "ov_busy", "no_parseable_value"}
    for code in sorted(found):
        reasons = [code, f"{code}:some_detail", f"validate:{code}", f"checker:{code}"]
        if code in {"validate", "checker"}:
            # ``checker:<x>`` is the repair loop's prefix in front of another code.
            reasons = [code]
        for reason in reasons:
            for render in (customer_abstain_text, _sentence):
                text = render(reason)
                if code in detail:
                    # These keep their own detail: the stored values, the retry seconds.
                    assert "(gap:" not in text and code not in text, (reason, text)
                    continue
                assert text == REASON_SENTENCES[code], (reason, render.__name__, text)
                assert "some_detail" not in text
                _assert_plain(text, codes=found)
    # A grant miss still names who grants the data and never the table.
    assert "steward" in customer_abstain_text("validate:ungranted:suppliers")
    assert "suppliers" not in customer_abstain_text("validate:ungranted:suppliers")
    # SQL the checker could not read is not told as a grant miss.
    assert (
        customer_abstain_text("validate:ungranted:unparsed")
        == REASON_SENTENCES["sql_not_analyzable"]
    )
    # An unknown code is the generic sentence, never the code.
    from dms_executor.plain_reasons import GENERIC

    for reason in ("not a named code at all", "BinderException: x", "TimeoutError"):
        assert customer_abstain_text(reason) == GENERIC
        assert _sentence(reason) == GENERIC


def test_flag_on_keeps_the_stored_values_and_drops_the_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rule 12: the value miss keeps the column and its stored values, minus the code."""
    from dms_executor.gen_path_refuse import customer_abstain_text

    _set_flag(monkeypatch, "1")
    text = customer_abstain_text(f"value_not_found:{_VNF_BODY}")
    assert text.startswith(_VNF_BODY), text
    _assert_plain(text, codes={"value_not_found"})


@pytest.mark.parametrize("value", _OFF_VALUES)
def test_flag_off_rendering_is_byte_identical(
    value: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off, each render point returns exactly the sentence it returned before."""
    from dms_executor.ai_floor import _sentence
    from dms_executor.gen_path_refuse import customer_abstain_text
    from dms_executor.plain_path import _abstain_env

    _set_flag(monkeypatch, value)
    for reason, expected in _OFF_GENERATIVE.items():
        assert customer_abstain_text(reason) == expected, reason
    for reason, expected in _OFF_FLOOR_SENTENCES.items():
        assert _sentence(reason) == expected, reason
    for reason in ("empty_result", "identical_sql", "no_sql"):
        env = _abstain_env("q", reason, space_id=None, session_id=None, ask_back=False)
        assert env["text"] == _OFF_PLAIN_PATH
    env = _abstain_env("q", "no_database", space_id=None, session_id=None, ask_back=False)
    assert env["text"] == "I could not read a granted table for this question."


# --- envelopes through POST /v1/chat/ask ----------------------------------------------


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    question: str,
    insights: dict[str, Any],
    space_id: str | None = _OPS,
    prepare: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    """POST /v1/chat/ask on the armed lane. Insights is planted; submit runs the SQL."""
    from cortex_client import CortexClient
    from cortex_client.models import LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.demo_warehouse import connect_serving, ensure_demo_warehouse
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    if prepare is not None:
        prepare(db)

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return dict(insights)

        def complete(self, _prompt: str) -> str:
            return "closest stock question"

        def ask(self, _req: Any) -> Any:
            raise AssertionError("contract ask")

        def submit(self, req: Any) -> Any:
            plan = getattr(req, "plan", None)
            if isinstance(plan, dict) and plan.get("kind") == "session_bind":
                return QueryResult(ok=True, status="bound", run_id="run_bind_980")
            body = getattr(req, "body", None)
            sql = str(body.get("sql") or "") if isinstance(body, dict) else ""
            con = connect_serving(db)
            try:
                cur = con.execute(sql)
                cols = [str(c[0]) for c in (cur.description or [])]
                rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
            finally:
                con.close()
            return QueryResult(ok=True, status="ok", run_id="run_980", output={"rows": rows})

        def ledger_append(self, _req: Any) -> Any:
            return LedgerAppendResponse(entry_id="led_980", hash="hash_980")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return "closest stock question"

    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    monkeypatch.setattr(minter, "mint_manifest", _mint)
    monkeypatch.setattr(minter, "fetch_intermediate", lambda: None)
    monkeypatch.setattr(minter, "close", lambda: None)
    monkeypatch.setattr(minter, "invalidate", lambda *_a, **_k: None)
    product = _Product("http://127.0.0.1:9")
    try:
        app = create_app()
        app.state.ask_service = Executor(cortex=product, minter=minter, warehouse_path=db)
        app.state.cortex = _RouteCortex()
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
        )
        response = TestClient(app).post(
            "/v1/chat/ask",
            json={"question": question, "session_id": "ses_980", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body


def _assert_refusal(body: dict[str, Any]) -> None:
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["values"] == []
    assert body["rows"] == []


_REFUSED = {"ok": False, "status": "REFUSE", "insights_fail": "insights_refused"}
_EMPTY_SQL = "SELECT sku, quantity_kg FROM inventory WHERE quantity_kg > 1000000"
_VNF_SQL = "SELECT SUM(quantity_kg) AS kg FROM inventory WHERE category = 'FROZEN'"
#: Model SQL the checks refuse before it runs: (sql, the GEN-01 code, the flag-off text).
_REFUSED_SQL = {
    "validate_explain": (
        "SELECT nope FROM inventory",
        "validate:explain:BinderException",
        "I cannot answer this: the database could not check the query. No figure was returned.",
    ),
    "multi_statement": (
        "SELECT sku FROM inventory; DROP TABLE inventory",
        "multi_statement",
        "I cannot certify an ontology-grounded query for that question "
        "(gap: multi_statement), so I am not executing one.",
    ),
    "unverified_join": (
        "SELECT l.name, SUM(i.quantity_kg) AS kg FROM inventory i "
        "JOIN locations l ON l.capacity_kg = i.quantity_kg GROUP BY 1",
        "unverified_join:inventory x locations joined on columns no declared link names",
        "I cannot certify an ontology-grounded query for that question (gap: unverified_join:"
        "inventory x locations joined on columns no declared link names), "
        "so I am not executing one.",
    ),
}


@pytest.mark.parametrize("value", ["0", None, "1"])
def test_insights_refused_is_one_plain_sentence(
    value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Must fail on main with the flag on: the text was ``(gap: insights_refused)``."""
    _set_flag(monkeypatch, value)
    body = _ask(
        monkeypatch, tmp_path, question="How much stock is in each warehouse?", insights=_REFUSED
    )
    _assert_refusal(body)
    assert body["sql_used"] is None
    # The code stays in the machine fields.
    assert "GEN-01: insights_refused" in body["assumptions"]
    offer = body["reconfirm"]
    assert offer["reason_code"] == "insights_refused"
    # The ask-back question is the model's. It is never replaced.
    assert offer["suggested_question"] == "closest stock question"
    if value == "0":
        assert body["text"] == _OFF_REFUSED
        assert offer["reason_text"] == _OFF_REFUSED
        return
    _assert_plain(body["text"], codes={"insights_refused"})
    assert offer["reason_text"] == body["text"]
    from dms_executor.plain_reasons import REASON_SENTENCES

    assert body["text"] == REASON_SENTENCES["insights_refused"]


@pytest.mark.parametrize("value", ["0", None, "1"])
def test_empty_result_says_the_query_matched_nothing(
    value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Must fail on main with the flag on: the text named encodings from another dataset."""
    _set_flag(monkeypatch, value)
    body = _ask(
        monkeypatch,
        tmp_path,
        question="Which items hold more than a million kg?",
        insights={"query_sql": _EMPTY_SQL, "plan_source": "ontology_plan"},
    )
    _assert_refusal(body)
    # The query ran: the executed statement is kept, and it returned nothing.
    assert body["sql_used"] == _EMPTY_SQL
    assert "empty result after executed SQL: withheld (hard rule 12)" in body["assumptions"]
    if value == "0":
        assert body["text"] == _OFF_EMPTY
        return
    text = body["text"]
    assert "BETA" not in text and "Kuala Lumpur" not in text, text
    assert "encodings" not in text, text
    assert "ran" in text and "matched" in text, text
    _assert_plain(text)
    assert body["reconfirm"]["reason_text"] == text
    from dms_executor.plain_reasons import EMPTY_RESULT, REASON_SENTENCES

    assert text == REASON_SENTENCES[EMPTY_RESULT]


@pytest.mark.parametrize("value", ["0", None, "1"])
def test_value_miss_names_the_filter_and_its_stored_values(
    value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Must fail on main with the flag on: the text ended ``(gap: value_not_found)``."""
    _set_flag(monkeypatch, value)
    body = _ask(
        monkeypatch,
        tmp_path,
        question="How much frozen stock do we hold?",
        insights={"query_sql": _VNF_SQL, "plan_source": "ontology_plan"},
    )
    _assert_refusal(body)
    assert body["sql_used"] is None
    assert f"GEN-01: value_not_found:{_VNF_BODY}" in body["assumptions"]
    if value == "0":
        assert body["text"] == f"{_VNF_BODY} (gap: value_not_found)"
        return
    text = body["text"]
    # Rule 12: the filter and the column's real values are named.
    assert text.startswith(_VNF_BODY), text
    assert "inventory.category" in text
    for stored in ("CHEMICALS", "PACKAGING", "PARTS", "RAW"):
        assert stored in text
    _assert_plain(text, codes={"value_not_found"})


@pytest.mark.parametrize("value", ["0", None, "1"])
@pytest.mark.parametrize("case", sorted(_REFUSED_SQL))
def test_refused_model_sql_is_one_plain_sentence(
    case: str, value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Must fail on main with the flag on.

    ``validate:explain`` said what failed but not what to do next; the other two
    rendered the code and the engine words (``gap:``, ``ontology-grounded``).
    """
    sql, code, off_text = _REFUSED_SQL[case]
    _set_flag(monkeypatch, value)
    body = _ask(
        monkeypatch,
        tmp_path,
        question="How much stock is there?",
        insights={"query_sql": sql, "plan_source": "ontology_plan"},
    )
    _assert_refusal(body)
    assert body["sql_used"] is None
    assert f"GEN-01: {code}" in body["assumptions"]
    if value == "0":
        assert body["text"] == off_text
        return
    head = code.removeprefix("validate:").split(":", 1)[0]
    _assert_plain(body["text"], codes={head})
    assert "inventory x locations" not in body["text"]
    from dms_executor.plain_reasons import REASON_SENTENCES

    assert body["text"] == REASON_SENTENCES[head]


@pytest.mark.parametrize("value", ["0", None, "1"])
def test_validate_grant_miss_is_one_plain_sentence_with_who_grants_it(
    value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Must fail on main with the flag on: the closing words were not the next step."""
    question, space_id, table, sql = _UNGRANTED_CASES[0]
    _set_flag(monkeypatch, value)
    body, prompts = _armed_ask(monkeypatch, tmp_path, question=question, space_id=space_id, sql=sql)
    _assert_refusal(body)
    assert body["sql_used"] is None
    assert "GEN-01: validate:ungranted" in body["assumptions"]
    assert prompts == []
    assert table not in json.dumps({k: v for k, v in body.items() if k != "assumptions"})
    if value == "0":
        assert body["text"] == _OFF_UNGRANTED
        return
    assert "steward" in body["text"]
    _assert_plain(body["text"], codes={"ungranted"})
    from dms_executor.plain_reasons import REASON_SENTENCES

    assert body["text"] == REASON_SENTENCES["ungranted"]


@pytest.mark.parametrize("value", ["0", None])
def test_ai_floor_refusal_reads_the_same_table(
    value: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DMS_AI_FLOOR=1 (the harness). Must fail on main with the flag on, as above."""
    _set_flag(monkeypatch, value)
    env, cortex, _ov = _floor_ask(
        tmp_path,
        monkeypatch,
        "List the supplier names for late shipments.",
        [_SUPPLIER_JOIN, _SWAPPED],
    )
    assert cortex.submits == []
    _assert_refusal(env)
    assert env["sql_used"] is None
    assert "suppliers" not in json.dumps(env)
    if value == "0":
        assert env["text"] == _OFF_UNGRANTED
        return
    _assert_plain(env["text"], codes={"ungranted"})
    from dms_executor.plain_reasons import REASON_SENTENCES

    assert env["text"] == REASON_SENTENCES["ungranted"]


@pytest.mark.parametrize("value", ["0", None])
def test_plain_path_empty_result_is_one_plain_sentence(
    value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DMS_PLAIN_PATH=1. Two zero-row queries: the plain path stops on empty_result.

    Must fail on main with the flag on: the text was a fixed sentence with no
    reason and no next step.
    """
    from dms_executor import plain_path

    _set_flag(monkeypatch, value)
    monkeypatch.setenv(plain_path.FLAG, "1")
    plain_path.reset_cache()
    sqls = [
        "SELECT sku FROM inventory WHERE quantity_kg > 1000000",
        "SELECT sku FROM inventory WHERE quantity_kg > 2000000",
    ]
    calls: list[int] = []

    def _chat(_messages: list[dict[str, Any]], **_kwargs: Any) -> dict[str, Any]:
        calls.append(1)
        sql = sqls[min(len(calls) - 1, len(sqls) - 1)]
        # The OpenAI tool wire, which the plain path reads before and after #986.
        fn = {"name": "run_sql", "arguments": json.dumps({"sql": sql})}
        call = {"id": f"t{len(calls)}", "type": "function", "function": fn}
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}

    monkeypatch.setattr(plain_path, "ov_chat", _chat)
    try:
        body = _ask(
            monkeypatch,
            tmp_path,
            question="Which items hold more than a million kg?",
            insights={"query_sql": _EMPTY_SQL},
        )
    finally:
        plain_path.reset_cache()
    _assert_refusal(body)
    assert "empty_result" in body["assumptions"]
    assert body["plain_executes"] == 2
    if value == "0":
        text = str(body["text"]).casefold()
        assert "name the tables" not in text
        assert "filters or grain" not in text
        assert "enough to answer" not in text
        assert "ran" in text and "matched" in text
        return
    assert "ran" in body["text"] and "matched" in body["text"], body["text"]
    _assert_plain(body["text"], codes={"empty_result"})
    from dms_executor.plain_reasons import EMPTY_RESULT, REASON_SENTENCES

    assert body["text"] == REASON_SENTENCES[EMPTY_RESULT]


@pytest.mark.parametrize("value", ["0", None])
@pytest.mark.parametrize("space_id", [_OPS, None])
def test_bronze_sheet_refusal_is_one_plain_sentence(
    space_id: str | None, value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An ungranted sheet, or no Space, refuses before any model.

    Must fail on main with the flag on: the text was ``ABSTAIN <code>``.
    """
    filename = "plainreasons.xlsx"
    tables: list[str] = []

    def _prepare(db: Path) -> None:
        tables.append(_seed(db, filename, space_id=None, amount=1545366.40))
        _point_warehouse(monkeypatch, db)

    _set_flag(monkeypatch, value)
    body = _ask(
        monkeypatch,
        tmp_path,
        question=_question(filename),
        insights={"query_sql": "SELECT 1"},
        space_id=space_id,
        prepare=_prepare,
    )
    _assert_refusal(body)
    assert body["sql_used"] is None
    assert "1545366.4" not in body["text"]
    assert tables[0] not in body["text"]
    code = "ungranted_table" if space_id else "no_space"
    assert any(str(item).startswith(code) for item in body["assumptions"])
    if value == "0":
        assert body["text"].startswith(f"ABSTAIN {code}")
        return
    _assert_plain(body["text"], codes={code})
    from dms_executor.plain_reasons import REASON_SENTENCES

    assert body["text"] == REASON_SENTENCES[code]


#: The plain path's figure-check stops, and the sentence each rendered with the flag off.
_OFF_FIGURE_STOPS: dict[str, str] = {
    "figure_check_unavailable": (
        "I could not check the figures in that answer, so I did not give it."
    ),
    "placeholder_answer": "I cannot state a figure that is not in the query result.",
}


@pytest.mark.parametrize("value", ["0", None])
@pytest.mark.parametrize("code", sorted(_OFF_FIGURE_STOPS))
def test_plain_path_figure_check_stop_is_one_plain_sentence(
    code: str, value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """DMS_PLAIN_PATH=1. The figure check stops the answer and no table is served.

    ``figure_check_unavailable`` (#996, #1004): the check call errored.
    ``placeholder_answer``: the model returned a stock line instead of an answer.
    Must fail before this change with the flag on for ``placeholder_answer``: the
    table had no sentence for it, and the text claimed a figure was not in the rows.
    """
    import dms_executor.plain_figures as figures
    from dms_executor import plain_path
    from test_plain_figure_words_01 import _ask as _figure_ask
    from test_plain_figure_words_01 import _model, _reason
    from test_plain_path_01 import _answer

    _set_flag(monkeypatch, value)
    plain_path.reset_cache()
    monkeypatch.setattr(figures, "recover", lambda _state: False)
    if code == "figure_check_unavailable":
        script = _model(
            [_answer("The longest lead time is five days.", (5,))],
            [RuntimeError("upstream down")],
        )
    else:
        script = _model([_answer("Here are the query results.")], [])
    try:
        body = _figure_ask(tmp_path, monkeypatch, script)
    finally:
        plain_path.reset_cache()
    _assert_refusal(body)
    assert body["rows"] == []
    assert code in _reason(body)
    assert "five days" not in body["text"]
    if value == "0":
        assert body["text"] == _OFF_FIGURE_STOPS[code]
        return
    _assert_plain(body["text"], codes={code})
    from dms_executor.plain_reasons import REASON_SENTENCES

    assert body["text"] == REASON_SENTENCES[code]
