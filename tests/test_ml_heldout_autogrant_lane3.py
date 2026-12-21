"""FM-08 / FM-09: Rolling-origin held-out RMSE selection and ML Studio auto-grant."""

from __future__ import annotations

import json
import math
from pathlib import Path

import duckdb
import pytest
from dms_executor import ml_fit, ml_studio


def test_flags_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_ML_HELDOUT_SELECT", raising=False)
    monkeypatch.delenv("DMS_ML_STUDIO_AUTO_GRANT", raising=False)
    assert ml_fit.heldout_select_enabled() is False
    assert ml_studio.auto_grant_enabled() is False


def test_rolling_selection_ranks_on_multiple_origins_without_holdout_leakage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Strong upward linear trend + mild seasonality: ETS/ridge beats seasonal_naive.
    rows = []
    for i in range(60):
        year = 2021 + i // 12
        month = 1 + i % 12
        val = 100.0 + 4.5 * i + 6.0 * math.sin(2.0 * math.pi * (i % 12) / 12.0)
        rows.append([f"{year:04d}-{month:02d}-01", round(val, 3)])

    monkeypatch.setenv("DMS_ML_STUDIO", "1")
    monkeypatch.setenv("DMS_ML_HELDOUT_SELECT", "1")
    card = ml_fit.fit_frame(
        task="forecast",
        columns=["ds", "y"],
        rows=rows,
        target="y",
        features=[],
        time_column="ds",
        season=12,
    )
    assert card["status"] == "succeeded", card
    assert card["winner"] != "seasonal_naive"
    assert card["proven_solution"] is True
    by_name = {m["name"]: m for m in card["models"]}
    assert by_name[card["winner"]]["held_out"] < by_name["seasonal_naive"]["held_out"]


def test_rolling_selection_short_history_falls_back_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [[f"2024-{(i % 12) + 1:02d}-01", 10.0 + i] for i in range(20)]
    monkeypatch.setenv("DMS_ML_STUDIO", "1")
    monkeypatch.setenv("DMS_ML_HELDOUT_SELECT", "1")
    card = ml_fit.fit_frame(
        task="forecast",
        columns=["ds", "y"],
        rows=rows,
        target="y",
        features=[],
        time_column="ds",
        season=4,
    )
    assert card["status"] in ("succeeded", "refused")


def _seed_warehouse(db_path: Path) -> None:
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CREATE SCHEMA bronze")
        con.execute("CREATE TABLE bronze.sales (month_dt DATE, revenue DOUBLE, email VARCHAR)")
        for i in range(48):
            year = 2022 + i // 12
            month = 1 + i % 12
            for j in range(10):
                con.execute(
                    "INSERT INTO bronze.sales VALUES (?, ?, ?)",
                    [f"{year:04d}-{month:02d}-01", 30.0 + i + j, f"u{i}_{j}@example.com"],
                )
    finally:
        con.close()


def _fake_chat(sql: str, target: str = "revenue"):
    def _talk(role: str, messages: list[dict[str, str]], timeout: float) -> dict[str, object]:
        del messages, timeout
        if role == "summarize":
            return {"choices": [{"message": {"content": "Forecast summary for bronze.sales."}}]}
        plan = {
            "task": "forecast",
            "sql": sql,
            "target": target,
            "features": [],
            "time_column": "month_dt",
            "season": 12,
            "candidates": ["ets"],
        }
        return {"choices": [{"message": {"content": json.dumps(plan)}}]}

    return _talk


def test_ml_studio_auto_grant_flag_off_still_refuses_no_granted_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = tmp_path / "wh.duckdb"
    _seed_warehouse(db)
    monkeypatch.setenv("DMS_ML_STUDIO", "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    monkeypatch.delenv("DMS_ML_STUDIO_AUTO_GRANT", raising=False)
    monkeypatch.setattr(ml_studio, "granted_tables", lambda space_id, wh: set())

    sql = (
        "SELECT month_dt, SUM(revenue) AS revenue "
        "FROM bronze.sales GROUP BY month_dt ORDER BY month_dt"
    )
    res = ml_studio.execute_run(
        question="Forecast monthly revenue",
        space_id="sp-1",
        chat=_fake_chat(sql),
    )
    assert res["status"] == "refused"
    assert res["reason"] == "no_granted_table"


def test_ml_studio_auto_grant_flag_on_grants_bronze_and_excludes_pii(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db = tmp_path / "wh.duckdb"
    _seed_warehouse(db)
    monkeypatch.setenv("DMS_ML_STUDIO", "1")
    monkeypatch.setenv("DMS_WAREHOUSE_DB", str(db))
    monkeypatch.setenv("DMS_ML_STUDIO_AUTO_GRANT", "1")
    monkeypatch.setattr(ml_studio, "granted_tables", lambda space_id, wh: set())

    tables = ml_studio.warehouse_tables(db)
    assert "bronze.sales" in tables

    sql = (
        "SELECT month_dt, SUM(revenue) AS revenue "
        "FROM bronze.sales GROUP BY month_dt ORDER BY month_dt"
    )
    res = ml_studio.execute_run(
        question="Forecast monthly revenue",
        space_id="sp-1",
        chat=_fake_chat(sql),
    )
    assert res["status"] == "succeeded", res

    # PII column 'email' must still be refused even when auto-grant is enabled.
    sql_pii = (
        "SELECT month_dt, COUNT(email) AS revenue "
        "FROM bronze.sales GROUP BY month_dt ORDER BY month_dt"
    )
    res_pii = ml_studio.execute_run(
        question="Count emails by month",
        space_id="sp-1",
        chat=_fake_chat(sql_pii),
    )
    assert res_pii["status"] == "refused"
