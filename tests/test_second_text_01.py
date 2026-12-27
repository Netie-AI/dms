"""SECOND-TEXT-01: the text DMS writes after a refused one keeps what DMS says beside it.

When the envelope withholds the first text, DMS writes the answer again from the rows. That
second text used to lose the notices, the split by currency and the line that one total is
not a total for each group. Nothing here depends on a flag.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import envelope
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain
from test_plain_figure_words_01 import _quantities
from test_plain_path_01 import Script, _answer, _use

SAID = "Here is what was found for it."


@pytest.fixture
def parts(tmp_path: Path) -> Path:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE SCHEMA bronze")
    con.execute("CREATE TABLE bronze.parts (maker VARCHAR, qty INTEGER)")
    con.execute(
        "INSERT INTO bronze.parts VALUES ('Acme Co 2.50', 10), ('ACME CO. 2.50', 20), ('Borg', 5)"
    )
    con.execute("CREATE TABLE bronze.inv (amount DECIMAL(10, 2), currency VARCHAR)")
    con.execute("INSERT INTO bronze.inv VALUES (10.5, 'MYR'), (20.25, 'SGD'), (5, 'MYR')")
    con.close()
    reset_cache()
    return db


def _ask(db: Path, sql: str, question: str = "Show it") -> dict[str, Any]:
    def step(_messages: Any) -> Any:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([])
        if tools == ["return_answer"]:
            return _answer(SAID, ())
        return _use("run_sql", {"sql": sql}, str(len(script.calls)))

    script = Script([step])
    env = run_plain(
        question,
        warehouse=db,
        grantable={"bronze.parts", "bronze.inv"},
        dialect="duckdb",
        chat=script,
    )["envelope"]
    assert_envelope_valid(env)
    return env


def _first_text_refused(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    real, texts = envelope.build_answer_envelope, []

    def build(**kw: Any) -> dict[str, Any]:
        texts.append(kw["text"])
        return real(**({**kw, "text": f"{kw['text']} It was 987.65."} if len(texts) == 1 else kw))

    monkeypatch.setattr(envelope, "build_answer_envelope", build)
    return texts


def test_a_notice_that_holds_a_price_does_not_cost_the_answer(parts: Path) -> None:
    """Not a trick: the notice names 'ACME CO. 2.50', and 2.50 is in no row."""
    env = _ask(parts, "SELECT SUM(qty) AS qty FROM bronze.parts WHERE maker = 'Acme Co 2.50'")
    assert env["abstained"] is False, env["text"]
    assert [int(r["qty"]) for r in env["rows"]] == [10]
    assert "10" in env["text"] and "cannot cite" not in env["text"], env["text"]


def test_the_split_by_currency_is_kept(parts: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    texts = _first_text_refused(monkeypatch)
    env = _ask(
        parts,
        "SELECT currency, SUM(amount) AS amount FROM bronze.inv GROUP BY 1 ORDER BY 1",
        "What is the total amount?",
    )
    assert len(texts) == 2 and env["abstained"] is False, env["text"]
    assert "987" not in env["text"]
    assert "By currency: MYR 15.50; SGD 20.25." in env["text"], env["text"]
    assert [str(r["amount"]) for r in env["rows"]] == ["15.50", "20.25"]


def test_one_total_is_not_passed_off_as_one_for_each(
    parts: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    texts = _first_text_refused(monkeypatch)
    env = _ask(parts, "SELECT SUM(qty) AS qty FROM bronze.parts", "Total qty by maker")
    assert len(texts) == 2 and env["abstained"] is False, env["text"]
    assert envelope.ONE_TOTAL in env["text"], env["text"]
    assert [int(r["qty"]) for r in env["rows"]] == [35]
