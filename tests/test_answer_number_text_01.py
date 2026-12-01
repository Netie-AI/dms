"""ANSWER-NUMBER-TEXT-01: a served answer reads 166061, not 166061.0.

The generated-SQL answer printed raw floats: 166061.0 and 700638.4700000001.
The UI then split the figure link at the decimal point. The text now trims the
noise. The rows keep the raw values, and every figure still passes the E4 cite
check, so the envelope is served, not abstained.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import dms_executor.generative_ask as ga
from dms_executor.envelope import assert_envelope_valid, cell_text
from dms_executor.ontology import NO_SILENT_PAD, Coverage

ROWS = [
    {
        "location_name": "North Hub",
        "sales_volume_kg": 166061.0,
        "total_cost_myr": 700638.4700000001,
        "share": 0.4111111111111111,
        "orders": 12,
    }
]


def _serve(rows: list[dict[str, object]]) -> dict[str, object]:
    return ga._l2_envelope(
        sql="SELECT location_name, SUM(quantity_kg) AS sales_volume_kg FROM t GROUP BY 1",
        result=SimpleNamespace(ok=True, output={"rows": [dict(r) for r in rows]}),
        question="sales volume and cost by location",
        space_id=None,
        session_id=None,
        audit_id="aud-number-text",
        notes=(),
        plan_origin="generate_sql",
        coverage=Coverage(include=("rows",), exclude=(NO_SILENT_PAD,), unsure=()),
    )


def test_answer_text_reads_clean_figures() -> None:
    env = _serve(ROWS)
    assert_envelope_valid(env)
    assert env["abstained"] is False
    assert env["badge"] == "L2_VALIDATED"
    text = str(env["text"])
    assert "sales_volume_kg=166061," in text
    assert "166061.0" not in text
    assert "total_cost_myr=700638.47," in text
    assert "4700000001" not in text
    assert "share=0.4111," in text
    assert "orders=12" in text
    assert "location_name=North Hub" in text


def test_rows_keep_the_raw_values() -> None:
    env = _serve(ROWS)
    rows = env["rows"]
    assert isinstance(rows, list)
    assert rows[0]["sales_volume_kg"] == 166061.0
    assert rows[0]["total_cost_myr"] == 700638.4700000001
    assert rows[0]["share"] == 0.4111111111111111


def test_cell_text_edges() -> None:
    assert cell_text(Decimal("1250.500")) == "1250.5"
    assert cell_text(56.3) == "56.3"
    assert cell_text(1800.0) == "1800"
    assert cell_text(Decimal("300.000")) == "300"
    assert cell_text(-2.0) == "-2"
    assert cell_text(True) == "True"
    assert cell_text(None) == "None"
    assert cell_text(float("nan")) == "nan"
    assert cell_text(1e20) == "1e+20"
    assert cell_text("SKU-1.0") == "SKU-1.0"
