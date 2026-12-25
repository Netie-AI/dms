"""ONTO-CONFIRM-UX-01, tag writer (amendment 2026-12-03g of F-TBD-124, dms#911).

F-TBD-124 lists a column's stored values to the asker only when the ask Space's
ontology tags that column ``non_personal`` with a source and a field. Nothing wrote
that tag, so the clearance was inert. The confirm screen's writer is
``POST /v1/ontology/data/tags/non-personal`` (``DMS_ONTO_REVIEW_UI``).

The writer runs ``column_classed_personal`` on the column's sample (the 40 values the
listing reads) first. One email, phone or NRIC refuses the tag: 409, the column and
the kind named, no value in the refusal, nothing stored. A clean place column tags,
and V1 then lists its stored places through ``POST /v1/chat/ask`` (rules 10 and 10a:
``_ask`` asserts ``assert_envelope_valid`` on the envelope).

Free fakes only. The gate is the route's ``compliance_gate``, recorded and allowed.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import shutil
from pathlib import Path
from typing import Any

import duckdb
import pytest
from cortex_client.gate import ComplianceDecision
from fastapi.testclient import TestClient
from test_impossible_filter_zero_01 import _ask
from test_value_list_clear_01 import PLACE_Q, PLACE_SQL, PLACES, _lake

ROOT = Path(__file__).resolve().parents[1]
TAG = "/v1/ontology/data/tags/non-personal"
OPS = "dddddddd-dddd-dddd-dddd-dddddddddddd"
EMAIL = "ops@harborline.my"


PREVIEW = TAG + "/preview"
NO_DIGEST = "0" * 64


def _confirm(client: TestClient, column: str = "location_name") -> Any:
    """What the confirm screen does: preview, then POST the digest it was shown.

    A refused preview POSTs a digest of nothing: the check refuses before any digest is
    compared, so the POST's refusal is asserted the same way.
    """
    where = {"space_id": OPS, "table": "locations", "column": column}
    seen = client.get(PREVIEW, params=where)
    digest = seen.json()["digest"] if seen.status_code == 200 else NO_DIGEST
    return client.post(TAG, json={**where, "digest": digest})


class _Gate:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def allow(
        self, *, action: str, metadata: dict[str, Any] | None = None, **_: Any
    ) -> ComplianceDecision:
        self.calls.append((action, dict(metadata or {})))
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)


@pytest.fixture(autouse=True)
def _rig(monkeypatch: pytest.MonkeyPatch) -> Any:
    from dms_api.routes import ontology as onto_routes
    from dms_core.control_plane.onto_data import reset_ontology_data_store
    from dms_executor.clarify import _PENDING

    for name in (
        "DMS_ASKBACK_CARDS",
        "DMS_ASKBACK_CHOICES",
        "DMS_REPLY_HYGIENE",
        "DMS_PICK_MEMORY",
        "DMS_ONTO_PG",
        "DMS_ONTO_SPACE_SCOPE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DMS_ONTO_REVIEW_UI", "1")
    # The ask reads approved store items over the derived ontology (ONTO-STORE-01).
    monkeypatch.setenv("DMS_ONTO_FROM_DATA", "1")
    monkeypatch.setenv("DMS_ONTO_ONE_VIEW", "1")

    def _no_readings(body: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        return {"choices": [{"message": {"content": json.dumps({"readings": []})}}]}

    monkeypatch.setattr("dms_executor.qualifier_ai.default_transport", _no_readings)
    gate = _Gate()
    monkeypatch.setattr(onto_routes, "compliance_gate", gate.allow)
    reset_ontology_data_store()
    _PENDING.clear()
    yield gate
    _PENDING.clear()
    reset_ontology_data_store()


def _one_email(client: TestClient, db: Path) -> None:
    """The 20 places, with one replaced by an email address."""
    _lake(client, db)
    con = duckdb.connect(str(db))
    try:
        con.execute(
            "UPDATE locations SET location_name = ? WHERE location_name = ?", [EMAIL, PLACES[0]]
        )
    finally:
        con.close()


def _tagged_ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lake: Any,
    *,
    tag: bool = True,
) -> tuple[Any, dict[str, Any]]:
    """Build the lake, POST the tag (when ``tag``), then ask PLACE_Q. (tag response, env)."""
    seen: list[Any] = []

    def _before(client: TestClient, db: Path) -> None:
        lake(client, db)
        if tag:
            seen.append(_confirm(client))

    env = _ask(monkeypatch, tmp_path, asked=PLACE_Q, planted=[PLACE_SQL], before=_before).env
    return (seen[0] if seen else None), env


def _tags() -> list[dict[str, Any]]:
    from dms_core.control_plane.onto_data import ontology_data_store

    return [r for r in ontology_data_store().approved_items() if r["kind"] == "non_personal"]


def test_one_email_in_the_sample_refuses_the_tag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _rig: _Gate
) -> None:
    response, env = _tagged_ask(monkeypatch, tmp_path, _one_email)
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "tag_refused_personal", detail
    assert detail["column"] == "locations.location_name"
    assert detail["kind"] == "email", detail
    assert "locations.location_name" in detail["message"], detail
    assert "an email address" in detail["message"], detail
    # No sampled value in the refusal: not the email, not one place name.
    blob = response.text
    assert EMAIL not in blob and "harborline" not in blob, blob
    for place in PLACES[1:]:
        assert place not in blob, (place, blob)
    # Nothing stored, so the ontology carries no non_personal entry for it.
    assert _tags() == []
    from dms_executor.ontology import Ontology
    from dms_executor.schema_context import _ontology_tags

    assert _ontology_tags(Ontology.from_store()) == set()
    # The gate ran before the refusal, naming the column.
    assert ("ontology.tag_non_personal") in [a for a, _m in _rig.calls]
    # And the ask still withholds the column: no stored value in the envelope.
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    assert env["rows"] == [] and env["values"] == []
    text = json.dumps(env)
    assert EMAIL not in text
    for place in PLACES[1:]:
        assert place not in text, (place, env.get("text"))


def test_a_clean_place_column_tags_and_v1_lists_it_through_the_ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, _rig: _Gate
) -> None:
    response, env = _tagged_ask(monkeypatch, tmp_path, _lake)
    assert response.status_code == 200, response.text
    item = response.json()
    assert item["kind"] == "non_personal" and item["status"] == "approved", item
    assert item["payload"]["table"] == "locations"
    assert item["payload"]["column"] == "location_name"
    assert item["payload"]["source"] and item["payload"]["field"], item
    assert len(_tags()) == 1
    assert [a for a, _m in _rig.calls] == [
        "ontology.tag_non_personal.preview",
        "ontology.tag_non_personal",
    ]
    assert all(m["column"] == "locations.location_name" for _a, m in _rig.calls)
    # V1 (F-TBD-124b): the refusal now lists every stored place; no figure is served.
    assert env["abstained"] is True and env["badge"] == "ABSTAIN", env.get("text")
    assert env["rows"] == [] and env["values"] == [] and env.get("sql_used") is None
    text = str(env["text"])
    assert "value_not_found" in text and "locations.location_name" in text, text
    assert "not shown here" not in text and "more not shown" not in text, text
    for place in PLACES:
        assert place in text, (place, text)


CONTRACT_SQL = (
    "SELECT COUNT(*) AS n FROM locations WHERE location_name = 'Penang Distribution Warehouse'"
)


@pytest.mark.parametrize("email_in", ["engine", "seed"], ids=["S1-engine", "S2-seed"])
def test_an_email_in_either_of_two_files_refuses_the_tag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, email_in: str
) -> None:
    """Grok on c169278c, PRD amendment i (S1, S2): two files. The ask's seed
    (DMS_WAREHOUSE_DB) and the file Cortex runs on (CORTEX_WAREHOUSE_DB), which the
    contract and VQ doors list from. One email in either one refuses the tag, though the
    other file alone passes. Nothing is stored, and the contract-door ask lists nothing."""
    seen: list[Any] = []

    def _before(client: TestClient, db: Path) -> None:
        _lake(client, db)
        seed = tmp_path / "seed.duckdb"
        shutil.copyfile(db, seed)
        monkeypatch.setenv("DMS_WAREHOUSE_DB", str(seed))  # the ask's lake
        monkeypatch.delenv("DMS_ASK_ENGINE_LAKE", raising=False)
        # CORTEX_WAREHOUSE_DB stays db: the engine file.
        dirty, clean = (db, seed) if email_in == "engine" else (seed, db)
        _one_email(client, dirty)
        from dms_executor.tag_check import check_non_personal_tag

        exe = client.app.state.ask_service  # type: ignore[attr-defined]
        assert Path(exe._ask_lake()).resolve() == seed.resolve()
        assert Path(exe._engine_lake()).resolve() == Path(db).resolve()
        # The regression: the clean file alone passes.
        assert check_non_personal_tag(clean, "locations", "location_name").ok
        seen.append(_confirm(client))

    asked = _ask(
        monkeypatch,
        tmp_path,
        asked=PLACE_Q,
        planted=[CONTRACT_SQL],
        door="contract",
        before=_before,
    )
    response = seen[0]
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "tag_refused_personal" and detail["kind"] == "email", detail
    assert EMAIL not in response.text and "harborline" not in response.text
    assert _tags() == []
    text = json.dumps(asked.env)
    assert EMAIL not in text
    for place in PLACES[1:]:
        assert place not in text, (place, asked.env.get("text"))


def test_s3_one_file_named_twice_is_read_once_and_the_tag_is_stored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """PRD amendment i (S3): the ask's lake and the engine file are the same file. It is
    sampled once, and a clean column is tagged."""
    from dms_executor import tag_check

    reads: list[Path] = []
    real = tag_check.check_non_personal_tag

    def _counted(lake: Path | None, table: str, column: str) -> Any:
        reads.append(Path(str(lake)))
        return real(lake, table, column)

    monkeypatch.setattr(tag_check, "check_non_personal_tag", _counted)
    response, _env = _tagged_ask(monkeypatch, tmp_path, _lake)
    assert response.status_code == 200, response.text
    # Once per request (the preview, then the POST), never twice in one.
    assert len(reads) == 2 and len(set(reads)) == 1, reads
    assert len(_tags()) == 1


def test_an_engine_file_dms_cannot_name_is_unchecked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No own file and no CORTEX_WAREHOUSE_DB: the engine file is unnamed, so refused."""
    from dms_api.app import create_app
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    seed = ensure_demo_warehouse(tmp_path / "seed.duckdb")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(seed))
    monkeypatch.delenv("CORTEX_WAREHOUSE_DB", raising=False)
    monkeypatch.delenv("DMS_ASK_ENGINE_LAKE", raising=False)
    app = create_app()
    app.state.ask_service = Executor(cortex=None)  # type: ignore[arg-type]
    r = _confirm(TestClient(app), column="name")
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "tag_unchecked"
    assert _tags() == []


def test_without_the_tag_the_same_ask_lists_no_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The control: the stored tag, not the flags, is what opens the listing."""
    response, env = _tagged_ask(monkeypatch, tmp_path, _lake, tag=False)
    assert response is None
    assert env["abstained"] is True and env["badge"] == "ABSTAIN"
    text = str(env["text"])
    assert "locations.location_name" in text, text
    assert not any(place in text for place in PLACES), text


def _client() -> TestClient:
    from dms_api.app import create_app

    return TestClient(create_app())


def test_flag_off_is_404_and_stores_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ONTO_REVIEW_UI", raising=False)
    r = _client().post(
        TAG, json={"space_id": OPS, "table": "locations", "column": "x", "digest": NO_DIGEST}
    )
    assert r.status_code == 404 and r.json()["detail"] == "onto_review_off"
    assert _tags() == []


def test_a_denied_steward_is_403_before_the_gate(_rig: _Gate) -> None:
    from dms_api.settings import get_settings
    from dms_core.control_plane.onto_data import ontology_data_store

    ontology_data_store().deny_steward(get_settings().dms_actor_user_id)
    r = _client().post(
        TAG, json={"space_id": OPS, "table": "locations", "column": "x", "digest": NO_DIGEST}
    )
    assert r.status_code == 403 and r.json()["detail"] == "steward_grant_required"
    assert _rig.calls == [] and _tags() == []


def test_an_unreadable_column_is_refused_not_tagged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_api.app import create_app
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    app = create_app()
    app.state.ask_service = Executor(cortex=None, warehouse_path=db)  # type: ignore[arg-type]
    r = _confirm(TestClient(app), column="no_such_column")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "tag_unchecked" and detail["kind"] is None, detail
    assert "could not be read" in detail["message"]
    assert _tags() == []


def test_a_proposal_cannot_carry_a_tag() -> None:
    """Only the checked route writes the kind; compile, import and drafts cannot."""
    from dms_core.control_plane.onto_data import ontology_data_store

    out = ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "import_items": [
                {
                    "kind": "non_personal",
                    "payload": {
                        "table": "locations",
                        "column": "location_name",
                        "source": "draft",
                        "field": "location_name",
                    },
                }
            ],
        },
        created_by="model",
    )
    assert out["items"] == []
    assert _tags() == []


def test_an_approved_tag_reaches_the_ontology_and_is_not_a_served_item() -> None:
    from dms_core.control_plane.onto_data import ontology_data_store, tag_payload
    from dms_executor.ontology import Ontology
    from dms_executor.schema_context import _ontology_tags

    store = ontology_data_store()
    row = store.store_tag(
        tag_payload("locations", "location_name", source="steward", field="location_name"),
        actor="steward-1",
        space_id=OPS,
    )
    onto = Ontology.from_store(store.approved_items())
    assert onto.non_personal == [  # type: ignore[attr-defined]
        {
            "table": "locations",
            "column": "location_name",
            "source": "steward",
            "field": "location_name",
        }
    ]
    assert _ontology_tags(onto) == {("locations", "location_name")}
    assert row.id not in onto.__dict__["_served_ids"]
    # A revoked tag is gone from the next ask's ontology.
    store.revoke(row.id, actor="steward-1")
    assert _ontology_tags(Ontology.from_store(store.approved_items())) == set()


def test_migration_0016_adds_the_kind_and_its_downgrade_removes_it() -> None:
    path = ROOT / "alembic" / "versions" / "0016_onto_tag.py"
    spec = importlib.util.spec_from_file_location("rev_0016", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0016_onto_tag" and mod.down_revision == "0015_cubes"

    class _Rec:
        def __init__(self) -> None:
            self.sql: list[str] = []

        def execute(self, sql: str) -> None:
            self.sql.append(sql)

    rec = _Rec()
    mod.op = rec
    mod.upgrade()
    up = "\n".join(rec.sql)
    assert "CHECK (kind IN ('object', 'link', 'measure', 'grain', 'pii', 'non_personal'))" in up
    rec.sql.clear()
    mod.downgrade()
    down = "\n".join(rec.sql)
    assert "DELETE FROM dms.ontology_items WHERE kind = 'non_personal'" in down
    assert "CHECK (kind IN ('object', 'link', 'measure', 'grain', 'pii'))" in down
    assert down.index("NO FORCE ROW LEVEL SECURITY") < down.index("DELETE FROM")


# -- 124c TAG-PREVIEW (PRD amendment i, P1-P4; P5 is apps/ui/e2e/tag-preview.spec.ts) ----


def _own_app(tmp_path: Path, lake: Any) -> tuple[TestClient, Path]:
    """An app whose Executor owns one lake (ask lake and engine file are one file)."""
    from dms_api.app import create_app
    from dms_executor import Executor
    from dms_executor.demo_warehouse import ensure_demo_warehouse

    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    lake(None, db)
    app = create_app()
    app.state.ask_service = Executor(cortex=None, warehouse_path=db)  # type: ignore[arg-type]
    return TestClient(app), db


WHERE = {"space_id": OPS, "table": "locations", "column": "location_name"}


def test_p1_the_preview_shows_the_set_v1_then_lists_through_the_ask(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    previews: list[Any] = []

    def _before(client: TestClient, db: Path) -> None:
        _lake(client, db)
        seen = client.get(PREVIEW, params=WHERE)
        previews.append(seen)
        assert client.post(TAG, json={**WHERE, "digest": seen.json()["digest"]}).status_code == 200

    env = _ask(monkeypatch, tmp_path, asked=PLACE_Q, planted=[PLACE_SQL], before=_before).env
    body = previews[0].json()
    assert previews[0].status_code == 200, previews[0].text
    assert body["column"] == "locations.location_name"
    assert set(body["values"]) == set(PLACES) and len(body["values"]) == len(PLACES)
    assert len(body["digest"]) == 64
    text = str(env["text"])
    assert env["abstained"] is True and env["rows"] == [] and env["values"] == []
    for value in body["values"]:
        assert value in text, (value, text)


def test_p2_the_preview_of_an_email_column_is_refused_with_the_kind_only(
    tmp_path: Path, _rig: _Gate
) -> None:
    client, _db = _own_app(tmp_path, _one_email)
    r = client.get(PREVIEW, params=WHERE)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "tag_refused_personal" and detail["kind"] == "email", detail
    assert set(detail) == {"code", "column", "kind", "message"}, detail
    assert "digest" not in r.json() and "values" not in r.json()
    assert EMAIL not in r.text and "harborline" not in r.text
    for place in PLACES[1:]:
        assert place not in r.text, place
    assert _tags() == []


def test_p3_a_sample_that_changed_after_the_preview_is_not_tagged(tmp_path: Path) -> None:
    client, db = _own_app(tmp_path, _lake)
    seen = client.get(PREVIEW, params=WHERE)
    assert seen.status_code == 200, seen.text
    con = duckdb.connect(str(db))
    try:
        con.execute(
            "UPDATE locations SET location_name = 'Lim Wei Ming' WHERE location_name = ?",
            [PLACES[5]],
        )
    finally:
        con.close()
    r = client.post(TAG, json={**WHERE, "digest": seen.json()["digest"]})
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "tag_sample_changed", detail
    assert "Lim Wei Ming" not in r.text and PLACES[0] not in r.text
    assert _tags() == []


def test_p4_a_post_without_a_digest_is_422_and_stores_nothing(tmp_path: Path) -> None:
    client, _db = _own_app(tmp_path, _lake)
    r = client.post(TAG, json=WHERE)
    assert r.status_code == 422, r.text
    r = client.post(TAG, json={**WHERE, "digest": "not-a-digest"})
    assert r.status_code == 422, r.text
    assert _tags() == []


def test_preview_values_are_not_logged_or_put_on_gate_metadata(
    tmp_path: Path, _rig: _Gate, caplog: pytest.LogCaptureFixture
) -> None:
    client, _db = _own_app(tmp_path, _lake)
    with caplog.at_level(logging.DEBUG):
        seen = client.get(PREVIEW, params=WHERE)
        r = client.post(TAG, json={**WHERE, "digest": seen.json()["digest"]})
    assert seen.status_code == 200 and r.status_code == 200, r.text
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    gate = json.dumps([m for _a, m in _rig.calls])
    stored = json.dumps(_tags())
    for place in PLACES:
        assert place not in logged, place
        assert place not in gate, place
        assert place not in stored, place
