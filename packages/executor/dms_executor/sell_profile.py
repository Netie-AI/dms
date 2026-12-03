"""DMS_SELL_PROFILE. Default off. The digit 1 only.

On, Studio /ask skips the fixed lanes and runs the AI floor
(``dms_executor.ai_floor.run_floor``). SQL comes from an OpenVault
``execute_sql`` tool call, then runs on the warehouse under the floor's
grant, read-only, EXPLAIN, and shape checks. A recorded provider file
(``DMS_SELL_PROVIDER_FIXTURE``) is the no-key stand-in. Stub insights
``query_sql`` is not a source. ``DMS_BIG_SCHEMA`` picks the tables inside
the floor. This module names no model.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

SELL_PROFILE_ENV = "DMS_SELL_PROFILE"
# Recorded OpenVault chat completions. Set only when there is no live key.
PROVIDER_FIXTURE_ENV = "DMS_SELL_PROVIDER_FIXTURE"
# Rows the card shows before See rows pages. Not a query LIMIT.
ROW_CAP = 20
_TOOL_NAME = "execute_sql"
# The floor prompt names the same call run_sql. Either name is the tool.
_TOOL_NAMES = frozenset({_TOOL_NAME, "run_sql"})
_TOOL = {
    "type": "function",
    "function": {
        "name": _TOOL_NAME,
        "description": (
            "Run one read-only SELECT on this Space. "
            "The harness returns rows or the database error."
        ),
        "parameters": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
        },
    },
}
_TIMEOUT_S = 30.0
_cursor: dict[str, Any] = {"path": "", "i": 0, "rows": []}
_provider_calls: list[dict[str, Any]] = []


def enabled(env: dict[str, str] | None = None) -> bool:
    """True only when ``DMS_SELL_PROFILE`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(SELL_PROFILE_ENV) or "").strip() == "1"


def reset_provider_fixture() -> None:
    """Drop the recorded-response cursor. Tests call this between asks."""
    _cursor["path"] = ""
    _cursor["i"] = 0
    _cursor["rows"] = []
    _provider_calls.clear()


def provider_calls() -> list[dict[str, Any]]:
    """Catalogs sent to the provider, in order. Not question routing."""
    return [dict(item) for item in _provider_calls]


def provider_turn(catalog: dict[str, Any]) -> dict[str, Any] | None:
    """One OpenVault turn. The floor executes whatever SQL this returns.

    A chat completion with an ``execute_sql`` tool call is the source.
    A bare ``query_sql`` field, the shape of a stub insights payload, is
    ignored. No key and no fixture is a miss, not a figure.
    """
    if not isinstance(catalog, dict):
        return None
    _provider_calls.append(dict(catalog))
    try:
        raw = _dispatch(catalog)
    except Exception:
        return None
    return _from_provider(raw)


def _dispatch(catalog: dict[str, Any]) -> Any:
    path = os.environ.get(PROVIDER_FIXTURE_ENV, "").strip()
    if path:
        return _fixture_response(path)
    return _post_openvault(catalog)


def _fixture_response(path: str) -> Any:
    if _cursor["path"] != path:
        loaded = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = loaded.get("responses") if isinstance(loaded, dict) else loaded
        _cursor["path"] = path
        _cursor["i"] = 0
        _cursor["rows"] = list(rows) if isinstance(rows, list) else []
    rows = _cursor["rows"]
    index = int(_cursor["i"])
    _cursor["i"] = index + 1
    if not isinstance(rows, list) or index >= len(rows):
        return None
    return rows[index]


_SELL_SYSTEM = (
    "Call the execute_sql tool (run_sql in the prompt) with one "
    "read-only SELECT. Put a short answer in the message content "
    "as JSON."
)


def ov_messages(catalog: Mapping[str, Any]) -> list[dict[str, Any]]:
    """OpenVault messages for one floor turn. Parts keep caller cache_control."""
    sell_system: dict[str, Any] = {"role": "system", "content": _SELL_SYSTEM}
    raw = catalog.get("sql_vote_messages")
    if isinstance(raw, list) and raw:
        parts = [dict(item) for item in raw if isinstance(item, dict)]
        if parts:
            return [sell_system, *parts]
    return [
        sell_system,
        {"role": "user", "content": str(catalog.get("sql_vote_prompt") or "")},
    ]


def _post_openvault(catalog: dict[str, Any]) -> Any:
    """POST /v1/chat/completions. No model id. No call without an ov_ key."""
    url = os.environ.get("OPENVAULT_URL", "").strip().rstrip("/")
    key = ""
    for name in ("OPENVAULT_API_KEY", "CORTEX_API_KEY"):
        raw = os.environ.get(name, "").strip()
        if raw.startswith("ov_"):
            key = raw
            break
    if not url or not key:
        return None
    body: dict[str, Any] = {
        "role": "sql",
        "messages": ov_messages(catalog),
    }
    body["tools"] = [_TOOL]
    body["tool_choice"] = "auto"
    hint = catalog.get("route_hint")
    if hint in {"escalate", "reason"}:
        body["route_hint"] = hint
    timeout = _TIMEOUT_S
    deadline: float | None = None
    slice_s = catalog.get("floor_timeout_s")
    if isinstance(slice_s, (int, float)) and not isinstance(slice_s, bool) and slice_s > 0:
        timeout = min(_TIMEOUT_S, float(slice_s))
        # A floor slice bounds the whole call: no queue wait in OpenVault
        # (X-OpenVault-Max-Wait-S: 0) and the slice is the model's read time.
        deadline = time.monotonic() + 1.0
    from dms_core.ov_chat import Egress, OvCallError, Sends, post_chat

    try:
        return post_chat(
            body,
            # EGRESS-GATE-01: the vote prompt carries the question, the schema
            # and sample values. Any refusal, a denied leave included, is None.
            egress=Egress(
                role="sql", sends=frozenset({Sends.QUESTION, Sends.SCHEMA, Sends.SAMPLES})
            ),
            upstream_s=timeout,
            deadline=deadline,
            api_key=key,
            url=url + "/v1/chat/completions",
        )
    except OvCallError:
        return None


def _message(payload: dict[str, Any]) -> dict[str, Any] | None:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    return message if isinstance(message, dict) else None


def _tool_sql(message: dict[str, Any]) -> str | None:
    calls = message.get("tool_calls")
    if not isinstance(calls, list):
        return None
    for call in calls:
        if not isinstance(call, dict):
            continue
        fn = call.get("function")
        if not isinstance(fn, dict) or fn.get("name") not in _TOOL_NAMES:
            continue
        args = fn.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                continue
        if isinstance(args, dict):
            sql = args.get("sql")
            if isinstance(sql, str) and sql.strip():
                return sql.strip()
    return None


def _content_object(content: Any) -> dict[str, Any] | None:
    if isinstance(content, dict):
        return content
    if not isinstance(content, str) or not content.strip():
        return None
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _from_provider(raw: Any) -> dict[str, Any] | None:
    """Normalize one provider envelope. Insights ``query_sql`` is not read."""
    if not isinstance(raw, dict):
        return None
    message = _message(raw)
    if message is None:
        return None
    extra = _content_object(message.get("content"))
    sql = _tool_sql(message)
    if sql is None and isinstance(extra, dict):
        candidate = extra.get("sql")
        if isinstance(candidate, str) and candidate.strip():
            sql = candidate.strip()
    out: dict[str, Any] = {}
    if sql:
        out["query_sql"] = sql
    content = message.get("content")
    if not sql and extra is None and isinstance(content, str) and content.strip():
        out["text"] = content.strip()
    if isinstance(extra, dict):
        answer = extra.get("answer")
        if isinstance(answer, str) and answer.strip():
            out["answer"] = answer.strip()
        clarify = extra.get("clarify")
        if isinstance(clarify, dict):
            out["clarify"] = clarify
        chart = extra.get("chart_spec") or extra.get("chart")
        if isinstance(chart, dict):
            out["chart_spec"] = chart
    for key in ("served_model", "served_provider", "served_local"):
        if key in raw:
            out[key] = raw[key]
    return out or None


def _clarify_block(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Structured ask-back. Ids and labels come from the payload."""
    if not isinstance(payload, dict):
        return None
    raw = payload.get("clarify")
    if not isinstance(raw, dict):
        return None
    question = raw.get("question")
    if not isinstance(question, str) or not question.strip():
        return None
    readings: list[dict[str, str]] = []
    supplied = raw.get("readings")
    if isinstance(supplied, list):
        for item in supplied:
            if not isinstance(item, dict):
                continue
            rid = item.get("reading_id")
            label = item.get("label")
            if isinstance(rid, str) and rid.strip() and isinstance(label, str) and label.strip():
                readings.append({"reading_id": rid.strip(), "label": label.strip()})
    else:
        options = raw.get("options")
        if isinstance(options, list):
            n = 0
            for item in options:
                if isinstance(item, str) and item.strip():
                    n += 1
                    readings.append({"reading_id": f"r{n}", "label": item.strip()})
    if not readings:
        return None
    from dms_executor.envelope import unbacked_numbers

    spoken = " ".join([question] + [item["label"] for item in readings])
    if unbacked_numbers(spoken, [], []):
        # An ask-back that states a figure no query backs is not served (E9).
        return None
    return {
        "clarify_id": "sell",
        "question": question.strip(),
        "readings": readings[:3],
    }


def _attach_chart(env: dict[str, Any], payload: dict[str, Any] | None) -> None:
    if env.get("abstained") is True or not isinstance(payload, dict):
        return
    rows = env.get("rows")
    if not isinstance(rows, list) or not rows:
        return
    from dms_executor.chart_spec import column_profile, validate_spec

    profile = column_profile(rows)
    spec = validate_spec(payload.get("chart_spec") or payload.get("chart"), profile)
    if spec is None:
        return
    env["chart_spec"] = spec
    env["chart"] = spec


def _decorate(
    env: dict[str, Any],
    payload: dict[str, Any] | None,
    checks: list[str],
) -> dict[str, Any]:
    block = _clarify_block(payload)
    if block is not None and env.get("abstained") is True and not env.get("sql_used"):
        env["clarify"] = block
        env["text"] = block["question"]
    _attach_chart(env, payload)
    env["sell_profile"] = True
    env["sell_row_cap"] = ROW_CAP
    if checks:
        env["sell_checks"] = list(checks)
    return env


def run_sell(
    question: str,
    *,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    submit: Callable[[str], Any],
    ledger_append: Callable[[dict[str, Any]], Any],
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
    session_id: str | None,
    asker: str | None = None,
) -> dict[str, Any]:
    """Studio ask for the sell profile. ``run_floor`` is the harness."""
    from dms_core.ask_stream import note_stage

    captured: dict[str, Any] = {}

    def watching(catalog: dict[str, Any]) -> dict[str, Any] | None:
        payload = compute(catalog)
        if isinstance(payload, dict):
            captured["last"] = payload
        return payload

    from dms_executor.ai_floor import run_floor

    started = time.perf_counter()
    env = run_floor(
        question,
        compute=watching,
        submit=submit,
        ledger_append=ledger_append,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
        space_id=space_id,
        session_id=session_id,
        asker=asker,
    )
    raw = env.get("ai_floor") if isinstance(env, dict) else None
    checks = list(raw.get("checks") or []) if isinstance(raw, dict) else []
    if isinstance(env, dict):
        last = captured.get("last")
        _decorate(env, last if isinstance(last, dict) else None, checks)
        env["sell_ms"] = int((time.perf_counter() - started) * 1000)
    note_stage("answer", "done")
    return env
