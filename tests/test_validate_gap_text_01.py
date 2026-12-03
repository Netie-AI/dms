"""F-TBD-23 VALIDATE-GAP-TEXT-01: a refused SQL check names its gap to the user.

Must fail on main 64aef3d0. Every ``validate:<code>`` fell to the generic
"cannot certify" sentence, so a Space with no grant for the data read like a
model or ontology failure. The user could not tell that a Space admin can fix
it. No model is called: the SQL is planted (PROVIDER: none).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.gen_path_refuse import customer_abstain_text
from test_ask_reconfirm_01 import _UNGRANTED_CASES, _armed_ask

_EXEC = Path(__file__).resolve().parents[1] / "packages" / "executor" / "dms_executor"
_GENERIC = customer_abstain_text("no_such_reason_at_all")
_TAIL = "zz_private_table"
#: A reason code: a lower-case token, optionally one ``:qualifier`` (helpers return quotes).
_CODE = re.compile(r"[a-z][a-z_]*(?::[A-Za-z_]+)?")


@pytest.mark.parametrize(("question", "space_id", "table", "sql"), _UNGRANTED_CASES)
def test_ungranted_refusal_tells_the_user_who_can_grant_it(
    question: str,
    space_id: str,
    table: str,
    sql: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    body, prompts = _armed_ask(monkeypatch, tmp_path, question=question, space_id=space_id, sql=sql)
    assert_envelope_valid(body)
    assert "GEN-01: validate:ungranted" in body["assumptions"]
    assert body["abstained"] is True
    assert body["badge"] == "ABSTAIN"
    assert body["rows"] == []
    assert body["values"] == []
    assert body["sql_used"] is None
    text = body["text"]
    assert text != _GENERIC, "the user got the generic sentence for a grant gap"
    assert "(gap: ungranted)" in text
    assert "not been granted" in text
    assert "Space admin" in text
    assert table not in text.lower(), "a table name reached the user"
    assert prompts == []


def _string_head(node: ast.expr) -> str | None:
    """The literal code a ``return`` hands back, or the literal head of a built one."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _string_head(node.left)
    return None


def _returned_codes(path: Path, only: set[str] | None = None) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    codes: set[str] = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or (only is not None and fn.name not in only):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Return) and node.value is not None:
                head = _string_head(node.value)
                if head and _CODE.fullmatch(head.rstrip(":")):
                    codes.add(head.rstrip(":"))
    return codes


def _check_codes() -> set[str]:
    """Every code the SQL check can put behind ``validate:``, read from the source."""
    from dms_executor.demo_warehouse import RESERVED_PARAM_AS_OF

    codes = _returned_codes(_EXEC / "grant_struct.py")
    codes |= _returned_codes(
        _EXEC / "generative_ask.py", only={"_validate_compiled_sql", "_refusal_before_explain"}
    )
    codes |= {RESERVED_PARAM_AS_OF, "keep_gt_empty"}
    return codes


def test_the_source_scan_finds_the_known_codes() -> None:
    """The scan can fail: an empty or broken read would pass the guard below."""
    found = _check_codes()
    for code in (
        "ungranted",
        "ungranted:unparsed",
        "sql_relation_not_granted",
        "sql_relation_unresolved",
        "multi_statement",
        "statement_not_allowed",
        "hostile_sql",
        "explain",
        "warehouse_missing",
    ):
        assert code in found, code


@pytest.mark.parametrize("prefix", ["validate:", "checker:"])
@pytest.mark.parametrize("code", sorted(_check_codes()))
def test_every_check_code_has_a_named_sentence(prefix: str, code: str) -> None:
    for reason in (f"{prefix}{code}", f"{prefix}{code}:{_TAIL}"):
        text = customer_abstain_text(reason)
        assert text != _GENERIC, f"{reason} has no named sentence"
        assert "(gap: " in text, reason
        assert "not executing" in text, reason
        assert _TAIL not in text, f"{reason}: the tail reached the user"


@pytest.mark.parametrize(
    "reason",
    [
        "ungranted",
        "ungranted:shipments",
        "validate:ungranted:shipments",
        "sql_relation_not_granted",
    ],
)
def test_grant_gap_without_prefix_or_with_a_table_is_named_and_hides_the_table(reason: str) -> None:
    text = customer_abstain_text(reason)
    assert "not been granted" in text, reason
    assert "Space admin" in text, reason
    assert "shipments" not in text, reason


def test_gaps_outside_the_check_keep_their_sentence() -> None:
    assert customer_abstain_text("submit_failed") == _GENERIC
    assert "(gap: unknown_measure: no measure named 'profit')" in customer_abstain_text(
        "unknown_measure: no measure named 'profit'"
    )
    assert "(gap: multi_statement)" in customer_abstain_text("multi_statement")
