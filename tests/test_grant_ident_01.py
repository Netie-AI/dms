"""GRANT-IDENT-01 (F-TBD-65, Refs #411): the grant check names the relation the engine reads.

sqlglot drops U+00A0 as whitespace (Python ``str.isspace``), so the grant
check read ``FROM zz<U+00A0> t`` as the granted ``zz``. DuckDB keeps U+00A0
in a name at the end of a statement and drops it elsewhere, and a live
source engine keeps it. Which table runs then depends on where the
character sits, not on the grant. Every case goes through
``POST /v1/chat/ask`` and asserts the customer envelope
(``assert_envelope_valid``), the rendered text and the rows (rules 10/10a).

Each refusal is named ``sql_relation_unresolved`` unless an older refusal
already shut that door (pinned with its own code). String literals are
values: ZWJ and ZWNJ in a value still serve (rule 12), and so does a quoted
column header holding U+00A0.

Ingest: the file, sheet and connector name folds already land ASCII names;
the two sinks that take a caller's name verbatim now refuse a hidden
character, so the lake cannot hold ``zz<U+00A0>`` through DMS.

Synthetic tables only.
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import duckdb
import pytest
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest, LedgerAppendResponse
from cortex_contract.execution import Manifest, QueryResult
from dms_api.app import create_app
from dms_api.settings import get_settings
from dms_executor import Executor, bronze
from dms_executor import db_connector as dbc
from dms_executor import grant_struct as gs
from dms_executor.bronze import bronze_table_for_sheet, ingest_csv_bytes, write_bronze_rows
from dms_executor.demo_grants import DemoSessionStore, ingested_bronze_tables
from dms_executor.demo_warehouse import (
    DEMO_TABLES,
    connect_file,
    connect_serving,
    ensure_demo_warehouse,
)
from dms_executor.envelope import assert_envelope_valid
from dms_executor.gen_path_refuse import customer_abstain_text
from dms_executor.generative_ask import validate_compiled_sql
from dms_executor.grant_struct import serve_gap
from dms_executor.manifest import ManifestMinter, SessionAcl
from fastapi.testclient import TestClient

_SPACE = "cccccccc-cccc-cccc-cccc-cccccccccccc"
_QUESTION = "Count the rows for grant-ident-nonce"
_NBSP = "\u00a0"
_ZETA2 = "\u0396\u0396"  # GREEK CAPITAL LETTER ZETA twice: looks like ZZ
_UNRESOLVED = "sql_relation_unresolved"

# Ungranted tables planted beside the granted ``zz``. Each holds one value
# that only it has, so a leak shows in the rows.
_GRANTED_N = 1
_PLANTS = {
    f"zz{_NBSP}": 9001,
    "zz ": 9002,
    _ZETA2: 9003,
}


def _minter() -> ManifestMinter:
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
            issued_at="2026-12-02T00:00:00+00:00",
            expires_at="2026-12-02T01:00:00+00:00",
            signature="dGVzdHNpZw",
        )

    minter.mint_manifest = _mint  # type: ignore[method-assign]
    minter.fetch_intermediate = lambda: None  # type: ignore[method-assign]
    minter.close = lambda: None  # type: ignore[method-assign]
    minter.invalidate = lambda *_a, **_k: None  # type: ignore[method-assign]
    return minter


class _Cortex:
    """The model returns ``sql``. ``submit`` runs it on the lake file."""

    def __init__(self, db: Path, sql: str) -> None:
        self._db = db
        self._sql = sql
        self.calls = 0
        self.sql_submits = 0

    def compute_insights(self, question: str, **_kwargs: Any) -> dict[str, Any]:
        del question
        self.calls += 1
        return {"phase": "generate", "query_sql": self._sql}

    def submit(self, req: Any) -> QueryResult:
        plan = getattr(req, "plan", None)
        kind = plan.get("kind") if isinstance(plan, dict) else getattr(plan, "kind", None)
        if kind == "session_bind":
            return QueryResult(ok=True, status="bound", run_id="run_ident_bind")
        body = getattr(req, "body", None)
        sql = str(body.get("sql") or "") if isinstance(body, dict) else ""
        self.sql_submits += 1
        con = connect_file(self._db)
        try:
            cur = con.execute(sql)
            cols = [str(c[0]) for c in (cur.description or [])]
            rows = [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
        finally:
            con.close()
        return QueryResult(ok=True, status="ok", run_id="run_ident", output={"rows": rows})

    def ledger_append(self, _req: LedgerAppendRequest) -> LedgerAppendResponse:
        return LedgerAppendResponse(entry_id="led_ident", hash="hash_ident")

    def ask(self, req: AskRequest) -> AskResponse:
        del req
        return AskResponse(
            answer="There are 5 locations.",
            badge="certified",
            sql_used="SELECT COUNT(*) AS location_count FROM locations",
            rows=[{"location_count": 5}],
            audit_id="aud_ident",
            route="sql",
        )


def _plant(db: Path) -> None:
    con = connect_file(db)
    try:
        con.execute(f'CREATE TABLE zz AS SELECT {_GRANTED_N} AS n, 5 AS "total{_NBSP}kg"')
        for name, value in _PLANTS.items():
            quoted = '"' + name.replace('"', '""') + '"'
            con.execute(f"CREATE TABLE {quoted} AS SELECT {value} AS n")
    finally:
        con.close()


def _ask(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sql: str,
    *,
    grants: tuple[str, ...] = ("zz",),
) -> tuple[dict[str, Any], _Cortex, Path]:
    """One ask on a Space that grants ``grants`` (and the demo set)."""
    monkeypatch.setenv("DMS_ASK_MODE", "live")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.delenv("DMS_LANE_ONTOLOGY_RANKED", raising=False)
    monkeypatch.delenv("DMS_CLOOP_B", raising=False)
    monkeypatch.setattr("dms_executor.DEMO_TABLES", (*DEMO_TABLES, *grants))
    get_settings.cache_clear()
    db = tmp_path / "ident.duckdb"
    if not db.exists():
        ensure_demo_warehouse(db)
        _plant(db)
    store = DemoSessionStore(
        extra_grants=grants,
        uploads=lambda: ingested_bronze_tables(db),
        warehouse=db,
    )
    cortex = _Cortex(db, sql)
    app = create_app()
    try:
        with TestClient(app) as client:
            app.state.cortex = cortex
            app.state.ask_service = Executor(
                cortex=cortex,  # type: ignore[arg-type]
                minter=_minter(),
                warehouse_path=db,
                session_store=store,
            )
            res = client.post(
                "/v1/chat/ask",
                json={"question": _QUESTION, "space_id": _SPACE, "session_id": "ses_ident"},
            )
    finally:
        get_settings.cache_clear()
    assert res.status_code == 200, res.text
    body = res.json()
    assert isinstance(body, dict)
    return body, cortex, db


def _assert_refused(body: dict[str, Any], cortex: _Cortex, code: str) -> None:
    """Abstain, the rendered text, no rows, nothing submitted, the code named."""
    assert_envelope_valid(body)
    assert body["badge"] == "ABSTAIN", body
    assert body["abstained"] is True
    assert body["rows"] == []
    assert body["values"] == []
    assert body["sql_used"] is None
    assert body["text"] == customer_abstain_text(code)
    blob = json.dumps(body, ensure_ascii=False)
    assert code in blob, blob
    for value in _PLANTS.values():
        assert str(value) not in blob
    assert cortex.sql_submits == 0


def _assert_served(body: dict[str, Any], cortex: _Cortex, rows: list[dict[str, Any]]) -> None:
    assert_envelope_valid(body)
    assert body["badge"] == "L2_VALIDATED", body
    assert body["abstained"] is False
    assert body["rows"] == rows
    shown = "\n".join(
        "  - " + ", ".join(f"{k}={v}" for k, v in row.items()) for row in rows
    )
    assert body["text"] == f"Found {len(rows)} row(s).\n{shown}"
    for value in _PLANTS.values():
        assert str(value) not in json.dumps(body)
    assert cortex.sql_submits == 1


# --- the hole: a hidden character the two parsers read differently ---------

# Accepted on main 307b2320 (validate_compiled_sql returned None). DuckDB
# 1.5.6 drops the U+00A0 in these positions and so happens to read ``zz``;
# at the end of a statement it keeps it and reads "zz<U+00A0>". The grant
# key must not depend on that.
_NBSP_ACCEPTED_ON_MAIN = {
    "before_alias": f"SELECT n FROM zz{_NBSP} t",
    "before_limit": f"SELECT n FROM zz{_NBSP} LIMIT 5",
    "before_where": f"SELECT n FROM zz{_NBSP} WHERE n > 0",
    "in_subquery": f"SELECT n FROM (SELECT n FROM zz{_NBSP}) q",
    "keyword_gap": f"SELECT n FROM{_NBSP}zz",
}


@pytest.mark.parametrize(
    "sql", list(_NBSP_ACCEPTED_ON_MAIN.values()), ids=list(_NBSP_ACCEPTED_ON_MAIN)
)
def test_nbsp_outside_quotes_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    body, cortex, _db = _ask(tmp_path, monkeypatch, sql)
    _assert_refused(body, cortex, _UNRESOLVED)


def test_nbsp_at_the_end_reads_the_ungranted_table_and_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the end of a statement DuckDB keeps U+00A0 and reads the planted table.

    The grant check refuses that text (``ungranted`` on main, now the
    hidden-character code). The ask path trims the statement before it
    validates and runs it, so the ask reads the granted ``zz`` and serves
    that row, never the planted one.
    """
    sql = f"SELECT n FROM zz{_NBSP}"
    body, cortex, db = _ask(tmp_path, monkeypatch, sql)
    _assert_served(body, cortex, [{"n": _GRANTED_N}])
    assert validate_compiled_sql(sql, grantable={"zz"}, warehouse=db) == _UNRESOLVED
    con = connect_serving(db)
    try:
        assert con.execute(sql).fetchall() == [(_PLANTS[f"zz{_NBSP}"],)]
    finally:
        con.close()


def test_a_grant_token_with_nbsp_keys_no_table() -> None:
    """``str.strip`` used to key the grant "zz<U+00A0>" as the table ``zz``."""
    gap = serve_gap("SELECT n FROM zz", grantable={f"zz{_NBSP}"}, dialect="duckdb")
    assert gap == "ungranted", gap
    assert gs.normalize_relation(f"zz{_NBSP}", dialect="duckdb") is None


def test_a_grant_token_with_nbsp_does_not_open_the_plain_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hole on main: ``str.strip`` keyed the grant "zz<U+00A0>" as ``zz``.

    The Space grants only the NBSP table. ``zz`` is not granted, and main
    served its row.
    """
    body, cortex, _db = _ask(
        tmp_path, monkeypatch, "SELECT n FROM zz", grants=(f"zz{_NBSP}",)
    )
    assert_envelope_valid(body)
    assert body["badge"] == "ABSTAIN", body
    assert body["abstained"] is True
    assert body["rows"] == []
    assert body["values"] == []
    assert str(_GRANTED_N) not in [str(v) for v in body["values"]]
    assert cortex.sql_submits == 0


@pytest.mark.parametrize(
    ("mark", "label"),
    [("\u200b", "zwsp"), ("\u2060", "word_joiner"), ("\ufeff", "bom"), ("\u0085", "nel"),
     ("\u2028", "line_sep"), ("\u2029", "para_sep"), ("\u3000", "ideographic_space"),
     ("\u202f", "narrow_nbsp"), ("\u200d", "zwj"), ("\u200e", "lrm"), ("\x07", "bell")],
)
def test_every_hidden_class_outside_quotes_is_refused(mark: str, label: str) -> None:
    del label
    for sql in (f"SELECT n FROM zz{mark} t", f"SELECT n FROM zz{mark}"):
        why = validate_compiled_sql(sql, grantable={"zz"}, warehouse=None, dialect="duckdb")
        assert why == _UNRESOLVED, (repr(sql), why)
        assert serve_gap(sql, grantable={"zz"}, dialect="postgres") == _UNRESOLVED


# --- quoted names, case, homoglyphs ------------------------------------------


def test_quoted_trailing_ascii_space_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused on main too, and still ``ungranted``: every parser keeps U+0020
    inside a quoted name, so "zz " is its own key and misses the grant ``zz``.
    """
    body, cortex, _db = _ask(tmp_path, monkeypatch, 'SELECT n FROM "zz "')
    _assert_refused(body, cortex, "ungranted")


def test_a_grant_token_with_an_edge_space_keys_the_plain_name() -> None:
    """Unchanged from main: config hygiene trims ASCII space around a grant token.

    Ingest refuses a table name with a space (``write_bronze_rows``), so a
    lake table "zz " cannot come from DMS. The grant check itself never
    trims the statement's quoted name.
    """
    assert serve_gap("SELECT n FROM zz", grantable={" zz "}, dialect="duckdb") is None


def test_quoted_nbsp_name_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body, cortex, _db = _ask(tmp_path, monkeypatch, f'SELECT n FROM "zz{_NBSP}" t')
    _assert_refused(body, cortex, _UNRESOLVED)


def test_quoted_upper_case_is_the_same_table_and_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DuckDB folds ASCII case even inside quotes: "ZZ" is ``zz``, granted."""
    body, cortex, db = _ask(tmp_path, monkeypatch, 'SELECT n FROM "ZZ"')
    _assert_served(body, cortex, [{"n": _GRANTED_N}])
    con = connect_file(db)
    try:
        with pytest.raises(duckdb.CatalogException):
            con.execute('CREATE TABLE "ZZ" AS SELECT 2 AS n')
    finally:
        con.close()


@pytest.mark.parametrize(
    "sql", [f'SELECT n FROM "{_ZETA2}"', f"SELECT n FROM {_ZETA2}"], ids=["quoted", "bare"]
)
def test_greek_homoglyph_is_another_table_and_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """Refused on main too. DuckDB folds ASCII only, so two Greek ZETAs are not ``zz``."""
    body, cortex, _db = _ask(tmp_path, monkeypatch, sql)
    _assert_refused(body, cortex, "ungranted")


# --- qualifiers ----------------------------------------------------------------


def test_main_qualified_granted_table_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, _db = _ask(tmp_path, monkeypatch, "SELECT n FROM main.zz")
    _assert_served(body, cortex, [{"n": _GRANTED_N}])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT n FROM memory.main.zz",
        "SELECT n FROM other.main.zz",
        "SELECT n FROM other.zz",
        f"SELECT n FROM main.\"zz{_NBSP}\"",
    ],
    ids=["memory_catalog", "attached_catalog", "attached_two_part", "main_nbsp"],
)
def test_other_catalog_or_hidden_qualified_name_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    body, cortex, _db = _ask(tmp_path, monkeypatch, sql)
    assert_envelope_valid(body)
    assert body["badge"] == "ABSTAIN", body
    assert body["abstained"] is True
    assert body["rows"] == []
    assert body["values"] == []
    assert body["sql_used"] is None
    assert body["text"].startswith("I cannot answer this")
    assert cortex.sql_submits == 0


def test_attach_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    other = tmp_path / "other.duckdb"
    con = duckdb.connect(str(other))
    try:
        con.execute("CREATE TABLE zz AS SELECT 9004 AS n")
    finally:
        con.close()
    body, cortex, _db = _ask(tmp_path, monkeypatch, f"ATTACH '{other.as_posix()}' AS other")
    assert_envelope_valid(body)
    assert body["badge"] == "ABSTAIN", body
    assert body["rows"] == []
    assert body["values"] == []
    assert "9004" not in json.dumps(body)
    assert cortex.sql_submits == 0


# --- file and table readers (refused on main; pinned) --------------------------


def _readers(tmp_path: Path) -> dict[str, str]:
    csv = tmp_path / "zz.csv"
    csv.write_text("n\n9005\n", encoding="utf-8")
    pq = tmp_path / "zz.parquet"
    con = duckdb.connect()
    try:
        con.execute(f"COPY (SELECT 9006 AS n) TO '{pq.as_posix()}' (FORMAT parquet)")
    finally:
        con.close()
    return {
        "read_csv": f"SELECT n FROM read_csv('{csv.as_posix()}')",
        "read_parquet": f"SELECT n FROM read_parquet('{pq.as_posix()}')",
        "query_table": f"SELECT n FROM query_table('zz{_NBSP}')",
        "query": f"SELECT n FROM query('SELECT n FROM \"zz{_NBSP}\"')",
    }


@pytest.mark.parametrize("reader", ["read_csv", "read_parquet", "query_table", "query"])
def test_file_and_table_readers_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    sql = _readers(tmp_path)[reader]
    body, cortex, _db = _ask(tmp_path, monkeypatch, sql)
    assert_envelope_valid(body)
    assert body["badge"] == "ABSTAIN", body
    assert body["rows"] == []
    assert body["values"] == []
    assert body["sql_used"] is None
    blob = json.dumps(body)
    assert "9005" not in blob and "9006" not in blob and "9001" not in blob
    assert cortex.sql_submits == 0


# --- values and quoted headers stay legal (rule 12) ------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "\u0915\u094d\u200d\u0937",
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
        f"a{_NBSP}b",
    ],
    ids=["devanagari_zwj", "persian_zwnj", "nbsp_value"],
)
def test_hidden_character_in_a_string_value_still_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    sql = f"SELECT n FROM zz WHERE '{value}' <> 'x'"
    assert not gs.hidden_outside_quotes(sql)
    body, cortex, _db = _ask(tmp_path, monkeypatch, sql)
    _assert_served(body, cortex, [{"n": _GRANTED_N}])


def test_quoted_column_header_with_nbsp_still_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body, cortex, _db = _ask(tmp_path, monkeypatch, f'SELECT "total{_NBSP}kg" AS kg FROM zz')
    _assert_served(body, cortex, [{"kg": 5}])


def test_ascii_granted_table_still_serves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body, cortex, _db = _ask(tmp_path, monkeypatch, "SELECT n FROM zz")
    _assert_served(body, cortex, [{"n": _GRANTED_N}])


def test_coverage_cost_hidden_character_in_a_comment_abstains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Named cost: a comment after a bare token is not placed, so it fails closed.

    DuckDB's tokenizer folds a comment into the token before it. A comment
    holding U+00A0 after ``zz`` reads as that token, and the ask abstains.
    (At the very end of the text the ask's trim removes it and the ask serves.)
    """
    sql = f"SELECT n FROM zz -- a{_NBSP}note\nWHERE n > 0"
    body, cortex, _db = _ask(tmp_path, monkeypatch, sql)
    _assert_refused(body, cortex, _UNRESOLVED)


# --- ingest: the lake never holds such a name -----------------------------------


def test_hidden_ident_char_classes() -> None:
    assert gs.hidden_ident_char("zz") is None
    assert gs.hidden_ident_char("\u00c4pfel_2024") is None
    for ch in (" ", _NBSP, "\u200b", "\u200d", "\u2028", "\u2029", "\x85", "\ufeff", "\t"):
        assert gs.hidden_ident_char(f"zz{ch}") == ch
    assert gs.hidden_ident_char("hr data", space_ok=True) is None
    assert gs.hidden_ident_char(f"hr{_NBSP}data", space_ok=True) == _NBSP


def test_upload_file_name_with_nbsp_lands_an_ascii_name(tmp_path: Path) -> None:
    db = tmp_path / "up.duckdb"
    receipt = ingest_csv_bytes(filename=f"zz{_NBSP}.csv", data=b"n\n1\n", path=db)
    assert receipt.ingested == 1, receipt
    assert receipt.table == "bronze.zz_"
    assert gs.hidden_ident_char(receipt.table) is None


def test_sheet_name_with_hidden_characters_folds_to_ascii() -> None:
    table = bronze_table_for_sheet(f"book{_NBSP}.xlsx", f"Sheet{_NBSP}1\u200b")
    assert gs.hidden_ident_char(table) is None
    assert table == "bronze.book__Sheet_1_"


def test_caller_table_name_with_nbsp_is_refused_at_ingest(tmp_path: Path) -> None:
    """Hole on main: ``ingest_csv_bytes(table_name=)`` landed the name verbatim."""
    db = tmp_path / "sheet.duckdb"
    receipt = ingest_csv_bytes(
        filename="book_Sheet1.csv", data=b"n\n1\n", path=db, table_name=f"zz{_NBSP}"
    )
    assert receipt.ingested == 0
    assert receipt.quarantined == 1
    assert receipt.table is None
    assert receipt.reasons[0]["reason"] == bronze.table_name_refusal(f"zz{_NBSP}")
    assert "U+00A0" in receipt.reasons[0]["reason"]
    con = connect_file(db)
    try:
        names = [r[0] for r in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()]
    finally:
        con.close()
    assert f"zz{_NBSP}" not in names


@pytest.mark.parametrize("name", [f"zz{_NBSP}", "zz ", "zz\u200d"], ids=["nbsp", "space", "zwj"])
def test_write_bronze_rows_refuses_a_hidden_character(tmp_path: Path, name: str) -> None:
    """Hole on main: the connector sink wrote any name it was handed."""
    db = tmp_path / "sink.duckdb"
    with pytest.raises(ValueError, match="table_name_refused"):
        write_bronze_rows(table=name, columns=["n"], rows=[["1"]], path=db)


@pytest.mark.parametrize("flag", ["0", "1"], ids=["flag-off", "unicode-ident"])
def test_connector_source_table_with_nbsp_lands_an_ascii_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    monkeypatch.setenv("DMS_UNICODE_IDENT", flag)
    warehouse = tmp_path / "pull.duckdb"
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(warehouse))
    target = dbc.SourceTable(schema="dbo", name=f"zz{_NBSP}")
    monkeypatch.setattr(
        dbc,
        "_reading",
        lambda *_a, **_k: nullcontext(dbc._Reading(["n"], iter([[("1",)]]))),
    )
    monkeypatch.setattr(dbc, "list_source_column_types", lambda *_a, **_k: None)
    cfg = dbc.SourceConfig(kind="postgresql", host="h", database="d", user="u")
    pull = dbc._pull_one(cfg, object(), target, max_rows=10, path=warehouse, space_id=None)
    assert gs.hidden_ident_char(pull.bronze_table) is None
    assert pull.bronze_table.startswith("bronze.")
