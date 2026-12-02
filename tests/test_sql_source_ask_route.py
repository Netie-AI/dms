"""SQL-source Spaces are readable, and one ask error does not abort a run."""

from __future__ import annotations

from dms_executor.demo_grants import DemoSessionStore, default_readable_names
from dms_executor.generative_ask import _grant_covers
from dms_executor import _file_grounded_selection
from scripts.bird_minidev import score_cases


def test_bronze_grant_covers_the_cited_stem() -> None:
    assert _grant_covers("schools", {"bronze.schools"})
    assert not _grant_covers("other", {"bronze.schools"})


def test_sql_source_is_the_default_readable_set() -> None:
    names = default_readable_names(
        ["locations", "bronze.schools"],
        frozenset({"bronze.schools", "schools"}),
    )
    assert names == ["bronze.schools"]


def test_demo_tables_stay_default_when_no_sql_source() -> None:
    names = default_readable_names(
        ["locations", "inventory", "bronze_upload"],
        frozenset(),
    )
    assert names == ["locations", "inventory"]


def test_file_selection_skips_generation_sql_selection_does_not(monkeypatch) -> None:
    monkeypatch.setattr(
        "dms_executor.sql_sourced_labels",
        lambda *_a, **_k: frozenset({"bronze.schools", "schools"}),
    )
    assert _file_grounded_selection(["sales_q3.xlsx"], None) is True
    assert _file_grounded_selection(["bronze.schools"], None) is False
    assert _file_grounded_selection(None, None) is False


def test_space_with_bronze_is_a_member(monkeypatch) -> None:
    def _tables(_path=None, *, space_id=None):
        if space_id == "sp_bird":
            return ("bronze.schools",)
        return ()

    monkeypatch.setattr("dms_executor.demo_grants.ingested_bronze_tables", _tables)
    store = DemoSessionStore()
    assert store.is_space_member("sp_bird", "user")
    assert store.is_space_member("empty-space", "user") is False


def test_one_ask_error_does_not_abort_the_run() -> None:
    def ask(_question: str) -> dict:
        raise RuntimeError("429")

    def gold(_sql: str):
        return [{"n": 1}], None

    rows = score_cases(
        [{"question_id": 1, "question": "how many", "SQL": "select 1"}],
        ask_fn=ask,
        gold_fn=gold,
    )
    assert len(rows) == 1
    assert rows[0]["verdict"] == "ABSTAIN"
    assert rows[0]["ask_error"] == "RuntimeError"
