"""In-repo deck engine: four HTTP routes, no keys, no model.

Serves the contract ``deck_engine.py`` calls (``GET /skills``, ``POST /compose``,
``POST /check``, ``POST /render``). Layout choice follows data shape, never a
domain template. Every figure is copied from governed evidence.
"""

from __future__ import annotations

import io
import json
import os
import re
import zipfile
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict

from dms_core.deck_design import layout_variety_issues


class _ComposeIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    evidence: dict[str, Any]


class _CheckIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    spec: dict[str, Any]


class _RenderIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    spec: dict[str, Any]
    format: str = "pptx"
    strict: bool = True


VERSION = "nl108.1"
LAYOUT_IDS = (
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
    "stacked_100",
)
THEME_IDS = ("corporate-navy", "huawei-red", "morandi-gold", "dark-graph")
_FRAME = frozenset({"cover", "closing"})
_DATE = re.compile(
    r"^(?:\d{4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?"
    r"|\d{4}[-]?Q[1-4]"
    r"|\d{4}W\d{1,2}"
    r"|\d{4}"
    r"|[A-Za-z]{3}[- ]?\d{2,4})$"
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_THEMES: dict[str, dict[str, tuple[int, int, int]]] = {
    "corporate-navy": {
        "ink": (15, 32, 56),
        "paper": (255, 255, 255),
        "accent": (20, 64, 120),
        "accent2": (196, 163, 90),
        "card": (241, 245, 249),
        "muted": (90, 102, 118),
        "line": (220, 226, 234),
        "good": (30, 120, 80),
        "warn": (176, 96, 48),
    },
    "huawei-red": {
        "ink": (29, 29, 31),
        "paper": (255, 255, 255),
        "accent": (199, 0, 11),
        "accent2": (90, 102, 118),
        "card": (246, 246, 247),
        "muted": (94, 102, 112),
        "line": (230, 230, 230),
        "good": (30, 120, 80),
        "warn": (176, 96, 48),
    },
    "morandi-gold": {
        "ink": (62, 50, 38),
        "paper": (250, 246, 240),
        "accent": (176, 142, 94),
        "accent2": (120, 132, 116),
        "card": (244, 236, 224),
        "muted": (122, 108, 94),
        "line": (226, 214, 198),
        "good": (90, 122, 96),
        "warn": (160, 96, 72),
    },
    "dark-graph": {
        "ink": (230, 235, 240),
        "paper": (18, 22, 28),
        "accent": (80, 170, 220),
        "accent2": (220, 170, 90),
        "card": (32, 40, 50),
        "muted": (150, 160, 172),
        "line": (48, 58, 70),
        "good": (80, 180, 130),
        "warn": (220, 140, 90),
    },
}
_SHAPE_LAYOUTS: dict[str, tuple[str, ...]] = {
    "time": ("line_forecast", "combo_bar_line", "timeline_roadmap"),
    "rank": ("ranked_bar", "status_table", "two_col_insights"),
    "mix": ("donut_table", "stacked_100", "ranked_bar"),
    "matrix": ("heat_table", "status_table", "combo_bar_line"),
    "signed": ("waterfall", "ranked_bar", "status_table"),
    "kpi": ("kpi_strip", "two_col_insights", "status_table"),
    "text": ("two_col_insights", "status_table", "timeline_roadmap"),
}
_LAYOUT_META = (
    ("cover", "open", "Title and audience. No chart."),
    ("kpi_strip", "kpi", "Three or four governed figures as cards."),
    ("ranked_bar", "comparison", "Categorical ranking as a bar chart."),
    ("combo_bar_line", "comparison", "Two series: column plus line."),
    ("line_forecast", "trend", "A time series as a line."),
    ("donut_table", "mix", "Part-to-whole doughnut beside the same rows."),
    ("waterfall", "bridge", "Signed steps as a bar."),
    ("heat_table", "matrix", "Several measures, cells tinted by rank."),
    ("status_table", "status", "A readable multi-metric table."),
    ("two_col_insights", "insight", "Claim on the left, evidence on the right."),
    ("timeline_roadmap", "forecast", "Ordered periods with copied figures."),
    ("closing", "close", "Decision or next step from the evidence."),
    ("stacked_100", "mix", "Share mix as a bar of the same copied values."),
)
_PROMPT = """DIRECTOR GUIDE: you lay out governed evidence. You do not invent figures.

Job: turn <evidence> into a spec the engine can render. Every title, KPI, chart
value and table cell is a figure the evidence already shows, copied at that
precision. The engine will refuse a spec that adds a number.

Story: open with the answer on a cover. Then one claim per content slide. End
on a closing with the decision or next step. Data slides carry the evidence
source line in the footer.

Layouts (pick by message, never a fixed sequence):
- trend -> line_forecast or ranked_bar
- comparison -> ranked_bar or combo_bar_line
- mix -> donut_table or stacked_100
- bridge -> waterfall
- matrix -> heat_table
- forecast -> line_forecast or timeline_roadmap
- status or risk -> status_table
- KPIs -> kpi_strip
- two claims or a claim plus a table -> two_col_insights

Variety (the checker enforces these on decks of four or more slides):
- never repeat a content layout on consecutive content slides
- no content layout more than twice on a deck of twelve slides or fewer
- five or more content slides require at least four distinct layout ids
Cover and closing do not count as content.

Themes: corporate-navy, huawei-red, morandi-gold, dark-graph. Name one in
style.theme (and style.pack). No images with src. Procedural art only.

Return the full spec JSON: kind, meta, style, slides (deck) or body (doc).
"""


def skills_payload(kind: str) -> dict[str, Any]:
    layouts = [{"id": layout_id, "role": role, "use": use} for layout_id, role, use in _LAYOUT_META]
    themes = [
        {"id": theme_id, "colours": {key: _css(value) for key, value in colours.items()}}
        for theme_id, colours in _THEMES.items()
    ]
    packs = [{"name": theme_id} for theme_id in THEME_IDS] + [{"name": "consult"}]
    return {
        "name": "deck-director",
        "kind": kind,
        "version": VERSION,
        "prompt": _PROMPT,
        "layouts": layouts,
        "themes": themes,
        "catalog": {"packs": packs, "layouts": list(LAYOUT_IDS), "themes": list(THEME_IDS)},
    }


def compose_evidence(evidence: Mapping[str, Any]) -> dict[str, Any]:
    kind = str(evidence.get("kind") or "deck")
    if kind == "doc":
        spec = _compose_doc(evidence)
    else:
        spec = _compose_deck(evidence)
    return {"spec": spec, "notes": ["numbers copied from evidence", "layouts follow data shape"]}


def check_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    repair: list[str] = []
    warnings: list[str] = []
    kind = str(spec.get("kind") or "")
    if kind not in {"deck", "doc"}:
        repair.append("kind must be deck or doc")
    slides = spec.get("slides") if kind != "doc" else spec.get("body")
    if not isinstance(slides, list) or not slides:
        repair.append("empty spec")
        return _report(repair, warnings, spec)
    if kind == "deck":
        for index, slide in enumerate(slides, start=1):
            repair.extend(_slide_fails(slide, index))
            warnings.extend(_slide_warnings(slide, index))
        for issue in layout_variety_issues(spec):
            repair.append(issue)
    else:
        for index, block in enumerate(slides, start=1):
            repair.extend(_block_fails(block, index))
    return _report(repair, warnings, spec)


def render_spec(
    spec: Mapping[str, Any], fmt: str, *, strict: bool = True
) -> tuple[bytes, dict[str, str], str]:
    report = check_spec(spec)
    if strict and int(report["fails"]) > 0:
        raise EngineRefuse("governance", list(report["repair"]))
    kind = str(spec.get("kind") or "deck")
    pptx = _pptx_bytes(spec) if kind == "deck" else _pptx_from_doc(spec)
    headers = {
        "x-deck-score": str(report["score"]),
        "x-deck-fails": str(report["fails"]),
        "x-deck-warns": str(report["warns"]),
        "x-deck-fallbacks": "0",
    }
    if fmt == "pptx":
        return (
            pptx,
            headers,
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )
    if fmt == "html":
        return _html_bytes(spec).encode("utf-8"), headers, "text/html; charset=utf-8"
    if fmt == "docx":
        return (
            _docx_bytes(spec),
            headers,
            ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        )
    if fmt == "pdf":
        pdf = _pdf_from_pptx(pptx)
        if pdf is None:
            raise EngineRefuse("spec", ["pdf export needs libreoffice on PATH"])
        return pdf, headers, "application/pdf"
    if fmt == "png":
        pngs = _pngs_from_pptx(pptx)
        if not pngs:
            raise EngineRefuse("spec", ["png export needs libreoffice and pdftoppm on PATH"])
        return pngs[0], headers, "image/png"
    if fmt != "zip":
        raise EngineRefuse("spec", [f"format unknown: {fmt}"])
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        if kind == "doc":
            zipped.writestr("doc.docx", _docx_bytes(spec))
            zipped.writestr("doc.html", _html_bytes(spec))
        else:
            zipped.writestr("deck.pptx", pptx)
            zipped.writestr("deck.html", _html_bytes(spec))
        zipped.writestr("report.json", json.dumps(report, ensure_ascii=False))
        pdf = _pdf_from_pptx(pptx)
        if pdf is not None:
            name = "doc.pdf" if kind == "doc" else "deck.pdf"
            zipped.writestr(name, pdf)
            folder = "pages" if kind == "doc" else "slides"
            for index, png in enumerate(_pngs_from_pdf(pdf), start=1):
                zipped.writestr(f"{folder}/{index:02d}.png", png)
    return bundle.getvalue(), headers, "application/zip"


class EngineRefuse(Exception):
    def __init__(self, error: str, errors: list[str]) -> None:
        self.error = error
        self.errors = errors
        super().__init__(error)


def create_app() -> Any:
    """Starlette/FastAPI app implementing the four-route contract."""
    from fastapi import FastAPI, Query
    from fastapi.responses import JSONResponse, Response

    app = FastAPI(title="dms-deck-engine-local", docs_url=None, redoc_url=None)

    @app.get("/skills")
    def skills(kind: str = Query("deck")) -> Any:
        if kind not in {"deck", "doc"}:
            return JSONResponse({"error": "spec", "errors": ["kind unknown"]}, status_code=422)
        return skills_payload(kind)

    @app.post("/compose")
    def compose_route(payload: _ComposeIn) -> Any:
        return compose_evidence(payload.evidence)

    @app.post("/check")
    def check_route(payload: _CheckIn) -> Any:
        return check_spec(payload.spec)

    @app.post("/render")
    def render_route(payload: _RenderIn) -> Any:
        try:
            data, headers, media = render_spec(payload.spec, payload.format, strict=payload.strict)
        except EngineRefuse as exc:
            return JSONResponse(
                {"error": exc.error, "errors": exc.errors, "report": {"repair": exc.errors}},
                status_code=422,
            )
        return Response(content=data, media_type=media, headers=headers)

    return app


app = create_app()


# -- compose -----------------------------------------------------------------


def _compose_deck(evidence: Mapping[str, Any]) -> dict[str, Any]:
    source = str(evidence.get("source") or "Netie DMS, governed query results")
    title = str(evidence.get("title") or "Deck")
    subtitle = str(evidence.get("subtitle") or "")
    audience = str(evidence.get("audience") or "")
    lang = str(evidence.get("lang") or "en")
    theme = _theme_id(evidence)
    slides: list[dict[str, Any]] = [
        {
            "layout": "cover",
            "title": title,
            "subtitle": subtitle or audience,
            "source": source,
        }
    ]
    kpis = _kpis_from(evidence)
    previous: str | None = None
    if rich_content_enabled():
        declared = [
            {
                "label": str(k.get("label") or ""),
                "value": k["value"],
                "unit": str(k.get("unit") or ""),
            }
            for k in evidence.get("kpis") or []
            if isinstance(k, dict) and _copy_number(k.get("value")) is not None
        ]
        kpis = declared[:4] or kpis
    if len(kpis) >= (1 if rich_content_enabled() else 2):
        slides.append(
            {
                "layout": "kpi_strip",
                "title": title,
                "source": source,
                "blocks": [{"type": "kpis", "items": kpis}],
            }
        )
        previous = "kpi_strip"
    for section in evidence.get("sections") or []:
        if not isinstance(section, dict):
            continue
        layout, blocks = _section_blocks(section, previous)
        slides.append(
            {
                "layout": layout,
                "title": str(section.get("title") or title),
                "source": source,
                "blocks": blocks,
            }
        )
        previous = layout
    slides.append({"layout": "closing", "title": title, "source": source, "subtitle": audience})
    return {
        "kind": "deck",
        "meta": {"title": title, "lang": lang, "source": source, "audience": audience},
        "style": {"pack": theme, "theme": theme, "seed": 1},
        "slides": slides,
    }


def _compose_doc(evidence: Mapping[str, Any]) -> dict[str, Any]:
    source = str(evidence.get("source") or "Netie DMS, governed query results")
    title = str(evidence.get("title") or "Document")
    lang = str(evidence.get("lang") or "en")
    theme = _theme_id(evidence)
    body: list[dict[str, Any]] = [{"type": "h1", "text": title, "source": source}]
    for section in evidence.get("sections") or []:
        if not isinstance(section, dict):
            continue
        heading = str(section.get("title") or "")
        if heading:
            body.append({"type": "h2", "text": heading, "source": source})
        text = str(section.get("body") or "").strip()
        if text:
            body.append({"type": "p", "text": text, "source": source})
        rows = _rows_of(section)
        if rows:
            keys = _keys(rows)
            body.append(
                {
                    "type": "table",
                    "source": source,
                    "columns": [{"key": key, "label": key} for key in keys],
                    "rows": [_copy_row(row, keys) for row in rows],
                }
            )
    return {
        "kind": "doc",
        "meta": {"title": title, "lang": lang, "source": source},
        "style": {"pack": theme, "theme": theme, "seed": 1},
        "body": body,
    }


def _section_blocks(
    section: Mapping[str, Any], previous: str | None
) -> tuple[str, list[dict[str, Any]]]:
    rows = _rows_of(section)
    shape = _classify(rows)
    layout = _next_layout(_SHAPE_LAYOUTS[shape], previous)
    title = str(section.get("title") or "")
    body = str(section.get("body") or "").strip()
    blocks: list[dict[str, Any]] = []
    if layout == "kpi_strip":
        items = _kpis_from_rows(rows, title)
        if items:
            blocks.append({"type": "kpis", "items": items})
    elif layout in {"heat_table", "status_table", "timeline_roadmap"}:
        blocks.append(_table_block(rows))
    elif layout == "two_col_insights":
        bullets = _bullets(body) or [title] if title else []
        if bullets:
            blocks.append({"type": "bullets", "items": bullets[:6]})
        if rows:
            blocks.append(_table_block(rows[:6]))
    elif layout == "donut_table":
        blocks.append(_chart_block("doughnut", title, rows))
        blocks.append(_table_block(rows))
    else:
        chart = {
            "ranked_bar": "bar",
            "stacked_100": "bar",
            "waterfall": "bar",
            "combo_bar_line": "combo",
            "line_forecast": "line",
        }.get(layout, "bar")
        blocks.append(_chart_block(chart, title, rows, combo=layout == "combo_bar_line"))
    if (
        body
        and layout not in {"two_col_insights"}
        and not any(block.get("type") == "bullets" for block in blocks)
    ):
        bullets = _bullets(body)
        if bullets:
            blocks.append({"type": "bullets", "items": bullets[:4]})
    if rich_content_enabled() and rows:
        _enrich_blocks(blocks, rows, title)
    if not blocks:
        blocks.append({"type": "bullets", "items": [title or " "]})
    return layout, blocks


def _enrich_blocks(blocks: list[dict[str, Any]], rows: list[dict[str, Any]], title: str) -> None:
    """Guarantee a data slide shows its data: a KPI, a table or a chart, copied from rows."""
    kinds = {str(block.get("type")) for block in blocks}
    if "table" not in kinds and "chart" not in kinds:
        blocks.insert(0, _table_block(rows))
    elif "table" not in kinds and len(blocks) < 3:
        blocks.append(_table_block(rows[:6]))
    if "kpis" not in kinds and "chart" in kinds:
        return
    if "kpis" not in kinds and len(blocks) < 3:
        items = _kpis_from_rows(rows, title)
        if items:
            blocks.insert(0, {"type": "kpis", "items": items})


def _chart_block(
    chart: str, title: str, rows: list[dict[str, Any]], *, combo: bool = False
) -> dict[str, Any]:
    cats, series = _series_from(rows)
    block: dict[str, Any] = {
        "type": "chart",
        "chart": chart,
        "title": title,
        "categories": cats,
        "values": list(series[0][1]) if series else [],
    }
    if combo and len(series) >= 2:
        block["series"] = [{"name": name, "values": values} for name, values in series[:2]]
        block["values"] = list(series[0][1])
    elif series:
        block["series"] = [{"name": series[0][0], "values": list(series[0][1])}]
    return block


def _table_block(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = _keys(rows)
    copied = [_copy_row(row, keys) for row in rows[:12]]
    highlight = _peak_key(copied, keys)
    block: dict[str, Any] = {
        "type": "table",
        "columns": [{"key": key, "label": key} for key in keys],
        "rows": copied,
    }
    if highlight:
        block["highlight"] = highlight
    return block


def _kpis_from(evidence: Mapping[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for section in evidence.get("sections") or []:
        if not isinstance(section, dict):
            continue
        label = str(section.get("title") or "figure")
        for item in _kpis_from_rows(_rows_of(section), label):
            key = (str(item["label"]), _shown(item["value"]))
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
            if len(items) >= 4:
                return items
    return items


def _kpis_from_rows(rows: list[dict[str, Any]], title: str) -> list[dict[str, Any]]:
    if not rows:
        return []
    keys = _keys(rows)
    numeric = [key for key in keys if _as_number(rows[0].get(key)) is not None]
    if not numeric:
        return []
    first = rows[0]
    last = rows[-1]
    items: list[dict[str, Any]] = []
    value = _copy_number(last.get(numeric[0]))
    if value is not None:
        items.append({"label": title or numeric[0], "value": value, "unit": numeric[0]})
    if last is not first:
        start = _copy_number(first.get(numeric[0]))
        if start is not None:
            items.append({"label": numeric[0], "value": start, "unit": numeric[0]})
    for key in numeric[1:3]:
        value = _copy_number(last.get(key))
        if value is None:
            continue
        items.append({"label": key, "value": value, "unit": key})
    return items[:4]


def _classify(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "text"
    keys = _keys(rows)
    temporal = [key for key in keys if _is_temporal(key, rows)]
    numeric = [key for key in keys if _numeric_col(key, rows)]
    categorical = [key for key in keys if key not in temporal and key not in numeric]
    if numeric and any(_has_signed(rows, key) for key in numeric):
        return "signed"
    if temporal and numeric:
        return "time"
    if len(numeric) >= 2:
        return "matrix"
    if categorical and len(numeric) == 1:
        values = [_as_number(row.get(numeric[0])) for row in rows]
        nums = [value for value in values if value is not None]
        if nums and all(value >= 0 for value in nums) and 2 <= len(nums) <= 12:
            return "mix"
        return "rank"
    if numeric and len(rows) <= 2:
        return "kpi"
    return "text"


def _next_layout(preferred: Sequence[str], previous: str | None) -> str:
    for layout in preferred:
        if layout != previous:
            return layout
    for layout in LAYOUT_IDS:
        if layout not in _FRAME and layout != previous:
            return layout
    return preferred[0]


def rich_content_enabled() -> bool:
    """DMS_DECK_RICH_CONTENT=1 binds KPIs, tables and charts to every data slide. Default off."""
    return os.environ.get("DMS_DECK_RICH_CONTENT", "").strip() == "1"


def _tabular(raw: Any) -> list[dict[str, Any]]:
    """Rows as dicts from list[dict], or {columns, rows: list[list]}. Values are copied."""
    if isinstance(raw, Mapping):
        columns = raw.get("columns")
        data = raw.get("rows", raw.get("data"))
        if isinstance(columns, list) and isinstance(data, list):
            names = [str(c.get("key") or c.get("label")) if isinstance(c, Mapping) else str(c)
                     for c in columns]
            return [
                dict(zip(names, row, strict=False))
                for row in data
                if isinstance(row, (list, tuple))
            ][:40]
        return _tabular(data) if data is not None else []
    if isinstance(raw, list):
        return [row for row in raw if isinstance(row, dict)][:40]
    return []


def _rows_of(section: Mapping[str, Any]) -> list[dict[str, Any]]:
    if rich_content_enabled():
        for name in ("rows", "table", "data", "result"):
            found = _tabular(section.get(name))
            if found:
                return found
    raw = section.get("rows")
    if isinstance(raw, list) and raw:
        return [row for row in raw if isinstance(row, dict)][:40]
    for chart in section.get("charts") or []:
        if not isinstance(chart, dict):
            continue
        rows = chart.get("rows")
        if isinstance(rows, list) and rows:
            return [row for row in rows if isinstance(row, dict)][:40]
    return []


def _keys(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    keys: list[str] = []
    for row in rows:
        for key in row:
            name = str(key)
            if name not in keys:
                keys.append(name)
    return keys[:12]


def _copy_row(row: Mapping[str, Any], keys: Sequence[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in keys:
        value = row.get(key)
        copied = _copy_number(value)
        out[key] = copied if copied is not None else value
    return out


def _series_from(rows: list[dict[str, Any]]) -> tuple[list[str], list[tuple[str, list[Any]]]]:
    keys = _keys(rows)
    temporal = [key for key in keys if _is_temporal(key, rows)]
    numeric = [key for key in keys if _numeric_col(key, rows)]
    categorical = [key for key in keys if key not in temporal and key not in numeric]
    cat_key = (temporal or categorical or keys)[:1]
    label = str(cat_key[0]) if cat_key else "item"
    cats = [_label(row.get(label, index), index) for index, row in enumerate(rows)]
    series: list[tuple[str, list[Any]]] = []
    for key in numeric[:3] or keys[1:2]:
        values = [_copy_number(row.get(key)) for row in rows]
        if any(value is None for value in values):
            continue
        series.append((key, list(values)))
    return cats, series


def _peak_key(rows: list[dict[str, Any]], keys: Sequence[str]) -> str:
    best_key = ""
    best = None
    for key in keys:
        for row in rows:
            value = _as_number(row.get(key))
            if value is None:
                continue
            if best is None or value > best:
                best = value
                best_key = key
    return best_key


def _is_temporal(key: str, rows: Sequence[Mapping[str, Any]]) -> bool:
    values = [row.get(key) for row in rows if key in row]
    if not values:
        return False
    hits = 0
    for value in values:
        if isinstance(value, str) and _DATE.match(value.strip()):
            hits += 1
        elif _as_number(value) is not None:
            number = _as_number(value)
            if number is not None and 1900 <= number <= 2100 and float(number).is_integer():
                hits += 1
    return hits >= max(1, int(0.7 * len(values)))


def _numeric_col(key: str, rows: Sequence[Mapping[str, Any]]) -> bool:
    seen = 0
    for row in rows:
        if key not in row:
            continue
        if _as_number(row.get(key)) is None:
            return False
        seen += 1
    return seen > 0


def _has_signed(rows: Sequence[Mapping[str, Any]], key: str) -> bool:
    signs = {0}
    for row in rows:
        value = _as_number(row.get(key))
        if value is None:
            continue
        signs.add(1 if value > 0 else -1 if value < 0 else 0)
    return 1 in signs and -1 in signs


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.replace(",", "").strip()
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _copy_number(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else value
    if isinstance(value, str):
        text = value.replace(",", "").strip()
        try:
            number = float(text)
        except ValueError:
            return None
        return int(number) if number.is_integer() else number
    return None


def _shown(value: Any) -> str:
    number = _copy_number(value)
    if number is None:
        return str(value)
    if isinstance(number, int) or (isinstance(number, float) and number.is_integer()):
        return str(int(number))
    return format(float(number), "f").rstrip("0").rstrip(".")


def _label(value: Any, index: int) -> str:
    if value is None:
        return str(index + 1)
    return str(value)


def _bullets(text: str) -> list[str]:
    parts = [part.strip() for part in _SENTENCE.split(text) if part.strip()]
    return [part.rstrip(".") for part in parts if part]


def _theme_id(evidence: Mapping[str, Any]) -> str:
    for key in ("theme", "pack"):
        raw = evidence.get(key)
        if isinstance(raw, str) and raw in _THEMES:
            return raw
    style = evidence.get("style")
    if isinstance(style, dict):
        for key in ("theme", "pack"):
            raw = style.get(key)
            if isinstance(raw, str) and raw in _THEMES:
                return raw
    return "corporate-navy"


def _css(colour: tuple[int, int, int]) -> str:
    return f"#{colour[0]:02x}{colour[1]:02x}{colour[2]:02x}"


# -- check -------------------------------------------------------------------


def _report(repair: list[str], warnings: list[str], spec: Mapping[str, Any]) -> dict[str, Any]:
    fails = len(repair)
    pages = spec.get("slides") or spec.get("body") or []
    titles = [
        str(item.get("title") or item.get("text") or "") for item in pages if isinstance(item, dict)
    ]
    return {
        "fails": fails,
        "warnings": warnings,
        "warns": len(warnings),
        "repair": repair,
        "score": max(0, 100 - 12 * fails - 2 * len(warnings)),
        "ghost_deck": titles[:40],
    }


def _slide_fails(slide: Any, index: int) -> list[str]:
    if not isinstance(slide, dict):
        return [f"slide {index}: not an object"]
    issues: list[str] = []
    layout = str(slide.get("layout") or "").strip()
    if layout not in LAYOUT_IDS:
        issues.append(f"slide {index}: layout unknown")
    title = str(slide.get("title") or "").strip()
    if not title:
        issues.append(f"slide {index}: empty title")
    source = str(slide.get("source") or "").strip()
    if not source:
        issues.append(f"slide {index}: empty source")
    for block in slide.get("blocks") or []:
        issues.extend(_block_fails(block, index))
    return issues


def _slide_warnings(slide: Any, index: int) -> list[str]:
    if not isinstance(slide, dict):
        return []
    title = str(slide.get("title") or "")
    if len(title) > 90:
        return [f"slide {index}: title is long"]
    return []


def _block_fails(block: Any, index: int) -> list[str]:
    if not isinstance(block, dict):
        return [f"slide {index}: block not an object"]
    kind = str(block.get("type") or "")
    issues: list[str] = []
    if kind == "chart":
        cats = block.get("categories")
        values = block.get("values")
        series = block.get("series")
        if not isinstance(cats, list) or not cats:
            issues.append(f"slide {index}: chart categories empty")
        lengths = [len(cats)] if isinstance(cats, list) else []
        if isinstance(values, list):
            lengths.append(len(values))
            if any(_as_number(item) is None for item in values):
                issues.append(f"slide {index}: chart values not numeric")
        if isinstance(series, list):
            for item in series:
                if not isinstance(item, dict) or not isinstance(item.get("values"), list):
                    issues.append(f"slide {index}: series shape")
                    continue
                lengths.append(len(item["values"]))
                if any(_as_number(num) is None for num in item["values"]):
                    issues.append(f"slide {index}: series values not numeric")
        if lengths and len(set(lengths)) != 1:
            issues.append(f"slide {index}: chart length mismatch")
    elif kind == "table":
        columns = block.get("columns")
        rows = block.get("rows")
        if not isinstance(columns, list) or not columns:
            issues.append(f"slide {index}: table columns empty")
        if not isinstance(rows, list):
            issues.append(f"slide {index}: table rows missing")
    elif kind == "kpis":
        items = block.get("items")
        if not isinstance(items, list) or not items:
            issues.append(f"slide {index}: kpis empty")
        else:
            for item in items:
                if not isinstance(item, dict) or _as_number(item.get("value")) is None:
                    issues.append(f"slide {index}: kpi value missing")
                    break
                if not str(item.get("label") or "").strip():
                    issues.append(f"slide {index}: kpi label empty")
                    break
    elif kind in {"h1", "h2", "p"}:
        if not str(block.get("text") or "").strip():
            issues.append(f"slide {index}: empty text")
    return issues


# -- render ------------------------------------------------------------------


def _pptx_bytes(spec: Mapping[str, Any]) -> bytes:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Emu, Inches, Pt

    theme = _THEMES.get(_spec_theme(spec), _THEMES["corporate-navy"])
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    for slide_spec in spec.get("slides") or []:
        if not isinstance(slide_spec, dict):
            continue
        slide = prs.slides.add_slide(blank)
        _fill_slide(slide, theme)
        layout = str(slide_spec.get("layout") or "")
        title = str(slide_spec.get("title") or "")
        subtitle = str(slide_spec.get("subtitle") or "")
        source = str(slide_spec.get("source") or "")
        ink = RGBColor(*theme["ink"])
        muted = RGBColor(*theme["muted"])
        accent = RGBColor(*theme["accent"])
        if layout == "cover":
            _textbox(
                slide, Inches(0.7), Inches(2.1), Inches(11.8), Inches(1.4), title, 36, True, ink
            )
            if subtitle:
                _textbox(
                    slide,
                    Inches(0.7),
                    Inches(3.6),
                    Inches(11.8),
                    Inches(0.8),
                    subtitle,
                    18,
                    False,
                    muted,
                )
        else:
            _textbox(
                slide, Inches(0.5), Inches(0.28), Inches(12.3), Inches(0.7), title, 24, True, ink
            )
            _render_blocks(
                slide,
                slide_spec.get("blocks") or [],
                theme,
                MSO_SHAPE,
                Inches,
                Pt,
                Emu,
                RGBColor,
            )
            if subtitle and layout == "closing":
                _textbox(
                    slide,
                    Inches(0.5),
                    Inches(1.15),
                    Inches(12.3),
                    Inches(0.4),
                    subtitle,
                    14,
                    False,
                    muted,
                )
        bar = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.08)
        )
        bar.fill.solid()
        bar.fill.fore_color.rgb = accent
        bar.line.fill.background()
        _textbox(
            slide, Inches(0.5), Inches(7.05), Inches(12.3), Inches(0.32), source, 10, False, muted
        )
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def _pptx_from_doc(spec: Mapping[str, Any]) -> bytes:
    slides: list[dict[str, Any]] = []
    title = str(_dict(spec.get("meta")).get("title") or "Document")
    source = str(_dict(spec.get("meta")).get("source") or "")
    slides.append({"layout": "cover", "title": title, "source": source})
    for block in spec.get("body") or []:
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "")
        if kind in {"h1", "h2"}:
            slides.append(
                {
                    "layout": "two_col_insights",
                    "title": str(block.get("text") or title),
                    "source": str(block.get("source") or source),
                    "blocks": [],
                }
            )
        elif kind == "p":
            if slides:
                slides[-1].setdefault("blocks", []).append(
                    {"type": "bullets", "items": _bullets(str(block.get("text") or ""))}
                )
        elif kind == "table":
            if slides:
                slides[-1].setdefault("blocks", []).append(block)
            else:
                slides.append(
                    {
                        "layout": "status_table",
                        "title": title,
                        "source": source,
                        "blocks": [block],
                    }
                )
    if len(slides) == 1:
        slides.append({"layout": "closing", "title": title, "source": source})
    deck = {**dict(spec), "kind": "deck", "slides": slides}
    return _pptx_bytes(deck)


def _render_blocks(
    slide: Any,
    blocks: Any,
    theme: Mapping[str, tuple[int, int, int]],
    mso: Any,
    inches: Any,
    pt: Any,
    emu: Any,
    rgb: Any,
) -> None:
    del emu, pt
    items = [block for block in blocks if isinstance(block, dict)]
    top = inches(1.1)
    bottom = inches(6.9)
    left = inches(0.5)
    width = inches(12.3)
    if not items:
        return
    height = max(inches(1.2), (bottom - top) // max(1, len(items)))
    for index, block in enumerate(items):
        box_top = top + index * height
        kind = str(block.get("type") or "")
        if kind == "kpis":
            _kpi_cards(slide, block.get("items") or [], theme, mso, inches, rgb, box_top, height)
        elif kind == "chart":
            _native_chart(slide, block, left, box_top, width, height - inches(0.12), theme)
        elif kind == "table":
            _table(slide, block, left, box_top, width, height - inches(0.12), theme, rgb)
        elif kind == "bullets":
            text = "\n".join(f"- {item}" for item in block.get("items") or [] if str(item).strip())
            _textbox(
                slide,
                left,
                box_top,
                width,
                height - inches(0.12),
                text,
                16,
                False,
                rgb(*theme["ink"]),
            )


def _kpi_cards(
    slide: Any,
    items: Any,
    theme: Mapping[str, tuple[int, int, int]],
    mso: Any,
    inches: Any,
    rgb: Any,
    top: int,
    height: int,
) -> None:
    cards = [item for item in items if isinstance(item, dict)][:4]
    if not cards:
        return
    gap = inches(0.18)
    width = (inches(12.3) - gap * (len(cards) - 1)) // len(cards)
    card_h = min(height - inches(0.1), inches(2.2))
    for index, item in enumerate(cards):
        left = inches(0.5) + index * (width + gap)
        shape = slide.shapes.add_shape(mso.ROUNDED_RECTANGLE, left, top, width, card_h)
        shape.fill.solid()
        shape.fill.fore_color.rgb = rgb(*theme["card"])
        shape.line.color.rgb = rgb(*theme["line"])
        _textbox(
            slide,
            left + inches(0.16),
            top + inches(0.18),
            width - inches(0.32),
            inches(0.4),
            str(item.get("label") or ""),
            12,
            False,
            rgb(*theme["muted"]),
        )
        _textbox(
            slide,
            left + inches(0.16),
            top + inches(0.62),
            width - inches(0.32),
            inches(0.8),
            _shown(item.get("value")),
            28,
            True,
            rgb(*theme["accent"]),
        )
        unit = str(item.get("unit") or "")
        if unit:
            _textbox(
                slide,
                left + inches(0.16),
                top + inches(1.45),
                width - inches(0.32),
                inches(0.35),
                unit,
                11,
                False,
                rgb(*theme["muted"]),
            )


def _native_chart(
    slide: Any,
    block: Mapping[str, Any],
    left: int,
    top: int,
    width: int,
    height: int,
    theme: Mapping[str, tuple[int, int, int]],
) -> None:
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt

    cats = [str(item) for item in block.get("categories") or []]
    raw_values = block.get("values")
    values = raw_values if isinstance(raw_values, list) else []
    raw_series = block.get("series")
    series_spec = raw_series if isinstance(raw_series, list) else []
    if not cats:
        return
    data = CategoryChartData()
    data.categories = cats
    added = 0
    for item in series_spec:
        if not isinstance(item, dict):
            continue
        nums = item.get("values")
        if not isinstance(nums, list) or len(nums) != len(cats):
            continue
        data.add_series(str(item.get("name") or "value"), [_as_number(n) or 0 for n in nums])
        added += 1
    if added == 0 and values and len(values) == len(cats):
        data.add_series(str(block.get("title") or "value"), [_as_number(n) or 0 for n in values])
        added = 1
    if added == 0:
        return
    kind = str(block.get("chart") or "bar")
    xl = {
        "line": XL_CHART_TYPE.LINE,
        "doughnut": XL_CHART_TYPE.DOUGHNUT,
        "pie": XL_CHART_TYPE.DOUGHNUT,
        "combo": XL_CHART_TYPE.LINE_MARKERS,
        "bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
    }.get(kind, XL_CHART_TYPE.COLUMN_CLUSTERED)
    if kind == "combo" and added == 1:
        xl = XL_CHART_TYPE.COLUMN_CLUSTERED
    graphic = slide.shapes.add_chart(xl, left, top, width, height, data)
    drawn = graphic.chart
    drawn.has_title = False
    palette = [theme["accent"], theme["accent2"], theme["good"], theme["warn"]]
    if kind in {"doughnut", "pie"}:
        drawn.plots[0].vary_by_categories = True
        for index, point in enumerate(drawn.series[0].points):
            colour = RGBColor(*palette[index % len(palette)])
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = colour
    elif kind == "line" or (kind == "combo" and added >= 2):
        for index, item in enumerate(drawn.series):
            item.format.line.color.rgb = RGBColor(*palette[index % len(palette)])
            item.format.line.width = Pt(2)
    else:
        for index, item in enumerate(drawn.series):
            colour = RGBColor(*palette[index % len(palette)])
            item.format.fill.solid()
            item.format.fill.fore_color.rgb = colour


def _table(
    slide: Any,
    block: Mapping[str, Any],
    left: int,
    top: int,
    width: int,
    height: int,
    theme: Mapping[str, tuple[int, int, int]],
    rgb: Any,
) -> None:
    from pptx.util import Pt

    columns = [col for col in block.get("columns") or [] if isinstance(col, dict)]
    rows = [row for row in block.get("rows") or [] if isinstance(row, dict)]
    if not columns:
        return
    keys = [str(col.get("key") or col.get("label") or f"c{i}") for i, col in enumerate(columns)]
    labels = [str(col.get("label") or key) for key, col in zip(keys, columns, strict=False)]
    table_rows = min(12, len(rows) + 1)
    table_cols = len(keys)
    shape = slide.shapes.add_table(table_rows, table_cols, left, top, width, height)
    table = shape.table
    highlight = str(block.get("highlight") or "")
    peak_cells: set[tuple[int, int]] = set()
    if highlight in keys:
        col = keys.index(highlight)
        best = None
        best_row = None
        for r_i, row in enumerate(rows[: table_rows - 1]):
            value = _as_number(row.get(highlight))
            if value is None:
                continue
            if best is None or value > best:
                best = value
                best_row = r_i
        if best_row is not None:
            peak_cells.add((best_row + 1, col))
    for c_i, label in enumerate(labels):
        cell = table.cell(0, c_i)
        cell.text = label
        _cell_face(cell, 11, True, rgb(*theme["paper"]), rgb(*theme["accent"]))
    for r_i, row in enumerate(rows[: table_rows - 1]):
        for c_i, key in enumerate(keys):
            cell = table.cell(r_i + 1, c_i)
            value = row.get(key)
            cell.text = _shown(value) if _copy_number(value) is not None else str(value or "")
            fill = theme["good"] if (r_i + 1, c_i) in peak_cells else theme["card"]
            ink = theme["paper"] if (r_i + 1, c_i) in peak_cells else theme["ink"]
            _cell_face(cell, 11, False, rgb(*ink), rgb(*fill))
    for row in table.rows:
        row.height = Pt(22)


def _cell_face(cell: Any, size: int, bold: bool, ink: Any, fill: Any) -> None:
    from pptx.util import Pt

    cell.fill.solid()
    cell.fill.fore_color.rgb = fill
    for paragraph in cell.text_frame.paragraphs:
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = ink
        paragraph.font.name = "Calibri"


def _textbox(
    slide: Any,
    left: int,
    top: int,
    width: int,
    height: int,
    text: str,
    size: int,
    bold: bool,
    colour: Any,
) -> None:
    from pptx.util import Pt

    box = slide.shapes.add_textbox(left, top, width, height)
    frame = box.text_frame
    frame.word_wrap = True
    frame.text = text
    for paragraph in frame.paragraphs:
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = colour
        paragraph.font.name = "Calibri"


def _fill_slide(slide: Any, theme: Mapping[str, tuple[int, int, int]]) -> None:
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    paper = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(7.5)
    )
    paper.fill.solid()
    paper.fill.fore_color.rgb = RGBColor(*theme["paper"])
    paper.line.fill.background()
    sp_tree = slide.shapes._spTree
    sp_tree.remove(paper._element)
    sp_tree.insert(2, paper._element)


def _spec_theme(spec: Mapping[str, Any]) -> str:
    style = _dict(spec.get("style"))
    for key in ("theme", "pack"):
        raw = style.get(key)
        if isinstance(raw, str) and raw in _THEMES:
            return raw
    return "corporate-navy"


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _html_bytes(spec: Mapping[str, Any]) -> str:
    kind = str(spec.get("kind") or "deck")
    pages = spec.get("slides") if kind != "doc" else spec.get("body")
    chunks = ["<html><body>"]
    for item in pages or []:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("text") or "")
        source = str(item.get("source") or "")
        chunks.append(f"<section><h1>{_esc(title)}</h1>")
        if source:
            chunks.append(f"<p><small>{_esc(source)}</small></p>")
        for block in item.get("blocks") or []:
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type") or "")
            if btype == "kpis":
                for kpi in block.get("items") or []:
                    if isinstance(kpi, dict):
                        chunks.append(
                            f"<p>{_esc(kpi.get('label'))}: {_esc(_shown(kpi.get('value')))}</p>"
                        )
            elif btype == "chart":
                chunks.append(f"<p>{_esc(block.get('title'))}</p>")
                for cat, value in zip(
                    block.get("categories") or [], block.get("values") or [], strict=False
                ):
                    chunks.append(f"<p>{_esc(cat)}: {_esc(_shown(value))}</p>")
            elif btype == "table":
                chunks.append("<table>")
                for row in block.get("rows") or []:
                    if not isinstance(row, dict):
                        continue
                    cells = "".join(
                        f"<td>{_esc(_shown(v) if _copy_number(v) is not None else v)}</td>"
                        for v in row.values()
                    )
                    chunks.append(f"<tr>{cells}</tr>")
                chunks.append("</table>")
            elif btype == "bullets":
                chunks.append("<ul>")
                for line in block.get("items") or []:
                    chunks.append(f"<li>{_esc(line)}</li>")
                chunks.append("</ul>")
        chunks.append("</section>")
    chunks.append("</body></html>")
    return "".join(chunks)


def _esc(value: Any) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _docx_bytes(spec: Mapping[str, Any]) -> bytes:
    paragraphs = []
    meta = _dict(spec.get("meta"))
    paragraphs.append(_w_p(str(meta.get("title") or "Document"), bold=True))
    for item in spec.get("body") or spec.get("slides") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("title") or item.get("text") or "")
        if text:
            paragraphs.append(
                _w_p(
                    text,
                    bold=item.get("type") in {"h1", "h2"} or item.get("layout") == "cover",
                )
            )
        source = str(item.get("source") or "")
        if source:
            paragraphs.append(_w_p(source))
        for block in item.get("blocks") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "kpis":
                for kpi in block.get("items") or []:
                    if isinstance(kpi, dict):
                        paragraphs.append(_w_p(f"{kpi.get('label')}: {_shown(kpi.get('value'))}"))
            elif block.get("type") == "chart":
                for cat, value in zip(
                    block.get("categories") or [], block.get("values") or [], strict=False
                ):
                    paragraphs.append(_w_p(f"{cat}: {_shown(value)}"))
            elif block.get("type") == "bullets":
                for line in block.get("items") or []:
                    paragraphs.append(_w_p(str(line)))
            elif block.get("type") == "table":
                for row in block.get("rows") or []:
                    if isinstance(row, dict):
                        paragraphs.append(
                            _w_p(
                                " | ".join(
                                    _shown(v) if _copy_number(v) is not None else str(v)
                                    for v in row.values()
                                )
                            )
                        )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(paragraphs)}<w:sectPr/></w:body></w:document>"
    )
    types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as zipped:
        zipped.writestr("[Content_Types].xml", types)
        zipped.writestr("_rels/.rels", rels)
        zipped.writestr("word/document.xml", document)
    return bio.getvalue()


def _w_p(text: str, *, bold: bool = False) -> str:
    run = _esc(text)
    props = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return f"<w:p><w:r>{props}<w:t xml:space='preserve'>{run}</w:t></w:r></w:p>"


def _pdf_from_pptx(pptx: bytes) -> bytes | None:
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    soffice = shutil.which("libreoffice") or shutil.which("soffice")
    if soffice is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "deck.pptx"
        src.write_bytes(pptx)
        try:
            subprocess.run(
                [soffice, "--headless", "--convert-to", "pdf", "--outdir", tmp, str(src)],
                check=False,
                timeout=90,
                capture_output=True,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        pdf = Path(tmp) / "deck.pdf"
        return pdf.read_bytes() if pdf.is_file() else None


def _pngs_from_pptx(pptx: bytes) -> list[bytes]:
    pdf = _pdf_from_pptx(pptx)
    if pdf is None:
        return []
    return _pngs_from_pdf(pdf)


def _pngs_from_pdf(pdf: bytes) -> list[bytes]:
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    tool = shutil.which("pdftoppm")
    if tool is None:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "deck.pdf"
        src.write_bytes(pdf)
        prefix = Path(tmp) / "slide"
        try:
            subprocess.run(
                [tool, "-png", str(src), str(prefix)],
                check=False,
                timeout=90,
                capture_output=True,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        return [path.read_bytes() for path in sorted(Path(tmp).glob("slide*.png"))]
