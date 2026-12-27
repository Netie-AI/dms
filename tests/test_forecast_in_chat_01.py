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
    "SUM(CAST(amount AS DOUBLE)) AS sales, MAX(CAST(sold_on AS DATE)) AS last_day "
    "FROM bronze.sales GROUP BY 1 ORDER BY 1"
)
DECLARED = {
    "month_column": "month",
    "value_column": "sales",
    "last_day_column": "last_day",
    "months_ahead": 3,
}
STEPS = [
    "read_history",
    "clean",
    "split",
    "fit:same_month_last_year",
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
    """Writes the history SQL and, as the model would, declares the forecast on run_sql."""

    def __init__(self, declare: dict[str, Any] | None) -> None:
        super().__init__()
        self.declare = declare
        self.run_sql_schemas: list[dict[str, Any]] = []

    def __call__(self, messages: list[dict[str, Any]], *, tools: Any = None, **kw: Any) -> Any:
        names = {t["function"]["name"] for t in tools or []}
        if "return_answer" in names or "list_quantities" in names:
            return super().__call__(messages, tools=tools, **kw)
        for tool in tools or []:
            if tool["function"]["name"] == "run_sql":
                self.run_sql_schemas.append(json.loads(json.dumps(tool["function"])))
        args: dict[str, Any] = {"sql": HISTORY_SQL, "answers_question": True}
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
    ) -> None:
        monkeypatch.setenv("DMS_ML_STUDIO_DIR", str(tmp_path / "runs"))
        # A scripted model: the deadline here only guards a slow shared test host.
        monkeypatch.setenv("DMS_SERVING_DEADLINE_S", "300")
        self.rig = Rig(tmp_path, monkeypatch)
        monkeypatch.delenv("DMS_ONTO_ASK", raising=False)
        monkeypatch.setenv(plain_path.FLAG, "1")
        self.model = _Forecaster(declare)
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
            files=[("files", ("sales.csv", csv or _sales_csv(), "text/csv"))],
        )
        assert got.status_code == 200 and got.json()["ingested"] == 1, got.text

    def ask(self) -> dict[str, Any]:
        env = self.rig.ask(Q, self.space)
        assert_envelope_valid(env)
        return env

    def start(self, env: dict[str, Any]) -> Any:
        request = env["forecast_request"]
        return self.rig.client.post(
            "/v1/studio/ml/forecasts",
            json={
                "question": Q,
                "space_id": self.space,
                "sql": env["sql_used"],
                "month_column": request["month_column"],
                "value_column": request["value_column"],
                "last_day_column": request["last_day_column"],
                "months_ahead": request["months_ahead"],
            },
        )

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
    assert env["forecast_request"] == {**DECLARED, "sql": HISTORY_SQL}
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
    assert doc["call"] == (
        "forecast(rows, month='month', value='sales', last_day='last_day', months_ahead=3)"
    )

    # Steps, written by the server, in order, each with a real start, end and result.
    assert [step["name"] for step in doc["steps"]] == STEPS
    for step in doc["steps"]:
        assert step["status"] == "done", step
        assert step["started"] <= step["ended"]
        assert step["ms"] >= 0
        assert step["result"]
    assert doc["steps"][0]["result"]["rows_read"] == 37
    clean = doc["steps"][1]["result"]
    assert clean["full_months"] == 36
    assert clean["part_month_left_out"] == {"month": "2025-01", "last_day": "2025-01-14"}

    out = doc["output"]
    assert out["status"] == "forecast"
    assert out["winner"] != out["baseline"]
    # The half month at the end is not a month of history; the forecast starts there.
    assert out["months"]["last"] == "2024-12"
    assert [p["month"] for p in out["forecast"]] == ["2025-01", "2025-02", "2025-03"]
    assert doc["notes"] == ["2025-01 is left out as a part month: its data ends on 2025-01-14."]
    for point in out["forecast"]:
        assert point["low"] <= point["value"] <= point["high"]
    held = [r for r in doc["rows"] if r["part"] == "held_out"]
    assert [r["month"] for r in held] == ["2024-10", "2024-11", "2024-12"]
    assert all(r["forecast"] is not None for r in held)

    # Each model with its held-out miss beside the baseline.
    by_name = {m["name"]: m for m in doc["model_rows"]}
    assert by_name["same_month_last_year"]["role"] == "baseline"
    assert by_name[out["winner"]]["picked"] is True
    assert by_name[out["winner"]]["held_out_miss"] < by_name["same_month_last_year"][
        "held_out_miss"
    ]
    assert all(m["held_out_months"] == "2024-10 to 2024-12" for m in doc["model_rows"])

    # The sentence the person reads: every figure in it is a cell of the card's rows.
    sentence = doc["sentence"]
    assert sentence.startswith("Forecast of sales for 2025-01 to 2025-03: ")
    cells = _cells(doc["rows"], doc["model_rows"])
    figures = _numbers(sentence)
    assert len(figures) >= 6
    for figure in figures:
        assert _figure_in(figure, cells), (figure, sentence)

    # Running the shown script again on the stored rows gives the same figures.
    space: dict[str, Any] = {"__name__": "rerun"}
    exec(compile(doc["script"]["source"], "ml_forecast_script.py", "exec"), space)
    again = space["forecast"](
        doc["input_rows"], month="month", value="sales", last_day="last_day", months_ahead=3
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
        "so no forecast line is drawn."
    )
    assert doc["output"]["forecast"] == []
    assert [r for r in doc["rows"] if r["part"] == "forecast"] == []
    clean = [s for s in doc["steps"] if s["name"] == "clean"][0]
    assert clean["status"] == "refused"
    assert clean["result"]["reason"] == "too_short"
    # Nothing after the refused step ran.
    assert [s["name"] for s in doc["steps"]] == ["read_history", "clean"]


def test_gaps_refuse_and_name_the_missing_months(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _flags(monkeypatch)
    desk = _Desk(tmp_path, monkeypatch, csv=_sales_csv(skip={20, 21}))
    env = desk.ask()
    doc = desk.finish(desk.start(env).json()["run_id"])
    assert doc["status"] == "refused"
    assert doc["sentence"] == (
        "The history has 2 missing months (2023-09, 2023-10), so no forecast line is drawn. "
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
        json={"question": Q, "space_id": desk.space, "sql": HISTORY_SQL, **DECLARED},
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
    desk = _Desk(tmp_path, monkeypatch, declare={**DECLARED, "last_day_column": "newest"})
    env = desk.ask()
    assert "forecast_request" not in env
    assert any("forecast_request_dropped" in a for a in env.get("assumptions") or [])


# ---------------------------------------------------------------- the script on its own


def _rows(values: list[float], *, start: tuple[int, int] = (2022, 1)) -> list[dict[str, Any]]:
    out = []
    for i, value in enumerate(values):
        index = start[0] * 12 + start[1] - 1 + i
        year, month = index // 12, index % 12 + 1
        last = calendar.monthrange(year, month)[1]
        out.append(
            {
                "month": f"{year:04d}-{month:02d}-01",
                "sales": value,
                "last_day": f"{year:04d}-{month:02d}-{last:02d}",
            }
        )
    return out


def _run(rows: list[dict[str, Any]], months_ahead: int = 3) -> dict[str, Any]:
    return ml_forecast_script.forecast(
        rows, month="month", value="sales", last_day="last_day", months_ahead=months_ahead
    )


def test_nothing_beats_the_baseline_so_no_line_is_drawn() -> None:
    # The same twelve months every year: last year's month is exact, nothing misses less.
    season = [100.0, 140.0, 90.0, 300.0, 120.0, 80.0, 60.0, 210.0, 170.0, 95.0, 130.0, 250.0]
    out = _run(_rows(season * 3))
    assert out["status"] == "no_better_than_baseline"
    assert out["winner"] is None
    assert out["forecast"] == []
    sentence = ml_studio.forecast_sentence(out, "sales")
    assert sentence == (
        "No model beat the simple baseline on the held-out months 2024-10 to 2024-12 "
        "(same month last year missed 0.00 on average), so no forecast line is drawn."
    )
    rows, models = ml_studio.forecast_rows(out)
    assert [r for r in rows if r["part"] == "forecast"] == []
    assert not any(m["picked"] for m in models)


def test_trend_and_season_needs_two_years_of_training() -> None:
    out = _run(_rows([_amount(i) for i in range(20)]))
    seasonal = [m for m in out["models"] if m["name"] == "trend_and_season"][0]
    assert seasonal["status"] == "skipped"
    assert seasonal["skipped_because"] == "needs 24 training months"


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
            "--last-day",
            "last_day",
            "--months-ahead",
            "3",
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
        last_day_column="last_day",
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
    env = {"rows": [{"month": 1, "sales": 2, "last_day": 3}], "sql_used": "select 1"}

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
