"""FDE-ADVISOR-01 (dms#651): next steps rest on measured facts, nothing is applied."""

from __future__ import annotations

import json
from typing import Any

import pytest
from dms_executor.fde_advisor import (
    MAX_ACTIONS,
    advise,
    bind_advisor_transport,
    measure_facts,
    reset_advisor_transport,
)

APPROVED = [
    {"kind": "object", "payload": {"name": "bronze.orders"}},
    {"kind": "object", "payload": {"name": "bronze.customers"}},
    {
        "kind": "link",
        "payload": {"from_object": "bronze.orders", "to_object": "bronze.customers"},
    },
]
TABLES = ["bronze.orders", "bronze.customers", "bronze.stock", "bronze.branches"]


def _facts() -> list[dict[str, Any]]:
    return measure_facts(
        tables=TABLES,
        approved=APPROVED,
        proposed=3,
        abstain_reasons=[
            "unverified_join:bronze.stock x bronze.branches has no declared link",
            "unverified_join:bronze.orders x bronze.stock has no declared link",
            "ungrounded_measure:margin",
        ],
        asks=10,
    )


def test_facts_are_counted_from_the_state() -> None:
    by = {f["fact"]: f for f in _facts() if f["fact"] != "recent_abstain_reason"}
    assert by["granted_tables"]["value"] == 4
    assert by["tables_without_confirmed_key"]["tables"] == ["bronze.branches", "bronze.stock"]
    assert (
        by["tables_reached_by_a_confirmed_link"]["value"],
        by["tables_reached_by_a_confirmed_link"]["of"],
    ) == (2, 4)
    assert by["confirmed_measures"]["value"] == 0
    assert by["proposals_awaiting_steward"]["value"] == 3
    reasons = {f["code"]: f["value"] for f in _facts() if f["fact"] == "recent_abstain_reason"}
    assert reasons == {"unverified_join": 2, "ungrounded_measure": 1}
    # Codes only: no table names or question text ride in a reason fact.
    assert "bronze.stock x" not in json.dumps(_facts())


def test_flag_off_calls_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_FDE_ADVISOR", raising=False)

    def boom(_body: dict[str, Any]) -> Any:
        raise AssertionError("no model call when off")

    token = bind_advisor_transport(boom)
    try:
        assert advise(_facts()) == {"status": "off", "actions": [], "facts": []}
    finally:
        reset_advisor_transport(token)


def test_advice_without_measured_evidence_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_FDE_ADVISOR", "1")
    sent: list[dict[str, Any]] = []
    reply = {
        "actions": [
            {"kind": "confirm_proposals", "title": "Review the 3 drafts", "evidence": ["F5"]},
            {"kind": "propose_ontology", "title": "Key stock and branches", "evidence": ["F2"]},
            {"kind": "confirm_link", "title": "Invented", "evidence": ["F99"]},
            {"kind": "launch_rocket", "title": "Not a kind", "evidence": ["F1"]},
            {"kind": "add_definition", "title": "Define margin", "evidence": ["F8"]},
            {"kind": "ask_follow_up", "title": "Fourth", "evidence": ["F6"]},
        ]
    }

    def transport(body: dict[str, Any]) -> Any:
        sent.append(body)
        return {"choices": [{"message": {"content": "```json\n" + json.dumps(reply) + "\n```"}}]}

    token = bind_advisor_transport(transport)
    try:
        out = advise(_facts())
    finally:
        reset_advisor_transport(token)
    assert out["status"] == "ok"
    assert len(out["actions"]) == MAX_ACTIONS
    assert [a["title"] for a in out["actions"]] == [
        "Review the 3 drafts",
        "Key stock and branches",
        "Define margin",
    ]
    assert all(a["applied"] is False and a["evidence"] for a in out["actions"])
    reasons = {d["title"]: d["reason"] for d in out["dropped"]}
    assert reasons == {
        "Invented": "no_measured_evidence",
        "Not a kind": "kind_unknown",
        "Fourth": "over_limit",
    }
    assert sent[0]["role"] == "reason"
    assert "model" not in sent[0] and "provider" not in sent[0]


def test_a_failed_call_gives_a_named_reason_and_no_advice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_FDE_ADVISOR", "1")

    class Down(RuntimeError):
        code = "ov_unreachable"

    def transport(_body: dict[str, Any]) -> Any:
        raise Down()

    token = bind_advisor_transport(transport)
    try:
        out = advise(_facts())
    finally:
        reset_advisor_transport(token)
    assert out["status"] == "refused" and out["reason"] == "ov_unreachable"
    assert out["actions"] == []


def test_the_advice_asks_for_an_output_budget_and_is_not_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-TBD-89: a fake OpenVault that cuts a reply at ~4 chars a token.

    With no budget it holds 1024 (4096 characters), and this ranked reply
    with its reasons (~4.7k characters) is cut, does not parse, and the
    caller got ``refused``. Inside ``ADVISOR_MAX_TOKENS`` it fits.
    """
    from dms_core.ov_chat import current_output_budget
    from dms_executor.fde_advisor import ADVISOR_MAX_TOKENS

    monkeypatch.setenv("DMS_FDE_ADVISOR", "1")
    why = "r" * 1500
    reply = {
        "actions": [
            {"kind": k, "title": t, "evidence": [f], "why": why}
            for k, t, f in (
                ("confirm_proposals", "Review the drafts", "F5"),
                ("propose_ontology", "Key stock", "F2"),
                ("add_definition", "Define margin", "F8"),
            )
        ]
    }
    budgets: list[int | None] = []

    def capped(_body: dict[str, Any]) -> Any:
        budgets.append(current_output_budget())
        text = json.dumps(reply)
        assert len(text) > 4 * 1024  # the default would cut it
        return {"choices": [{"message": {"content": text[: 4 * (budgets[-1] or 1024)]}}]}

    token = bind_advisor_transport(capped)
    try:
        out = advise(_facts())
    finally:
        reset_advisor_transport(token)
    assert budgets == [ADVISOR_MAX_TOKENS]
    assert out["status"] == "ok", out
    titles = [a["title"] for a in out["actions"]]
    assert titles == ["Review the drafts", "Key stock", "Define margin"]
    assert current_output_budget() is None
