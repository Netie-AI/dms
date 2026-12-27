"""Provider tool-call signatures and list_spellings must not end the question."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import _assistant_message, _tool_calls, reset_cache, run_plain

_OPEN_1139 = pytest.mark.xfail(strict=True, reason="open PR #1139 SIGNED-CALLS-01")
_OPEN_1143 = pytest.mark.xfail(strict=True, reason="open PR #1143 SPELLINGS-LOOK-01")


@_OPEN_1139
def test_a_thought_signature_survives_the_round_trip() -> None:
    extra = {"google": {"thought_signature": "sig-1"}}
    reply = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "extra_content": extra,
                            "function": {
                                "name": "run_sql",
                                "arguments": '{"sql":"SELECT 1"}',
                            },
                        }
                    ]
                }
            }
        ]
    }
    calls = _tool_calls(reply)
    assert calls[0].get("extra_content") == extra
    rebuilt = _assistant_message({}, calls)
    assert rebuilt["tool_calls"][0].get("extra_content") == extra


class _Model:
    def __init__(self) -> None:
        self.n = 0
        self.tools: list[str] = []

    def __call__(self, messages: Any, *, tools: Any, timeout: float) -> dict[str, Any]:
        self.n += 1
        self.tools = [t["function"]["name"] for t in tools]
        if self.n == 1:
            call = {
                "name": "list_spellings",
                "arguments": json.dumps({"table": "debtor", "column": "state"}),
            }
        else:
            call = {
                "name": "return_answer",
                "arguments": json.dumps(
                    {
                        "direct_answer": "SELANGOR is stored two ways.",
                        "explanation": "",
                        "chart_hint": "",
                        "caveats": "",
                    }
                ),
            }
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": str(self.n), "type": "function", "function": call}],
        }
        return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "cost_usd": 0.0}


@pytest.fixture
def lake(tmp_path: Path) -> Iterator[Path]:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute("CREATE TABLE debtor (id VARCHAR, state VARCHAR)")
    con.execute("INSERT INTO debtor VALUES ('1','SELANGOR'), ('2','SEL.')")
    con.close()
    reset_cache()
    yield db
    reset_cache()


@_OPEN_1143
def test_list_spellings_does_not_end_the_question(lake: Path) -> None:
    model = _Model()
    result = run_plain(
        "How many ways is the state written, then how many SELANGOR rows?",
        warehouse=lake,
        grantable={"debtor"},
        dialect="duckdb",
        session_id="s1",
        chat=model,
    )
    assert_envelope_valid(result["envelope"])
    assert model.n >= 2, model.n
