"""PLAIN-GRANT-02 (dms#926) through the route: a bare grant covers the default schema only.

The plain path is the default ask path since dms#991. Its schema map
(``plain_path._is_granted``) accepted a table whose bare name was granted, in any
schema, and ``describe_table`` resolved a qualified name by its bare name. So with
Warehouse Ops granting ``shipments``, a table ``archive.shipments`` in the same file
was listed as granted: its columns and sample values went to the provider in the
schema prefix, and ``describe_table`` returned its columns.

The case posts ``POST /v1/chat/ask`` in Warehouse Ops with ``DMS_PLAIN_PATH`` unset
(the default). The scripted model asks ``describe_table`` for ``archive.shipments``
and then gives up. Asserted on the envelope (CLAUDE.md rules 10 and 10a,
``assert_envelope_valid`` runs in the rig): abstained, ``ABSTAIN``, no rows, no
values, no figure, one plain sentence with no internal code; and on every message
sent to the model: no column or value of ``archive.shipments``. The granted
``main.shipments`` is still in the schema with its samples. No live model;
synthetic demo warehouse only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import _ask
from test_plain_door_guards_01 import _answer, _tool_name, _use

#: A column and values only ``archive.shipments`` holds.
_ARCHIVE_MARKS = ("archived_reason", "ARC-777", "98765", "lost at sea")
_CODE_TOKEN = re.compile(r"\b[a-z][a-z0-9]*_[a-z0-9_]+\b")
_INTERNAL = ("ungranted", "not_granted", "sql_relation", "gap:", "DMS_", "dms#", "SQL")


def _archive(_client: TestClient, db: Path) -> None:
    """``archive.shipments``: same bare name as the granted table, another schema."""
    con = duckdb.connect(str(db))
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS archive")
        con.execute(
            "CREATE TABLE archive.shipments "
            "(shipment_id VARCHAR, quantity_kg DOUBLE, archived_reason VARCHAR)"
        )
        con.execute("INSERT INTO archive.shipments VALUES ('ARC-777', 98765.5, 'lost at sea')")
    finally:
        con.close()


class _Prober:
    """Asks ``describe_table`` for the other schema's table, then gives up."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.results: dict[str, Any] = {}

    def __call__(
        self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]], timeout: float
    ) -> dict[str, Any]:
        _ = timeout
        self.sent.append(json.dumps(messages, default=str))
        for message in messages:
            if message.get("role") == "tool":
                self.results[str(message.get("tool_call_id"))] = json.loads(message["content"])
        names = [_tool_name(tool) for tool in tools]
        if "describe_table" in names and not self.results and len(self.sent) == 1:
            return _use("describe_table", {"table": "archive.shipments"}, "d1")
        return _answer("I could not answer that from the data.")


@pytest.mark.parametrize("reasons", ["0", None], ids=["reasons_off", "reasons_on"])
def test_other_schema_table_with_a_granted_bare_name_never_reaches_model_or_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reasons: str | None
) -> None:
    from dms_executor import plain_path

    monkeypatch.delenv(plain_path.FLAG, raising=False)  # the default path (dms#991)
    if reasons is None:
        monkeypatch.delenv("DMS_PLAIN_REASONS", raising=False)
    else:
        monkeypatch.setenv("DMS_PLAIN_REASONS", reasons)
    plain_path.reset_cache()
    model = _Prober()
    monkeypatch.setattr(plain_path, "ov_chat", model)
    try:
        asked = _ask(
            monkeypatch,
            tmp_path,
            asked="Why were archived shipments archived, and how heavy were they?",
            planted=["SELECT 1"],
            before=_archive,
        )
    finally:
        plain_path.reset_cache()
    env = asked.env
    assert asked.executed == [], asked.executed
    assert env["abstained"] is True, (env.get("badge"), env.get("text"), env.get("rows"))
    assert env["badge"] == "ABSTAIN", env["badge"]
    assert env["rows"] == [] and env["values"] == [], (env["rows"], env["values"])
    assert env.get("sql_used") is None, env.get("sql_used")
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert text.strip().endswith("."), text
    assert not re.search(r"\d", text), text
    assert not _CODE_TOKEN.search(text), text
    for word in _INTERNAL:
        assert word not in text, (word, text)
    # The model was sent the schema; the granted table is there with its samples.
    assert model.sent, "the plain path never called the model"
    first = model.sent[0]
    # Samples are `select distinct ... limit 3` with no order, so any shipment id may come back.
    assert re.search(r"SH-\d{3}", first), "main.shipments samples are missing from the schema"
    # The other schema's table is not described: the tool result is an error.
    described = model.results.get("d1")
    assert isinstance(described, dict) and "error" in described, described
    assert "columns" not in described, described
    served = json.dumps(env, default=str)
    for mark in _ARCHIVE_MARKS:
        assert all(mark not in sent for sent in model.sent), mark
        assert mark not in served, mark
