"""INSIGHT-ASKER-SURFACE-01 (dms#918, F-TBD-107 D1, Cortex#525): the DMS reads an insight run uses.

The Cortex insight-agents run (EPIC-INSIGHT-AGENTS, Cortex#525) takes every figure
from a DMS measurement origin through its ``DmsAsker`` port. It reads three DMS
routes and nothing else:

- ``GET /v1/library/data-map?space_id=``: ``bronze_tables[].table`` and
  ``.row_count`` decide which departments get an analyst. A Space whose tables
  are missing here gets no analyst at all.
- ``GET /v1/library/bronze/{table}/preview?space_id=&limit=1``: ``columns``
  (a name or a ``{"name": ...}`` object) is what the lead plans on.
- ``POST /v1/chat/ask`` with ``space_id`` and ``grounded_tables`` (the Space's
  bronze names): a fact needs ``abstained`` false, ``rows`` and ``audit_id``.
  Anything else is a stated gap.

If DMS renames one of those keys, the run plans on nothing or turns every ask
into a gap, and no error says so. These tests pin the shape through HTTP on a
two-Space lake with ``DMS_AI_FLOOR=1``, the N3 loop the run asks. The model is
the scripted Cortex stub, so the SQL is fixed and the rows are real DuckDB rows.
Every oracle comes from the CSV constants below, never from the lake.

No synthetic insight pack is read here (lane A2 keeps those blind).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
import test_bronze_space_name_01 as bsn
from dms_api.settings import Settings, get_settings
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from fastapi.testclient import TestClient
from test_onto_derive_01 import _gate_allows, make_minter

# Two departments of one company, and a second company with a clashing name.
SALES = [("north", 120), ("south", 75), ("east", 40)]
STAFF = [(1, "ops"), (2, "ops"), (3, "finance"), (4, "sales")]
OTHER = [("north", 999)]
SALES_TOTAL = sum(v for _r, v in SALES)
assert SALES_TOTAL == 235
SALES_Q = "What is total revenue across regions?"


def _sales_csv(rows: list[tuple[str, int]]) -> bytes:
    return ("region,revenue\n" + "".join(f"{r},{v}\n" for r, v in rows)).encode()


def _staff_csv() -> bytes:
    return ("employee_id,department\n" + "".join(f"{i},{d}\n" for i, d in STAFF)).encode()


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture(autouse=True)
def _flags(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DMS_CLOOP_B",
        "DMS_LANE_ONTOLOGY_RANKED",
        "DMS_ONTO_FROM_DATA",
        "DMS_DEF_VALIDATE",
        "DMS_RECONFIRM_RUN_HELD",
        "DMS_AI_FIRST",
        "DMS_VQ_RAG",
        "DMS_SCHEMA_CONTEXT",
    ):
        monkeypatch.delenv(name, raising=False)
    # Product default is on. This surface has no model, so pin the rule path.
    monkeypatch.setenv("DMS_PLAIN_PATH", "0")
    # The measurement origin the run asks (F-TBD-104 N3).
    monkeypatch.setenv("DMS_AI_FLOOR", "1")
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()


@pytest.fixture()
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter) -> bsn._Lake:
    from dms_api.app import create_app

    path = tmp_path / "insight_asker.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    dw._SEEDED.clear()
    ensure_demo_warehouse(path)
    get_settings.cache_clear()
    _gate_allows(monkeypatch)
    cortex = bsn._DrillCortex(warehouse=path, payload={})
    app = create_app()
    app.state.ask_service = Executor(cortex=cortex, minter=minter, warehouse_path=path)  # type: ignore[arg-type]
    app.state.cortex = cortex
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    return bsn._Lake(TestClient(app), cortex, app, path)


def _company(lake: bsn._Lake) -> tuple[str, str, dict[str, str]]:
    """Company A uploads sales and staff; company B uploads its own sales.csv."""
    a, b = lake.space("company_a"), lake.space("company_b")
    files = lake.upload(
        a,
        ("sales.csv", _sales_csv(SALES), "text/csv"),
        ("staff.csv", _staff_csv(), "text/csv"),
    )
    sales, staff = (str(f["table"]) for f in files)
    assert (sales, staff) == ("bronze.sales", "bronze.staff"), files
    tables = {"sales": sales, "staff": staff}
    [fb] = lake.upload(b, ("sales.csv", _sales_csv(OTHER), "text/csv"))
    assert fb["table"] != sales, fb
    tables["other_sales"] = str(fb["table"])
    return a, b, tables


def _asker_tables(client: TestClient, space_id: str) -> list[dict[str, Any]]:
    """The DmsAsker.tables read, step for step: data-map, then a one-row preview."""
    r = client.get("/v1/library/data-map", params={"space_id": space_id})
    assert r.status_code == 200, r.text
    listed = r.json()["bronze_tables"]
    assert isinstance(listed, list), r.json()
    out: list[dict[str, Any]] = []
    for item in listed:
        name = str(item["table"])
        prev = client.get(
            f"/v1/library/bronze/{quote(name, safe='')}/preview",
            params={"space_id": space_id, "limit": 1},
        )
        assert prev.status_code == 200, prev.text
        cols = [
            str(c.get("name", c)) if isinstance(c, dict) else str(c) for c in prev.json()["columns"]
        ]
        out.append({"name": name, "row_count": int(item["row_count"]), "columns": cols})
    return out


def _ask(lake: bsn._Lake, space_id: str, sql: str, grounded: list[str]) -> dict[str, Any]:
    """The DmsAsker.ask body: question, space_id, grounded_tables. No session id."""
    lake.cortex.payload = {"query_sql": sql, "plan_source": "ontology_plan"}
    r = lake.client.post(
        "/v1/chat/ask",
        json={"question": SALES_Q, "space_id": space_id, "grounded_tables": grounded},
    )
    assert r.status_code == 200, r.text
    env = r.json()
    assert_envelope_valid(env)
    return env


def test_data_map_lists_each_department_table_with_its_row_count(lake: bsn._Lake) -> None:
    a, _b, t = _company(lake)
    seen = {x["name"]: x for x in _asker_tables(lake.client, a)}
    assert set(seen) == {t["sales"], t["staff"]}, seen
    assert seen[t["sales"]]["row_count"] == len(SALES)
    assert seen[t["staff"]]["row_count"] == len(STAFF)
    assert seen[t["sales"]]["columns"][:2] == ["region", "revenue"]
    assert seen[t["staff"]]["columns"][:2] == ["employee_id", "department"]


def test_the_other_companys_table_is_not_listed_or_previewable(lake: bsn._Lake) -> None:
    a, b, t = _company(lake)
    assert t["other_sales"] not in {x["name"] for x in _asker_tables(lake.client, a)}
    assert {x["name"] for x in _asker_tables(lake.client, b)} == {t["other_sales"]}
    prev = lake.client.get(
        f"/v1/library/bronze/{quote(t['other_sales'], safe='')}/preview",
        params={"space_id": a, "limit": 1},
    )
    # The Asker keeps no columns for a refused preview; no rows leak in the body.
    assert prev.status_code != 200, prev.text
    assert "999" not in prev.text


def test_a_grounded_floor_ask_is_a_fact_rows_audit_id_and_the_figure(lake: bsn._Lake) -> None:
    a, _b, t = _company(lake)
    sql = f"SELECT SUM(CAST(revenue AS INTEGER)) AS total FROM {t['sales']}"
    env = _ask(lake, a, sql, [t["sales"]])
    text = str(env.get("text") or "")
    assert env["abstained"] is False, (env.get("badge"), text, env.get("assumptions"))
    # The N3 floor served it: one model call, one execute. Not a rule lane.
    assert env["ai_floor"]["calls"] == 1, env.get("ai_floor")
    assert env["ai_floor"]["executes"] == 1, env.get("ai_floor")
    # What fact_from_envelope keeps: rows, and an audit id (a governed result).
    assert env["rows"] == [{"total": SALES_TOTAL}], env["rows"]
    assert str(env.get("audit_id") or "").strip(), env
    assert [v["value"] for v in env["values"]] == [float(SALES_TOTAL)]
    assert str(SALES_TOTAL) in text, text
    assert "999" not in text, text


def test_grounding_on_another_companys_table_is_a_gap_not_a_figure(lake: bsn._Lake) -> None:
    a, _b, t = _company(lake)
    """Refused before any SQL runs. DmsAsker.ask makes any non-200 an engine_error gap."""
    lake.cortex.payload = {
        "query_sql": f"SELECT SUM(CAST(revenue AS INTEGER)) AS total FROM {t['other_sales']}",
        "plan_source": "ontology_plan",
    }
    r = lake.client.post(
        "/v1/chat/ask",
        json={"question": SALES_Q, "space_id": a, "grounded_tables": [t["other_sales"]]},
    )
    assert r.status_code == 403, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "grounding_not_grantable", detail
    assert detail["ungrantable_tables"] == [t["other_sales"]], detail
    assert "rows" not in r.json() and "999" not in r.text
    assert lake.cortex.tokens == {}, "an SQL ran for a refused grounding"
