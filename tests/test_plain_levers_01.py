"""DMS_PLAIN_VQ and DMS_PLAIN_VALUE_LINK on the plain path (plain_levers.py).

Both flags default off and accept only the digit 1. Off, the plain path's
first user message is the exact snapshot it was before this change. On, the
verified examples and value hints are added as context. A benchmark question
never retrieves its own pair, the #716 hash file excludes its questions (and
fails closed), ``DMS_EVAL_MODE=1`` reads no store, and an example that reads
an ungranted table or carries a personal value never reaches the model.

The model is a mock. No provider is called.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import plain_levers
from dms_executor.plain_path import _user_block, reset_cache, run_plain
from dms_executor.value_link import reset as reset_link

SPACE = "space-plain-levers-01"
ASKED = "how many units did the North region sell"
SNAPSHOT = (
    "<examples>\nnone\n</examples>\n"
    "<question>\nhow many units did the North region sell\n</question>"
)
GRANTS = {"sales", "customers"}
FLAGS = (
    plain_levers.VQ_FLAG,
    plain_levers.VALUE_LINK_FLAG,
    "DMS_EVAL_MODE",
    "DMS_EVAL_QUESTION_HASHES_FILE",
    "DMS_VQ_RAG",
    "DMS_VALUE_LINK",
    "DMS_FEEDBACK_LEARN",
    "DMS_FEEDBACK_LOOP",
    "DMS_LEARNED_MEMORY",
    "DMS_PICK_MEMORY",
    "DMS_VQ_SKELETON",
    "DMS_SEMANTIC_IMPORT",
    "DMS_SCORED_PACK_HASHES",
    "DMS_SCORED_ITEM_HASHES",
    "DMS_SCORED_ITEM_HASHES_FILE",
    "DMS_SCORED_RESULT_HASHES",
)

# Stored pairs. The first is the asked question itself (its "gold" pair).
OWN = (ASKED, "SELECT SUM(qty) AS gold_marker FROM sales WHERE region = 'North'")
SIMILAR = (
    "how many units did the South region sell",
    "SELECT SUM(qty) AS similar_marker FROM sales WHERE region = 'South'",
)
EMAIL = (
    "how many units did the customer ada@example.com buy",
    "SELECT SUM(s.qty) AS email_marker FROM sales s "
    "WHERE s.region IN (SELECT region FROM customers WHERE email = 'ada@example.com')",
)
NAME = (
    "how many units did Ada Lovelace's region sell",
    "SELECT COUNT(*) AS name_marker FROM customers WHERE full_name = 'Ada Lovelace'",
)
REVOKED_GRANT = (
    "how many units did the North region sell by salary band",
    "SELECT SUM(amount) AS salary_marker FROM salaries WHERE band = 'North'",
)


class Capture:
    """A model that writes no SQL. It records the messages it was sent."""

    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []

    def __call__(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        timeout: float = 0.0,
    ) -> dict[str, Any]:
        self.calls.append(json.loads(json.dumps(messages)))
        return {"choices": [{"message": {"role": "assistant", "content": "no sql"}}]}

    def first_user(self) -> str:
        assert self.calls, "the model was not called"
        return str(self.calls[0][1]["content"])

    def first_system(self) -> Any:
        return self.calls[0][0]


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in FLAGS:
        monkeypatch.delenv(name, raising=False)
    reset_cache()
    reset_link()


def _warehouse(tmp_path: Path, pairs: list[tuple[str, str]], *, revoked: bool = False) -> Path:
    path = tmp_path / f"levers_{uuid.uuid4().hex[:8]}.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE sales (region VARCHAR, qty INTEGER)")
    con.execute("INSERT INTO sales VALUES ('North', 4), ('South', 7), ('East', 2)")
    con.execute("CREATE TABLE customers (email VARCHAR, full_name VARCHAR, region VARCHAR)")
    con.execute(
        "INSERT INTO customers VALUES ('ada@example.com', 'Ada Lovelace', 'North'), "
        "('bea@example.com', 'Bea Miles', 'South')"
    )
    con.execute("CREATE TABLE salaries (band VARCHAR, amount INTEGER)")
    con.execute("INSERT INTO salaries VALUES ('North', 5100)")
    con.close()
    _store(path, pairs, revoked=revoked)
    return path


def _store(path: Path, pairs: list[tuple[str, str]], *, revoked: bool = False) -> None:
    from dms_executor.verified_queries import (
        _TABLE,
        _connect,
        _ensure,
        normalize_verified_question,
        scope_key,
    )

    con = _connect(path, write=True, seed=False)
    try:
        _ensure(con)
        for question, sql in pairs:
            con.execute(
                f"INSERT INTO {_TABLE} (asset_id, space_id, question, question_norm, "
                "sql_text, synonyms_json, created_at, provenance, revoked_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    f"vq_{uuid.uuid4().hex[:16]}",
                    scope_key(SPACE),
                    question,
                    normalize_verified_question(question),
                    sql,
                    "[]",
                    datetime.now(UTC),
                    "yes:vote",
                    datetime.now(UTC) if revoked else None,
                ],
            )
    finally:
        con.close()


def _ask(path: Path, question: str = ASKED, grants: set[str] | None = None) -> Capture:
    model = Capture()
    run_plain(
        question,
        warehouse=path,
        grantable=set(GRANTS if grants is None else grants),
        dialect="duckdb",
        space_id=SPACE,
        session_id="sess-levers",
        chat=model,
        ontology_items=[],
        skip_compose=False,
    )
    return model


# ---------------------------------------------------------------- flags
def test_flags_are_the_digit_1_only() -> None:
    for check, name in (
        (plain_levers.vq_enabled, plain_levers.VQ_FLAG),
        (plain_levers.value_link_enabled, plain_levers.VALUE_LINK_FLAG),
    ):
        assert check({}) is False
        for raw in ("0", "", "true", "yes", "on", "2", "1.0"):
            assert check({name: raw}) is False, raw
        assert check({name: "1"}) is True
        assert check({name: " 1 "}) is True


# ---------------------------------------------------------------- off identity
def test_flag_off_prompt_is_the_snapshot(tmp_path: Path) -> None:
    """Both flags off: the user message is byte-for-byte the pre-change text."""
    path = _warehouse(tmp_path, [OWN, SIMILAR])
    model = _ask(path)
    assert model.first_user() == SNAPSHOT
    assert model.first_user() == _user_block(ASKED, "")
    assert len(model.calls[0]) == 2


@pytest.mark.parametrize("raw", ["0", "", "true", "on"])
def test_non_digit_1_values_leave_every_message_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    path = _warehouse(tmp_path, [OWN, SIMILAR])
    baseline = _ask(path)
    # The schema map stays cached: its sample order is not fixed across builds
    # (DuckDB DISTINCT ... LIMIT), and the levers never touch it.
    monkeypatch.setenv(plain_levers.VQ_FLAG, raw)
    monkeypatch.setenv(plain_levers.VALUE_LINK_FLAG, raw)
    flagged = _ask(path)
    assert flagged.calls[0] == baseline.calls[0]
    assert flagged.first_user() == SNAPSHOT


def test_flag_off_reads_no_store_and_no_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.value_link as value_link
    import dms_executor.verified_queries as vq

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("read while the flag is off")

    monkeypatch.setattr(vq, "retrieve_verified_examples", _boom)
    monkeypatch.setattr(value_link, "hint_lines", _boom)
    path = _warehouse(tmp_path, [SIMILAR])
    assert _ask(path).first_user() == SNAPSHOT


# ---------------------------------------------------------------- DMS_PLAIN_VQ
def test_vq_on_adds_similar_examples_and_never_the_asked_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _warehouse(tmp_path, [OWN, SIMILAR])
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    model = _ask(path)
    text = model.first_user()
    assert text != SNAPSHOT
    assert "Verified examples from this Space" in text
    assert "similar_marker" in text
    assert "how many units did the South region sell" in text
    # The asked question's own stored pair is the most similar row; it is excluded.
    assert "gold_marker" not in text
    assert text.endswith("<question>\nhow many units did the North region sell\n</question>")
    # The system prefix (schema, ontology, grants) is untouched by the lever.
    monkeypatch.delenv(plain_levers.VQ_FLAG)
    assert _ask(path).first_system() == model.first_system()


def test_retrieve_exclude_question_drops_only_the_own_pair(tmp_path: Path) -> None:
    from dms_executor.verified_queries import retrieve_verified_examples

    path = _warehouse(tmp_path, [OWN, SIMILAR])
    kwargs: dict[str, Any] = {
        "space_id": SPACE,
        "warehouse": path,
        "grantable": set(GRANTS),
        "dialect": "duckdb",
        "force": True,
        "seed": False,
    }
    default = retrieve_verified_examples(ASKED, **kwargs)
    assert [row["sql"] for row in default][0] == OWN[1]
    assert {row["sql"] for row in default} == {OWN[1], SIMILAR[1]}
    excluded = retrieve_verified_examples(
        "  How many units did the NORTH region sell ", exclude_question=ASKED, **kwargs
    )
    assert [row["sql"] for row in excluded] == [SIMILAR[1]]


def test_vq_eval_hash_file_excludes_listed_questions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.verified_queries import normalize_verified_question

    path = _warehouse(tmp_path, [OWN, SIMILAR])
    listed = hashlib.sha256(normalize_verified_question(SIMILAR[0]).encode("utf-8")).hexdigest()
    hashes = tmp_path / "eval_hashes.txt"
    hashes.write_text(listed + "\n", encoding="utf-8")
    monkeypatch.setenv("DMS_EVAL_QUESTION_HASHES_FILE", str(hashes))
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    text = _ask(path).first_user()
    assert "similar_marker" not in text
    assert "gold_marker" not in text
    assert text == SNAPSHOT


def test_vq_unusable_hash_file_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _warehouse(tmp_path, [SIMILAR])
    monkeypatch.setenv("DMS_EVAL_QUESTION_HASHES_FILE", str(tmp_path / "missing.txt"))
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    assert _ask(path).first_user() == SNAPSHOT


def test_vq_eval_mode_reads_no_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _warehouse(tmp_path, [SIMILAR])
    monkeypatch.setenv("DMS_EVAL_MODE", "1")
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    assert _ask(path).first_user() == SNAPSHOT


def test_vq_revoked_grant_never_leaks_an_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An example over a table this Space no longer grants is not shown."""
    path = _warehouse(tmp_path, [REVOKED_GRANT, SIMILAR])
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    text = _ask(path, grants={"sales"}).first_user()
    assert "salary_marker" not in text
    assert "salaries" not in text
    assert "similar_marker" in text
    # With the grant in place the same example is eligible again.
    reset_cache()
    granted = _ask(path, grants={"sales", "salaries"}).first_user()
    assert "salary_marker" in granted


def test_vq_revoked_row_is_not_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _warehouse(tmp_path, [SIMILAR], revoked=True)
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    assert _ask(path).first_user() == SNAPSHOT


def test_vq_pii_values_never_leak_through_an_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.verified_queries import retrieve_verified_examples

    path = _warehouse(tmp_path, [EMAIL, NAME, SIMILAR])
    asked = "how many units did a customer region sell"
    # The store itself ranks all three: the plain-path filter is what drops two.
    raw = retrieve_verified_examples(
        asked,
        space_id=SPACE,
        warehouse=path,
        grantable=set(GRANTS),
        dialect="duckdb",
        force=True,
        seed=False,
    )
    assert {row["sql"] for row in raw} == {EMAIL[1], NAME[1], SIMILAR[1]}
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    text = _ask(path, question=asked).first_user()
    assert "similar_marker" in text
    for leaked in ("email_marker", "name_marker", "ada@example.com", "Ada Lovelace"):
        assert leaked not in text, leaked


def test_example_safe_checks_column_value_and_free_text() -> None:
    mapped = {"dialect": "duckdb", "tables": {}, "plausible_links": []}

    def _safe(question: str, sql: str, grants: set[str] = GRANTS) -> bool:
        row = {"question": question, "sql": sql}
        return plain_levers.example_safe(row, grants=grants, space_id=None, mapped=mapped)

    assert _safe("units in the North", "SELECT SUM(qty) FROM sales WHERE region = 'North'")
    # A literal bound to a PII-named column.
    assert not _safe("count one", "SELECT COUNT(*) FROM customers WHERE email = 'x'")
    assert not _safe("count one", "SELECT COUNT(*) FROM customers WHERE full_name IN ('Bo')")
    # A literal whose value is PII, whatever the column is called.
    assert not _safe("count", "SELECT COUNT(*) FROM sales WHERE region = 'bo@example.com'")
    # Free text the mask would rewrite.
    assert not _safe(
        "units for bo@example.com", "SELECT SUM(qty) FROM sales WHERE region = 'North'"
    )
    # Not a read on the current grants.
    assert not _safe("units", "SELECT SUM(qty) FROM sales", grants={"customers"})
    assert not _safe("units", "DELETE FROM sales")
    assert not _safe("units", "")


# ---------------------------------------------------------------- DMS_PLAIN_VALUE_LINK
def test_value_link_on_adds_matched_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _warehouse(tmp_path, [])
    monkeypatch.setenv(plain_levers.VALUE_LINK_FLAG, "1")
    text = _ask(path, question="units sold in the north region").first_user()
    assert "<value_hints>" in text
    assert "sales.region=North" in text
    # The hint sits between the examples and the question.
    assert text.index("</examples>") < text.index("<value_hints>") < text.index("<question>")
    assert text.endswith("<question>\nunits sold in the north region\n</question>")


def test_value_link_on_sends_no_personal_column(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _warehouse(tmp_path, [])
    monkeypatch.setenv(plain_levers.VALUE_LINK_FLAG, "1")
    text = _ask(path, question="units for Ada Lovelace ada@example.com").first_user()
    assert "Lovelace" not in text.split("<question>")[0]
    assert "ada@example.com" not in text.split("<question>")[0]
    assert "customers.email" not in text
    assert "customers.full_name" not in text


def test_value_link_ungranted_table_gives_no_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _warehouse(tmp_path, [])
    monkeypatch.setenv(plain_levers.VALUE_LINK_FLAG, "1")
    text = _ask(path, question="units sold in the north region", grants={"customers"}).first_user()
    assert "sales.region" not in text


def test_value_link_no_match_is_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _warehouse(tmp_path, [])
    monkeypatch.setenv(plain_levers.VALUE_LINK_FLAG, "1")
    assert _ask(path, question="zzz qqq").first_user() == _user_block("zzz qqq", "")


def test_value_link_clears_the_floor_tie_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dms_executor.value_link import take_tie

    path = _warehouse(tmp_path, [])
    monkeypatch.setenv(plain_levers.VALUE_LINK_FLAG, "1")
    _ask(path, question="units sold in the north region")
    assert take_tie() is False


def test_both_flags_on_add_both_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _warehouse(tmp_path, [OWN, SIMILAR])
    monkeypatch.setenv(plain_levers.VQ_FLAG, "1")
    monkeypatch.setenv(plain_levers.VALUE_LINK_FLAG, "1")
    text = _ask(path).first_user()
    assert "similar_marker" in text
    assert "gold_marker" not in text
    assert "sales.region=North" in text
