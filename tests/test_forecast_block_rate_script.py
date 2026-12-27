"""scripts/forecast_block_rate.py counts blocks as the chat page draws them. No network."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

PATH = Path(__file__).resolve().parents[1] / "scripts" / "forecast_block_rate.py"
_spec = importlib.util.spec_from_file_location("forecast_block_rate", PATH)
assert _spec and _spec.loader
rate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rate)

REQUEST = {"month_column": "month", "value_column": "sales", "months_ahead": 3, "sql": "select 1"}


def test_a_block_is_a_served_answer_with_a_request() -> None:
    assert rate.gave_block({"abstained": False, "forecast_request": REQUEST})
    assert not rate.gave_block({"abstained": True, "forecast_request": REQUEST})
    assert not rate.gave_block({"abstained": False})


def test_it_counts_each_ask_and_the_total(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[str] = []

    def fake(method: str, url: str, token: str, body: Any = None, timeout: float = 0) -> Any:
        sent.append(body["question"])
        served = len(sent) % 2 == 1
        return 200, {"abstained": not served, **({"forecast_request": REQUEST} if served else {})}

    monkeypatch.setattr(rate, "_call", fake)
    monkeypatch.delenv("DMS_TOKEN", raising=False)
    assert rate.main(["--base-url", "http://127.0.0.1:1", "--space", "sp", "--times", "2"]) == 0
    out = capsys.readouterr().out
    assert len(sent) == 10
    assert out.count("1/2 gave a block") == 5
    assert "total: 5/10 asks gave a Forecast block" in out


# ---------------------------------------------------------------- last repair 2026-12-28

TOKEN = "tok-invented-0123456789"
BASE = "http://10.9.8.7:8123"
SPACE = "sp_invented_42"
ROWS = [{"month": "2026-11", "revenue": 2210.5}, {"month": "2026-12", "revenue": 2301.25}]


class _Server:
    """Answers each ask with a served history and counts what was sent. No network."""

    def __init__(self, request: dict[str, Any]) -> None:
        self.request = request
        self.asked: list[str] = []
        self.started: list[dict[str, Any]] = []

    def __call__(
        self, method: str, url: str, token: str, body: Any = None, timeout: float = 0
    ) -> Any:
        assert token == TOKEN
        if url.endswith("/v1/chat/ask"):
            self.asked.append(body["question"])
            return 200, {
                "abstained": False,
                "text": "Monthly history, 2 rows. The forecast block is below.",
                "rows": ROWS,
                "forecast_request": self.request,
                "model_calls": 2,
                "audit_id": "aud_invented_77",
                "session_id": "ses_invented_88",
                "space_id": SPACE,
                "user": "someone@example.invalid",
            }
        if url.endswith("/v1/studio/ml/forecasts"):
            self.started.append(dict(body))
            return 202, {"run_id": "run_1"}
        return 200, {"status": "succeeded", "output": {"status": "forecast"}}


def test_the_run_is_started_with_year_column_as_the_page_sends_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    two_columns = {**REQUEST, "month_column": "mon", "year_column": "yr"}
    server = _Server(two_columns)
    monkeypatch.setattr(rate, "_call", server)
    monkeypatch.setenv("DMS_TOKEN", TOKEN)
    assert rate.main(["--base-url", BASE, "--space", SPACE, "--times", "1", "--run"]) == 0
    assert server.started and all(b["year_column"] == "yr" for b in server.started)
    assert server.started[0]["month_column"] == "mon"
    # One month column: no year_column, as the page.
    assert "year_column" not in rate.run_body({"forecast_request": REQUEST}, SPACE, "q")
    assert "outcomes: line=5" in capsys.readouterr().out


def test_each_ask_is_saved_in_one_file_without_key_address_or_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _Server(REQUEST)
    monkeypatch.setattr(rate, "_call", server)
    monkeypatch.setenv("DMS_TOKEN", TOKEN)
    more = tmp_path / "more.txt"
    more.write_text(
        "# further questions\nWhat will revenue be in January to March 2027?\n\n"
        "2027年第一季度的收入会是多少？\n",
        encoding="utf-8",
    )
    saved = tmp_path / "out" / "asks.json"
    saved.parent.mkdir()
    argv = ["--base-url", BASE, "--space", SPACE, "--times", "1", "--run"]
    assert rate.main([*argv, "--questions-file", str(more), "--save", str(saved)]) == 0

    # The further questions come after the default asks, in the order of the file.
    assert server.asked == [
        *rate.DEFAULT_ASKS,
        "What will revenue be in January to March 2027?",
        "2027年第一季度的收入会是多少？",
    ]
    out = capsys.readouterr().out
    assert "model calls: 14" in out
    doc = json.loads(saved.read_text(encoding="utf-8"))
    assert doc["model_calls"] == 14 and doc["total_asks"] == 7 and doc["blocks"] == 7
    assert [a["question"] for a in doc["asks"]] == server.asked
    for kept in doc["asks"]:
        assert set(kept) == {
            "question", "text", "rows", "abstained", "gave_block", "model_calls", "seconds", "run"
        }
        assert kept["text"] == "Monthly history, 2 rows. The forecast block is below."
        assert kept["rows"] == ROWS
        assert kept["model_calls"] == 2
        assert isinstance(kept["seconds"], float) and kept["seconds"] >= 0
        assert kept["run"] == "line"
    raw = saved.read_text(encoding="utf-8")
    for secret in (TOKEN, "10.9.8.7", "8123", SPACE, "aud_invented", "ses_invented", "example."):
        assert secret not in raw, secret


def test_an_answer_without_a_count_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake(method: str, url: str, token: str, body: Any = None, timeout: float = 0) -> Any:
        return 200, {"abstained": True, "text": "No."}

    monkeypatch.setattr(rate, "_call", fake)
    assert rate.main(["--base-url", BASE, "--space", SPACE, "--times", "1"]) == 0
    assert "model calls: 0 (5 asks did not say how many)" in capsys.readouterr().out
