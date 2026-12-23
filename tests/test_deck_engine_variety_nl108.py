"""Layout-variety gate and in-repo deck engine (NL108)."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import httpx
import pytest
from dms_core import deck_design, deck_engine
from dms_core.deck_engine_local import LAYOUT_IDS, THEME_IDS, app

ENGINE = "http://deck-engine.test"


def _deck(slides: list[dict[str, Any]]) -> dict[str, Any]:
    return {"kind": "deck", "slides": slides}


def _slide(layout: str, title: str = "Review") -> dict[str, Any]:
    return {"layout": layout, "title": title, "source": "Netie DMS, governed query results"}


def _evidence() -> dict[str, Any]:
    """Arbitrary unseen tables. Column names are not a warehouse or domain."""
    return {
        "kind": "deck",
        "title": "Cycle review",
        "subtitle": "Governed extract",
        "audience": "operators",
        "lang": "en",
        "source": "Netie DMS, governed query results",
        "sections": [
            {
                "id": "s1",
                "title": "Volume over time",
                "body": "Volume moved from 10 to 40.",
                "rows": [
                    {"period": f"2024-{m:02d}", "volume": n}
                    for m, n in enumerate([10, 16, 22, 28, 34, 40], start=1)
                ],
            },
            {
                "id": "s2",
                "title": "Count beside volume",
                "body": "Count moved with volume.",
                "rows": [
                    {"period": f"2024-{m:02d}", "count": n, "rate": r}
                    for m, n, r in (
                        (1, 5, 2.5),
                        (2, 6, 2.5),
                        (3, 8, 3),
                        (4, 9, 3),
                        (5, 11, 3.5),
                        (6, 13, 4),
                    )
                ],
            },
            {
                "id": "s3",
                "title": "Share by group",
                "body": "Four groups.",
                "rows": [
                    {"group": "G1", "share": 40},
                    {"group": "G2", "share": 30},
                    {"group": "G3", "share": 20},
                    {"group": "G4", "share": 10},
                ],
            },
            {
                "id": "s4",
                "title": "Two measures",
                "body": "",
                "rows": [
                    {"item": "A", "metric_a": 12.5, "metric_b": 8},
                    {"item": "B", "metric_a": 9, "metric_b": 11},
                    {"item": "C", "metric_a": 7, "metric_b": 4},
                ],
            },
            {
                "id": "s5",
                "title": "What to do next",
                "body": "Keep the 40 reading. Review the 12.5 measure.",
            },
        ],
    }


def _bind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DECK_ENGINE_URL", ENGINE)
    monkeypatch.setattr(deck_engine, "_TRANSPORT", httpx.ASGITransport(app=app))
    monkeypatch.setattr(deck_engine, "_CACHE", {})


def test_one_to_three_slide_fixtures_skip_variety() -> None:
    evidence = {"kind": "deck", "title": "Orders", "sections": []}
    same = _deck([_slide("ranked_bar"), _slide("ranked_bar"), _slide("ranked_bar")])
    assert deck_design.spec_issues(same, evidence) == []
    tiny = _deck([_slide("cover", "Orders")])
    assert deck_design.spec_issues(tiny, evidence) == []


def test_consecutive_content_layout_is_refused() -> None:
    evidence = {"kind": "deck", "title": "Orders", "sections": []}
    spec = _deck(
        [
            _slide("cover", "Orders"),
            _slide("ranked_bar"),
            _slide("ranked_bar"),
            _slide("closing"),
        ]
    )
    assert "layout_consecutive_repeat" in deck_design.spec_issues(spec, evidence)


def test_content_layout_overused_on_short_deck() -> None:
    evidence = {"kind": "deck", "title": "Orders", "sections": []}
    spec = _deck(
        [
            _slide("cover", "Orders"),
            _slide("ranked_bar"),
            _slide("kpi_strip"),
            _slide("ranked_bar"),
            _slide("heat_table"),
            _slide("ranked_bar"),
            _slide("closing"),
        ]
    )
    issues = deck_design.spec_issues(spec, evidence)
    assert "layout_overused" in issues
    assert "layout_consecutive_repeat" not in issues


def test_five_content_slides_need_four_layouts() -> None:
    evidence = {"kind": "deck", "title": "Orders", "sections": []}
    spec = _deck(
        [
            _slide("cover", "Orders"),
            _slide("ranked_bar"),
            _slide("kpi_strip"),
            _slide("heat_table"),
            _slide("ranked_bar"),
            _slide("kpi_strip"),
            _slide("closing"),
        ]
    )
    issues = deck_design.spec_issues(spec, evidence)
    assert "layout_low_variety" in issues
    assert "layout_overused" not in issues


def test_varied_four_plus_slide_deck_is_clean() -> None:
    evidence = {
        "kind": "deck",
        "title": "Orders",
        "sections": [
            {
                "id": "a",
                "title": "Orders",
                "body": "",
                "rows": [{"period": "2024-01", "amount": 15}, {"period": "2024-06", "amount": 30}],
            }
        ],
    }
    spec = _deck(
        [
            _slide("cover", "Orders"),
            {
                "layout": "kpi_strip",
                "title": "Orders",
                "source": "Netie DMS, governed query results",
                "blocks": [{"type": "kpis", "items": [{"label": "June", "value": 30}]}],
            },
            {
                "layout": "line_forecast",
                "title": "Orders",
                "source": "Netie DMS, governed query results",
                "blocks": [
                    {
                        "type": "chart",
                        "chart": "line",
                        "categories": ["2024-01", "2024-06"],
                        "values": [15, 30],
                    }
                ],
            },
            _slide("closing", "Orders"),
        ]
    )
    assert deck_design.spec_issues(spec, evidence) == []


def test_design_prompt_asks_for_layout_variety() -> None:
    body = deck_design.design_body(
        {"prompt": "DIRECTOR GUIDE"},
        {"kind": "deck", "audience": "leadership"},
        {"kind": "deck", "slides": []},
    )
    prompt = body["messages"][0]["content"]
    assert "ranked_bar" in prompt
    assert "kpi_strip" in prompt
    assert "line_forecast" in prompt
    assert "Never repeat a layout on consecutive content slides" in prompt


def test_flag_stays_off_without_digit_one_and_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_CREATE_DECK_ENGINE", raising=False)
    monkeypatch.delenv("DECK_ENGINE_URL", raising=False)
    assert deck_engine.deck_engine_enabled() is False
    monkeypatch.setenv("DMS_CREATE_DECK_ENGINE", "1")
    assert deck_engine.deck_engine_enabled() is False


def test_round_trip_unseen_evidence_via_asgi(monkeypatch: pytest.MonkeyPatch) -> None:
    _bind(monkeypatch)
    evidence = _evidence()
    skills = deck_engine.fetch_skills("deck")
    ids = {item["id"] for item in skills["layouts"]}
    theme_ids = {item["id"] for item in skills["themes"]}
    assert skills["version"]
    assert "DIRECTOR GUIDE" in skills["prompt"]
    assert ids >= set(LAYOUT_IDS) - {"stacked_100"} or len(ids) >= 12
    for required in (
        "cover",
        "kpi_strip",
        "ranked_bar",
        "combo_bar_line",
        "line_forecast",
        "donut_table",
        "waterfall",
        "heat_table",
        "status_table",
        "two_col_insights",
        "timeline_roadmap",
        "closing",
    ):
        assert required in ids
    assert theme_ids >= set(THEME_IDS)
    assert len(theme_ids) >= 4

    composed = deck_engine.compose(evidence)
    spec = composed["spec"]
    assert spec["kind"] == "deck"
    layouts = [
        str(slide.get("layout"))
        for slide in spec["slides"]
        if str(slide.get("layout")) not in {"cover", "closing"}
    ]
    assert len(spec["slides"]) >= 4
    assert len(set(layouts)) >= 4
    assert all(left != right for left, right in zip(layouts, layouts[1:], strict=False))
    assert deck_design.spec_issues(spec, evidence) == []

    report = deck_engine.check(spec)
    assert report["fails"] == 0, report.get("repair")

    data, headers = deck_engine.render(spec, "zip")
    assert headers.get("x-deck-fails") == "0"
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        names = set(bundle.namelist())
        assert "deck.pptx" in names
        pptx = bundle.read("deck.pptx")
    assert zipfile.is_zipfile(io.BytesIO(pptx))
    with zipfile.ZipFile(io.BytesIO(pptx)) as deck:
        chart_names = [name for name in deck.namelist() if name.startswith("ppt/charts/chart")]
        assert chart_names, "expected native CategoryChartData parts"
        chart_xml = b"".join(deck.read(name) for name in chart_names).decode("utf-8", "ignore")
    from pptx import Presentation

    shown: list[str] = []
    for slide in Presentation(io.BytesIO(pptx)).slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                shown.append(shape.text_frame.text)
            if shape.has_table:
                shown.extend(cell.text for row in shape.table.rows for cell in row.cells)
    blob = "\n".join(shown) + "\n" + chart_xml
    for figure in ("10", "40", "12.5", "13", "3.5"):
        assert figure in blob, figure
    assert "Netie DMS, governed query results" in blob
