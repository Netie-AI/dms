"""Four harnesses, one OpenVault role. The scorer is shared and model-free.

``plain`` is the DeepSeek-style one-shot (schema + question, SQL only).
``dms`` is the product loop: schema/ontology context, one SQL call, execute,
one error repair. ``langgraph`` is the same steps as a StateGraph.
``dsh`` is official DeepSeek Harness in an isolated home.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from evals.heldout.arms import parse_reply, plain_body, reject_route_fields, sql_from_reply
from evals.heldout.cost import split_cost
from evals.heldout.gold import execute_readonly, locate_db

Complete = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]

_DMS_SYSTEM = (
    "You are the analyst for this Space. "
    "The harness executes SQL, caps the rows, and checks the grant. "
    "Write one read-only SQLite SELECT that uses only tables in <schema>. "
    "Reply with JSON keys decision and sql. "
    "decision is answer, refusal, or ask_back. sql is empty on refusal or ask_back. "
    "Do not state a figure."
)
_REPAIR_SYSTEM = (
    "The SELECT failed. Write a replacement read-only SELECT that uses only "
    "tables in <schema>, or set decision to ask_back. "
    "Reply with JSON keys decision and sql."
)


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _execute(
    db_root: Any,
    item: Mapping[str, Any],
    sql: str,
) -> tuple[list[tuple[Any, ...]] | None, str | None]:
    try:
        db_path = locate_db(db_root, str(item.get("db_id") or ""))
    except Exception:
        return None, "db_missing"
    return execute_readonly(db_path, sql)


def stub_complete(canned: Mapping[str, Any], arm: str) -> Complete:
    """Look up a canned reply. No network."""

    def complete(step: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        del payload
        qid = str(complete.qid)  # type: ignore[attr-defined]
        row = canned[arm][qid]
        if not isinstance(row, dict):
            raise ValueError("stub_row")
        if step in row and isinstance(row[step], dict):
            return dict(row[step])
        return dict(row)

    complete.qid = ""  # type: ignore[attr-defined]
    return complete


def live_complete(
    role: str,
    env: Mapping[str, str],
    post: Callable[[str, dict[str, Any], dict[str, str]], tuple[int, Any]],
) -> Complete:
    """POST /v1/chat/completions. Role is the OpenVault route. No model id."""

    def complete(step: str, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        del step
        url = str(env["OPENVAULT_URL"]).rstrip("/") + "/v1/chat/completions"
        body = {"role": role, "messages": list(payload.get("messages") or [])}
        reject_route_fields(body)
        key = str(env.get("OPENVAULT_API_KEY") or "").strip()
        headers = {"Authorization": "Bearer " + key} if key else {}
        status, reply = post(url, body, headers)
        if not isinstance(reply, dict):
            reply = {"error": "not_json", "status": status}
        parsed = parse_reply(reply)
        out = dict(reply)
        if parsed["sql"] and "sql" not in out:
            out["sql"] = parsed["sql"]
        if parsed["decision"] and "decision" not in out:
            out["decision"] = parsed["decision"]
        out["status"] = status
        return out

    return complete


def run_plain(
    item: Mapping[str, Any],
    schema: str,
    complete: Complete,
    db_root: Any,
    role: str,
) -> dict[str, Any]:
    """One-shot SQL. Same body as the held-out plain arm."""
    started = time.perf_counter()
    body = plain_body(role, str(item.get("question") or ""), schema)
    payload = complete("sql", body)
    parsed = parse_reply(payload)
    sql = parsed["sql"] or sql_from_reply(payload)
    decision = parsed["decision"] or ("answer" if sql else "")
    rows, err = (None, None)
    if sql and decision not in {"refusal", "ask_back"}:
        rows, err = _execute(db_root, item, sql)
        if err:
            rows = None
    return {
        "sql": sql,
        "decision": decision,
        "rows": rows,
        "exec_error": err or "",
        "repair_used": False,
        "schema": schema,
        "plan": "",
        "plan_step": False,
        "parts": split_cost(payload),
        "ms": (time.perf_counter() - started) * 1000,
        "payload": payload,
    }


def run_dms(
    item: Mapping[str, Any],
    schema: str,
    complete: Complete,
    db_root: Any,
) -> dict[str, Any]:
    """Context, SQL, execute, one repair. Matches the AI-floor loop, not /ask."""
    started = time.perf_counter()
    ontology = str(item.get("ontology") or "")
    user = (
        "<schema>\n"
        + _xml(schema)
        + "\n</schema>\n<ontology>\n"
        + _xml(ontology)
        + "\n</ontology>\n<question>\n"
        + _xml(str(item.get("question") or ""))
        + "\n</question>"
    )
    body = {
        "messages": [
            {"role": "system", "content": _DMS_SYSTEM},
            {"role": "user", "content": user},
        ]
    }
    reject_route_fields(body)
    payload = complete("sql", body)
    parts = split_cost(payload)
    parsed = parse_reply(payload)
    sql = parsed["sql"]
    decision = parsed["decision"] or ("answer" if sql else "")
    rows, err = (None, None)
    repair_used = False
    if sql and decision not in {"refusal", "ask_back"}:
        rows, err = _execute(db_root, item, sql)
        if err:
            repair_used = True
            repair_user = (
                user
                + "\n<sql>\n"
                + _xml(sql)
                + "\n</sql>\n<error>\n"
                + _xml(err)
                + "\n</error>"
            )
            repair_body = {
                "messages": [
                    {"role": "system", "content": _REPAIR_SYSTEM},
                    {"role": "user", "content": repair_user},
                ]
            }
            reject_route_fields(repair_body)
            repaired = complete("repair", repair_body)
            parts.extend(split_cost(repaired))
            parsed = parse_reply(repaired)
            sql = parsed["sql"] or sql
            decision = parsed["decision"] or decision
            rows, err = (None, err)
            if sql and decision not in {"refusal", "ask_back"}:
                rows, err = _execute(db_root, item, sql)
                if err:
                    rows = None
            else:
                err = ""
                rows = None
        else:
            err = ""
    return {
        "sql": sql,
        "decision": decision,
        "rows": rows,
        "exec_error": err or "",
        "repair_used": repair_used,
        "schema": schema,
        "plan": "",
        "plan_step": False,
        "parts": parts,
        "ms": (time.perf_counter() - started) * 1000,
        "payload": payload,
    }


def run_langgraph_arm(
    item: Mapping[str, Any],
    schema: str,
    complete: Complete,
    db_root: Any,
) -> dict[str, Any]:
    from evals.heldout.langgraph_arm import build_graph

    started = time.perf_counter()
    holder = getattr(complete, "_holder", None)
    if not isinstance(holder, dict):
        holder = {"item": item, "db_root": db_root}

        def execute(sql: str) -> tuple[list[tuple[Any, ...]] | None, str | None]:
            return _execute(holder["db_root"], holder["item"], sql)

        complete._holder = holder  # type: ignore[attr-defined]
        complete._graph = build_graph(complete, execute)  # type: ignore[attr-defined]
    holder["item"] = item
    holder["db_root"] = db_root
    app = complete._graph  # type: ignore[attr-defined]
    state = app.invoke(
        {
            "question": str(item.get("question") or ""),
            "schema": schema,
            "ontology": str(item.get("ontology") or ""),
            "plan": "",
            "sql": "",
            "decision": "",
            "error": "",
            "rows": None,
            "repair_used": False,
            "parts": [],
        }
    )
    err = str(state.get("error") or "")
    rows = state.get("rows")
    if err:
        rows = None
    return {
        "sql": str(state.get("sql") or ""),
        "decision": str(state.get("decision") or ""),
        "rows": rows,
        "exec_error": err,
        "repair_used": bool(state.get("repair_used")),
        "schema": schema,
        "plan": str(state.get("plan") or ""),
        "plan_step": True,
        "parts": list(state.get("parts") or []),
        "ms": (time.perf_counter() - started) * 1000,
        "payload": {"plan": state.get("plan")},
    }


def run_dsh_arm(
    item: Mapping[str, Any],
    schema: str,
    complete: Complete,
    db_root: Any,
    role: str,
) -> dict[str, Any]:
    from evals.heldout.dsh_arm import run_dsh

    return run_dsh(item, schema, complete, db_root, role)


def run_harness(
    arm: str,
    item: Mapping[str, Any],
    schema: str,
    complete: Complete,
    db_root: Any,
    role: str,
) -> dict[str, Any]:
    if arm == "plain":
        return run_plain(item, schema, complete, db_root, role)
    if arm == "dms":
        return run_dms(item, schema, complete, db_root)
    if arm == "langgraph":
        return run_langgraph_arm(item, schema, complete, db_root)
    if arm == "dsh":
        return run_dsh_arm(item, schema, complete, db_root, role)
    raise ValueError("arm")


def bind_stub_qid(complete: Complete, qid: str) -> None:
    if hasattr(complete, "qid"):
        complete.qid = qid  # type: ignore[attr-defined]
