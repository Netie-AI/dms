"""Write the confirmed artifact to pptx, pdf, and html.

The provider chose the words, the page count, and the chart spec.
This lays that out and does not add pages the request did not ask for.
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import re
import struct
import subprocess
import textwrap
import zlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

# ponytail: a fitted page shrinks type and charts to stay on that page.
# A larger page budget is a layout change. It is not a reason to drop lines.
_LINES_PER_PAGE = 45
_WRAP = 90
_HEX = re.compile(r"#([0-9A-Fa-f]{6})")
_PAGE_ASK = re.compile(r"\b(\d{1,2})\s+pages?\b")
_SLIDE_RANGE = re.compile(r"\b(\d{1,2})\s*(?:-|to)\s*(\d{1,2})\s+slides?\b")
_SLIDE_COUNT = re.compile(r"\b(\d{1,2})\s+slides?\b")
_LAYOUT_CLAIM = re.compile(
    r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+"
    r"(charts?|slides?|pages?)\b",
    re.IGNORECASE,
)
_COUNT_WORD = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_DEFAULT_PALETTE = (
    (27, 77, 62),
    (196, 163, 90),
    (47, 79, 79),
    (176, 96, 80),
    (90, 122, 140),
    (120, 90, 140),
    (70, 110, 150),
    (150, 90, 70),
)
_MIN_BODY_PT = 9
_MIN_LEADING = 12
_USABLE = 700
_TOP_N = 8
_PAGE_BASELINE = 730.0
_PAGE_FLOOR = 42.0
_PAGE_LEFT = 40.0
_PAGE_TEXT_W = 532.0
_BLOCK_GAP = 6.0
_CHARTS_PER_SLIDE = 2
# Half-width legend sits to the right of the plot. The axis title keeps the
# band under the plot. Fractions of the chart box, edge origin, top-left.
_LEGEND_RIGHT = (0.74, 0.12, 0.24, 0.72)
_PLOT_BESIDE_LEGEND = (0.08, 0.10, 0.62, 0.68)
# A legend or data label above this point size crowds the axis title.
_MARK_PT = 9


def _glyph(pt: int) -> tuple[float, float]:
    """Ascent and descent for a font size. The cursor is the top of free space."""
    return pt * 0.80, pt * 0.20


def page_capacity(pages: int) -> tuple[int, int, int]:
    """Sections, charts, and tables that fit together on this many pages.

    The first layout pass spends a page on a title, one row of two charts,
    one table (header plus three rows), and sections of a heading plus four
    body lines. The three caps are that pass, so they fit at the same time.
    """
    count = max(1, int(pages))
    usable = (_PAGE_BASELINE - _PAGE_FLOOR - 22.0) * count
    chart_rows = 168.0 * count
    tables_h = 14.0 * 4 * count
    section_h = 18.0 + 14.0 * 4
    sections = max(1, int((usable - chart_rows - tables_h) // section_h))
    return sections, _CHARTS_PER_SLIDE * count, count


def condense_issue(pages: int) -> str:
    """One repair. The model compacts. The layout does not delete sections."""
    sections, charts, tables = page_capacity(pages)
    noun = "page" if pages == 1 else "pages"
    return (
        "layout:condense: compact to at most "
        f"{sections} sections, {charts} charts, and {tables} tables "
        f"on {pages} {noun}. Shorten the narrative so it fits at 9pt or larger. "
        "Keep only figures copied from result rows."
    )


def budget_text(pages: int) -> str:
    sections, charts, tables = page_capacity(pages)
    noun = "page" if pages == 1 else "pages"
    return (
        f"Page budget: {pages} {noun}. "
        f"At most {sections} sections, {charts} charts, and {tables} tables. "
        "Compact to that budget before you reply."
    )


_FALLBACK_FONT = Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf")
_FONT_FILES: dict[str, Path | None] = {}

Page = dict[str, Any]
Bitmap = tuple[bytes, bytes, int, int]


def one_page_requested(text: str) -> bool:
    return page_budget(text) == 1


def page_budget(text: str) -> int | None:
    """The length the request asked for. None means the text may flow."""
    folded = text.casefold().replace("-", " ")
    if "one page" in folded or "single page" in folded:
        return 1
    found = _PAGE_ASK.search(folded)
    if found is None:
        return None
    return max(1, int(found.group(1)))


def slide_span(text: str) -> tuple[int, int] | None:
    """Inclusive slide count. ``4-6 slides`` is a range. ``5 slides`` is exact."""
    folded = text.casefold()
    found = _SLIDE_RANGE.search(folded)
    if found:
        lo, hi = int(found.group(1)), int(found.group(2))
        if lo > hi:
            lo, hi = hi, lo
        return max(1, lo), max(1, hi)
    one = _SLIDE_COUNT.search(folded)
    if one is None:
        return None
    count = max(1, int(one.group(1)))
    return count, count


def render_artifact(
    folder: Path,
    artifact: Mapping[str, Any],
    *,
    kind: str,
    one_page: bool,
    brand: Mapping[str, Any] | None = None,
    page_budget: int | None = None,
    ask: str = "",
) -> list[str]:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "artifact.json").write_text(
        json.dumps(artifact, indent=2, default=str), encoding="utf-8"
    )
    names = ["artifact.json"]
    from dms_core.create_style.flag import enabled as style_enabled

    if style_enabled():
        from dms_core.create_style.adopt import styled_names

        names.extend(styled_names(folder, artifact, kind=kind, brand=brand))
        return names
    kit, pages = _prepare(
        artifact, kind=kind, one_page=one_page, page_budget=page_budget, brand=brand, ask=ask
    )
    html_name = f"{kind or 'artifact'}.html"
    (folder / html_name).write_text(
        _html(artifact, _images(artifact, kit, ask=ask), kit, ask=ask), encoding="utf-8"
    )
    names.append(html_name)
    pdf_name = f"{kind or 'artifact'}.pdf"
    (folder / pdf_name).write_bytes(_pdf(pages, kit))
    names.append(pdf_name)
    if kind == "slides":
        (folder / "slides.pptx").write_bytes(_pptx(artifact, kit, ask))
        names.append("slides.pptx")
    return names


def preview_pngs(
    artifact: Mapping[str, Any],
    *,
    kind: str,
    one_page: bool,
    brand: Mapping[str, Any] | None = None,
    page_budget: int | None = None,
    ask: str = "",
) -> list[bytes]:
    """One PNG per page, in order. Tests use this to check the page count."""
    _kit_value, pages = _prepare(
        artifact, kind=kind, one_page=one_page, page_budget=page_budget, brand=brand, ask=ask
    )
    palette = _palette(_kit_value)
    return [_page_png(page, palette[0]) for page in pages]


def _prepare(
    artifact: Mapping[str, Any],
    *,
    kind: str,
    one_page: bool,
    page_budget: int | None,
    brand: Mapping[str, Any] | None,
    ask: str = "",
) -> tuple[dict[str, str], list[Page]]:
    kit = _kit(brand, artifact)
    images = _images(artifact, kit, ask=ask)
    budget = 1 if one_page else page_budget
    if kind == "slides":
        pages = _layout_slides(artifact, images, ask)
    else:
        pages = _layout_doc(artifact, images, budget)
    count = len(pages) or 1
    for index, page in enumerate(pages, start=1):
        page["index"] = index
        page["count"] = count
    return kit, pages


def _kit(brand: Mapping[str, Any] | None, artifact: Mapping[str, Any]) -> dict[str, str]:
    style = artifact.get("style") if isinstance(artifact.get("style"), dict) else {}
    merged: dict[str, str] = {}
    for key in ("colours", "fonts", "logo", "tone"):
        value = ""
        if isinstance(style, dict):
            value = str(style.get(key) or "")
        if brand and brand.get(key):
            value = str(brand.get(key) or "")
        merged[key] = value
    return merged


def _palette(kit: Mapping[str, str]) -> list[tuple[int, int, int]]:
    """Brand seeds first, then distinct hues. Two brand colours do not repeat."""
    found = [
        (int(item[0:2], 16), int(item[2:4], 16), int(item[4:6], 16))
        for item in _HEX.findall(kit.get("colours") or "")
    ]
    seeds = found or [_DEFAULT_PALETTE[0]]
    return _categorical(seeds)


def _categorical(seeds: list[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    """Brand seeds first. Later colours stay far from navy-on-purple at small sizes."""
    out: list[tuple[int, int, int]] = []
    for colour in seeds:
        if colour not in out:
            out.append(colour)
    hue, sat, _light = _hsl(out[0])
    sat = min(0.78, max(0.55, sat))
    step = 0
    while len(out) < 8 and step < 24:
        light = 0.30 if len(out) % 2 == 0 else 0.56
        colour = _rgb((hue + 72 * (step + 1)) % 360, sat, light)
        step += 1
        if colour in out or not _readable(colour) or not _apart(colour, out):
            continue
        out.append(colour)
    for colour in _DEFAULT_PALETTE:
        if len(out) >= 8:
            break
        if colour not in out and _apart(colour, out):
            out.append(colour)
    return out[:8]


def _apart(colour: tuple[int, int, int], others: list[tuple[int, int, int]]) -> bool:
    """True when this colour is not both a near hue and a near RGB of one already chosen."""
    for other in others:
        if _hue_gap(colour, other) < 32 and _rgb_gap(colour, other) < 100:
            return False
    return True


def _rgb_gap(left: tuple[int, int, int], right: tuple[int, int, int]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right, strict=True)))


def _hue_gap(left: tuple[int, int, int], right: tuple[int, int, int]) -> float:
    gap = abs(_hsl(left)[0] - _hsl(right)[0]) % 360
    return min(gap, 360 - gap)


def _hsl(colour: tuple[int, int, int]) -> tuple[float, float, float]:
    red, green, blue = (channel / 255 for channel in colour)
    hi = max(red, green, blue)
    lo = min(red, green, blue)
    light = (hi + lo) / 2
    if hi == lo:
        return 0.0, 0.0, light
    span = hi - lo
    sat = span / (2 - hi - lo) if light > 0.5 else span / (hi + lo)
    if hi == red:
        hue = ((green - blue) / span) % 6
    elif hi == green:
        hue = (blue - red) / span + 2
    else:
        hue = (red - green) / span + 4
    return hue * 60, sat, light


def _rgb(hue: float, sat: float, light: float) -> tuple[int, int, int]:
    chroma = (1 - abs(2 * light - 1)) * sat
    hue_p = (hue % 360) / 60
    mid = chroma * (1 - abs(hue_p % 2 - 1))
    red = green = blue = 0.0
    if hue_p < 1:
        red, green = chroma, mid
    elif hue_p < 2:
        red, green = mid, chroma
    elif hue_p < 3:
        green, blue = chroma, mid
    elif hue_p < 4:
        green, blue = mid, chroma
    elif hue_p < 5:
        red, blue = mid, chroma
    else:
        red, blue = chroma, mid
    match = light - chroma / 2
    red_i = max(0, min(255, int(round((red + match) * 255))))
    green_i = max(0, min(255, int(round((green + match) * 255))))
    blue_i = max(0, min(255, int(round((blue + match) * 255))))
    return red_i, green_i, blue_i


def _readable(colour: tuple[int, int, int]) -> bool:
    def channel(value: int) -> float:
        x = value / 255
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(item) for item in colour)
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return (1.05 / (luminance + 0.05)) >= 3


def _font_name(kit: Mapping[str, str]) -> str:
    raw = (kit.get("fonts") or "").split(",")[0].strip()
    return raw or "Calibri"


def _pdf_font_name(kit: Mapping[str, str]) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", _font_name(kit))
    return clean or "Calibri"


def _hex(colour: tuple[int, int, int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*colour)


_BARE_NUMBER = re.compile(r"(?<![\w.])(-?\d+\.\d+|-?\d{4,})(?!\w)")


def _fmt(value: Any) -> str:
    if isinstance(value, str):
        bare = value.strip().replace(",", "")
        if re.fullmatch(r"-?\d+(?:\.\d+)?", bare):
            try:
                return _fmt(float(bare))
            except ValueError:
                return value
        return value
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, float):
        if value.is_integer():
            return f"{int(value):,}"
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def _present_prose(text: str) -> str:
    """Thousands separators, and no trailing .0, wherever a figure is drawn."""

    def repl(match: re.Match[str]) -> str:
        raw = match.group(1)
        try:
            number = float(raw)
        except ValueError:
            return raw
        if "." not in raw and number.is_integer() and 1900 <= int(number) <= 2100:
            return raw
        return _fmt(number)

    return _BARE_NUMBER.sub(repl, text)


def _human(name: str) -> str:
    parts = [part for part in re.split(r"[_\s]+", str(name).strip()) if part]
    if not parts:
        return str(name)
    return " ".join(part[:1].upper() + part[1:] for part in parts)


def _tick_label(value: float) -> str:
    """Plain digits. A million is 1,000,000, not 1e6."""
    number = float(value)
    if abs(number) >= 100 or number.is_integer():
        return f"{number:,.0f}"
    return f"{number:,.2f}"


def _trunc_line(note: Any) -> str:
    if not isinstance(note, dict):
        return ""
    shown = note.get("shown")
    total = note.get("total")
    if isinstance(shown, bool) or isinstance(total, bool):
        return ""
    if not isinstance(shown, int) or not isinstance(total, int):
        return ""
    return f"Showing {shown} of {total}."


def rich_content_enabled() -> bool:
    """DMS_DECK_RICH_CONTENT=1 binds KPIs and data tables to body slides. Default off."""
    return os.environ.get("DMS_DECK_RICH_CONTENT", "").strip() == "1"


def _part_rows(part: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = part.get("rows")
    return [row for row in raw if isinstance(row, dict) and row] if isinstance(raw, list) else []


def _part_kpis(part: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Declared KPIs first, else the last row's numeric columns. Copied, never computed."""
    out: list[tuple[str, str]] = []
    declared = part.get("kpis")
    if isinstance(declared, list):
        for item in declared:
            if isinstance(item, Mapping) and item.get("value") is not None:
                out.append((str(item.get("label") or ""), _fmt(item.get("value"))))
    if out:
        return out[:4]
    rows = _part_rows(part)
    if not rows:
        return []
    last = rows[-1]
    for key in _keys(rows):
        if _is_number(last.get(key)):
            out.append((_human(key), _fmt(last.get(key))))
    return out[:4]


def _has_data(part: Mapping[str, Any]) -> bool:
    return bool(_part_rows(part) or _part_kpis(part))


def _rich_blocks(
    slide: Any,
    part: Mapping[str, Any],
    left: int,
    top: int,
    width: int,
    bottom: int,
    font: str,
    colour: Any,
    *,
    has_charts: bool,
) -> int:
    """Draw KPI cards and a data table. Returns the cursor below them."""
    from pptx.util import Emu, Inches, Pt

    cursor = top
    kpis = _part_kpis(part)
    if kpis:
        gap = int(Inches(0.15))
        card_w = (width - gap * (len(kpis) - 1)) // len(kpis)
        card_h = int(Inches(0.95))
        for index, (label, value) in enumerate(kpis):
            box = slide.shapes.add_textbox(
                Emu(left + index * (card_w + gap)), Emu(cursor), Emu(card_w), Emu(card_h)
            )
            frame = box.text_frame
            frame.word_wrap = True
            frame.text = value
            _face(frame, font, 26, bold=True, colour=colour)
            note = frame.add_paragraph()
            note.text = label
            note.font.size = Pt(11)
            note.font.name = font
        cursor += card_h + int(Inches(0.1))
    rows = _part_rows(part)
    if rows:
        keys = _keys(rows)[:8]
        avail = max(int(Inches(0.6)), bottom - cursor)
        if has_charts:
            avail = int(avail * 0.4)
        row_h = int(Inches(0.3))
        shown = rows[: max(1, min(len(rows), avail // row_h - 1, 12))]
        table_h = row_h * (len(shown) + 1)
        graphic = slide.shapes.add_table(
            len(shown) + 1, len(keys), Emu(left), Emu(cursor), Emu(width), Emu(table_h)
        )
        grid = graphic.table
        for col, key in enumerate(keys):
            grid.cell(0, col).text = _human(key)
        for r, row in enumerate(shown, start=1):
            for col, key in enumerate(keys):
                grid.cell(r, col).text = _fmt(row.get(key))
        for r in range(len(shown) + 1):
            for col in range(len(keys)):
                for para in grid.cell(r, col).text_frame.paragraphs:
                    para.font.size = Pt(11)
                    para.font.name = font
        cursor += table_h + int(Inches(0.1))
    return cursor


def _parts(artifact: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [part for part in artifact.get("parts") or [] if isinstance(part, Mapping)]


def _charts(part: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [chart for chart in part.get("charts") or [] if isinstance(chart, Mapping)]


def _images(
    artifact: Mapping[str, Any], kit: Mapping[str, str], *, ask: str = ""
) -> dict[int, Bitmap]:
    found: dict[int, Bitmap] = {}
    palette = _palette(kit)
    half: set[int] = set()
    if str(artifact.get("kind") or "") == "slides":
        for item in _slide_plan(artifact, ask):
            charts = _charts(item["part"])
            if len(charts) >= 2:
                half.update(id(chart) for chart in charts)
    font = _font_name(kit)
    for part in _parts(artifact):
        for chart in _charts(part):
            drawn = _chart_bitmap(chart, palette, font, half=id(chart) in half)
            if drawn is not None:
                found[id(chart)] = drawn
    return found


def _rows(chart: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [row for row in chart.get("rows") or [] if isinstance(row, dict) and row]


def _keys(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    found: list[str] = []
    for row in rows:
        for key in row:
            if str(key) not in found:
                found.append(str(key))
    return found


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _numeric(rows: Sequence[Mapping[str, Any]], key: str) -> bool:
    seen = False
    for row in rows:
        value = row.get(key)
        if value is None or value == "":
            continue
        if not _is_number(value):
            return False
        seen = True
    return seen


def _mark(chart: Mapping[str, Any]) -> str:
    raw = str(chart.get("type") or chart.get("mark") or "bar").strip().lower()
    if raw in {"line", "multi_line"}:
        return "line"
    if raw == "pie":
        return "pie"
    return "bar"


def _show_labels(chart: Mapping[str, Any]) -> bool:
    flag = chart.get("labels")
    if isinstance(flag, bool):
        return flag
    return True


def _frame(
    chart: Mapping[str, Any],
) -> tuple[str, str, list[str], list[tuple[str, list[float]]], bool] | None:
    """(mark, x label, categories, series, data labels).

    A long table (quarter, region, amount) becomes one series per region.
    A chart spec (type, x, series, y) wins over that guess.
    """
    rows = _rows(chart)
    if not rows:
        return None
    keys = _keys(rows)
    measures = [key for key in keys if _numeric(rows, key)]
    labels = [key for key in keys if key not in measures]
    built = _from_spec(chart, rows, keys, measures, labels)
    if built is None:
        built = _from_shape(rows, measures, labels)
    if built is None:
        return None
    x_key, categories, series = built
    if not categories or not series:
        return None
    return _mark(chart), _human(x_key) or "Category", categories, series, _show_labels(chart)


def _from_spec(
    chart: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    keys: list[str],
    measures: list[str],
    labels: list[str],
) -> tuple[str, list[str], list[tuple[str, list[float]]]] | None:
    x = chart.get("x") if isinstance(chart.get("x"), str) else ""
    y = chart.get("y") if isinstance(chart.get("y"), str) else ""
    series = chart.get("series")
    if not any((x, y, isinstance(series, (str, list)))):
        return None
    if (
        isinstance(series, list)
        and series
        and all(isinstance(item, str) and item in measures for item in series)
    ):
        cat = x if x in keys else (labels[0] if labels else "")
        return cat, *_wide(rows, cat, [str(item) for item in series])
    if isinstance(series, str) and series in measures:
        cat = x if x in keys else (labels[0] if labels else "")
        return cat, *_wide(rows, cat, [series])
    pivot = ""
    if isinstance(series, str) and series in labels:
        pivot = series
    elif len(labels) >= 2:
        pivot = next((key for key in labels if key != x), labels[1])
    if pivot:
        cat = x if x in labels and x != pivot else next((key for key in labels if key != pivot), "")
        value = y if y in measures else (measures[0] if measures else "")
        if cat and value:
            categories, pairs = _pivot(rows, cat, pivot, value)
            if isinstance(series, list) and series:
                wanted = {str(item) for item in series}
                picked = [pair for pair in pairs if pair[0] in wanted]
                if picked:
                    pairs = picked
            return cat, categories, pairs
    if x in keys and measures:
        use = [y] if y in measures else measures
        return x, *_wide(rows, x, use)
    return None


def _from_shape(
    rows: Sequence[Mapping[str, Any]],
    measures: list[str],
    labels: list[str],
) -> tuple[str, list[str], list[tuple[str, list[float]]]] | None:
    if len(labels) >= 2 and len(measures) == 1:
        categories, pairs = _pivot(rows, labels[0], labels[1], measures[0])
        return labels[0], categories, pairs
    if not measures:
        return None
    cat = labels[0] if labels else ""
    return cat, *_wide(rows, cat, measures)


def _wide(
    rows: Sequence[Mapping[str, Any]], cat_key: str, measures: list[str]
) -> tuple[list[str], list[tuple[str, list[float]]]]:
    categories: list[str] = []
    for index, row in enumerate(rows, start=1):
        raw = row.get(cat_key) if cat_key else index
        categories.append(str(raw) if raw not in (None, "") else str(index))
    series: list[tuple[str, list[float]]] = []
    for key in measures:
        values = [_as_float(row.get(key)) for row in rows]
        series.append((_human(key), values))
    return categories, series


def _pivot(
    rows: Sequence[Mapping[str, Any]], x_key: str, series_key: str, y_key: str
) -> tuple[list[str], list[tuple[str, list[float]]]]:
    categories: list[str] = []
    names: list[str] = []
    grid: dict[str, dict[str, float]] = {}
    for row in rows:
        category = str(row.get(x_key) if row.get(x_key) not in (None, "") else "")
        name = str(row.get(series_key) if row.get(series_key) not in (None, "") else "")
        if category not in categories:
            categories.append(category)
        if name not in names:
            names.append(name)
        grid.setdefault(name, {})[category] = _as_float(row.get(y_key))
    series = [(name, [grid[name].get(category, 0.0) for category in categories]) for name in names]
    return categories, series


def _as_float(value: Any) -> float:
    if _is_number(value):
        return float(value)
    return 0.0


def _chart_bitmap(
    chart: Mapping[str, Any],
    palette: list[tuple[int, int, int]],
    font: str,
    *,
    half: bool = False,
) -> Bitmap | None:
    figure = _chart_figure(chart, palette, font, half=half)
    if figure is None:
        return None
    fig, _ax = figure
    import matplotlib.pyplot as plt

    canvas: Any = fig.canvas
    canvas.draw()
    width_px, height_px = canvas.get_width_height()
    rgba = bytes(canvas.buffer_rgba())
    png = io.BytesIO()
    fig.savefig(png, format="png")
    plt.close(fig)
    rgb = bytearray(width_px * height_px * 3)
    for pixel in range(width_px * height_px):
        start = pixel * 4
        rgb[pixel * 3 : pixel * 3 + 3] = rgba[start : start + 3]
    return png.getvalue(), bytes(rgb), width_px, height_px


def _chart_figure(
    chart: Mapping[str, Any],
    palette: list[tuple[int, int, int]],
    font: str,
    *,
    half: bool = False,
) -> tuple[Any, Any] | None:
    """One matplotlib figure. The legend sits outside the plot, off the axis title."""
    frame = _frame(chart)
    if frame is None:
        return None
    mark, cat_name, categories, series, show = frame
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    square = mark == "pie"
    fig, ax = plt.subplots(
        figsize=(4.2, 4.2) if square else (6.4, 3.6),
        dpi=80,
        layout="constrained",
    )
    fig.patch.set_facecolor("white")
    slots = list(range(len(categories)))
    title_colour = _hex(palette[0])
    if mark == "pie":
        _draw_pie(ax, categories, series[0][1], palette)
        ax.set_aspect("equal")
    elif mark == "line":
        _draw_lines(ax, slots, series, palette, show)
    else:
        _draw_bars(ax, slots, categories, series, palette, show)
    if mark != "pie":
        rotation = 0 if len(categories) <= 6 else 25
        ax.set_xticks(slots, categories, rotation=rotation)
        ax.tick_params(axis="both", labelsize=10)
        ax.set_xlabel(cat_name, labelpad=14 if rotation else 6)
        ax.set_ylabel(series[0][0] if len(series) == 1 else "Value")
        ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _pos: _tick_label(float(value))))
        if mark == "bar":
            ax.set_ylim(bottom=0)
        if len(series) > 1:
            _mpl_legend(ax, half=half, count=len(series))
    ax.set_title(str(chart.get("label") or "Chart"), color=title_colour, fontname=_mpl_font(font))
    return fig, ax


def _mpl_legend(ax: Any, *, half: bool, count: int) -> None:
    """Right of a half-width plot, above a full-width plot. Never over the axis title."""
    size = min(_MARK_PT, 10)
    if half:
        ax.legend(
            loc="center left",
            bbox_to_anchor=(1.02, 0.5),
            borderaxespad=0.0,
            fontsize=size,
            frameon=False,
        )
        return
    ax.legend(
        loc="lower center",
        bbox_to_anchor=(0.5, 1.02),
        ncol=min(count, 4),
        borderaxespad=0.0,
        fontsize=size,
        frameon=False,
    )


def _mpl_font(name: str) -> str:
    path = _font_path(name)
    if path is None:
        return "DejaVu Sans"
    from matplotlib import font_manager

    font_manager.fontManager.addfont(str(path))
    return font_manager.FontProperties(fname=str(path)).get_name()


def _draw_bars(
    ax: Any,
    slots: list[int],
    categories: list[str],
    series: list[tuple[str, list[float]]],
    palette: list[tuple[int, int, int]],
    show: bool,
) -> None:
    del categories
    count = len(series)
    width = 0.8 / max(count, 1)
    for index, (name, values) in enumerate(series):
        offset = (index - (count - 1) / 2) * width
        colour = _hex(palette[index % len(palette)])
        container = ax.bar(
            [slot + offset for slot in slots], values, width=width, label=name, color=colour
        )
        if show:
            ax.bar_label(
                container,
                labels=[_tick_label(value) for value in values],
                fontsize=min(_MARK_PT, 10),
            )


def _draw_lines(
    ax: Any,
    slots: list[int],
    series: list[tuple[str, list[float]]],
    palette: list[tuple[int, int, int]],
    show: bool,
) -> None:
    for index, (name, values) in enumerate(series):
        colour = _hex(palette[index % len(palette)])
        ax.plot(slots, values, label=name, color=colour, marker="o")
        if show:
            for slot, value in zip(slots, values, strict=True):
                ax.annotate(
                    _tick_label(value),
                    (slot, value),
                    textcoords="offset points",
                    xytext=(0, 4),
                    ha="center",
                    fontsize=min(_MARK_PT, 10),
                )


def _draw_pie(
    ax: Any,
    categories: list[str],
    values: list[float],
    palette: list[tuple[int, int, int]],
) -> None:
    colours = [_hex(palette[index % len(palette)]) for index in range(len(values))]
    ax.pie(values, labels=categories, colors=colours)


def content_overflow(
    artifact: Mapping[str, Any],
    *,
    kind: str,
    one_page: bool,
    page_budget: int | None = None,
) -> bool:
    """True when a doc still needs more pages than the request named."""
    if kind != "doc":
        return False
    budget = 1 if one_page else page_budget
    if not budget:
        return False
    pages = _layout_doc(artifact, _images(artifact, _kit(None, artifact)), budget)
    return len(pages) > budget


def _planned_count(parts: Sequence[Mapping[str, Any]], per: int) -> int:
    total = 0
    for part in parts:
        charts = _charts(part)
        total += max(1, math.ceil(len(charts) / per)) if charts else 1
    return total


def _charts_per_slide(parts: Sequence[Mapping[str, Any]], span: tuple[int, int] | None) -> int:
    """Group size whose slide count sits in the request. No range keeps two."""
    if span is None:
        return _CHARTS_PER_SLIDE
    lo, hi = span
    most = max((len(_charts(part)) for part in parts), default=1)
    most = max(most, 1)
    in_range = [per for per in range(1, most + 1) if lo <= _planned_count(parts, per) <= hi]
    if in_range:
        return max(in_range)
    if _planned_count(parts, most) > hi:
        return most
    for per in range(most, 0, -1):
        if _planned_count(parts, per) >= lo:
            return per
    return 1


def _claim_count(sentence: str) -> int | None:
    found = _LAYOUT_CLAIM.search(sentence)
    if found is None:
        return None
    raw = found.group(1).casefold()
    if raw.isdigit():
        return int(raw)
    return _COUNT_WORD.get(raw)


def _body_for_slide(body: str, shown: int, total: int) -> str:
    """Drop a sentence that describes a layout this slide does not have."""
    if shown == total or not body.strip():
        return body
    kept: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+", body.strip()):
        claimed = _claim_count(sentence)
        folded = sentence.casefold()
        if claimed is not None and claimed != shown:
            continue
        if "on one page" in folded or "on one slide" in folded:
            continue
        kept.append(sentence)
    return " ".join(kept)


def _next_title(title: str, index: int) -> str:
    base = title.strip() or "Continued"
    return f"{base} ({index + 1})"


def _slide_plan(artifact: Mapping[str, Any], ask: str = "") -> list[dict[str, Any]]:
    """One entry per page. pdf, html, and pptx all use this list.

    A named slide range picks how many charts share a page so the deck lands
    in that range. A continuation does not reuse the title. A text-only first
    page is a cover. A text-only last page is a close.
    """
    parts = _parts(artifact) or [{"title": artifact.get("title") or "Empty", "body": ""}]
    per = _charts_per_slide(parts, slide_span(ask))
    slides: list[dict[str, Any]] = []
    for part in parts:
        charts = _charts(part)
        groups = [charts[index : index + per] for index in range(0, len(charts), per)] or [[]]
        split = len(groups) > 1
        for index, group in enumerate(groups):
            shown = dict(part)
            shown["charts"] = list(group)
            if split:
                shown["body"] = _body_for_slide(
                    str(part.get("body") or ""), len(group), len(charts)
                )
            if index:
                shown["title"] = _next_title(str(part.get("title") or ""), index)
                shown["rows"] = []
                shown.pop("truncated", None)
                if split:
                    shown["body"] = _body_for_slide(shown["body"], len(group), len(charts))
            slides.append({"part": shown, "role": ""})
    rich = rich_content_enabled()
    if slides and not _charts(slides[0]["part"]) and not (rich and _has_data(slides[0]["part"])):
        slides[0]["role"] = "cover"
    if (
        len(slides) > 1
        and not _charts(slides[-1]["part"])
        and not (rich and _has_data(slides[-1]["part"]))
    ):
        slides[-1]["role"] = "close"
    return slides


def _layout_slides(
    artifact: Mapping[str, Any], images: Mapping[int, Bitmap], ask: str = ""
) -> list[Page]:
    """The shared slide plan. Each entry is one page."""
    pages: list[Page] = []
    for item in _slide_plan(artifact, ask):
        part = item["part"]
        role = str(item["role"] or "")
        if role in {"cover", "close"}:
            pages.extend(
                _flow_parts(
                    None,
                    [part],
                    {},
                    16,
                    20,
                    40.0,
                    columns=1,
                    origin=500.0 if role == "cover" else 440.0,
                    title_pt=28 if role == "cover" else 22,
                    title_step=36 if role == "cover" else 28,
                    rule_after_title=True,
                )
            )
            continue
        packed: list[Page] = []
        for chart_h in (180.0, 110.0, 64.0):
            packed = _flow_parts(None, [part], images, 11, 14, chart_h, columns=2)
            if len(packed) <= 1:
                break
        pages.extend(packed)
    return pages


def _layout_doc(
    artifact: Mapping[str, Any], images: Mapping[int, Bitmap], budget: int | None
) -> list[Page]:
    """Sections in order. A chart follows its heading. Nothing is dropped."""
    title = str(artifact.get("title") or "")
    parts = _parts(artifact)
    if not parts:
        parts = [{"title": title or "Empty", "body": ""}]
        title = ""
    if budget is None:
        return _flow_parts(title, parts, images, 11, 14, 180.0, columns=1)
    pages: list[Page] = []
    for size, lead, chart_h, columns in (
        (11, 14, 160.0, 2),
        (9, 12, 110.0, 2),
        (9, 12, 64.0, 4),
    ):
        pages = _flow_parts(title, parts, images, size, lead, chart_h, columns)
        if len(pages) <= budget:
            return pages
    return pages


def _flow_parts(
    doc_title: str | None,
    parts: list[Mapping[str, Any]],
    images: Mapping[int, Bitmap],
    size: int,
    lead: int,
    chart_h: float,
    columns: int,
    *,
    origin: float | None = None,
    title_pt: int = 14,
    title_step: int = 18,
    rule_after_title: bool = False,
) -> list[Page]:
    pages: list[Page] = []
    current = _fresh(size, lead)
    if origin is not None:
        current["y"] = origin

    def break_page() -> None:
        nonlocal current
        if current["blocks"] or current["images"]:
            pages.append(current)
        current = _fresh(size, lead)

    def room() -> float:
        return float(current["y"]) - _PAGE_FLOOR

    def add_text(text: str, pt: int, step: int, *, bold: bool, brand: bool) -> None:
        cleaned = _present_prose(text).strip()
        if not cleaned:
            return
        wrap = 90 if pt <= 12 else 64
        ascent, descent = _glyph(pt)
        advance = max(float(step), ascent + descent)
        for piece in textwrap.wrap(cleaned, width=wrap) or [cleaned]:
            if ascent + descent > room():
                break_page()
            top = float(current["y"])
            baseline = top - ascent
            current["blocks"].append(
                {
                    "kind": "text",
                    "text": piece,
                    "size": pt,
                    "bold": bold,
                    "brand": brand,
                    "x": _PAGE_LEFT,
                    "y": baseline,
                }
            )
            current["lines"].append(piece)
            # The next top sits below this glyph, not on its baseline.
            current["y"] = baseline - max(descent, advance - ascent)

    def add_rule(width: float, height: float) -> None:
        if height + _BLOCK_GAP > room():
            break_page()
        top = float(current["y"])
        current["blocks"].append(
            {
                "kind": "rule",
                "x": _PAGE_LEFT,
                "y": top - height,
                "w": width,
                "h": height,
            }
        )
        current["y"] = top - height - _BLOCK_GAP

    def add_charts(bitmaps: list[Bitmap]) -> None:
        if not bitmaps:
            return
        cols = 1 if columns == 1 or len(bitmaps) == 1 else min(columns, len(bitmaps))
        gap = 8.0
        for start_at in range(0, len(bitmaps), cols):
            group = bitmaps[start_at : start_at + cols]
            col_w = (_PAGE_TEXT_W - gap * (len(group) - 1)) / len(group)
            fitted = [_fit_aspect(item, col_w, chart_h) for item in group]
            row_h = max(height for _width, height in fitted)
            if row_h + _BLOCK_GAP > room():
                break_page()
                cap = max(32.0, room() - _BLOCK_GAP)
                fitted = [_fit_aspect(item, col_w, min(chart_h, cap)) for item in group]
                row_h = max(height for _width, height in fitted)
            top = float(current["y"])
            for index, (bitmap, (width, height)) in enumerate(zip(group, fitted, strict=True)):
                current["blocks"].append(
                    {
                        "kind": "image",
                        "box": (_PAGE_LEFT + index * (col_w + gap), top - height, width, height),
                    }
                )
                current["images"].append(bitmap)
            current["y"] = top - row_h - _BLOCK_GAP

    def add_table(part: Mapping[str, Any]) -> None:
        rows, total = _top_rows(part)
        if not rows:
            return
        keys = _keys(rows)
        if not keys:
            return
        col_w = _PAGE_TEXT_W / len(keys)
        row_h = 14.0
        header = [_human(key) for key in keys]
        ascent, descent = _glyph(9)

        def draw(cells: list[str], *, bold: bool) -> None:
            top = float(current["y"])
            baseline = top - (row_h - (ascent + descent)) / 2 - ascent
            current["blocks"].append(
                {
                    "kind": "rule",
                    "x": _PAGE_LEFT,
                    "y": top - row_h,
                    "w": _PAGE_TEXT_W,
                    "h": row_h,
                }
            )
            for index, cell in enumerate(cells):
                current["blocks"].append(
                    {
                        "kind": "text",
                        "text": cell,
                        "size": 9,
                        "bold": bold,
                        "brand": False,
                        "x": _PAGE_LEFT + 4 + index * col_w,
                        "y": baseline,
                    }
                )
                current["lines"].append(cell)
            current["y"] = top - row_h

        # Header stays with the next row. A header alone does not sit on the footer.
        if row_h * 2 > room():
            break_page()
        draw(header, bold=True)
        for row in rows:
            if row_h > room():
                break_page()
                draw(header, bold=True)
            draw([_fmt(row.get(key, "")) for key in keys], bold=False)
        if _BLOCK_GAP <= room():
            current["y"] = float(current["y"]) - _BLOCK_GAP
        if total > len(rows):
            add_text(f"Showing {len(rows)} of {total}.", 9, 12, bold=False, brand=False)

    if doc_title:
        add_text(doc_title, 18, 22, bold=True, brand=True)
    for part in parts:
        add_text(str(part.get("title") or ""), title_pt, title_step, bold=True, brand=True)
        if rule_after_title:
            add_rule(96.0, 3.0)
        add_charts(_part_images(part, images))
        for line in str(part.get("body") or "").splitlines():
            add_text(line, size, lead, bold=False, brand=False)
        add_table(part)
    if current["blocks"] or current["images"] or not pages:
        pages.append(current)
    return pages


def _fresh(size: int, lead: int) -> Page:
    return {
        "blocks": [],
        "images": [],
        "lines": [],
        "y": _PAGE_BASELINE,
        "font": size,
        "leading": lead,
    }


def _fit_aspect(bitmap: Bitmap, max_w: float, max_h: float) -> tuple[float, float]:
    """Scale uniformly. A pie stays a circle instead of stretching into the cell."""
    px_w = max(int(bitmap[2]), 1)
    px_h = max(int(bitmap[3]), 1)
    aspect = px_w / px_h
    width = max(1.0, max_w)
    height = width / aspect
    if height > max_h and max_h > 0:
        height = max_h
        width = height * aspect
    return width, height


def _top_rows(part: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int]:
    rows = [row for row in part.get("rows") or [] if isinstance(row, dict)]
    total = len(rows)
    note = part.get("truncated")
    if isinstance(note, dict) and isinstance(note.get("total"), int):
        total = max(total, int(note["total"]))
    if not rows:
        for chart in _charts(part):
            found = _rows(chart)
            if found:
                return found[:_TOP_N], len(found)
    return rows[:_TOP_N], total


def _part_images(part: Mapping[str, Any], images: Mapping[int, Bitmap]) -> list[Bitmap]:
    found: list[Bitmap] = []
    for chart in _charts(part):
        drawn = images.get(id(chart))
        if drawn is not None:
            found.append(drawn)
    return found


def _wrap(lines: list[str]) -> list[str]:
    wrapped: list[str] = []
    for line in lines:
        pieces = line.splitlines() or [""]
        for piece in pieces:
            wrapped.extend(textwrap.wrap(piece, width=_WRAP) or [""])
    return wrapped


def _boxes(page: Page) -> list[tuple[float, float, float, float]]:
    return [block["box"] for block in page.get("blocks") or [] if block.get("kind") == "image"]


def _html(
    artifact: Mapping[str, Any],
    images: Mapping[int, Bitmap],
    kit: Mapping[str, str],
    ask: str = "",
) -> str:
    if str(artifact.get("kind") or "") == "slides":
        return _slides_html(artifact, images, kit, ask)
    palette = _palette(kit)
    accent = _hex(palette[0])
    ink = _hex(palette[min(2, len(palette) - 1)])
    font = _esc(_font_name(kit))
    logo = _esc(kit.get("logo") or "")
    blocks = [f"<h1>{_esc(_present_prose(str(artifact.get('title') or '')))}</h1>"]
    if logo:
        blocks.append(f'<p class="logo">{logo}</p>')
    for part in _parts(artifact):
        chunks = [
            "<section>",
            f"<h2>{_esc(_present_prose(str(part.get('title') or '')))}</h2>",
            f"<p>{_esc(_present_prose(str(part.get('body') or '')))}</p>",
        ]
        note = _trunc_line(part.get("truncated"))
        if note:
            chunks.append(f"<p>{_esc(note)}</p>")
        part_rows = [row for row in part.get("rows") or [] if isinstance(row, dict)]
        shown: list[list[dict[str, Any]]] = []
        if part_rows:
            shown.append(part_rows)
            chunks.append(_table(part_rows))
        for chart in _charts(part):
            chart_rows = _rows(chart)
            duplicate = any(_rows_overlap(chart_rows, prior) for prior in shown)
            include = bool(chart_rows) and not duplicate and not shown
            if include:
                shown.append(chart_rows)
            chunks.append(_chart_html(chart, images.get(id(chart)), table=include))
        chunks.append("</section>")
        blocks.append("\n".join(chunks))
    css = (
        f"body{{font-family:{font},Calibri,sans-serif;color:{ink};background:#fff;margin:2rem}}"
        f"h1,h2,figcaption{{color:{accent}}}"
        f".logo{{color:{accent};font-weight:700}}"
        "table{border-collapse:collapse;margin:1rem 0}"
        f"th{{background:{accent};color:#fff;text-align:left;font-weight:600}}"
        "td,th{border:1px solid #e4e0d8;padding:0.4rem 0.6rem}"
        "td.num{text-align:right;font-variant-numeric:tabular-nums}"
        "img{max-width:100%;height:auto}"
        "figure{margin:1rem 0}"
    )
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        f"<title>{_esc(str(artifact.get('title') or ''))}</title>"
        f"<style>{css}</style></head><body>\n" + "\n".join(blocks) + "\n</body></html>\n"
    )


def _slides_html(
    artifact: Mapping[str, Any],
    images: Mapping[int, Bitmap],
    kit: Mapping[str, str],
    ask: str = "",
) -> str:
    """One section per shared slide plan entry, including cover and close."""
    palette = _palette(kit)
    accent = _hex(palette[0])
    ink = _hex(palette[min(2, len(palette) - 1)])
    font = _esc(_font_name(kit))
    blocks = [f"<h1>{_esc(_present_prose(str(artifact.get('title') or '')))}</h1>"]
    for item in _slide_plan(artifact, ask):
        part = item["part"]
        role = str(item["role"] or "slide")
        chunks = [f'<section class="page {role}">', _part_body(part, images)]
        chunks.append("</section>")
        blocks.append("\n".join(chunks))
    css = (
        f"body{{font-family:{font},Calibri,sans-serif;color:{ink};background:#fff;margin:2rem}}"
        f"h1,h2,figcaption{{color:{accent}}}"
        "section.page{break-after:page;min-height:640px}"
        "section.cover,section.close{display:flex;flex-direction:column;justify-content:center}"
        "section.cover h2{font-size:2.4rem}"
        "section.close h2{font-size:2rem}"
        "table{border-collapse:collapse;margin:1rem 0}"
        f"th{{background:{accent};color:#fff;text-align:left;font-weight:600}}"
        "td,th{border:1px solid #e4e0d8;padding:0.4rem 0.6rem}"
        "td.num{text-align:right;font-variant-numeric:tabular-nums}"
        "img{max-width:100%;height:auto}"
        "figure{margin:1rem 0}"
    )
    return (
        '<!DOCTYPE html><html><head><meta charset="utf-8">'
        f"<title>{_esc(str(artifact.get('title') or ''))}</title>"
        f"<style>{css}</style></head><body>\n" + "\n".join(blocks) + "\n</body></html>\n"
    )


def _part_body(part: Mapping[str, Any], images: Mapping[int, Bitmap]) -> str:
    chunks = [
        f"<h2>{_esc(_present_prose(str(part.get('title') or '')))}</h2>",
        f"<p>{_esc(_present_prose(str(part.get('body') or '')))}</p>",
    ]
    note = _trunc_line(part.get("truncated"))
    if note:
        chunks.append(f"<p>{_esc(note)}</p>")
    part_rows = [row for row in part.get("rows") or [] if isinstance(row, dict)]
    shown: list[list[dict[str, Any]]] = []
    if part_rows:
        shown.append(part_rows)
        chunks.append(_table(part_rows))
    for chart in _charts(part):
        chart_rows = _rows(chart)
        duplicate = any(_rows_overlap(chart_rows, prior) for prior in shown)
        include = bool(chart_rows) and not duplicate and not shown
        if include:
            shown.append(chart_rows)
        chunks.append(_chart_html(chart, images.get(id(chart)), table=include))
    return "\n".join(chunks)


def _chart_html(chart: Mapping[str, Any], image: Bitmap | None, *, table: bool) -> str:
    label = _esc(str(chart.get("label") or "Chart"))
    note = _trunc_line(chart.get("truncated"))
    note_html = f"<p>{_esc(note)}</p>" if note else ""
    img = ""
    if image is not None:
        encoded = base64.b64encode(image[0]).decode("ascii")
        img = f'<img alt="{label}" src="data:image/png;base64,{encoded}">'
    rows = _rows(chart)
    grid = _table(rows) if table and rows else ""
    return f"<figure><figcaption>{label}</figcaption>{note_html}{img}{grid}</figure>"


def _table(rows: Sequence[Mapping[str, Any]]) -> str:
    keys: list[str] = []
    for row in rows:
        for key in row:
            if str(key) not in keys:
                keys.append(str(key))
    head = "".join(f"<th>{_esc(_human(key))}</th>" for key in keys)
    numeric = {key for key in keys if any(_is_number(row.get(key)) for row in rows)}
    body = []
    for row in rows:
        cells = []
        for key in keys:
            cls = ' class="num"' if key in numeric else ""
            cells.append(f"<td{cls}>{_esc(_fmt(row.get(key, '')))}</td>")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _rows_overlap(left: Sequence[Mapping[str, Any]], right: Sequence[Mapping[str, Any]]) -> bool:
    """Same columns and the same numbers, even when row order or key order differs."""
    if not left or not right:
        return False
    if list(left) == list(right):
        return True
    left_cols = {str(key).casefold() for row in left for key in row}
    right_cols = {str(key).casefold() for row in right for key in row}
    if not (left_cols & right_cols):
        return False
    left_nums = _number_bag(left)
    right_nums = _number_bag(right)
    if not left_nums or not right_nums:
        return left_cols == right_cols
    small, large = (
        (left_nums, right_nums) if len(left_nums) <= len(right_nums) else (right_nums, left_nums)
    )
    return all(large.get(key, 0) >= count for key, count in small.items())


def _number_bag(rows: Sequence[Mapping[str, Any]]) -> dict[float, int]:
    bag: dict[float, int] = {}
    for row in rows:
        for value in row.values():
            if _is_number(value):
                key = float(value)
                bag[key] = bag.get(key, 0) + 1
    return bag


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _pdf(pages: list[Page], kit: Mapping[str, str]) -> bytes:
    """One page object per layout page. Charts are drawn on that page."""
    colour = _palette(kit)[0]
    font = _embedded_font(kit)
    cursor = 3
    plan: list[tuple[list[int], int, int]] = []
    for page in pages:
        image_ids: list[int] = []
        for _image in page["images"]:
            image_ids.append(cursor)
            cursor += 1
        content_id = cursor
        cursor += 1
        page_id = cursor
        cursor += 1
        plan.append((image_ids, content_id, page_id))
    font_file_id = font_desc_id = None
    if font is not None:
        font_file_id = cursor
        cursor += 1
        font_desc_id = cursor
        cursor += 1
    font_id = cursor
    objects: list[bytes] = [b"", b""]
    kids: list[str] = []
    logo = kit.get("logo") or ""
    for page, (image_ids, content_id, page_id) in zip(pages, plan, strict=True):
        for image in page["images"]:
            objects.append(_image_obj(image[1], image[2], image[3]))
        objects.append(_content(page, colour, logo))
        objects.append(_page_obj(content_id, image_ids, font_id))
        kids.append(f"{page_id} 0 R")
    if font is not None and font_file_id is not None and font_desc_id is not None:
        objects.append(_font_stream(font["data"]))
        objects.append(_font_desc(font, font_file_id))
    objects.append(_font_obj(font, font_desc_id))
    kids_text = " ".join(kids)
    objects[1] = f"<< /Type /Pages /Count {len(pages)} /Kids [{kids_text}] >>".encode("ascii")
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    return _pack(objects)


def _page_obj(content_id: int, image_ids: list[int], font_id: int) -> bytes:
    resources = f"/Font << /F1 {font_id} 0 R >>"
    if image_ids:
        xobjects = " ".join(f"/Im{index} {obj_id} 0 R" for index, obj_id in enumerate(image_ids))
        resources += f" /XObject << {xobjects} >>"
    return (
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        f"/Contents {content_id} 0 R /Resources << {resources} >> >>"
    ).encode("ascii")


def _content(page: Page, colour: tuple[int, int, int], logo: str) -> bytes:
    red, green, blue = (channel / 255 for channel in colour)
    tint = f"{red:.3f} {green:.3f} {blue:.3f}"
    commands = [f"{tint} rg", "0 786 612 6 re f"]
    image_at = 0
    for block in page.get("blocks") or []:
        kind = block.get("kind")
        if kind == "rule":
            commands.append("0.75 0.75 0.75 RG")
            commands.append("0.6 w")
            commands.append(
                f"{block['x']:.2f} {block['y']:.2f} {block['w']:.2f} {block['h']:.2f} re S"
            )
            continue
        if kind == "image":
            x, y, width, height = block["box"]
            commands.append(f"q {width:.2f} 0 0 {height:.2f} {x:.2f} {y:.2f} cm /Im{image_at} Do Q")
            image_at += 1
            continue
        if kind != "text":
            continue
        if block.get("brand"):
            commands.append(f"{tint} rg {tint} RG")
        else:
            commands.append("0 0 0 rg 0 0 0 RG")
        if block.get("bold"):
            commands.extend(["2 Tr", "0.6 w"])
        commands.extend(
            [
                "BT",
                f"/F1 {int(block['size'])} Tf",
                f"{float(block['x']):.2f} {float(block['y']):.2f} Td",
                f"({_pdf_text(str(block['text']))}) Tj",
                "ET",
            ]
        )
        if block.get("bold"):
            commands.append("0 Tr")
    foot = _wrap([_footer(page, logo)]) or [""]
    commands.extend(["0.35 0.35 0.35 rg", "BT", "/F1 9 Tf", "40 26 Td"])
    for index, line in enumerate(foot):
        if index:
            commands.append("0 -11 Td")
        commands.append(f"({_pdf_text(line)}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("latin-1", errors="replace")
    header = b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n"
    return header + stream + b"\nendstream"


def _footer(page: Page, logo: str) -> str:
    mark = f"{page.get('index', 1)} / {page.get('count', 1)}"
    text = f"{logo}  {mark}".strip() if logo else mark
    return text


def _image_obj(rgb: bytes, width: int, height: int) -> bytes:
    raw = zlib.compress(rgb)
    header = (
        f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
        f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode "
        f"/Length {len(raw)} >>\nstream\n"
    ).encode("ascii")
    return header + raw + b"\nendstream"


def _pdf_text(text: str) -> str:
    raw = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return raw.encode("latin-1", errors="replace").decode("latin-1")


def _pack(objects: list[bytes]) -> bytes:
    chunks = [b"%PDF-1.4\n"]
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(sum(len(chunk) for chunk in chunks))
        chunks.append(f"{index} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xref_at = sum(len(chunk) for chunk in chunks)
    xref = [f"xref\n0 {len(objects) + 1}\n", "0000000000 65535 f \n"]
    xref.extend(f"{offset:010d} 00000 n \n" for offset in offsets[1:])
    xref.append(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    )
    chunks.append("".join(xref).encode("ascii"))
    return b"".join(chunks)


def _font_stream(data: bytes) -> bytes:
    raw = zlib.compress(data)
    header = (
        f"<< /Length {len(raw)} /Length1 {len(data)} /Filter /FlateDecode >>\nstream\n"
    ).encode("ascii")
    return header + raw + b"\nendstream"


def _font_desc(font: Mapping[str, Any], file_id: int) -> bytes:
    name = font["name"]
    x_min, y_min, x_max, y_max = font["bbox"]
    return (
        f"<< /Type /FontDescriptor /FontName /{name} /Flags 32 "
        f"/FontBBox [{x_min} {y_min} {x_max} {y_max}] /ItalicAngle 0 "
        f"/Ascent {font['ascent']} /Descent {font['descent']} /CapHeight {font['ascent']} "
        f"/StemV 80 /FontFile2 {file_id} 0 R >>"
    ).encode("ascii")


def _font_obj(font: Mapping[str, Any] | None, desc_id: int | None) -> bytes:
    if font is None or desc_id is None:
        return b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    widths = " ".join(str(item) for item in font["widths"])
    return (
        f"<< /Type /Font /Subtype /TrueType /BaseFont /{font['name']} "
        f"/Encoding /WinAnsiEncoding /FirstChar 32 /LastChar 255 /Widths [{widths}] "
        f"/FontDescriptor {desc_id} 0 R >>"
    ).encode("ascii")


def _embedded_font(kit: Mapping[str, str]) -> dict[str, Any] | None:
    path = _font_path(_font_name(kit))
    if path is None:
        return None
    try:
        data = path.read_bytes()
        widths, bbox, ascent, descent = _ttf_widths(data)
    except (OSError, ValueError, KeyError, IndexError, ZeroDivisionError):
        return None
    return {
        "name": _pdf_font_name(kit),
        "data": data,
        "widths": widths,
        "bbox": bbox,
        "ascent": ascent,
        "descent": descent,
    }


def _font_path(name: str) -> Path | None:
    key = name or "Calibri"
    if key in _FONT_FILES:
        return _FONT_FILES[key]
    path = _match_font(key)
    _FONT_FILES[key] = path
    return path


def _match_font(name: str) -> Path | None:
    try:
        found = subprocess.run(
            ["fc-match", "-f", "%{file}", name],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.TimeoutExpired):
        found = None
    if found is not None and found.returncode == 0:
        candidate = Path(found.stdout.strip())
        if candidate.suffix.lower() == ".ttf" and candidate.is_file():
            return candidate
    if _FALLBACK_FONT.is_file():
        return _FALLBACK_FONT
    return None


def _ttf_tables(data: bytes) -> dict[bytes, bytes]:
    count = int.from_bytes(data[4:6], "big")
    tables: dict[bytes, bytes] = {}
    offset = 12
    for _index in range(count):
        tag = data[offset : offset + 4]
        start = int.from_bytes(data[offset + 8 : offset + 12], "big")
        length = int.from_bytes(data[offset + 12 : offset + 16], "big")
        tables[tag] = data[start : start + length]
        offset += 16
    return tables


def _ttf_widths(data: bytes) -> tuple[list[int], tuple[int, int, int, int], int, int]:
    tables = _ttf_tables(data)
    head = tables[b"head"]
    hhea = tables[b"hhea"]
    units = int.from_bytes(head[18:20], "big") or 1000

    def scaled(blob: bytes, at: int) -> int:
        raw = int.from_bytes(blob[at : at + 2], "big")
        if raw >= 32768:
            raw -= 65536
        return int(raw * 1000 / units)

    bbox = (scaled(head, 36), scaled(head, 38), scaled(head, 40), scaled(head, 42))
    ascent = scaled(hhea, 4)
    descent = scaled(hhea, 6)
    metrics = int.from_bytes(hhea[34:36], "big")
    hmtx = tables[b"hmtx"]
    advances = [int.from_bytes(hmtx[index * 4 : index * 4 + 2], "big") for index in range(metrics)]
    cmap = _cmap4(tables[b"cmap"])
    widths: list[int] = []
    for code in range(32, 256):
        glyph = cmap.get(code, 0)
        advance = advances[glyph] if glyph < len(advances) else (advances[-1] if advances else 500)
        widths.append(int(advance * 1000 / units))
    return widths, bbox, ascent, descent


def _cmap4(cmap: bytes) -> dict[int, int]:
    count = int.from_bytes(cmap[2:4], "big")
    chosen: int | None = None
    for index in range(count):
        at = 4 + index * 8
        platform = int.from_bytes(cmap[at : at + 2], "big")
        encoding = int.from_bytes(cmap[at + 2 : at + 4], "big")
        offset = int.from_bytes(cmap[at + 4 : at + 8], "big")
        if platform == 3 and encoding in {1, 10}:
            chosen = offset
            break
        if platform == 0 and chosen is None:
            chosen = offset
    if chosen is None or int.from_bytes(cmap[chosen : chosen + 2], "big") != 4:
        return {}
    sub = cmap[chosen:]
    seg_count = int.from_bytes(sub[6:8], "big") // 2
    end_at = 14
    ends = [
        int.from_bytes(sub[end_at + 2 * i : end_at + 2 * i + 2], "big") for i in range(seg_count)
    ]
    start_at = end_at + 2 * seg_count + 2
    starts = [
        int.from_bytes(sub[start_at + 2 * i : start_at + 2 * i + 2], "big")
        for i in range(seg_count)
    ]
    delta_at = start_at + 2 * seg_count
    deltas = []
    for index in range(seg_count):
        raw = int.from_bytes(sub[delta_at + 2 * index : delta_at + 2 * index + 2], "big")
        deltas.append(raw - 65536 if raw >= 32768 else raw)
    range_at = delta_at + 2 * seg_count
    ranges = [
        int.from_bytes(sub[range_at + 2 * i : range_at + 2 * i + 2], "big")
        for i in range(seg_count)
    ]
    found: dict[int, int] = {}
    for code in range(32, 256):
        for index, end in enumerate(ends):
            if code > end or code < starts[index]:
                continue
            if ranges[index] == 0:
                found[code] = (code + deltas[index]) & 0xFFFF
            else:
                pos = range_at + 2 * index + ranges[index] + 2 * (code - starts[index])
                glyph = int.from_bytes(sub[pos : pos + 2], "big")
                found[code] = (glyph + deltas[index]) & 0xFFFF if glyph else 0
            break
    return found


def _page_png(page: Page, colour: tuple[int, int, int]) -> bytes:
    width, height = 612, 792
    canvas = bytearray(b"\xff" * width * height * 3)
    for y in range(6):
        for x in range(width):
            at = (y * width + x) * 3
            canvas[at : at + 3] = bytes(colour)
    for box, image in zip(_boxes(page), page["images"], strict=True):
        _blit(canvas, width, height, image[1], image[2], image[3], box)
    return _png(bytes(canvas), width, height)


def _blit(
    canvas: bytearray,
    width: int,
    height: int,
    rgb: bytes,
    src_w: int,
    src_h: int,
    box: tuple[float, float, float, float],
) -> None:
    x, y, box_w, box_h = box
    dest_w = max(1, int(box_w))
    dest_h = max(1, int(box_h))
    left = max(0, int(x))
    top = max(0, height - int(y) - dest_h)
    for row in range(dest_h):
        dest_y = top + row
        if dest_y >= height:
            break
        src_y = min(src_h - 1, row * src_h // dest_h)
        for col in range(dest_w):
            dest_x = left + col
            if dest_x >= width:
                break
            src_x = min(src_w - 1, col * src_w // dest_w)
            src_at = (src_y * src_w + src_x) * 3
            dest_at = (dest_y * width + dest_x) * 3
            canvas[dest_at : dest_at + 3] = rgb[src_at : src_at + 3]


def _png(rgb: bytes, width: int, height: int) -> bytes:
    raw = b"".join(b"\x00" + rgb[row * width * 3 : (row + 1) * width * 3] for row in range(height))
    chunk = zlib.compress(raw)

    def block(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + block(b"IHDR", ihdr) + block(b"IDAT", chunk) + block(b"IEND", b"")


def _pptx(artifact: Mapping[str, Any], kit: Mapping[str, str], ask: str = "") -> bytes:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.oxml import parse_xml
    from pptx.util import Emu, Inches

    palette = _palette(kit)
    font = _font_name(kit)
    colour = RGBColor(*palette[0])
    logo = kit.get("logo") or ""
    deck = Presentation()
    blank = deck.slide_layouts[6]
    margin = int(Inches(0.6))
    slide_w = int(deck.slide_width or 0)
    slide_h = int(deck.slide_height or 0)
    box_w = slide_w - (margin * 2)
    foot_h = int(Inches(0.32))
    foot_top = slide_h - margin - foot_h
    chart_bottom = foot_top - int(Inches(0.12))
    plan = _slide_plan(artifact, ask)
    total = max(len(plan), 1)
    for index, item in enumerate(plan, start=1):
        slide = deck.slides.add_slide(blank)
        _fade(slide, parse_xml)
        part = item["part"]
        role = str(item["role"] or "")
        if role in {"cover", "close"}:
            _poster_slide(
                slide, part, role, margin, slide_w, slide_h, box_w, foot_top, font, colour
            )
        else:
            title = str(part.get("title") or artifact.get("title") or "")
            if logo:
                title = f"{logo}   {title}".strip()
            title_text, title_pt, title_h = _title_box(title, box_w)
            top = int(Inches(0.28))
            box = slide.shapes.add_textbox(Emu(margin), Emu(top), Emu(box_w), Emu(title_h))
            box.text_frame.word_wrap = True
            box.text_frame.text = title_text
            _face(box.text_frame, font, title_pt, bold=True, colour=colour)
            cursor = top + title_h + int(Inches(0.12))
            body = str(part.get("body") or "")
            if body:
                body_h = int(Inches(0.72))
                text = slide.shapes.add_textbox(Emu(margin), Emu(cursor), Emu(box_w), Emu(body_h))
                text.text_frame.word_wrap = True
                text.text_frame.text = body
                _face(text.text_frame, font, 14, bold=False, colour=None)
                cursor += body_h + int(Inches(0.08))
            note = _trunc_line(part.get("truncated"))
            if note:
                note_h = int(Inches(0.28))
                flag = slide.shapes.add_textbox(Emu(margin), Emu(cursor), Emu(box_w), Emu(note_h))
                flag.text_frame.text = note
                _face(flag.text_frame, font, 12, bold=False, colour=None)
                cursor += note_h
            charts = _charts(part)
            if rich_content_enabled() and _has_data(part):
                cursor = _rich_blocks(
                    slide,
                    part,
                    margin,
                    cursor,
                    box_w,
                    chart_bottom,
                    font,
                    colour,
                    has_charts=bool(charts),
                )
            if charts:
                _place_charts(slide, charts, margin, cursor, box_w, chart_bottom, palette, font)
        foot = slide.shapes.add_textbox(Emu(margin), Emu(foot_top), Emu(box_w), Emu(foot_h))
        foot.text_frame.text = f"{logo}  {index} / {total}".strip()
        _face(foot.text_frame, font, 12, bold=False, colour=colour)
    buf = io.BytesIO()
    deck.save(buf)
    return buf.getvalue()


def _poster_slide(
    slide: Any,
    part: Mapping[str, Any],
    role: str,
    margin: int,
    slide_w: int,
    slide_h: int,
    box_w: int,
    foot_top: int,
    font: str,
    colour: Any,
) -> None:
    """A cover or a close. A bar, a large title, and a rule, not a bare text slide."""
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Emu, Inches

    bar_h = int(Inches(0.16))
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(0), Emu(0), Emu(slide_w), Emu(bar_h))
    bar.fill.solid()
    bar.fill.fore_color.rgb = colour
    bar.line.fill.background()
    top = int(slide_h * (0.32 if role == "cover" else 0.40))
    top = max(top, bar_h + int(Inches(0.35)))
    title_pt = 36 if role == "cover" else 28
    title_text, title_h = _measured_title(str(part.get("title") or ""), box_w, title_pt)
    box = slide.shapes.add_textbox(Emu(margin), Emu(top), Emu(box_w), Emu(title_h))
    box.text_frame.word_wrap = True
    box.text_frame.text = title_text
    _face(box.text_frame, font, title_pt, bold=True, colour=colour)
    cursor = top + title_h + int(Inches(0.08))
    rule_h = int(Inches(0.06))
    rule = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Emu(margin), Emu(cursor), Emu(int(Inches(1.5))), Emu(rule_h)
    )
    rule.fill.solid()
    rule.fill.fore_color.rgb = colour
    rule.line.fill.background()
    cursor += rule_h + int(Inches(0.16))
    body = str(part.get("body") or "")
    if body and cursor < foot_top - int(Inches(0.4)):
        body_h = min(int(Inches(1.3)), foot_top - cursor - int(Inches(0.08)))
        text = slide.shapes.add_textbox(Emu(margin), Emu(cursor), Emu(box_w), Emu(body_h))
        text.text_frame.word_wrap = True
        text.text_frame.text = body
        _face(text.text_frame, font, 18, bold=False, colour=None)


def _measured_title(title: str, width_emu: int, pt: int) -> tuple[str, int]:
    """Wrap at this point size and return a box tall enough for every line."""
    from pptx.util import Inches

    width_in = width_emu / 914400
    chars = max(8, int(width_in * 72 / (pt * 0.52)))
    wrapped = textwrap.wrap(title, width=chars) or [""]
    line_in = pt / 72 * 1.35
    height = int(Inches(line_in * len(wrapped) + 0.06))
    return "\n".join(wrapped), height


def _title_box(title: str, width_emu: int) -> tuple[str, int, int]:
    """At most two lines. Shrink the type before the title runs into the body."""
    from pptx.util import Inches

    width_in = width_emu / 914400
    for size in (22, 18, 16, 14):
        chars = max(10, int(width_in * 72 / (size * 0.5)))
        wrapped = textwrap.wrap(title, width=chars) or [""]
        if len(wrapped) <= 2:
            height = int(Inches(0.2 + 0.36 * len(wrapped)))
            return "\n".join(wrapped), size, height
    chars = max(10, int(width_in * 72 / 7))
    wrapped = textwrap.wrap(title, width=chars) or [""]
    return "\n".join(wrapped[:2]), 14, int(Inches(0.92))


def _fade(slide: Any, parse_xml: Any) -> None:
    # ponytail: one fade on the slide. A per-shape build is a timing tree.
    xml = (
        '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'spd="med"><p:fade/></p:transition>'
    )
    slide._element.append(parse_xml(xml))


def _place_charts(
    slide: Any,
    charts: list[Mapping[str, Any]],
    left: int,
    top: int,
    width: int,
    bottom: int,
    palette: list[tuple[int, int, int]],
    font: str,
) -> None:
    from pptx.util import Emu, Inches

    count = len(charts)
    cols = 1 if count == 1 else 2 if count <= 4 else 3
    rows = math.ceil(count / cols)
    gap = int(Inches(0.12))
    height = max(int(Inches(1.0)), bottom - top)
    cell_w = max(int(Inches(1.0)), (width - gap * (cols - 1)) // cols)
    cell_h = max(int(Inches(0.8)), (height - gap * (rows - 1)) // rows)
    for index, chart in enumerate(charts):
        row, col = divmod(index, cols)
        _add_chart(
            slide,
            chart,
            left + col * (cell_w + gap),
            cell_w,
            top + row * (cell_h + gap),
            cell_h,
            palette,
            font,
            Emu,
            half=cols >= 2,
        )


def _face(frame: Any, font: str, size: int, *, bold: bool, colour: Any) -> None:
    from pptx.util import Pt

    for paragraph in frame.paragraphs:
        paragraph.font.name = font
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        if colour is not None:
            paragraph.font.color.rgb = colour


def _add_chart(
    slide: Any,
    chart: Mapping[str, Any],
    left: int,
    width: int,
    top: int,
    height: int,
    palette: list[tuple[int, int, int]],
    font: str,
    emu: Any,
    *,
    half: bool = False,
) -> None:
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt

    frame = _frame(chart)
    if frame is None:
        box = slide.shapes.add_textbox(emu(left), emu(top), emu(width), emu(height))
        box.text_frame.text = str(chart.get("label") or "")
        _face(box.text_frame, font, 12, bold=False, colour=None)
        return
    mark, cat_name, categories, series, show = frame
    data = CategoryChartData()
    data.categories = categories
    for name, values in series:
        data.add_series(name, values, number_format="#,##0")
    kind = {
        "line": XL_CHART_TYPE.LINE,
        "pie": XL_CHART_TYPE.PIE,
    }.get(mark, XL_CHART_TYPE.COLUMN_CLUSTERED)
    graphic = slide.shapes.add_chart(kind, emu(left), emu(top), emu(width), emu(height), data)
    drawn = graphic.chart
    label = str(chart.get("label") or "Chart")
    drawn.has_title = True
    drawn.chart_title.text_frame.text = label
    _face(drawn.chart_title.text_frame, font, 12, bold=True, colour=RGBColor(*palette[0]))
    if mark != "pie":
        drawn.category_axis.has_title = True
        drawn.category_axis.axis_title.text_frame.text = cat_name
        _face(drawn.category_axis.axis_title.text_frame, font, 10, bold=False, colour=None)
        drawn.value_axis.has_title = True
        drawn.value_axis.axis_title.text_frame.text = series[0][0] if len(series) == 1 else "Value"
        _face(drawn.value_axis.axis_title.text_frame, font, 10, bold=False, colour=None)
        drawn.value_axis.tick_labels.number_format = "#,##0"
        for axis in (drawn.category_axis, drawn.value_axis):
            axis.tick_labels.font.size = Pt(10)
            axis.tick_labels.font.name = font
        # A smaller offset keeps category labels off the axis title.
        drawn.category_axis.tick_labels.offset = 40
    if show:
        plot = drawn.plots[0]
        plot.has_data_labels = True
        plot.data_labels.number_format = "#,##0"
        plot.data_labels.font.size = Pt(10)
        plot.data_labels.font.name = font
    if mark != "pie" and len(series) > 1:
        _reserve_legend(drawn, half=half, font=font)
    if mark == "pie":
        drawn.plots[0].vary_by_categories = True
        for index, point in enumerate(drawn.series[0].points):
            _paint(point.format, RGBColor(*palette[index % len(palette)]))
    elif mark == "line":
        for index, item in enumerate(drawn.series):
            item.format.line.color.rgb = RGBColor(*palette[index % len(palette)])
    else:
        drawn.value_axis.minimum_scale = 0
        for index, item in enumerate(drawn.series):
            colour = RGBColor(*palette[index % len(palette)])
            _paint(item.format, colour)
            for point in item.points:
                _paint(point.format, colour)


def _reserve_legend(drawn: Any, *, half: bool, font: str) -> None:
    """Keep the legend off the axis title. Half-width charts put it on the right."""
    from pptx.enum.chart import XL_LEGEND_POSITION
    from pptx.oxml import parse_xml
    from pptx.util import Pt

    drawn.has_legend = True
    # False: the legend takes its own box instead of painting over the plot.
    drawn.legend.include_in_layout = False
    drawn.legend.font.size = Pt(10)
    drawn.legend.font.name = font
    if not half:
        drawn.legend.position = XL_LEGEND_POSITION.BOTTOM
        return
    drawn.legend.position = XL_LEGEND_POSITION.RIGHT
    _write_layout(drawn.legend._element, _LEGEND_RIGHT, parse_xml)
    _write_layout(drawn._chartSpace.chart.plotArea, _PLOT_BESIDE_LEGEND, parse_xml)


def _write_layout(element: Any, box: tuple[float, float, float, float], parse_xml: Any) -> None:
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
    for child in list(element):
        if child.tag == f"{ns}layout":
            element.remove(child)
    x, y, width, height = box
    layout = parse_xml(
        '<c:layout xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        "<c:manualLayout>"
        '<c:xMode val="edge"/><c:yMode val="edge"/>'
        f'<c:x val="{x:.3f}"/><c:y val="{y:.3f}"/>'
        f'<c:w val="{width:.3f}"/><c:h val="{height:.3f}"/>'
        "</c:manualLayout></c:layout>"
    )
    pos = element.find(f"{ns}legendPos")
    if pos is not None:
        pos.addnext(layout)
    else:
        element.insert(0, layout)


def _paint(fmt: Any, colour: Any) -> None:
    fmt.fill.solid()
    fmt.fill.fore_color.rgb = colour
