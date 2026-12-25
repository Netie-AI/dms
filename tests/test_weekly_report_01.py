"""BUYER-YES-01: the saved weekly questions become files, and a refusal is said."""

from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path
from typing import Any

SPEC = importlib.util.spec_from_file_location(
    "weekly_report", Path(__file__).parents[1] / "scripts" / "ops" / "weekly_report.py"
)
assert SPEC and SPEC.loader
weekly = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(weekly)


def test_an_answer_is_filed_and_a_refusal_is_not_filled_in(tmp_path: Path) -> None:
    def post(path: str, body: dict[str, Any]) -> bytes:
        if path == "/v1/chat/export.xlsx":
            return b"xlsx-bytes"
        answered = body["question"] == "Total billed?"
        envelope = {
            "answer": "MYR 10.00" if answered else "I cannot work that out.",
            "abstained": not answered,
            "rows": [{"total": 10}] if answered else [],
        }
        return json.dumps(envelope).encode()

    report = weekly.run(["Total billed?", "Profit?"], tmp_path, "sp", post, date(2026, 12, 28))
    text = report.read_text(encoding="utf-8")

    assert "MYR 10.00" in text and "Rows: 01.xlsx" in text
    assert "NOT ANSWERED. I cannot work that out." in text
    assert (report.parent / "01.xlsx").read_bytes() == b"xlsx-bytes"
    assert not (report.parent / "02.xlsx").exists()
