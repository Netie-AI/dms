"""Provider tool-call parse keeps id, name and args.

The extra_content round-trip hole is #1139. list_spellings ending the
question is #1143. Those cases are not in this file: a strict xfail would
XPASS and break the fix PR.
"""

from __future__ import annotations

from typing import Any

from dms_executor.plain_path import _tool_calls


def test_tool_calls_parse_id_name_args() -> None:
    reply: dict[str, Any] = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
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
    assert calls[0]["id"] == "c1"
    assert calls[0]["name"] == "run_sql"
    assert calls[0]["args"] == {"sql": "SELECT 1"}
