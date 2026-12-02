"""Shop jobs on rows: clean, label, classify, source, forecast."""

from pathlib import Path

from dms_executor.envelope import assert_envelope_valid
from dms_executor.pipeline_shop import (
    classify_rows,
    clean_rows,
    forecast_series,
    maybe_shop_envelope,
    shop_lane,
    source_rows,
)


def test_label_lines_stick_to_ids() -> None:
    env = maybe_shop_envelope(
        "label the rows\n1 retail\n2 wholesale",
        rows=[{"id": "1"}, {"id": "2"}, {"id": "3"}],
        table_selected=True,
    )
    assert env is not None
    assert_envelope_valid(env)
    assert "label=retail" in env["text"]
    assert "id=3, label=" in env["text"]
    assert shop_lane("what is total revenue") == "insight"
    assert shop_lane("predict next month sales") == "insight"
    assert maybe_shop_envelope("what is total revenue") is None


def test_clean_drops_blanks_and_duplicates() -> None:
    kept, bad = clean_rows(
        [
            {"id": "1", "amount": " 10 "},
            {"id": "1", "amount": "10"},
            {"id": "", "amount": "  "},
        ]
    )
    assert kept == [{"id": "1", "amount": 10}]
    assert len(bad) == 2


def test_classify_learns_fruit_and_refuses_a_tie() -> None:
    rows = [
        {"id": "1", "text": "red apple fruit", "label": "fruit"},
        {"id": "2", "text": "green apple fruit", "label": "fruit"},
        {"id": "3", "text": "steel hammer tool", "label": "tool"},
        {"id": "4", "text": "ripe apple", "label": ""},
        {"id": "5", "text": "zzz", "label": ""},
    ]
    predicted, unsure, why = classify_rows(rows)
    assert why == ""
    assert predicted is not None
    got = {r["id"]: r["label"] for r in predicted}
    assert got["4"] == "fruit"
    assert any(r["id"] == "5" for r in unsure)


def test_source_matches_sku_and_leaves_the_rest() -> None:
    matched, unsure, why = source_rows(
        [{"sku": "BETA"}, {"sku": "NONE"}],
        [{"sku": "BETA", "source_id": "mill-1"}],
    )
    assert why == ""
    assert matched is not None
    assert matched[0]["source_id"] == "mill-1"
    assert unsure[0]["sku"] == "NONE"


def test_forecast_next_point_is_not_the_history() -> None:
    fitted, why = forecast_series(
        [{"amount": 1}, {"amount": 2}, {"amount": 3}, {"amount": 4}],
        "forecast the amount",
    )
    assert why == ""
    assert fitted is not None
    assert fitted["forecast"] == 5.0
    assert fitted["history"] == [1.0, 2.0, 3.0, 4.0]
    assert forecast_series([{"amount": 1}, {"amount": 2}], "forecast the amount")[0] is None


def test_envelopes_hold_the_job_and_stay_valid() -> None:
    rows = [
        {"id": "1", "text": "red apple fruit", "label": "fruit"},
        {"id": "4", "text": "ripe apple", "label": ""},
    ]
    env = maybe_shop_envelope(
        "classify these",
        rows=rows,
        table_selected=True,
    )
    assert env is not None
    assert_envelope_valid(env)
    assert env["badge"] == "ABSTAIN"
    assert env["values"] == []
    assert "fruit" in env["text"]

    cast = maybe_shop_envelope(
        "forecast the amount",
        rows=[{"amount": 1}, {"amount": 2}, {"amount": 3}, {"amount": 4}],
        table_selected=True,
    )
    assert cast is not None
    assert_envelope_valid(cast)
    assert "5" in cast["text"]
    assert "linear" in cast["text"]
    assert "History was not reused" in cast["text"]


def test_live_ask_calls_the_shop() -> None:
    text = Path(
        r"E:\DMS-wt\bird-sql-ask\packages\executor\dms_executor\__init__.py"
    ).read_text(encoding="utf-8")
    assert "maybe_shop_envelope" in text
