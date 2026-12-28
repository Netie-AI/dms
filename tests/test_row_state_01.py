"""ROW-STATE-01: both figures are labelled from the SQL, behind a flag that is off."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dms_executor import plain_path, row_state

FLAG = "DMS_ROW_STATE_FIGURES"
PAIR = (
    "select sum(amount) as total_all_rows, "
    "sum(amount) filter (where status <> 'void') as total_without_void from sales"
)
RANK = (
    "select rep, sum(amount) as a, sum(amount) filter (where status <> 'void') as b "
    "from sales group by rep order by a desc"
)


def test_flag_off_keeps_the_release_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    root = Path(__file__).resolve().parents[1]
    on_disk = (root / "prompts/plain/system.md").read_text(encoding="utf-8").strip()
    assert plain_path.system_prompt() == on_disk
    assert "return both figures" not in on_disk
    # Unnamed "still above/below" uses the latest period in the data, named from rows
    # (#1117 HOLD: do not invent a date line from JOIN ON, integer years, or the clock).
    assert "most recent period the granted data actually holds" in on_disk
    assert "copying those dates from the executed rows" in on_disk
    assert "server clock" in on_disk
    assert not row_state.enabled()
    monkeypatch.setenv(FLAG, "1")
    assert "return both figures as their own columns" in plain_path.system_prompt()
    assert "a name must be read from a table" in plain_path.system_prompt()
    assert plain_path.prompt_version().endswith("-row-state")


def test_labels_come_from_the_column_that_carries_the_filter() -> None:
    verdict = row_state.read(PAIR, "duckdb", [{"total_all_rows": 1310, "total_without_void": 400}])
    assert verdict.refuse is False
    assert "every row: 1,310" in verdict.text
    assert "only rows with status other than 'void': 400" in verdict.text
    assert "total_all_rows" not in verdict.text


def test_ranking_states_its_basis_and_the_new_leader() -> None:
    rows = [{"rep": "Aina", "a": 1000, "b": 100}, {"rep": "Boon", "a": 310, "b": 300}]
    text = row_state.read(RANK, "duckdb", rows).text
    assert "Highest on every row: Aina (1,000)" in text
    assert "Boon (300)" in text
    assert "The leader changes." in text


@pytest.mark.parametrize(
    "sql",
    [
        RANK + " limit 1",
        "select sum(amount) - sum(amount) filter (where status <> 'void') from sales",
        "select sum(amount), sum(amount) filter (where status <> 'void' or amount > 1) from sales",
    ],
)
def test_a_shape_that_cannot_be_labelled_is_refused(sql: str) -> None:
    assert row_state.read(sql, "duckdb", [{"x": 1, "y": 2}]).refuse is True


def test_one_total_is_left_alone() -> None:
    assert row_state.read("select sum(amount) from sales", "duckdb", [{"x": 1}]) is None


def test_served_text_cannot_carry_swapped_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import duckdb
    from dms_executor import verified_queries

    warehouse = tmp_path / "w.duckdb"
    con = duckdb.connect(str(warehouse))
    con.execute("create table sales(rep varchar, amount int, status varchar)")
    con.execute("insert into sales values ('Aina',100,'paid'),('Aina',900,'void')")
    con.close()
    monkeypatch.setattr(verified_queries, "_grantable", lambda s, w: {"sales"})
    wrong = "Without void {f1}; every row {f2}."

    def chat(messages: list, *, tools: list | None = None, timeout: float = 0) -> dict:
        names = [t["function"]["name"] for t in tools or []]
        name, args = "run_sql", {"sql": PAIR}
        if "list_quantities" in names:
            name, args = "list_quantities", {"quantities": []}
        if names == ["return_answer"]:
            name, args = "return_answer", {"direct_answer": wrong, "figures": [1000, 100]}
        call = {"name": name, "arguments": json.dumps(args)}
        message = {"role": "assistant", "content": None}
        message["tool_calls"] = [{"id": name, "type": "function", "function": call}]
        return {"model": "m", "choices": [{"message": message}]}

    def served() -> str:
        plain_path.reset_cache()
        out = plain_path.run_plain(
            "total sales",
            warehouse=warehouse,
            grantable={"sales"},
            dialect="duckdb",
            chat=chat,
            space_id="sp",
        )
        return out["envelope"]["text"]

    monkeypatch.delenv(FLAG, raising=False)
    assert "Without void 1000" in served()
    monkeypatch.setenv(FLAG, "1")
    text = served()
    assert "every row: 1,000; only rows with status other than 'void': 100" in text
    assert "Without void" not in text
