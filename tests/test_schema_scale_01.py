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


def _schema_context_parses(path: Path, tables: int, monkeypatch: pytest.MonkeyPatch) -> int:
    """Grant parses for one schema context at this width. A count, not a clock."""
    grants = _wide_lake(path, tables)
    _fp, schema = read_catalog(path, grants, "duckdb")
    assert len(schema["datasets"]) == tables
    calls = {"n": 0}
    real = grant_struct._grant_relation_key

    def counted(name: str, *, dialect: str | None) -> str | None:
        calls["n"] += 1
        return real(name, dialect=dialect)

    _clear()
    with monkeypatch.context() as count:
        count.setattr(grant_struct, "_grant_relation_key", counted)
        ctx = build_schema_context("total amount by region", schema, grantable=grants)
    assert "bronze.t000" in ctx.prompt
    return calls["n"]


def test_grant_parses_grow_linearly_when_tables_and_grants_both_grow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Four times the tables, each one granted: at most about four times the parses.

    O(tables x grants) is sixteen times. The memo-bypassed build (the #755
    defect) fails this; so would any new per-table re-parse of the grants.
    """
    small = _schema_context_parses(tmp_path / "small.duckdb", 20, monkeypatch)
    large = _schema_context_parses(tmp_path / "large.duckdb", 80, monkeypatch)
    assert small > 0
    assert large <= 5 * small, (small, large)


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


def test_a_revoke_is_refused_by_the_memo_itself() -> None:
    """The memo alone, with no other gate behind it, never serves a revoked grant.

    The ask path has more than one grant check, so an envelope test can stay
    green over a stale memo. This one cannot: warm the memo with the full set,
    drop one grant, and the very next decision on that name must refuse.
    """
    full = {"bronze.orders", "bronze.customers"}
    for _ in range(3):
        assert relation_gap("bronze.orders", grantable=full, dialect="duckdb") is None
    revoked = full - {"bronze.orders"}
    assert (
        relation_gap("bronze.orders", grantable=revoked, dialect="duckdb")
        == "sql_relation_not_granted"
    )
    assert relation_gap("bronze.customers", grantable=revoked, dialect="duckdb") is None
    # Granting it back is a third set; it answers again.
    assert relation_gap("bronze.orders", grantable=full, dialect="duckdb") is None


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


def test_a_revoked_grant_is_refused_on_the_next_ask_with_the_memo_warm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memo must never serve a grant after its revoke.

    Ask once so the memo holds the Space's full grant set. Revoke
    ``bronze.orders`` from the Space (the ``_Revoked`` shape of
    ``tests/test_connect_ask_04.py``: its source id leaves the Space). The
    next ask, same model SQL, must refuse: abstained, no rows, no figure, and
    the table is not in the prompt. Restoring the grant serves again, so the
    refusal is the revoke and nothing else.
    """
    from dms_executor.demo_grants import DemoSessionStore, source_id_for

    path = tmp_path / "revoke.duckdb"
    app, space_id = _file_app(path, monkeypatch)

    served, served_posts = _ask(app, path, ONE_TABLE_SQL, space_id, monkeypatch)
    assert_envelope_valid(served)
    assert served.get("abstained") is not True, served.get("text")
    assert int((served.get("rows") or [{}])[0]["total"]) == 250
    assert "bronze.orders" in " ".join(p for post in served_posts for p in _prompts(post))
    warm = grant_struct._grant_keys_for.cache_info()
    assert warm.currsize > 0, warm

    real = DemoSessionStore.list_space_source_ids
    gone = source_id_for("bronze.orders")

    def revoked(self: DemoSessionStore, sid: str) -> list[Any]:
        return [s for s in real(self, sid) if s != gone]

    with monkeypatch.context() as revoke:
        revoke.setattr(DemoSessionStore, "list_space_source_ids", revoked)
        refused, refused_posts = _ask(app, path, ONE_TABLE_SQL, space_id, monkeypatch)
    assert_envelope_valid(refused)
    assert refused.get("abstained") is True, refused.get("text")
    assert refused.get("rows") in ([], None), refused.get("rows")
    assert not refused.get("values"), refused.get("values")
    assert "250" not in str(refused.get("text") or "")
    assert "bronze.orders" not in " ".join(p for post in refused_posts for p in _prompts(post))

    again, _posts = _ask(app, path, ONE_TABLE_SQL, space_id, monkeypatch)
    assert_envelope_valid(again)
    assert again.get("abstained") is not True, again.get("text")
    assert int((again.get("rows") or [{}])[0]["total"]) == 250
