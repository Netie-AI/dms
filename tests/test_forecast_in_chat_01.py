"""Forecast in the chat (DMS_ML_STUDIO=1 and DMS_STUDIO_WORKFLOWS=1).

A person asks for the next months. The model writes the history SQL and says, in
its own ``run_sql`` call, that the question wants a forecast. The answer stays a
normal history answer. The chat card starts a run; the run reads the history again
with that SQL and Netie's script fits it. Every step is written by the server as it
happens. The figures in the sentence are cells of the card's rows, and the script
shown, run again on the stored rows, gives the same figures.

Every case goes through ``POST /v1/chat/ask`` and ``POST /v1/studio/ml/forecasts``
with a scripted model, or calls the script directly. No live model.
"""

from __future__ import annotations

import ast
import calendar
import hashlib
import json
import math
import re
import time
from pathlib import Path
from typing import Any

import pytest
from cortex_client.gate import ComplianceDecision
from dms_executor import forecast_ask, ml_forecast_script, ml_studio, plain_path
from dms_executor.envelope import assert_envelope_valid
from onto_rig import Model, Rig, _call

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packages/executor/dms_executor/ml_forecast_script.py"
Q = "Forecast sales for the next 3 months"
HISTORY_SQL = (
    "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) AS month, "
    "SUM(CAST(amount AS DOUBLE)) AS sales "
    "FROM bronze.sales GROUP BY 1 ORDER BY 1"
)
DECLARED = {
    "future_months": True,
    "month_column": "month",
    "value_column": "sales",
    "months_ahead": 3,
}
REQUEST = {"month_column": "month", "value_column": "sales", "months_ahead": 3}
HISTORY_TEXT = "Monthly history, 37 rows. The forecast block is below."
STEPS = [
    "read_history",
    "read_dates",
    "clean",
    "split",
    "fit:same_month_last_year",
    "fit:last_month_value",
    "fit:trend_line",
    "fit:trend_and_season",
    "test",
    "pick",
    "forecast",
]


def _flags(monkeypatch: pytest.MonkeyPatch, *, ml: bool = True, workflows: bool = True) -> None:
    for name, on in (("DMS_ML_STUDIO", ml), ("DMS_STUDIO_WORKFLOWS", workflows)):
        if on:
            monkeypatch.setenv(name, "1")
        else:
            monkeypatch.delenv(name, raising=False)


def _amount(i: int) -> float:
    """Month ``i`` (0 is January 2022): a rising trend, a yearly season and a small wobble."""
    month = i % 12 + 1
    return 1000.0 + 25.0 * i + 180.0 * math.sin(2 * math.pi * month / 12) + 9.0 * math.cos(7 * i)


def _sales_csv(months: int = 36, part_days: int = 14, skip: set[int] | None = None) -> bytes:
    """Six sales a month for ``months`` full months from January 2022, then a part month.

    Each month's six amounts add to ``_amount(i)``. The part month after them has sales
    only up to day ``part_days``.
    """
    lines = ["sold_on,amount"]
    for i in range(months + 1):
        if skip and i in skip:
            continue
        year, month = 2022 + i // 12, i % 12 + 1
        last = calendar.monthrange(year, month)[1]
        days = [1, 5, 10, 15, 20, last] if i < months else [1, 3, 6, 9, 12, part_days]
        for day in days:
            lines.append(f"{year:04d}-{month:02d}-{day:02d},{_amount(i) / 6:.6f}")
    return ("\n".join(lines) + "\n").encode()


class _Forecaster(Model):
    """Writes the history SQL and, as the model would, declares the forecast on run_sql.

    ``answer`` is what it does when asked to word the rows: ``cite`` writes a figure
    from them (the rig's default), ``no`` says the rows do not answer the question
    (true: they are history, not the future), ``year`` writes a year that no row holds.
    """

    def __init__(
        self, declare: dict[str, Any] | None, *, sql: str = HISTORY_SQL, answer: str = "cite"
    ) -> None:
        super().__init__()
        self.declare = declare
        self.sql = sql
        self.answer = answer
        self.answer_calls = 0
        self.run_sql_schemas: list[dict[str, Any]] = []

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **kw: Any) -> Any:
        names = {t["function"]["name"] for t in tools or []}
        if "return_answer" in names:
            self.answer_calls += 1
            if self.answer == "no":
                return _call(
                    "return_answer",
                    {
                        "direct_answer": "These rows are past months, not a forecast.",
                        "answers_question": False,
                        "figures": [],
                    },
                )
            if self.answer == "year":
                return _call(
                    "return_answer",
                    {
                        "direct_answer": "Sales have grown every year since 2009.",
                        "answers_question": True,
                        "figures": [],
                    },
                )
        if "return_answer" in names or "list_quantities" in names:
            return super().__call__(messages, tools=tools, **kw)
        for tool in tools or []:
            if tool["function"]["name"] == "run_sql":
                self.run_sql_schemas.append(json.loads(json.dumps(tool["function"])))
        args: dict[str, Any] = {"sql": self.sql, "answers_question": True}
        if self.declare is not None:
            args["forecast"] = self.declare
        return _call("run_sql", args)


class _Desk:
    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        declare: dict[str, Any] | None = DECLARED,
        csv: bytes | None = None,
        sql: str = HISTORY_SQL,
        answer: str = "cite",
        table: str = "sales",
    ) -> None:
        monkeypatch.setenv("DMS_ML_STUDIO_DIR", str(tmp_path / "runs"))
        # A scripted model: the deadline here only guards a slow shared test host.
        monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "300")
        self.rig = Rig(tmp_path, monkeypatch)
        monkeypatch.delenv("DMS_ONTO_ASK", raising=False)
        monkeypatch.setenv(plain_path.FLAG, "1")
        self.model = _Forecaster(declare, sql=sql, answer=answer)
        monkeypatch.setattr(plain_path, "_guarded_ov", lambda: self.model)
        plain_path.reset_cache()
        self.space = self.rig.first_space
        self.gates: list[str] = []
        self.allowed = True

        def gate(*, action: str, **_: Any) -> ComplianceDecision:
            self.gates.append(action)
            return ComplianceDecision(
                allowed=self.allowed, reason="test", action=action, event_id="evt_forecast"
            )

        monkeypatch.setattr("dms_api.routes.ml_studio.compliance_gate", gate)
        got = self.rig.client.post(
            "/v1/studio/ingest-batch",
            data={"space_id": self.space},
            files=[("files", (f"{table}.csv", csv or _sales_csv(), "text/csv"))],
        )
        assert got.status_code == 200 and got.json()["ingested"] == 1, got.text

    def ask(self, question: str = Q) -> dict[str, Any]:
        env = self.rig.ask(question, self.space)
        assert_envelope_valid(env)
        return env

    def start(self, env: dict[str, Any], space: str | None = None) -> Any:
        request = env["forecast_request"]
        body = {
            "question": Q,
            "space_id": space or self.space,
            "sql": env["sql_used"],
            "month_column": request["month_column"],
            "value_column": request["value_column"],
            "months_ahead": request["months_ahead"],
        }
        if request.get("year_column"):
            body["year_column"] = request["year_column"]
        return self.rig.client.post("/v1/studio/ml/forecasts", json=body)

    def finish(self, run_id: str) -> dict[str, Any]:
        doc: dict[str, Any] = {}
        for _ in range(300):
            got = self.rig.client.get(f"/v1/studio/ml/runs/{run_id}?space_id={self.space}")
            assert got.status_code == 200, got.text
            doc = got.json()
            if doc["status"] not in {"queued", "running"}:
                return doc
            time.sleep(0.1)
        raise AssertionError(f"run did not finish: {doc.get('steps')}")


def _numbers(text: str) -> list[str]:
    """Every figure in the text, month labels kept whole, thousands marks dropped."""
    found = re.findall(r"\d{4}-\d{2}|-?\d[\d,]*(?:\.\d+)?", text)
    return [f.replace(",", "") for f in found]


def _cells(*tables: list[dict[str, Any]]) -> set[str]:
    out: set[str] = set()
    for table in tables:
        for row in table:
            for value in row.values():
                if isinstance(value, bool) or value is None:
                    continue
                if isinstance(value, int | float):
                    out.add(f"{float(value):.2f}")
                    out.add(str(value))
                else:
                    out.add(str(value))
    return out


def _figure_in(figure: str, cells: set[str]) -> bool:
    if re.fullmatch(r"\d{4}-\d{2}", figure):
        return figure in cells
    return f"{float(figure):.2f}" in cells or figure in cells


# ---------------------------------------------------------------- the whole path


def test_ask_then_forecast_shows_sql_script_steps_and_figures_from_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch)
    env = desk.ask()

    # The history is a normal answer with its own badge: no new badge value.
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["badge"] == plain_path.PLAIN_BADGE
    assert env["sql_used"] == HISTORY_SQL
    # 36 full months and the part month: the answer shows every row the SQL returned.
    assert len(env["rows"]) == 37
    assert env["forecast_request"] == {**REQUEST, "sql": HISTORY_SQL}
    # The server wrote the sentence: the model was not asked to word or judge it.
    assert env["text"] == HISTORY_TEXT
    assert desk.model.answer_calls == 0
    # The model was offered the field; nothing read the question to offer it.
    assert "forecast" in desk.model.run_sql_schemas[0]["parameters"]["properties"]

    started = desk.start(env)
    assert started.status_code == 202, started.text
    assert desk.gates == ["studio.ml_run"]
    doc = desk.finish(started.json()["run_id"])
    assert doc["status"] == "succeeded", (doc["steps"], doc.get("output"))

    # The SQL the model wrote is kept whole in the run record, and marked as the model's.
    assert doc["sql"] == HISTORY_SQL
    assert doc["sql_author"] == "model"
    # The script is the file that ran, labelled Netie's, with its hash.
    raw = SCRIPT.read_bytes()
    assert doc["script"]["source"] == raw.decode("utf-8")
    assert doc["script"]["sha256"] == hashlib.sha256(raw).hexdigest()
    assert doc["script"]["author"] == "netie"
    # The first and last date are the table's own, read by the server.
    assert doc["dates"]["column"] == "sold_on"
    assert (doc["dates"]["first_day"], doc["dates"]["last_day"]) == ("2022-01-01", "2025-01-14")
    assert doc["call"] == (
        "forecast(rows, month='month', value='sales', months_ahead=3, "
        "first_day='2022-01-01', last_day='2025-01-14')"
    )

    # Steps, written by the server, in order, each with a real start, end and result.
    assert [step["name"] for step in doc["steps"]] == STEPS
    for step in doc["steps"]:
        assert step["status"] == "done", step
        assert step["started"] <= step["ended"]
        assert step["ms"] >= 0
        assert step["result"]
    assert doc["steps"][0]["result"]["rows_read"] == 37
    clean = doc["steps"][2]["result"]
    assert clean["full_months"] == 36
    assert clean["part_months"] == [
        {"month": "2025-01", "edge": "end", "day": "2025-01-14", "missing_days": 17, "used": False}
    ]

    out = doc["output"]
    assert out["status"] == "forecast"
    assert out["winner"] != out["baseline"]
    # The half month at the end is not a month of history; the forecast starts there.
    assert out["months"]["last"] == "2024-12"
    assert [p["month"] for p in out["forecast"]] == ["2025-01", "2025-02", "2025-03"]
    assert doc["notes"] == ["Jan 2025 is left out as a part month: its data ends on 14 Jan 2025."]
    # Next to the score: the winner was picked on the months it is scored on.
    assert doc["score_note"] == (
        "The model was picked on these same 3 months, so it may be further off than this "
        "on new months."
    )
    for point in out["forecast"]:
        assert point["low"] <= point["value"] <= point["high"]
    held = [r for r in doc["rows"] if r["part"] == "held_out"]
    assert [r["month"] for r in held] == ["2024-10", "2024-11", "2024-12"]
    assert all(r["forecast"] is not None for r in held)

    # Each model with its held-out miss beside the baseline.
    by_name = {m["name"]: m for m in doc["model_rows"]}
    assert by_name["same_month_last_year"]["role"] == "baseline"
    assert by_name[out["winner"]]["picked"] is True
    assert by_name["last_month_value"]["role"] == "baseline"
    for base in ("same_month_last_year", "last_month_value"):
        assert by_name[out["winner"]]["held_out_miss"] < by_name[base]["held_out_miss"]
    assert all(m["held_out_months"] == "Oct to Dec 2024" for m in doc["model_rows"])

    # The sentences the person reads: each figure is a forecast cell of the card's rows,
    # said whole; the exact cents stay in the rows.
    ahead = [r for r in doc["rows"] if r["part"] == "forecast"]
    whole = [f"{r['forecast']:,.0f}" for r in ahead]
    assert doc["sentence"] == (
        f"Sales are likely to be about {whole[0]} in Jan 2025, {whole[1]} in Feb and "
        f"{whole[2]} in Mar."
    )
    spans = [f"{r['low']:,.0f} to {r['high']:,.0f}" for r in ahead]
    assert doc["range_sentence"] == (
        f"The likely range is {spans[0]} in Jan 2025, {spans[1]} in Feb and {spans[2]} in Mar."
    )
    # "How sure is this?": the picked model's miss and the best simple guess, from the
    # model rows.
    picked = by_name[out["winner"]]["held_out_miss"]
    guess = min(by_name[b]["held_out_miss"] for b in ("same_month_last_year", "last_month_value"))
    assert doc["sure"] == [
        f"Tested on Oct to Dec 2024: it was off by {picked:,.2f} on average.",
        f"The best simple guess was off by {guess:,.2f}.",
    ]

    # Running the shown script again on the stored rows gives the same figures.
    space: dict[str, Any] = {"__name__": "rerun"}
    exec(compile(doc["script"]["source"], "ml_forecast_script.py", "exec"), space)
    again = space["forecast"](
        doc["input_rows"],
        month="month",
        value="sales",
        months_ahead=3,
        first_day="2022-01-01",
        last_day="2025-01-14",
    )
    assert again == out

    # Reload: the same record comes back.
    assert desk.finish(started.json()["run_id"]) == doc


def test_a_denied_gate_starts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch)
    env = desk.ask()
    desk.allowed = False
    got = desk.start(env)
    assert got.status_code == 403
    assert desk.gates == ["studio.ml_run"]
    runs = tmp_path / "runs"
    assert not runs.exists() or not list(runs.glob("*.json"))


def test_too_short_history_refuses_and_names_the_numbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, csv=_sales_csv(months=10))
    env = desk.ask()
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "refused"
    assert doc["output"]["reason"] == "too_short"
    assert doc["sentence"] == (
        "There are 10 full months of history and this forecast needs at least 15, "
        "so no forecast line is drawn. With 27 or more, the model that knows the month "
        "of the year could be tried as well."
    )
    assert doc["output"]["forecast"] == []
    assert [r for r in doc["rows"] if r["part"] == "forecast"] == []
    clean = [s for s in doc["steps"] if s["name"] == "clean"][0]
    assert clean["status"] == "refused"
    assert clean["result"]["reason"] == "too_short"
    # Nothing after the refused step ran.
    assert [s["name"] for s in doc["steps"]] == ["read_history", "read_dates", "clean"]
    assert doc["notes"] == ["Nov 2022 is left out as a part month: its data ends on 14 Nov 2022."]


def test_gaps_refuse_and_name_the_missing_months(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, csv=_sales_csv(skip={20, 21}))
    env = desk.ask()
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "refused"
    assert doc["sentence"] == (
        "The history has 2 missing months (Sep 2023, Oct 2023), so no forecast line is drawn. "
        "Ask for history with every month present."
    )
    assert doc["output"]["forecast"] == []


def test_flags_off_offer_nothing_and_keep_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch, workflows=False)
    desk = _Desk(tmp_path, monkeypatch)
    env = desk.ask()
    # Off, the ask is as it was: history is not served for a forecast ask.
    assert env["abstained"] is True
    assert env["rows"] == []
    assert "predict/forecast ask answered by historical SQL: history pad" in env["assumptions"]
    assert "forecast_request" not in env
    assert "forecast" not in desk.model.run_sql_schemas[0]["parameters"]["properties"]
    got = desk.rig.client.post(
        "/v1/studio/ml/forecasts",
        json={"question": Q, "space_id": desk.space, "sql": HISTORY_SQL, **REQUEST},
    )
    assert got.status_code == 404
    assert desk.gates == []


def test_no_declaration_no_forecast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The model did not say forecast: no card, and the old history guard still holds."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, declare=None)
    env = desk.ask()
    assert env["abstained"] is True
    assert "forecast_request" not in env


def test_a_declaration_naming_missing_columns_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, declare={**DECLARED, "value_column": "total"})
    env = desk.ask()
    # Still refused, in one plain sentence that says how to ask. No rows, no figure.
    assert env["abstained"] is True
    assert env["text"] == forecast_ask.REFUSED_TEXT
    assert env["rows"] == [] and env["values"] == []
    assert "forecast_request" not in env
    assert desk.model.answer_calls == 0


# ---------------------------------------------------------------- the script on its own


def _rows(values: list[float], *, start: tuple[int, int] = (2022, 1)) -> list[dict[str, Any]]:
    out = []
    for i, value in enumerate(values):
        index = start[0] * 12 + start[1] - 1 + i
        year, month = index // 12, index % 12 + 1
        out.append({"month": f"{year:04d}-{month:02d}-01", "sales": value})
    return out


def _span(rows: list[dict[str, Any]]) -> tuple[str, str]:
    """The first and last day of a run of whole months."""
    year, month = int(rows[-1]["month"][:4]), int(rows[-1]["month"][5:7])
    last = calendar.monthrange(year, month)[1]
    return rows[0]["month"], f"{year:04d}-{month:02d}-{last:02d}"


def _run(
    rows: list[dict[str, Any]],
    months_ahead: int = 3,
    *,
    first_day: str | None = "",
    last_day: str | None = "",
) -> dict[str, Any]:
    first, last = _span(rows)
    return ml_forecast_script.forecast(
        rows,
        month="month",
        value="sales",
        months_ahead=months_ahead,
        first_day=first if first_day == "" else first_day,
        last_day=last if last_day == "" else last_day,
    )


def test_nothing_beats_the_baseline_so_no_line_is_drawn() -> None:
    # The same twelve months every year: last year's month is exact, nothing misses less.
    season = [100.0, 140.0, 90.0, 300.0, 120.0, 80.0, 60.0, 210.0, 170.0, 95.0, 130.0, 250.0]
    out = _run(_rows(season * 3))
    assert out["status"] == "no_better_than_baseline"
    assert out["winner"] is None
    assert out["forecast"] == []
    sentence = ml_studio.forecast_sentence(out, "sales")
    last = [m for m in out["models"] if m["name"] == "last_month_value"][0]["held_out_miss"]
    assert last == pytest.approx((75.0 + 40.0 + 80.0) / 3, abs=0.01)
    assert sentence == (
        "No model was less off than the simple guesses on the months used to test it, "
        f"Oct to Dec 2024 (the same month last year was off by 0.00 and last month's value "
        f"was off by {last:,.2f} on average), so no forecast line is drawn."
    )
    rows, models = ml_studio.forecast_rows(out)
    assert [r for r in rows if r["part"] == "forecast"] == []
    assert not any(m["picked"] for m in models)


def test_trend_and_season_needs_two_years_of_training() -> None:
    out = _run(_rows([_amount(i) for i in range(20)]))
    seasonal = [m for m in out["models"] if m["name"] == "trend_and_season"][0]
    assert seasonal["status"] == "skipped"
    assert seasonal["skipped_because"] == "needs 24 months to learn from"


def test_a_repeated_month_and_an_unreadable_month_refuse() -> None:
    rows = _rows([_amount(i) for i in range(30)])
    out = _run(rows + [dict(rows[4])])
    assert out["status"] == "refused" and out["reason"] == "month_repeated"
    bad = [dict(r) for r in rows]
    bad[3]["month"] = "March"
    out = _run(bad)
    assert out["status"] == "refused" and out["reason"] == "month_unreadable"
    empty = [dict(r) for r in rows]
    empty[5]["sales"] = None
    out = _run(empty)
    assert out["status"] == "refused" and out["reason"] == "value_empty"


def test_the_library_call_is_the_real_one() -> None:
    from sklearn.linear_model import LinearRegression

    out = _run(_rows([_amount(i) for i in range(36)]))
    params = ", ".join(f"{k}={v!r}" for k, v in sorted(LinearRegression().get_params().items()))
    line = [m for m in out["models"] if m["name"] == "trend_line"][0]
    assert line["call"] == (
        f"sklearn.linear_model.LinearRegression({params}).fit(X[month number], y)"
    )


def test_the_script_runs_standalone_from_its_file(tmp_path: Path) -> None:
    import subprocess
    import sys

    rows = _rows([_amount(i) for i in range(36)])
    path = tmp_path / "rows.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    done = subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            str(path),
            "--month",
            "month",
            "--value",
            "sales",
            "--months-ahead",
            "3",
            "--first-day",
            _span(rows)[0],
            "--last-day",
            _span(rows)[1],
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    assert json.loads(done.stdout) == json.loads(json.dumps(_run(rows)))


# ---------------------------------------------------------------- the run record


def test_a_failed_step_shows_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    monkeypatch.setenv("DMS_ML_STUDIO_DIR", str(tmp_path / "runs"))
    rows = _rows([_amount(i) for i in range(36)])
    monkeypatch.setattr(ml_studio, "read_history", lambda _space, _sql: (rows, None))
    first, last = _span(rows)
    monkeypatch.setattr(
        ml_studio,
        "read_dates",
        lambda *_a, **_k: ({"column": "sold_on", "first_day": first, "last_day": last}, None),
    )
    real = ml_forecast_script._fit

    def broken(name: str, y: Any, slots: Any) -> Any:
        if name == "trend_line":
            raise FloatingPointError("planted")
        return real(name, y, slots)

    monkeypatch.setattr(ml_forecast_script, "_fit", broken)
    doc = ml_studio.start_forecast(
        question=Q,
        space_id="sp",
        sql=HISTORY_SQL,
        month_column="month",
        value_column="sales",
        months_ahead=3,
        actor="a",
        inline=True,
    )
    assert doc["status"] == "failed"
    assert doc["error"] == "FloatingPointError"
    by_name = {s["name"]: s for s in doc["steps"]}
    assert by_name["fit:same_month_last_year"]["status"] == "done"
    assert by_name["fit:trend_line"]["status"] == "failed"
    assert "test" not in by_name
    assert doc["sentence"] == "A forecast step failed. Ask again, and if it fails again, report it."
    assert ml_studio.read_run(doc["run_id"], actor="a", space_id="sp") == doc


def test_a_run_past_its_deadline_closes_its_open_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    monkeypatch.setenv("DMS_ML_STUDIO_DIR", str(tmp_path / "runs"))
    run_id = "a" * 32
    ml_studio._write(
        run_id,
        {
            "run_id": run_id,
            "kind": ml_studio.FORECAST_KIND,
            "status": "running",
            "space_id": "sp",
            "actor": "a",
            "deadline_epoch": time.time() - 1,
            "steps": [{"name": "fit:trend_line", "status": "running", "started": "t"}],
        },
    )
    doc = ml_studio.read_run(run_id, actor="a", space_id="sp")
    assert doc is not None
    assert doc["status"] == "failed"
    assert doc["steps"][0]["status"] == "failed"
    assert doc["steps"][0]["result"] == {"reason": "time_budget"}
    assert doc["sentence"] == "The forecast ran out of time and was stopped. Ask again."


# ---------------------------------------------------------------- no word rules


def test_the_flag_pair_is_the_exact_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch)
    assert forecast_ask.enabled() is True
    for value in ("", "0", "true", "01", " 1", "1 "):
        monkeypatch.setenv("DMS_STUDIO_WORKFLOWS", value)
        assert forecast_ask.enabled() is False
    _flags(monkeypatch, ml=False)
    assert forecast_ask.enabled() is False


def test_off_the_tools_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, workflows=False)
    from dms_executor import answer_declared

    tools = answer_declared.run_sql_tool(plain_path._tool_defs())
    assert json.dumps(forecast_ask.with_field(tools)) == json.dumps(tools)
    env = {"rows": [{"month": "2024-01", "sales": 2}], "sql_used": "select 1"}

    class _S:
        forecast_declared = {**DECLARED}

    assert forecast_ask.stamp(dict(env), _S()) == env


def test_no_question_text_decides_a_forecast() -> None:
    """The decision is the model's field. These files never read the question."""
    for path in (
        ROOT / "packages/executor/dms_executor/forecast_ask.py",
        SCRIPT,
    ):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        names |= {a.arg for n in ast.walk(tree) if isinstance(n, ast.arguments) for a in n.args}
        assert not {name for name in names if "question" in name.lower()}, path.name
    tree = ast.parse((ROOT / "packages/executor/dms_executor/ml_studio.py").read_text())
    readers = {
        "execute_forecast",
        "read_history",
        "forecast_sentence",
        "forecast_rows",
        "_settle_forecast",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name in readers:
            used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            assert "question" not in used, node.name


# ---------------------------------------------------------------- review 2026-12-27


def _csv(months: int = 36, *, first_start: int = 1, last_end: int | None = None) -> bytes:
    """Six sales a month for ``months`` whole months from January 2022, no part month after.

    The first month's sales start on day ``first_start``. The last month's last sale is on
    day ``last_end`` (its last day when None).
    """
    lines = ["sold_on,amount"]
    for i in range(months):
        year, month = 2022 + i // 12, i % 12 + 1
        end = calendar.monthrange(year, month)[1]
        days = [1, 5, 10, 15, 20, end]
        if i == 0 and first_start > 1:
            days = [first_start + k for k in range(5)] + [end]
        if i == months - 1 and last_end is not None:
            days = [1, 5, 10, 15, 20, last_end]
        for day in days:
            lines.append(f"{year:04d}-{month:02d}-{day:02d},{_amount(i) / 6:.6f}")
    return ("\n".join(lines) + "\n").encode()


@pytest.mark.parametrize("answer", ["no", "year"])
def test_the_model_is_not_asked_to_word_a_declared_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """Finding 1. A model that would say the rows do not answer, or write a year no row holds."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, answer=answer)
    env = desk.ask()
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["text"] == HISTORY_TEXT
    assert env["badge"] == plain_path.PLAIN_BADGE
    assert len(env["rows"]) == 37
    assert env["rows"][0]["sales"] == pytest.approx(_amount(0))
    assert env["forecast_request"] == {**REQUEST, "sql": HISTORY_SQL}
    assert desk.model.answer_calls == 0
    # The block below the answer runs from it.
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded"
    assert doc["output"]["status"] == "forecast"


def test_a_normal_ask_still_goes_through_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    sql = "SELECT SUM(CAST(amount AS DOUBLE)) AS total_sales FROM bronze.sales"
    desk = _Desk(tmp_path, monkeypatch, declare={"future_months": False}, sql=sql)
    env = desk.ask("What are total sales?")
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert "forecast_request" not in env
    total = sum(_amount(i) for i in range(37))
    assert env["rows"] == [{"total_sales": pytest.approx(total)}]
    assert f"{total:,.2f}" in env["text"]
    assert env["text"] != HISTORY_TEXT
    # The field is required on run_sql while the flags are on; the model said no.
    assert "forecast" in desk.model.run_sql_schemas[0]["parameters"]["required"]


AVERAGE_TIMES_THREE = (
    "SELECT AVG(m) * 3 AS forecast_next_3_months FROM ("
    "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) AS month, "
    "SUM(CAST(amount AS DOUBLE)) AS m FROM bronze.sales GROUP BY 1) AS t"
)


@pytest.mark.parametrize(
    "asked",
    [
        "Forecast net revenue for the next 3 months",
        "预测未来三个月的净收入",
        "Ramalkan hasil bersih untuk 3 bulan akan datang",
    ],
    ids=["en", "zh", "ms"],
)
@pytest.mark.parametrize(
    "declare",
    [{"future_months": True}, DECLARED],
    ids=["future_only", "columns_not_in_rows"],
)
def test_an_average_times_three_is_never_served_as_a_forecast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: str, declare: dict[str, Any]
) -> None:
    """Finding 2. The model says future months; the rows are one figure, not a monthly history."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, declare=declare, sql=AVERAGE_TIMES_THREE)
    env = desk.ask(asked)
    assert env["abstained"] is True
    assert env["text"] == forecast_ask.REFUSED_TEXT
    assert env["rows"] == [] and env["values"] == []
    assert "forecast_request" not in env
    assert forecast_ask.REFUSED_REASON in env["assumptions"]
    assert desk.model.answer_calls == 0


def test_the_future_field_reads_no_question_words() -> None:
    """The decision is the field; the same field gives the same outcome in any language."""
    declared = forecast_ask.parse(DECLARED)
    assert declared == {**REQUEST, "future_months": True}
    assert forecast_ask.parse({"future_months": False}) == {"future_months": False}
    assert forecast_ask.parse({"future_months": True}) == {"future_months": True}
    assert forecast_ask.parse(REQUEST) == {**REQUEST, "future_months": True}
    assert forecast_ask.parse({"month_column": "m"}) is None
    rows = [{"month": "2026-11", "sales": 1.0}, {"month": "2026-12", "sales": 2.0}]
    assert forecast_ask.monthly_history(rows, declared or {})
    assert not forecast_ask.monthly_history(rows[:1], declared or {})
    assert not forecast_ask.monthly_history([rows[0], rows[0]], declared or {})
    assert not forecast_ask.monthly_history([{"forecast": 3.0}, {"forecast": 4.0}], declared or {})


def test_the_last_day_is_the_tables_own_not_the_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 7. The model's SQL says each month ends on its last day; the table says 14 Jan."""
    _flags(monkeypatch)
    sql = (
        "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) AS month, "
        "SUM(CAST(amount AS DOUBLE)) AS sales, "
        "LAST_DAY(MAX(CAST(sold_on AS DATE))) AS last_day "
        "FROM bronze.sales GROUP BY 1 ORDER BY 1"
    )
    desk = _Desk(tmp_path, monkeypatch, sql=sql)
    env = desk.ask()
    assert env["forecast_request"]["sql"] == sql
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["dates"]["last_day"] == "2025-01-14"
    assert doc["output"]["months"]["last"] == "2024-12"
    assert doc["notes"] == ["Jan 2025 is left out as a part month: its data ends on 14 Jan 2025."]
    assert [p["month"] for p in doc["output"]["forecast"]] == ["2025-01", "2025-02", "2025-03"]


def test_a_closed_last_weekend_may_be_a_part_month_and_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, csv=_csv(last_end=29))
    env = desk.ask()
    assert env["text"] == "Monthly history, 36 rows. The forecast block is below."
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded"
    assert doc["output"]["months"]["last"] == "2024-12"
    assert doc["notes"] == [
        "Dec 2024 may be a part month: its data ends on 29 Dec 2024, 2 days before the month "
        "ends. It was used as a full month."
    ]


def test_a_part_first_month_is_found_and_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, csv=_csv(first_start=15))
    env = desk.ask()
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded"
    assert doc["output"]["months"]["first"] == "2022-02"
    assert doc["output"]["months"]["count"] == 35
    assert doc["notes"] == ["Jan 2022 is left out as a part month: its data starts on 15 Jan 2022."]


def test_script_part_months_at_both_edges() -> None:
    rows = _rows([_amount(i) for i in range(30)])
    out = _run(rows, first_day="2022-01-03", last_day="2024-06-12")
    start = {"month": "2022-01", "edge": "start", "day": "2022-01-03"}
    end = {"month": "2024-06", "edge": "end", "day": "2024-06-12"}
    assert out["part_months"] == [
        {**start, "missing_days": 2, "used": True},
        {**end, "missing_days": 18, "used": False},
    ]
    assert out["months"] == {"first": "2022-01", "last": "2024-05", "count": 29}
    assert ml_studio.part_month_notes(out) == [
        "Jan 2022 may be a part month: its data starts on 3 Jan 2022, 2 days after the month "
        "starts. It was used as a full month.",
        "Jun 2024 is left out as a part month: its data ends on 12 Jun 2024.",
    ]
    # A month in the rows outside the table's own dates is refused, not fitted.
    out = _run(rows, last_day="2024-03-31")
    assert out["status"] == "refused" and out["reason"] == "dates_disagree"


def test_text_months_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 9. A table that holds months as text such as 2026-12."""
    _flags(monkeypatch)
    lines = ["month,amount"]
    for i in range(30):
        label = f"{2022 + i // 12:04d}-{i % 12 + 1:02d}"
        lines += [f"{label},{_amount(i) / 6:.6f}"] * 6
    sql = (
        "SELECT month, SUM(CAST(amount AS DOUBLE)) AS sales "
        "FROM bronze.factory GROUP BY 1 ORDER BY 1"
    )
    csv = ("\n".join(lines) + "\n").encode()
    desk = _Desk(tmp_path, monkeypatch, csv=csv, sql=sql, table="factory")
    env = desk.ask()
    assert env["text"] == "Monthly history, 30 rows. The forecast block is below.", env.get(
        "assumptions"
    )
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert doc["output"]["months"] == {"first": "2022-01", "last": "2024-06", "count": 30}
    assert doc["dates"]["first_day"] is None and doc["dates"]["last_day"] is None
    assert doc["notes"] == [
        "The table holds months, not days, so the first and last months are used as whole months."
    ]


def _factory_csv(header: str, cell: Any, months: int = 30) -> bytes:
    """Six records a month; ``cell(i)`` writes month ``i``'s month cells."""
    lines = [header]
    for i in range(months):
        lines += [f"{cell(i)},{_amount(i) / 6:.6f}"] * 6
    return ("\n".join(lines) + "\n").encode()


def test_number_months_are_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2026-12-28. Months stored as numbers such as 202507."""
    _flags(monkeypatch)
    csv = _factory_csv("period,amount", lambda i: f"{2022 + i // 12:04d}{i % 12 + 1:02d}")
    sql = (
        "SELECT CAST(period AS INTEGER) AS period, SUM(CAST(amount AS DOUBLE)) AS sales "
        "FROM bronze.factory GROUP BY 1 ORDER BY 1"
    )
    declare = {**DECLARED, "month_column": "period"}
    desk = _Desk(tmp_path, monkeypatch, csv=csv, sql=sql, table="factory", declare=declare)
    env = desk.ask()
    assert env["text"] == "Monthly history, 30 rows. The forecast block is below.", (
        env["text"],
        env.get("assumptions"),
    )
    assert env["rows"][0] == {"period": 202201, "sales": pytest.approx(_amount(0))}
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert doc["output"]["months"] == {"first": "2022-01", "last": "2024-06", "count": 30}
    assert [p["month"] for p in doc["output"]["forecast"]] == ["2024-07", "2024-08", "2024-09"]


def test_year_and_month_in_two_columns_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2026-12-28. The year in one column and the month number in another."""
    _flags(monkeypatch)
    csv = _factory_csv("yr,mon,amount", lambda i: f"{2022 + i // 12},{i % 12 + 1}")
    sql = (
        "SELECT CAST(yr AS INTEGER) AS yr, CAST(mon AS INTEGER) AS mon, "
        "SUM(CAST(amount AS DOUBLE)) AS sales FROM bronze.factory GROUP BY 1, 2 ORDER BY 1, 2"
    )
    declare = {**DECLARED, "month_column": "mon", "year_column": "yr"}
    desk = _Desk(tmp_path, monkeypatch, csv=csv, sql=sql, table="factory", declare=declare)
    env = desk.ask()
    assert env["text"] == "Monthly history, 30 rows. The forecast block is below.", (
        env["text"],
        env.get("assumptions"),
    )
    assert env["forecast_request"]["year_column"] == "yr"
    assert env["rows"][0] == {"yr": 2022, "mon": 1, "sales": pytest.approx(_amount(0))}
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert doc["dates"]["first_month"] == "2022-01" and doc["dates"]["last_month"] == "2024-06"
    assert doc["call"].endswith("year='yr')")
    assert doc["output"]["months"] == {"first": "2022-01", "last": "2024-06", "count": 30}
    assert [p["month"] for p in doc["output"]["forecast"]] == ["2024-07", "2024-08", "2024-09"]


def test_months_that_cannot_be_read_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2026-12-28. The reason is the months, not that the history is not real."""
    _flags(monkeypatch)
    csv = _factory_csv("label,amount", lambda i: f"M{i % 12 + 1}-{22 + i // 12}")
    sql = (
        "SELECT label AS month, SUM(CAST(amount AS DOUBLE)) AS sales "
        "FROM bronze.factory GROUP BY 1 ORDER BY 1"
    )
    desk = _Desk(tmp_path, monkeypatch, csv=csv, sql=sql, table="factory")
    env = desk.ask()
    assert env["abstained"] is True
    assert env["text"] == forecast_ask.MONTHS_TEXT
    assert env["text"] != forecast_ask.REFUSED_TEXT
    assert forecast_ask.MONTHS_REASON in env["assumptions"]
    assert env["rows"] == [] and "forecast_request" not in env


def test_date_span_follows_the_month_through_a_cte_and_a_subquery() -> None:
    sql = (
        "WITH s AS (SELECT CAST(sold_on AS DATE) AS d, amount FROM bronze.sales "
        "WHERE amount > 0) "
        "SELECT month, total FROM (SELECT DATE_TRUNC('month', d) AS month, SUM(amount) AS total "
        "FROM s GROUP BY 1) AS t ORDER BY 1"
    )
    built = ml_studio.date_span_sql(sql, "month")
    assert built is not None
    span, column = built
    assert column == "sold_on"
    assert "MIN(TRY_CAST(sold_on AS DATE)) AS first_day" in span
    # A filter on another column is not the table's span (recheck 3b).
    assert "amount > 0" not in span
    assert "GROUP BY" not in span
    # A month made of two columns has no one date under it.
    two = "SELECT a || b AS month, SUM(x) AS v FROM t GROUP BY 1"
    assert ml_studio.date_span_sql(two, "month") is None


def test_an_unknown_space_is_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch)
    env = desk.ask()
    got = desk.start(env, space="spc_does_not_exist")
    assert got.status_code == 404
    assert got.json()["detail"] == "space_not_found"
    assert desk.gates == []


def _open_run(run_id: str, boot: str) -> None:
    ml_studio._write(
        run_id,
        {
            "run_id": run_id,
            "kind": ml_studio.FORECAST_KIND,
            "status": "running",
            "space_id": "sp",
            "actor": "a",
            "server_boot": boot,
            "deadline_epoch": time.time() + 100,
            "steps": [{"name": "fit:trend_line", "status": "running", "started": "t"}],
        },
    )


def test_a_run_open_when_the_server_stopped_is_closed_at_start_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 8. Start-up closes it with its own sentence, not 'ran out of time'."""
    from dms_api.app import create_app
    from fastapi.testclient import TestClient

    _flags(monkeypatch)
    monkeypatch.setenv("DMS_ML_STUDIO_DIR", str(tmp_path / "runs"))
    _open_run("b" * 32, "an_earlier_process")
    _open_run("c" * 32, ml_studio.SERVER_BOOT)
    with TestClient(create_app()):
        pass
    doc = ml_studio.read_run("b" * 32, actor="a", space_id="sp")
    assert doc is not None
    assert doc["status"] == "failed"
    assert doc["sentence"] == "The server restarted during this forecast. Ask again."
    assert doc["steps"][0]["status"] == "failed"
    assert doc["steps"][0]["result"] == {"reason": "server_restarted"}
    # A run of this process is left to finish.
    assert (ml_studio.read_run("c" * 32, actor="a", space_id="sp") or {})["status"] == "running"


def test_flags_off_start_up_reads_no_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _flags(monkeypatch, ml=False)
    monkeypatch.setenv("DMS_ML_STUDIO_DIR", str(tmp_path / "runs"))
    assert ml_studio.close_open_runs() == 0
    assert not (tmp_path / "runs").exists()


def test_sentences_name_the_measure_and_count_right() -> None:
    """Finding 9. A name for people, and one month against many."""
    assert ml_studio.value_label("net_goods_revenue") == "net goods revenue"
    assert ml_studio.value_label("NetRevenue") == "net revenue"
    gaps = {
        "status": "refused",
        "reason": "gaps",
        "refused_detail": {"missing": ["2023-09"], "missing_count": 1},
    }
    assert ml_studio.forecast_sentence(gaps, "sales") == (
        "The history has 1 missing month (Sep 2023), so no forecast line is drawn. "
        "Ask for history with every month present."
    )
    short = {
        "status": "refused",
        "reason": "too_short",
        "refused_detail": {"full_months": 1, "needed": 15},
    }
    assert ml_studio.forecast_sentence(short, "sales").startswith(
        "There is 1 full month of history and this forecast needs at least 15"
    )
    out = _run(_rows([_amount(i) for i in range(36)]))
    assert out["status"] == "forecast"
    label = ml_studio.value_label("net_goods_revenue")
    assert ml_studio.forecast_sentence(out, label).startswith(
        "Net goods revenue is likely to be about "
    )
    assert ml_studio.forecast_sentence(out, "sales").startswith("Sales are likely to be about ")


def test_the_script_claims_nothing_about_who_wrote_it() -> None:
    """Finding 5. Its first lines say what it is, not who wrote it."""
    head = "\n".join(SCRIPT.read_text(encoding="utf-8").splitlines()[:8]).lower()
    for claim in ("written by", "people", "not by ai", "human"):
        assert claim not in head, claim
    assert "ships with the app" in head


# ---------------------------------------------------------------- recheck 2026-12-27


def _refused_at_ask(env: dict[str, Any], desk: _Desk) -> None:
    """Abstained in the one plain sentence: no rows, no figure, no forecast block."""
    assert env["abstained"] is True, (env["text"], env.get("assumptions"))
    assert env["text"] == forecast_ask.REFUSED_TEXT
    assert env["rows"] == [] and env["values"] == []
    assert "forecast_request" not in env
    assert forecast_ask.REFUSED_REASON in env["assumptions"]
    assert desk.model.answer_calls == 0


PROJECTED_SQL = (
    "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) + INTERVAL 12 MONTH AS month, "
    "SUM(CAST(amount AS DOUBLE)) * 1.1 AS sales FROM bronze.sales "
    "WHERE CAST(sold_on AS DATE) BETWEEN DATE '2024-02-01' AND DATE '2024-04-30' "
    "GROUP BY 1 ORDER BY 1"
)
SHIFTED_SQL = (
    "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) + INTERVAL 1 YEAR AS month, "
    "SUM(CAST(amount AS DOUBLE)) AS sales FROM bronze.sales GROUP BY 1 ORDER BY 1"
)


@pytest.mark.parametrize("sql", [PROJECTED_SQL, SHIFTED_SQL], ids=["last_year_x1.1", "shifted"])
def test_projected_months_are_not_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sql: str
) -> None:
    """Recheck 1. Months the table does not hold are made up, not history."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, sql=sql)
    _refused_at_ask(desk.ask(), desk)


class _Unfilled(_Forecaster):
    """Leaves the field out, or fills it with text, on every run_sql; each call a new one."""

    def __init__(self, declare: Any, sql: str) -> None:
        super().__init__(None, sql=sql)
        self.raw = declare
        self.run_sql_calls = 0
        self.replies: list[str] = []

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **kw: Any) -> Any:
        names = {t["function"]["name"] for t in tools or []}
        if "return_answer" in names or "list_quantities" in names:
            return super().__call__(messages, tools=tools, **kw)
        self.replies = [str(m.get("content")) for m in messages if m.get("role") == "tool"]
        self.run_sql_calls += 1
        sql = self.sql + " " * self.run_sql_calls
        args: dict[str, Any] = {"sql": sql, "answers_question": True}
        if self.raw is not None:
            args["forecast"] = self.raw
        return _call("run_sql", args)


@pytest.mark.parametrize(
    "asked",
    [
        "Forecast net revenue for the next 3 months",
        "预测未来三个月的净收入",
        "Ramalkan hasil bersih untuk 3 bulan akan datang",
    ],
    ids=["en", "zh", "ms"],
)
@pytest.mark.parametrize("raw", [None, "text"], ids=["missing", "text"])
def test_an_unfilled_field_with_months_after_the_table_shows_no_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: str, raw: Any
) -> None:
    """Recheck 2, review 2026-12-28. Told once; the second statement runs, and its rows hold
    months after the table's last date: a guess at the future, refused in one sentence."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, sql=SHIFTED_SQL)
    model = _Unfilled(raw, SHIFTED_SQL)
    monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
    env = desk.ask(asked)
    assert env["abstained"] is True, (env["text"], env.get("assumptions"))
    assert env["text"] == forecast_ask.PROJECTED_TEXT
    assert env["rows"] == [] and env["values"] == []
    assert not re.search(r"\d[\d,]*\.\d", env["text"])
    assert "forecast_request" not in env
    assert forecast_ask.PROJECTED_REASON in env["assumptions"]
    assert forecast_ask.UNFILLED_REASON in env["assumptions"]
    # Told once; the second call ran.
    assert model.run_sql_calls == 2
    assert model.replies == [forecast_ask.UNFILLED_REPLY]
    assert model.answer_calls == 0


@pytest.mark.parametrize(
    "asked",
    ["What are total sales?", "总销售额是多少？", "Berapa jumlah jualan?"],
    ids=["en", "zh", "ms"],
)
def test_an_ordinary_question_is_answered_when_the_field_is_left_out_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    """Review 2026-12-28. Leaving the field out twice is no reason to refuse a past question."""
    _flags(monkeypatch)
    sql = "SELECT SUM(CAST(amount AS DOUBLE)) AS total_sales FROM bronze.sales"
    desk = _Desk(tmp_path, monkeypatch, sql=sql)
    model = _Unfilled(None, sql)
    monkeypatch.setattr(plain_path, "_guarded_ov", lambda: model)
    env = desk.ask(asked)
    total = sum(_amount(i) for i in range(37))
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert env["rows"] == [{"total_sales": pytest.approx(total)}]
    assert f"{total:,.2f}" in env["text"]
    assert "forecast_request" not in env
    # The record keeps that the model never said whether it was a forecast.
    assert forecast_ask.UNFILLED_REASON in env["assumptions"]
    assert model.replies == [forecast_ask.UNFILLED_REPLY]


MONTHS_NOTE = (
    "The table holds months, not days, so the first and last months are used as whole months."
)


@pytest.mark.parametrize("stamp", ["first", "last"])
def test_one_date_per_month_is_months_not_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stamp: str
) -> None:
    """Recheck 3a. 36 months, every sale stamped on the 1st (or on the last day)."""
    _flags(monkeypatch)
    lines = ["sold_on,amount"]
    for i in range(36):
        year, month = 2022 + i // 12, i % 12 + 1
        day = 1 if stamp == "first" else calendar.monthrange(year, month)[1]
        lines += [f"{year:04d}-{month:02d}-{day:02d},{_amount(i) / 6:.6f}"] * 6
    desk = _Desk(tmp_path, monkeypatch, csv=("\n".join(lines) + "\n").encode())
    env = desk.ask()
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert len(env["rows"]) == 36
    assert env["text"] == forecast_ask.history_sentence(env["rows"])
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert (doc["dates"]["first_day"], doc["dates"]["last_day"]) == (None, None)
    assert doc["output"]["months"] == {"first": "2022-01", "last": "2024-12", "count": 36}
    assert doc["output"]["part_months"] == []
    assert doc["notes"] == [MONTHS_NOTE]
    assert [p["month"] for p in doc["output"]["forecast"]] == ["2025-01", "2025-02", "2025-03"]


def _two_countries() -> bytes:
    """SG sells from the 1st to the last day of each month; MY from the 10th to the 20th."""
    lines = ["sold_on,country,amount"]
    for i in range(36):
        year, month = 2022 + i // 12, i % 12 + 1
        end = calendar.monthrange(year, month)[1]
        for country, days in (("SG", [1, 5, 10, 15, 20, end]), ("MY", [10, 12, 14, 16, 18, 20])):
            for day in days:
                lines.append(f"{year:04d}-{month:02d}-{day:02d},{country},{_amount(i) / 6:.6f}")
    return ("\n".join(lines) + "\n").encode()


ONE_COUNTRY_SQL = (
    "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) AS month, "
    "SUM(CAST(amount AS DOUBLE)) AS sales FROM bronze.sales WHERE country = 'MY' "
    "GROUP BY 1 ORDER BY 1"
)


def test_a_filter_on_another_column_keeps_the_tables_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recheck 3b. One country's last sale is on 20 Dec; the table runs to 31 Dec."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, csv=_two_countries(), sql=ONE_COUNTRY_SQL)
    env = desk.ask()
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert len(env["rows"]) == 36
    assert env["rows"][0]["sales"] == pytest.approx(_amount(0))
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert (doc["dates"]["first_day"], doc["dates"]["last_day"]) == ("2022-01-01", "2024-12-31")
    assert doc["output"]["months"] == {"first": "2022-01", "last": "2024-12", "count": 36}
    assert doc["notes"] == []
    assert [p["month"] for p in doc["output"]["forecast"]] == ["2025-01", "2025-02", "2025-03"]


def test_a_filter_on_the_date_itself_still_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    sql = ONE_COUNTRY_SQL.replace(
        "WHERE country = 'MY'",
        "WHERE country = 'MY' AND CAST(sold_on AS DATE) <= DATE '2024-12-20'",
    )
    desk = _Desk(tmp_path, monkeypatch, csv=_two_countries(), sql=sql)
    doc = desk.finish(desk.start(desk.ask()).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert doc["dates"]["last_day"] == "2024-12-20"
    assert doc["output"]["months"]["last"] == "2024-11"
    assert doc["notes"] == ["Dec 2024 is left out as a part month: its data ends on 20 Dec 2024."]


def test_when_last_months_value_wins_no_line_is_drawn() -> None:
    """Recheck 4. A level that stepped up and stayed: a trend beats last year, not last month."""
    out = _run(_rows([100.0] * 30 + [200.0] * 6))
    miss = {m["name"]: m["held_out_miss"] for m in out["models"]}
    # The old rule would draw a line: a candidate beats the same month last year.
    assert min(miss["trend_line"], miss["trend_and_season"]) < miss["same_month_last_year"]
    assert miss["last_month_value"] == 0.0
    assert out["status"] == "no_better_than_baseline"
    assert out["winner"] is None and out["forecast"] == []
    rows, models = ml_studio.forecast_rows(out)
    assert [r for r in rows if r["part"] == "forecast"] == []
    shown = {m["name"]: m for m in models}
    assert shown["last_month_value"]["role"] == "baseline"
    assert shown["last_month_value"]["held_out_miss"] == 0.0
    assert shown["same_month_last_year"]["held_out_miss"] == 100.0
    assert ml_studio.forecast_sentence(out, "sales") == (
        "No model was less off than the simple guesses on the months used to test it, "
        "Oct to Dec 2024 (the same month last year was off by 100.00 and last month's value "
        "was off by 0.00 on average), so no forecast line is drawn."
    )


def _spiked_csv(at: int) -> bytes:
    """The usual sales, and one more sale of 30,000 on the 10th of month ``at``."""
    year, month = 2022 + at // 12, at % 12 + 1
    return _sales_csv() + f"{year:04d}-{month:02d}-10,30000\n".encode()


@pytest.mark.parametrize(
    ("at", "label"),
    [(14, "2023-03"), (21, "2023-10")],
    ids=["month_15", "a_year_before_a_held_out_month"],
)
def test_one_very_large_month_is_named_and_draws_no_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, at: int, label: str
) -> None:
    """Recheck 5. 30,000 added to one month of about 1,500."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, csv=_spiked_csv(at))
    env = desk.ask()
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    doc = desk.finish(desk.start(env).json()["run_id"])
    out = doc["output"]
    assert out["forecast"] == []
    assert [r for r in doc["rows"] if r["part"] == "forecast"] == []
    [far] = out["far_months"]
    assert far["month"] == label
    assert far["value"] == pytest.approx(_amount(at) + 30000, abs=0.01)
    assert 1000 < far["usual"] < 2000
    named = (
        f"{ml_studio.say_month(label)} is far above the other months: {far['value']:,.0f} "
        "against a usual "
        f"{far['usual']:,.0f}."
    )
    assert named in doc["notes"]
    if at == 14:
        # Set to the usual level, the month moves the forecast by more than its range.
        assert doc["status"] == "refused" and out["reason"] == "far_month"
        assert out["refused_detail"]["without_it"] == "moved"
        assert out["refused_detail"]["moved_by"] > out["refused_detail"]["range"]
        assert doc["sentence"].startswith(
            f"{ml_studio.say_month(label)} is far above the other months "
            f"({far['value']:,.0f} against a usual "
            f"{far['usual']:,.0f}), and with it set to the usual level the forecast for "
        )
        assert doc["sentence"].endswith(
            "so no forecast line is drawn. Check that month in the data, then ask again."
        )
    else:
        # Last year's same month is the spike: no model beats last month's value.
        assert doc["status"] == "succeeded"
        assert out["status"] == "no_better_than_baseline"
        assert doc["sentence"].startswith("No model was less off than the simple guesses")


def test_a_normal_trend_and_season_names_no_month() -> None:
    out = _run(_rows([_amount(i) for i in range(36)]))
    assert out["far_months"] == [] and out["status"] == "forecast"


_GROUPED = (
    "SELECT DATE_TRUNC('month', CAST(sold_on AS DATE)) AS month, "
    "SUM(CAST(amount AS DOUBLE)) AS sales FROM bronze.sales GROUP BY 1"
)
INSIDE_SQL = {
    "cte": (f"WITH m AS ({_GROUPED}) SELECT month, sales FROM m ORDER BY 1", 37),
    "subquery": (f"SELECT month, sales FROM ({_GROUPED}) AS t ORDER BY month", 37),
    "last_24": (
        f"SELECT month, sales FROM ({_GROUPED} ORDER BY 1 DESC LIMIT 24) AS t ORDER BY month",
        24,
    ),
}


@pytest.mark.parametrize("shape", list(INSIDE_SQL))
def test_a_group_by_inside_the_statement_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """Recheck 6. The count goes where the GROUP BY is and is carried out."""
    _flags(monkeypatch)
    sql, count = INSIDE_SQL[shape]
    desk = _Desk(tmp_path, monkeypatch, sql=sql)
    env = desk.ask()
    assert env["abstained"] is False, (env["text"], env.get("assumptions"))
    assert len(env["rows"]) == count
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert doc["steps"][0]["result"]["rows_read"] == count
    assert doc["steps"][0]["result"]["columns"] == ["month", "sales"]
    assert doc["input_rows"][-1]["sales"] == pytest.approx(env["rows"][-1]["sales"])
    assert out_months(doc) == ("2024-12", count - 1)


def out_months(doc: dict[str, Any]) -> tuple[str, int]:
    months = doc["output"]["months"]
    return months["last"], months["count"]


def test_a_group_of_four_records_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    lines = ["sold_on,amount"]
    for i in range(36):
        year, month = 2022 + i // 12, i % 12 + 1
        end = calendar.monthrange(year, month)[1]
        for day in (1, 10, 20, end):
            lines.append(f"{year:04d}-{month:02d}-{day:02d},{_amount(i) / 4:.6f}")
    csv = ("\n".join(lines) + "\n").encode()
    desk = _Desk(tmp_path, monkeypatch, csv=csv, sql=INSIDE_SQL["cte"][0])
    doc = desk.finish(desk.start(desk.ask()).json()["run_id"])
    assert doc["status"] == "refused"
    assert doc["steps"][0]["result"] == {"reason": "row_level_grain"}
    assert not (doc.get("output") or {}).get("forecast")
    assert not [r for r in doc.get("rows") or [] if r["part"] == "forecast"]
    assert doc["sentence"] == ml_studio._FORECAST_SAY["row_level_grain"]


def test_more_than_twelve_months_says_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recheck 7. Asked for 24 months: the block goes 12 and the sentence says so."""
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, declare={**DECLARED, "months_ahead": 24})
    env = desk.ask()
    assert env["text"] == (
        "Monthly history, 37 rows. The forecast block is below. A forecast goes at most "
        "12 months ahead, so it shows 12 months, not 24."
    )
    assert env["forecast_request"]["months_ahead"] == 12
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "succeeded", (doc["sentence"], doc["steps"])
    assert "months_ahead=12," in doc["call"]
    assert len(doc["output"]["held_out"]["months"]) == 12
    assert len(doc["output"]["forecast"]) in (0, 12)


def test_a_forecast_below_zero_gets_a_note() -> None:
    out = _run(_rows([2000.0 - 55.0 * i for i in range(36)]))
    assert out["status"] == "forecast" and out["winner"] == "trend_line"
    values = [p["value"] for p in out["forecast"]]
    assert values[0] > 0 > values[1] > values[2]
    assert ml_studio.part_month_notes(out) == [
        f"The forecast is below zero for Feb 2025 ({values[1]:,.2f}) and Mar 2025 "
        f"({values[2]:,.2f}). Check whether this measure can be negative before you use it."
    ]


def test_table_months_check_reads_cells_only() -> None:
    span = {"first_month": "2022-01", "last_month": "2025-01"}
    inside = [{"month": "2024-12-01", "sales": 1.0}, {"month": "2025-01", "sales": 2.0}]
    assert forecast_ask.months_in_table(inside, "month", span)
    later = [*inside, {"month": "2025-02-01", "sales": 3.0}]
    assert not forecast_ask.months_in_table(later, "month", span)
    assert not forecast_ask.months_in_table(inside, "month", {})
