"""SCHEMA-SCALE-01 (#755): one ask's schema context parses each grant once, not once per table.

``build_schema_context`` checks every dataset with ``relation_gap``, which
rebuilt the grant keys, re-parsing every grant through sqlglot, for every
table: O(tables x grants). Measured: 746 s for one ask at 301 tables. The
keys are now built once per exact grant set and dialect.

Asserted:

- the grant parse count grows with tables plus grants, not their product;
- every grant decision on the trap corpus is the one main gave (the fixture
  was recorded on main 270e8b1d);
- two grant sets never read each other's keys;
- the ``/v1/chat/ask`` envelope is the same with the memo bypassed and with it
  on (rule 10a), and every granted table still reaches the prompt.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from dms_executor import grant_struct
from dms_executor.demo_warehouse import connect_file
from dms_executor.envelope import assert_envelope_valid
from dms_executor.grant_struct import relation_gap
from dms_executor.schema_context import build_schema_context, read_catalog

from tests.test_catalog_schema_01 import ONE_TABLE_SQL, _ask, _file_app, _prompts

_CORPUS = Path(__file__).parent / "fixtures" / "grant_decisions_schema_scale_01.json"


def _clear() -> None:
    clear = getattr(getattr(grant_struct, "_grant_keys_for", None), "cache_clear", None)
    if clear is not None:
        clear()


@pytest.fixture(autouse=True)
def _fresh_memo() -> Any:
    _clear()
    yield
    _clear()


def _wide_lake(path: Path, tables: int) -> set[str]:
    con = connect_file(path, write=True)
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS bronze")
        for i in range(tables):
            con.execute(f"CREATE TABLE bronze.t{i:03d} (id BIGINT, region VARCHAR, amount DOUBLE)")
    finally:
        con.close()
    return {f"bronze.t{i:03d}" for i in range(tables)}


def test_grant_parses_grow_with_tables_plus_grants_not_their_product(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables = 40
    grants = _wide_lake(tmp_path / "wide.duckdb", tables)
    _fp, schema = read_catalog(tmp_path / "wide.duckdb", grants, "duckdb")
    assert len(schema["datasets"]) == tables
    calls = {"n": 0}
    real = grant_struct._grant_relation_key

    def counted(name: str, *, dialect: str | None) -> str | None:
        calls["n"] += 1
        return real(name, dialect=dialect)

    monkeypatch.setattr(grant_struct, "_grant_relation_key", counted)
    ctx = build_schema_context("total amount by region", schema, grantable=grants)
    assert ctx.prompt
    # One parse per table plus a bounded few per grant. Main parsed every
    # grant again for every table: about 2 x 40 x 40 = 3200.
    assert calls["n"] <= 6 * tables, calls["n"]


def test_every_grant_decision_is_the_one_main_gave() -> None:
    corpus = json.loads(_CORPUS.read_text(encoding="utf-8"))
    assert len(corpus) == 260
    for name, grants, dialect, want in corpus:
        assert relation_gap(name, grantable=set(grants), dialect=dialect) == want, (
            name,
            grants,
            dialect,
        )
    # Again, now every grant set is memoised: still the same decisions.
    for name, grants, dialect, want in corpus:
        assert relation_gap(name, grantable=set(grants), dialect=dialect) == want


def test_two_grant_sets_never_read_each_others_keys() -> None:
    first = {"bronze.orders"}
    second = {"bronze.customers"}
    for _ in range(3):
        assert relation_gap("bronze.orders", grantable=first, dialect="duckdb") is None
        assert (
            relation_gap("bronze.orders", grantable=second, dialect="duckdb")
            == "sql_relation_not_granted"
        )
        assert relation_gap("bronze.customers", grantable=second, dialect="duckdb") is None
        assert (
            relation_gap("bronze.customers", grantable=first, dialect="duckdb")
            == "sql_relation_not_granted"
        )


def _shape(env: dict[str, Any]) -> tuple[Any, ...]:
    return (env.get("text"), env.get("rows"), env.get("badge"), env.get("abstained"))


def test_the_served_envelope_is_the_same_with_the_memo_bypassed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "same.duckdb"
    app, space_id = _file_app(path, monkeypatch)

    with monkeypatch.context() as bypass:
        unmemo = grant_struct._grant_keys_for.__wrapped__
        bypass.setattr(grant_struct, "_grant_keys_for", unmemo)
        before, before_posts = _ask(app, path, ONE_TABLE_SQL, space_id, monkeypatch)
    _clear()
    after, after_posts = _ask(app, path, ONE_TABLE_SQL, space_id, monkeypatch)

    for env in (before, after):
        assert_envelope_valid(env)
        assert env.get("abstained") is not True, env.get("text")
        assert int((env.get("rows") or [{}])[0]["total"]) == 250
        assert "250" in str(env.get("text") or "")
    assert _shape(after) == _shape(before)
    listed = " ".join(p for post in after_posts for p in _prompts(post))
    listed_before = " ".join(p for post in before_posts for p in _prompts(post))
    for table in ("bronze.orders", "bronze.customers"):
        assert table in listed and table in listed_before, table
    assert "bronze.secrets" not in listed
