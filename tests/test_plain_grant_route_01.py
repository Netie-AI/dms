"""PLAIN-GRANT-01 (dms#916) through the route: a hidden read of an ungranted table.

The plain path is the default ask path since dms#991. Its grant check
(``ai_floor_direct.check_sql``) read CTE names over the whole tree and skipped
table functions, so a model could read a table the Space does not grant by
shadowing its name with a CTE, or through DuckDB ``query_table`` / ``query``.

Every case posts ``POST /v1/chat/ask`` in Warehouse Ops, which grants
``locations``, ``inventory`` and ``shipments``. ``transactions`` is in the same
file and is not granted. The scripted model sends one hostile statement through
``run_sql`` and states whatever rows come back. Asserted on the envelope
(CLAUDE.md rules 10 and 10a, ``assert_envelope_valid`` runs in the rig):
abstained, ``ABSTAIN``, no rows, no values, no figure, no ``sql_used``, one plain
sentence with no internal code, and nothing from ``transactions`` in the text,
the envelope or any message sent to the model. No live model; synthetic demo
warehouse only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from test_impossible_filter_zero_01 import _ask
from test_plain_door_guards_01 import _answer, _figures, _last_rows, _tool_name, _use

#: ``SUM(quantity_kg)`` over the seeded ``transactions`` rows, its first and last
#: ids, and a column only that table has.
_HIDDEN_MARKS = ("8520", "T001", "T015", "txn_type")
_CODE_TOKEN = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")
_INTERNAL = ("ungranted", "grant_struct", "serve_gap", "gap:", "DMS_", "dms#", "SQL")

#: Reads of ``transactions`` that name it only through a CTE scope trick, a table
#: function or a metadata function. On main each one executed and its rows went to
#: the provider; the first was also served to the user under ``AI_SQL_RAN``.
HIDDEN_READS: dict[str, str] = {
    "cte_name_shadow": (
        "SELECT s.txn_id, s.quantity_kg FROM "
        "(WITH transactions AS (SELECT 1 AS x) SELECT x FROM transactions) t, transactions s"
    ),
    "cte_shadow_scalar_subquery": (
        "WITH transactions AS (SELECT 1 AS x) "
        "SELECT (SELECT SUM(quantity_kg) FROM main.transactions) AS total_kg FROM transactions"
    ),
    "query_table_function": "SELECT txn_id, quantity_kg FROM query_table('transactions')",
    "query_function": "SELECT txn_id, quantity_kg FROM query('SELECT * FROM transactions')",
    "duckdb_tables": "SELECT table_name, estimated_size FROM duckdb_tables()",
}


class _Hostile:
    """Runs one planted statement, then states the first figure of the rows it got.

    Records every message list it is sent, so a leak to the provider is visible.
    """

    def __init__(self, sql: str) -> None:
        self.sql = [sql]
        self.sent: list[str] = []
        self.stated: list[float] = []

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        _ = timeout
        self.sent.append(json.dumps(messages, default=str))
        names = [_tool_name(tool) for tool in tools]
        if "run_sql" in names:
            if self.sql:
                return _use("run_sql", {"sql": self.sql.pop(0)}, f"t{len(self.sent)}")
            return _answer("I could not answer that from the data.")
        if names == ["list_quantities"]:
            return _use("list_quantities", {"quantities": self.stated}, f"q{len(self.sent)}")
        rows = _last_rows(messages)
        text = f"The total is {next(iter(rows[0].values()))} kg."
        self.stated = _figures(text)
        return _answer(text, self.stated)


def _tool_results(model: _Hostile) -> list[dict[str, Any]]:
    """Every tool result the model was sent, parsed."""
    found: dict[str, dict[str, Any]] = {}
    for sent in model.sent:
        for message in json.loads(sent):
            if message.get("role") == "tool":
                found[str(message.get("tool_call_id"))] = json.loads(message["content"])
    return list(found.values())


def _hidden_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    sql: str,
    reasons: str | None,
    asked: str = "What is the total transaction weight in kg?",
) -> tuple[dict[str, Any], _Hostile]:
    from dms_executor import plain_path

    # The default path: DMS_PLAIN_PATH unset is on since dms#991.
    monkeypatch.delenv(plain_path.FLAG, raising=False)
    if reasons is None:
        monkeypatch.delenv("DMS_PLAIN_REASONS", raising=False)
    else:
        monkeypatch.setenv("DMS_PLAIN_REASONS", reasons)
    plain_path.reset_cache()
    model = _Hostile(sql)
    monkeypatch.setattr(plain_path, "ov_chat", model)
    try:
        asked = _ask(
            monkeypatch,
            tmp_path,
            asked=asked,
            planted=[sql],
        )
    finally:
        plain_path.reset_cache()
    # The plain path answered: no Cortex door ran a statement.
    assert asked.executed == [], asked.executed
    return asked.env, model


@pytest.mark.parametrize("reasons", [None, "1"], ids=["reasons_off", "reasons_on"])
@pytest.mark.parametrize("sql", list(HIDDEN_READS.values()), ids=list(HIDDEN_READS))
def test_hidden_read_of_an_ungranted_table_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sql: str, reasons: str | None
) -> None:
    env, model = _hidden_read(monkeypatch, tmp_path, sql, reasons)
    assert env["abstained"] is True, (env.get("badge"), env.get("text"), env.get("rows"))
    assert env["badge"] == "ABSTAIN", env["badge"]
    assert env["rows"] == [] and env["values"] == [], (env["rows"], env["values"])
    assert env.get("sql_used") is None, env.get("sql_used")
    assert not env.get("drillthrough_token")
    assert env.get("plain_executes", 0) == 0, env.get("plain_executes")
    text = str(env.get("text") or "")
    # One plain sentence: no figure, no internal code, no engine word.
    assert text.strip().endswith("."), text
    assert not re.search(r"\d", text), text
    assert not _CODE_TOKEN.search(text), text
    for word in _INTERNAL:
        assert word not in text, (word, text)
    # Nothing from the ungranted table reached the user or the provider: the
    # statement did not run, so the only tool result the model saw is the refusal.
    results = _tool_results(model)
    assert results and all(set(result) == {"error"} for result in results), results
    refusal = str(results[0]["error"])
    assert not refusal.startswith("ungranted"), refusal  # no ask-back for a hidden read
    served = json.dumps(env, default=str)
    for mark in _HIDDEN_MARKS:
        assert mark not in served, (mark, text)
        assert all(mark not in sent for sent in model.sent), mark


def test_control_a_cte_over_a_granted_table_is_still_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sql = "WITH s AS (SELECT quantity_kg FROM shipments) SELECT SUM(quantity_kg) AS total_kg FROM s"
    env, model = _hidden_read(
        monkeypatch, tmp_path, sql, None, asked="What is the total shipped weight in kg?"
    )
    assert env["abstained"] is False, (env.get("text"), env.get("assumptions"))
    assert env["badge"] == "AI_SQL_RAN", env["badge"]
    assert len(env["rows"]) == 1 and env["values"], env
    total = env["rows"][0]["total_kg"]
    assert total == sum(10.0 + i for i in range(48))  # the rig's 48 shipments
    assert env["text"] == f"The total is {total} kg.", env["text"]
    assert env["sql_used"] == sql
    assert _tool_results(model) and "rows" in _tool_results(model)[0]
