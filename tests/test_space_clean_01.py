"""SPACE-CLEAN-01 (PRD 1b): see what is wrong in a Space's tables, apply with one
press, undo.

Each test asserts what the person is shown (sentences, counts, the table read)
and the rows that come back from the lake, not only the SQL.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
import pytest
from dms_executor import source_book, space_clean
from dms_executor.demo_warehouse import connect_file

SPACE = "sp-1"


def _exec(path: Path, *sql: str) -> None:
    con = connect_file(path)
    try:
        for statement in sql:
            con.execute(statement)
    finally:
        con.close()


def _rows(path: Path, sql: str) -> list[tuple[Any, ...]]:
    con = connect_file(path, write=False)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


MESSY = """
CREATE TABLE bronze.orders AS SELECT * FROM (VALUES
  ('A1', ' Kuala Lumpur', 'RM 1,234.50', '2024-01-05', '03/04/2024', 'paid', 'x'),
  ('A1', ' Kuala Lumpur', 'RM 1,234.50', '2024-01-05', '03/04/2024', 'paid', 'x'),
  ('A2', 'KUALA LUMPUR', '-20', '2024-01-06', '25/12/2024', 'dibatalkan', 'y'),
  ('A3', 'Kuala Lumpur', '30', '1800-01-01', '01/02/2024', 'paid', 'z'),
  (NULL, 'Pulau Pinang', '40', '2024-02-01', '05/06/2024', 'paid', 'w'),
  ('A5', 'Pulau Pinang', 'abc', '2024-02-02', '07/08/2024', 'paid', 'v'),
  ('A6', '槟城', '50', '2024-02-03', '09/10/2024', 'paid', 'u'),
  ('A7', '槟城', '60', '2024-02-04', '11/10/2024', 'paid', 't'),
  ('A8', 'Pulau Pinang', '70', '2024-02-05', '12/10/2024', 'paid', 's'),
  ('A9', 'Pulau Pinang', '80', '2024-02-06', '12/11/2024', 'paid', 'r'),
  ('B1', 'Pulau Pinang', '90', '2024-02-07', '10/11/2024', 'paid', 'q'),
  ('B2', 'Pulau Pinang', '100', '2024-02-08', '09/11/2024', 'paid', 'p'),
  ('B3', 'Pulau Pinang', '110', '2024-02-09', '08/11/2024', 'paid', 'o'),
  ('B4', 'Pulau Pinang', '120', '2024-02-10', '07/11/2024', 'paid', 'n'),
  ('B5', 'Pulau Pinang', '130', '2024-02-11', '06/11/2024', 'paid', 'm'),
  ('B6', 'Pulau Pinang', '140', '2024-02-12', '05/11/2024', 'paid', 'l'),
  ('B7', 'Pulau Pinang', '150', '2024-02-13', '04/11/2024', 'paid', 'k'),
  ('B8', 'Pulau Pinang', '160', '2024-02-14', '03/11/2024', 'paid', 'j'),
  ('B9', 'Pulau Pinang', '170', '2024-02-15', '02/11/2024', 'paid', 'i'),
  ('C1', 'Pulau Pinang', '180', '2024-02-16', '01/11/2024', 'paid', 'h')
) v(id, "city name", amount, "order-date", "ship date", status, "we""ird")
"""


def _lake(tmp_path: Path) -> Path:
    path = tmp_path / "clean.duckdb"
    _exec(
        path,
        "CREATE SCHEMA bronze",
        MESSY,
        "CREATE TABLE bronze.qty (sku VARCHAR, qty DOUBLE, made DATE)",
        "INSERT INTO bronze.qty VALUES ('k1', -2, DATE '2024-01-01'), "
        "('k2', 'inf', DATE '1850-01-01'), "
        "('k3', 4, DATE '2024-03-01')",
        "CREATE TABLE bronze.empty (a VARCHAR, b INTEGER)",
        "CREATE TABLE bronze.secret (x VARCHAR)",
        "INSERT INTO bronze.secret VALUES ('not this space')",
    )
    return path


GRANTS = {"bronze.orders", "bronze.qty", "bronze.empty"}


@pytest.fixture(autouse=True)
def _reset(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    space_clean.reset()
    monkeypatch.setenv("DMS_LAKE_MEMORY_LIMIT", "512MB")
    yield
    space_clean.reset()


def _by_id(scan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["id"]: f for f in scan["findings"]}


def _bronze_digest(path: Path, table: str = "bronze.orders") -> tuple[int, str]:
    rows = _rows(path, f"SELECT * FROM {table} ORDER BY ALL")
    return len(rows), hashlib.sha256(repr(rows).encode()).hexdigest()


# --- the flag ----------------------------------------------------------------------


def test_flag_is_off_unless_the_digit_one(monkeypatch: pytest.MonkeyPatch) -> None:
    import dms_api.app as app_mod

    for value in (None, "true", "on", "0", " 1"):
        if value is None:
            monkeypatch.delenv(space_clean.FLAG, raising=False)
        else:
            monkeypatch.setenv(space_clean.FLAG, value)
        assert space_clean.enabled() is False
        paths = {getattr(r, "path", "") for r in app_mod.create_app().routes}
        assert not any("/clean" in p for p in paths), value
    monkeypatch.setenv(space_clean.FLAG, "1")
    assert space_clean.enabled() is True


# --- what a look finds -------------------------------------------------------------


def test_a_look_finds_every_kind_with_column_example_and_rows(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    scan = space_clean.scan_table(lake, "bronze.orders")
    found = _by_id(scan)
    assert scan["rows"] == 20 and scan["columns"] == 7

    assert found["duplicate_rows"]["rows"] == 1
    assert found["duplicate_rows"]["before"].startswith("A1")
    assert found["blank_key:id"]["rows"] == 1

    spaces = found["extra_spaces:city name"]
    assert (spaces["rows"], spaces["before"], spaces["after"]) == (
        2,
        " Kuala Lumpur",
        "Kuala Lumpur",
    )
    case = found["letter_case:city name"]
    assert (case["rows"], case["before"], case["after"]) == (1, "KUALA LUMPUR", "Kuala Lumpur")

    date = found["date_as_text:order-date"]
    assert date["action"] == "fix" and date["after"] == date["before"]
    impossible = found["impossible_dates:order-date"]
    # A date that old reads like a birth date, so the PII pass withholds the example.
    assert impossible["rows"] == 1 and impossible["action"] == "set_aside"
    assert impossible["before"] in {"1800-01-01", None}

    mixed = found["mixed_date_order:ship date"]
    assert mixed["action"] == "ask" and mixed["after"] is None
    assert set(mixed["choices"]) == {"day_first", "month_first"}
    before = mixed["before"]
    assert mixed["choices"]["day_first"] != mixed["choices"]["month_first"], before
    assert mixed["detail"]["day_first_only"] >= 1  # 25/12/2024 reads only day first

    assert found["cancelled_lines:status"]["action"] == "name"
    assert found["cancelled_lines:status"]["before"] == "dibatalkan"
    # amount has one value that is not a number, under the share that proposes a fix
    assert "number_as_text:amount" in found
    assert found["number_as_text:amount"]["before"] == "RM 1,234.50"
    assert found["number_as_text:amount"]["after"] == "1234.5"
    assert found["number_as_text:amount"]["detail"]["not_read"] == 1
    assert found["negative_values:amount"]["action"] == "name"

    # A code is not a number: A1 is never read as 1.
    assert "number_as_text:id" not in found
    assert scan["not_checked"][0]["kind"] == "spelled_several_ways"
    assert "dms#1121" in scan["not_checked"][0]["why"]


def test_numbers_with_negatives_and_impossible_values_are_found(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    found = _by_id(space_clean.scan_table(lake, "bronze.qty"))
    assert (
        found["negative_values:qty"]["rows"] == 1
        and found["negative_values:qty"]["action"] == "name"
    )
    assert found["impossible_numbers:qty"]["rows"] == 1
    assert found["impossible_dates:made"]["rows"] == 1


def test_a_look_reads_and_reports_rows_slice_by_slice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _lake(tmp_path)
    monkeypatch.setattr(space_clean, "SCAN_SLICE_ROWS", 6)
    seen: list[dict[str, Any]] = []
    space_clean.scan_table(lake, "bronze.orders", progress=lambda p: seen.append(dict(p)))
    read = [p["rows_read"] for p in seen if p["step"] == "reading"]
    assert read == [6, 12, 18, 20]
    assert seen[0] == {"step": "counted", "rows_read": 0, "rows_total": 20}


def test_an_empty_table_has_nothing_to_propose(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    scan = space_clean.scan_table(lake, "bronze.empty")
    assert scan["rows"] == 0 and scan["findings"] == []
    with pytest.raises(space_clean.CleanProblem) as got:
        space_clean.apply_fixes(
            lake, space_id=SPACE, grant="bronze.empty", scan=scan, chosen=[], choices={}, actor="s"
        )
    assert got.value.to_dict()["said"] == "No fix was chosen, so nothing was changed."


def test_a_personal_value_is_not_shown_as_an_example(tmp_path: Path) -> None:
    lake = tmp_path / "pii.duckdb"
    _exec(
        lake,
        "CREATE SCHEMA bronze",
        "CREATE TABLE bronze.people (email VARCHAR, n INTEGER)",
        "INSERT INTO bronze.people VALUES (' ana@example.com', 1), ('bo@example.com', 2)",
    )
    found = _by_id(space_clean.scan_table(lake, "bronze.people"))
    f = found["extra_spaces:email"]
    assert f["rows"] == 1 and f["before"] is None and f["after"] is None
    assert f["detail"]["example_withheld"] == "personal"


# --- apply and undo --------------------------------------------------------------


def _all_fixes(scan: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    chosen = [f["id"] for f in scan["findings"]]
    choices = {f["id"]: "day_first" for f in scan["findings"] if f["kind"] == "mixed_date_order"}
    return chosen, choices


def test_dates_that_read_two_ways_are_asked_not_guessed(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    scan = space_clean.scan_table(lake, "bronze.orders")
    chosen, _ = _all_fixes(scan)
    with pytest.raises(space_clean.CleanProblem) as got:
        space_clean.apply_fixes(
            lake,
            space_id=SPACE,
            grant="bronze.orders",
            scan=scan,
            chosen=chosen,
            choices={},
            actor="s",
        )
    assert got.value.to_dict()["said"] == "Some dates can be read two ways, so nothing was changed."
    kept, _aside = space_clean.output_names(SPACE, "orders")
    assert _rows(
        lake,
        f"SELECT COUNT(*) FROM information_schema.tables WHERE table_name = '{kept.split('.')[1]}'",
    ) == [(0,)]


def test_month_first_sets_aside_the_dates_it_cannot_read(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    scan = space_clean.scan_table(lake, "bronze.orders")
    out = space_clean.apply_fixes(
        lake,
        space_id=SPACE,
        grant="bronze.orders",
        scan=scan,
        chosen=["mixed_date_order:ship date"],
        choices={"mixed_date_order:ship date": "month_first"},
        actor="s",
    )
    aside = _rows(
        lake, f'SELECT "ship date", _set_aside_reason FROM {out["aside_table"]} ORDER BY 1'
    )
    assert ("25/12/2024", "date_not_month_first") in aside
    kept = dict(_rows(lake, f"SELECT id, \"ship date\" FROM {out['kept_table']} WHERE id = 'A3'"))
    assert str(kept["A3"]) == "2024-01-02"  # 01/02/2024, month first


def test_apply_balances_names_each_set_aside_row_and_leaves_the_source(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    bronze_before = _bronze_digest(lake)
    scan = space_clean.scan_table(lake, "bronze.orders")
    chosen, choices = _all_fixes(scan)
    out = space_clean.apply_fixes(
        lake,
        space_id=SPACE,
        grant="bronze.orders",
        scan=scan,
        chosen=chosen,
        choices=choices,
        actor="s",
    )
    assert out["rows_in"] == 20
    assert out["rows_in"] == out["rows_kept"] + out["rows_set_aside"]
    reasons = {(r["reason"], r["column"]): r["rows"] for r in out["set_aside"]}
    assert reasons == {
        ("duplicate_row", None): 1,
        ("blank_key", "id"): 1,
        ("impossible_date", "order-date"): 1,
        ("not_a_number", "amount"): 1,
    }
    # Every set-aside row is there, as it was, with its reason.
    aside = _rows(
        lake, f"SELECT id, amount, _set_aside_reason FROM {out['aside_table']} ORDER BY 3"
    )
    assert sorted(r[2] for r in aside) == [
        "blank_key",
        "duplicate_row",
        "impossible_date",
        "not_a_number",
    ]
    assert ("A5", "abc", "not_a_number") in aside

    kept = _rows(
        lake,
        'SELECT id, "city name", amount, "order-date", "ship date", status, "we""ird" '
        f'FROM {out["kept_table"]}',
    )
    assert len(kept) == 16
    by_id = {r[0]: r for r in kept}
    assert by_id["A1"][1] == "Kuala Lumpur" and str(by_id["A1"][2]) == "1234.50"
    assert by_id["A2"][1] == "Kuala Lumpur" and str(by_id["A2"][2]) == "-20.00"
    assert by_id["A2"][5] == "dibatalkan"  # named, never dropped by DMS itself
    assert str(by_id["A1"][4]) == "2024-04-03" and str(by_id["A2"][4]) == "2024-12-25"
    assert by_id["A6"][1] == "槟城"
    # No value silently became empty.
    for row in kept:
        assert all(v is not None for v in row), row

    assert _bronze_digest(lake) == bronze_before
    got = space_clean.receipt(lake, space_id=SPACE, grant="bronze.orders")
    assert got["state"] == "recorded"
    assert got["receipt"]["source_rows"] == 20 and got["receipt"]["reconciled"] is True
    assert got["receipt"]["quarantine_table"] == out["aside_table"]


def test_undo_brings_back_the_earlier_figure_and_names_the_table_read(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    before = space_clean.figure(lake, space_id=SPACE, grant="bronze.orders")
    assert before == {"table": "bronze.orders", "table_read": "bronze.orders", "rows": 20}
    scan = space_clean.scan_table(lake, "bronze.orders")
    chosen, choices = _all_fixes(scan)
    out = space_clean.apply_fixes(
        lake,
        space_id=SPACE,
        grant="bronze.orders",
        scan=scan,
        chosen=chosen,
        choices=choices,
        actor="s",
    )
    after = space_clean.figure(lake, space_id=SPACE, grant="bronze.orders")
    assert after["table_read"] == out["kept_table"] and after["rows"] == 16
    space_clean.undo(lake, space_id=SPACE, grant="bronze.orders", actor="s")
    assert space_clean.figure(lake, space_id=SPACE, grant="bronze.orders") == before
    assert _rows(
        lake,
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE table_schema IN ('silver','quarantine')",
    ) == [(0,)]
    with pytest.raises(space_clean.CleanProblem) as got:
        space_clean.undo(lake, space_id=SPACE, grant="bronze.orders", actor="s")
    assert got.value.code == "nothing_to_undo"


def test_a_table_that_changed_after_the_look_is_not_applied(tmp_path: Path) -> None:
    lake = _lake(tmp_path)
    scan = space_clean.scan_table(lake, "bronze.orders")
    _exec(lake, "INSERT INTO bronze.orders SELECT * FROM bronze.orders LIMIT 1")
    chosen, choices = _all_fixes(scan)
    with pytest.raises(space_clean.CleanProblem) as got:
        space_clean.apply_fixes(
            lake,
            space_id=SPACE,
            grant="bronze.orders",
            scan=scan,
            chosen=chosen,
            choices=choices,
            actor="s",
        )
    assert got.value.to_dict()["fix"] == "Press Look at the data again, then apply."


# --- a daily copy after Apply --------------------------------------------------------


def test_a_daily_copy_gets_the_same_fixes_and_new_kinds_are_proposed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(space_clean.FLAG, "1")
    lake = _lake(tmp_path)
    scan = space_clean.scan_table(lake, "bronze.orders")
    chosen, choices = _all_fixes(scan)
    space_clean.apply_fixes(
        lake,
        space_id=SPACE,
        grant="bronze.orders",
        scan=scan,
        chosen=chosen,
        choices=choices,
        actor="s",
    )
    # The daily copy replaces the bronze table: new rows, and a new kind of defect
    # (spaces around a status, never seen before).
    _exec(
        lake,
        "CREATE OR REPLACE TABLE bronze.orders AS SELECT * FROM bronze.orders "
        "UNION ALL SELECT * FROM (VALUES ('D1', 'KUALA LUMPUR ', 'RM 2,000.00', '2024-03-01', "
        "'13/03/2024', ' paid', 'g')) "
        'v(id, "city name", amount, "order-date", "ship date", status, "we""ird")',
    )

    class _Cfg:
        space_id = SPACE
        source_id = "src_1"

    source_book._clean_again(_Cfg(), [{"table": "orders"}], lake)  # type: ignore[arg-type]

    got = space_clean.receipt(lake, space_id=SPACE, grant="bronze.orders")
    assert got["runs"] == 2 and got["receipt"]["source_rows"] == 21
    assert got["receipt"]["passed"] == 17
    kept, _ = space_clean.output_names(SPACE, "orders")
    d1 = _rows(lake, f'SELECT "city name", amount, "ship date" FROM {kept} WHERE id = \'D1\'')
    assert [(r[0], str(r[1]), str(r[2])) for r in d1] == [("Kuala Lumpur", "2000.00", "2024-03-13")]
    state = space_clean.read_state(lake, SPACE, "bronze.orders")
    assert state is not None and state["actor"] == "daily copy"
    assert [f["id"] for f in state["pending"]] == ["extra_spaces:status"]
    last = space_clean.last_scan(SPACE, "bronze.orders")
    assert last is not None
    assert {f["id"]: f["new_since_apply"] for f in last["findings"]}["extra_spaces:status"] is True


def test_a_copy_does_nothing_while_the_flag_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(space_clean.FLAG, raising=False)
    lake = _lake(tmp_path)
    assert space_clean.after_copy(SPACE, ["orders"], path=lake) == []


# --- wide tables and odd names --------------------------------------------------------


def test_two_hundred_columns_with_odd_names(tmp_path: Path) -> None:
    lake = tmp_path / "wide.duckdb"
    names = [f"c {i}" for i in range(190)] + [
        'quote"d',
        "dash-ed",
        "1st",
        "数量",
        "Jumlah (RM)",
        "select",
        "a.b",
        "émigré",
        "_src",
        "x y z",
    ]
    cols = ", ".join('"' + n.replace('"', '""') + '" VARCHAR' for n in names)
    _exec(lake, "CREATE SCHEMA bronze", f'CREATE TABLE bronze."wide one" ({cols})')
    values = ", ".join(
        "(" + ", ".join(f"' v{r} '" if i == 3 else f"'{r * i}'" for i in range(len(names))) + ")"
        for r in range(1, 6)
    )
    _exec(lake, f'INSERT INTO bronze."wide one" VALUES {values}')
    scan = space_clean.scan_table(lake, "bronze.wide one")
    assert scan["columns"] == 200 and scan["rows"] == 5
    found = _by_id(scan)
    assert found["extra_spaces:c 3"]["rows"] == 5
    assert "number_as_text:数量" in found and "number_as_text:Jumlah (RM)" in found
    assert not any(f["column"] == "_src" for f in scan["findings"])
    out = space_clean.apply_fixes(
        lake,
        space_id=SPACE,
        grant="bronze.wide one",
        scan=scan,
        chosen=[f["id"] for f in scan["findings"]],
        choices={},
        actor="s",
    )
    assert out["rows_kept"] == 5 and out["rows_set_aside"] == 0
    con = duckdb.connect(str(lake), read_only=True)
    try:
        schema, table = out["kept_table"].split(".", 1)
        got = [
            r[0]
            for r in con.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
                [schema, table],
            ).fetchall()
        ]
        assert got == names
        row = con.execute(
            f'SELECT "c 3", "数量" FROM {schema}."{table}" ORDER BY "数量"'
        ).fetchall()
        assert row[0] == ("v1", 1 * 193)
    finally:
        con.close()


# --- a million rows inside the memory limit -------------------------------------------


def test_a_million_rows_inside_the_memory_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import resource

    lake = tmp_path / "big.duckdb"
    _exec(
        lake,
        "CREATE SCHEMA bronze",
        "CREATE TABLE bronze.big AS SELECT i AS id, "
        "CASE WHEN i % 1000 = 0 THEN ' north' ELSE 'north' END AS region, "
        "CAST(i % 997 AS VARCHAR) || '.50' AS amount, "
        "CAST(DATE '2024-01-01' + INTERVAL (i % 365) DAY AS DATE) AS day "
        "FROM range(1000000) t(i)",
        "INSERT INTO bronze.big SELECT * FROM bronze.big WHERE id < 10",
    )
    monkeypatch.setenv("DMS_LAKE_MEMORY_LIMIT", "256MB")
    seen: list[int] = []
    started = time.monotonic()
    scan = space_clean.scan_table(
        lake, "bronze.big", progress=lambda p: seen.append(p.get("rows_read", 0))
    )
    assert scan["rows"] == 1_000_010
    reading = [r for r in seen if r]
    assert reading[0] == space_clean.SCAN_SLICE_ROWS and max(reading) == 1_000_010
    found = _by_id(scan)
    assert found["duplicate_rows"]["rows"] == 10
    # 1000 padded rows, and the repeat of row 0 is padded too.
    assert found["extra_spaces:region"]["rows"] == 1001
    assert found["number_as_text:amount"]["rows"] == 1_000_010
    out = space_clean.apply_fixes(
        lake,
        space_id=SPACE,
        grant="bronze.big",
        scan=scan,
        chosen=[f["id"] for f in scan["findings"]],
        choices={},
        actor="s",
    )
    assert out["rows_in"] == 1_000_010
    assert (out["rows_kept"], out["rows_set_aside"]) == (1_000_000, 10)
    assert _rows(lake, f"SELECT SUM(amount) FROM {out['kept_table']}")[0][0] is not None
    took = time.monotonic() - started
    peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"1M rows: {took:.1f}s, peak RSS {peak_mib:.0f} MiB")
    assert peak_mib < 3 * 1024


# --- the route ----------------------------------------------------------------------


class _Spaces:
    def __init__(self, known: set[str]) -> None:
        self.known = known

    def get(self, space_id: str) -> Any:
        return object() if space_id in self.known else None


def _allow(*, action: str, **_: Any) -> Any:
    from cortex_client import ComplianceDecision

    return ComplianceDecision(allowed=True, reason="test_allow", action=action)


@contextmanager
def _route_client(lake: Path, monkeypatch: pytest.MonkeyPatch, gate: Any = _allow) -> Iterator[Any]:
    import dms_api.app as app_mod
    from dms_api import settings as settings_mod
    from dms_api import wiring
    from dms_api.deps import get_space_store
    from dms_api.routes import space_clean as routes
    from fastapi.testclient import TestClient

    monkeypatch.setenv(space_clean.FLAG, "1")
    monkeypatch.setenv("DMS_DEMO_FALLBACK", "0")
    monkeypatch.setenv("DMS_ACTOR_USER_ID", "steward-1")
    monkeypatch.setenv("DMS_ACTOR_ROLE", "steward")
    settings_mod.get_settings.cache_clear()
    monkeypatch.setattr(wiring, "bench_warehouse", lambda: lake)
    monkeypatch.setattr(
        wiring, "bench_grantable", lambda space_id: set(GRANTS) if space_id == SPACE else set()
    )
    monkeypatch.setattr(routes, "compliance_gate", gate)
    app = app_mod.create_app()
    app.dependency_overrides[get_space_store] = lambda: _Spaces({SPACE, "sp-2"})
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        settings_mod.get_settings.cache_clear()


def _scan_done(client: Any, tables: list[str]) -> dict[str, Any]:
    res = client.post(f"/v1/spaces/{SPACE}/clean/scans", json={"tables": tables})
    assert res.status_code == 202, res.text
    job = res.json()
    for _ in range(500):
        job = client.get(f"/v1/spaces/{SPACE}/clean/scans/{job['job_id']}").json()
        if job["state"] == "done":
            return job
        time.sleep(0.02)
    raise AssertionError("scan did not finish")


def test_route_look_apply_undo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lake = _lake(tmp_path)
    with _route_client(lake, monkeypatch) as client:
        listed = client.get(f"/v1/spaces/{SPACE}/clean").json()
        assert listed["tables"] == sorted(GRANTS) and "bronze.secret" not in str(listed)

        job = _scan_done(client, [])
        states = {t["table"]: (t["state"], t["rows_read"], t["rows_total"]) for t in job["tables"]}
        assert states == {
            "bronze.empty": ("done", 0, 0),
            "bronze.orders": ("done", 20, 20),
            "bronze.qty": ("done", 3, 3),
        }

        view = client.get(
            f"/v1/spaces/{SPACE}/clean/table", params={"table": "bronze.orders"}
        ).json()
        assert view["figure"] == {
            "table": "bronze.orders",
            "table_read": "bronze.orders",
            "rows": 20,
        }
        assert view["receipt"]["state"] == "no_receipt_yet"
        ids = [f["id"] for f in view["scan"]["findings"]]

        res = client.post(
            f"/v1/spaces/{SPACE}/clean/apply",
            json={
                "table": "bronze.orders",
                "fixes": ids,
                "choices": {"mixed_date_order:ship date": "day_first"},
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["figure_before"]["table_read"] == "bronze.orders"
        assert body["figure_before"]["rows"] == 20
        assert body["figure_after"]["table_read"] == body["kept_table"]
        assert body["figure_after"]["rows"] == body["rows_kept"] == 16
        assert (
            body["receipt"]["receipt"]["passed"] + body["receipt"]["receipt"]["quarantined"] == 20
        )

        res = client.post(f"/v1/spaces/{SPACE}/clean/undo", json={"table": "bronze.orders"})
        assert res.status_code == 200, res.text
        assert res.json()["figure_after"] == {
            "table": "bronze.orders",
            "table_read": "bronze.orders",
            "rows": 20,
        }


def test_route_refuses_in_one_plain_sentence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lake = _lake(tmp_path)
    with _route_client(lake, monkeypatch) as client:
        res = client.get(f"/v1/spaces/{SPACE}/clean/table", params={"table": "bronze.secret"})
        assert res.status_code == 404
        assert res.json()["detail"]["said"] == "This Space cannot read that table."
        assert "not this space" not in res.text

        res = client.post(
            f"/v1/spaces/{SPACE}/clean/apply", json={"table": "bronze.orders", "fixes": ["x"]}
        )
        assert res.status_code == 409
        assert (
            res.json()["detail"]["said"]
            == "DMS has not looked at this table since it last started."
        )

        res = client.post(f"/v1/spaces/{SPACE}/clean/scans", json={"tables": ["bronze.secret"]})
        assert res.status_code == 404

        assert client.get("/v1/spaces/nope/clean").status_code == 404
        res = client.get(f"/v1/spaces/{SPACE}/clean/scans/nope")
        assert res.json()["detail"]["fix"] == "Press Look at the data again."


def test_route_needs_the_steward_grant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.settings import get_settings

    lake = _lake(tmp_path)
    with _route_client(lake, monkeypatch) as client:
        member = get_settings().model_copy(update={"dms_actor_role": "member"})
        client.app.dependency_overrides[get_settings] = lambda: member
        res = client.get(f"/v1/spaces/{SPACE}/clean")
        assert res.status_code == 403 and res.json()["detail"] == "steward_grant_required"


def test_a_refused_gate_applies_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cortex_client import ComplianceDecision

    calls: list[str] = []

    def gate(*, action: str, **_: Any) -> Any:
        calls.append(action)
        return ComplianceDecision(
            allowed=action != "space_clean.apply", reason="policy_no", action=action
        )

    lake = _lake(tmp_path)
    with _route_client(lake, monkeypatch, gate=gate) as client:
        _scan_done(client, ["bronze.orders"])
        res = client.post(
            f"/v1/spaces/{SPACE}/clean/apply",
            json={"table": "bronze.orders", "fixes": ["duplicate_rows"]},
        )
        assert res.status_code == 403
    assert "space_clean.apply" in calls and "space_clean.scan" in calls
    assert _rows(
        lake, "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'silver'"
    ) == [(0,)]
