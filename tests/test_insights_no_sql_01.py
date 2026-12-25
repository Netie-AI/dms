"""INSIGHTS-NO-SQL-01 (dms#647 AI-FLOOR-01): the ask-back names the real cause.

Seen live on :8010 and on the VM: the model answered, Cortex Insights gave back
no SQL, Cortex said why in ``generative.refuse_reason`` and ``served_reason``,
and DMS dropped both (``cortex_sent_none``). The Space-catalog handoff then
told the user ``no_declared_measure``, a cause that was not the cause.

Now each empty generate leg carries Cortex's own reason, and the handoff
ask-back leads with ``insights_no_sql`` and that reason. Asserted on
``POST /v1/chat/ask`` (rules 10/10a). No figure is stated (WRONG=0).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import test_connect_ask_03 as ca3
from cortex_client.compute import _leg, cortex_leg_reason
from cortex_client.models import AskResponse
from dms_executor.manifest import ManifestMinter
from dms_executor.space_catalog_manifest import generate_miss_reason
from test_onto_derive_01 import _oracle, make_minter

CORTEX_SAYS = "UNDECLARED_COLUMN bronze.orders.total_amount after 2 retries"
#: What Cortex /v1/insights returns when its climb refused the model's SQL.
CORTEX_REFUSED: dict[str, Any] = {
    "served_reason": f"model call failed (generate_sql call-7): {CORTEX_SAYS}",
    "generative": {"refuse_reason": CORTEX_SAYS, "climb": {"final": "refused"}},
}
PENDING = (
    "served_provider/served_model/served_local wait for Cortex #272 LOCAL-1; "
    "not inferred from requested model or OpenVault chat model name"
)


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


def _handoff(req: Any) -> AskResponse:
    return AskResponse(
        answer="the metric chooser is not armed, so it cannot be served directly",
        abstained=True,
        badge="reconfirm",
        route="reconfirm",
        space_catalog_handoff="generative",
        audit_id="aud-insights-no-sql",
    )


def _rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter) -> ca3._Rig:
    monkeypatch.setenv("DMS_SPACE_CATALOG", "1")
    rig = ca3._file_space(tmp_path, monkeypatch, minter)
    monkeypatch.setattr(rig.cortex, "ask", _handoff)
    return rig


def _no_figure(env: dict[str, Any], lake: Path) -> str:
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["rows"] == [] and env["values"] == []
    text = str(env.get("text") or "")
    truth = _oracle(lake, ca3.ONE_TABLE_SQL)[0]["total"]
    assert not re.search(rf"\b{truth}\b", text), text
    return text


def test_leg_keeps_cortex_reason() -> None:
    leg = _leg(CORTEX_REFUSED, "nothing")
    assert leg["cortex_reason"] == CORTEX_SAYS
    assert leg["cortex_climb"] == "refused"
    assert leg["served_reason"] == "cortex_sent_none"
    # A leg that returned SQL carries no refusal.
    assert "cortex_reason" not in _leg(CORTEX_REFUSED, "sql")
    # Cortex's placeholder is not a reason.
    assert cortex_leg_reason({"served_reason": PENDING}) is None
    assert cortex_leg_reason({"served_reason": PENDING, "generative": {}}) is None


def test_miss_reason_names_the_cause_not_the_measures() -> None:
    legs = {"generate_legs": {"count": 1, "legs": [_leg(CORTEX_REFUSED, "nothing")]}}
    why = generate_miss_reason(legs)
    assert why is not None
    assert why.startswith("insights_no_sql."), why
    assert CORTEX_SAYS in why and "no_declared_measure" not in why
    silent = generate_miss_reason({"generate_legs": {"count": 1, "legs": [_leg({}, "nothing")]}})
    assert silent is not None and "cortex_sent_none" in silent, silent
    assert generate_miss_reason(None) is None


def test_ask_back_names_insights_no_sql_on_the_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _rig(tmp_path, monkeypatch, minter)
    payload = {"generate_legs": {"count": 1, "legs": [_leg(CORTEX_REFUSED, "nothing")]}}
    env = rig.ask(ca3.ONE_TABLE_Q, payload)
    assert rig.cortex.insights, "the generate leg was not asked"
    assert rig.cortex.executed == []
    text = _no_figure(env, rig.lake)
    assert "no_declared_measure" not in text, text
    assert "insights_no_sql" in text, text
    assert CORTEX_SAYS in text, text
    assert ca3.ORDERS in text, text  # still names what the Space grants
    legs = (env.get("generate_legs") or {}).get("legs") or []
    assert legs and legs[0].get("cortex_reason") == CORTEX_SAYS, env.get("generate_legs")


def test_ask_back_with_no_generate_run_keeps_the_catalog_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    rig = _rig(tmp_path, monkeypatch, minter)
    monkeypatch.setattr("dms_executor.maybe_generative_ask", lambda *_a, **_k: None)
    env = rig.ask(ca3.ONE_TABLE_Q, {})
    text = _no_figure(env, rig.lake)
    assert "insights_no_sql" not in text, text
    assert text.startswith("no_declared_measure") or "no_declared_measure" in text, text
