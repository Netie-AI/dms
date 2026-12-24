"""SECOND-DRAFT-01: a plain SQL draft votes on a connected-database answer.

``DMS_SECOND_DRAFT=1``. Every assertion is on the envelope from
``POST /v1/chat/ask``: the rows served, the text, and the ask-back.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_executor import inplace_ask
from dms_executor.envelope import assert_envelope_valid
from fixtures.trading_company import build_trading_company_space
from test_trading_company_ops import rig, shim  # noqa: F401 - pytest fixtures

_ALL = "SELECT COUNT(*) AS n FROM tariffs_db.sku_tariffs"
_ZERO = _ALL + " WHERE tariff_band = 'ASEAN-ZERO'"
_STAPLE = _ALL + " WHERE tariff_band = 'STAPLE'"
_QUESTION = "how many items are in the zero tariff band"


def _call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    fn = {"name": name, "arguments": json.dumps(args)}
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": f"c_{name}", "type": "function", "function": fn}],
    }
    return {"choices": [{"message": message}]}


class _Model:
    """One SQL for the draft and one per harness run, in the order they start."""

    def __init__(self, draft: str, runs: list[str]) -> None:
        self.draft = draft
        self.runs = list(runs)
        self.started = 0
        self.drafts = 0
        self.described = ["Every item in the band", "Every item listed", "Staple items"]

    def __call__(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        names = [t["function"]["name"] for t in kwargs.get("tools") or []]
        if names == ["describe_readings"]:
            return _call("describe_readings", {"descriptions": self.described})
        if names == ["run_sql"]:
            self.drafts += 1
            return _call("run_sql", {"sql": self.draft})
        if "return_answer" in names and "run_sql" not in names:
            rows = json.dumps(messages[-1])
            return _call(
                "return_answer",
                {"direct_answer": "The count is {f1}.", "figures": [_figure(rows)]},
            )
        self.started += 1
        return _call("run_sql", {"sql": self.runs.pop(0)})


def _figure(text: str) -> int:
    return int(re.search(r"n\W+(\d+)\}", text.split("<rows>")[1]).group(1))


def _space(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:  # noqa: F811
    fx = build_trading_company_space(rig.client, tmp_path)
    root = tmp_path / "sqlite_sources"
    root.mkdir()
    monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
    con = sqlite3.connect(root / "tariffs.sqlite")
    con.execute("create table sku_tariffs (sku_code text primary key, tariff_band text)")
    con.executemany(
        "insert into sku_tariffs values (?, ?)",
        [("A", "ASEAN-ZERO"), ("B", "STAPLE"), ("C", "ASEAN-ZERO"), ("D", "X"), ("E", "X")],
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
    return str(fx.space_id)


def _ask(
    rig: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: _Model,
    flag: str = "1",
) -> dict[str, Any]:
    monkeypatch.setenv("DMS_SECOND_DRAFT", flag)
    space = _space(rig, tmp_path, monkeypatch)
    monkeypatch.setattr(inplace_ask, "_guarded_ov", lambda: model)
    return dict(rig.ask(space, _QUESTION))


def test_flag_off_runs_once_and_drafts_nothing(rig, tmp_path, monkeypatch) -> None:  # noqa: F811
    model = _Model(_ALL, [_ZERO])
    env = _ask(rig, tmp_path, monkeypatch, model, flag="0")
    assert env["rows"] == [{"n": 2}] and not env["abstained"]
    assert (model.started, model.drafts) == (1, 0)
    assert "second_draft" not in env


def test_same_result_serves_one_run_and_is_not_called_verified(
    rig,  # noqa: F811
    tmp_path,
    monkeypatch,  # noqa: F811
) -> None:
    model = _Model(_ZERO, [_ZERO])
    env = _ask(rig, tmp_path, monkeypatch, model)
    assert env["rows"] == [{"n": 2}] and not env["abstained"]
    assert (model.started, model.drafts) == (1, 1)
    assert env["second_draft"]["status"] == "agreed"
    assert "verif" not in env["text"].lower() and env["badge"] == "AI_SQL_RAN"


def test_second_run_outvotes_the_draft_and_says_so(rig, tmp_path, monkeypatch) -> None:  # noqa: F811
    model = _Model(_ALL, [_ZERO, _ZERO])
    env = _ask(rig, tmp_path, monkeypatch, model)
    assert env["rows"] == [{"n": 2}] and not env["abstained"]
    assert model.started == 2
    assert env["second_draft"]["status"] == "majority"
    assert "different result" in env["text"]


def test_draft_and_second_run_outvote_the_first(rig, tmp_path, monkeypatch) -> None:  # noqa: F811
    model = _Model(_ALL, [_ZERO, _ALL])
    env = _ask(rig, tmp_path, monkeypatch, model)
    assert env["rows"] == [{"n": 5}] and not env["abstained"]
    assert "5" in env["text"] and env["sql_used"].upper().find("WHERE") == -1


def test_split_asks_back_and_a_pick_runs_that_reading(rig, tmp_path, monkeypatch) -> None:  # noqa: F811
    model = _Model(_STAPLE, [_ZERO, _ALL])
    env = _ask(rig, tmp_path, monkeypatch, model)
    assert env["abstained"] and env["rows"] == [] and not env.get("values")
    readings = env["clarify"]["readings"]
    assert [r["row_count"] for r in readings] == [1, 1, 1]
    assert [r["text"] for r in readings] == model.described
    assert all(r["preview_rows"] == [] and r["sql_preview"] == "" for r in readings)
    assert "did not return the same result" in env["text"]
    assert "reconfirm" not in env
    res = rig.client.post(
        "/v1/chat/clarify/pick",
        json={
            "clarify_id": env["clarify"]["clarify_id"],
            "reading_id": readings[1]["id"],
            "space_id": env["space_id"],
            "session_id": "ses_mei_sg",
        },
    )
    assert res.status_code == 200, res.text
    picked = res.json()
    assert_envelope_valid(picked)
    assert picked["rows"] == [{"n": 5}] and not picked["abstained"]


def test_a_description_that_states_a_value_is_replaced(rig, tmp_path, monkeypatch) -> None:  # noqa: F811
    model = _Model(_STAPLE, [_ZERO, _ALL])
    model.described = ["There are 2 of them", "All 5 items", "Staple items"]
    env = _ask(rig, tmp_path, monkeypatch, model)
    texts = [r["text"] for r in env["clarify"]["readings"]]
    assert texts[2] == "Staple items"
    assert not any(ch.isdigit() for t in texts for ch in t)


@pytest.mark.parametrize(
    "draft",
    ["DELETE FROM tariffs_db.sku_tariffs", "SELECT COUNT(*) AS n FROM not_granted_table"],
)
def test_a_refused_draft_never_runs_and_does_not_vote(
    rig,  # noqa: F811
    tmp_path,
    monkeypatch,
    draft,  # noqa: F811
) -> None:
    model = _Model(draft, [_ZERO, _ZERO])
    env = _ask(rig, tmp_path, monkeypatch, model)
    assert env["rows"] == [{"n": 2}] and not env["abstained"]
    assert model.started == 2 and env["second_draft"]["status"] == "majority"
    con = sqlite3.connect(tmp_path / "sqlite_sources" / "tariffs.sqlite")
    assert con.execute("select count(*) from sku_tariffs").fetchone() == (5,)
    con.close()
