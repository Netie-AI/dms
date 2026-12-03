"""VALIDATE-SENTENCE-01: a refused query is told in a named sentence, never a generic one.

Before this fix the generative lane wrapped every SQL-check code as
``validate:<code>`` and ``customer_abstain_text`` read the head ``validate``,
which is no gap it knows. So a Space asked about a table it was never granted
answered "I cannot certify an ontology-grounded query for that question", and
the asker was not told the data is not granted or who can grant it. The AI
floor's ``_sentence`` had the same miss for a prefixed code.

Now every code the SQL check can return has its own sentence on both lanes. A
grant miss says the Space has not been granted the data and names the steward
as the one who grants it. No sentence names a table.

The envelope tests go through ``POST /v1/chat/ask`` with ``assert_envelope_valid``
(CLAUDE.md rules 10 and 10a). The SQL is planted; no model is called.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from test_ask_reconfirm_01 import _UNGRANTED_CASES, _armed_ask
from test_floor_grant_retry_01 import _SUPPLIER_JOIN, _SWAPPED
from test_floor_grant_retry_01 import _ask as _floor_ask

_EXECUTOR = Path(__file__).resolve().parents[1] / "packages" / "executor" / "dms_executor"

#: What a grant miss must say: not granted, and who grants it.
_NOT_GRANTED = "has not been granted to this Space"
_WHO = "steward"


@pytest.mark.parametrize(("question", "space_id", "table", "sql"), _UNGRANTED_CASES)
def test_generative_lane_names_the_grant_miss_and_who_grants_it(
    question: str,
    space_id: str,
    table: str,
    sql: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Must fail on main: the text was the generic "cannot certify" sentence."""
    body, prompts = _armed_ask(monkeypatch, tmp_path, question=question, space_id=space_id, sql=sql)
    assert "GEN-01: validate:ungranted" in body["assumptions"]
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == [] and body["values"] == []
    assert body["sql_used"] is None
    text = body["text"]
    assert _NOT_GRANTED in text, text
    assert _WHO in text, text
    assert "cannot certify an ontology-grounded query" not in text
    assert table not in text
    assert table not in json.dumps({k: v for k, v in body.items() if k != "assumptions"})
    assert prompts == []


def test_ai_floor_names_the_grant_miss_and_who_grants_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Must fail on main: the floor said "does not grant" but not who grants it."""
    env, cortex, _ov = _floor_ask(
        tmp_path,
        monkeypatch,
        "List the supplier names for late shipments.",
        [_SUPPLIER_JOIN, _SWAPPED],
    )
    assert cortex.submits == []
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert env["sql_used"] is None
    assert _NOT_GRANTED in env["text"], env["text"]
    assert _WHO in env["text"], env["text"]
    assert "suppliers" not in json.dumps(env)


def _returned_heads(path: Path, functions: set[str] | None = None) -> set[str]:
    """Heads of the string codes ``return`` statements in ``path`` can produce."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    heads: set[str] = set()

    def _lead(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr) and node.values:
            return _lead(node.values[0])
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return _lead(node.left)
        return None

    scopes: list[ast.AST] = [tree]
    if functions is not None:
        scopes = [
            n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in functions
        ]
    for scope in scopes:
        for node in ast.walk(scope):
            if isinstance(node, ast.Return) and node.value is not None:
                lead = _lead(node.value)
                if lead is None:
                    continue
                head = lead.split(":", 1)[0].strip()
                if head and head.replace("_", "").isalnum() and head.islower():
                    heads.add(head)
    return heads


def test_every_code_the_sql_check_can_return_has_a_named_sentence() -> None:
    """A new SQL-check code with no sentence fails here, so the class cannot return."""
    from dms_executor.ai_floor import _sentence
    from dms_executor.demo_warehouse import RESERVED_PARAM_AS_OF
    from dms_executor.gen_path_refuse import VALIDATE_SENTENCES, customer_abstain_text

    # The whole of grant_struct: serve_gap's helpers return codes too.
    emitted = _returned_heads(_EXECUTOR / "grant_struct.py")
    emitted |= _returned_heads(
        _EXECUTOR / "generative_ask.py", {"_validate_compiled_sql", "_refusal_before_explain"}
    )
    emitted.add(RESERVED_PARAM_AS_OF.split(":", 1)[0])
    # The scan must see the codes it is guarding, or it proves nothing.
    assert {"ungranted", "multi_statement", "hostile_sql", "explain"} <= emitted, emitted

    missing = sorted(emitted - set(VALIDATE_SENTENCES))
    assert missing == [], f"SQL-check codes with no named sentence: {missing}"

    generic_gen = customer_abstain_text("validate:no_such_code")
    generic_floor = _sentence("validate:no_such_code")
    for head in sorted(emitted):
        for reason in (f"validate:{head}", f"validate:{head}:detail", f"checker:{head}"):
            gen = customer_abstain_text(reason)
            floor = _sentence(reason)
            assert gen == VALIDATE_SENTENCES[head], (reason, gen)
            assert floor == VALIDATE_SENTENCES[head], (reason, floor)
            assert gen != generic_gen and floor != generic_floor
            assert "detail" not in gen


@pytest.mark.parametrize(
    "reason",
    [
        "ungranted",
        "ungranted:suppliers",
        "validate:ungranted:alerts",
        "validate:sql_relation_not_granted",
        "sql_relation_not_granted",
        "checker:ungranted",
    ],
)
def test_grant_miss_sentence_is_the_same_everywhere_and_names_no_table(reason: str) -> None:
    from dms_executor.ai_floor import _sentence
    from dms_executor.gen_path_refuse import customer_abstain_text

    gen = customer_abstain_text(reason)
    assert gen == _sentence(reason)
    assert _NOT_GRANTED in gen and _WHO in gen
    for name in ("suppliers", "alerts"):
        assert name not in gen


def test_unparsed_is_not_told_as_a_grant_miss() -> None:
    """``ungranted:unparsed`` is SQL the checker could not read, not a missing grant."""
    from dms_executor.gen_path_refuse import customer_abstain_text

    text = customer_abstain_text("validate:ungranted:unparsed")
    assert _NOT_GRANTED not in text
    assert "could not read" in text
