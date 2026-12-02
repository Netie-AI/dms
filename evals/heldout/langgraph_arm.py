"""LangGraph harness: plan -> SQL -> execute -> one repair -> answer.

The model writes the plan, the SQL, and the decision. This module only
wires the graph, executes read-only SQL, and feeds the error back once.
No phrase rule. Swap: drop the ``evals`` extra when the bake-off is done.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, TypedDict

from evals.heldout.arms import parse_reply, reject_route_fields, sql_from_reply
from evals.heldout.cost import split_cost

Complete = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]
Execute = Callable[[str], tuple[list[tuple[Any, ...]] | None, str | None]]


class GraphState(TypedDict, total=False):
    question: str
    schema: str
    ontology: str
    plan: str
    sql: str
    decision: str
    error: str
    rows: list[Any] | None
    repair_used: bool
    parts: list[tuple[str, float | None]]


def _text(payload: Mapping[str, Any]) -> str:
    raw = payload.get("text")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    produced = payload.get("sql")
    if isinstance(produced, str) and produced.strip():
        return produced.strip()
    return sql_from_reply(payload)


def _decision(payload: Mapping[str, Any], default: str) -> str:
    kind = payload.get("decision")
    if isinstance(kind, str) and kind.strip():
        return kind.strip().lower()
    return default


def _parts(payload: Mapping[str, Any]) -> list[tuple[str, float | None]]:
    return split_cost(dict(payload) if isinstance(payload, Mapping) else {})


def _messages(system: str, user: str) -> list[dict[str, str]]:
    body = {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
    }
    reject_route_fields(body)
    return body["messages"]


def build_graph(complete: Complete, execute: Execute) -> Any:
    """Compile the five-node graph. ``complete`` is the OpenVault (or stub) call."""
    from langgraph.graph import END, START, StateGraph

    def plan_node(state: GraphState) -> GraphState:
        user = (
            "<schema>\n"
            + str(state.get("schema") or "")
            + "\n</schema>\n<ontology>\n"
            + str(state.get("ontology") or "")
            + "\n</ontology>\n<question>\n"
            + str(state.get("question") or "")
            + "\n</question>"
        )
        payload = complete(
            "plan",
            {
                "messages": _messages(
                    "Read the schema and the question. Write a short plan for "
                    "one read-only SQLite SELECT. Do not write SQL yet.",
                    user,
                )
            },
        )
        parts = list(state.get("parts") or [])
        parts.extend(_parts(payload))
        return {"plan": _text(payload), "parts": parts}

    def sql_node(state: GraphState) -> GraphState:
        user = (
            "<schema>\n"
            + str(state.get("schema") or "")
            + "\n</schema>\n<ontology>\n"
            + str(state.get("ontology") or "")
            + "\n</ontology>\n<plan>\n"
            + str(state.get("plan") or "")
            + "\n</plan>\n<question>\n"
            + str(state.get("question") or "")
            + "\n</question>"
        )
        payload = complete(
            "sql",
            {
                "messages": _messages(
                    "Write one SQLite SELECT that follows the plan and uses only "
                    "tables in <schema>. Reply with JSON keys decision and sql. "
                    "decision is answer, refusal, or ask_back. sql is empty on "
                    "refusal or ask_back.",
                    user,
                )
            },
        )
        parts = list(state.get("parts") or [])
        parts.extend(_parts(payload))
        parsed = parse_reply(payload)
        sql = parsed["sql"] or _text(payload)
        return {
            "sql": sql,
            "decision": parsed["decision"] or _decision(payload, "answer" if sql else "missed"),
            "parts": parts,
        }

    def execute_node(state: GraphState) -> GraphState:
        decision = str(state.get("decision") or "")
        sql = str(state.get("sql") or "").strip()
        if decision in {"refusal", "ask_back"} or not sql:
            return {"rows": None, "error": ""}
        rows, err = execute(sql)
        return {"rows": rows, "error": err or ""}

    def repair_node(state: GraphState) -> GraphState:
        user = (
            "<schema>\n"
            + str(state.get("schema") or "")
            + "\n</schema>\n<sql>\n"
            + str(state.get("sql") or "")
            + "\n</sql>\n<error>\n"
            + str(state.get("error") or "")
            + "\n</error>\n<question>\n"
            + str(state.get("question") or "")
            + "\n</question>"
        )
        payload = complete(
            "repair",
            {
                "messages": _messages(
                    "The SELECT failed. Write a replacement read-only SELECT "
                    "that uses only tables in <schema>, or set decision to "
                    "ask_back. Reply with JSON keys decision and sql.",
                    user,
                )
            },
        )
        parts = list(state.get("parts") or [])
        parts.extend(_parts(payload))
        parsed = parse_reply(payload)
        sql = parsed["sql"] or _text(payload)
        return {
            "sql": sql,
            "decision": parsed["decision"]
            or _decision(payload, "answer" if sql else "ask_back"),
            "repair_used": True,
            "error": "",
            "parts": parts,
        }

    def answer_node(state: GraphState) -> GraphState:
        if state.get("error"):
            return {"decision": str(state.get("decision") or "missed") or "missed"}
        if str(state.get("decision") or "") in {"refusal", "ask_back"}:
            return {}
        user = (
            "<question>\n"
            + str(state.get("question") or "")
            + "\n</question>\n<sql>\n"
            + str(state.get("sql") or "")
            + "\n</sql>\n<rows>\n"
            + str(list(state.get("rows") or [])[:8])
            + "\n</rows>"
        )
        payload = complete(
            "answer",
            {
                "messages": _messages(
                    "The harness already executed the SQL. Set decision to "
                    "answer when the rows address the question, ask_back when "
                    "they do not. Reply with JSON key decision. Do not invent "
                    "figures that are not in <rows>.",
                    user,
                )
            },
        )
        parts = list(state.get("parts") or [])
        parts.extend(_parts(payload))
        return {"decision": _decision(payload, "answer"), "parts": parts}

    def after_execute(state: GraphState) -> str:
        if state.get("error") and not state.get("repair_used"):
            return "repair"
        return "answer"

    graph: StateGraph = StateGraph(GraphState)
    graph.add_node("plan", plan_node)
    graph.add_node("sql", sql_node)
    graph.add_node("execute", execute_node)
    graph.add_node("repair", repair_node)
    graph.add_node("answer", answer_node)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "sql")
    graph.add_edge("sql", "execute")
    graph.add_conditional_edges(
        "execute", after_execute, {"repair": "repair", "answer": "answer"}
    )
    graph.add_edge("repair", "execute")
    graph.add_edge("answer", END)
    return graph.compile()


def run_langgraph(
    item: Mapping[str, Any],
    schema: str,
    complete: Complete,
    execute: Execute,
) -> GraphState:
    app = build_graph(complete, execute)
    start: GraphState = {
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
    result = app.invoke(start)
    if not isinstance(result, dict):
        return start
    return result
