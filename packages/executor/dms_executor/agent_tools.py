"""Tools the DMS agent can call, with strict schemas and one dispatcher.

DMS-PYSBX-01 adds ``run_python``: analysis code over registered results, run
in the sandbox (``py_sandbox``). Off unless ``DMS_PY_SANDBOX=1``; with the
flag off ``agent_tools()`` lists nothing new and ``call_tool`` refuses it.

The tool is a harness piece (DR-0012): the model writes the analysis, the
tool holds the limits (no network, non-root, read-only inputs, memory and
time) and registers what the code writes as results with ids, row counts and
sha256. The tool result carries ids, shapes, stdout and stderr tails. It never
carries a file path on the host.

ponytail: one dispatcher in the executor. The agent loop that calls it is
DMS-AGENT-01; until then ``call_tool`` is the seam it calls, with the content
block it returns going back as the ``tool_result``.
"""

from __future__ import annotations

import json
from typing import Any

from dms_executor import py_sandbox
from dms_executor.result_registry import ResultRegistry

RUN_PYTHON = "run_python"

RUN_PYTHON_TOOL: dict[str, Any] = {
    "name": RUN_PYTHON,
    "description": (
        "Run Python analysis code over registered query results in an isolated sandbox "
        "and register what it writes as new results. Use it after run_sql when the "
        "question needs work SQL alone does not do well: forecasting (statsforecast, "
        "statsmodels), models and metrics (scikit-learn, LightGBM), reshaping or "
        "statistics with pandas or Polars, or charts. Do not use it to fetch data: it has "
        "no network and sees only the results named in inputs, read-only. Each input is "
        "a Parquet file at INPUTS['<name>']; query it with duckdb.sql(...) or "
        "polars.scan_parquet(...) and aggregate there rather than loading whole tables "
        "into pandas. Write every output to the directory OUT: .parquet tables, .json "
        "metrics, .png or .svg charts. Each becomes a result with its own result_id, "
        "exact row count and sha256, which is what the answer must cite. SCRATCH is "
        "temporary space. Limits: memory and wall-clock time are capped (default 4 GiB "
        "and 300 s), no subprocesses, no network, no writes outside OUT and SCRATCH. "
        "stdout and stderr come back cut to their last 4000 characters, so print short "
        "summaries, not tables. On an error the result says what failed and how to fix it."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "description": (
                    "Python 3.11 source. INPUTS, OUT and SCRATCH are predefined. "
                    "duckdb, polars, pandas, numpy, pyarrow, statsforecast, statsmodels, "
                    "sklearn and lightgbm are installed."
                ),
            },
            "inputs": {
                "type": "array",
                "description": (
                    "Registered table results the code reads. Empty when the code reads nothing."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Python identifier; the code reads INPUTS[name].",
                        },
                        "result_id": {
                            "type": "string",
                            "description": "A result_id returned by an earlier tool call.",
                        },
                    },
                    "required": ["name", "result_id"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["code", "inputs"],
        "additionalProperties": False,
    },
}


def agent_tools(env: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Tool definitions this executor serves. ``run_python`` only with its flag on."""
    return [RUN_PYTHON_TOOL] if py_sandbox.enabled(env) else []


def _block(tool_use_id: str, payload: dict[str, Any], *, is_error: bool) -> dict[str, Any]:
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": json.dumps(payload, sort_keys=True, default=str),
        "is_error": is_error,
    }


def _inputs(raw: Any) -> dict[str, str] | str:
    if not isinstance(raw, list):
        return "inputs must be a list of {name, result_id} objects"
    found: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"name", "result_id"}:
            return "each input needs exactly name and result_id"
        name, rid = item["name"], item["result_id"]
        if not isinstance(name, str) or not isinstance(rid, str):
            return "input name and result_id must be strings"
        if name in found:
            return f"input name {name!r} is used twice; give each input its own name"
        found[name] = rid
    return found


def call_tool(
    tool_use_id: str,
    name: str,
    tool_input: dict[str, Any],
    *,
    registry: ResultRegistry | None = None,
    limits: py_sandbox.SandboxLimits | None = None,
    backend: str | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Run one tool call and return its ``tool_result`` content block."""
    if name != RUN_PYTHON or not py_sandbox.enabled(env):
        return _block(
            tool_use_id,
            {"ok": False, "code": "unknown_tool", "error": f"no tool named {name!r} here"},
            is_error=True,
        )
    if not isinstance(tool_input, dict) or set(tool_input) - {"code", "inputs"}:
        return _block(
            tool_use_id,
            {"ok": False, "code": "bad_input", "error": "send only code and inputs"},
            is_error=True,
        )
    code = tool_input.get("code")
    if not isinstance(code, str):
        return _block(
            tool_use_id,
            {"ok": False, "code": "bad_input", "error": "code must be a string of Python"},
            is_error=True,
        )
    parsed = _inputs(tool_input.get("inputs", []))
    if isinstance(parsed, str):
        return _block(
            tool_use_id, {"ok": False, "code": "bad_input", "error": parsed}, is_error=True
        )
    result = py_sandbox.run_analysis(
        code,
        parsed,
        registry=registry or ResultRegistry(),
        limits=limits,
        backend=backend,
    )
    return _block(tool_use_id, result, is_error=not result.get("ok"))
