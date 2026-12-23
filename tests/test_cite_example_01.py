"""CITE-EXAMPLE-01 (dms#981): the envelope names the verified example that shaped an answer.

``DMS_CITE_EXAMPLE`` is off by default. On, a served answer lists each
approved example that was in the model's prompt as ``verified_examples``:
question and approver, never the stored SQL or answer. The example stays
context. The model still writes the SQL and the answer (DR-0012).

Every case posts ``POST /v1/chat/ask`` and asserts the customer envelope
(rule 10a), the rendered text and the rows. Off, the envelope is the same
bytes as when the flag has never existed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import test_connect_ask_03 as ca
from dms_executor.cite_example import ENVELOPE_KEY, cite_enabled, cited_examples
from dms_executor.manifest import ManifestMinter
from dms_executor.verified_queries import (
    PROVENANCE_STEWARD_ADJUSTED,
    _save_example,
)
from test_connect_ask_03 import _Rig
from test_onto_derive_01 import make_minter

STEWARD = "steward-lim"
EXAMPLE_Q = "Total order value overall"
# The stored SQL is deliberately not the one the model writes now.
EXAMPLE_SQL = f"SELECT SUM(CAST(amount AS INTEGER)) + 0 AS stored_total FROM {ca.ORDERS}"


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DMS_VQ_RAG", "DMS_CITE_EXAMPLE", "DMS_AI_FIRST", "DMS_CLOOP_B"):
        monkeypatch.delenv(name, raising=False)
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()


def _space_with_example(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    *,
    actor: str | None = STEWARD,
    provenance: str = PROVENANCE_STEWARD_ADJUSTED,
) -> _Rig:
    monkeypatch.setenv("DMS_VQ_RAG", "1")
    rig = ca._file_space(tmp_path, monkeypatch, minter)
    saved = _save_example(
        question=EXAMPLE_Q,
        sql=EXAMPLE_SQL,
        space_id=rig.space_id,
        warehouse=rig.lake,
        grantable=None,
        dialect="duckdb",
        provenance=provenance,
        actor=actor,
    )
    assert saved is not None, "the fixture example was not stored"
    return rig


def _answer(rig: _Rig) -> dict[str, Any]:
    env = rig.ask(ca.ONE_TABLE_Q, ca._gen(ca.ONE_TABLE_SQL))
    # Same served answer whatever the flag says: the model's SQL, real rows.
    assert env["badge"] == "L2_VALIDATED", (env["badge"], env.get("text"))
    assert env["abstained"] is False
    assert env["rows"] == [{"total": ca.ONE_TABLE_TRUTH}]
    assert f"total={ca.ONE_TABLE_TRUTH}" in str(env.get("text") or "")
    assert env["sql_used"] == ca.ONE_TABLE_SQL
    return env


def test_flag_defaults_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_CITE_EXAMPLE", raising=False)
    assert cite_enabled() is False


def test_on_lists_the_example_with_its_approver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _space_with_example(tmp_path, monkeypatch, minter)
    monkeypatch.setenv("DMS_CITE_EXAMPLE", "1")
    env = _answer(rig)
    assert env[ENVELOPE_KEY] == [{"question": EXAMPLE_Q, "approver": STEWARD}]
    # Context, not an answer: no stored SQL or stored answer on the wire.
    assert "stored_total" not in json.dumps(env)
    # The writer was shown the example, and still wrote its own SQL.
    assert "stored_total" in json.dumps(rig.cortex.insights)


def test_off_is_byte_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _space_with_example(tmp_path, monkeypatch, minter)
    off = _answer(rig)
    assert ENVELOPE_KEY not in off
    monkeypatch.setenv("DMS_CITE_EXAMPLE", "1")
    on = _answer(rig)
    assert ENVELOPE_KEY in on
    volatile = {"answer_id", "audit_id", "drillthrough_token", "timings", ENVELOPE_KEY}
    strip = lambda e: {k: v for k, v in e.items() if k not in volatile}  # noqa: E731
    assert json.dumps(strip(off), sort_keys=True, default=str) == json.dumps(
        strip(on), sort_keys=True, default=str
    )
    monkeypatch.delenv("DMS_CITE_EXAMPLE")
    again = _answer(rig)
    assert ENVELOPE_KEY not in again


def test_no_example_means_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    monkeypatch.setenv("DMS_VQ_RAG", "1")
    monkeypatch.setenv("DMS_CITE_EXAMPLE", "1")
    rig = ca._file_space(tmp_path, monkeypatch, minter)
    env = _answer(rig)
    assert ENVELOPE_KEY not in env


def test_an_example_with_no_approver_is_not_cited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _space_with_example(tmp_path, monkeypatch, minter, actor=None, provenance="yes:vote")
    monkeypatch.setenv("DMS_CITE_EXAMPLE", "1")
    env = _answer(rig)
    assert ENVELOPE_KEY not in env


def test_an_abstain_cites_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _space_with_example(tmp_path, monkeypatch, minter)
    monkeypatch.setenv("DMS_CITE_EXAMPLE", "1")
    env = rig.ask(ca.JOIN_Q, ca._gen(ca.JOIN_SQL))
    assert env["abstained"] is True
    assert ENVELOPE_KEY not in env


def test_cited_examples_skips_unapproved_and_repeats() -> None:
    rows = [
        {"question": "a", "actor": "pick-memory", "provenance": "pick_confirmed"},
        {"question": "b", "actor": " ", "provenance": "yes:vote"},
        {"question": "c", "actor": "s1", "provenance": "steward_adjusted"},
        {"question": "c", "actor": "s2", "provenance": "steward_adjusted"},
    ]
    assert cited_examples(rows) == [{"question": "c", "approver": "s1"}]
