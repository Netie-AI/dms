"""scripts/forecast_block_rate.py counts blocks as the chat page draws them. No network."""

from __future__ import annotations

import importlib.util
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
