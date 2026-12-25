"""DMS_FORECAST_PATH. Off unless the value is the digit 1.

Fixed fixtures with hand-derived expected values: usage for 4, 8 and 12 weeks,
the held-out backtest, the stockout day, the reorder point and the suggested
quantity. Too little history abstains with the numbers that made it abstain.
The governed run reads every row (no LIMIT), refuses ungranted tables and PII
columns, and names the SQL behind each figure. Not PASS.
"""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
START = date(2026, 1, 5)
AS_OF = START + timedelta(days=55)  # 56 days of history: 2026-01-05 .. 2026-03-01


def _days(offset: int) -> date:
    return AS_OF + timedelta(days=offset)


def _usage(values: list[float], start: date = START) -> list[tuple[date, float]]:
    return [(start + timedelta(days=i), float(v)) for i, v in enumerate(values)]


@pytest.fixture
def fc_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_FORECAST_PATH", "1")


# ---------------------------------------------------------------- flag


def test_flag_accepts_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_api.routes.forecast import enabled as route_enabled
    from dms_executor.stock_forecast import enabled

    monkeypatch.delenv("DMS_FORECAST_PATH", raising=False)
    assert enabled() is False and route_enabled() is False
    for value in ("", "0", "true", "01", "1 ", " 1", "yes"):
        monkeypatch.setenv("DMS_FORECAST_PATH", value)
        assert enabled() is False and route_enabled() is False
    monkeypatch.setenv("DMS_FORECAST_PATH", "1")
    assert enabled() is True and route_enabled() is True


def test_flag_off_run_refuses_and_reads_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_executor.stock_forecast import run_forecast

    monkeypatch.delenv("DMS_FORECAST_PATH", raising=False)

    def chat(*_a: object, **_k: object) -> dict[str, object]:
        raise AssertionError("no model call while the flag is off")

    out = run_forecast(question="q", space_id="sp_finance", chat=chat)
    assert out == {"status": "refused", "reason": "flag_off", "items": []}


def test_flag_off_route_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_FORECAST_PATH", raising=False)
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    app = create_app()
    paths = {str(getattr(route, "path", "")) for route in app.routes}
    assert not any(path.startswith("/v1/forecast") for path in paths)
    client = TestClient(app)
    body = {"question": "q", "space_id": "sp_finance"}
    assert client.post("/v1/forecast/runs", json=body).status_code == 404


def test_route_module_does_not_import_executor() -> None:
    text = (ROOT / "apps/api/dms_api/routes/forecast.py").read_text(encoding="utf-8")
    assert "dms_executor" not in text


def test_product_code_names_no_dataset() -> None:
    """Founder rule 2026-12-18: no dataset words, columns or tables in product code."""
    banned = (
        "sku",
        "warehouse_ops",
        "malaysia",
        "kuala",
        "mysql",
        "on_hand",
        "reorder_level",
        "transactions",
        "inventory",
        "suppliers",
        "shipments",
    )
    for rel in (
        "packages/executor/dms_executor/stock_forecast.py",
        "apps/api/dms_api/routes/forecast.py",
    ):
        text = (ROOT / rel).read_text(encoding="utf-8").lower()
        for word in banned:
            assert word not in text, (rel, word)
    from dms_executor.stock_forecast import _PLAN_SYSTEM

    assert "warehouse" not in _PLAN_SYSTEM.lower()


# ---------------------------------------------------------------- pure fit


def test_weekly_pattern_seasonal_naive_wins_with_exact_figures() -> None:
    """Usage 1..7 repeating for 8 weeks.

    Held out: the last 28 days. Moving average of the first 28 days is 4, so
    its errors are 3,2,1,0,-1,-2,-3 per week: MAE 12/7, WAPE 48/112, sd 2.
    Seasonal naive repeats 1..7 exactly: MAE 0, so it wins.
    Level 50, 20 arriving on day 10, lead time 5:
    closing levels 22 after day 7, 14 after day 14 (with the 20), then
    13, 11, 8, 4, -1 -> stockout on day 19 = 2026-03-20.
    """
    from dms_executor.stock_forecast import forecast_item

    card = forecast_item(
        usage=_usage([1, 2, 3, 4, 5, 6, 7] * 8),
        as_of=AS_OF,
        level=50,
        inbound=[(_days(10), 20)],
        lead_time_days=5,
        lead_time_source="request",
    )
    assert card["status"] == "ok"
    assert card["method"] == "seasonal_naive"
    assert card["input_window"] == {
        "first_day": "2026-01-05",
        "last_day": "2026-03-01",
        "days": 56,
        "usage_rows": 56,
    }
    bt = card["backtest"]
    assert bt["holdout_days"] == 28 and bt["train_days"] == 28
    ma, sn = bt["scores"]
    assert ma == {
        "method": "moving_average",
        "mae": round(12 / 7, 6),
        "wape": round(48 / 112, 6),
        "bias": 0.0,
        "error_sd": 2.0,
    }
    assert sn == {"method": "seasonal_naive", "mae": 0.0, "wape": 0.0, "bias": 0.0, "error_sd": 0.0}
    assert bt["winner"] == "seasonal_naive"
    assert card["method_inputs"] == {
        "season_days": 7,
        "last_season": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0],
    }
    assert [row["quantity"] for row in card["daily_forecast"][:8]] == [1, 2, 3, 4, 5, 6, 7, 1]
    assert card["daily_forecast"][0]["day"] == "2026-03-02"
    assert len(card["daily_forecast"]) == 84
    demand = card["demand"]
    assert demand["next_4_weeks"]["value"] == 112.0
    assert demand["next_8_weeks"]["value"] == 224.0
    assert demand["next_12_weeks"]["value"] == 336.0
    assert demand["next_12_weeks"]["inputs"]["to_day"] == "2026-05-24"
    assert demand["next_4_weeks"]["inputs"]["last_season"] == [1, 2, 3, 4, 5, 6, 7]

    so = card["stockout"]
    assert so["stockout_day"] == "2026-03-20"
    assert so["days_until_stockout"] == 19
    assert so["figure"]["value"] == "2026-03-20"
    assert so["figure"]["inputs"]["level"] == 50.0
    assert so["figure"]["inputs"]["opening_level_that_day"] == 4.0
    assert so["figure"]["inputs"]["forecast_usage_to_date"] == 71.0
    assert so["figure"]["inputs"]["inbound_received_to_date"] == 20.0
    assert so["figure"]["inputs"]["inbound_counted"] == [{"day": "2026-03-11", "quantity": 20.0}]
    assert so["latest_order_day"]["value"] == "2026-03-15"
    assert so["order_today_arrives"] == "2026-03-06"
    assert so["order_today_in_time"] is True
    assert so["days_short_if_ordered_today"] == 0

    ro = card["reorder"]
    assert ro["lead_time_days"] == 5 and ro["lead_time_source"] == "request"
    assert ro["lead_time_usage"]["value"] == 15.0
    assert ro["safety_stock"]["value"] == 0.0
    assert ro["reorder_point"]["value"] == 15.0
    assert ro["available_position"]["value"] == 50.0
    assert ro["available_position"]["inputs"]["inbound_within_lead_time"] == 0.0
    assert ro["order_up_to"]["value"] == 127.0
    assert ro["suggestion"]["reorder_now"] is False
    assert ro["suggestion"]["quantity"]["value"] == 0


def test_noisy_series_moving_average_wins_and_reorders() -> None:
    """Usage 13,7,10,10 repeating. Mean 10.

    Moving average errors -3,3,0,0: MAE 1.5, WAPE 42/280, sd sqrt(4.5).
    Seasonal naive repeats 7,10,10,13,7,10,10: MAE 60/28.
    Level 40, 5 arriving day 2, 100 arriving day 20, lead time 4:
    closing 30, 25, 15, 5, -5 -> stockout day 5 = 2026-03-06.
    Reorder point 40 + 1.65 * 2.12132 * 2 = 47.000356.
    Position 45 <= 47.000356, so order ceil(47.000356 + 280 - 45) = 283.
    """
    from dms_executor.stock_forecast import forecast_item

    card = forecast_item(
        usage=_usage([13, 7, 10, 10] * 14),
        as_of=AS_OF,
        level=40,
        inbound=[(_days(2), 5), (_days(20), 100)],
        lead_time_days=4,
        lead_time_source="lead_time_sql",
    )
    assert card["status"] == "ok"
    ma, sn = card["backtest"]["scores"]
    assert ma["mae"] == 1.5
    assert ma["wape"] == 0.15
    assert ma["error_sd"] == round(math.sqrt(4.5), 6) == 2.12132
    assert sn["mae"] == round(60 / 28, 6)
    assert sn["wape"] == round(60 / 280, 6)
    assert card["method"] == "moving_average"
    assert card["method_inputs"] == {"window_days": 28, "window_sum": 280.0, "daily_rate": 10.0}
    assert card["demand"]["next_4_weeks"]["value"] == 280.0
    assert card["demand"]["next_8_weeks"]["value"] == 560.0
    assert card["demand"]["next_12_weeks"]["value"] == 840.0

    so = card["stockout"]
    assert so["stockout_day"] == "2026-03-06"
    assert so["days_until_stockout"] == 5
    assert so["latest_order_day"]["value"] == "2026-03-02"
    assert so["order_today_arrives"] == "2026-03-05"
    assert so["order_today_in_time"] is True

    ro = card["reorder"]
    assert ro["lead_time_usage"]["value"] == 40.0
    assert ro["safety_stock"]["value"] == 7.000356
    assert ro["safety_stock"]["inputs"] == {
        "service_z": 1.65,
        "service_level": 0.95,
        "backtest_error_sd": 2.12132,
        "lead_time_days": 4,
    }
    assert ro["reorder_point"]["value"] == 47.000356
    assert ro["available_position"]["value"] == 45.0
    assert ro["available_position"]["inputs"]["arrive_by"] == "2026-03-05"
    assert ro["order_up_to"]["value"] == 327.000356
    assert ro["suggestion"]["reorder_now"] is True
    assert ro["suggestion"]["quantity"]["value"] == 283


def test_flat_series_ties_to_moving_average_and_order_is_late() -> None:
    """Usage 10 a day. Both methods score MAE 0; the tie goes to the moving average.

    Level 30, lead time 7: closing 20, 10, 0, -10 -> stockout day 4. An order
    today lands on day 7, three days after the stockout.
    """
    from dms_executor.stock_forecast import forecast_item

    card = forecast_item(usage=_usage([10] * 56), as_of=AS_OF, level=30, lead_time_days=7)
    assert card["method"] == "moving_average"
    assert card["backtest"]["winner_mae"] == 0.0
    so = card["stockout"]
    assert so["stockout_day"] == "2026-03-05"
    assert so["days_until_stockout"] == 4
    assert so["latest_order_day"]["value"] == "2026-02-26"
    assert so["order_today_in_time"] is False
    assert so["days_short_if_ordered_today"] == 3
    ro = card["reorder"]
    assert ro["reorder_point"]["value"] == 70.0
    assert ro["suggestion"]["quantity"]["value"] == 70 + 280 - 30


def test_no_stockout_within_horizon() -> None:
    from dms_executor.stock_forecast import forecast_item

    card = forecast_item(usage=_usage([1] * 56), as_of=AS_OF, level=1000)
    so = card["stockout"]
    assert so["stockout_day"] is None and so["within_horizon"] is False
    assert so["figure"]["inputs"]["closing_level"] == 916.0
    assert "2026-05-24" in so["explanation"]
    assert card["reorder"]["status"] == "abstained"
    assert card["reorder"]["reason"] == "lead_time_missing"


def test_missing_days_count_as_zero() -> None:
    """Usage on even days only: 20 every other day is a moving-average rate of 10."""
    from dms_executor.stock_forecast import daily_series, forecast_item

    points = [(START + timedelta(days=i), 20.0) for i in range(0, 56, 2)]
    first, series = daily_series(points, as_of=AS_OF)
    assert first == START and len(series) == 56 and sum(series) == 560.0
    card = forecast_item(usage=points, as_of=AS_OF)
    assert card["input_window"]["usage_rows"] == 28
    assert card["input_window"]["days"] == 56
    assert card["backtest"]["scores"][0]["mae"] == 10.0
    assert card["method"] == "moving_average"
    assert card["demand"]["next_4_weeks"]["value"] == 280.0
    assert card["stockout"]["reason"] == "level_missing"


def test_short_history_abstains_with_the_numbers() -> None:
    from dms_executor.stock_forecast import forecast_item

    card = forecast_item(
        usage=_usage([5] * 55, start=START + timedelta(days=1)),
        as_of=AS_OF,
        level=10,
        lead_time_days=3,
    )
    assert card["status"] == "abstained"
    assert card["reason"] == "history_too_short"
    assert card["explanation"] == (
        "55 days of usage history from 2026-01-06 to 2026-03-01. A backtest needs at "
        "least 56 days: 28 to fit the moving average and 28 held out to measure its "
        "error. No figure is given."
    )
    assert "demand" not in card and "stockout" not in card and "reorder" not in card


def test_points_after_as_of_are_not_history() -> None:
    from dms_executor.stock_forecast import daily_series

    first, series = daily_series([(_days(-1), 2.0), (_days(0), 3.0), (_days(1), 99.0)], as_of=AS_OF)
    assert first == _days(-1) and series == [2.0, 3.0]


# ---------------------------------------------------------------- stored rows


def _parquet_rows(path: Path) -> tuple[list[tuple[str, str]], list[tuple[object, ...]]]:
    import duckdb

    con = duckdb.connect(":memory:")
    try:
        src = f"read_parquet('{path}')"
        described = con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()
        schema = [(str(r[0]), str(r[1])) for r in described]
        return schema, con.execute(f"SELECT * FROM {src}").fetchall()
    finally:
        con.close()


@pytest.mark.parametrize(
    "columns,rows",
    [
        (
            ["k", "day", "n", "x", "ok"],
            [
                {"k": "a", "day": date(2026, 3, 1), "n": 1, "x": 1.5, "ok": True},
                {"k": None, "day": None, "n": None, "x": 2, "ok": None},
                {"k": "c", "day": date(2026, 3, 2), "n": 3, "x": None, "ok": False},
            ],
        ),
        # Mixed columns do not fit one Arrow type: the old executemany cast runs.
        (["m", "f"], [{"m": 1, "f": 1.0}, {"m": "two", "f": "3"}]),
        (["b"], [{"b": 2**70}]),
    ],
)
def test_bulk_parquet_matches_executemany(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, columns: list[str], rows: list[dict]
) -> None:
    from dms_executor import result_store

    def write(name: str) -> object:
        path = tmp_path / name
        try:
            result_store._write_parquet(path, columns, rows, ())
        except Exception as exc:  # noqa: BLE001 - the old path's own failure must repeat
            return type(exc)
        return _parquet_rows(path)

    bulk = write("bulk.parquet")
    monkeypatch.setattr(result_store, "_bulk_insert", lambda *_a: False)
    slow = write("slow.parquet")
    assert bulk == slow


def test_bulk_parquet_is_used_for_typed_rows(tmp_path: Path) -> None:
    import duckdb
    from dms_executor import result_store

    rows = [{"k": f"i{i}", "n": i, "x": i / 2} for i in range(20000)]
    con = duckdb.connect(":memory:")
    try:
        con.execute("CREATE TABLE r (k VARCHAR, n BIGINT, x DOUBLE)")
        kinds = ("VARCHAR", "BIGINT", "DOUBLE")
        assert result_store._bulk_insert(con, ["k", "n", "x"], rows, kinds)
        assert con.execute("SELECT COUNT(*), SUM(n), SUM(x) FROM r").fetchone() == (
            20000,
            sum(range(20000)),
            sum(range(20000)) / 2,
        )
    finally:
        con.close()


# ---------------------------------------------------------------- plan checks


def test_plan_validation() -> None:
    from dms_executor.stock_forecast import validate_plan

    assert validate_plan({"level_sql": "SELECT 1"}) == (None, "usage_sql_missing")
    assert validate_plan({"usage_sql": 5}) == (None, "plan_invalid")
    assert validate_plan({"usage_sql": "SELECT 1", "lead_time_days": "7"}) == (
        None,
        "plan_invalid",
    )
    assert validate_plan({"usage_sql": "SELECT 1", "lead_time_days": 400})[1] == "plan_invalid"
    plan, why = validate_plan({"usage_sql": " SELECT 1; ", "lead_time_days": 3, "extra": 1})
    assert why is None and plan is not None
    assert plan["usage_sql"] == "SELECT 1"
    assert plan["lead_time_days"] == 3.0
    assert "extra" not in plan


# ---------------------------------------------------------------- governed run


ITEMS = 30
DAYS = 300


def _seed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Finance grants transactions, inventory, suppliers and locations. Not shipments.

    Test fixture only. The grant lookup seeds the demo tables once per file,
    so seed first and then replace the tables this test reads. Item ``A``
    has 2 weeks of history and must abstain. Items 0..29 have 300 days.
    """
    from dms_executor.demo_warehouse import connect_file, ensure_demo_warehouse

    db = tmp_path / "fc.duckdb"
    ensure_demo_warehouse(db)
    con = connect_file(db, write=True)
    for name in ("transactions", "inventory", "suppliers", "locations", "shipments"):
        con.execute(f"DROP TABLE IF EXISTS {name}")
    con.execute(
        "CREATE TABLE transactions (code VARCHAR, moved_at TIMESTAMP, qty DOUBLE, "
        "contact_email VARCHAR)"
    )
    # Two rows a day per item, 5 units each: 10 a day. Item P00 uses 1..7 by weekday.
    con.execute(
        f"""
        INSERT INTO transactions
        SELECT 'P' || lpad(CAST(i AS VARCHAR), 2, '0'),
               TIMESTAMP '2025-05-06 08:00:00' + INTERVAL (d) DAY + INTERVAL (h) HOUR,
               CASE WHEN i = 0 THEN (d % 7 + 1) / 2.0 ELSE 5 END,
               'x' || i || '@example.com'
        FROM range({ITEMS}) t(i), range({DAYS}) s(d), range(2) u(h)
        """
    )
    con.execute(
        "INSERT INTO transactions SELECT 'A', TIMESTAMP '2026-02-16' + INTERVAL (d) DAY, 4, "
        "'a@example.com' FROM range(14) s(d)"
    )
    con.execute("CREATE TABLE inventory (code VARCHAR, bin VARCHAR, qty DOUBLE)")
    con.execute(
        f"INSERT INTO inventory SELECT 'P' || lpad(CAST(i AS VARCHAR), 2, '0'), b, "
        f"CASE WHEN i = 1 THEN 15 ELSE 500 END FROM range({ITEMS}) t(i), "
        "(VALUES ('b1'), ('b2')) v(b)"
    )
    con.execute("INSERT INTO inventory VALUES ('A', 'b1', 3)")
    con.execute("CREATE TABLE suppliers (code VARCHAR, lead_days INTEGER)")
    # Two lead times for P01: the longer one counts.
    con.execute("INSERT INTO suppliers VALUES ('P01', 3), ('P01', 5)")
    con.execute("CREATE TABLE locations (code VARCHAR, due DATE, qty DOUBLE, status VARCHAR)")
    con.execute(
        "INSERT INTO locations VALUES ('P01', DATE '2026-03-03', 40, 'open'), "
        "('P01', DATE '2026-03-03', 999, 'received')"
    )
    con.execute("CREATE TABLE shipments (code VARCHAR, qty DOUBLE)")
    con.close()
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    return db


_PLAN = {
    "usage_sql": (
        "SELECT code AS item, CAST(moved_at AS DATE) AS day, SUM(qty) AS quantity "
        "FROM transactions GROUP BY 1, 2"
    ),
    "level_sql": "SELECT code AS item, SUM(qty) AS quantity FROM inventory GROUP BY 1",
    "inbound_sql": (
        "SELECT code AS item, due AS day, SUM(qty) AS quantity FROM locations "
        "WHERE status = 'open' GROUP BY 1, 2"
    ),
    "lead_time_sql": "SELECT code AS item, lead_days AS days FROM suppliers",
    "lead_time_days": None,
    "notes": "Usage from transactions, level from inventory.",
}


def _model(plan: dict[str, object], seen: list[str]) -> object:
    def chat(role: str, messages: list[dict[str, str]], timeout: float) -> dict[str, object]:
        del timeout
        assert role == "reason"
        seen.append(json.dumps(messages))
        return {"choices": [{"message": {"content": json.dumps(plan)}}]}

    return chat


def test_governed_run_reads_every_row_and_traces_each_figure(
    fc_on: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.ml_fit import MAX_ROWS
    from dms_executor.stock_forecast import run_forecast

    _seed(tmp_path, monkeypatch)
    seen: list[str] = []
    out = run_forecast(
        question="When does each item run out?",
        space_id="sp_finance",
        chat=_model(_PLAN, seen),
        lead_time_days=10,
        actor="u1",
        event_id="evt",
    )
    assert out["status"] == "succeeded", out
    assert out["plan_source"] == "model"
    # The model saw the granted schema, not the ungranted table, and no PII column.
    assert "transactions" in seen[0] and "shipments" not in seen[0]
    assert "contact_email" not in seen[0]
    # Every row was read: 30 items x 300 days + 14 days for A, past the studio row cap.
    usage = next(row for row in out["sql_used"] if row["role"] == "usage_sql")
    assert usage["row_count"] == ITEMS * DAYS + 14 > MAX_ROWS
    assert usage["complete"] is True
    assert "LIMIT" not in usage["sql"].upper()
    assert [row["role"] for row in out["sql_used"]] == [
        "usage_sql",
        "level_sql",
        "inbound_sql",
        "lead_time_sql",
    ]
    assert out["as_of"] == "2026-03-01" and out["as_of_source"] == "latest usage day"
    assert out["item_count"] == ITEMS + 1
    assert out["abstained_count"] == 1
    by = {row["item"]: row for row in out["items"]}

    # P01: level 30 (two bins x 15), 40 open inbound on 2026-03-03, lead 5 from SQL.
    # Usage 10/day: closing 20, 50 (with 40), 40, 30, 20, 10, 0, -10 -> day 8.
    p01 = by["P01"]
    assert p01["method"] == "moving_average"
    assert p01["stockout"]["stockout_day"] == "2026-03-09"
    assert p01["stockout"]["figure"]["inputs"]["inbound_counted"] == [
        {"day": "2026-03-03", "quantity": 40.0}
    ]
    assert p01["reorder"]["lead_time_source"] == "lead_time_sql"
    assert p01["reorder"]["reorder_point"]["value"] == 50.0
    assert p01["reorder"]["available_position"]["value"] == 70.0
    assert p01["reorder"]["suggestion"]["reorder_now"] is False
    assert p01["demand"]["next_4_weeks"]["value"] == 280.0
    # Soonest stockout first.
    assert out["items"][0]["item"] == "P01"

    # P00: usage 1..7 by day, seasonal naive, request lead time 10.
    p00 = by["P00"]
    assert p00["method"] == "seasonal_naive"
    assert p00["demand"]["next_4_weeks"]["value"] == 112.0
    assert p00["reorder"]["lead_time_source"] == "request"
    assert p00["stockout"]["stockout_day"] is None

    # A: 14 days of history abstains, with the window it saw.
    a = by["A"]
    assert a["status"] == "abstained" and a["reason"] == "history_too_short"
    assert a["input_window"]["days"] == 14
    assert a["explanation"].startswith("14 days of usage history from 2026-02-16 to 2026-03-01.")

    assert out["audit"]["gate_event_id"] == "evt"
    assert out["audit"]["space_id"] == "sp_finance"
    assert len(out["audit"]["sql_sha256"]) == 4


def test_caller_plan_passes_the_same_checks(
    fc_on: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.stock_forecast import run_forecast

    _seed(tmp_path, monkeypatch)

    def no_model(*_a: object, **_k: object) -> dict[str, object]:
        raise AssertionError("a caller plan does not call the model")

    ok = run_forecast(question="q", space_id="sp_finance", plan=dict(_PLAN), chat=no_model)
    assert ok["status"] == "succeeded" and ok["plan_source"] == "caller"

    ungranted = dict(_PLAN, level_sql="SELECT code AS item, qty AS quantity FROM shipments")
    out = run_forecast(question="q", space_id="sp_finance", plan=ungranted, chat=no_model)
    assert out["status"] == "refused" and out["reason"] == "unknown_table"
    assert out["role"] == "level_sql"

    pii = dict(
        _PLAN,
        usage_sql=(
            "SELECT contact_email AS item, CAST(moved_at AS DATE) AS day, SUM(qty) AS quantity "
            "FROM transactions GROUP BY 1, 2"
        ),
    )
    out = run_forecast(question="q", space_id="sp_finance", plan=pii, chat=no_model)
    assert out["status"] == "refused" and out["reason"] == "pii_column"

    write = dict(_PLAN, usage_sql="DELETE FROM transactions")
    out = run_forecast(question="q", space_id="sp_finance", plan=write, chat=no_model)
    assert out["status"] == "refused" and out["reason"] == "statement_not_allowed"

    wrong_cols = dict(
        _PLAN, usage_sql="SELECT code, moved_at, qty FROM transactions", level_sql=None
    )
    out = run_forecast(question="q", space_id="sp_finance", plan=wrong_cols, chat=no_model)
    assert out["status"] == "refused" and out["reason"] == "role_columns_missing"
    assert out["expected"] == ["item", "day", "quantity"]

    other_space = run_forecast(question="q", space_id="no-such-space", plan=dict(_PLAN))
    assert other_space["status"] == "refused" and other_space["reason"] == "no_granted_table"


def test_model_without_usage_sql_is_refused(
    fc_on: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dms_executor.stock_forecast import run_forecast

    _seed(tmp_path, monkeypatch)
    out = run_forecast(
        question="q", space_id="sp_finance", chat=_model({"level_sql": "SELECT 1"}, [])
    )
    assert out == {"status": "refused", "reason": "usage_sql_missing", "items": []}


def test_route_runs_behind_the_gate(
    fc_on: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cortex_client import ComplianceDecision
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    _seed(tmp_path, monkeypatch)
    get_settings.cache_clear()
    calls: list[str] = []

    def allow(*, action: str, actor: str | None = None, **_kwargs: object) -> ComplianceDecision:
        del actor
        calls.append(action)
        return ComplianceDecision(allowed=True, reason="test_allow", action=action, event_id="evt")

    monkeypatch.setattr("dms_api.routes.forecast.compliance_gate", allow)
    client = TestClient(create_app())
    res = client.post(
        "/v1/forecast/runs",
        json={
            "question": "Which items run out first?",
            "space_id": "sp_finance",
            "plan": {k: v for k, v in _PLAN.items() if v is not None},
            "as_of": "2026-02-28",
        },
    )
    assert res.status_code == 200, res.text
    doc = res.json()
    assert calls == ["forecast.run"]
    assert doc["status"] == "succeeded"
    assert doc["as_of"] == "2026-02-28" and doc["as_of_source"] == "request"
    assert doc["audit"]["gate_event_id"] == "evt"
    p01 = next(row for row in doc["items"] if row["item"] == "P01")
    assert p01["input_window"]["last_day"] == "2026-02-28"
    assert p01["demand"]["next_8_weeks"]["value"] == 560.0

    def deny(*, action: str, actor: str | None = None, **_kwargs: object) -> ComplianceDecision:
        del actor
        return ComplianceDecision(allowed=False, reason="denied", action=action, event_id="e2")

    monkeypatch.setattr("dms_api.routes.forecast.compliance_gate", deny)
    res = client.post("/v1/forecast/runs", json={"question": "q", "space_id": "sp_finance"})
    assert res.status_code == 403
