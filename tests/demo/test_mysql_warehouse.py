"""Malaysia MySQL warehouse fixture (ticket 96): seed, gold pack, split, connect proof.

Offline here: MySQL 8 is not in CI, so gold is reproduced on DuckDB from the MySQL
gold SQL (sqlglot transpile) and cross-checked against answers computed in plain
Python from the generated rows. The live MySQL legs run only when ``MYSQL_WH_LIVE=1``
and a loaded server is reachable (scripts/demo/mysql_warehouse/README.md).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import types
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SEED_DIR = ROOT / "scripts" / "demo" / "mysql_warehouse"
EVAL_DIR = ROOT / "eval" / "mysql_warehouse"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


seed = _load("mysql_warehouse_seed", SEED_DIR / "seed.py")
gold = _load("mysql_warehouse_gold", EVAL_DIR / "gold.py")
load_mod = _load("mysql_warehouse_load", SEED_DIR / "load.py")
proof = _load("mysql_warehouse_connect_proof", SEED_DIR / "connect_proof.py")

FINGERPRINT = json.loads((EVAL_DIR / "seed_fingerprint.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def data() -> Any:
    return seed.generate(seed.DEFAULT_SEED)


@pytest.fixture(scope="module")
def duck(data: Any, tmp_path_factory: pytest.TempPathFactory) -> Any:
    path = tmp_path_factory.mktemp("mwh") / "mwh.duckdb"
    seed.load_duckdb(data, path, memory_limit="512MB")
    engine = gold.DuckEngine(path)
    yield engine
    engine.close()


def _tuning_gold() -> dict[str, Any]:
    return json.loads((EVAL_DIR / "tuning" / "gold_answers.json").read_text("utf-8"))["answers"]


# --------------------------------------------------------------------------------------
# Seed
# --------------------------------------------------------------------------------------


def test_seed_is_deterministic_and_matches_the_committed_fingerprint(data: Any) -> None:
    fp = seed.fingerprint(data)
    assert fp["tables"] == FINGERPRINT["tables"]
    assert seed.dump_sha256(data) == FINGERPRINT["mysql_dump_sha256"]
    # A different seed is a different dataset, so the fingerprint really pins the rows.
    other = seed.fingerprint(seed.generate(seed.DEFAULT_SEED + 1))
    assert other["tables"]["order_lines"]["sha256"] != fp["tables"]["order_lines"]["sha256"]


def test_seed_covers_every_ticket_table_with_twelve_months_or_more(data: Any) -> None:
    for name in (
        "warehouses", "zones", "locations", "skus", "suppliers", "inbound_receipts",
        "outbound_orders", "order_lines", "stock_movements", "daily_stock_snapshots",
        "cycle_counts",
    ):  # fmt: skip
        assert data.rows[name], name
    sku_cols = seed.TABLES["skus"].col_names
    for col in ("reorder_point", "lead_time_days", "unit_cost"):
        assert col in sku_cols
    days = {r[0] for r in data.rows["daily_stock_snapshots"]}
    assert min(days) == date(2025, 1, 1) and max(days) == date(2026, 11, 30)
    months = {(d.year, d.month) for d in days}
    assert len(months) >= 12


def test_stock_ledger_ties_out_to_the_snapshots(data: Any) -> None:
    """Every nightly on-hand equals the running sum of movements up to that day."""
    delta: dict[tuple[date, int, int], int] = defaultdict(int)
    for _id, ts, wid, _loc, sku, _type, qty, _ref in data.rows["stock_movements"]:
        delta[(ts.date(), wid, sku)] += qty
    running: dict[tuple[int, int], int] = defaultdict(int)
    mismatches = 0
    for day, wid, sku, on_hand, _on_order in sorted(data.rows["daily_stock_snapshots"]):
        running[(wid, sku)] += delta.pop((day, wid, sku), 0)
        if running[(wid, sku)] != on_hand:
            mismatches += 1
    assert mismatches == 0
    assert not delta, "movements on a day with no snapshot"


def test_a_few_skus_head_to_stockout_and_the_seasons_show(data: Any) -> None:
    end = seed.END
    by_sku = {s.sku_id: s for s in data.skus}
    zero_end = [r for r in data.rows["daily_stock_snapshots"] if r[0] == end and r[3] == 0]
    assert 1 <= len(zero_end) <= 15
    # The planted surge SKUs, not chance, are most of the end-of-period stockouts.
    surge = [r for r in zero_end if by_sku[r[2]].profile == "surge"]
    assert len(surge) * 2 > len(zero_end)
    shipped: dict[tuple[int, int], int] = defaultdict(int)
    orders = {o[0]: o for o in data.rows["outbound_orders"]}
    for _lid, oid, _n, _sku, _q, qty_shipped, _p in data.rows["order_lines"]:
        d = orders[oid][4]
        shipped[(d.year, d.month)] += qty_shipped
    # Year end and the Hari Raya run-up beat the quiet months either side.
    assert shipped[(2025, 12)] > shipped[(2025, 11)]
    assert shipped[(2026, 3)] > shipped[(2026, 2)]


def test_dump_splits_into_statements_the_loader_can_run(data: Any) -> None:
    text = "".join(seed.iter_mysql_dump(data))
    statements = list(load_mod.iter_statements(text.splitlines(keepends=True)))
    assert all(s.rstrip().endswith(";") for s in statements)
    creates = [s for s in statements if s.startswith("CREATE TABLE")]
    assert len(creates) == len(seed.SCHEMA)
    inserted: dict[str, int] = defaultdict(int)
    for s in statements:
        m = re.match(r"INSERT INTO `(\w+)`", s)
        if m:
            inserted[m.group(1)] += s.count("\n(")  # one row per line, first after VALUES
    assert dict(inserted) == {t: v["rows"] for t, v in FINGERPRINT["tables"].items()}
    assert "ONLY_FULL_GROUP_BY" not in text  # the stock sql_mode is left alone


# --------------------------------------------------------------------------------------
# Gold pack
# --------------------------------------------------------------------------------------


def test_split_is_recorded_and_the_manifest_holds() -> None:
    assert gold.verify_split() == []
    assert gold.verify_manifest() == []
    split = json.loads((EVAL_DIR / "SPLIT.json").read_text(encoding="utf-8"))
    assert split["heldout_n"] == 15 and split["tuning_n"] == 25
    categories = {str(q["category"]) for q in gold.all_questions()}
    held_cats = {str(q["category"]) for q in gold.load_questions("heldout")}
    assert held_cats == categories  # every category has held-out coverage


def test_gold_sql_is_one_mysql_read_each() -> None:
    import sqlglot
    from sqlglot import exp

    questions = gold.all_questions()
    assert len(questions) == 40
    assert len({q["id"] for q in questions}) == 40
    for q in questions:
        trees = sqlglot.parse(q["sql"], read="mysql")
        assert len(trees) == 1 and isinstance(trees[0], exp.Query), q["id"]
        assert "CURRENT_DATE" not in q["sql"].upper() and "NOW()" not in q["sql"].upper()


def test_gold_reproduces_from_the_seed_on_duckdb(duck: Any) -> None:
    assert gold.check_fingerprint(duck) == []
    for split in gold.SPLITS:
        questions = gold.load_questions(split)
        committed = json.loads(gold.gold_path(split).read_text(encoding="utf-8"))
        assert committed["dialect_of_gold_sql"] == "mysql"
        assert committed["verified_on_mysql"] is False
        assert gold.compare(committed["answers"], gold.compute(duck, questions), questions) == []
        for q in questions:
            assert committed["answers"][q["id"]]["row_count"] >= 1, q["id"]


def _rows(answer_id: str) -> list[list[Any]]:
    return _tuning_gold()[answer_id]["rows"]


def test_gold_matches_answers_computed_in_python_from_the_rows(data: Any) -> None:
    """Independent of SQL and of the transpiler: a few tuning answers, recomputed."""
    wh = {r[0]: r for r in data.rows["warehouses"]}
    sku = {s.sku_id: s for s in data.skus}
    last = [r for r in data.rows["daily_stock_snapshots"] if r[0] == seed.END]

    on_hand: dict[str, int] = defaultdict(int)
    value: dict[str, Decimal] = defaultdict(Decimal)
    for _d, wid, sid, qty, _oo in last:
        on_hand[wh[wid][2]] += qty
        value[wh[wid][2]] += qty * sku[sid].unit_cost
    assert {r[0]: r[1] for r in _rows("mwh_01")} == dict(on_hand)
    assert {r[0]: Decimal(r[1]) for r in _rows("mwh_08")} == dict(value)

    zero = sorted((sku[sid].code, wh[wid][1]) for _d, wid, sid, qty, _oo in last if qty == 0)
    assert sorted((r[0], r[2]) for r in _rows("mwh_18")) == zero

    lead: dict[str, list[int]] = defaultdict(list)
    sup = {r[0]: r[2] for r in data.rows["suppliers"]}
    for r in data.rows["inbound_receipts"]:
        if r[7] is not None and r[7].year == 2026:
            lead[sup[r[2]]].append((r[7] - r[5]).days)
    for name, n, avg in _rows("mwh_23"):
        assert n == len(lead[name])
        assert abs(avg - sum(lead[name]) / len(lead[name])) <= 0.05

    orders = {o[0]: o for o in data.rows["outbound_orders"]}
    complete: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for o in orders.values():
        if o[7] in ("shipped", "partial") and o[4].year == 2026:
            complete[wh[o[3]][1]][1] += 1
            complete[wh[o[3]][1]][0] += o[7] == "shipped"
    for code, pct in _rows("mwh_30"):
        done, total = complete[code]
        assert abs(pct - 100 * done / total) <= 0.005

    moved: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for _id, ts, wid, _loc, _sku, mtype, qty, _ref in data.rows["stock_movements"]:
        if date(2026, 7, 1) <= ts.date() < date(2026, 10, 1):
            if mtype == "RECEIPT":
                moved[wh[wid][1]][0] += qty
            elif mtype == "SHIPMENT":
                moved[wh[wid][1]][1] -= qty
    assert {r[0]: [r[1], r[2]] for r in _rows("mwh_36")} == dict(moved)


# --------------------------------------------------------------------------------------
# Founder rule: the fixture stays out of product code
# --------------------------------------------------------------------------------------


def test_no_warehouse_fixture_names_in_packages_or_apps() -> None:
    markers = ("mysql_warehouse", "Pantai Timur", "Shah Alam DC", "mwh_", "SKU-100")
    offenders = []
    for root in (ROOT / "packages", ROOT / "apps"):
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".md", ".yaml", ".json", ".txt"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            offenders += [f"{path.relative_to(ROOT)}: {m}" for m in markers if m in text]
    assert offenders == []


# --------------------------------------------------------------------------------------
# Connect proof (offline: a stand-in driver; live: MYSQL_WH_LIVE=1)
# --------------------------------------------------------------------------------------


class _DriverError(Exception):
    pass


class _FakeCursor:
    def __init__(self, con: _FakeMySQL) -> None:
        self.con = con
        self.description: list[tuple[str]] | None = None
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        con = self.con
        con.log.append(sql)
        text = " ".join(sql.split())
        upper = text.upper()
        self.description, self._rows = None, []
        if "READ ONLY" in upper or "TRANSACTION_READ_ONLY = 1" in upper:
            con.read_only = True
        elif upper.startswith("SELECT VERSION()"):
            self._rows = [("8.0.40",)]
        elif "INFORMATION_SCHEMA.TABLES" in upper:
            self._rows = [(params[0], name) for name in sorted(con.counts)]
        elif upper.startswith("EXPLAIN"):
            self._rows = [(json.dumps({"query_block": {"cost_info": {"query_cost": "12.5"}}}),)]
        elif upper.startswith("SHOW GRANTS"):
            self._rows = [("GRANT SELECT, SHOW VIEW ON `mwh`.* TO `dms_ro`@`%`",)]
        elif upper.startswith("UPDATE"):
            if con.read_only:
                raise _DriverError(1792, "read only transaction")
            if not con.grant_allows_write:
                raise _DriverError(1142, "UPDATE command denied")
        elif "COUNT(*)" in upper:
            m = re.search(r"FROM mwh\.(\w+)", text)
            assert m is not None, text
            self.description = [("n",)]
            self._rows = [(con.counts[m.group(1)],)]
        else:
            raise AssertionError(f"unexpected SQL in fake: {text}")

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def close(self) -> None:
        pass


class _FakeMySQL:
    def __init__(self, counts: dict[str, int], grant_allows_write: bool, log: list[str]) -> None:
        self.counts = counts
        self.grant_allows_write = grant_allows_write
        self.read_only = False
        self.log = log

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


def _fake_driver(monkeypatch: pytest.MonkeyPatch, *, grant_allows_write: bool) -> list[str]:
    counts = {t: v["rows"] for t, v in FINGERPRINT["tables"].items()}
    log: list[str] = []
    module = types.ModuleType("pymysql")
    module.connect = lambda **_kw: _FakeMySQL(counts, grant_allows_write, log)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pymysql", module)
    monkeypatch.delenv("DMS_HARNESS_SEC", raising=False)
    return log


def _run_proof() -> dict[str, Any]:
    return proof.run_proof(
        host="127.0.0.1", port=3307, database="mwh", user="dms_ro", password="pw-not-real",
        tls="off",
    )  # fmt: skip


def test_connect_proof_passes_when_every_layer_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    log = _fake_driver(monkeypatch, grant_allows_write=False)
    report = _run_proof()
    assert report["ok"] is True, report["checks"]
    assert report["row_counts"] == {t: v["rows"] for t, v in FINGERPRINT["tables"].items()}
    # INTO OUTFILE does not parse in sqlglot's MySQL reader: refused as unparsed.
    assert set(report["guard_refusals"].values()) <= {
        "statement_not_allowed", "multi_statement", "ungranted:unparsed",
    }  # fmt: skip
    assert report["session_write"] == {
        "refused": True, "errno": 1792, "meaning": "read_only_transaction",
    }  # fmt: skip
    assert report["grant_write"]["errno"] == 1142
    # The guard stopped every write shape before the driver saw it.
    for sql in proof.guard_probes("mwh").values():
        assert sql not in log
    assert "pw-not-real" not in json.dumps(report)
    assert os.environ.get("DMS_HARNESS_SEC") is None  # restored


def test_connect_proof_fails_when_the_login_can_write(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_driver(monkeypatch, grant_allows_write=True)
    report = _run_proof()
    assert report["ok"] is False
    assert report["checks"]["grant_refuses_write"] is False
    assert report["grant_write"]["meaning"] == "write_accepted"


@pytest.mark.skipif(
    os.environ.get("MYSQL_WH_LIVE") != "1",
    reason="live MySQL 8 leg: set MYSQL_WH_LIVE=1 with a loaded server (README)",
)
def test_live_mysql_connect_proof_and_gold() -> None:
    env = {**os.environ}
    for script in (
        [str(SEED_DIR / "connect_proof.py")],
        [str(EVAL_DIR / "gold.py"), "--engine", "mysql", "--check"],
    ):
        proc = subprocess.run(
            [sys.executable, *script], env=env, capture_output=True, text=True, check=False
        )
        assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-2000:]
