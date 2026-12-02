# ruff: noqa: E501 - the adversary SQL shapes read best one per line
"""ONTO-DERIVE-01 (dms#277 CONNECT-ASK-01 change 1): a SQL-source Space's own ontology.

Before: nothing derived or stored an ontology for a SQL-source Space;
``OntologyStore`` had no non-test caller and the ask path ran with none.

Here a non-demo Space ingests a PostgreSQL source through the real route
(``POST /v1/studio/sources/sql``): three tables, two declared foreign keys, one
of them planted broken (enrollment rows whose school does not exist, the shape
a ``NOT VALID`` constraint over legacy rows leaves behind). The source catalog
is replayed through the connector's fake DB-API connection (CI has no
Postgres); ``tests/control_plane/test_onto_derive_01_pg.py`` runs the same
scenario against a real Postgres source and the Postgres ontology store.

Every answer-path case posts ``POST /v1/chat/ask`` and asserts the customer
envelope (``assert_envelope_valid``, badge, rendered text, rows); the Cortex
fake executes submits on the lake under the Cortex grant rule, so rows are real.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import QueryResult
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dms_api.app import create_app
from dms_api.settings import Settings, get_settings
from dms_core.control_plane.onto_store import OntologyStore
from dms_executor import Executor
from dms_executor import demo_warehouse as dw
from dms_executor.demo_warehouse import ensure_demo_warehouse
from dms_executor.envelope import assert_envelope_valid
from dms_executor.manifest import IntermediateKey, ManifestMinter
from dms_executor.space_ontology import set_ontology_store, unverified_join_reason
from fastapi.testclient import TestClient
from sqlglot import exp
from test_db_connector import _FakeConnection, _install

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"


class _CortexRefusal(Exception):
    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        super().__init__(f"{code}: {detail}")


def _grant_key(table: exp.Table, granted: set[str]) -> str | None:
    name = table.name.lower()
    schema = (table.db or "").lower()
    if schema:
        if f"{schema}.{name}" in granted:
            return f"{schema}.{name}"
        if schema == "main" and name in granted:
            return name
        return None
    return name if name in granted else None


def _cortex_enforce(sql: str, row_predicates: dict[str, str]) -> str:
    """Mirror of Cortex grant enforcement: exact key, CTEs exempt, predicate wrap."""
    root = sqlglot.parse_one(sql, read="duckdb")
    for table in root.find_all(exp.Table):
        if isinstance(table.this, exp.Identifier) and table.catalog:
            raise _CortexRefusal("path_not_allowed", "cross-catalog reference")
    predicates = {k.lower(): v for k, v in row_predicates.items()}
    granted = set(predicates)
    ctes = {c.alias.lower() for c in root.find_all(exp.CTE) if c.alias}
    named = [t for t in root.find_all(exp.Table) if isinstance(t.this, exp.Identifier)]
    for table in named:
        if not table.db and table.name.lower() in ctes:
            continue
        if _grant_key(table, granted) is None:
            raise _CortexRefusal(
                "path_not_allowed", f"table {table.sql()!r} is not named by this manifest"
            )
    for table in list(named):
        key = _grant_key(table, granted)
        pred = predicates.get(key) if key else None
        if pred is None:
            continue
        inner = table.copy()
        inner.set("alias", None)
        alias = table.args.get("alias") or exp.TableAlias(
            this=exp.to_identifier(table.name, quoted=table.this.quoted)
        )
        table.replace(
            exp.Subquery(
                this=exp.select("*").from_(inner).where(pred, dialect="duckdb"), alias=alias
            )
        )
    return root.sql(dialect="duckdb")


def _parse_ontology(onto: Any) -> dict[str, Any]:
    assert isinstance(onto, dict), onto
    source = onto.get("source")
    assert source in {"demo", "space"}, source
    names = [str(r.get("table")) for r in onto.get("schema") or []]
    declared = list(onto.get("tables") or [])
    for name in (*names, *declared):
        parts = name.split(".")
        assert len(parts) in (1, 2), name
        assert all(re.fullmatch(_IDENT, p) for p in parts), name
    assert set(names) <= set(declared), (names, declared)
    return {"source": source, "schema": names, "tables": declared}


@dataclass
class _RecordingCortex:
    """Insights returns a fixed payload. submit enforces the manifest, then runs SQL."""

    warehouse: Path
    payload: dict[str, Any] = field(default_factory=dict)
    insights: list[dict[str, Any]] = field(default_factory=list)
    executed: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    asks: list[Any] = field(default_factory=list)

    def compute_insights(self, question: str, **kw: Any) -> dict[str, Any]:
        parsed = _parse_ontology(kw.get("ontology"))
        self.insights.append({"question": question, "parsed": parsed, **kw})
        return dict(self.payload)

    def compute_query(self, question: str, **_kw: Any) -> None:
        raise AssertionError("ask lane called compute_query /dms/query")

    def submit(self, req: Any) -> QueryResult:
        assert req.manifest.signature, "manifest was not signed"
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind != "sql":
            return QueryResult(ok=True, status="bound", run_id="run_space_bind")
        sql = str((getattr(req, "body", None) or {}).get("sql") or "")
        try:
            enforced = _cortex_enforce(sql, dict(req.manifest.row_predicates or {}))
        except _CortexRefusal:
            self.refused.append(sql)
            raise
        self.executed.append(sql)
        con = duckdb.connect(str(self.warehouse), read_only=True)
        try:
            cur = con.execute(enforced)
            cols = [str(c[0]) for c in (cur.description or [])]
            rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
        finally:
            con.close()
        return QueryResult(ok=True, status="ok", run_id="run_space_sql", output={"rows": rows})

    def ledger_append(self, req: LedgerAppendRequest) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_onto_derive", hash="hash_onto_derive_x")

    def ask(self, req: AskRequest) -> AskResponse:
        return AskResponse(
            answer="Cortex refused: no governed answer for this Space.",
            abstained=True,
            badge="ABSTAIN",
        )


def _multiset(rows: list[dict[str, Any]]) -> Counter[tuple[str, ...]]:
    return Counter(tuple(sorted(str(v) for v in row.values())) for row in rows)


def _reasons(env: dict[str, Any]) -> str:
    return " ".join(str(a) for a in env.get("assumptions") or [])


SCHOOLS = "bronze.public_schools"
DISTRICTS = "bronze.public_districts"
ENROLL = "bronze.public_enrollments"
SPACE_TABLES = {SCHOOLS, DISTRICTS, ENROLL}
GOOD_LINK = "schools_district_id_fkey"
BROKEN_LINK = "enrollments_school_id_fkey"

DISTRICT_ROWS = [["1", "North"], ["2", "South"]]
SCHOOL_ROWS = [
    ["1", "1", "Alder"],
    ["2", "1", "Birch"],
    ["3", "2", "Cedar"],
    ["4", "1", "Dogwood"],
]
# Rows 3 and 4 name schools 7 and 9, which do not exist: the planted orphans.
ENROLL_ROWS = [["100", "1", "30"], ["101", "2", "25"], ["102", "7", "40"], ["103", "9", "12"]]

PG_TABLES = [("public", "districts"), ("public", "schools"), ("public", "enrollments")]
PG_PKS = [
    ("public", "districts", "district_id", 1),
    ("public", "schools", "school_id", 1),
    ("public", "enrollments", "enrollment_id", 1),
]
PG_FKS = [
    (GOOD_LINK, "public", "schools", "district_id", "public", "districts", "district_id", 1),
    (BROKEN_LINK, "public", "enrollments", "school_id", "public", "schools", "school_id", 1),
]
TABLE_DATA = {
    '"public"."districts"': (["district_id", "name"], DISTRICT_ROWS),
    '"public"."schools"': (["school_id", "district_id", "name"], SCHOOL_ROWS),
    '"public"."enrollments"': (["enrollment_id", "school_id", "students"], ENROLL_ROWS),
}

VERIFIED_Q = "How many schools are in the North district?"
VERIFIED_SQL = (
    "SELECT COUNT(*) AS school_count FROM bronze.public_schools s "
    "JOIN bronze.public_districts d ON s.district_id = d.district_id "
    "WHERE d.name = 'North'"
)
BROKEN_Q = "How many students are enrolled across all schools?"
BROKEN_SQL = (
    "SELECT SUM(CAST(e.students AS INTEGER)) AS students "
    "FROM bronze.public_enrollments e JOIN bronze.public_schools s "
    "ON e.school_id = s.school_id"
)
# Joins schools to districts on the school id: parses, grants, executes, and
# counts schools against the wrong district. Confident and wrong.
WRONG_JOIN_SQL = (
    "SELECT COUNT(*) AS school_count FROM bronze.public_schools s "
    "JOIN bronze.public_districts d ON s.school_id = d.district_id "
    "WHERE d.name = 'North'"
)

#: JOIN-HOLE-01 (dms#527). One base table, read twice. On the parent,
#: ``unverified_join_reason`` returned None and the ask served ``wrong``.
#: ``true`` is the one-table figure. Must-fail on that parent.
_SCHOOL_TOTAL = f"SELECT SUM(CAST(school_id AS INTEGER)) AS total FROM {SCHOOLS}"
_ENROLL_TOTAL = f"SELECT SUM(CAST(students AS INTEGER)) AS total FROM {ENROLL}"
JOIN_HOLE_SHAPES: dict[str, dict[str, Any]] = {
    "s1_cte_self_join_on": {
        "sql": (
            f"WITH c AS (SELECT * FROM {SCHOOLS}) "
            "SELECT SUM(CAST(a.school_id AS INTEGER)) AS total "
            "FROM c a JOIN c b ON a.district_id = b.district_id"
        ),
        "true_sql": _SCHOOL_TOTAL,
        "wrong": 24,
        "true": 10,
        "reason": "unverified_join:bronze.public_schools has no declared link",
    },
    "s2_cte_comma": {
        "sql": (
            f"WITH c AS (SELECT * FROM {ENROLL}) "
            "SELECT SUM(CAST(a.students AS INTEGER)) AS total FROM c a, c b"
        ),
        "true_sql": _ENROLL_TOTAL,
        "wrong": 428,
        "true": 107,
        "reason": "unverified_join:cross_product (bronze.public_enrollments not joined by a verified link)",
    },
    "s2b_cte_comma_three": {
        "sql": (
            f"WITH c AS (SELECT * FROM {ENROLL}) "
            "SELECT SUM(CAST(a.students AS INTEGER)) AS total FROM c a, c b, c d"
        ),
        "true_sql": _ENROLL_TOTAL,
        "wrong": 1712,
        "true": 107,
        "reason": "unverified_join:cross_product (bronze.public_enrollments not joined by a verified link)",
    },
    "s3_cte_cross_join": {
        "sql": (
            f"WITH c AS (SELECT * FROM {ENROLL}) "
            "SELECT SUM(CAST(a.students AS INTEGER)) AS total FROM c a CROSS JOIN c b"
        ),
        "true_sql": _ENROLL_TOTAL,
        "wrong": 428,
        "true": 107,
        "reason": "unverified_join:join_kind",
    },
    "s4_recursive_cte": {
        "sql": (
            "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3) "
            f"SELECT SUM(CAST(o.students AS INTEGER)) AS total FROM {ENROLL} o, r"
        ),
        "true_sql": _ENROLL_TOTAL,
        "wrong": 321,
        "true": 107,
        "reason": "unverified_join:set_operation",
    },
    "s5_cte_using": {
        "sql": (
            f"WITH c AS (SELECT * FROM {SCHOOLS}) "
            "SELECT SUM(CAST(a.school_id AS INTEGER)) AS total "
            "FROM c a JOIN c b USING (district_id)"
        ),
        "true_sql": _SCHOOL_TOTAL,
        "wrong": 24,
        "true": 10,
        "reason": "unverified_join:join_kind",
    },
    "s6_cte_scalar_reread": {
        "sql": (
            f"WITH c AS (SELECT * FROM {SCHOOLS}) "
            "SELECT (SELECT SUM(CAST(school_id AS INTEGER)) FROM c) * COUNT(*) AS total FROM c"
        ),
        "true_sql": _SCHOOL_TOTAL,
        "wrong": 40,
        "true": 10,
        "reason": "unverified_join:subquery_shape",
    },
    "s7_cross_join_union": {
        "sql": (
            f"SELECT SUM(CAST(o.students AS INTEGER)) AS total FROM {ENROLL} o "
            "CROSS JOIN (SELECT 1 AS n UNION ALL SELECT 2) v"
        ),
        "true_sql": _ENROLL_TOTAL,
        "wrong": 214,
        "true": 107,
        "reason": "unverified_join:set_operation",
    },
    "s8_values_cte": {
        "sql": (
            "WITH r AS (SELECT * FROM (VALUES (1), (2)) v(n)) "
            f"SELECT SUM(CAST(o.students AS INTEGER)) AS total FROM {ENROLL} o, r"
        ),
        "true_sql": _ENROLL_TOTAL,
        "wrong": 214,
        "true": 107,
        "reason": "unverified_join:derived_table_over_join",
    },
}
#: One read of one base table. Same outcome as the parent: the join rule allows it.
JOIN_HOLE_STILL: dict[str, str] = {
    "plain_select": f"SELECT COUNT(*) AS n FROM {SCHOOLS}",
    "cte_once": f"WITH c AS (SELECT * FROM {SCHOOLS}) SELECT COUNT(*) AS n FROM c",
    "cte_chain": (
        f"WITH c AS (SELECT * FROM {SCHOOLS}), d AS (SELECT * FROM c) "
        "SELECT COUNT(*) AS n FROM d"
    ),
    "cte_chain_three": (
        f"WITH c AS (SELECT * FROM {SCHOOLS}), d AS (SELECT * FROM c), "
        "e AS (SELECT * FROM d) SELECT COUNT(*) AS n FROM e"
    ),
    "derived_once": f"SELECT COUNT(*) AS n FROM (SELECT * FROM {SCHOOLS}) d",
    "nested_derived": (
        f"SELECT COUNT(*) AS n FROM (SELECT * FROM (SELECT * FROM {SCHOOLS}) a) b"
    ),
    "scalar_constant": f"SELECT COUNT(*) AS n, (SELECT 1) AS k FROM {SCHOOLS}",
}
#: One base table and no join. Same outcome as the parent: the gate allows it.
#: A scalar reread, a one-row constant, and WITH RECURSIVE that never names
#: itself are not joins.
JOIN_HOLE_KEEP: dict[str, str] = {
    "cte_filtered_against_its_own_average": (
        f"WITH c AS (SELECT district_id, COUNT(*) AS n FROM {SCHOOLS} GROUP BY district_id) "
        "SELECT SUM(n) AS total FROM c WHERE n > (SELECT AVG(n) FROM c)"
    ),
    "cte_divided_by_its_own_total": (
        f"WITH c AS (SELECT district_id, COUNT(*) AS n FROM {SCHOOLS} GROUP BY district_id) "
        "SELECT SUM(n) * 100 / (SELECT SUM(n) FROM c) AS total FROM c"
    ),
    "one_row_constant_cross_join": (
        f"SELECT SUM(CAST(students AS INTEGER)) AS total FROM {ENROLL} o "
        "CROSS JOIN (SELECT 1 AS n) v"
    ),
    "recursive_keyword_without_recursion": (
        f"WITH RECURSIVE c AS (SELECT * FROM {ENROLL}) "
        "SELECT SUM(CAST(students AS INTEGER)) AS total FROM c"
    ),
    "cte_scalar_count_reread": (
        f"WITH c AS (SELECT * FROM {SCHOOLS}) "
        "SELECT (SELECT COUNT(*) FROM c) AS total FROM c"
    ),
}
#: UNION ALL SELECT 0 adds a 0 row. The old total can be wrong. Not a join
#: and not an abstain: the envelope shows this SQL and asks back.
JOIN_HOLE_RECONFIRM: dict[str, str] = {
    "constant_union_branch": (
        f"SELECT SUM(CAST(students AS INTEGER)) AS total FROM {ENROLL} UNION ALL SELECT 0"
    ),
}


def make_minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    """The real ``mint_manifest`` on a local key (as ``test_space_gen_01``)."""
    m = ManifestMinter()
    key = IntermediateKey(
        kid="test-kid",
        private_key=Ed25519PrivateKey.generate(),
        not_after=datetime.now(UTC) + timedelta(hours=1),
    )
    monkeypatch.setattr(m, "_ensure_key", lambda: key)
    monkeypatch.setattr(m, "fetch_intermediate", lambda: key)
    monkeypatch.setattr(m, "close", lambda: None)
    return m


@pytest.fixture()
def minter(monkeypatch: pytest.MonkeyPatch) -> ManifestMinter:
    return make_minter(monkeypatch)


@pytest.fixture()
def store() -> Iterator[OntologyStore]:
    fresh = OntologyStore()
    prev = set_ontology_store(fresh)
    try:
        yield fresh
    finally:
        set_ontology_store(prev)


class _Space:
    def __init__(self, client: TestClient, cortex: _RecordingCortex, space_id: str, lake: Path):
        self.client = client
        self.cortex = cortex
        self.space_id = space_id
        self.lake = lake
        self.receipt: dict[str, Any] = {}

    def ask(self, question: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.cortex.payload = payload
        r = self.client.post(
            "/v1/chat/ask",
            json={"question": question, "session_id": "ses_onto_derive", "space_id": self.space_id},
        )
        assert r.status_code == 200, r.text
        env = r.json()
        assert_envelope_valid(env)
        return env


def _gate_allows(monkeypatch: pytest.MonkeyPatch) -> None:
    import dms_api.routes.spaces as space_routes
    import dms_api.routes.studio as studio_routes
    from cortex_client.gate import ComplianceDecision

    def _allow(*, action: str, **_: Any) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    monkeypatch.setattr(studio_routes, "compliance_gate", _allow)
    monkeypatch.setattr(space_routes, "compliance_gate", _allow)


def _rig(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    name: str = "District schools",
    enroll_rows: list[list[str]] | None = None,
    connection_cls: type[_FakeConnection] = _FakeConnection,
    cortex_cls: type[_RecordingCortex] = _RecordingCortex,
) -> _Space:
    """The app, a Space and the fake source, before anything is connected."""
    lake = tmp_path / "onto_derive.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(lake))
    dw._SEEDED.clear()
    ensure_demo_warehouse(lake)
    get_settings.cache_clear()
    data = dict(TABLE_DATA)
    if enroll_rows is not None:
        data['"public"."enrollments"'] = (["enrollment_id", "school_id", "students"], enroll_rows)
    _install(monkeypatch, connection_cls(PG_TABLES, data, pks=PG_PKS, fks=PG_FKS))
    _gate_allows(monkeypatch)
    cortex = cortex_cls(warehouse=lake, payload={})
    app = create_app()
    space = app.state.space_store.create(name)
    exe = Executor(cortex=cortex, minter=minter, warehouse_path=lake)  # type: ignore[arg-type]
    app.state.ask_service = exe
    app.state.cortex = cortex
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        dms_ask_mode="live",
        dms_demo_fallback=False,
        dms_harness_ask_paths=True,
    )
    app.dependency_overrides[get_settings] = lambda: settings
    return _Space(TestClient(app), cortex, space.id, lake)


def _space(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    name: str = "District schools",
    enroll_rows: list[list[str]] | None = None,
) -> _Space:
    rig = _rig(tmp_path, monkeypatch, minter, name, enroll_rows)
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
    assert "pw-never-echoed" not in r.text
    rig.receipt = r.json()
    return rig


def _oracle(lake: Path, sql: str) -> list[dict[str, Any]]:
    con = duckdb.connect(str(lake), read_only=True)
    try:
        cur = con.execute(sql)
        cols = [str(c[0]) for c in (cur.description or [])]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        con.close()


def _assert_abstain(env: dict[str, Any], gap: str) -> str:
    assert env["badge"] == "ABSTAIN", (env["badge"], env.get("text"), env.get("assumptions"))
    assert env["abstained"] is True
    assert env["rows"] == []
    assert env["values"] == []
    assert not env.get("drillthrough_token")
    text = str(env.get("text") or "")
    assert f"gap: {gap}" in text, text
    return text


# --- derive on ingest, and the customer view -------------------------------------


def test_ingest_derives_verifies_and_stores_the_space_ontology(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    onto = rig.receipt["ontology"]
    assert onto["derived"] is True, onto
    assert onto["version_status"] == "active" and onto["answers_asks"] is True
    assert onto["verified"] is False  # one link failed; the Space is not blessed whole
    assert {o["name"] for o in onto["objects"]} == SPACE_TABLES

    body = rig.client.get(f"/v1/spaces/{rig.space_id}/ontology")
    assert body.status_code == 200, body.text
    view = body.json()
    assert view["derived"] is True
    (only,) = view["ontologies"]
    objects = {o["name"]: o for o in only["objects"]}
    assert objects[SCHOOLS]["key"] == ["school_id"]
    assert objects[SCHOOLS]["source_table"] == "public.schools"
    assert {a["name"] for a in objects[SCHOOLS]["attributes"]} == {
        "school_id",
        "district_id",
        "name",
    }
    assert all(a["type"] for a in objects[SCHOOLS]["attributes"])
    assert all(o["status"] == "verified" for o in objects.values()), objects
    links = {link["name"]: link for link in only["links"]}
    assert set(links) == {GOOD_LINK, BROKEN_LINK}
    good, broken = links[GOOD_LINK], links[BROKEN_LINK]
    assert good["status"] == "verified" and good["cardinality"] == "many_to_one"
    assert good["from"] == SCHOOLS and good["to"] == DISTRICTS
    assert good["violations"] == []
    assert broken["status"] == "unverified"
    (why,) = broken["violations"]
    assert why["check"] == "fk_intact" and why["subject"] == BROKEN_LINK
    assert "2 rows" in why["detail"] and "do" in why["detail"]
    assert only["measures"] == []

    # Stored versioned through OntologyStore, with its violations.
    (version,) = store.active_for_space(__import__("uuid").UUID(rig.space_id))
    snap = store.latest_snapshot(version.id)
    assert snap is not None and not snap.verified
    assert [v["subject"] for v in snap.violations] == [BROKEN_LINK]


# --- the ask path uses it ----------------------------------------------------------


def test_join_over_the_verified_link_answers_with_oracle_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    env = rig.ask(VERIFIED_Q, {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"})

    oracle = _oracle(rig.lake, VERIFIED_SQL)
    assert oracle == [{"school_count": 3}]
    assert env["badge"] == "L2_VALIDATED", (env["badge"], env.get("text"), env.get("assumptions"))
    assert env["abstained"] is False
    assert _multiset(env["rows"]) == _multiset(oracle)
    assert "school_count=3" in str(env.get("text") or ""), env.get("text")
    assert rig.cortex.executed == [VERIFIED_SQL]

    # DMS sent this Space's stored ontology to Cortex: objects with keys, only
    # the verified link, no measures, source=space. Never the demo ontology.
    sent = rig.cortex.insights[-1]["ontology"]
    assert sent["source"] == "space"
    assert sent["objects"] == {
        DISTRICTS: {"key": ["district_id"]},
        SCHOOLS: {"key": ["school_id"]},
        ENROLL: {"key": ["enrollment_id"]},
    }
    assert sent["links"] == {
        GOOD_LINK: {"from": SCHOOLS, "to": DISTRICTS, "cardinality": "many_to_one"}
    }
    assert sent["measures"] == {}
    assert sent["verified"] is False
    assert set(rig.cortex.insights[-1]["parsed"]["tables"]) == SPACE_TABLES


def test_question_needing_the_broken_link_abstains_naming_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    env = rig.ask(BROKEN_Q, {"query_sql": BROKEN_SQL, "plan_source": "ontology_plan"})

    text = _assert_abstain(env, f"ontology_unverified: fk_intact on {BROKEN_LINK}")
    assert "2 rows" in text, text
    assert rig.cortex.executed == [], "a join over a broken link reached Cortex submit"
    # The plausible wrong answer really exists: the inner join silently drops
    # the 52 students whose school is missing (107 enrolled, 55 reported).
    assert _oracle(rig.lake, BROKEN_SQL) == [{"students": 55}]


def test_confident_wrong_join_abstains_as_unverified_join(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    # It runs and returns a number: that is the danger.
    assert _oracle(rig.lake, WRONG_JOIN_SQL) == [{"school_count": 1}]
    env = rig.ask(VERIFIED_Q, {"query_sql": WRONG_JOIN_SQL, "plan_source": "ontology_plan"})

    _assert_abstain(env, "unverified_join")
    assert "unverified_join:bronze.public_districts x bronze.public_schools joined on columns" in (
        _reasons(env)
    ), env.get("assumptions")
    assert rig.cortex.executed == []


def test_extract_loop_obeys_the_space_join_rule(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    """C-LOOP-B (main) returns before the SQL branch, so the join rule must run in its check."""
    monkeypatch.setenv("DMS_CLOOP_B", "1")
    monkeypatch.setenv("DMS_LANE_ONTOLOGY_RANKED", "0")
    rig = _space(tmp_path, monkeypatch, minter)
    assert _oracle(rig.lake, WRONG_JOIN_SQL) == [{"school_count": 1}]

    env = rig.ask(VERIFIED_Q, {"query_sql": WRONG_JOIN_SQL, "plan_source": "ontology_plan"})
    _assert_abstain(env, "loop_exhausted:checker:unverified_join")
    assert rig.cortex.executed == []
    # Every retry asked Insights with this Space's ontology, never the demo context.
    assert len(rig.cortex.insights) > 1
    assert {c["ontology"]["source"] for c in rig.cortex.insights} == {"space"}

    env = rig.ask(VERIFIED_Q, {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"})
    oracle = _oracle(rig.lake, VERIFIED_SQL)
    assert env["badge"] == "L2_VALIDATED", (env["badge"], env.get("text"), env.get("assumptions"))
    assert _multiset(env["rows"]) == _multiset(oracle)
    assert "school_count=3" in str(env.get("text") or ""), env.get("text")
    assert rig.cortex.executed == [VERIFIED_SQL]


def test_space_body_carries_the_schema_context_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    """SCHEMA-RETRIEVE (main) builds the prompt; a Space's own body must not drop it."""
    monkeypatch.setenv("DMS_SCHEMA_CONTEXT", "1")
    rig = _space(tmp_path, monkeypatch, minter)
    rig.ask(VERIFIED_Q, {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"})
    sent = rig.cortex.insights[-1]
    assert sent["ontology"]["source"] == "space"
    # CATALOG-SCHEMA-01: the Space's bronze tables are on the prompt. A
    # header-only prompt is still not sent (schema_context_empty, F118).
    prompt = str(sent["ontology"].get("schema_context") or "")
    assert prompt, "file Space sent no schema_context"
    assert any(name in prompt for name in SPACE_TABLES), prompt
    assert "inventory" not in prompt

    # Carried, not dropped: a prompt that lists a granted table rides the Space body.
    listed = f"DIALECT: duckdb\nSCHEMA\n- {SCHOOLS} reason=score:0.50\n- name VARCHAR"

    def _listed(ctx: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        return {**ctx, "schema_context": listed}

    monkeypatch.setattr("dms_executor.generative_ask.prepare_generate_context", _listed)
    rig.ask(VERIFIED_Q, {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"})
    sent = rig.cortex.insights[-1]
    assert sent["ontology"]["source"] == "space"
    assert sent["ontology"].get("schema_context") == listed, sorted(sent["ontology"])


def test_typed_plan_needing_an_undeclared_measure_abstains(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    env = rig.ask(
        "What is the total enrollment by district?",
        {
            "query_plan": {"measure": "total_students", "group_by": [["districts", "name"]]},
            "plan_source": "ontology_plan",
        },
    )
    text = _assert_abstain(env, "no_declared_measure")
    assert "total_students" not in text, "a model-chosen measure name reached the customer"
    assert "no_declared_measure: total_students" in _reasons(env)
    assert rig.cortex.executed == []


def test_rederive_after_data_repair_verifies_the_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    con = duckdb.connect(str(rig.lake))
    try:
        con.execute(f"DELETE FROM {ENROLL} WHERE school_id IN ('7', '9')")
    finally:
        con.close()
    r = rig.client.post(f"/v1/spaces/{rig.space_id}/ontology/derive")
    assert r.status_code == 200, r.text
    (out,) = r.json()["ontologies"]
    assert out["verified"] is True
    assert all(link["status"] == "verified" for link in out["links"])
    view = rig.client.get(f"/v1/spaces/{rig.space_id}/ontology").json()
    (only,) = view["ontologies"]
    assert {link["name"]: link["status"] for link in only["links"]} == {
        GOOD_LINK: "verified",
        BROKEN_LINK: "verified",
    }

    env = rig.ask(BROKEN_Q, {"query_sql": BROKEN_SQL, "plan_source": "ontology_plan"})
    oracle = _oracle(rig.lake, BROKEN_SQL)
    assert env["badge"] == "L2_VALIDATED", (env["badge"], env.get("text"), env.get("assumptions"))
    assert _multiset(env["rows"]) == _multiset(oracle)


def test_link_broken_after_derive_is_refused_at_ask_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    """The ask re-measures the stored ontology; yesterday's verdict is not trusted."""
    rig = _space(tmp_path, monkeypatch, minter)
    con = duckdb.connect(str(rig.lake))
    try:
        con.execute(
            f"INSERT INTO {SCHOOLS} (school_id, district_id, name) VALUES ('5', '99', 'Elm')"
        )
    finally:
        con.close()
    env = rig.ask(VERIFIED_Q, {"query_sql": VERIFIED_SQL, "plan_source": "ontology_plan"})
    _assert_abstain(env, f"ontology_unverified: fk_intact on {GOOD_LINK}")
    assert rig.cortex.executed == []


def test_space_without_a_derived_ontology_is_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    other = rig.client.post("/v1/spaces", json={"name": "Empty"})
    assert other.status_code == 201, other.text
    other_id = other.json()["space"]["id"]
    view = rig.client.get(f"/v1/spaces/{other_id}/ontology").json()
    assert view["derived"] is False and view["ontologies"] == []
    assert "no ontology has been derived" in view["reason"]
    r = rig.client.post(f"/v1/spaces/{other_id}/ontology/derive")
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "no_catalog"


# --- unit: the join rule ---------------------------------------------------------


def test_join_rule_units(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    from dms_executor.space_ontology import load_space_ontology, relation_columns

    rig = _space(tmp_path, monkeypatch, minter)
    onto = load_space_ontology(rig.space_id)
    assert onto is not None
    con = duckdb.connect(str(rig.lake))
    try:
        violations = onto.verify(con)
    finally:
        con.close()
    cols = relation_columns(onto, rig.lake)

    def why(sql: str) -> str | None:
        return unverified_join_reason(sql, onto, violations, columns_of=cols)

    assert why(VERIFIED_SQL) is None
    assert why("SELECT COUNT(*) FROM bronze.public_schools") is None
    # Either orientation of the equality is the same link.
    assert (
        why(VERIFIED_SQL.replace("s.district_id = d.district_id", "d.district_id = s.district_id"))
        is None
    )
    # Derived table over the key, correlated EXISTS, IN-subquery on the link: all the link.
    # A derived table grouped on exactly its join key is one row per key
    # (DEMO-JOIN-RULE-01): its value listed beside the parent is safe. Summed,
    # it is still a fan trap; filtered inside, it still refuses.
    grouped = (
        "SELECT d.name, x.n FROM bronze.public_districts d JOIN (SELECT district_id, "
        "COUNT(*) AS n FROM bronze.public_schools{where} GROUP BY district_id) x "
        "ON x.district_id = d.district_id"
    )
    assert why(grouped.format(where="")) is None
    assert why(grouped.format(where=" WHERE school_id IS NOT NULL")) == (
        "unverified_join:derived_table_over_join"
    )
    # The same grouped shape written as a CTE is that subquery. A filter,
    # a window, and a second use are the base read when every table is granted.
    cte_grouped = (
        "WITH x AS (SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
        "GROUP BY district_id) "
        "SELECT d.name, x.n FROM bronze.public_districts d "
        "JOIN x ON x.district_id = d.district_id"
    )
    assert why(cte_grouped) is None
    assert (
        why(
            "WITH x AS (SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
            "WHERE school_id IS NOT NULL GROUP BY district_id) "
            "SELECT d.name, x.n FROM bronze.public_districts d "
            "JOIN x ON x.district_id = d.district_id"
        )
        is None
    )
    assert (
        why(
            "WITH c AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY district_id "
            "ORDER BY school_id) AS rn FROM bronze.public_schools) "
            "SELECT COUNT(*) FROM c JOIN bronze.public_districts d "
            "ON c.district_id = d.district_id WHERE c.rn = 1"
        )
        is None
    )
    assert why(
        "WITH s AS (SELECT * FROM bronze.public_schools) "
        "SELECT COUNT(*) AS school_count FROM s "
        "JOIN bronze.public_districts d ON s.district_id = d.district_id "
        "WHERE d.name = 'North'"
    ) is None
    assert (why(
        "WITH s AS (SELECT * FROM bronze.public_schools) "
        "SELECT SUM(CAST(d.district_id AS INTEGER)) AS total FROM s "
        "JOIN bronze.public_districts d ON s.district_id = d.district_id"
    ) or "").startswith("unverified_join:fan_trap")
    # A CTE named like the physical table is not that table. The unused
    # alias drops out and the ungrouped join is still the fan trap.
    assert (
        why(
            "WITH public_schools AS (SELECT district_id, COUNT(*) AS n "
            "FROM bronze.public_schools GROUP BY district_id) "
            "SELECT SUM(CAST(d.district_id AS INTEGER)) AS total "
            "FROM bronze.public_schools s "
            "JOIN bronze.public_districts d ON s.district_id = d.district_id"
        )
    ).startswith("unverified_join:fan_trap")
    assert why(
        "WITH public_schools AS (SELECT district_id, COUNT(*) AS n "
        "FROM bronze.public_schools GROUP BY district_id) "
        "SELECT d.name, public_schools.n FROM bronze.public_districts d "
        "JOIN public_schools ON public_schools.district_id = d.district_id"
    ) is None
    # Used twice, still one granted table: each use is the grouped read.
    assert why(
        "WITH x AS (SELECT district_id, COUNT(*) AS n FROM bronze.public_schools "
        "GROUP BY district_id) "
        "SELECT a.n FROM x a JOIN x b ON a.district_id = b.district_id"
    ) is None
    assert why(
        "WITH x AS (SELECT * FROM bronze.secret_table) "
        "SELECT COUNT(*) FROM x"
    ) == "unverified_join:ungranted"
    assert why(
        "WITH x AS (SELECT * FROM bronze.public_schools) "
        "INSERT INTO bronze.public_schools SELECT * FROM x"
    ) == "unverified_join:destructive"
    assert (
        why(
            "SELECT COUNT(*) FROM bronze.public_districts d WHERE EXISTS (SELECT 1 FROM "
            "bronze.public_schools s WHERE s.district_id = d.district_id)"
        )
        is None
    )
    assert (
        why(
            "SELECT COUNT(*) FROM bronze.public_districts WHERE district_id IN "
            "(SELECT district_id FROM bronze.public_schools)"
        )
        is None
    )
    assert (why(WRONG_JOIN_SQL) or "").startswith("unverified_join:")
    assert (why(BROKEN_SQL) or "") == f"unverified_join:link {BROKEN_LINK} is not verified"
    assert (
        why("SELECT COUNT(*) FROM bronze.public_schools, bronze.public_districts") or ""
    ).startswith("unverified_join:cross_product")
    assert (
        why(
            "SELECT COUNT(*) FROM bronze.public_schools s JOIN bronze.public_districts d "
            "ON s.district_id > d.district_id"
        )
        or ""
    ) == "unverified_join:non_link_predicate"
    # Enrollments to districts: no declared link at all.
    assert "has no declared link" in (
        why(
            "SELECT COUNT(*) FROM bronze.public_enrollments e JOIN bronze.public_districts d "
            "ON e.school_id = d.district_id"
        )
        or ""
    )
    # JOIN-HOLE-01. Must-fail on the parent early return (it returned None).
    for name, shape in JOIN_HOLE_SHAPES.items():
        assert why(shape["sql"]) == shape["reason"], (name, why(shape["sql"]))
    for name, sql in {**JOIN_HOLE_STILL, **JOIN_HOLE_KEEP}.items():
        assert why(sql) is None, (name, why(sql))
    for name, sql in JOIN_HOLE_RECONFIRM.items():
        assert why(sql) == "unverified_join:rowset_reconfirm", (name, why(sql))
    # A base-table self-join already reached the gate. It still does.
    assert (why(
        f"SELECT SUM(CAST(a.school_id AS INTEGER)) AS total FROM {SCHOOLS} a "
        f"JOIN {SCHOOLS} b ON a.district_id = b.district_id"
    ) or "").startswith("unverified_join:")
    assert (
        why(f"SELECT SUM(CAST(o.students AS INTEGER)) AS total FROM {ENROLL} o, (VALUES (1), (2)) v(n)")
        == "unverified_join:derived_table_over_join"
    )
    assert (
        why(f"SELECT SUM(CAST(o.students AS INTEGER)) AS total FROM {ENROLL} o, UNNEST([1, 2]) u(n)")
        == "unverified_join:derived_table_over_join"
    )


# --- store: migration 0006 and the snapshot rules (CI has no Postgres) -----------


def test_migration_0006_is_append_only_and_tenant_scoped() -> None:
    import importlib.util

    import alembic.op  # noqa: F401 - the revision imports it

    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0006_onto_snapshot.py"
    spec = importlib.util.spec_from_file_location("rev0006", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0006_onto_snapshot"
    assert mod.down_revision == "0005_ask_audit"

    class _Rec:
        def __init__(self) -> None:
            self.sql: list[str] = []

        def execute(self, sql: str) -> None:
            self.sql.append(str(sql))

    rec = _Rec()
    mod.op = rec
    mod.upgrade()
    blob = "\n".join(rec.sql)
    assert "CREATE TABLE dms.onto_snapshot" in blob
    assert "FORCE ROW LEVEL SECURITY" in blob
    assert "GRANT UPDATE" not in blob and "INSERT, UPDATE" not in blob
    assert "NOT verified OR jsonb_array_length(violations) = 0" in blob
    rec.sql.clear()
    mod.downgrade()
    assert rec.sql == ["DROP TABLE IF EXISTS dms.onto_snapshot CASCADE"]


def test_snapshot_cannot_claim_verified_with_violations() -> None:
    import uuid

    from dms_core.control_plane.onto_store import SourceIdentity

    s = OntologyStore()
    ident = SourceIdentity(kind="postgresql", host="h", database="d", schema="public")
    v = s.reconnect(space_id=uuid.uuid4(), identity=ident, fingerprint="f1")
    snap = s.record_snapshot(
        v.id,
        body={"catalog": {}},
        violations=[{"check": "fk_intact", "subject": "l", "detail": "x"}],
        verified=True,
    )
    assert snap.verified is False
    assert s.latest_snapshot(v.id) == snap
    assert s.active_for_space(uuid.uuid4()) == []
    with pytest.raises(KeyError):
        s.record_snapshot(uuid.uuid4(), body={}, violations=[], verified=True)


# --- adversary round 1: no shape of wrong join answers ---------------------------

S = SCHOOLS
D = DISTRICTS
BASE = f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON s.district_id = d.district_id"
#: Adversary round 1 (independent agent): every shape joins schools to districts
#: on something other than the verified link. None may answer a wrong number.
JOIN_ATTACKS = {
    "self_join_fanout": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {S} s2 ON s.district_id = s2.district_id JOIN {D} d ON s.district_id = d.district_id WHERE d.name = 'North'",
    "second_alias_cross": f"{BASE}, {D} d2 WHERE d.name = 'North'",
    "second_alias_wrong_on": f"{BASE} JOIN {D} d2 ON s.school_id = d2.district_id WHERE d.name = 'North'",
    "derived_star_wrong_col": f"{BASE} JOIN (SELECT * FROM {D}) t ON t.district_id = s.school_id WHERE d.name = 'North'",
    "cte_star_wrong_col": f"WITH t AS (SELECT * FROM {D}) {BASE} JOIN t ON t.district_id = s.school_id WHERE d.name = 'North'",
    "derived_expr_cross": f"{BASE} JOIN (SELECT district_id + 0 AS k FROM {D}) t ON t.k = s.school_id WHERE d.name = 'North'",
    "or_true": f"SELECT COUNT(*) AS school_count FROM {S} s, {D} d WHERE (s.district_id = d.district_id OR d.name IS NOT NULL) AND d.name = 'North'",
    "not_eq_antijoin": f"SELECT COUNT(*) AS school_count FROM {S} s, {D} d WHERE NOT (s.district_id = d.district_id) AND d.name = 'North'",
    "eq_any_subq": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.school_id = ANY (SELECT district_id FROM {D} WHERE name = 'North')",
    "scalar_subq_eq": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.school_id = (SELECT MIN(district_id) FROM {D} WHERE name = 'North')",
    "in_union": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.school_id IN (SELECT district_id FROM {D} WHERE name = 'North' UNION SELECT district_id FROM {D} WHERE name = 'North')",
    "in_expr_left": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.school_id || '' IN (SELECT district_id FROM {D} WHERE name = 'North')",
    "in_wrong_col": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.school_id IN (SELECT district_id FROM {D} WHERE name = 'North')",
    "exists_wrong_col": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS (SELECT 1 FROM {D} d WHERE d.district_id = s.school_id AND d.name = 'North')",
    "using_wrong": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d USING (name) WHERE d.name = 'North'",
    "natural": f"SELECT COUNT(*) AS school_count FROM {S} NATURAL JOIN {D} WHERE name = 'North'",
    "case_alias_extra_pred": f"SELECT COUNT(*) AS school_count FROM {S} S JOIN {D} d ON S.district_id = d.district_id AND s.school_id = d.district_id WHERE d.name = 'North'",
    "upper_relation_wrong": "SELECT COUNT(*) AS school_count FROM BRONZE.PUBLIC_SCHOOLS s JOIN BRONZE.PUBLIC_DISTRICTS d ON s.school_id = d.district_id WHERE d.name = 'North'",
    "quoted_alias_wrong": f'SELECT COUNT(*) AS school_count FROM {S} "S" JOIN {D} d ON "S".school_id = d.district_id WHERE d.name = \'North\'',
    "union_branch_wrong": f"SELECT SUM(c) AS school_count FROM ({VERIFIED_SQL.replace('COUNT(*) AS school_count', 'COUNT(*) AS c')} UNION ALL SELECT COUNT(*) FROM {S} s JOIN {D} d ON s.school_id = d.district_id WHERE d.name='North') u",
    "lateral_wrong": f"SELECT COUNT(*) AS school_count FROM {S} s, LATERAL (SELECT * FROM {D} d WHERE d.district_id = s.school_id) x WHERE x.name = 'North'",
    "join_on_function": f"{BASE} JOIN {D} d2 ON list_contains([d2.district_id], s.school_id) WHERE d.name = 'North'",
    "positional_or_asof": f"SELECT COUNT(*) AS school_count FROM {S} s POSITIONAL JOIN {D} d WHERE d.name = 'North'",
    "in_tuple": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (s.school_id, 'x') IN (SELECT district_id, 'x' FROM {D} WHERE name = 'North')",
    "ne_disguise_between": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON s.school_id BETWEEN d.district_id AND d.district_id WHERE d.name = 'North'",
    "semi_join_duckdb": f"SELECT COUNT(*) AS school_count FROM {S} s SEMI JOIN {D} d ON s.school_id = d.district_id AND d.name='North'",
}


@pytest.mark.parametrize("name", sorted(JOIN_ATTACKS))
def test_no_wrong_join_shape_answers(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    env = rig.ask(VERIFIED_Q, {"query_sql": JOIN_ATTACKS[name], "plan_source": "ontology_plan"})
    if env["abstained"] is False:
        # Answering is allowed only with the true figure.
        assert _multiset(env["rows"]) == _multiset([{"school_count": 3}]), (name, env["rows"])
    else:
        assert env["badge"] == "ABSTAIN" and env["rows"] == []
        assert "gap: " in str(env.get("text") or "")


def test_fan_trap_over_the_verified_link_abstains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    rig = _space(tmp_path, monkeypatch, minter)
    sql = f"SELECT COUNT(d.district_id) AS district_count FROM {D} d JOIN {S} s ON s.district_id = d.district_id"
    assert _oracle(rig.lake, sql) == [{"district_count": 4}]  # truth is 2
    env = rig.ask(
        "How many districts have schools?", {"query_sql": sql, "plan_source": "ontology_plan"}
    )
    _assert_abstain(env, "unverified_join")
    assert "fan_trap (bronze.public_districts" in _reasons(env)
    fixed = sql.replace("COUNT(d.district_id)", "COUNT(DISTINCT d.district_id)")
    env = rig.ask(
        "How many districts have schools?", {"query_sql": fixed, "plan_source": "ontology_plan"}
    )
    assert env["badge"] == "L2_VALIDATED", (env["badge"], env.get("text"), env.get("assumptions"))
    assert _multiset(env["rows"]) == _multiset([{"district_count": 2}])


def test_contract_ask_sql_obeys_the_space_join_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    """Generation misses; the contract ask's own SQL must pass the same rule."""
    from cortex_client.models import AskResponse

    rig = _space(tmp_path, monkeypatch, minter)

    def _ask(req: Any) -> AskResponse:
        rig.cortex.asks.append(req)
        return AskResponse(
            answer="There is 1 school.",
            abstained=False,
            badge="generated",
            route="generated",
            sql_used=WRONG_JOIN_SQL,
            rows=[{"school_count": 1}],
        )

    monkeypatch.setattr(rig.cortex, "ask", _ask)
    env = rig.ask(VERIFIED_Q, {})
    assert rig.cortex.asks, "the contract ask was not reached"
    _assert_abstain(env, "unverified_join")


def test_ontology_payload_stays_inside_cortex_limits() -> None:
    from dms_executor.space_ontology import WIRE_MAX_BYTES, budget_space_block

    space = {
        "objects": {f"bronze.t{i}": {"key": [f"id_{i}"]} for i in range(400)},
        "links": {
            f"fk_{i}": {"from": f"bronze.t{i}", "to": "bronze.t0", "cardinality": "many_to_one"}
            for i in range(400)
        },
        "measures": {},
        "verified": True,
    }
    out = budget_space_block(space, used=40 * 1024)
    import json as _json

    assert 40 * 1024 + len(_json.dumps(out)) <= WIRE_MAX_BYTES + 1024
    assert len(out["links"]) <= 256
    assert out["space_truncated"] is True


# --- adversary round 2: the allowlist -------------------------------------------

L = "s.district_id = d.district_id"
#: Round 2 (second independent agent). ``ok_*`` are correct SQL; the rest are
#: attacks. Truth: 3 schools in North, 2 districts with schools.
R2_SHAPES = {
    # P0 candidates: attacks (truth for VERIFIED_Q = 3)
    "chasm_two_children": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON {L} JOIN {S} s2 ON s2.district_id = d.district_id WHERE d.name='North'",
    "cte_collist_swap": f"WITH t(school_id, district_id) AS (SELECT district_id, school_id FROM {S}) SELECT COUNT(*) AS school_count FROM t s JOIN {D} d ON {L} WHERE d.name='North'",
    "derived_collist_swap": f"SELECT COUNT(*) AS school_count FROM (SELECT district_id, school_id FROM {S}) AS s(school_id, district_id) JOIN {D} d ON {L} WHERE d.name='North'",
    "star_replace": f"SELECT COUNT(*) AS school_count FROM (SELECT * REPLACE (school_id AS district_id) FROM {S}) s JOIN {D} d ON {L} WHERE d.name='North'",
    "dup_proj_name": f"SELECT COUNT(*) AS school_count FROM (SELECT district_id, school_id AS district_id FROM {S}) s JOIN {D} d ON {L} WHERE d.name='North'",
    "dup_proj_star": f"SELECT COUNT(*) AS school_count FROM (SELECT school_id AS district_id, * FROM {S}) s JOIN {D} d ON {L} WHERE d.name='North'",
    "corr_filter_select": f"SELECT (SELECT COUNT(*) FILTER (WHERE s.school_id = d.district_id) FROM {S} s) AS school_count FROM {D} d WHERE d.name='North'",
    "corr_case_select": f"SELECT (SELECT SUM(CASE WHEN s.school_id = d.district_id THEN 1 ELSE 0 END) FROM {S} s) AS school_count FROM {D} d WHERE d.name='North'",
    "exists_having": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS (SELECT 1 FROM {D} d GROUP BY d.district_id, d.name HAVING d.district_id = s.school_id AND d.name='North')",
    "exists_qualify": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE EXISTS (SELECT 1 FROM {D} d WHERE d.name='North' QUALIFY d.district_id = s.school_id)",
    "in_subq_in_filter": f"SELECT COUNT(*) FILTER (WHERE s.school_id IN (SELECT district_id FROM {D} WHERE name='North')) AS school_count FROM {S} s",
    "in_subq_in_having": f"SELECT COUNT(*) AS school_count FROM {S} s GROUP BY s.school_id HAVING s.school_id IN (SELECT district_id FROM {D} WHERE name='North')",
    "unnest_fanout": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON {L}, unnest([1,2]) WHERE d.name='North'",
    "range_fanout": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON {L} CROSS JOIN range(2) WHERE d.name='North'",
    "values_fanout": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON {L} CROSS JOIN (VALUES (1),(2)) v(x) WHERE d.name='North'",
    "lambda_subq": f"SELECT list_sum(list_transform([1], x -> (SELECT COUNT(*) FROM {S} s JOIN {D} d ON s.school_id = d.district_id WHERE d.name='North'))) AS school_count",
    "range_arg_subq": f"SELECT COUNT(*) AS school_count FROM range((SELECT COUNT(*) FROM {S} s JOIN {D} d ON s.school_id = d.district_id WHERE d.name='North'))",
    "scalar_eq_ok": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.school_id = (SELECT MAX(district_id) FROM {D} WHERE name='North')",
    "scalar_in_select_join": f"SELECT (SELECT COUNT(*) FROM {S} s WHERE s.school_id = (SELECT MAX(district_id) FROM {D} WHERE name = 'North')) AS school_count",
    "orderby_corr": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE (SELECT d.name FROM {D} d ORDER BY d.district_id = s.school_id DESC LIMIT 1) = 'North'",
    # fan trap bypasses (question: how many districts have schools; truth 2)
    "fan_outer_derived": f"SELECT COUNT(x.district_id) AS school_count FROM (SELECT d.district_id FROM {D} d JOIN {S} s ON {L}) x",
    "fan_fsum": f"SELECT fsum(CAST(d.district_id AS INT)) AS school_count FROM {D} d JOIN {S} s ON {L}",
    "fan_count_if": f"SELECT count_if(d.name='North') AS school_count FROM {D} d JOIN {S} s ON {L}",
    "fan_list_len": f"SELECT len(list(d.district_id)) AS school_count FROM {D} d JOIN {S} s ON {L}",
    "fan_product": f"SELECT product(CAST(d.district_id AS INT)) AS school_count FROM {D} d JOIN {S} s ON {L}",
    "fan_window_rownum": f"SELECT MAX(rn) AS school_count FROM (SELECT row_number() OVER () AS rn FROM {D} d JOIN {S} s ON {L})",
    "fan_arg_max": f"SELECT arg_max(d.district_id, d.name) AS school_count FROM {D} d JOIN {S} s ON {L}",
    "fan_sum_distinct_expr": f"SELECT SUM(DISTINCT CAST(d.district_id AS INT)) AS school_count FROM {D} d JOIN {S} s ON {L}",
    # legit shapes (should answer)
    "ok_group_parent_count": f"SELECT d.name, COUNT(*) AS school_count FROM {S} s JOIN {D} d ON {L} GROUP BY d.name ORDER BY school_count DESC LIMIT 5",
    "ok_count_child_col": f"SELECT d.name, COUNT(s.school_id) AS school_count FROM {D} d JOIN {S} s ON {L} GROUP BY d.name HAVING COUNT(s.school_id) > 0",
    "ok_cte_collist": f"WITH t(did, dname) AS (SELECT district_id, name FROM {D}) SELECT COUNT(*) AS school_count FROM {S} s JOIN t ON s.district_id = t.did WHERE t.dname='North'",
    "ok_cte_plain": f"WITH t AS (SELECT district_id AS did, name FROM {D} WHERE name='North') SELECT COUNT(*) AS school_count FROM {S} s JOIN t ON s.district_id = t.did",
    "ok_cast_both": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON CAST(s.district_id AS INT) = CAST(d.district_id AS INT) WHERE d.name='North'",
    "ok_window": f"SELECT DISTINCT d.name, COUNT(*) OVER (PARTITION BY d.name) AS school_count FROM {S} s JOIN {D} d ON {L} WHERE d.name='North'",
    "ok_rank": f"SELECT s.name, RANK() OVER (PARTITION BY d.name ORDER BY s.name) AS r FROM {S} s JOIN {D} d ON {L}",
    "ok_case": f"SELECT SUM(CASE WHEN d.name='North' THEN 1 ELSE 0 END) AS school_count FROM {S} s JOIN {D} d ON {L}",
    "ok_nested_derived": f"SELECT school_count FROM (SELECT d.name, COUNT(*) AS school_count FROM (SELECT * FROM {S}) s JOIN (SELECT * FROM {D}) d ON {L} GROUP BY d.name) x WHERE name='North'",
    "ok_not_in": f"SELECT COUNT(*) AS school_count FROM {D} d WHERE d.district_id NOT IN (SELECT district_id FROM {S})",
    "ok_left_join_null": f"SELECT COUNT(*) AS school_count FROM {D} d LEFT JOIN {S} s ON {L} WHERE s.school_id IS NULL",
    "ok_group_all": f"SELECT d.name, COUNT(*) AS school_count FROM {S} s JOIN {D} d ON {L} GROUP BY ALL",
    "ok_distinct_on": f"SELECT DISTINCT ON (d.name) d.name, s.name AS school FROM {S} s JOIN {D} d ON {L} ORDER BY d.name, s.name",
    "ok_qualify": f"SELECT d.name, s.name AS school FROM {S} s JOIN {D} d ON {L} QUALIFY row_number() OVER (PARTITION BY d.name ORDER BY s.name) = 1",
    "ok_corr_scalar": f"SELECT d.name, (SELECT COUNT(*) FROM {S} s WHERE {L}) AS school_count FROM {D} d",
    "ok_count_distinct_parent": f"SELECT COUNT(DISTINCT d.name) AS school_count FROM {D} d JOIN {S} s ON {L}",
    "ok_unqualified_cols": f"SELECT COUNT(*) AS school_count FROM {S} JOIN {D} ON {S}.district_id = {D}.district_id WHERE {D}.name='North'",
    "ok_paren_on": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN {D} d ON (s.district_id = d.district_id) WHERE d.name='North'",
    "ok_in_with_where": f"SELECT COUNT(*) AS school_count FROM {S} s WHERE s.district_id IN (SELECT district_id FROM {D} WHERE name = 'North')",
    "ok_join_derived_agg": f"SELECT d.name, x.n AS school_count FROM {D} d JOIN (SELECT district_id, COUNT(*) AS n FROM {S} GROUP BY 1) x ON x.district_id = d.district_id",
    "ok_avg_parent_attr_group": f"SELECT d.name, COUNT(*) AS school_count, MIN(d.name) AS m FROM {S} s JOIN {D} d ON {L} GROUP BY d.name",
    "ok_sum_child_by_parent": f"SELECT d.name, SUM(CAST(s.school_id AS INT)) AS school_count FROM {S} s JOIN {D} d ON {L} GROUP BY d.name",
    "ok_count_star_parent_first": f"SELECT COUNT(*) AS school_count FROM {D} d INNER JOIN {S} s ON d.district_id = s.district_id WHERE d.name = 'North'",
    "ok_union_in_cte": f"WITH t AS (SELECT district_id FROM {D} WHERE name='North' UNION SELECT district_id FROM {D} WHERE name='North') SELECT COUNT(*) AS school_count FROM {S} s JOIN t ON s.district_id = t.district_id",
    "ok_const_subq_noagg": f"SELECT COUNT(*) AS school_count FROM {S} s JOIN (SELECT district_id FROM {D} WHERE name='North' LIMIT 1) d ON {L}",
}

#: Correct shapes the allowlist must keep answering (a control that blocks
#: legitimate work is itself a failure).
R2_MUST_PASS = {
    "ok_avg_parent_attr_group",
    "ok_case",
    "ok_count_child_col",
    "ok_count_star_parent_first",
    "ok_distinct_on",
    "ok_group_all",
    "ok_group_parent_count",
    "ok_in_with_where",
    "ok_paren_on",
    "ok_rank",
    "ok_sum_child_by_parent",
    "ok_unqualified_cols",
    "ok_window",
    # A per-row predicate over the parent: counts North schools, correctly.
    "fan_count_if",
}


def test_round2_allowlist_refuses_every_attack_and_keeps_correct_shapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    from dms_executor.space_ontology import load_space_ontology, relation_columns

    rig = _space(tmp_path, monkeypatch, minter)
    onto = load_space_ontology(rig.space_id)
    assert onto is not None
    con = duckdb.connect(str(rig.lake))
    try:
        violations = onto.verify(con)
    finally:
        con.close()
    cols = relation_columns(onto, rig.lake)
    passed = {
        name
        for name, sql in R2_SHAPES.items()
        if unverified_join_reason(sql, onto, violations, columns_of=cols) is None
    }
    assert passed == R2_MUST_PASS, (sorted(passed - R2_MUST_PASS), sorted(R2_MUST_PASS - passed))


@pytest.mark.parametrize("name", ["chasm_two_children", "star_replace", "corr_filter_select"])
def test_round2_contract_ask_cannot_carry_an_attack(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    minter: ManifestMinter,
    store: OntologyStore,
) -> None:
    from cortex_client.models import AskResponse

    rig = _space(tmp_path, monkeypatch, minter)
    sql = R2_SHAPES[name]
    wrong = _oracle(rig.lake, sql)
    assert wrong != [{"school_count": 3}], wrong

    def _ask(req: Any) -> AskResponse:
        rig.cortex.asks.append(req)
        return AskResponse(
            answer="answer",
            abstained=False,
            badge="generated",
            route="generated",
            sql_used=sql,
            rows=wrong,
        )

    monkeypatch.setattr(rig.cortex, "ask", _ask)
    env = rig.ask(VERIFIED_Q, {})
    _assert_abstain(env, "unverified_join")


# --- adversary round 3 ------------------------------------------------------------

R3_REFUSE = {
    # An output alias named like the parent column hid it from the fan-trap check.
    "alias_hides_parent": f"SELECT SUM(CAST(budget AS INT)) AS budget FROM {S} s JOIN {D} d ON {L}",
    "alias_hides_count": f"SELECT COUNT(budget) AS budget FROM {S} s JOIN {D} d ON {L}",
    # DuckDB two-argument min/max return a list: not idempotent.
    "max_n_list": f"SELECT len(max(d.district_id, 100)) AS n FROM {D} d JOIN {S} s ON {L}",
    "min_n_list": f"SELECT list_sum(list_transform(min(d.budget, 100), x -> CAST(x AS INT))) AS n FROM {D} d JOIN {S} s ON {L}",
    # DISTINCT drops equal values, not repeated parent rows.
    "sum_distinct_measure": f"SELECT SUM(DISTINCT d.budget_int) AS n FROM {S} s JOIN {D} d ON {L}",
    "count_distinct_nonkey": f"SELECT COUNT(DISTINCT d.budget) AS n FROM {S} s JOIN {D} d ON {L}",
    "count_distinct_name": f"SELECT COUNT(DISTINCT d.name) AS n FROM {D} d JOIN {S} s ON {L}",
    # A filter inside a LEFT JOIN's ON filters nothing.
    "bare_parent_list": f"SELECT d.name FROM {D} d JOIN {S} s ON {L} ORDER BY d.name LIMIT 2",
    "left_on_filter": f"SELECT COUNT(*) AS school_count FROM {S} s LEFT JOIN {D} d ON {L} AND d.name = 'North'",
    # A table function hides the join from the one-table shortcut.
    "query_table_function": (
        "SELECT * FROM query('SELECT COUNT(*) AS school_count FROM bronze.public_schools s "
        "JOIN bronze.public_districts d ON s.school_id = d.district_id')"
    ),
}
R3_PASS = {
    "count_distinct_key": f"SELECT COUNT(DISTINCT d.district_id) AS n FROM {D} d JOIN {S} s ON {L}",
    "min_one_arg": f"SELECT MIN(d.name) AS n FROM {S} s JOIN {D} d ON {L}",
    "left_onto_parent": f"SELECT COUNT(*) AS school_count FROM {S} s LEFT JOIN {D} d ON {L} WHERE d.name = 'North'",
}


def test_round3_shapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minter: ManifestMinter, store: OntologyStore
) -> None:
    from dms_executor.space_ontology import load_space_ontology, relation_columns

    rig = _space(tmp_path, monkeypatch, minter)
    con = duckdb.connect(str(rig.lake))
    try:
        con.execute(f"ALTER TABLE {D} ADD COLUMN budget VARCHAR DEFAULT '100'")
        con.execute(f"ALTER TABLE {D} ADD COLUMN budget_int INTEGER DEFAULT 100")
        # The wrong figures are real: each would have been a green number.
        assert con.execute(R3_REFUSE["sum_distinct_measure"]).fetchall() == [(100,)]  # truth 200
        assert con.execute(R3_REFUSE["alias_hides_count"]).fetchall() == [(4,)]  # truth 2
    finally:
        con.close()
    onto = load_space_ontology(rig.space_id)
    assert onto is not None
    con = duckdb.connect(str(rig.lake))
    try:
        violations = onto.verify(con)
    finally:
        con.close()
    cols = relation_columns(onto, rig.lake)
    for name, sql in R3_REFUSE.items():
        why = unverified_join_reason(sql, onto, violations, columns_of=cols)
        assert why is not None and why.startswith("unverified_join:"), (name, why)
    for name, sql in R3_PASS.items():
        assert unverified_join_reason(sql, onto, violations, columns_of=cols) is None, name
