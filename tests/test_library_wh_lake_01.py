"""LIBRARY-WH-LAKE-01 (F-TBD-112, P1, dms#178): the Library shows the Space's own warehouse.

Two faults, seen at 90f37dfc:
- File. The warehouse listing, tree and preview read the DMS fixture
  (``warehouse_path()``) while a demo Space's answers come from the engine lake
  (``ask_lake_default()``). The Library opens that preview by default, so on a
  two-file host the first data a user sees is the 7-row fixture.
- Scope. Any Space that is not a DR-0002 seed listed the company-scoped
  ``locations`` and ``inventory``, which its ask never grants.

Two DuckDB files that disagree: the seeded DMS fixture, and an engine file with
other rows. Asserted through the routes (rules 10/10a): row counts, preview
rows, and the rows of a grounded answer from POST /v1/chat/ask.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import duckdb
import pytest
from cortex_client.gate import ComplianceDecision
from cortex_client.models import AskRequest, AskResponse
from dms_api.app import create_app
from dms_api.settings import Settings, get_settings
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from fastapi.testclient import TestClient
from test_onto_derive_01 import _RecordingCortex, make_minter

FINANCE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
ENGINE_INVENTORY = [("SKU-E1", 11), ("SKU-E2", 22), ("SKU-E3", 33)]
ENGINE_LOCATIONS = [("L-NORTH", "North yard"), ("L-SOUTH", "South yard")]
INVENTORY_SQL = "SELECT sku, qty FROM inventory ORDER BY sku"
CSV = "order_id,amount\n1,10\n2,20\n"


def _rows(path: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(path), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


def _multiset(rows: list[dict[str, Any]]) -> Counter[tuple[str, ...]]:
    return Counter(tuple(sorted(f"{k}={v}" for k, v in row.items())) for row in rows)


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture()
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The seeded DMS fixture and an engine file whose rows differ."""
    fixture = tmp_path / "dms.duckdb"
    engine = tmp_path / "engine.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(fixture))
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(engine))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    dw._SEEDED.clear()
    ensure_demo_warehouse(fixture)
    con = duckdb.connect(str(engine))
    con.execute("CREATE TABLE inventory (sku VARCHAR, qty INTEGER)")
    con.executemany("INSERT INTO inventory VALUES (?, ?)", ENGINE_INVENTORY)
    con.execute("CREATE TABLE locations (location_id VARCHAR, name VARCHAR)")
    con.executemany("INSERT INTO locations VALUES (?, ?)", ENGINE_LOCATIONS)
    con.close()
    for module in ("library", "studio", "chat"):
        monkeypatch.setattr(
            f"dms_api.routes.{module}.compliance_gate",
            lambda *, action, **_: ComplianceDecision(allowed=True, reason="test", action=action),
        )
    get_settings.cache_clear()
    yield fixture, engine
    dw._SEEDED.clear()
    get_settings.cache_clear()


class _EngineCortex(_RecordingCortex):
    """Cortex answers a demo-Space ask itself, on its own file (the engine lake)."""

    def ask(self, req: AskRequest) -> AskResponse:
        self.asks.append(req)
        rows = _rows(self.warehouse, INVENTORY_SQL)
        return AskResponse(
            answer=f"Found {len(rows)} row(s).",
            badge="L2_VALIDATED",
            abstained=False,
            sql_used=INVENTORY_SQL,
            rows=rows,
            values=[
                {"id": f"v{i}", "value": float(r["qty"]), "label": "qty"}
                for i, r in enumerate(rows)
            ],
            route="generated",
            audit_id="aud_library_wh_lake",
        )


def _client(engine: Path, minter: ManifestMinter) -> tuple[TestClient, Any, Any]:
    cortex = _EngineCortex(warehouse=engine)
    app = create_app()
    # The live wiring: the Executor carries no warehouse of its own.
    app.state.ask_service = Executor(cortex=cortex, minter=minter)  # type: ignore[arg-type]
    app.state.cortex = cortex
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
        dms_harness_ask_paths=True,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app), cortex, app


def _get(client: TestClient, url: str, status: int = 200) -> Any:
    r = client.get(url)
    assert r.status_code == status, (url, r.status_code, r.text)
    return r.json()


def _warehouse_leaves(tree: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def walk(nodes: list[dict[str, Any]]) -> None:
        for node in nodes:
            if node.get("node_type") == "warehouse":
                out.append(node)
            walk(node.get("children") or [])

    walk(tree["nodes"])
    return out


def test_finance_library_shows_the_engine_lake_and_agrees_with_its_answer(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    fixture, engine = files
    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1")
    client, cortex, _app = _client(engine, minter)
    assert _rows(fixture, "SELECT COUNT(*) AS n FROM inventory")[0]["n"] != len(ENGINE_INVENTORY)

    listed = {
        t["table"]: t["row_count"]
        for t in _get(client, f"/v1/library/warehouse/tables?space_id={FINANCE}")
    }
    # Finance grants locations, inventory, transactions, suppliers. The engine
    # file has only the first two: the others are left out, never counted 0.
    assert listed == {"locations": 2, "inventory": 3}, listed

    leaves = {
        n["label"]: n["meta"]["row_count"]
        for n in _warehouse_leaves(_get(client, f"/v1/library/tree?space_id={FINANCE}"))
    }
    assert leaves == listed, leaves
    data_map = _get(client, f"/v1/library/data-map?space_id={FINANCE}")
    assert {t["table"]: t["row_count"] for t in data_map["warehouse_tables"]} == listed

    preview = _get(client, f"/v1/library/warehouse/inventory/preview?space_id={FINANCE}")
    engine_rows = _rows(engine, "SELECT * FROM inventory")
    assert preview["row_count"] == 3
    assert _multiset(preview["rows"]) == _multiset(engine_rows), preview["rows"]

    r = client.post(
        "/v1/chat/ask",
        json={
            "question": "List every SKU with its quantity",
            "space_id": FINANCE,
            "session_id": "ses_library_wh_lake",
            "grounded_tables": ["inventory"],
        },
    )
    assert r.status_code == 200, r.text
    env = r.json()
    assert_envelope_valid(env)
    assert env["abstained"] is False, (env.get("badge"), env.get("text"))
    assert _multiset(env["rows"]) == _multiset(_rows(engine, INVENTORY_SQL)), env["rows"]
    # The preview the Library opens and the answer read the same file.
    assert _multiset(env["rows"]) == _multiset(preview["rows"])


def test_customer_space_lists_no_fixture_table(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    _fixture, engine = files
    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1")
    client, _cortex, app = _client(engine, minter)
    space = app.state.space_store.create("A customer upload")
    r = client.post(
        "/v1/studio/ingest-batch",
        data={"space_id": space.id},
        files=[("files", ("orders.csv", CSV.encode(), "text/csv"))],
    )
    assert r.status_code == 200, r.text

    listed = _get(client, f"/v1/library/warehouse/tables?space_id={space.id}")
    assert listed == [], listed
    assert _get(client, f"/v1/library/data-map?space_id={space.id}")["warehouse_tables"] == []
    assert _warehouse_leaves(_get(client, f"/v1/library/tree?space_id={space.id}")) == []
    refused = _get(client, f"/v1/library/warehouse/locations/preview?space_id={space.id}", 403)
    assert refused["detail"]["code"] == "warehouse_not_in_space", refused
    grant = set(app.state.ask_service.grantable_tables(space_id=space.id))
    assert {t["table"] for t in listed} <= grant


def test_flag_off_keeps_the_fixture_for_seeded_spaces_and_the_company_default(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter
) -> None:
    fixture, engine = files
    monkeypatch.delenv("DMS_ASK_ENGINE_LAKE", raising=False)
    client, _cortex, _app = _client(engine, minter)
    expected = {
        t: _rows(fixture, f"SELECT COUNT(*) AS n FROM {t}")[0]["n"]
        for t in ("locations", "inventory", "transactions", "suppliers")
    }
    listed = {
        t["table"]: t["row_count"]
        for t in _get(client, f"/v1/library/warehouse/tables?space_id={FINANCE}")
    }
    assert listed == expected, listed
    preview = _get(client, f"/v1/library/warehouse/inventory/preview?space_id={FINANCE}")
    assert _multiset(preview["rows"]) == _multiset(_rows(fixture, "SELECT * FROM inventory"))
    company = {t["table"] for t in _get(client, "/v1/library/warehouse/tables")}
    assert {"transactions", "shipments", "inventory"} <= company


def test_a_table_gone_from_the_lake_previews_as_404_not_500(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listed, then dropped before the preview: a named 404, never a server error."""
    from dms_executor.warehouse_browse import preview_warehouse_table

    _fixture, engine = files
    monkeypatch.setenv("DMS_ASK_ENGINE_LAKE", "1")
    with pytest.raises(ValueError, match="not in this warehouse"):
        preview_warehouse_table("suppliers")
    assert preview_warehouse_table("inventory")["row_count"] == len(ENGINE_INVENTORY)
    assert _rows(engine, "SELECT COUNT(*) AS n FROM inventory")[0]["n"] == 3
