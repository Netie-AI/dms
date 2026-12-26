"""TABLE <name> and grouped-subquery joins must take the same join guard.

On main dbfcf1c a join written as ``(TABLE locations)`` skipped rule 16 on the
contract path and served 630,000 kg of warehouse capacity for a true 450,000.
A grouped subquery joined on an ontology key that was not its grouping key
did the same: the join check treated the inner table's FK as enough.

``TABLE <name>`` is DuckDB for ``SELECT * FROM <name>``. After the fix every
answer path (generate, contract ``sql_used``, default plain path) refuses both
holes and still serves a valid grouped-subquery join on matching keys.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest
import test_demo_join_rule_01 as dj
from dms_executor.demo_warehouse import DEMO_TABLES, SERVING_DIALECT, ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.sql_parse import parse_one_cached
from fastapi.testclient import TestClient
from sqlglot import exp
from test_plain_path_01 import Script, _answer, _quantities, _use

OPS = dj.OPS
CAPACITY_Q = dj.CAPACITY_Q
CAPACITY_TRUE = dj.CAPACITY_TRUE
STOCK_BY_NAME = dj.STOCK_BY_NAME

#: Fan-out of locations over inventory lots, written through TABLE <name>.
TABLE_FAN = {
    "subquery": (
        "SELECT SUM(l.capacity_kg) AS total FROM (TABLE locations) l "
        "JOIN inventory i ON i.location_id = l.location_id"
    ),
    "cte": (
        "WITH c AS (TABLE locations) SELECT SUM(c.capacity_kg) AS total "
        "FROM c JOIN inventory i ON i.location_id = c.location_id"
    ),
    "join_side": (
        "SELECT SUM(l.capacity_kg) AS total FROM locations l "
        "JOIN (TABLE inventory) i ON i.location_id = l.location_id"
    ),
}

#: Grouped on location_id and sku, joined only on the location FK.
GROUPED_WRONG = (
    "SELECT SUM(l.capacity_kg) AS total FROM locations l JOIN ("
    "SELECT location_id, sku FROM inventory GROUP BY location_id, sku"
    ") x ON l.location_id = x.location_id"
)

#: Grouped on the join key (locations.location_id is unique).
GROUPED_OK = (
    "SELECT l.name, SUM(i.quantity_kg) AS kg FROM inventory i JOIN ("
    "SELECT location_id, ANY_VALUE(name) AS name FROM locations GROUP BY location_id"
    ") l ON i.location_id = l.location_id GROUP BY l.name ORDER BY l.name"
)

TABLE_TRUE = "SELECT SUM(capacity_kg) AS total FROM (TABLE locations)"
TABLE_STOCK = (
    "SELECT l.name, SUM(i.quantity_kg) AS kg FROM inventory i "
    "JOIN (TABLE locations) l ON i.location_id = l.location_id "
    "GROUP BY l.name ORDER BY l.name"
)


def _oracle(db: Path, sql: str) -> list[dict[str, Any]]:
    return dj._rows(db, sql)


def _contract_ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    asked: str,
    planted: str,
    space_id: str,
) -> tuple[dict[str, Any], Path, list[str]]:
    """POST /v1/chat/ask through the Cortex contract ``sql_used`` door."""
    from cortex_client import CortexClient
    from cortex_client.models import AskResponse, LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    monkeypatch.setenv("DMS_QUALIFIER_AI", "0")
    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    executed: list[str] = []
    figure = _oracle(db, planted)
    shown = " ".join(
        str(v) for row in figure for v in row.values() if v is not None
    ) or "none"

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return {}

        def complete(self, _prompt: str) -> str:
            return asked

        def ask(self, _req: Any) -> Any:
            return AskResponse(
                answer=f"The total is {shown}.",
                abstained=False,
                badge="generated",
                route="generated",
                sql_used=planted,
                rows=figure,
            )

        def submit(self, req: Any) -> QueryResult:
            sql = str((getattr(req, "body", None) or {}).get("sql") or "")
            plan = getattr(req, "plan", None)
            kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
            if kind != "sql":
                return QueryResult(ok=True, status="bound", run_id="run_bind")
            executed.append(sql)
            con = duckdb.connect(str(db), read_only=True)
            try:
                cur = con.execute(sql)
                cols = [str(c[0]) for c in cur.description or []]
                rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
            finally:
                con.close()
            return QueryResult(ok=True, status="ok", run_id="run_tbl", output={"rows": rows})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led_tbl", hash="hash_tbl")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return asked

    minter = ManifestMinter()

    def _mint(acl: SessionAcl) -> Manifest:
        return Manifest(
            session_id=acl.session_id,
            org_id=acl.org_id,
            space_id=acl.space_id,
            pool_id=acl.pool_id,
            issuer_key_id="test-kid",
            allowed_paths=list(acl.allowed_paths),
            row_predicates=dict(acl.row_predicates),
            issued_at="2026-07-30T00:00:00+00:00",
            expires_at="2026-07-30T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    monkeypatch.setattr(minter, "mint_manifest", _mint)
    monkeypatch.setattr(minter, "fetch_intermediate", lambda: None)
    monkeypatch.setattr(minter, "close", lambda: None)
    monkeypatch.setattr(minter, "invalidate", lambda *_a, **_k: None)
    product = _Product("http://127.0.0.1:9")
    try:
        app = create_app()
        app.state.ask_service = Executor(cortex=product, minter=minter, warehouse_path=db)
        app.state.cortex = _RouteCortex()
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None,  # type: ignore[call-arg]
            dms_ask_mode="live",
            dms_demo_fallback=False,
        )
        response = TestClient(app).post(
            "/v1/chat/ask",
            json={"question": asked, "session_id": "ses_tbl", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    env = response.json()
    assert_envelope_valid(env)
    return env, db, executed


def _ask_door(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    asked: str,
    planted: str,
    space_id: str,
    door: str,
) -> tuple[dict[str, Any], Path, list[str]]:
    if door == "contract":
        return _contract_ask(
            monkeypatch, tmp_path, asked=asked, planted=planted, space_id=space_id
        )
    return dj._ask(monkeypatch, tmp_path, asked=asked, planted=planted, space_id=space_id)


def test_demo_join_reason_sees_table_form_and_wrong_grouped(tmp_path: Path) -> None:
    from dms_executor.generative_ask import demo_join_reason

    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    grants = set(DEMO_TABLES)
    for sql in (*TABLE_FAN.values(), GROUPED_WRONG):
        why = demo_join_reason(sql, warehouse=db, grantable=grants)
        assert why is not None and why.startswith("unverified_join:"), (sql, why)
    assert demo_join_reason(TABLE_TRUE, warehouse=db, grantable=grants) is None
    assert demo_join_reason(GROUPED_OK, warehouse=db, grantable=grants) is None
    assert demo_join_reason(TABLE_STOCK, warehouse=db, grantable=grants) is None


def test_table_form_is_the_named_table() -> None:
    sql = TABLE_FAN["subquery"]
    tree = parse_one_cached(sql, SERVING_DIALECT)
    names = {str(t.name).lower() for t in tree.find_all(exp.Table)}
    assert "locations" in names
    assert "inventory" in names
    assert "table" not in names


def test_the_table_and_grouped_shapes_really_return_the_wrong_total(tmp_path: Path) -> None:
    db = ensure_demo_warehouse(tmp_path / "warehouse.duckdb")
    true = _oracle(db, CAPACITY_TRUE)[0]["total"]
    assert true == 450000 or float(true) == 450000.0, true
    proven = 0
    for sql in (*TABLE_FAN.values(), GROUPED_WRONG):
        try:
            wrong = _oracle(db, sql)[0]["total"]
        except Exception:  # noqa: BLE001 - a form DuckDB will not run is not this hole
            continue
        assert float(wrong) > float(true), (sql, wrong, true)
        proven += 1
    assert proven >= 4, proven


@pytest.mark.parametrize("door", ["generate", "contract"])
@pytest.mark.parametrize("form", sorted(TABLE_FAN))
def test_table_form_fan_out_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str, form: str
) -> None:
    sql = TABLE_FAN[form]
    env, db, executed = _ask_door(
        monkeypatch, tmp_path, asked=CAPACITY_Q, planted=sql, space_id=OPS, door=door
    )
    wrong = float(_oracle(db, sql)[0]["total"])
    dj._no_figure(env, wrong)
    assert sql not in executed, executed
    said = str(env.get("abstain_reason") or "") + " " + str(env.get("text") or "")
    assert "unverified_join" in said, said


@pytest.mark.parametrize("door", ["generate", "contract"])
def test_grouped_subquery_joined_on_the_wrong_column_is_not_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    env, db, executed = _ask_door(
        monkeypatch,
        tmp_path,
        asked=CAPACITY_Q,
        planted=GROUPED_WRONG,
        space_id=OPS,
        door=door,
    )
    wrong = float(_oracle(db, GROUPED_WRONG)[0]["total"])
    true = float(_oracle(db, CAPACITY_TRUE)[0]["total"])
    assert wrong > true, (wrong, true)
    dj._no_figure(env, wrong)
    assert GROUPED_WRONG not in executed, executed
    said = str(env.get("abstain_reason") or "") + " " + str(env.get("text") or "")
    assert "unverified_join" in said, said


@pytest.mark.parametrize("door", ["generate", "contract"])
def test_a_grouped_subquery_on_its_join_key_still_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    env, db, executed = _ask_door(
        monkeypatch, tmp_path, asked=dj.STOCK_Q, planted=GROUPED_OK, space_id=OPS, door=door
    )
    truth = _oracle(db, GROUPED_OK)
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == truth
    if door == "generate":
        assert executed == [GROUPED_OK]
    text = str(env.get("text") or "")
    for row in truth:
        assert str(row["name"]) in text, text


@pytest.mark.parametrize("door", ["generate", "contract"])
def test_table_form_one_table_and_child_to_parent_still_serve(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, door: str
) -> None:
    env, db, executed = _ask_door(
        monkeypatch, tmp_path, asked=CAPACITY_Q, planted=TABLE_TRUE, space_id=OPS, door=door
    )
    truth = _oracle(db, CAPACITY_TRUE)
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == _oracle(db, TABLE_TRUE) == truth
    if door == "generate":
        assert executed == [TABLE_TRUE]
    assert "450000" in str(env.get("text") or "").replace(",", ""), env.get("text")

    env, db, executed = _ask_door(
        monkeypatch, tmp_path, asked=dj.STOCK_Q, planted=TABLE_STOCK, space_id=OPS, door=door
    )
    truth = _oracle(db, STOCK_BY_NAME)
    assert env["abstained"] is False, (env.get("abstain_reason"), env.get("text"))
    assert env["rows"] == _oracle(db, TABLE_STOCK) == truth
    if door == "generate":
        assert executed == [TABLE_STOCK]


def test_plain_path_refuses_table_form_and_wrong_grouped_join(tmp_path: Path) -> None:
    from dms_executor.plain_path import join_fanout_reason, reset_cache, run_plain

    reset_cache()
    db = ensure_demo_warehouse(tmp_path / "plain.duckdb")
    grants = set(DEMO_TABLES)
    true = float(_oracle(db, CAPACITY_TRUE)[0]["total"])

    def _run(sql: str) -> dict[str, Any]:
        reset_cache()
        script = Script(
            [
                _use("run_sql", {"sql": sql}, "1"),
                _answer("total 630000"),
            ]
        )
        return run_plain(
            CAPACITY_Q,
            warehouse=db,
            grantable=grants,
            dialect="duckdb",
            space_id=OPS,
            chat=script,
        )

    for sql in (TABLE_FAN["subquery"], TABLE_FAN["join_side"], TABLE_FAN["cte"], GROUPED_WRONG):
        wrong = float(_oracle(db, sql)[0]["total"])
        assert wrong > true, (sql, wrong, true)
        why = join_fanout_reason(sql, db, "duckdb")
        result = _run(sql)
        blob = " ".join(
            [
                str(result.get("abstained")),
                str(why or ""),
                str(result.get("envelope", {}).get("assumptions") or ""),
                str(result.get("text") or ""),
            ]
        )
        assert result["rows"] == [] or result.get("abstained") is True, (sql, result)
        assert "630000" not in str(result.get("text") or "").replace(",", ""), result.get("text")
        assert "unverified_join" in blob or "fanout_refused" in blob, (sql, blob, why)

    why_ok = join_fanout_reason(TABLE_TRUE, db, "duckdb")
    assert why_ok is None, why_ok
    reset_cache()
    served = run_plain(
        CAPACITY_Q,
        warehouse=db,
        grantable=grants,
        dialect="duckdb",
        space_id=OPS,
        chat=Script(
            [
                _use("run_sql", {"sql": TABLE_TRUE}, "1"),
                _answer("total 450000", (450000,)),
                _quantities([450000]),
            ]
        ),
    )
    rows = served.get("rows") or []
    assert served.get("abstained") is not True, served
    assert rows, served
    assert float(next(iter(rows[0].values()))) == true
