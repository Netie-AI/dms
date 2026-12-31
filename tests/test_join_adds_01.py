"""REPEAT-TOTAL-01: a list over a join may be added up only when nothing in it is repeated.

The scripted model states the total of the list. DMS accepts it when the join repeats none
of that column's figures, and refuses it when it does or when that cannot be proved. Every
total below is worked out by hand from the rows in ``SETUP``.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor.envelope import assert_envelope_valid
from dms_executor.plain_path import reset_cache, run_plain
from test_plain_figure_words_01 import _quantities
from test_plain_path_01 import Script, _answer, _use

SETUP = """
CREATE SCHEMA bronze; SET schema = 'bronze';
CREATE TABLE clients (client VARCHAR PRIMARY KEY, label VARCHAR, credit_limit INTEGER);
INSERT INTO clients VALUES ('A', 'Acme', 900), ('B', 'Borg', 700), ('Z', 'Zeta', 400);
CREATE TABLE inv (id INTEGER PRIMARY KEY, client VARCHAR, day DATE, amount INTEGER);
INSERT INTO inv VALUES (1, 'A', '2026-07-02', 100), (2, 'A', '2026-07-09', 250),
  (3, 'B', '2026-08-03', 75), (4, 'B', '2026-09-04', 330);
CREATE TABLE paid (id INTEGER, invoice INTEGER, sum_paid INTEGER);
INSERT INTO paid VALUES (1, 1, 40), (2, 2, 50), (3, 2, 60), (4, 4, 30);
CREATE TABLE lines (invoice INTEGER, sku VARCHAR, qty INTEGER);
INSERT INTO lines VALUES (1, 'x', 3), (1, 'y', 4), (2, 'x', 5), (3, 'y', 9), (4, 'x', 2);
CREATE TABLE products (sku VARCHAR PRIMARY KEY, product VARCHAR);
INSERT INTO products VALUES ('x', 'Tape'), ('y', 'Rope');
CREATE TABLE depots (depot VARCHAR PRIMARY KEY, budget INTEGER);
INSERT INTO depots VALUES ('N', 500), ('S', 1000);
CREATE TABLE trucks (truck VARCHAR PRIMARY KEY, depot VARCHAR, km INTEGER);
INSERT INTO trucks SELECT 'N' || range, 'N', 10 + range FROM range(3);
INSERT INTO trucks SELECT 'S' || range, 'S', 20 + range FROM range(4);
CREATE TABLE plan (month VARCHAR PRIMARY KEY, target INTEGER);
INSERT INTO plan VALUES ('2026-07', 300), ('2026-08', 90), ('2026-09', 310);
CREATE TABLE codes (code VARCHAR, name VARCHAR);
INSERT INTO codes VALUES ('1', 'One'), ('01', 'One again'), ('2', 'Two');
CREATE TABLE sales (id INTEGER PRIMARY KEY, code VARCHAR, number INTEGER, amount INTEGER);
INSERT INTO sales VALUES (1, '1', 1, 155), (2, '2', 2, 200);
CREATE TABLE visits (seen_at TIMESTAMP, guard VARCHAR);
INSERT INTO visits VALUES ('2026-07-02 08:00:00', 'Ann'), ('2026-07-02 17:00:00', 'Bo'),
  ('2026-07-09 09:00:00', 'Cy');
CREATE TABLE takings (day DATE, till VARCHAR, amount INTEGER);
INSERT INTO takings VALUES ('2026-07-02', 'T1', 155), ('2026-07-09', 'T1', 200);
"""
TABLES = ("clients", "inv", "paid", "lines", "products", "depots", "trucks", "plan", "codes",
          "sales", "visits", "takings")


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "w.duckdb"
    con = duckdb.connect(str(path))
    con.execute(SETUP)
    con.close()
    reset_cache()
    return path


def _ask(db: Path, sql: str, total: int) -> dict[str, Any]:
    said = f"Together that is {total}."

    def step(_messages: Any) -> Any:
        tools = script.calls[-1]["tools"]
        if tools == ["list_quantities"]:
            return _quantities([float(total)])
        if tools == ["return_answer"]:
            return _answer(said, ())
        return _use("run_sql", {"sql": sql}, str(len(script.calls)))

    script = Script([step])
    env = run_plain(
        "Show it",
        warehouse=db,
        grantable={f"bronze.{t}" for t in TABLES},
        dialect="duckdb",
        chat=script,
    )["envelope"]
    assert_envelope_valid(env)
    return env


CLIENT = "JOIN bronze.clients c ON c.client = i.client"
TRUCKS = "FROM bronze.trucks t JOIN bronze.depots d ON d.depot = t.depot"
RIGHT = {
    "invoices_with_the_name": (
        f"SELECT i.id, c.label, i.amount FROM bronze.inv i {CLIENT} ORDER BY i.id", 755),
    "with_using": (
        "SELECT id, label, amount FROM bronze.inv JOIN bronze.clients USING (client) ORDER BY id",
        755),
    "lines_with_the_product": (
        "SELECT l.invoice, p.product, l.qty FROM bronze.lines l "
        "JOIN bronze.products p ON p.sku = l.sku ORDER BY 1, 2", 23),
    "still_to_pay": (
        "WITH p AS (SELECT invoice, SUM(sum_paid) AS got FROM bronze.paid GROUP BY invoice) "
        "SELECT i.id, i.amount - COALESCE(p.got, 0) AS open_amount FROM bronze.inv i "
        "LEFT JOIN p ON p.invoice = i.id ORDER BY i.id", 575),
    "totals_first_then_the_name": (
        "WITH t AS (SELECT client, SUM(amount) AS total FROM bronze.inv GROUP BY client) "
        "SELECT c.label, t.total FROM t JOIN bronze.clients c ON c.client = t.client ORDER BY 1",
        755),
    "target_against_actual": (
        "WITH a AS (SELECT strftime(day, '%Y-%m') AS month, SUM(amount) AS actual "
        "FROM bronze.inv GROUP BY 1) SELECT p.month, p.target, a.actual FROM bronze.plan p "
        "JOIN a ON a.month = p.month ORDER BY 1", 700),
    "join_inside_a_step": (
        f"WITH s AS (SELECT i.id, c.label, i.amount FROM bronze.inv i {CLIENT}) "
        "SELECT label, amount FROM s ORDER BY amount", 755),
    "only_some_clients": (
        f"SELECT i.id, c.label, i.amount FROM bronze.inv i {CLIENT} WHERE i.client IN "
        "(SELECT client FROM bronze.clients WHERE credit_limit > 500) ORDER BY i.id", 755),
    "names_given_at_the_with": (
        "WITH s(client, total) AS (SELECT client, SUM(amount) FROM bronze.inv GROUP BY client) "
        "SELECT c.label, s.total FROM s JOIN bronze.clients c ON c.client = s.client", 755),
    "a_worked_out_key_with_the_second_one": (
        "WITH v AS (SELECT CAST(seen_at AS DATE) AS day, 'T1' AS till, COUNT(*) AS n "
        "FROM bronze.visits GROUP BY 1, 2) SELECT v.n AS visits, t.amount FROM bronze.takings t "
        "JOIN v ON v.day = t.day AND v.till = t.till ORDER BY 2", 355),
    "km_beside_the_depot": (f"SELECT t.truck, d.depot, t.km {TRUCKS} ORDER BY 1", 119),
}


@pytest.mark.parametrize("name", RIGHT)
def test_a_total_that_no_join_repeats_is_accepted(db: Path, name: str) -> None:
    sql, total = RIGHT[name]
    env = _ask(db, sql, total)
    assert env["abstained"] is False, env["text"]
    assert f"Together that is {total}." in env["text"], env["text"]
    assert any(sum(int(r[k]) for r in env["rows"]) == total
               for k in env["rows"][0] if isinstance(env["rows"][0][k], int))


BUDGET = "SELECT t.truck, {what} " + TRUCKS + " ORDER BY 1"
SAME = "FROM bronze.sales s JOIN bronze.codes c ON"
WRONG = {
    "budget_beside_each_truck": (BUDGET.format(what="d.budget"), 5500),
    "budget_without_a_name": (BUDGET.format(what="d.budget + 0"), 5500),
    "budget_with_a_name": (BUDGET.format(what="d.budget + 0 AS b"), 5500),
    "budget_through_a_step": (
        f"WITH s AS (SELECT t.truck, d.budget {TRUCKS}) SELECT truck, budget FROM s ORDER BY 1",
        5500),
    "a_name_used_twice": (
        "SELECT t.truck, t.km AS n, d.budget AS N " + TRUCKS + " ORDER BY 1", 5500),
    "a_star": (f"SELECT * {TRUCKS} ORDER BY truck", 5500),
    "invoice_beside_its_lines": (
        "SELECT l.sku, i.amount FROM bronze.lines l JOIN bronze.inv i ON i.id = l.invoice "
        "ORDER BY 2, 1", 855),
    "credit_limit_beside_invoices": (
        f"SELECT i.id, c.label, c.credit_limit FROM bronze.inv i {CLIENT} ORDER BY 1", 3200),
    "company_total_in_the_expression": (
        "SELECT c.label, i.amount + (SELECT SUM(amount) FROM bronze.inv) AS a "
        f"FROM bronze.inv i {CLIENT} ORDER BY 2", 3775),
    "company_total_in_a_step": (
        "WITH s AS (SELECT i.client, i.amount + (SELECT SUM(amount) FROM bronze.inv) AS a "
        "FROM bronze.inv i) SELECT c.label, s.a FROM s JOIN bronze.clients c "
        "ON c.client = s.client ORDER BY 2", 3775),
    "key_converted": (f"SELECT c.name, s.amount {SAME} CAST(c.code AS INTEGER) = s.number", 510),
    "key_converted_both_sides": (
        f"SELECT c.name, s.amount {SAME} CAST(c.code AS INTEGER) = CAST(s.code AS INTEGER)", 510),
    "key_converted_by_the_database": (f"SELECT c.name, s.amount {SAME} c.code = s.number", 510),
    "key_converted_in_a_step": (
        "WITH c AS (SELECT CAST(code AS INTEGER) AS k, name FROM bronze.codes) "
        "SELECT c.name, s.amount FROM bronze.sales s JOIN c ON c.k = s.number", 510),
    "key_converted_in_a_grouped_step": (
        "WITH c AS (SELECT CAST(code AS INTEGER) AS k, name FROM bronze.codes GROUP BY 1, 2) "
        "SELECT c.name, s.amount FROM bronze.sales s JOIN c ON c.k = s.number", 510),
    "time_cut_to_a_day_in_a_grouped_step": (
        "WITH v AS (SELECT CAST(seen_at AS DATE) AS day, guard FROM bronze.visits GROUP BY 1, 2) "
        "SELECT v.guard, t.amount FROM bronze.takings t JOIN v ON v.day = t.day", 510),
    "company_total_named_at_the_with": (
        "WITH s(client, total) AS (SELECT client, amount + (SELECT SUM(amount) FROM bronze.inv) "
        "FROM bronze.inv) SELECT c.label, s.total FROM s JOIN bronze.clients c "
        "ON c.client = s.client ORDER BY 2", 3775),
    "highest_named_at_the_with": (
        "WITH s(client, top) AS (SELECT client, MAX(amount) FROM bronze.inv GROUP BY client) "
        "SELECT c.label, s.top FROM s JOIN bronze.clients c ON c.client = s.client", 580),
    "average_named_at_the_with": (
        "WITH s(client, mean) AS (SELECT client, CAST(AVG(amount) AS INTEGER) FROM bronze.inv "
        "GROUP BY client) SELECT c.label, s.mean FROM s JOIN bronze.clients c "
        "ON c.client = s.client", 377),
    "pair_compared_in_a_later_left_join": (
        "SELECT i.amount, p.product FROM bronze.inv i CROSS JOIN bronze.products p "
        "LEFT JOIN bronze.sales s ON s.id = i.id AND i.client = p.sku", 1510),
    "key_converted_in_where": (
        "SELECT c.name, s.amount FROM bronze.sales s, bronze.codes c "
        "WHERE CAST(c.code AS INTEGER) = s.number", 510),
}


@pytest.mark.parametrize("name", WRONG)
def test_a_repeated_figure_is_never_added_up(db: Path, name: str) -> None:
    sql, total = WRONG[name]
    con = duckdb.connect(str(db), read_only=True)
    rows = con.execute(sql).fetchall()
    con.close()
    held = [sum(c) for c in zip(*rows, strict=True) if all(type(x) is int for x in c)]
    assert total in held  # the wrong total is what the cells add up to
    env = _ask(db, sql, total)
    assert "Together" not in env["text"], env["text"]
    assert str(total) not in env["text"].replace(",", ""), env["text"]


def test_without_a_file_or_a_known_table_nothing_is_proved(db: Path) -> None:
    from types import SimpleNamespace

    from dms_executor.join_adds import proof

    sql = f"SELECT i.id, c.label, i.amount FROM bronze.inv i {CLIENT}"

    def table(name: str, **columns: str) -> dict[str, Any]:
        return {"name": name, "columns": [{"name": k, "type": v} for k, v in columns.items()]}

    inv = table("bronze.inv", id="INTEGER", client="VARCHAR", amount="INTEGER")
    clients = table("bronze.clients", client="VARCHAR", label="VARCHAR")

    def proved(path: Any, *infos: dict[str, Any], text: str = sql, col: str = "amount") -> bool:
        tables = {str(i["name"]): i for i in infos}
        mapped = {"path": path, "dialect": "duckdb", "tables": tables}
        return proof(SimpleNamespace(mapped=mapped))(text, col)

    assert proved(db, inv, clients) is True
    assert proved(None, inv, clients) is False
    assert proved(db.with_name("gone.duckdb"), inv, clients) is False
    assert proved(db, inv) is False
    assert proved(db, inv, {**clients, "in_place": True}) is False
    assert proved(db, inv, table("bronze.clients", label="VARCHAR")) is False
    assert proved(db, inv, clients, text="SELECT FROM WHERE") is False
    assert proved(db, inv, clients, col="total") is False
    assert proof(SimpleNamespace())(sql, "amount") is False


def test_two_people_asking_at_once_do_not_share_the_proof(tmp_path: Path) -> None:
    """One statement, two databases: the client is listed once in one, twice in the other."""
    from types import SimpleNamespace

    from dms_executor.join_adds import proof

    sql = "SELECT c.label, i.amount FROM bronze.inv i JOIN bronze.c c ON c.client = i.client"
    tables = {
        "bronze.inv": {"name": "bronze.inv", "columns": [
            {"name": "client", "type": "VARCHAR"}, {"name": "amount", "type": "INTEGER"}]},
        "bronze.c": {"name": "bronze.c", "columns": [
            {"name": "client", "type": "VARCHAR"}, {"name": "label", "type": "VARCHAR"}]},
    }
    asks = []
    for times in (1, 2):
        path = tmp_path / f"{times}.duckdb"
        con = duckdb.connect(str(path))
        con.execute("CREATE SCHEMA bronze; CREATE TABLE bronze.inv (client VARCHAR, amount INT)")
        con.execute("CREATE TABLE bronze.c (client VARCHAR, label VARCHAR)")
        con.execute(f"INSERT INTO bronze.c SELECT 'A', 'Acme' FROM range({times})")
        con.close()
        mapped = {"path": path, "dialect": "duckdb", "tables": tables}
        asks.append(proof(SimpleNamespace(mapped=mapped)))
    got: dict[int, bool] = {}
    threads = [
        threading.Thread(target=lambda n=n: got.update({n: asks[n](sql, "amount")}))
        for n in (0, 1)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert got == {0: True, 1: False}
