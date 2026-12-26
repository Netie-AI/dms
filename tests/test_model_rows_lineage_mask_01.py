"""PII-LINEAGE-02: masking follows the source column, not the output name.

``run_gated_sql`` is the one door for caller SQL whose rows reach a model
(workflows recommend, board deck) or a skill run. An alias, an expression, a
CTE, or a UNION must not carry a personal column out. What cannot be traced is
masked. The payload assertions read the exact body the model receives.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import verified_queries as vq

NAMES = ("Siti Aminah Binti Rahman", "Lim Wei Ming")
PHONES = ("012-3456789", "013-9988776")
SECRETS = (*NAMES, *PHONES, "Siti", "SITI", "Aminah", "AMINAH", "3456789", "1990")

CARRIES = [
    "SELECT customer_name AS who, spend FROM customers",
    "SELECT upper(customer_name) AS label FROM customers",
    "SELECT upper(customer_name) FROM customers",
    "SELECT substr(customer_name, 1, 6) AS tag FROM customers",
    "SELECT CAST(replace(phone, '-', '') AS BIGINT) AS n FROM customers",
    "SELECT year(date_of_birth) AS y FROM customers",
    "SELECT string_agg(customer_name, ', ') AS summary FROM customers",
    "WITH t AS (SELECT customer_name AS a FROM customers) SELECT a AS city FROM t",
    "SELECT q.x AS y FROM (SELECT phone AS x FROM customers) q",
    "SELECT 'n/a' AS v UNION ALL SELECT customer_name FROM customers",
    "SELECT (SELECT max(customer_name) FROM customers) AS top FROM customers",
    "SELECT CASE WHEN spend > 0 THEN customer_name ELSE 'x' END AS v FROM customers",
    "SELECT c AS whole FROM customers c",
    "SELECT to_json(c) AS doc FROM customers c",
    "SELECT COLUMNS('.*name') FROM customers",
    "SELECT * FROM customers",
]


@pytest.fixture()
def warehouse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "w.duckdb"
    con = duckdb.connect(str(db))
    con.execute(
        "create table customers(customer_name varchar, phone varchar,"
        " date_of_birth date, region varchar, spend int)"
    )
    con.execute(
        "insert into customers values (?,?,DATE '1990-04-01','North',500),"
        " (?,?,DATE '1990-11-23','South',300)",
        [NAMES[0], PHONES[0], NAMES[1], PHONES[1]],
    )
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda space_id, wh: {"customers"})
    return db


def _run(db: Path, sql: str) -> list[dict[str, Any]]:
    return vq.run_gated_sql(sql=sql, space_id="sp", path=db, dialect="duckdb")["rows"]


@pytest.mark.parametrize("sql", CARRIES)
def test_no_personal_value_survives_an_alias_or_expression(warehouse: Path, sql: str) -> None:
    try:
        rows = _run(warehouse, sql)
    except ValueError:
        return  # refused: nothing is sent anywhere
    blob = json.dumps(rows, default=str)
    assert rows
    for secret in SECRETS:
        assert secret not in blob, (sql, rows)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "SELECT region AS area, sum(spend) AS total FROM customers GROUP BY 1 ORDER BY 1",
            [{"area": "North", "total": 500}, {"area": "South", "total": 300}],
        ),
        ("SELECT count(customer_name) AS n FROM customers", [{"n": 2}]),
        ("SELECT count(*) FROM customers", [{"count_star()": 2}]),
        (
            "WITH t AS (SELECT region, spend FROM customers) SELECT max(spend) AS m FROM t",
            [{"m": 500}],
        ),
    ],
)
def test_proven_non_personal_outputs_stay_readable(
    warehouse: Path, sql: str, expected: list[dict[str, Any]]
) -> None:
    assert _run(warehouse, sql) == expected


ALIASED = (
    "SELECT customer_name AS who, upper(customer_name) AS label,"
    " year(date_of_birth) AS y, spend FROM customers"
)


def _capture(monkeypatch: pytest.MonkeyPatch, warehouse: Path, sent: list[str]) -> Any:
    from cortex_client import ComplianceDecision
    from dms_api import settings as settings_mod
    from dms_api.app import create_app
    from dms_api.routes import studio_workflows as sw
    from dms_core import ov_chat
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_STUDIO_WORKFLOWS", "1")
    monkeypatch.setenv("DMS_LLM_DIRECT", "1")
    settings_mod.get_settings.cache_clear()
    monkeypatch.setattr(
        sw, "run_gated_sql", lambda space_id, sql: {"rows": _run(warehouse, sql)}
    )
    monkeypatch.setattr(
        sw,
        "compliance_gate",
        lambda **kw: ComplianceDecision(allowed=True, reason="t", action=kw["action"]),
    )
    monkeypatch.setattr(sw, "guard_feature", lambda *a: None)

    def fake(body: dict[str, Any], **_: Any) -> dict[str, Any]:
        sent.append(json.dumps(body, default=str))
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(ov_chat, "post_chat", fake)
    return TestClient(create_app())


def _assert_masked(sent: list[str]) -> None:
    assert sent, "the model was never called"
    blob = "\n".join(sent)
    assert "DMSMASK_name" in blob
    for secret in SECRETS:
        assert secret not in blob


def test_recommend_sends_the_model_no_personal_value(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    client = _capture(monkeypatch, warehouse, sent)
    got = client.post(
        "/v1/studio/workflows/recommend",
        json={"space_id": "sp", "question": "who to target?", "verified_sql": ALIASED},
    )
    assert got.status_code == 200, got.text
    _assert_masked(sent)
    for secret in SECRETS:
        assert secret not in got.text


def test_board_deck_sends_the_model_no_personal_value(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    client = _capture(monkeypatch, warehouse, sent)
    got = client.post(
        "/v1/studio/create/docs/runs",
        json={
            "space_id": "sp",
            "answers": [{"question": "who", "text": "see rows", "sql": ALIASED}],
            "generate": True,
        },
    )
    assert got.status_code == 200, got.text
    _assert_masked(sent)
    for secret in SECRETS:
        assert secret not in got.text


def test_skill_run_returns_and_sends_no_personal_value(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_core.skills import runner

    monkeypatch.setenv("DMS_SKILL_RUNNER_LOG_DIR", str(tmp_path / "runs"))
    seen: list[str] = []

    def chat(prompt: str) -> str:
        seen.append(prompt)
        return json.dumps({"answer_markdown": "See rows.", "verified_sql": [ALIASED]})

    returned: list[dict[str, Any]] = []

    def execute(sql: str, space_id: str) -> dict[str, Any]:
        returned.extend(_run(warehouse, sql))
        return {"ok": True, "rows": returned}

    skill = runner.SkillRecord(
        pack_id="p", skill_id="s", name="s", description="d", instructions_markdown="list them"
    )
    monkeypatch.setattr(runner, "get_skill", lambda pack_id, skill_id: skill)
    result = runner.run_skill(
        pack_id="p", skill_id="s", space_id="sp", chat=chat, execute=execute
    )
    blob = json.dumps(result.as_dict(), default=str) + "\n".join(seen)
    assert "DMSMASK_name" in json.dumps(returned, default=str)
    blob += json.dumps(returned, default=str)
    for secret in SECRETS:
        assert secret not in blob


# ---- uploaded files: every table of theirs is "bronze.<name>" ----------------------------------
def _in_bronze(db: Path, monkeypatch: pytest.MonkeyPatch, *more: str) -> None:
    con = duckdb.connect(str(db))
    con.execute("create schema bronze")
    con.execute("create table bronze.customers as select * from customers")
    con.execute("create table bronze.staff(staff_name varchar, team varchar, basic_salary int)")
    con.execute("insert into bronze.staff values (?, 'A', 4100), (?, 'B', 5200)", list(NAMES))
    for statement in more:
        con.execute(statement)
    con.close()
    names = {"bronze.customers", "bronze.staff", *(["raw.customers"] if more else [])}
    monkeypatch.setattr(vq, "_grantable", lambda space_id, wh: names)


@pytest.mark.parametrize("sql", CARRIES)
def test_no_personal_value_of_an_uploaded_file_survives(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    _in_bronze(warehouse, monkeypatch)
    try:
        rows = _run(warehouse, sql.replace("FROM customers", "FROM bronze.customers"))
    except ValueError:
        return
    sent = json.dumps(rows, default=str)
    assert not [s for s in SECRETS if s in sent]


def test_plain_figures_of_an_uploaded_file_are_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "files.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create schema bronze")
    con.execute("create table bronze.orders(region varchar, customer_name varchar, spend int)")
    rows = "('North', ?, 500), ('South', ?, 300)"
    con.execute(f"insert into bronze.orders values {rows}", list(NAMES))
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda space_id, wh: {"bronze.orders"})
    hidden = json.dumps(_run(db, "SELECT customer_name AS who, spend FROM bronze.orders"))
    assert not [s for s in SECRETS if s in hidden]
    sql = "SELECT region, sum(spend) AS spend FROM bronze.orders GROUP BY 1 ORDER BY 2 DESC"
    assert [(r["region"], int(r["spend"])) for r in _run(db, sql)] == [
        ("North", 500),
        ("South", 300),
    ]


def test_one_persons_pay_of_an_uploaded_file_stays_hidden(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _in_bronze(warehouse, monkeypatch)
    rows = _run(warehouse, "SELECT team, max(basic_salary) AS top FROM bronze.staff GROUP BY 1")
    sent = json.dumps(rows, default=str)
    assert "4100" not in sent and "5200" not in sent


def test_two_tables_with_one_last_name_stay_masked(
    warehouse: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "create table raw.customers(region varchar, spend int)"
    _in_bronze(warehouse, monkeypatch, "create schema raw", other)
    rows = _run(warehouse, "SELECT customer_name AS who, spend FROM bronze.customers")
    sent = json.dumps(rows, default=str)
    assert not [s for s in SECRETS if s in sent]


def test_a_date_of_business_is_readable_and_a_birthday_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "files.duckdb"
    con = duckdb.connect(str(db))
    con.execute("create schema bronze")
    con.execute("create table bronze.invoices(issued_on date, dob date, total int)")
    con.execute("insert into bronze.invoices values (DATE '2026-02-03', DATE '1990-04-01', 7)")
    con.execute("create table bronze.staff(staff_name varchar, seen_on date)")
    con.execute("insert into bronze.staff values (?, DATE '1990-11-23')", [NAMES[0]])
    con.close()
    monkeypatch.setattr(vq, "_grantable", lambda s, w: {"bronze.invoices", "bronze.staff"})
    quarter = "SELECT 'Q' || quarter(issued_on) AS quarter, sum(total) AS s FROM bronze.invoices"
    assert _run(db, f"{quarter} GROUP BY 1")[0]["quarter"] == "Q1"
    born = _run(db, "SELECT year(dob) AS y, dob AS d FROM bronze.invoices")
    seen = _run(db, "SELECT seen_on AS d FROM bronze.staff")
    assert "1990" not in json.dumps([born, seen], default=str)
