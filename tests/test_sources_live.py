"""Database sources against a real PostgreSQL and a real MariaDB. Skipped without them.

Point it at an ADMIN login of a throwaway server; the tests make their own
database, a read-only login and a login with no rights, and drop them after::

    DMS_TEST_SOURCES_PG='{"host":"localhost","port":5432,"user":"postgres","password":"..."}'
    DMS_TEST_SOURCES_MY='{"host":"localhost","port":3306,"user":"root","password":"..."}'
    DMS_TEST_SOURCES_CA=/path/ca.crt     # optional: the CA that signed the servers' certificate
    pytest tests/test_sources_live.py

The company is made up (``fixtures/trading_seed.py``, 288,000 rows). Every figure DMS
returns is compared with the same figure worked out by SQL directly at the source.
The model is a scripted double: these tests prove the path, not a model's SQL.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import duckdb
import pytest
from dms_core.people_map import InplaceSourceConfig, space_map_store
from dms_executor import db_connector as dbc
from dms_executor.connectors import iter_live_export, probe_source, run_live_select
from dms_executor.inplace_query import (
    InplaceQueryError,
    build_space_catalog,
    execute_space_sql,
    reset_inplace_cache,
)
from fixtures import trading_seed as seed
from test_trading_company_ops import (  # noqa: F401
    _allow_gate,
    _AppRig,
    _clean_state,
    _list_quantities_reply,
    _LoopbackShim,
    _return_answer_reply,
    _tool_call_reply,
    rig,
    shim,
)

RO_PW = "ro-" + uuid4().hex
WRONG_PW = "wrong-" + uuid4().hex
PERSON = "lead_src"


@dataclass
class Engine:
    kind: str
    admin: dict[str, Any]
    database: str
    user: str
    nobody: str

    @property
    def host(self) -> str:
        return str(self.admin["host"])

    @property
    def port(self) -> int:
        return int(self.admin["port"])

    @property
    def my(self) -> bool:
        return self.kind == "mysql"

    def q(self, name: str) -> str:
        return f"`{name}`" if self.my else f'"{name}"'

    def connect(self, database: str | None = None) -> Any:
        db = database or self.database
        if self.my:
            import pymysql

            return pymysql.connect(**{**self.admin, "database": db}, autocommit=True)
        import psycopg

        return psycopg.connect(**self.admin, dbname=db, autocommit=True)

    def truth(self, sql: str) -> list[tuple[Any, ...]]:
        """The same question, asked at the source with its own driver."""
        con = self.connect()
        try:
            cur = con.cursor()
            cur.execute(sql)
            return [tuple(r) for r in cur.fetchall()]
        finally:
            con.close()

    def cfg(self, **over: Any) -> dbc.SourceConfig:
        base: dict[str, Any] = {
            "kind": self.kind,
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "user": self.user,
            "password": RO_PW,
            "encrypt": False,
        }
        return dbc.SourceConfig(**{**base, **over})

    def live(self, **over: Any) -> dict[str, Any]:
        base = {
            "kind": self.kind,
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "user": self.user,
            "password": RO_PW,
        }
        return {**base, **over}


def _env(name: str) -> dict[str, Any]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        pytest.skip(f"{name} is not set")
    return dict(json.loads(raw))


@pytest.fixture(scope="module", params=["postgresql", "mysql"])
def engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    kind = request.param
    admin = _env("DMS_TEST_SOURCES_PG" if kind == "postgresql" else "DMS_TEST_SOURCES_MY")
    tag = uuid4().hex[:8]
    eng = Engine(kind, admin, f"dms_src_{tag}", f"ro_{tag}", f"nobody_{tag}")
    root = eng.connect("mysql" if eng.my else "postgres")
    cur = root.cursor()
    cur.execute(f"CREATE DATABASE {eng.database}" + (" CHARACTER SET utf8mb4" if eng.my else ""))
    try:
        con = eng.connect()
        con.autocommit(False) if eng.my else setattr(con, "autocommit", False)
        eng.rows = seed.load(con, kind)  # type: ignore[attr-defined]
        c2 = con.cursor()
        for name in (eng.user, eng.nobody):
            who = f"'{name}'@'%'" if eng.my else name
            c2.execute(
                f"CREATE USER {who} IDENTIFIED BY '{RO_PW}'"
                if eng.my
                else f"CREATE ROLE {who} LOGIN PASSWORD '{RO_PW}'"
            )
        if eng.my:
            c2.execute(f"GRANT SELECT ON {eng.database}.* TO '{eng.user}'@'%'")
        else:
            c2.execute(f"GRANT USAGE ON SCHEMA public, gudang TO {eng.user}")
            c2.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA public, gudang TO {eng.user}")
        con.commit()
        con.close()
        yield eng
    finally:
        cur.execute(f"DROP DATABASE {eng.database}" + ("" if eng.my else " WITH (FORCE)"))
        for name in (eng.user, eng.nobody):
            cur.execute(f"DROP USER IF EXISTS '{name}'@'%'" if eng.my else f"DROP ROLE {name}")
        root.close()


@pytest.fixture(scope="module")
def landed(engine: Engine, tmp_path_factory: pytest.TempPathFactory) -> tuple[Any, Path]:
    lake = tmp_path_factory.mktemp("lake") / "lake.duckdb"
    return dbc.ingest_source_database(engine.cfg(), path=lake, space_id="sp_src"), lake


def _bronze(extract: Any, name: str) -> str:
    (pull,) = [
        p
        for p in extract.pulls
        if p.source.split("#", 1)[1].partition(".")[2] == name
        and not p.source.endswith("#gudang.orders")
    ]
    return str(pull.bronze_table)


def _lake(lake: Path, sql: str) -> list[tuple[Any, ...]]:
    con = duckdb.connect(str(lake), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


# ---------------------------------------------------------------- connect, list, keys
def test_it_lists_every_table_and_reads_every_key(engine: Engine) -> None:
    home = engine.database if engine.my else "public"
    want = {f"{home}.{name}" for name, *_ in seed.TABLES} | (
        set() if engine.my else {"gudang.orders"}
    )
    assert {t.qualified for t in dbc.list_source_tables(engine.cfg())} == want
    keys = dbc.list_source_keys(engine.cfg())
    pks = {f"{home}.{n}": tuple(pk.split(",")) for n, _c, pk, _f in seed.TABLES if pk}
    fks = {
        (
            f"{home}.{n}",
            fk.split(">")[0],
            f"{home}.{fk.split('>')[1].split('.')[0]}",
            fk.split(".")[1],
        )
        for n, _c, _pk, f in seed.TABLES
        for fk in filter(None, f.split(";"))
    }
    if not engine.my:
        pks["gudang.orders"] = ("id",)
        fks.add(("gudang.orders", "sku", "public.products", "sku"))
    assert keys.primary_keys == pks
    assert {
        (k.from_table, k.from_column, k.to_table, k.to_column) for k in keys.foreign_keys
    } == fks


def test_the_probe_counts_all_tables_and_names_the_ones_it_cannot_offer(engine: Engine) -> None:
    got = probe_source(**engine.live())
    everything = len(dbc.list_source_tables(engine.cfg()))
    assert got["tables_visible"] + len(got["tables_left_out"]) == everything
    assert set(got["tables_left_out"]) == {
        f"{engine.database if engine.my else 'public'}.{n}" for n in ("Purchase Orders", "订单备注")
    }


def test_a_wrong_password_says_so_and_shows_no_secret(engine: Engine) -> None:
    from dms_executor.connectors import ConnectProbeError

    with pytest.raises(ConnectProbeError) as err:
        probe_source(**engine.live(password=WRONG_PW))
    assert err.value.code == "auth"
    with pytest.raises(dbc.SourceConnectionError) as err2:
        dbc.list_source_tables(engine.cfg(password=WRONG_PW))
    assert WRONG_PW not in str(err2.value) and WRONG_PW not in repr(err2.value)
    assert err2.value.code == "auth"


def test_a_login_without_rights_is_not_an_empty_company(engine: Engine) -> None:
    from dms_executor.connectors import ConnectProbeError

    if engine.my:
        with pytest.raises(ConnectProbeError) as err:
            probe_source(**engine.live(user=engine.nobody))
        assert err.value.code == "permission"
    else:
        # PostgreSQL lets it in and shows it nothing.
        with pytest.raises(ConnectProbeError) as err:
            probe_source(**engine.live(user=engine.nobody))
        assert err.value.code == "no_tables"


def test_the_login_cannot_write_even_if_it_had_the_right(engine: Engine) -> None:
    admin = engine.live(user=engine.admin["user"], password=engine.admin["password"])
    from dms_executor.connectors import _session

    with _session(**admin, tls=False) as con, pytest.raises(Exception) as err:
        cur = con.cursor()
        cur.execute(f"DELETE FROM {engine.q('returns')}")
    assert "read" in str(err.value).lower()


# ---------------------------------------------------------------- TLS
@pytest.fixture()
def trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    ca = os.environ.get("DMS_TEST_SOURCES_CA", "")
    if not ca:
        pytest.skip("DMS_TEST_SOURCES_CA is not set")
    monkeypatch.setenv("SSL_CERT_FILE", ca)


def test_tls_checked_unchecked_and_refused(
    engine: Engine, trusted: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = engine.cfg(encrypt=True, host="localhost")
    assert dbc.tls_mode(checked) == "verified"
    assert dbc.list_source_tables(checked)
    # The certificate says localhost. Another name for the same server is refused.
    with pytest.raises(dbc.SourceConnectionError, match="TLS verification failed"):
        dbc.list_source_tables(engine.cfg(encrypt=True, host="127.0.0.1"))
    monkeypatch.delenv("SSL_CERT_FILE")
    with pytest.raises(dbc.SourceConnectionError, match="TLS verification failed"):
        dbc.list_source_tables(checked)
    assert dbc.list_source_tables(engine.cfg(encrypt=True, trust_server_certificate=True))
    with dbc.connect(engine.cfg(encrypt=True, trust_server_certificate=True)) as con:
        cur = con.cursor()
        cur.execute(
            "SHOW STATUS LIKE 'Ssl_cipher'"
            if engine.my
            else "SELECT ssl::text, cipher FROM pg_stat_ssl WHERE pid = pg_backend_pid()"
        )
        assert cur.fetchone()[1]


# ---------------------------------------------------------------- the copy (extract)
def test_every_row_and_every_figure_of_the_copy_is_the_source(
    engine: Engine, landed: tuple[Any, Path]
) -> None:
    extract, lake = landed
    assert sum(p.row_count for p in extract.pulls) == engine.rows  # type: ignore[attr-defined]
    assert engine.rows >= 200_000  # type: ignore[attr-defined]
    assert len(extract.pulls) >= 12 and not extract.skipped
    assert not any(p.truncated for p in extract.pulls)
    checked = 0
    for name, cols, _pk, _fks in seed.TABLES:
        table = _bronze(extract, name)
        for col, pg_type, _my in cols:
            c, src = f'"{col}"', engine.q(col)
            ((n, nn),) = _lake(lake, f"SELECT count(*), count({c}) FROM {table}")
            assert (n, nn) == engine.truth(f"SELECT count(*), count({src}) FROM {engine.q(name)}")[
                0
            ], (name, col)
            if pg_type.startswith(("numeric", "integer", "bigint", "smallint")):
                ((got,),) = _lake(lake, f"SELECT sum({c})::VARCHAR FROM {table}")
                ((want,),) = engine.truth(f"SELECT sum({src}) FROM {engine.q(name)}")
                assert (got is None) == (want is None), (name, col)
                assert got is None or Decimal(got) == Decimal(want), (name, col)
                checked += 1
    assert checked >= 25


def test_values_arrive_whole(engine: Engine, landed: tuple[Any, Path]) -> None:
    extract, lake = landed
    # Text, NULLs and line breaks, cell by cell, against what was seeded.
    got = _lake(lake, f'SELECT kod, nama, "名称" FROM {_bronze(extract, "negeri")} ORDER BY kod')
    assert got == sorted(seed.NEGERI)
    got = _lake(lake, f'SELECT "no", catatan FROM {_bronze(extract, "invoices")} ORDER BY "no"')
    assert got == [(r[0], r[4]) for r in seed.rows("invoices")]
    got = _lake(
        lake, f'SELECT id, name, "Credit Limit" FROM {_bronze(extract, "customers")} ORDER BY id'
    )
    assert got == [(r[0], r[1], r[3]) for r in seed.rows("customers")]
    assert got[0][0] == seed.BIG_ID + 1  # past what a float holds
    odd = _lake(
        lake,
        f"SELECT n, big, bin, clock, ratio, huge::VARCHAR FROM {_bronze(extract, 'odd_types')} "
        "ORDER BY n",
    )
    assert odd[0][1] == Decimal("1234567890123456789012345678.0123456789")
    assert odd[0][2] == "0x00ff10"
    assert str(odd[0][3]) == "23:59:58"
    assert (odd[0][4], odd[1][4]) == (0.1, -1e-300)
    assert odd[0][5] == "18446744073709551615"
    assert odd[2][1:] == (None, "0x", None, None, None)
    # JSON stays JSON.
    ((profile,),) = _lake(lake, f"SELECT profile FROM {_bronze(extract, 'employees')} WHERE id = 1")
    assert json.loads(profile) == {"lang": "ms"}


def test_times_keep_their_instant(engine: Engine, landed: tuple[Any, Path]) -> None:
    extract, lake = landed
    pull = next(p for p in extract.pulls if p.source.endswith(".customers"))
    got = _lake(lake, f"SELECT id, created_at FROM {pull.bronze_table} ORDER BY id LIMIT 50")
    want = [(r[0], r[4]) for r in seed.rows("customers")][:50]
    if engine.my:
        # A MySQL TIMESTAMP has no zone of its own: it is the server's own clock.
        offset = engine.truth("SELECT TIMESTAMPDIFF(SECOND, UTC_TIMESTAMP(), NOW())")[0][0]
        moved = [
            (i, datetime.fromtimestamp(t.timestamp() + offset, UTC).replace(tzinfo=None))
            for i, t in want
        ]
        assert got == moved
    else:
        assert [(i, datetime.fromisoformat(t)) for i, t in got] == want
        assert "zoned timestamp" in pull.untyped_columns["created_at"]


def test_a_long_table_is_cut_out_loud(engine: Engine, tmp_path: Path) -> None:
    extract = dbc.ingest_source_database(
        engine.cfg(), tables=["order_lines", "returns"], max_rows=1000, path=tmp_path / "w.duckdb"
    )
    by = {p.source.rsplit(".", 1)[1]: p for p in extract.pulls}
    assert (by["order_lines"].row_count, by["order_lines"].truncated) == (1000, True)
    assert (by["returns"].row_count, by["returns"].truncated) == (0, False)


def test_a_view_is_offered_and_copied_when_asked_for(engine: Engine, tmp_path: Path) -> None:
    extract = dbc.ingest_source_database(
        engine.cfg(), tables=[seed.VIEW], path=tmp_path / "w.duckdb"
    )
    assert any(v.endswith(seed.VIEW) for v in extract.views)
    (pull,) = extract.pulls
    got = _lake(tmp_path / "w.duckdb", f"SELECT sum(amount) FROM {pull.bronze_table}")
    ((want,),) = engine.truth("SELECT SUM(amount) FROM order_lines")
    assert Decimal(got[0][0]) == Decimal(want)


def test_a_shop_that_keeps_selling_lands_as_one_moment(engine: Engine, tmp_path: Path) -> None:
    """Orders with their lines are added while the copy runs. No line may miss its order."""
    stop = threading.Event()
    added = [0]
    first = 1_000_000

    def _sell() -> None:
        con = engine.connect()
        cur = con.cursor()
        while not stop.is_set():
            oid = first + added[0]
            cur.execute("BEGIN")
            cur.execute(
                "INSERT INTO orders (id, customer_id, wh) VALUES (%s, %s, 'WH01')",
                (oid, seed.BIG_ID + 1),
            )
            for line in range(1, 5):
                cur.execute(
                    "INSERT INTO order_lines (order_id, line_no, sku, qty, unit_price, amount) "
                    "VALUES (%s, %s, 'SKU-00001', 1, 1, 1)",
                    (oid, line),
                )
            cur.execute("COMMIT")
            added[0] += 1
        con.close()

    seller = threading.Thread(target=_sell)
    seller.start()
    try:
        while added[0] < 5:
            time.sleep(0.02)
        started = added[0]
        # order_lines first: read later than its orders it would hold more of them.
        home = engine.database if engine.my else "public"
        extract = dbc.ingest_source_database(
            engine.cfg(),
            tables=[f"{home}.order_lines", f"{home}.orders"],
            path=tmp_path / "w.duckdb",
        )
        sold_during = added[0] - started
    finally:
        stop.set()
        seller.join()
        con = engine.connect()
        cur = con.cursor()
        cur.execute(f"DELETE FROM order_lines WHERE order_id >= {first}")
        cur.execute(f"DELETE FROM orders WHERE id >= {first}")
        con.close()
    assert sold_during > 5
    lines, orders = _bronze(extract, "order_lines"), _bronze(extract, "orders")
    ((n_orders, n_lines, orphans),) = _lake(
        tmp_path / "w.duckdb",
        f"SELECT (SELECT count(*) FROM {orders}), (SELECT count(*) FROM {lines}), "
        f"(SELECT count(*) FROM {lines} l ANTI JOIN {orders} o ON o.id = l.order_id)",
    )
    assert orphans == 0
    assert n_lines == 4 * n_orders


# ---------------------------------------------------------------- a line that drops
class _Cut:
    """A TCP relay that goes away after ``limit`` bytes from the server."""

    def __init__(self, port: int, limit: int) -> None:
        self.limit = limit
        self._target = port
        self._srv = socket.create_server(("127.0.0.1", 0))
        self.port = self._srv.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self._srv.accept()
            except OSError:
                return
            far = socket.create_connection(("127.0.0.1", self._target))
            left = [self.limit]

            def _pump(
                src: socket.socket, dst: socket.socket, counted: bool, left: Any = left
            ) -> None:
                try:
                    while data := src.recv(65536):
                        if counted:
                            left[0] -= len(data)
                            if left[0] < 0:
                                break
                        dst.sendall(data)
                except OSError:
                    pass
                for s in (src, dst):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

            threading.Thread(target=_pump, args=(near, far, False), daemon=True).start()
            threading.Thread(target=_pump, args=(far, near, True), daemon=True).start()

    def close(self) -> None:
        self._srv.close()


@pytest.fixture()
def cut(engine: Engine) -> Iterator[Callable[[int], _Cut]]:
    made: list[_Cut] = []

    def _make(limit: int) -> _Cut:
        made.append(_Cut(engine.port, limit))
        return made[-1]

    yield _make
    for item in made:
        item.close()


def test_a_dropped_line_changes_nothing_in_the_copy(
    engine: Engine, cut: Callable[[int], _Cut], tmp_path: Path
) -> None:
    lake = tmp_path / "w.duckdb"
    asked = ["suppliers", "order_lines"]
    before = dbc.ingest_source_database(engine.cfg(), tables=asked, path=lake)
    ids = {p.bronze_table: p.ingest_id for p in before.pulls}
    with pytest.raises(dbc.SourceConnectionError) as err:
        dbc.ingest_source_database(
            engine.cfg(host="127.0.0.1", port=cut(2_000_000).port), tables=asked, path=lake
        )
    assert err.value.code == "network"
    assert "dropped while reading" in str(err.value)
    assert "Nothing was changed" in str(err.value)
    for table, ingest in ids.items():
        assert _lake(lake, f"SELECT DISTINCT _ingest_id FROM {table}") == [(ingest,)]


def test_a_dropped_line_ends_an_export_as_an_error(
    engine: Engine, cut: Callable[[int], _Cut]
) -> None:
    out = list(
        iter_live_export(
            **engine.live(host="127.0.0.1", port=cut(1_000_000).port),
            sql="SELECT * FROM order_lines",
            grantable={"order_lines"},
            confirm_runaway=True,
        )
    )
    assert out[-1]["event"] == "error" and out[-1]["error"] == "network"
    assert 100 < sum(e["event"] == "row" for e in out) < seed.LINES
    assert not any(e.get("complete") for e in out)


def test_a_cancelled_export_stops_at_once(engine: Engine) -> None:
    cancel = threading.Event()
    seen = 0
    started = time.perf_counter()
    for event in iter_live_export(
        **engine.live(),
        sql="SELECT * FROM order_lines a, order_lines b",  # 25 billion rows
        grantable={"order_lines"},
        confirm_runaway=True,
        cancel=cancel,
    ):
        if event["event"] == "row":
            seen += 1
            if seen == 1000:
                cancel.set()
        last = event
    assert last["cancelled"] is True and last["complete"] is False
    assert seen <= 1200
    assert time.perf_counter() - started < 30


# ---------------------------------------------------------------- live reads
def test_pages_put_together_are_the_table(engine: Engine) -> None:
    for sql in (
        "SELECT sku, wh, qty FROM stock_moves",  # no order at all
        "SELECT sku, wh, qty FROM stock_moves ORDER BY wh DESC",  # ties by the thousand
    ):
        rows: list[dict[str, Any]] = []
        offset: int | None = 0
        while offset is not None:
            page = run_live_select(
                **engine.live(),
                sql=sql,
                grantable={"stock_moves"},
                offset=offset,
                page_size=5000,
                confirm_runaway=True,
            )
            assert page["truncated"] is False
            rows += page["rows"]
            offset = page["next_offset"]
        want = sorted((r[1], r[2], r[3]) for r in seed.rows("stock_moves"))
        assert sorted((r["sku"], r["wh"], Decimal(r["qty"])) for r in rows) == want


def test_page_one_of_a_ranking_is_the_top(engine: Engine) -> None:
    page = run_live_select(
        **engine.live(),
        sql="SELECT order_id, amount FROM order_lines ORDER BY amount DESC -- biggest first",
        grantable={"order_lines"},
        page_size=3,
        confirm_runaway=True,
    )
    want = engine.truth("SELECT order_id, amount FROM order_lines ORDER BY amount DESC LIMIT 3")
    assert [(r["order_id"], Decimal(r["amount"])) for r in page["rows"]] == want
    assert page["complete"] is False


def _space(engine: Engine, space_id: str, **over: Any) -> None:
    store = space_map_store()
    if store.get_person(space_id, PERSON) is None:
        store.upsert_person(
            space_id=space_id,
            person_id=PERSON,
            name="Lead",
            job_role="Lead",
            team="QA",
            location="HQ",
        )
    base: dict[str, Any] = {
        "source_id": f"src_{engine.kind}",
        "space_id": space_id,
        "alias": "erp",
        "name": f"Company books ({engine.kind})",
        "kind": engine.kind,
        "host": engine.host,
        "port": engine.port,
        "database": engine.database,
        "user": engine.user,
        "password": RO_PW,
    }
    store.register_inplace_source(
        InplaceSourceConfig(**{**base, **over}),
        owner_person_id=PERSON,
        query_person_ids=[PERSON],
        location="HQ",
    )


def _catalog(space_id: str) -> dict[str, Any]:
    return build_space_catalog(
        space_id=space_id, warehouse=None, lake_grantable=set(), caller_person_id=PERSON
    )


#: What a model would write (DuckDB SQL), and the same question in the source's own SQL.
QUESTIONS: list[tuple[str, str, str]] = [
    (
        "SELECT SUM(amount) AS t FROM erp.order_lines",
        "SELECT SUM(amount) FROM order_lines",
        "total",
    ),
    ("SELECT COUNT(*) AS n FROM erp.orders", "SELECT COUNT(*) FROM orders", "rows"),
    (
        "SELECT o.wh, SUM(l.amount) AS t FROM erp.order_lines l "
        "JOIN erp.orders o ON o.id = l.order_id GROUP BY o.wh ORDER BY o.wh",
        "SELECT o.wh, SUM(l.amount) FROM order_lines l JOIN orders o ON o.id = l.order_id "
        "GROUP BY o.wh ORDER BY o.wh",
        "join",
    ),
    (
        'SELECT p."group" AS g, COUNT(*) AS n FROM erp.products p GROUP BY p."group" ORDER BY n, g',
        "SELECT p.{group}, COUNT(*) AS n FROM products p GROUP BY p.{group} ORDER BY n, 1",
        "reserved word",
    ),
    (
        'SELECT COUNT(*) AS n, SUM("Credit Limit") AS t FROM erp.customers '
        'WHERE "Credit Limit" IS NOT NULL',
        "SELECT COUNT(*), SUM({Credit Limit}) FROM customers WHERE {Credit Limit} IS NOT NULL",
        "space in the name, NULLs",
    ),
    (
        'SELECT kod, "名称" AS n FROM erp.negeri WHERE "名称" = \'槟城\'',
        "SELECT kod, {名称} FROM negeri WHERE {名称} = '槟城'",
        "Chinese",
    ),
    (
        'SELECT SUM(nilai) AS t FROM erp."Purchase Orders" WHERE "select" = 3',
        "SELECT SUM(nilai) FROM {Purchase Orders} WHERE {select} = 3",
        "table name with a space",
    ),
    (
        'SELECT COUNT(*) AS n FROM erp."订单备注"',
        "SELECT COUNT(*) FROM {订单备注}",
        "Chinese table",
    ),
    (
        f"SELECT SUM(amount) AS t FROM erp.{seed.VIEW}",
        f"SELECT SUM(amount) FROM {seed.VIEW}",
        "view",
    ),
    (
        "SELECT MAX(id) AS m, MIN(id) AS n FROM erp.customers",
        "SELECT MAX(id), MIN(id) FROM customers",
        "integers past 2**53",
    ),
    (
        'SELECT SUM(CASE WHEN i."no" IS NULL THEN 1 ELSE 0 END) AS orphans FROM erp.payments p '
        'LEFT JOIN erp.invoices i ON i."no" = p.invoice_no',
        "SELECT SUM(CASE WHEN i.{no} IS NULL THEN 1 ELSE 0 END) FROM payments p "
        "LEFT JOIN invoices i ON i.{no} = p.invoice_no",
        "keys that point at nobody",
    ),
    (
        "SELECT status, COUNT(*) AS n FROM erp.orders GROUP BY status ORDER BY n DESC",
        "SELECT status, COUNT(*) AS n FROM orders GROUP BY status ORDER BY n DESC",
        "NULL as a group",
    ),
    (
        "SELECT COUNT(*) AS n, SUM(id) AS s FROM erp.returns",
        "SELECT COUNT(*), SUM(id) FROM returns",
        "empty table",
    ),
]


def _native(engine: Engine, sql: str) -> str:
    out = sql
    while "{" in out:
        head, _, rest = out.partition("{")
        name, _, tail = rest.partition("}")
        out = head + engine.q(name) + tail
    return out


def _same(got: Any, want: Any) -> bool:
    if want is None or got is None:
        return got is want
    if isinstance(want, (int, Decimal)):
        return Decimal(str(got)) == Decimal(want)
    return bool(got == want)


@pytest.mark.parametrize("dialect", ["0", "1"])
def test_live_figures_are_the_figures_at_the_source(
    engine: Engine, dialect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if dialect == "1" and not engine.my:
        pytest.skip("DMS_MYSQL_DIALECT is for MySQL and MariaDB")
    monkeypatch.setenv("DMS_MYSQL_DIALECT", dialect)
    _space(engine, "sp_live")
    catalog = _catalog("sp_live")
    for asked, truth, what in QUESTIONS:
        # With the dialect on, the model is asked for MySQL SQL and writes backticks.
        sql = asked.replace('"', "`") if dialect == "1" else asked
        res = execute_space_sql(sql, catalog)
        native = _native(engine, truth)
        if engine.my and dialect == "0":
            # DuckDB SQL keeps DuckDB's text: 'Dihantar' and 'dihantar ' are two values.
            native = native.replace("GROUP BY status", "GROUP BY status, BINARY status")
        want = engine.truth(native)
        got = [tuple(r.values()) for r in res.rows]
        assert len(got) == len(want), what
        for g, w in zip(got, want, strict=True):
            assert all(_same(a, b) for a, b in zip(g, w, strict=True)), (what, g, w)
        assert res.truncated is False


def test_two_tables_with_one_name_stay_two(engine: Engine) -> None:
    if engine.my:
        pytest.skip("a MySQL source is one database, so one name is one table")
    _space(engine, "sp_two")
    catalog = _catalog("sp_two")
    got = execute_space_sql("SELECT COUNT(*) AS n FROM erp.orders", catalog).rows[0]["n"]
    other = execute_space_sql("SELECT COUNT(*) AS n FROM erp.gudang_orders", catalog).rows[0]["n"]
    assert (got, other) == (seed.ORDERS, 777)
    refs = catalog["tables"]["erp.gudang_orders"]["fks"]
    assert refs == [{"column": "sku", "ref": "erp.products", "ref_column": "sku"}]


def test_a_dropped_line_during_an_ask_answers_nothing(
    engine: Engine, cut: Callable[[int], _Cut]
) -> None:
    _space(engine, "sp_cut")
    catalog = _catalog("sp_cut")
    relay = cut(400_000)
    _space(engine, "sp_cut", host="127.0.0.1", port=relay.port)
    catalog["configs_by_id"] = {
        c.source_id: c for c in space_map_store().list_inplace_sources("sp_cut")
    }
    for cfg in catalog["configs_by_id"].values():
        object.__setattr__(cfg, "password", RO_PW)
    with pytest.raises(InplaceQueryError) as err:
        execute_space_sql("SELECT * FROM erp.order_lines", catalog)
    assert err.value.code == "source_connection_lost"


def test_the_ask_route_serves_the_source_figure(
    engine: Engine,
    rig: _AppRig,  # noqa: F811
    shim: _LoopbackShim,  # noqa: F811
) -> None:
    made = rig.client.post("/v1/spaces", json={"name": f"Books {engine.kind}"})
    space_id = str(made.json()["space"]["id"])
    _space(engine, space_id)
    rig.as_person(PERSON)
    ((want,),) = engine.truth("SELECT SUM(amount) FROM order_lines WHERE sku = 'SKU-00007'")
    ((n,),) = engine.truth("SELECT COUNT(*) FROM order_lines WHERE sku = 'SKU-00007'")
    sql = (
        "SELECT SUM(amount) AS total, COUNT(*) AS lines FROM erp.order_lines "
        "WHERE sku = 'SKU-00007'"
    )
    shim.set_script(
        [
            _tool_call_reply("run_sql", {"sql": sql}),
            _return_answer_reply("SKU-00007 sold {f1} over {f2} lines.", [float(want), float(n)]),
            _list_quantities_reply([float(want), float(n)]),
        ]
    )
    env = rig.ask(space_id, "How much did SKU-00007 sell?")
    assert env["abstained"] is False, env
    assert Decimal(str(env["rows"][0]["total"])) == want
    assert env["rows"][0]["lines"] == n
    assert str(round(want)) in env["text"].replace(",", "")
    lineage = json.dumps(env["source_lineage"])
    assert engine.database in lineage and RO_PW not in json.dumps(env)


def test_the_ask_route_says_which_source_did_not_answer(
    engine: Engine,
    rig: _AppRig,  # noqa: F811
    shim: _LoopbackShim,  # noqa: F811
) -> None:
    made = rig.client.post("/v1/spaces", json={"name": f"Shut {engine.kind}"})
    space_id = str(made.json()["space"]["id"])
    _space(engine, space_id, password=WRONG_PW)
    rig.as_person(PERSON)
    shim.set_script([_tool_call_reply("run_sql", {"sql": "SELECT COUNT(*) AS n FROM erp.orders"})])
    env = rig.ask(space_id, "How many orders?")
    assert env["abstained"] is True
    assert f"Company books ({engine.kind}) was not read: its login was refused." in env["text"]
    assert env["sources_offline"][0]["reason"] == "auth"
    assert WRONG_PW not in json.dumps(env)


# ---------------------------------------------------------------- two companies in one question
def test_a_question_over_both_servers_adds_up(engine: Engine) -> None:
    """MariaDB lines joined to PostgreSQL orders. Every figure worked out at one source."""
    if engine.my:
        pytest.skip("run once, from the PostgreSQL side")
    raw = os.environ.get("DMS_TEST_SOURCES_MY", "")
    if not raw:
        pytest.skip("DMS_TEST_SOURCES_MY is not set")
    other = Engine("mysql", json.loads(raw), f"dms_two_{uuid4().hex[:8]}", "", "")
    root = other.connect("mysql")
    root.cursor().execute(f"CREATE DATABASE {other.database} CHARACTER SET utf8mb4")
    try:
        con = other.connect()
        con.autocommit(False)
        seed.load(con, "mysql")
        con.close()
        _space(engine, "sp_both")
        store = space_map_store()
        store.register_inplace_source(
            InplaceSourceConfig(
                source_id="src_my",
                space_id="sp_both",
                alias="shop",
                name="Shop",
                kind="mysql",
                host=other.host,
                port=other.port,
                database=other.database,
                user=other.admin["user"],
                password=other.admin["password"],
            ),
            owner_person_id=PERSON,
            query_person_ids=[PERSON],
            location="HQ",
        )
        reset_inplace_cache()
        catalog = _catalog("sp_both")
        want = engine.truth(
            'SELECT p."group", SUM(m.qty), COUNT(*) FROM stock_moves m '
            'JOIN products p ON p.sku = m.sku GROUP BY p."group" ORDER BY p."group"'
        )
        for sql in (
            # COUNT(*) here counted keys, not rows, once the total was pushed down.
            'SELECT p."group" AS g, SUM(m.qty) AS q, COUNT(*) AS n FROM shop.stock_moves m '
            'JOIN erp.products p ON p.sku = m.sku GROUP BY p."group" ORDER BY p."group"',
            'SELECT p."group" AS g, SUM(m.qty) AS q, COUNT(m.id) AS n FROM shop.stock_moves m '
            'JOIN erp.products p ON p.sku = m.sku GROUP BY p."group" ORDER BY p."group"',
        ):
            res = execute_space_sql(sql, catalog)
            got = [(r["g"], Decimal(str(r["q"])), r["n"]) for r in res.rows]
            assert got == [(a, b, c) for a, b, c in want], sql
            assert {p.kind for p in res.pushed_queries} == {"mysql", "postgresql"}
    finally:
        root.cursor().execute(f"DROP DATABASE {other.database}")
        root.close()


# ---------------------------------------------------------------- what real books also hold
def test_postgres_open_ended_dates_partitions_and_shut_columns(
    engine: Engine, tmp_path: Path
) -> None:
    if engine.my:
        pytest.skip("PostgreSQL only")
    con = engine.connect()
    try:
        con.execute(
            "CREATE SCHEMA more;"
            "CREATE TABLE more.prices (id int, valid_to date, until timestamptz, extra json,"
            " free numeric, tags text[]);"
            "INSERT INTO more.prices VALUES (1, 'infinity', 'infinity', '{\"a\": [1]}', 1.25,"
            " '{x,y}'),"
            " (2, '2026-01-31', '2026-01-31 00:00+08', NULL, 100000000000000000000.5, NULL);"
            "CREATE TABLE more.sales (day date, amount numeric(12,2)) PARTITION BY RANGE (day);"
            "CREATE TABLE more.sales_2025 PARTITION OF more.sales"
            " FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');"
            "INSERT INTO more.sales VALUES ('2025-03-01', 10.10), ('2025-04-01', 5.05);"
            "CREATE TABLE more.staff (id int, name text, pay numeric);"
            "INSERT INTO more.staff VALUES (1, 'Ali', 9);"
            "CREATE TABLE more.secret (id int); INSERT INTO more.secret VALUES (1);"
            "CREATE MATERIALIZED VIEW more.monthly AS"
            " SELECT date_trunc('month', day)::date AS m, sum(amount) AS t"
            " FROM more.sales GROUP BY 1;"
            f"GRANT USAGE ON SCHEMA more TO {engine.user};"
            "GRANT SELECT ON more.prices, more.sales, more.sales_2025, more.monthly"
            f" TO {engine.user};"
            f"GRANT SELECT (id, name) ON more.staff TO {engine.user};"
            f"GRANT INSERT ON more.secret TO {engine.user}"
        )
        names = {t.qualified for t in dbc.list_source_tables(engine.cfg())}
        assert {n for n in names if n.startswith("more.")} == {
            "more.prices",
            "more.sales",  # and not its partition a second time
            "more.staff",  # may be read in part; more.secret may only be written
        }
        extract = dbc.ingest_source_database(
            engine.cfg(),
            tables=["more.prices", "more.sales", "more.monthly"],
            path=tmp_path / "w.duckdb",
        )
        by = {p.source.rsplit(".", 1)[1]: p for p in extract.pulls}
        assert "more.monthly" in extract.views
        rows = _lake(
            tmp_path / "w.duckdb", f"SELECT * FROM {by['prices'].bronze_table} ORDER BY id"
        )
        assert rows[0][1:6] == (
            "infinity",
            "infinity",
            '{"a": [1]}',
            Decimal("1.25"),
            '["x", "y"]',
        )
        assert rows[1][4] == Decimal("100000000000000000000.5")
        assert "valid_to" in by["prices"].untyped_columns
        ((total,),) = _lake(
            tmp_path / "w.duckdb", f"SELECT sum(t) FROM {by['monthly'].bronze_table}"
        )
        assert total == Decimal("15.15")
        # A column this login may not read stops that copy, by name, and nothing is landed.
        with pytest.raises(dbc.SourceConnectionError, match="may not read") as err:
            dbc.ingest_source_table(engine.cfg(), "staff", path=tmp_path / "w.duckdb")
        assert err.value.code == "permission"
        # Live: the other columns still answer, and the open-ended date is what it is.
        _space(engine, "sp_more")
        catalog = _catalog("sp_more")
        assert catalog["tables"]["erp.staff"]["samples"]["name"] == ["Ali"]
        got = execute_space_sql("SELECT name FROM erp.staff", catalog).rows
        assert got == [{"name": "Ali"}]
        got = execute_space_sql("SELECT valid_to FROM erp.prices WHERE id = 1", catalog).rows
        assert got == [{"valid_to": "infinity"}]
        got = execute_space_sql("SELECT SUM(t) AS t FROM erp.monthly", catalog).rows
        assert got == [{"t": 15.15}]
    finally:
        con.execute("DROP SCHEMA IF EXISTS more CASCADE")
        con.close()


def test_mariadb_bits_long_times_and_zero_dates(engine: Engine, tmp_path: Path) -> None:
    if not engine.my:
        pytest.skip("MariaDB only")
    con = engine.connect()
    cur = con.cursor()
    try:
        cur.execute("SET sql_mode = ''")
        cur.execute(
            "CREATE TABLE oddments (id int, yes bit(1), mask bit(8), t time, d date, "
            "big bigint unsigned)"
        )
        cur.execute(
            "INSERT INTO oddments VALUES (1, b'1', b'101', '08:05:00', '2026-01-31', 5), "
            "(2, b'0', b'0', '30:00:00', '0000-00-00', 18446744073709551615)"
        )
        extract = dbc.ingest_source_database(
            engine.cfg(), tables=["oddments"], path=tmp_path / "w.duckdb"
        )
        (pull,) = extract.pulls
        rows = _lake(
            tmp_path / "w.duckdb",
            f"SELECT yes, mask, t, d, big::VARCHAR FROM {pull.bronze_table} ORDER BY id",
        )
        assert rows == [
            (True, "0x05", "08:05:00", "2026-01-31", "5"),
            (False, "0x00", "30:00:00", "0000-00-00", "18446744073709551615"),
        ]
        assert set(pull.untyped_columns) == {"mask", "t", "d"}
    finally:
        cur.execute("DROP TABLE IF EXISTS oddments")
        con.close()


def test_a_refused_login_is_not_tried_again_on_every_question(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dms_executor.inplace_query as iq

    tries: list[str] = []
    real = iq.open_readonly_source

    def _counted(cfg: Any, **kwargs: Any) -> Any:
        tries.append(cfg.source_id)
        return real(cfg, **kwargs)

    monkeypatch.setattr(iq, "open_readonly_source", _counted)
    _space(engine, "sp_lock", password=WRONG_PW)
    for _ in range(4):
        assert _catalog("sp_lock")["offline"][0]["reason"] == "auth"
    assert len(tries) == 1
    monkeypatch.setattr(iq, "DOWN_FOR_S", 0.0)
    assert _catalog("sp_lock")["offline"][0]["reason"] == "auth"
    assert len(tries) == 2


def test_two_columns_with_one_name_are_both_there(engine: Engine) -> None:
    _space(engine, "sp_names")
    sql = (
        "SELECT o.id, c.id FROM erp.orders o JOIN erp.customers c ON c.id = o.customer_id "
        "WHERE o.id = 7"
    )
    (row,) = execute_space_sql(sql, _catalog("sp_names")).rows
    ((order_id, customer_id),) = engine.truth(
        "SELECT o.id, o.customer_id FROM orders o WHERE o.id = 7"
    )
    assert (row["id"], int(row["id_2"])) == (order_id, customer_id)


def test_a_server_that_will_not_go_read_only_is_refused() -> None:
    from dms_executor.inplace_query import _lock_driver_readonly

    class _Stubborn:
        def execute(self, *_a: Any) -> None:
            raise RuntimeError("no")

        def cursor(self) -> _Stubborn:
            return self

        def close(self) -> None:
            return

    for kind in ("postgresql", "mysql"):
        with pytest.raises(InplaceQueryError) as err:
            _lock_driver_readonly(_Stubborn(), kind)
        assert err.value.code == "readonly_unverified"


# ---------------------------------------------------------------- what is saved
def test_the_saved_choices_survive_in_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    """Migration 0018 on a real PostgreSQL: TLS and S3 for connect-v2, settings for the page."""
    import psycopg
    from dms_api.migrate import run_migrations
    from dms_core.control_plane.connect_store import ConnectStore
    from dms_core.control_plane.seed import seed_demo_tenant
    from dms_core.people_map import bind_people_map_postgres, reset_space_maps

    admin = _env("DMS_TEST_SOURCES_PG")
    home = Engine("postgresql", admin, f"dms_cp_{uuid4().hex[:8]}", "", "")
    root = home.connect("postgres")
    root.execute(f"CREATE DATABASE {home.database}")
    url = (
        f"postgresql://{admin['user']}:{admin['password']}@{home.host}:{home.port}/{home.database}"
    )
    try:
        run_migrations(url)
        seed_demo_tenant(url)
        with psycopg.connect(url) as con:
            ((tenant,),) = con.execute("SELECT id::text FROM dms.tenants").fetchall()
        store = ConnectStore(url, tenant)
        monkeypatch.setenv("DMS_CONNECT_S3", "1")
        for kind, place in (("postgresql", "books"), ("s3", "bucket/2025")):
            source_id = str(uuid4())
            store.save_source(
                source_id=source_id,
                space_id="sp",
                connector_id="c",
                kind=kind,
                host="h",
                port=1,
                database=place,
                cred_ref="k",
                mode="live",
                server_version="",
                exposed=["t"],
                chosen=["t"],
                actor="a",
                token_id="t",
                tls=True,
            )
            row = store.get_source(source_id)
            assert row is not None and (row["tls"], row["db"]) == (True, place)
        bind_people_map_postgres(url, tenant)
        maps = space_map_store()
        maps.register_inplace_source(
            InplaceSourceConfig(
                source_id="s1",
                space_id="sp1",
                alias="erp",
                name="ERP",
                kind="postgresql",
                host="h",
                database="d",
                cred_ref="k",
                tables=("public.a b",),
                settings={"mode": "daily", "tls": "verified"},
            )
        )
        maps.change_inplace("sp1", "s1", last_read_at="2026-01-01T00:00:00Z", last_error="auth")
        maps.change_inplace("sp1", "s1", last_error=None)
        maps.clear_memory_cache()
        (cfg,) = maps.list_inplace_sources("sp1")
        assert cfg.settings == {
            "mode": "daily",
            "tls": "verified",
            "last_read_at": "2026-01-01T00:00:00Z",
        }
        assert cfg.tables == ("public.a b",)
        maps.clear_memory_cache()
        assert maps.spaces_with_inplace() == ["sp1"]
        assert maps.forget_inplace("sp1", "s1")
        maps.clear_memory_cache()
        assert maps.list_inplace_sources("sp1") == []
    finally:
        reset_space_maps()
        root.execute(f"DROP DATABASE {home.database} WITH (FORCE)")
        root.close()
