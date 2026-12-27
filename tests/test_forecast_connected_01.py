"""Forecast in the chat of a Space with a connected source (DMS_ML_STUDIO and DMS_STUDIO_WORKFLOWS).

A Space with a connected source is asked through ``inplace_ask``, not the plain path.
The same ``forecast`` field, the same checks, the same refusals and the same block
serve both: one implementation in ``forecast_ask``.

* A daily copy is a table DMS holds itself: a monthly history read from it is served,
  and the block fits it as it fits an uploaded table.
* A live source is asked where it is: the block cannot read it again, so no figure is
  shown and one true sentence says what would help.

Every case goes through ``POST /v1/chat/ask`` with a scripted model and a real SQLite
file under ``DMS_SQLITE_SOURCE_ROOT``. Invented data only.
"""

from __future__ import annotations

import calendar
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from dms_core.people_map import InplaceSourceConfig, space_map_store
from dms_executor import forecast_ask, inplace_ask, plain_path
from dms_executor.envelope import assert_envelope_valid
from test_forecast_in_chat_01 import (
    AVERAGE_TIMES_THREE,
    DECLARED,
    HISTORY_TEXT,
    _amount,
    _Desk,
    _flags,
    _Forecaster,
    _Unfilled,
)

ASKED = {
    "en": "Forecast sales for the next 3 months",
    "zh": "预测未来三个月的销售额",
    "ms": "Ramalkan jualan untuk 3 bulan akan datang",
}
LANGS = list(ASKED)


def _sqlite_sales(path: Path, months: int = 36) -> None:
    """Six sales a month for ``months`` whole months from January 2022, then half a month."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, sold_on TEXT, amount REAL)")
    rows = []
    for i in range(months + 1):
        year, month = 2022 + i // 12, i % 12 + 1
        last = calendar.monthrange(year, month)[1]
        days = [1, 5, 10, 15, 20, last] if i < months else [1, 3, 6, 9, 12, 14]
        rows += [(f"{year:04d}-{month:02d}-{d:02d}", _amount(i) / 6) for d in days]
    con.executemany("INSERT INTO sales (sold_on, amount) VALUES (?, ?)", rows)
    con.commit()
    con.close()


class _Connected:
    """A Space with one connected SQLite source of sales, read live or as a daily copy.

    The Space also holds one uploaded table, so the copy is not the only table.
    """

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, mode: str, model: Any
    ) -> None:
        self.desk = _Desk(tmp_path, monkeypatch, declare=None, table="notes")
        root = tmp_path / "sqlite_sources"
        root.mkdir()
        monkeypatch.setenv("DMS_SQLITE_SOURCE_ROOT", str(root))
        _sqlite_sales(root / "shop.sqlite")
        self.model = model
        monkeypatch.setattr(plain_path, "_guarded_ov", lambda: self.model)
        monkeypatch.setattr(inplace_ask, "_guarded_ov", lambda: self.model)
        cfg = InplaceSourceConfig(
            source_id="src_shop",
            space_id=self.desk.space,
            alias="shop",
            name="Shop",
            kind="sqlite",
            database="shop.sqlite",
            tables=("sales",),
            settings={"mode": mode},
        )
        space_map_store().register_inplace_source(cfg)
        self.table = "shop.sales"
        if mode == "daily":
            from dms_executor import source_book

            got = source_book.copy_source(cfg, login=lambda _ref: ("", ""))
            self.table = str(got["tables"][0]["table"])
        self.ran: list[str] = []
        real = inplace_ask._handle_run_sql

        def spy(state: Any, sql: str, **kw: Any) -> Any:
            # Proof that the ask went the connected way, and which statements ran.
            self.ran.append(sql)
            return real(state, sql, **kw)

        monkeypatch.setattr(inplace_ask, "_handle_run_sql", spy)

    def ask(self, question: str) -> dict[str, Any]:
        env = self.desk.ask(question)
        assert_envelope_valid(env)
        return env


def _history_sql(table: str) -> str:
    """One total per month, written so SQLite can run it as well as the lake."""
    return (
        "SELECT SUBSTR(sold_on, 1, 7) AS month, SUM(amount) AS sales "
        f"FROM {table} GROUP BY 1 ORDER BY 1"
    )


def _no_figure(env: dict[str, Any], text: str, reason: str) -> None:
    """Refused in the one plain sentence: no rows, no value, no forecast block."""
    assert env["abstained"] is True, (env["text"], env.get("assumptions"))
    assert env["text"] == text
    # No figure of the data: no amount, no total, no average.
    assert not re.search(r"\d[\d,]*\.\d", env["text"])
    assert env["rows"] == [] and env["values"] == []
    assert "forecast_request" not in env
    assert reason in env["assumptions"]


# ---------------------------------------------------------------- a daily copy


@pytest.mark.parametrize("lang", LANGS)
def test_a_daily_copy_serves_the_history_and_the_block_fits_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    _flags(monkeypatch)
    model = _Forecaster(DECLARED)
    space = _Connected(tmp_path, monkeypatch, mode="daily", model=model)
    model.sql = _history_sql(space.table)
    env = space.ask(ASKED[lang])

    assert space.ran, "the ask did not go the connected way"
    # The field is offered on the connected path too.
    assert "forecast" in model.run_sql_schemas[0]["parameters"]["properties"]
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["badge"] == plain_path.PLAIN_BADGE
    # The server words it, the same sentence as on an uploaded table; the model is not asked.
    assert env["text"] == HISTORY_TEXT
    assert model.answer_calls == 0
    assert len(env["rows"]) == 37
    assert env["rows"][0] == {"month": "2022-01", "sales": pytest.approx(_amount(0))}
    assert env["forecast_request"]["month_column"] == "month"
    assert env["forecast_request"]["value_column"] == "sales"
    assert env["forecast_request"]["months_ahead"] == 3
    assert space.table in env["forecast_request"]["sql"]

    # The block reads the copy again with that SQL and fits it.
    started = space.desk.start(env)
    assert started.status_code == 202, started.text
    doc = space.desk.finish(started.json()["run_id"])
    assert doc["status"] == "succeeded", (doc.get("sentence"), doc["steps"])
    out = doc["output"]
    assert out["status"] == "forecast"
    assert out["months"]["last"] == "2024-12"
    assert [p["month"] for p in out["forecast"]] == ["2025-01", "2025-02", "2025-03"]
    assert doc["steps"][0]["result"]["rows_read"] == 37


@pytest.mark.parametrize("lang", LANGS)
def test_a_daily_copy_never_serves_an_average_times_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    _flags(monkeypatch)
    model = _Forecaster({"future_months": True})
    space = _Connected(tmp_path, monkeypatch, mode="daily", model=model)
    model.sql = AVERAGE_TIMES_THREE.replace("bronze.sales", space.table)
    env = space.ask(ASKED[lang])
    assert space.ran
    _no_figure(env, forecast_ask.REFUSED_TEXT, forecast_ask.REFUSED_REASON)
    assert "4,358" not in env["text"]
    assert model.answer_calls == 0


# ---------------------------------------------------------------- a live source


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("sql", ["history", "average"])
def test_a_live_source_says_a_forecast_needs_a_daily_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str, sql: str
) -> None:
    _flags(monkeypatch)
    model = _Forecaster(DECLARED)
    space = _Connected(tmp_path, monkeypatch, mode="live", model=model)
    model.sql = (
        _history_sql(space.table)
        if sql == "history"
        else "SELECT AVG(m) * 3 AS next_3 FROM (SELECT SUBSTR(sold_on, 1, 7) AS month, "
        f"SUM(amount) AS m FROM {space.table} GROUP BY 1) AS t"
    )
    env = space.ask(ASKED[lang])
    assert space.ran
    assert "forecast" in model.run_sql_schemas[0]["parameters"]["properties"]
    _no_figure(env, forecast_ask.LIVE_TEXT, forecast_ask.LIVE_REASON)
    assert env["text"] == (
        "A forecast needs a daily copy of this table. An admin can switch it on under Sources."
    )
    assert model.answer_calls == 0


def test_the_live_sentence_uses_the_words_of_the_sources_page() -> None:
    root = Path(__file__).resolve().parents[1]
    panel = (root / "apps/ui/src/components/studio/SourcesPanel.tsx").read_text(encoding="utf-8")
    assert '"Daily copy"' in panel and '"Live"' in panel
    assert "daily copy" in forecast_ask.LIVE_TEXT and "Sources" in forecast_ask.LIVE_TEXT


@pytest.mark.parametrize("lang", LANGS)
def test_a_past_question_on_a_live_source_is_answered_as_always(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    _flags(monkeypatch)
    model = _Forecaster({"future_months": False})
    space = _Connected(tmp_path, monkeypatch, mode="live", model=model)
    model.sql = "SELECT SUM(amount) AS total_sales FROM shop.sales"
    past = {"en": "What are total sales?", "zh": "总销售额是多少？", "ms": "Berapa jumlah jualan?"}
    env = space.ask(past[lang])
    total = sum(_amount(i) for i in range(37))
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["rows"] == [{"total_sales": pytest.approx(total)}]
    assert f"{total:,.2f}" in env["text"]
    assert "forecast_request" not in env


# ---------------------------------------------------------------- the field left out


def _shifted(table: str) -> str:
    """Last year's months moved a year ahead: months the table does not hold."""
    return (
        "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) + INTERVAL 1 YEAR AS month, "
        f"SUM(amount) AS sales FROM {table} GROUP BY 1 ORDER BY 1"
    )


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("raw", [None, "text"], ids=["missing", "text"])
def test_an_unfilled_field_is_told_once_then_months_after_the_table_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str, raw: Any
) -> None:
    _flags(monkeypatch)
    model = _Unfilled(raw, "")
    space = _Connected(tmp_path, monkeypatch, mode="daily", model=model)
    model.sql = _shifted(space.table)
    env = space.ask(ASKED[lang])
    _no_figure(env, forecast_ask.PROJECTED_TEXT, forecast_ask.PROJECTED_REASON)
    # Told once: the reply the model read is the one telling it to fill the field.
    assert model.replies == [forecast_ask.UNFILLED_REPLY]
    assert model.run_sql_calls == 2
    assert model.answer_calls == 0


@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("mode", ["live", "daily"])
def test_an_ordinary_question_is_answered_when_the_field_is_left_out_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str, mode: str
) -> None:
    _flags(monkeypatch)
    model = _Unfilled(None, "")
    space = _Connected(tmp_path, monkeypatch, mode=mode, model=model)
    model.sql = f"SELECT SUM(amount) AS total_sales FROM {space.table}"
    past = {"en": "What are total sales?", "zh": "总销售额是多少？", "ms": "Berapa jumlah jualan?"}
    env = space.ask(past[lang])
    total = sum(_amount(i) for i in range(37))
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["rows"] == [{"total_sales": pytest.approx(total)}]
    assert f"{total:,.2f}" in env["text"]
    assert forecast_ask.UNFILLED_REASON in env["assumptions"]
    assert model.replies == [forecast_ask.UNFILLED_REPLY]


# ---------------------------------------------------------------- flags off


@pytest.mark.parametrize("off", ["ml", "workflows"])
def test_flags_off_the_connected_path_is_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, off: str
) -> None:
    """Off: the field is not offered and the ask is answered as on main, figure and all."""
    _flags(monkeypatch, ml=off != "ml", workflows=off != "workflows")
    if off == "ml":
        monkeypatch.setenv("DMS_ML_STUDIO", "true")  # not the digit 1: off
    model = _Forecaster(None)
    space = _Connected(tmp_path, monkeypatch, mode="daily", model=model)
    model.sql = AVERAGE_TIMES_THREE.replace("bronze.sales", space.table)
    env = space.ask(ASKED["ms"])
    assert space.ran
    for schema in model.run_sql_schemas:
        assert "forecast" not in schema["parameters"]["properties"]
        assert "forecast" not in schema["parameters"].get("required", [])
    # main's answer, unchanged: the flag pair is what this ticket adds, not a new guard.
    assert env["abstained"] is False
    assert env["text"] == "It is 4,358.55."
    assert "forecast_request" not in env
