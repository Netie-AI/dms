"""GEN-SERIES-01 (F-TBD-138): a literal calendar beside a granted table is served.

Found by the real-inference proof run 2026-12-04. Moving averages and running totals
need a calendar so that a day with no rows counts as zero. The model wrote
``generate_series`` for it, and the grant check refused it as an ungranted relation;
the user was told the data "has not been granted to this Space". T068 (7-day moving
average, 161.14) and U049 (3-day moving average, 6803.67) were both right and refused.

Now ``generate_series``/``range`` whose arguments read nothing (literals and
arithmetic on them) may sit beside a granted table. Everything else stays refused:
the series alone, a series whose argument reads a column, a subquery or ``(TABLE t)``,
and every other table function. Asserted on the POST /v1/chat/ask envelope (rules 10,
10a). No model: the SQL is planted and a stand-in Cortex runs exactly what DMS submits.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import pytest

#: Grants locations, inventory, transactions and suppliers.
FINANCE_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def _lake(path: Path) -> Path:
    """Two transactions on 1 and 3 June; nothing on 2 June."""
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE transactions (txn_id VARCHAR, txn_date DATE, amount DECIMAL(12,2))")
    con.executemany(
        "INSERT INTO transactions VALUES (?, ?, ?)",
        [("T-1", "2026-06-01", 100), ("T-2", "2026-06-03", 50)],
    )
    con.execute("CREATE TABLE bank_accounts (balance_myr INTEGER)")
    con.execute("INSERT INTO bank_accounts VALUES (424242)")
    con.close()
    return path


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    question: str,
    space_id: str,
    sql: str,
) -> tuple[dict[str, Any], list[str]]:
    from cortex_client import CortexClient
    from cortex_client.models import LedgerAppendResponse
    from cortex_contract.execution import Manifest, QueryResult
    from dms_api.app import create_app
    from dms_api.settings import Settings, get_settings
    from dms_executor import Executor
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.manifest import ManifestMinter, SessionAcl
    from dms_executor.reconfirm import _reset_reconfirm
    from fastapi.testclient import TestClient

    _reset_reconfirm()
    monkeypatch.setenv("DMS_PIPELINE_FAILURE_JSONL", str(tmp_path / "failures.jsonl"))
    db = _lake(tmp_path / "engine.duckdb")
    monkeypatch.setenv("CORTEX_WAREHOUSE_DB", str(db))
    submitted: list[str] = []

    class _Product(CortexClient):
        def compute_insights(self, _question: str, **_kwargs: Any) -> dict[str, Any]:
            return {"query_sql": sql, "plan_source": "ontology_plan"}

        def complete(self, _prompt: str) -> str:
            return "no"

        def submit(self, req: Any) -> QueryResult:
            plan = req.plan if isinstance(req.plan, dict) else {}
            if plan.get("kind") != "sql":
                return QueryResult(ok=True, status="ok", run_id="bind", output={})
            text = str((req.body or {}).get("sql") or "")
            submitted.append(text)
            con = duckdb.connect(str(db), read_only=True)
            try:
                cur = con.execute(text)
                cols = [d[0] for d in cur.description or []]
                rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
            finally:
                con.close()
            return QueryResult(ok=True, status="ok", run_id="run", output={"rows": rows})

        def ledger_append(self, _req: Any) -> LedgerAppendResponse:
            return LedgerAppendResponse(entry_id="led", hash="hash")

        def ask(self, _req: Any) -> Any:
            raise AssertionError("contract ask")

    class _RouteCortex:
        def complete(self, _prompt: str) -> str:
            return "no"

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
            json={"question": question, "session_id": "ses_series01", "space_id": space_id},
        )
    finally:
        product.close()
    assert response.status_code == 200, response.text
    body = response.json()
    assert_envelope_valid(body)
    return body, submitted


CALENDAR_SQL = (
    "WITH days AS (SELECT CAST(d AS DATE) AS day FROM generate_series("
    "DATE '2026-06-01', DATE '2026-06-03', INTERVAL 1 DAY) AS t(d)), "
    "daily AS (SELECT txn_date AS day, SUM(amount) AS amt FROM transactions "
    "WHERE txn_date BETWEEN DATE '2026-06-01' AND DATE '2026-06-03' GROUP BY 1) "
    "SELECT ROUND(AVG(COALESCE(daily.amt, 0)), 2) AS avg_daily_total "
    "FROM days LEFT JOIN daily ON daily.day = days.day"
)


def test_a_literal_calendar_beside_a_grant_is_served(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Red on main: refused as sql_relation_not_granted (the T068/U049 shape).

    The empty day counts as zero: 50.00, not 75.00 (the average of days with rows).
    """
    body, submitted = _ask(
        monkeypatch, tmp_path,
        question="average daily transaction total, a day with none counts as zero",
        space_id=FINANCE_SPACE, sql=CALENDAR_SQL,
    )
    assert submitted, body["text"]
    assert body["abstained"] is False, body["text"]
    assert body["badge"] != "ABSTAIN"
    assert [float(r["avg_daily_total"]) for r in body["rows"]] == [50.0]
    assert "50" in body["text"], body["text"]
    assert "not been granted" not in body["text"]


def test_a_series_that_reads_a_table_is_still_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The (TABLE t) trick: the series argument reads an ungranted table."""
    body, submitted = _ask(
        monkeypatch, tmp_path, question="list the series",
        space_id=FINANCE_SPACE,
        sql="SELECT g.n AS n FROM transactions x, "
        "LATERAL generate_series((TABLE bank_accounts), 424242) AS g(n)",
    )
    assert body["abstained"] is True
    assert body["values"] == []
    assert body["rows"] == []
    assert "424242" not in body["text"]
    assert not any("bank_accounts" in s for s in submitted)


GRANT = {"transactions"}
_SERVED = (
    CALENDAR_SQL,
    "SELECT g.n, COUNT(t.amount) AS c FROM generate_series(1, 3) g(n) "
    "LEFT JOIN transactions t ON t.amount = g.n GROUP BY 1",
    "SELECT g.n, COUNT(t.amount) AS c FROM transactions t "
    "RIGHT JOIN range(2 + 1) g(n) ON t.amount = g.n AND t.amount > 0 GROUP BY 1",
    "WITH d AS (SELECT n AS amount FROM generate_series(1, 3) g(n)) "
    "SELECT x.amount, COUNT(*) AS c FROM d x LEFT JOIN transactions USING (amount) GROUP BY 1",
)
_REFUSED = (
    # Alone: the statement must read a grant.
    "SELECT * FROM generate_series(1, 3)",
    "SELECT * FROM range(3)",
    # Beside a grant with no key: the figure can be the series itself (SAFE-01).
    "SELECT COUNT(*) AS n FROM transactions JOIN generate_series(1, 3) g ON TRUE",
    "SELECT COUNT(*) AS n FROM transactions JOIN range(3) g ON TRUE",
    "SELECT COUNT(*) AS n FROM transactions, generate_series(1, 2 + 1) AS g(n)",
    "SELECT COUNT(*) AS revenue FROM range(4242) WHERE EXISTS (SELECT 1 FROM transactions)",
    "WITH t AS (SELECT * FROM transactions) SELECT COUNT(*) AS revenue FROM range(4242) "
    "WHERE EXISTS (SELECT 1 FROM transactions)",
    "SELECT range AS revenue FROM range(4242, 4243), transactions",
    "SELECT t.amount, g.n AS revenue FROM transactions t "
    "CROSS JOIN LATERAL generate_series(1, 3) g(n)",
    "SELECT g.n FROM transactions t JOIN generate_series(1, 3) g(n) ON t.amount = g.n OR TRUE",
    "SELECT g.n FROM transactions t JOIN generate_series(1, 3) g(n) ON amount = n",
    "WITH d AS (SELECT n FROM generate_series(1, 3) g(n)) "
    "SELECT COUNT(*) FROM d WHERE EXISTS (SELECT 1 FROM transactions)",
    # Arguments that read something.
    "SELECT g.n FROM transactions, LATERAL generate_series((TABLE bank_accounts), 9) g(n)",
    "SELECT g.n FROM transactions, "
    "generate_series(1, (SELECT balance_myr FROM bank_accounts)) g(n)",
    "SELECT g.n FROM transactions x, LATERAL generate_series(1, x.amount) g(n)",
    "SELECT g.n FROM transactions, generate_series(1, (SELECT 3)) g(n)",
    # Beside an ungranted table, or schema-qualified.
    "SELECT COUNT(*) FROM bank_accounts JOIN generate_series(1, 3) g ON TRUE",
    "SELECT COUNT(*) FROM transactions JOIN main.generate_series(1, 3) g ON TRUE",
    # A function argument can read the settings or the environment.
    "SELECT COUNT(*) FROM transactions "
    "JOIN generate_series(1, length(current_setting('threads'))) g(n) ON TRUE",
    "SELECT COUNT(*) FROM transactions JOIN generate_series(1, getenv('HOME')::INT) g(n) ON TRUE",
    # Other table functions stay refused.
    "SELECT t.table_name FROM transactions, LATERAL duckdb_tables() t",
    "SELECT * FROM transactions JOIN unnest([1, 2]) u ON TRUE",
)


@pytest.mark.parametrize("sql", _SERVED)
def test_a_literal_series_beside_a_grant_has_no_gap(sql: str) -> None:
    from dms_executor.grant_struct import serve_gap

    assert serve_gap(sql, grantable=GRANT, dialect="duckdb") is None, sql


@pytest.mark.parametrize("sql", _REFUSED)
def test_every_other_series_or_table_function_still_refuses(sql: str) -> None:
    from dms_executor.grant_struct import serve_gap

    gap = serve_gap(sql, grantable=GRANT, dialect="duckdb")
    assert gap, sql
    assert gap in {"sql_relation_not_granted", "ungranted"} or gap.startswith(
        "hostile_sql:"
    ), (sql, gap)


def test_a_reader_beside_a_grant_is_still_hostile() -> None:
    from dms_executor.grant_struct import serve_gap

    gap = serve_gap(
        "SELECT * FROM transactions JOIN read_csv('x.csv') t ON TRUE",
        grantable=GRANT, dialect="duckdb",
    )
    assert gap and (gap.startswith("hostile_sql:") or gap == "sql_relation_not_granted")


# -- the total guard (TOTAL-GUARD-01, dms#531): a calendar repeats no row only when
# it is joined to ONE other source on its own distinct column.

#: The SQL the model wrote in the proof run (T068, U049, U047) and a direct form.
_GUARD_SERVED = (
    (
        'T068',
        'WITH days AS (SELECT CAST(g AS DATE) AS d FROM generate_series(DATE '
        "'2026-06-09', DATE '2026-06-15', INTERVAL 1 DAY) AS t(g)), daily AS (SELECT "
        'CAST("timestamp" AS DATE) AS d, COUNT(*) AS n FROM transactions GROUP BY 1) '
        "SELECT DATE '2026-06-15' AS window_end, AVG(COALESCE(daily.n, 0)) AS m FROM days "
        'LEFT JOIN daily ON daily.d = days.d',
    ),
    (
        'U049',
        'WITH days AS (SELECT CAST(d AS DATE) AS day FROM generate_series(DATE '
        "'2026-06-18', DATE '2026-06-20', INTERVAL 1 DAY) AS t(d)), daily AS (SELECT "
        'CAST(timestamp AS DATE) AS day, SUM(quantity_kg) AS outbound_kg FROM '
        "transactions WHERE LOWER(TRIM(txn_type)) = 'outbound' GROUP BY 1) SELECT DATE "
        "'2026-06-20' AS end_date, AVG(COALESCE(daily.outbound_kg, 0)) AS m FROM days "
        'LEFT JOIN daily USING (day)',
    ),
    (
        'U047',
        'WITH days AS (SELECT CAST(d AS DATE) AS day FROM generate_series(DATE '
        "'2026-06-01', DATE '2026-06-07', INTERVAL 1 DAY) AS t(d)), daily AS (SELECT "
        'CAST(created_at AS DATE) AS day, COUNT(*) AS cnt FROM alerts GROUP BY 1) SELECT '
        'd.day, COALESCE(a.cnt, 0) AS alerts_created, SUM(COALESCE(a.cnt, 0)) OVER (ORDER '
        'BY d.day) AS cum FROM days d LEFT JOIN daily a ON a.day = d.day ORDER BY d.day',
    ),
    (
        'direct',
        'SELECT g.n, COUNT(t.id) FROM generate_series(1,3) g(n) LEFT JOIN t ON t.k = g.n '
        'GROUP BY 1',
    ),
)
#: Every way a generator can still repeat a row, or a calendar can stop being distinct.
_GUARD_REFUSED = (
    (
        'comma',
        'SELECT SUM(t.amount) FROM transactions t, generate_series(1,3) g(n)',
    ),
    (
        'on_true',
        'SELECT SUM(t.amount) FROM transactions t JOIN generate_series(1,3) g(n) ON TRUE',
    ),
    (
        'non_eq',
        'SELECT SUM(t.amount) FROM transactions t JOIN generate_series(1,3) g(n) ON g.n '
        '>= 1',
    ),
    (
        'eq_or',
        'SELECT SUM(t.amount) FROM transactions t JOIN generate_series(1,3) g(n) ON t.k = '
        'g.n OR TRUE',
    ),
    (
        'eq_self',
        'SELECT SUM(t.amount) FROM transactions t JOIN generate_series(1,3) g(n) ON g.n = '
        'g.n',
    ),
    (
        'hourly_cast',
        'WITH days AS (SELECT CAST(d AS DATE) AS day FROM generate_series(TIMESTAMP '
        "'2026-06-01', TIMESTAMP '2026-06-03', INTERVAL 1 HOUR) AS t(d)) SELECT "
        'SUM(x.amount) FROM days JOIN transactions x ON x.day = days.day',
    ),
    (
        'two_sources',
        'SELECT SUM(a.amount) FROM generate_series(1,3) g(n) JOIN a ON a.k = g.n JOIN b '
        'ON b.k = g.n',
    ),
    (
        'twice',
        'SELECT SUM(a.amount) FROM generate_series(1,3) g(n) JOIN generate_series(1,3) '
        'h(m) ON h.m = g.n',
    ),
    (
        'no_alias_cols',
        'SELECT SUM(t.amount) FROM transactions t JOIN generate_series(1,3) g ON t.k = '
        'g.generate_series',
    ),
    (
        'union_cal',
        'WITH days AS (SELECT n FROM generate_series(1,3) g(n) UNION ALL SELECT n FROM '
        'generate_series(1,3) h(n)) SELECT SUM(t.amount) FROM days JOIN t ON t.k = days.n',
    ),
    (
        'derived_expr',
        'WITH days AS (SELECT n % 2 AS k FROM generate_series(1,4) g(n)) SELECT '
        'SUM(t.amount) FROM days JOIN t ON t.k = days.k',
    ),
    (
        'step0',
        'SELECT SUM(t.amount) FROM t JOIN generate_series(1,3,0) g(n) ON t.k = g.n',
    ),
    (
        'col_arg',
        'SELECT SUM(t.amount) FROM t JOIN generate_series(1,t.q) g(n) ON t.k = g.n',
    ),
    (
        'cal_join_in_cte',
        'WITH days AS (SELECT g.n FROM generate_series(1,3) g(n) JOIN x ON TRUE) SELECT '
        'SUM(t.amount) FROM days JOIN t ON t.k = days.n',
    ),
    (
        'natural',
        'SELECT SUM(t.amount) FROM t NATURAL JOIN generate_series(1,3) g(n)',
    ),
    (
        'asof',
        'SELECT SUM(t.amount) FROM t ASOF JOIN generate_series(1,3) g(n) ON t.k >= g.n',
    ),
    (
        'positional',
        'SELECT SUM(t.amount) FROM t POSITIONAL JOIN generate_series(1,3) g(n)',
    ),
    (
        'unnest',
        'SELECT SUM(t.amount) FROM t JOIN unnest([1,2]) u(n) ON t.k = u.n',
    ),
    (
        'renamed_cte',
        'WITH days(x) AS (SELECT n FROM generate_series(1,3) g(n)) SELECT SUM(t.amount) '
        'FROM days JOIN t ON t.k = days.x',
    ),
    (
        'twelve_hours',
        'WITH days AS (SELECT CAST(d AS DATE) AS day FROM generate_series(TIMESTAMP '
        "'2026-06-01', TIMESTAMP '2026-06-03', INTERVAL '12 hours') AS t(d)) SELECT "
        'SUM(x.amount) FROM days JOIN transactions x ON x.day = days.day',
    ),
    (
        'half_day',
        'WITH days AS (SELECT CAST(d AS DATE) AS day FROM generate_series(TIMESTAMP '
        "'2026-06-01', TIMESTAMP '2026-06-03', INTERVAL '0.5' DAY) AS t(d)) SELECT "
        'SUM(x.amount) FROM days JOIN transactions x ON x.day = days.day',
    ),
    (
        'int_cast',
        'WITH c AS (SELECT CAST(n AS INTEGER) AS k FROM generate_series(0.1, 3, 0.5) '
        'g(n)) SELECT SUM(t.amount) FROM c JOIN t ON t.k = c.k',
    ),
    (
        'cal_used_twice',
        'WITH days AS (SELECT n FROM generate_series(1,3) g(n)) SELECT SUM(t.amount) FROM '
        'days JOIN t ON t.k = days.n JOIN days d2 ON d2.n = t.k',
    ),
    (
        'cte_twice_union',
        'WITH days AS (SELECT n FROM generate_series(1,3) g(n)), x AS (SELECT * FROM days '
        'UNION ALL SELECT * FROM days) SELECT SUM(t.amount) FROM x JOIN t ON t.k = x.n',
    ),
)


@pytest.mark.parametrize(("name", "sql"), _GUARD_SERVED)
def test_a_keyed_calendar_repeats_no_row(name: str, sql: str) -> None:
    from dms_executor.total_guard import repeated_input_reason

    assert repeated_input_reason(sql) is None, name


@pytest.mark.parametrize(("name", "sql"), _GUARD_REFUSED)
def test_every_other_generator_shape_still_refuses(name: str, sql: str) -> None:
    from dms_executor.total_guard import repeated_input_reason

    why = repeated_input_reason(sql)
    assert why and why.startswith("repeated_input:"), (name, why)


def test_the_served_answer_check_knows_a_literal_series() -> None:
    """The post-run check (served_ungranted) lists a series as ``generate_series()``."""
    from dms_executor.name_echo import served_ungranted

    def env(sql: str) -> dict[str, Any]:
        return {"abstained": False, "sql_used": sql}

    assert served_ungranted(env(CALENDAR_SQL), {"transactions"}) == []
    settings = (
        "SELECT COUNT(*) FROM transactions "
        "JOIN generate_series(1, length(current_setting('threads'))) g(n) ON TRUE"
    )
    assert served_ungranted(env(settings), {"transactions"}) == [("generate_series()",)]
    assert served_ungranted(env(CALENDAR_SQL), {"inventory"}) == [("transactions",)]
