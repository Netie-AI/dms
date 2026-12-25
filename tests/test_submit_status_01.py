"""SUBMIT-STATUS-01: a refused submit says which refusal it was.

A2's FDE arm (c) at 18d15fc1: 9 answers passed every DMS check and then
abstained as a bare ``submit_failed``. Cortex's journal showed 9 HTTP 403s on
``POST /v1/contract/submit``. Cortex names the refusal in its body
(``{"detail": {"code", "message"}}``), and maps ``sql_gate_abstain`` and every
other unlisted status to 403. The generated client raises ``UnexpectedStatus``
with that body; ``classify_submit_error`` flattened it to ``submit_failed`` and
the ask path dropped the exception. The abstain now keeps its reason and adds
``submit_status: HTTP 403, sql_gate_abstain``. Asserted on ``POST /v1/chat/ask``
(rules 10/10a) on the ONTO-DERIVE-01 rig.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import test_onto_derive_01 as od
from cortex_client.generated.errors import UnexpectedStatus
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor.manifest import ManifestMinter, SubmitError, classify_submit_error
from dms_executor.space_ontology import set_ontology_store

GATE_BODY = json.dumps(
    {"detail": {"code": "sql_gate_abstain", "message": "Table bronze.x does not exist"}}
).encode()


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return od.make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    try:
        yield fresh
    finally:
        set_ontology_store(prev)


class _RefusingCortex(od._RecordingCortex):
    """Binds sessions, then refuses every SQL submit as cortexgrade did: 403, sql_gate_abstain."""

    def submit(self, req: Any) -> Any:
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind != "sql":
            return super().submit(req)
        self.refused.append(str((getattr(req, "body", None) or {}).get("sql") or ""))
        raise UnexpectedStatus(403, GATE_BODY)


def test_a_refused_submit_names_its_status_and_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = od._rig(tmp_path, monkeypatch, minter, cortex_cls=_RefusingCortex)
    r = rig.client.post(
        "/v1/studio/sources/sql",
        json={
            "kind": "postgresql",
            "host": "db.example.net",
            "database": "schools",
            "user": "reader",
            "password": "pw-never-echoed",
            "space_id": rig.space_id,
        },
    )
    assert r.status_code == 200, r.text
    env = rig.ask(od.VERIFIED_Q, {"query_sql": od.VERIFIED_SQL, "plan_source": "ontology_plan"})

    # The certified SQL reached Cortex and was refused there; nothing served.
    assert rig.cortex.refused == [od.VERIFIED_SQL]
    assert rig.cortex.executed == []
    assert env["abstained"] is True
    assert env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    assert not env.get("drillthrough_token")
    # The reason is unchanged; the refusal is named beside it.
    assumptions = env.get("assumptions") or []
    assert assumptions[0] == "GEN-01: submit_failed", assumptions
    assert "submit_status: HTTP 403, sql_gate_abstain" in assumptions, assumptions
    assert "pw-never-echoed" not in json.dumps(env)


def test_classify_keeps_cortexs_code_and_status() -> None:
    err = classify_submit_error(UnexpectedStatus(403, GATE_BODY))
    assert (err.code, err.status) == ("sql_gate_abstain", 403)
    assert "does not exist" in err.detail

    # A listed code in the body still drives its branch (manifest_expired re-mints).
    expired = json.dumps({"detail": {"code": "manifest_expired", "message": "expired"}}).encode()
    assert classify_submit_error(UnexpectedStatus(403, expired)).code == "manifest_expired"

    # A body that names no code keeps the old flat code, with the status.
    bare = classify_submit_error(UnexpectedStatus(502, b"<html>bad gateway</html>"))
    assert (bare.code, bare.status) == ("submit_failed", 502)

    # Non-HTTP errors are unchanged.
    plain = classify_submit_error(RuntimeError("path_not_allowed: /x"))
    assert (plain.code, plain.status) == ("path_not_allowed", None)
    assert classify_submit_error(SubmitError("pool_saturated")).code == "pool_saturated"
