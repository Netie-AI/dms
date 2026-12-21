"""HANDOFF-REASON-01 (dms#654, F-TBD-104 item 3): the catalog-handoff ask-back names its code.

A2's FDE arms at e0d9df22 (dms#638) still had ask-backs reading ``unspecified``
after JUDGE-REASON-01 (#742) named the judge's codes: 15 in one arm. They were
the Space-catalog handoff reconfirm. Its text leads with ``no_declared_measure.``
(or ``insights_no_sql.``, ``generated_sql_not_served.``, ``space_catalog.``), but
it never passed that code as the envelope's ``abstain_reason``, and "code. prose"
is not a code the envelope can read. Now every handoff reconfirm carries the code
its text names. Asserted on ``POST /v1/chat/ask`` (rules 10/10a). No figure is
stated (WRONG=0).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import test_connect_ask_03 as ca3
from cortex_client.compute import _leg
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from test_insights_no_sql_01 import CORTEX_REFUSED, _rig
from test_onto_derive_01 import _oracle, make_minter

REASON_COPY = Path(__file__).resolve().parents[1] / "apps" / "ui" / "src" / "lib" / "reasonCopy.ts"


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


def _ask_back(env: dict[str, Any], lake: Path, code: str) -> str:
    """No figure, no rows, and the envelope names ``code``, never ``unspecified``."""
    assert_envelope_valid(env)
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["rows"] == [] and env["values"] == []
    assert env.get("abstain_reason") == code, (env.get("abstain_reason"), env.get("text"))
    text = str(env.get("text") or "")
    assert text.startswith(f"{code}."), text
    truth = _oracle(lake, ca3.ONE_TABLE_SQL)[0]["total"]
    assert not re.search(rf"\b{truth}\b", text), text
    assert f"  {code}:" in REASON_COPY.read_text(encoding="utf-8"), code
    return text


def test_no_measure_handoff_names_no_declared_measure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _rig(tmp_path, monkeypatch, minter)
    monkeypatch.setattr("dms_executor.maybe_generative_ask", lambda *_a, **_k: None)
    env = rig.ask(ca3.ONE_TABLE_Q, {})
    text = _ask_back(env, rig.lake, "no_declared_measure")
    assert "This Space has no approved measure" in text, text
    assert ca3.ORDERS in text, text


def test_empty_generate_leg_names_insights_no_sql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _rig(tmp_path, monkeypatch, minter)
    payload = {"generate_legs": {"count": 1, "legs": [_leg(CORTEX_REFUSED, "nothing")]}}
    env = rig.ask(ca3.ONE_TABLE_Q, payload)
    assert rig.cortex.executed == []
    text = _ask_back(env, rig.lake, "insights_no_sql")
    assert "no_declared_measure" not in text, text


def test_unserved_model_sql_names_generated_sql_not_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _rig(tmp_path, monkeypatch, minter)
    monkeypatch.setattr(
        "dms_executor.space_catalog_manifest.generate_miss_reason",
        lambda _p: (
            "generated_sql_not_served. The model's SQL came back from Cortex "
            "Insights and was not served (validate: refused)."
        ),
    )
    monkeypatch.setattr("dms_executor.maybe_generative_ask", lambda *_a, **_k: None)
    env = rig.ask(ca3.ONE_TABLE_Q, {})
    text = _ask_back(env, rig.lake, "generated_sql_not_served")
    assert "was not served" in text, text


def test_approved_measures_handoff_names_space_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _rig(tmp_path, monkeypatch, minter)
    monkeypatch.setattr("dms_executor.maybe_generative_ask", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "dms_executor.space_catalog_manifest.session_space_catalog",
        lambda _onto, granted: {
            "granted_tables": [ca3.ORDERS],
            "measures": [{"name": "order_total"}],
        },
    )
    env = rig.ask(ca3.ONE_TABLE_Q, {})
    text = _ask_back(env, rig.lake, "space_catalog")
    assert "order_total" in text, text
    assert env.get("suggestions") == ["order_total"]
