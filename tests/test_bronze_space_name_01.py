"""BRONZE-SPACE-NAME-01 (dms#874, F-TBD-111): a Space keeps the file it uploaded.

Before: bronze names are ``bronze.<file stem>`` with no Space, and the file
claim keyed on the file name alone. A second Space uploading ``customers.csv``
was "mine", so the swap DROPped the first Space's table and moved its registry
row to the second Space. Both receipts said ingested. xlsx skipped the claim
entirely. F-TBD-8 fixed this for SQL sources only (#316).

Every case goes through HTTP: ``POST /v1/studio/ingest-batch``,
``GET /v1/library/data-map``, ``POST /v1/chat/ask`` (``assert_envelope_valid``,
rows and rendered text) and ``POST /v1/chat/drillthrough``. The Cortex fake
executes submits on the lake under the manifest, so rows are real. Every oracle
comes from the CSV constants below, never from the lake.
"""

from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import test_connect_ask_03 as ca3
from cortex_client.models import DrillthroughResponse
from dms_api.settings import Settings, get_settings
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import ManifestMinter
from fastapi.testclient import TestClient
from test_onto_derive_01 import _gate_allows, make_minter

# customer_id, name, spend. Kestrel totals 398, banyan 220 (the observed counts).
KESTREL = [(1, "Ann", 100), (2, "Bo", 250), (3, "Cy", 48)]
BANYAN = [(7, "Di", 120), (8, "Ed", 100)]
KESTREL_TOTAL = sum(s for _i, _n, s in KESTREL)
BANYAN_TOTAL = sum(s for _i, _n, s in BANYAN)
assert (KESTREL_TOTAL, BANYAN_TOTAL) == (398, 220)
SHARED = "bronze.customers"
TOTAL_Q = "What is the total customer spend?"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _csv(rows: list[tuple[int, str, int]]) -> bytes:
    return ("customer_id,name,spend\n" + "".join(f"{a},{b},{c}\n" for a, b, c in rows)).encode()


def _xlsx(rows: list[tuple[int, str, int]], sheet: str = "Sheet1") -> bytes:
    """A workbook fixture for the upload. Excel stays source-only (rule 5)."""
    from openpyxl import Workbook

    book = Workbook()
    ws = book.active
    ws.title = sheet
    ws.append(["customer_id", "name", "spend"])
    for row in rows:
        ws.append(list(row))
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


def _total_sql(table: str) -> str:
    return f"SELECT SUM(CAST(spend AS INTEGER)) AS total FROM {table}"


@dataclass
class _DrillCortex(ca3._StubCortex):
    """The stub, plus Cortex's drill-through: re-run the answer's table on the lake.

    Cortex ``execute_drillthrough`` resolves the session's bound manifest and
    re-runs the answer's SQL against the current physical table. The generative
    envelope carries no token today, so the test drives the route with the token
    this fake mints for each executed answer, which is the one Cortex would.
    """

    tokens: dict[str, str] = field(default_factory=dict)

    def submit(self, req: Any) -> Any:
        res = super().submit(req)
        sql = str((getattr(req, "body", None) or {}).get("sql") or "")
        if sql:
            self.tokens[f"dt_{len(self.tokens):04d}"] = sql
        return res

    def drillthrough(self, req: Any) -> DrillthroughResponse:
        import duckdb

        sql = self.tokens[req.token]
        table = sql.rsplit(" FROM ", 1)[1].split()[0]
        con = duckdb.connect(str(self.warehouse), read_only=True)
        try:
            cur = con.execute(f"SELECT customer_id, name, spend FROM {table}")
            cols = [str(c[0]) for c in cur.description or []]
            rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        finally:
            con.close()
        return DrillthroughResponse(rows=rows, sql_used=sql, source_table=table)


@dataclass
class _Lake:
    client: TestClient
    cortex: _DrillCortex
    app: Any
    path: Path

    def space(self, name: str) -> str:
        return self.app.state.space_store.create(name).id

    def upload(self, space_id: str, *files: tuple[str, bytes, str]) -> list[dict[str, Any]]:
        r = self.client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": space_id},
            files=[("files", f) for f in files],
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ingested"] == len(files), body
        return list(body["files"])

    def bronze(self, space_id: str) -> dict[str, int]:
        r = self.client.get(f"/v1/library/data-map?space_id={space_id}")
        assert r.status_code == 200, r.text
        return {str(t["table"]): int(t["row_count"]) for t in r.json()["bronze_tables"]}

    def ask(self, space_id: str, sql: str, session: str) -> dict[str, Any]:
        self.cortex.payload = {"query_sql": sql, "plan_source": "ontology_plan"}
        r = self.client.post(
            "/v1/chat/ask",
            json={"question": TOTAL_Q, "session_id": session, "space_id": space_id},
        )
        assert r.status_code == 200, r.text
        env = r.json()
        assert_envelope_valid(env)
        return env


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
        "DMS_AI_FLOOR",
    ):
        monkeypatch.delenv(name, raising=False)
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()


@pytest.fixture()
def lake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter) -> _Lake:
    from dms_api.app import create_app

    path = tmp_path / "bronze_space_name.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(path))
    dw._SEEDED.clear()
    ensure_demo_warehouse(path)
    get_settings.cache_clear()
    _gate_allows(monkeypatch)
    cortex = _DrillCortex(warehouse=path, payload={})
    app = create_app()
    app.state.ask_service = Executor(cortex=cortex, minter=minter, warehouse_path=path)  # type: ignore[arg-type]
    app.state.cortex = cortex
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
        dms_harness_ask_paths=True,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    return _Lake(TestClient(app), cortex, app, path)


def _served(env: dict[str, Any], total: int, other: int) -> None:
    text = str(env.get("text") or "")
    assert env["abstained"] is False, (env.get("badge"), text, env.get("assumptions"))
    assert env["rows"] == [{"total": total}], env["rows"]
    assert [v["value"] for v in env["values"]] == [float(total)]
    assert str(total) in text, text
    assert str(other) not in text, text


def _refused(env: dict[str, Any]) -> None:
    assert env["abstained"] is True, (env.get("badge"), env.get("text"))
    assert env["rows"] == []
    assert env["values"] == []
    assert str(KESTREL_TOTAL) not in str(env.get("text") or "")
    assert str(BANYAN_TOTAL) not in str(env.get("text") or "")


def _two_spaces(lake: _Lake) -> tuple[str, str, str]:
    """Kestrel then banyan upload customers.csv. Returns (a, b, banyan's table)."""
    a, b = lake.space("kestrel"), lake.space("banyan")
    [fa] = lake.upload(a, ("customers.csv", _csv(KESTREL), "text/csv"))
    assert fa["table"] == SHARED, fa
    [fb] = lake.upload(b, ("customers.csv", _csv(BANYAN), "text/csv"))
    return a, b, str(fb["table"])


# --- case 1: two Spaces, one file name ---------------------------------------------


def test_two_spaces_one_file_name_each_keep_their_rows(lake: _Lake) -> None:
    """On main banyan's upload DROPs kestrel's table: kestrel lists no customers."""
    a, b, b_table = _two_spaces(lake)
    assert lake.bronze(a) == {SHARED: len(KESTREL)}
    assert b_table != SHARED, "banyan's upload took kestrel's table name"
    assert lake.bronze(b) == {b_table: len(BANYAN)}
    _served(lake.ask(a, _total_sql(SHARED), "ses_a"), KESTREL_TOTAL, BANYAN_TOTAL)
    _served(lake.ask(b, _total_sql(b_table), "ses_b"), BANYAN_TOTAL, KESTREL_TOTAL)
    # Each Space's grant holds only its own table.
    _refused(lake.ask(a, _total_sql(b_table), "ses_a_other"))
    _refused(lake.ask(b, _total_sql(SHARED), "ses_b_other"))


def test_the_second_spaces_receipt_names_the_collision(lake: _Lake) -> None:
    a, b = lake.space("kestrel"), lake.space("banyan")
    lake.upload(a, ("customers.csv", _csv(KESTREL), "text/csv"))
    [fb] = lake.upload(b, ("customers.csv", _csv(BANYAN), "text/csv"))
    reason = str(fb.get("reason") or "")
    assert "'customers' already holds 'customers.csv (another Space)'" in reason, fb
    assert "stored separately" in reason, fb


# --- case 2: the same session after the takeover -----------------------------------


def test_same_session_after_another_spaces_upload_still_reads_its_own_rows(
    lake: _Lake,
) -> None:
    a, b = lake.space("kestrel"), lake.space("banyan")
    lake.upload(a, ("customers.csv", _csv(KESTREL), "text/csv"))
    _served(lake.ask(a, _total_sql(SHARED), "ses_kestrel"), KESTREL_TOTAL, BANYAN_TOTAL)
    lake.upload(b, ("customers.csv", _csv(BANYAN), "text/csv"))
    # The session is bound and its manifest still grants bronze.customers.
    _served(lake.ask(a, _total_sql(SHARED), "ses_kestrel"), KESTREL_TOTAL, BANYAN_TOTAL)


# --- case 3: drill-through after the takeover ---------------------------------------


def test_drillthrough_after_another_spaces_upload_returns_only_its_own_rows(
    lake: _Lake,
) -> None:
    """On main the drill re-runs over banyan's rows: a raw cross-Space leak."""
    a, b = lake.space("kestrel"), lake.space("banyan")
    lake.upload(a, ("customers.csv", _csv(KESTREL), "text/csv"))
    _served(lake.ask(a, _total_sql(SHARED), "ses_drill"), KESTREL_TOTAL, BANYAN_TOTAL)
    [token] = [t for t, sql in lake.cortex.tokens.items() if sql == _total_sql(SHARED)]
    lake.upload(b, ("customers.csv", _csv(BANYAN), "text/csv"))
    r = lake.client.post("/v1/chat/drillthrough", json={"token": token})
    assert r.status_code == 200, r.text
    rows = r.json()["rows"]
    got = Counter((int(x["customer_id"]), str(x["name"]), int(x["spend"])) for x in rows)
    assert got == Counter(KESTREL), rows
    assert not set(got) & set(BANYAN), "banyan's rows reached kestrel's drill-through"


# --- case 4: xlsx --------------------------------------------------------------------


def test_xlsx_sheet_of_the_same_name_in_two_spaces_keeps_both(lake: _Lake) -> None:
    """On main xlsx skipped the claim, so banyan's sheet replaced kestrel's."""
    a, b = lake.space("kestrel"), lake.space("banyan")
    [fa] = lake.upload(a, ("ledger.xlsx", _xlsx(KESTREL), XLSX))
    [fb] = lake.upload(b, ("ledger.xlsx", _xlsx(BANYAN), XLSX))
    a_table, b_table = str(fa["table"]), str(fb["table"])
    assert a_table == "bronze.ledger_Sheet1", fa
    assert b_table != a_table, fb
    assert lake.bronze(a) == {a_table: len(KESTREL)}
    assert lake.bronze(b) == {b_table: len(BANYAN)}
    _served(lake.ask(a, _total_sql(a_table), "ses_xa"), KESTREL_TOTAL, BANYAN_TOTAL)
    _served(lake.ask(b, _total_sql(b_table), "ses_xb"), BANYAN_TOTAL, KESTREL_TOTAL)


def test_two_folders_one_workbook_name_in_one_space_keep_both(lake: _Lake) -> None:
    a = lake.space("kestrel")
    f23, f24 = lake.upload(
        a,
        ("2023/sales.xlsx", _xlsx(KESTREL), XLSX),
        ("2024/sales.xlsx", _xlsx(BANYAN), XLSX),
    )
    assert f23["table"] != f24["table"], (f23, f24)
    assert lake.bronze(a) == {str(f23["table"]): len(KESTREL), str(f24["table"]): len(BANYAN)}


# --- case 5: own re-ingest still replaces ------------------------------------------


def test_a_space_reuploading_its_own_file_replaces_its_table(lake: _Lake) -> None:
    a = lake.space("kestrel")
    lake.upload(a, ("customers.csv", _csv(KESTREL), "text/csv"))
    [again] = lake.upload(a, ("customers.csv", _csv(BANYAN), "text/csv"))
    assert again["table"] == SHARED, again
    assert "stored separately" not in str(again.get("reason") or ""), again
    assert lake.bronze(a) == {SHARED: len(BANYAN)}
    _served(lake.ask(a, _total_sql(SHARED), "ses_re"), BANYAN_TOTAL, KESTREL_TOTAL)


def test_a_workbook_registered_before_the_fix_reuploads_into_its_own_table(
    lake: _Lake,
) -> None:
    """A1 on #877: pre-fix sheet rows hold the owner ``ledger_Sheet1.csv``.

    Before F-TBD-111 batch ingest called ``ingest_csv_bytes`` with
    ``filename="{stem}_{sheet}.csv"`` and a fixed ``table_name``, so every
    workbook already on a deployed lake carries that owner. The new key is
    ``ledger.xlsx#Sheet1``. Without the legacy match the first same-Space
    re-upload lands in ``ledger_Sheet1_<hash>`` and the grant, ontology and
    verified queries keep pointing at a table nothing refreshes.
    """
    from dms_executor.bronze import ingest_csv_bytes

    a, b = lake.space("kestrel"), lake.space("banyan")
    # main's call shape, verbatim.
    seeded = ingest_csv_bytes(
        filename="ledger_Sheet1.csv",
        data=_csv(KESTREL),
        path=lake.path,
        table_name="ledger_Sheet1",
        space_id=a,
    )
    assert seeded.table == "bronze.ledger_Sheet1", seeded
    [again] = lake.upload(a, ("ledger.xlsx", _xlsx(BANYAN), XLSX))
    assert again["table"] == "bronze.ledger_Sheet1", again
    assert "stored separately" not in str(again.get("reason") or ""), again
    assert lake.bronze(a) == {"bronze.ledger_Sheet1": len(BANYAN)}
    legacy_ask = lake.ask(a, _total_sql("bronze.ledger_Sheet1"), "ses_legacy")
    _served(legacy_ask, BANYAN_TOTAL, KESTREL_TOTAL)
    # The row now carries the new key, so the next re-upload is still in place.
    [third] = lake.upload(a, ("ledger.xlsx", _xlsx(KESTREL), XLSX))
    assert third["table"] == "bronze.ledger_Sheet1", third
    assert lake.bronze(a) == {"bronze.ledger_Sheet1": len(KESTREL)}
    # The legacy match is still Space-checked: another Space never takes it over.
    [other] = lake.upload(b, ("ledger.xlsx", _xlsx(BANYAN), XLSX))
    assert other["table"] != "bronze.ledger_Sheet1", other
    assert lake.bronze(a) == {"bronze.ledger_Sheet1": len(KESTREL)}


# --- case 6: a third Space sees neither ---------------------------------------------


def test_a_third_space_lists_and_reads_neither_table(lake: _Lake) -> None:
    _a, _b, b_table = _two_spaces(lake)
    c = lake.space("third")
    assert lake.bronze(c) == {}
    _refused(lake.ask(c, _total_sql(SHARED), "ses_c1"))
    _refused(lake.ask(c, _total_sql(b_table), "ses_c2"))
