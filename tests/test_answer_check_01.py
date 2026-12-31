"""ANSWER-CHECK-01: DMS_JUDGE_GATES replaces the word-reading shape gates.

On unless the digit ``0``. One model-judged check reads the question, the SQL
and the returned rows. A refusal is fed back for one retry; a second one
abstains. A check that cannot be read leaves the AST E10/E11/E12 gates in
force. Pytest pins ``0`` (no model). Kill-switch ``0``: no call.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.inplace_ask import run_inplace_ask
from dms_executor.plain_path import reset_cache, run_plain
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

FLAG = "DMS_JUDGE_GATES"
# "top 3" against one ungrouped total is what the old shape gate withholds.
QUESTION = "what is the total of the top 3 bins"
TOTAL = "SELECT SUM(qty) AS total FROM stock"
TOP3 = "SELECT SUM(qty) AS total FROM (SELECT qty FROM stock ORDER BY qty DESC LIMIT 3) t"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    calls = [{"id": f"c_{name}", "type": "function", "function": fn}]
    message = {"role": "assistant", "tool_calls": calls}
    return {"choices": [{"message": message}], "cost_usd": 0.0}


class Script:
    """Scripted writer and judge. ``judged`` keeps what the judge was shown."""

    def __init__(self, sqls: list[str], verdicts: list[Any], figure: int) -> None:
        self.sqls = list(sqls)
        self.verdicts = list(verdicts)
        self.figure = figure
        self.judged: list[str] = []
        self.tool_replies: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        names = [t["function"]["name"] for t in kwargs.get("tools") or []]
        if names == ["judge_answer"]:
            self.judged.append(str(messages[-1]["content"]))
            verdict = self.verdicts.pop(0)
            if verdict is None:
                return {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
            return _call("judge_answer", verdict)
        if names == ["list_quantities"]:
            return _call("list_quantities", {"quantities": [self.figure]})
        replies = [str(m["content"]) for m in messages if m.get("role") == "tool"]
        self.tool_replies = replies or self.tool_replies
        if "run_sql" in names and self.sqls:
            return _call("run_sql", {"sql": self.sqls.pop(0)})
        if "return_answer" in names:
            return _call(
                "return_answer",
                {"direct_answer": "The total is {f1}.", "figures": [self.figure]},
            )
        return {"choices": [{"message": {"role": "assistant", "content": "done"}}]}


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("DMS_PLAIN_PATH", raising=False)
    monkeypatch.setenv(FLAG, "0")
    reset_cache()
    path = tmp_path / "bins.duckdb"
    con = duckdb.connect(str(path))
    con.execute("create table stock (bin varchar, qty integer)")
    con.execute("insert into stock values ('a',10),('b',20),('c',30),('d',40)")
    con.close()
    return path


def _ask(db: Path, script: Script, question: str = QUESTION) -> dict[str, Any]:
    out = run_plain(question, warehouse=db, grantable={"stock"}, dialect="duckdb", chat=script)
    env = out["envelope"]
    assert_envelope_valid(env)
    return env


def test_flag_off_makes_no_judge_call_and_keeps_the_gate(db: Path) -> None:
    script = Script([TOP3], [], 90)
    env = _ask(db, script)
    assert script.judged == []
    assert env["abstained"] is True and env["rows"] == []


def test_unset_flag_runs_the_judge_when_a_chat_exists(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    script = Script([TOP3], [{"answers": True, "why": ""}], 90)
    env = _ask(db, script)
    assert script.judged, "default-on calls the judge when a chat exists"
    assert env["abstained"] is False
    assert env["rows"] == [{"total": 90}]
    assert "90" in env["text"]


def test_yes_serves_what_the_word_gate_withheld(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    script = Script([TOP3], [{"answers": True, "why": ""}], 90)
    env = _ask(db, script)
    assert env["abstained"] is False
    assert env["rows"] == [{"total": 90}]
    assert "90" in env["text"]
    shown = script.judged[0]
    assert QUESTION in shown and "LIMIT 3" in shown and "90" in shown


def test_no_is_fed_back_once_and_the_retry_is_served(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(FLAG, "1")
    script = Script(
        [TOTAL, TOP3],
        [{"answers": False, "why": "sums every bin"}, {"answers": True, "why": ""}],
        90,
    )
    env = _ask(db, script)
    assert "answer_check: sums every bin" in script.tool_replies[0]
    assert env["abstained"] is False
    assert env["rows"] == [{"total": 90}]
    assert "90" in env["text"]


def test_two_noes_abstain_with_no_figure(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    no = {"answers": False, "why": "sums every bin, 100"}
    script = Script([TOTAL, "SELECT MAX(qty) AS total FROM stock"], [no, no], 100)
    env = _ask(db, script)
    assert env["abstained"] is True
    assert env["rows"] == [] and env["values"] == []
    assert "100" not in env["text"]
    assert "does not answer your question" in env["text"]
    assert len(script.judged) == 2


@pytest.mark.parametrize("unreadable", [None, {"why": "no verdict"}, {"answers": "yes"}])
def test_unreadable_check_keeps_the_old_gate(
    db: Path, monkeypatch: pytest.MonkeyPatch, unreadable: Any
) -> None:
    monkeypatch.setenv(FLAG, "1")
    script = Script([TOP3], [unreadable], 90)
    env = _ask(db, script)
    assert env["abstained"] is True and env["rows"] == []


def test_judge_sees_masked_cells(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    con = duckdb.connect(str(db))
    con.execute("create table people (ic_number varchar, phone varchar)")
    con.execute("insert into people values ('900101-14-5678','012-3456789')")
    con.close()
    script = Script(["SELECT ic_number, phone FROM people"], [{"answers": True, "why": ""}], 0)
    run_plain("list people", warehouse=db, grantable={"people"}, dialect="duckdb", chat=script)
    assert script.judged, "the check ran"
    assert "900101-14-5678" not in script.judged[0]
    assert "012-3456789" not in script.judged[0]


def test_connected_database_path_uses_the_same_check(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "tariffs.sqlite")
    con.execute("create table sku_tariffs (sku_code text primary key, tariff_band text)")
    con.executemany(
        "insert into sku_tariffs values (?, ?)", [("A", "ZERO"), ("B", "STAPLE"), ("C", "ZERO")]
    )
    con.commit()
    con.close()
    rig.as_person("mei_sg")
    reg = rig.client.post(
        f"/v1/spaces/{fx.space_id}/inplace-sources",
        json={
            "source_id": "src_tariffs",
            "alias": "tariffs_db",
            "name": "Tariffs",
            "kind": "sqlite",
            "database": "tariffs.sqlite",
            "owner_person_id": "mei_sg",
            "query_person_ids": ["mei_sg"],
            "location": "Singapore",
        },
    )
    assert reg.status_code == 201, reg.text
    monkeypatch.setenv(FLAG, "1")
    script = Script(
        [
            "SELECT COUNT(*) AS n FROM tariffs_db.sku_tariffs",
            "SELECT COUNT(*) AS n FROM tariffs_db.sku_tariffs WHERE tariff_band = 'ZERO'",
        ],
        [{"answers": False, "why": "counts every band"}, {"answers": True, "why": ""}],
        2,
    )
    out = run_inplace_ask(
        "how many items are in the zero tariff band",
        warehouse=rig.lake,
        grantable=set(),
        dialect="duckdb",
        space_id=fx.space_id,
        asker="mei_sg",
        chat=script,
    )
    assert "counts every band" in script.tool_replies[0]
    assert out["rows"] == [{"n": 2}]
    assert "2" in out["text"] and not out["abstained"]
