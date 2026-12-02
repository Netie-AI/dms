"""NL61 customer ontology confirm. Flags default off. Only the digit 1.

CI runs this file inside ``pytest tests/``. No Postgres.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from dms_api.app import create_app
from dms_api.settings import get_settings
from dms_core.control_plane.onto_data import ontology_data_store, reset_ontology_data_store
from dms_core.ontology_confirm import confirmed_ontology_block, enabled
from dms_executor.ai_floor import _context
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
REV = ROOT / "alembic" / "versions" / "0016_compliance_region.py"
ACTOR = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"


class _Recorder:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql: str) -> None:
        self.statements.append(str(sql))


def _proposal() -> dict[str, Any]:
    return {
        "status": "proposed",
        "served": False,
        "terms": [
            {
                "name": "Zlurb",
                "table": "zlurbs",
                "key": ["id"],
                "description": "A buyer",
            }
        ],
        "measures": [
            {
                "name": "zlurb_count",
                "expression": "count(*)",
                "grain": "zlurbs",
                "description": "How many",
            }
        ],
    }


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ONTO_CUSTOMER_CONFIRM", raising=False)
    monkeypatch.delenv("DMS_ONTO_PG", raising=False)
    monkeypatch.delenv("DMS_ONTO_SPACE_SCOPE", raising=False)
    reset_ontology_data_store()
    yield
    reset_ontology_data_store()


def _allow(monkeypatch: pytest.MonkeyPatch) -> None:
    from cortex_client.gate import ComplianceDecision

    def allow(*, action: str, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr("dms_api.routes.ontology_confirm.compliance_gate", allow)


OTHER = "dddddddd-dddd-dddd-dddd-dddddddddddd"
FOREIGN_TENANT = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"


def _tenant() -> str:
    return get_settings().dms_tenant_id


def _seed(space_id: str = SPACE, tenant_id: str | None = None) -> str:
    body = ontology_data_store().store_proposal(
        _proposal(),
        created_by=ACTOR,
        space_id=space_id,
        tenant_id=_tenant() if tenant_id is None else tenant_id,
    )
    return str(body["items"][0]["id"])


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    assert enabled() is False
    for value in ("", "0", "true", "yes", "on", " 1", "1 "):
        monkeypatch.setenv("DMS_ONTO_CUSTOMER_CONFIRM", value)
        assert enabled() is False
    monkeypatch.setenv("DMS_ONTO_CUSTOMER_CONFIRM", "1")
    assert enabled() is True


def test_flag_off_routes_are_absent_and_prompt_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    item_id = _seed()
    row = ontology_data_store().confirm_item(item_id, actor=ACTOR)
    assert row is not None
    assert confirmed_ontology_block(SPACE) == ""
    get_settings.cache_clear()
    app = create_app()
    paths = app.openapi()["paths"]
    assert "/v1/ontology/customer" not in paths
    client = TestClient(app)
    assert client.get("/v1/ontology/customer", params={"space_id": SPACE}).status_code == 404
    assert client.post(f"/v1/ontology/customer/{item_id}/confirm").status_code == 404


def test_confirm_records_who_when_version_and_grounds_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_ONTO_CUSTOMER_CONFIRM", "1")
    _allow(monkeypatch)
    get_settings.cache_clear()
    item_id = _seed()
    client = TestClient(create_app())
    listed = client.get("/v1/ontology/customer", params={"space_id": SPACE})
    assert listed.status_code == 200, listed.text
    assert item_id in {row["id"] for row in listed.json()["proposed"]}
    assert listed.json()["confirmed"] == []
    edited = client.post(
        f"/v1/ontology/customer/{item_id}/edit",
        params={"space_id": SPACE},
        json={"fields": {"description": "People who buy"}},
    )
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert body["status"] == "proposed"
    assert body["id"] != item_id
    assert body["payload"]["description"] == "People who buy"
    assert body["version_id"]
    confirmed = client.post(
        f"/v1/ontology/customer/{body['id']}/confirm",
        params={"space_id": SPACE},
    )
    assert confirmed.status_code == 200, confirmed.text
    got = confirmed.json()
    assert got["status"] == "approved"
    assert got["confirmed_by"] == get_settings().dms_actor_user_id
    assert got["confirmed_at"]
    assert got["version_id"] == body["version_id"]
    assert got["confirm_version"] == 1
    again = client.post(
        f"/v1/ontology/customer/{got['id']}/confirm",
        params={"space_id": SPACE},
    )
    assert again.status_code == 404
    block = confirmed_ontology_block(SPACE)
    assert "Zlurb" in block
    assert "People who buy" in block
    assert got["confirmed_by"] in block
    assert "write the SQL" in block
    monkeypatch.setattr("dms_executor.ai_floor._ontology", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "dms_executor.schema_context.read_catalog",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no catalog")),
    )
    monkeypatch.setattr(
        "dms_executor.verified_queries.retrieve_verified_examples",
        lambda *_a, **_k: [],
    )
    _schema, ontology, _examples, _tables = _context(
        "how many zlurbs",
        warehouse=None,
        grantable=set(),
        dialect="duckdb",
        space_id=SPACE,
    )
    assert "Zlurb" in ontology
    monkeypatch.delenv("DMS_ONTO_CUSTOMER_CONFIRM")
    assert confirmed_ontology_block(SPACE) == ""
    _schema, off, _examples, _tables = _context(
        "how many zlurbs",
        warehouse=None,
        grantable=set(),
        dialect="duckdb",
        space_id=SPACE,
    )
    assert "Zlurb" not in off


def test_edit_rejects_a_second_statement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ONTO_CUSTOMER_CONFIRM", "1")
    _allow(monkeypatch)
    get_settings.cache_clear()
    body = ontology_data_store().store_proposal(
        _proposal(), created_by=ACTOR, space_id=SPACE, tenant_id=_tenant()
    )
    measure = next(row for row in body["items"] if row["kind"] == "measure")
    client = TestClient(create_app())
    res = client.post(
        f"/v1/ontology/customer/{measure['id']}/edit",
        params={"space_id": SPACE},
        json={"fields": {"expression": "count(*); drop table zlurbs"}},
    )
    assert res.status_code == 422
    assert res.json()["detail"] == "field_invalid"


def test_stranger_is_403(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_ONTO_CUSTOMER_CONFIRM", "1")
    get_settings.cache_clear()
    item_id = _seed()
    ontology_data_store().deny_steward(get_settings().dms_actor_user_id)
    client = TestClient(create_app())
    assert (
        client.post(
            f"/v1/ontology/customer/{item_id}/confirm",
            params={"space_id": SPACE},
        ).status_code
        == 403
    )


def test_cross_space_id_is_404_and_the_prompt_stays_in_one_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DMS_ONTO_CUSTOMER_CONFIRM", "1")
    _allow(monkeypatch)
    get_settings.cache_clear()
    own = _seed()
    other_body = ontology_data_store().store_proposal(
        {
            "status": "proposed",
            "served": False,
            "terms": [
                {
                    "name": "Qorvex",
                    "table": "qorvexes",
                    "key": ["id"],
                    "description": "Other",
                }
            ],
        },
        created_by=ACTOR,
        space_id=OTHER,
        tenant_id=_tenant(),
    )
    other_id = str(other_body["items"][0]["id"])
    foreign_id = _seed(tenant_id=FOREIGN_TENANT)
    client = TestClient(create_app())
    missed = client.post(
        f"/v1/ontology/customer/{other_id}/confirm",
        params={"space_id": SPACE},
    )
    assert missed.status_code == 404
    missed_edit = client.post(
        f"/v1/ontology/customer/{other_id}/edit",
        params={"space_id": SPACE},
        json={"fields": {"description": "Nope"}},
    )
    assert missed_edit.status_code == 404
    assert (
        client.post(
            f"/v1/ontology/customer/{foreign_id}/confirm",
            params={"space_id": SPACE},
        ).status_code
        == 404
    )
    kept = ontology_data_store().get_item(other_id)
    assert kept is not None and kept.status == "proposed"
    assert kept.payload["description"] == "Other"
    assert (
        client.post(
            f"/v1/ontology/customer/{own}/confirm",
            params={"space_id": SPACE},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/v1/ontology/customer/{other_id}/confirm",
            params={"space_id": OTHER},
        ).status_code
        == 200
    )
    own_block = confirmed_ontology_block(SPACE)
    other_block = confirmed_ontology_block(OTHER)
    assert "Zlurb" in own_block
    assert "Qorvex" not in own_block
    assert "Qorvex" in other_block
    assert "Zlurb" not in other_block
    assert confirmed_ontology_block(None) == ""
    listed = client.get("/v1/ontology/customer", params={"space_id": SPACE}).json()
    names = [row["payload"]["name"] for row in listed["confirmed"]]
    assert "Zlurb" in names
    assert "Qorvex" not in names


def test_migration_0016_is_the_compliance_tables() -> None:
    spec = importlib.util.spec_from_file_location("rev0016_compliance_region", REV)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    previous = (ROOT / "alembic" / "versions" / "0015_cubes.py").read_text(encoding="utf-8")
    assert 'revision: str = "0015_cubes"' in previous
    assert mod.revision == "0016_compliance_region"
    assert mod.down_revision == "0015_cubes"
    rec = _Recorder()
    mod.op = rec
    mod.upgrade()
    sql = "\n".join(rec.statements)
    rec.statements.clear()
    mod.downgrade()
    down = "\n".join(rec.statements)
    for table in ("tenant_compliance", "compliance_consent_log", "compliance_pii_tag"):
        assert f"CREATE TABLE dms.{table}" in sql
        assert f"DROP TABLE IF EXISTS dms.{table} CASCADE" in down
    assert "compliance_region" in sql
    assert "purpose" in sql
    assert "consent" in sql
    assert "data_residency" in sql
    assert "finance" not in sql.lower()
    assert "hospital" not in sql.lower()
    assert isinstance(mod, ModuleType)
