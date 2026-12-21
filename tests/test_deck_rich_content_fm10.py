"""FM-10: body slides carry real KPIs, tables and charts (DMS_DECK_RICH_CONTENT=1).

Every test opens the written .pptx with python-pptx. File size is never the assertion.
Evidence is arbitrary and invented here; no engine code knows these column names.
"""

from __future__ import annotations

import io
from typing import Any

import pytest

pptx = pytest.importorskip("pptx")  # declared in core deps; absent means the env is broken
from dms_core import deck_engine_local as eng  # noqa: E402
from dms_executor import create_files as cf  # noqa: E402
from pptx import Presentation  # noqa: E402


def _evidence() -> dict[str, Any]:
    return {
        "kind": "deck",
        "title": "Quarter review",
        "audience": "board",
        "sections": [
            {
                "title": "Output by month",
                "rows": [
                    {"month": f"2024-{m:02d}", "units": u}
                    for m, u in enumerate([120, 150, 90, 210], start=1)
                ],
            },
            # tabular shape the old engine ignored: columns + list-of-lists
            {
                "title": "Split by zone",
                "table": {
                    "columns": ["zone", "share", "cost"],
                    "rows": [["north", 40, 7.5], ["south", 35, 6.25], ["east", 25, 4.0]],
                },
            },
        ],
    }


def _read(blob: bytes) -> list[Any]:
    return list(Presentation(io.BytesIO(blob)).slides)


def _texts(slide: Any) -> list[str]:
    out: list[str] = []
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text.strip():
            out.append(shape.text_frame.text)
    return out


def _table_cells(slide: Any) -> list[str]:
    cells: list[str] = []
    for shape in slide.shapes:
        if shape.has_table:
            for row in shape.table.rows:
                cells.extend(c.text for c in row.cells)
    return cells


def _has_chart(slide: Any) -> bool:
    return any(shape.has_chart for shape in slide.shapes)


def _render(evidence: dict[str, Any]) -> list[Any]:
    spec = eng.compose_evidence(evidence)["spec"]
    blob, _, _ = eng.render_spec(spec, "pptx")
    return _read(blob)


def test_engine_flag_default_off() -> None:
    assert eng.rich_content_enabled() is False
    assert cf.rich_content_enabled() is False


def test_engine_rich_on_body_slides_have_content(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_DECK_RICH_CONTENT", "1")
    slides = _render(_evidence())
    body = slides[1:-1]
    assert len(body) >= 2
    for slide in body:
        texts = _texts(slide)
        has_kpi_value = any(any(ch.isdigit() for ch in t) for t in texts)
        assert _has_chart(slide) or _table_cells(slide) or has_kpi_value, texts
    all_tables = [c for s in body for c in _table_cells(s)]
    assert "north" in all_tables and "7.5" in " ".join(all_tables)
    assert any(_has_chart(s) for s in body)
    # KPI values are copied from the last row of the first section
    assert any("210" in t for s in body for t in _texts(s))


def test_engine_kpi_slide_text_present(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_DECK_RICH_CONTENT", "1")
    ev = _evidence()
    ev["kpis"] = [{"label": "Total widgets", "value": 570}, {"label": "Lines", "value": 4}]
    slides = _render(ev)
    joined = " ".join(t for t in _texts(slides[1]))
    assert "Total widgets" in joined and "570" in joined


def test_engine_off_ignores_alt_table_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_DECK_RICH_CONTENT", raising=False)
    spec = eng.compose_evidence(_evidence())["spec"]
    zone = [s for s in spec["slides"] if s.get("title") == "Split by zone"][0]
    # unchanged legacy behaviour: no rows found, title-only placeholder block
    assert zone["blocks"] == [{"type": "bullets", "items": ["Split by zone"]}]


def test_engine_off_matches_flag_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_DECK_RICH_CONTENT", raising=False)
    off = eng.compose_evidence(_evidence())
    monkeypatch.setenv("DMS_DECK_RICH_CONTENT", "0")
    assert eng.compose_evidence(_evidence()) == off


def _artifact() -> dict[str, Any]:
    return {
        "kind": "slides",
        "title": "Review",
        "parts": [
            {
                "title": "Throughput",
                "body": "Throughput by week.",
                "rows": [{"week": f"W{i}", "jobs": 10 * i, "late": i} for i in range(1, 6)],
            },
            {"title": "Headline", "kpis": [{"label": "Jobs", "value": 150}], "body": ""},
            {"title": "Wrap", "body": "Next steps."},
        ],
    }


def _create_slides(art: dict[str, Any]) -> list[Any]:
    return _read(cf._pptx(art, cf._kit(None, art)))


def test_create_files_off_is_title_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_DECK_RICH_CONTENT", raising=False)
    slides = _create_slides(_artifact())
    assert not any(_table_cells(s) for s in slides)


def test_create_files_rich_tables_and_kpis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_DECK_RICH_CONTENT", "1")
    slides = _create_slides(_artifact())
    first = slides[0]  # data part is no longer demoted to a cover
    cells = _table_cells(first)
    assert {"Week", "Jobs", "Late", "W3", "30"} <= set(cells)
    assert any("50" in t for t in _texts(first))  # KPI card: last row jobs
    headline = slides[1]
    assert any("150" in t for t in _texts(headline)) and any("Jobs" in t for t in _texts(headline))


def test_create_files_rich_with_chart_keeps_chart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_DECK_RICH_CONTENT", "1")
    art = _artifact()
    art["parts"][0]["charts"] = [
        {
            "label": "Jobs",
            "type": "bar",
            "rows": [{"week": f"W{i}", "jobs": 10 * i} for i in range(1, 6)],
        }
    ]
    slides = _create_slides(art)
    assert _has_chart(slides[0])
    assert _table_cells(slides[0])
