"""CREATE-STYLE-V2. Flag off. Layout blocks render to docx, pptx, xlsx, and HTML.

The sentences in this file are the fixture. The product does not contain them.
"""

from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from dms_core.create_style.adopt import document_from_artifact
from dms_core.create_style.errors import CreateError
from dms_core.create_style.flag import enabled
from dms_core.create_style.layout import layout_pages
from dms_core.create_style.paint import page_png, png_size
from dms_core.create_style.render import render_document, snapshot
from dms_core.create_style.spec import layout_blocks, normalize
from dms_core.create_style.theme import default_theme_path, load_theme
from dms_core.create_style.xlsx_out import plain_rows
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "create_style" / "golden.json"
EMU = 9525

CAPTION = "North warehouse, photographed this morning."
CAPTION_BELOW = "The same aisle, with the full caption under the picture."
LEFT = "Collections landed in full. No word in this column is cut short."
RIGHT = "The source is the shipments ledger for the same week."
HEADLINE = "On-time deliveries rose."
VALUE = "96.2%"
SOURCE = "shipments.ontime"
COMMENTARY = (
    "The bars are the weekly totals the model was given, "
    "and this sentence stays whole through the last word untruncated."
)
TITLE = "Week in review"
LONG_CELL = "full-row-value-not-cut"

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _wide_png() -> str:
    image = Image.new("RGB", (60, 30), (180, 40, 40))
    for x in range(15, 45):
        for y in range(0, 30):
            image.putpixel((x, y), (20, 40, 160))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _chart(title: str, values: list[int], kind: str = "bar") -> dict[str, object]:
    return {
        "title": title,
        "kind": kind,
        "categories": ["Mon", "Tue", "Wed"],
        "series": [{"name": "Orders", "values": values}],
    }


def pitch_document() -> dict[str, object]:
    image = _wide_png()
    return {
        "title": TITLE,
        "blocks": [
            {"type": "image_side", "image_b64": image, "caption": CAPTION},
            {"type": "image_below", "image_b64": image, "caption": CAPTION_BELOW},
            {"type": "two_column", "left": LEFT, "right": RIGHT},
            {
                "type": "kpi_strip",
                "items": [
                    {"headline": HEADLINE, "value": VALUE, "source": SOURCE},
                    {"headline": "Open orders fell.", "value": "14", "source": "orders.open"},
                ],
            },
            {
                "type": "chart_commentary",
                "chart": _chart("Weekly orders", [4, 9, 6], "line"),
                "commentary": COMMENTARY,
            },
            {
                "type": "table",
                "columns": ["Region", "Orders"],
                "rows": [["North", 12], ["South", 9], ["East", LONG_CELL], ["West", 7]],
            },
            {
                "type": "chart_page",
                "charts": [
                    _chart("Monday orders", [4, 5, 6]),
                    _chart("Tuesday orders", [3, 8, 2]),
                    _chart("Wednesday orders", [7, 1, 4]),
                    _chart("Thursday orders", [2, 6, 5]),
                ],
            },
        ],
    }


def _render(
    fmt: str, document: dict[str, object] | None = None, theme: object | None = None
) -> bytes:
    spec = document if document is not None else pitch_document()
    chosen = theme if theme is not None else load_theme()
    data, _media, _name = render_document(spec, chosen, fmt)  # type: ignore[arg-type]
    return data


def test_flag_accepts_only_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_CREATE_STYLE", raising=False)
    assert enabled() is False
    for raw in ("", "0", "true", "yes", "01", "2", " 1 "):
        monkeypatch.setenv("DMS_CREATE_STYLE", raw)
        assert enabled() is (raw.strip() == "1")
    monkeypatch.setenv("DMS_CREATE_STYLE", "1")
    assert enabled() is True


def test_theme_file_is_the_source() -> None:
    raw = json.loads(default_theme_path().read_text(encoding="utf-8"))
    theme = load_theme()
    assert theme.colours.accent == raw["colours"]["accent"].upper()
    assert theme.spacing.unit == raw["spacing"]["unit"]
    html = _render("html").decode("utf-8")
    assert raw["colours"]["accent"].upper() in html
    assert "text-overflow" not in html


def test_custom_theme_recolours_every_export(tmp_path: Path) -> None:
    brand = tmp_path / "brand.json"
    brand.write_text(
        json.dumps({"colours": {"accent": "#112233"}, "card_alpha": 0.4}), encoding="utf-8"
    )
    theme = load_theme(path=brand)
    html = _render("html", theme=theme).decode("utf-8")
    pptx = _zip_text(_render("pptx", theme=theme), ".xml")
    with zipfile.ZipFile(io.BytesIO(_render("xlsx", theme=theme))) as archive:
        styles = archive.read("xl/styles.xml").decode("utf-8")
    assert "#112233" in html
    assert "0.4" in html
    assert "112233" in pptx
    assert "112233" in styles


def test_each_block_keeps_full_text_and_square_images() -> None:
    texts = [
        CAPTION,
        CAPTION_BELOW,
        LEFT,
        RIGHT,
        HEADLINE,
        VALUE,
        SOURCE,
        COMMENTARY,
        LONG_CELL,
        TITLE,
    ]
    for fmt in ("docx", "pptx", "html"):
        text = _export_text(_render(fmt), fmt)
        for sentence in texts:
            assert sentence in text, fmt
        assert "..." not in text
    rows = plain_rows(_render("xlsx"), "Data")
    flat = [cell for row in rows for cell in row]
    assert rows[0] == ["Region", "Orders"]
    assert ["North", "12"] in rows
    assert ["East", LONG_CELL] in rows
    assert len(rows) == 5
    summary = [cell for row in plain_rows(_render("xlsx"), "Summary") for cell in row]
    for sentence in (CAPTION, LEFT, HEADLINE, VALUE, SOURCE, COMMENTARY, TITLE):
        assert sentence in summary
    assert LONG_CELL in flat


def test_images_are_square_and_shapes_stay_on_the_page() -> None:
    docx = _docx_shapes(_render("docx"))
    pptx = _pptx_shapes(_render("pptx"))
    for shapes in (docx, pptx):
        images = [item for item in shapes if item["name"] == "image"]
        assert len(images) == 2
        for item in images:
            assert item["w"] == item["h"]
            assert item["png"][0] == item["png"][1]
            assert item["x"] >= 0 and item["y"] >= 0
            assert item["x"] + item["w"] <= item["page_w"]
            assert item["y"] + item["h"] <= item["page_h"]
        captions = [item["text"] for item in shapes if item["name"] == "caption"]
        assert CAPTION in captions
        assert CAPTION_BELOW in captions
        for item in shapes:
            assert item["x"] + item["w"] <= item["page_w"]
            assert item["y"] + item["h"] <= item["page_h"]
    html = _render("html").decode("utf-8")
    assert 'data-name="image"' in html
    assert 'data-name="caption"' in html


def test_chart_page_is_four_equal_cells() -> None:
    theme = load_theme()
    pages = layout_pages(normalize(pitch_document()), theme, "slide")
    chart_pages = [page for page in pages if any(box.name == "chart_title" for box in page.boxes)]
    assert chart_pages
    charts = [box for box in chart_pages[-1].boxes if box.name == "chart"]
    assert len(charts) == 4
    assert len({(box.w, box.h) for box in charts}) == 1
    titles = [box.text for box in chart_pages[-1].boxes if box.name == "chart_title"]
    assert titles == ["Monday orders", "Tuesday orders", "Wednesday orders", "Thursday orders"]


def test_layout_stays_on_the_grid_and_bytes_are_stable() -> None:
    theme = load_theme()
    spec = normalize(pitch_document())
    for canvas in ("slide", "doc"):
        pages = layout_pages(spec, theme, canvas)
        unit = theme.spacing.unit
        margin = theme.spacing.page_margin
        for page in pages:
            for box in page.boxes:
                assert box.x % unit == 0
                assert box.y % unit == 0
                assert box.w % unit == 0
                assert box.h % unit == 0
                if box.name == "paper":
                    continue
                assert box.x >= margin
                assert box.y >= margin
                assert box.x + box.w <= page.w - margin
                assert box.y + box.h <= page.h - margin
    first = {fmt: _render(fmt) for fmt in ("docx", "pptx", "xlsx", "html")}
    second = {fmt: _render(fmt) for fmt in ("docx", "pptx", "xlsx", "html")}
    assert first == second


def _advance(
    text: str,
    size: int,
    *,
    bold: bool = False,
    italic: bool = False,
    names: tuple[str, ...] = (),
) -> float:
    """The width used when no face file is installed. Golden locks this."""
    del italic, names
    width = 0.0
    for char in text:
        if ord(char) > 127:
            width += size
        else:
            width += size * (0.72 if bold else 0.62)
    return width


def test_golden_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("dms_core.create_style.layout.text_width", _advance)
    got = snapshot(pitch_document(), load_theme())
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert got == expected


def test_refuses_a_short_chart_page_and_a_kpi_without_a_source() -> None:
    image = _wide_png()
    with pytest.raises(CreateError) as short:
        normalize(
            {
                "title": "",
                "blocks": [{"type": "chart_page", "charts": [_chart("A", [1, 2, 3])]}],
            }
        )
    assert short.value.code == "chart_page_needs_four"
    with pytest.raises(CreateError) as missing:
        normalize(
            {
                "title": "",
                "blocks": [
                    {
                        "type": "kpi_strip",
                        "items": [{"headline": HEADLINE, "value": VALUE}],
                    }
                ],
            }
        )
    assert missing.value.code == "kpi_required"
    side = normalize(
        {"title": "", "blocks": [{"type": "image_side", "image_b64": image, "caption": CAPTION}]}
    )
    assert side["blocks"][0]["caption"] == CAPTION


def test_layout_blocks_hook_is_empty_until_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_CREATE_STYLE", raising=False)
    assert layout_blocks("doc") == []
    assert layout_blocks("slides") == []
    monkeypatch.setenv("DMS_CREATE_STYLE", "1")
    listed = layout_blocks("doc")
    assert [item["type"] for item in listed] == [
        "image_side",
        "image_below",
        "two_column",
        "kpi_strip",
        "chart_commentary",
        "table",
        "chart_page",
        "cover",
        "section",
        "quote",
        "agenda",
        "timeline",
        "process",
        "swot",
        "dashboard",
    ]
    side = next(item for item in listed if item["type"] == "image_side")
    assert side["fields"] == ["image_b64", "caption"]
    assert side["optional"] == ["label"]
    assert layout_blocks("other") == []


def test_slide_grammars_match_the_reference_styles() -> None:
    folder = default_theme_path().parent
    red = load_theme(path=folder / "huawei-red.json")
    pages = layout_pages(normalize(pitch_document()), red, "slide")
    names = {box.name for page in pages for box in page.boxes}
    assert "ibar" in names
    assert "frame" in names
    assert red.colours.accent == "#C7000B"
    note = load_theme(path=folder / "research-note.json")
    pages = layout_pages(normalize(pitch_document()), note, "slide")
    assert any(box.name == "band" for page in pages for box in page.boxes)
    assert note.fonts.display == "Times New Roman"
    minimal = load_theme(path=folder / "minimal-art.json")
    quiet = layout_pages(
        normalize(
            {
                "title": "",
                "blocks": [{"type": "quote", "text": "A quiet line.", "attribution": "A"}],
            }
        ),
        minimal,
        "slide",
    )
    assert all(box.name != "card" for page in quiet for box in page.boxes)
    assert any(box.italic and box.text == "A quiet line." for page in quiet for box in page.boxes)
    glass = load_theme(path=folder / "frosted-glass.json")
    dark = layout_pages(normalize(pitch_document()), glass, "slide")
    assert dark[0].boxes[0].fill == "#050B18"
    cover = layout_pages(
        normalize(
            {
                "title": "Cover title",
                "blocks": [
                    {
                        "type": "cover",
                        "image_b64": _wide_png(),
                        "kicker": "01",
                        "subtitle": "A subtitle",
                    }
                ],
            }
        ),
        red,
        "slide",
    )
    assert any(box.name == "bleed" for box in cover[0].boxes)
    assert any(box.name == "scrim" for box in cover[0].boxes)
    assert any(box.text == "Cover title" for box in cover[0].boxes)
    board = layout_pages(
        normalize(
            {
                "title": "Board",
                "blocks": [
                    {
                        "type": "dashboard",
                        "items": [{"headline": HEADLINE, "value": VALUE, "source": SOURCE}],
                        "chart": _chart("Weekly orders", [4, 9, 6]),
                    },
                    {
                        "type": "swot",
                        "s": "One",
                        "w": "Two",
                        "o": "Three",
                        "t": "Four",
                    },
                    {"type": "process", "steps": ["Collect", "Check", "Ship"]},
                ],
            }
        ),
        load_theme(),
        "slide",
    )
    flat = [box.text for page in board for box in page.boxes]
    assert VALUE in flat
    assert "One" in flat
    assert "Collect" in flat
    assert any(box.name == "chart" for page in board for box in page.boxes)
    official = load_theme(path=folder / "official-doc.json")
    assert official.fonts.generic == "serif"
    assert official.spacing.page_margin == 96


def test_parts_keep_the_model_words_and_every_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = f"{LEFT} {RIGHT}"
    rows = [{"Region": "North", "Orders": index} for index in range(12)]
    rows.append({"Region": "East", "Orders": LONG_CELL})
    artifact = {
        "title": TITLE,
        "parts": [
            {
                "id": "a",
                "title": HEADLINE,
                "body": body,
                "rows": rows,
                "charts": [
                    {
                        "label": "Weekly orders",
                        "type": "line",
                        "rows": [
                            {"week": "Mon", "orders": 4},
                            {"week": "Tue", "orders": 9},
                            {"week": "Wed", "orders": 6},
                        ],
                    }
                ],
            }
        ],
    }
    document = document_from_artifact(artifact)
    commentary = next(item for item in document["blocks"] if item["type"] == "chart_commentary")
    assert commentary["commentary"] == body
    table = next(item for item in document["blocks"] if item["type"] == "table")
    assert len(table["rows"]) == 13
    assert table["rows"][-1] == ["East", LONG_CELL]
    package = ROOT / "packages" / "core" / "dms_core" / "create_style"
    blob = "\n".join(path.read_text(encoding="utf-8") for path in package.rglob("*.py"))
    assert HEADLINE not in blob
    assert "\u2014" not in blob
    assert "\u2013" not in blob
    monkeypatch.setenv("DMS_CREATE_STYLE", "1")
    from dms_executor.create_files import render_artifact

    names = render_artifact(
        tmp_path, artifact, kind="doc", one_page=False, brand={"colours": "#112233"}
    )
    assert "doc.docx" in names
    assert "doc.xlsx" in names
    assert "doc.pdf" not in names
    html = (tmp_path / "doc.html").read_text(encoding="utf-8")
    assert body in html
    assert "#112233" in html
    data = plain_rows((tmp_path / "doc.xlsx").read_bytes(), "Data")
    assert len(data) == 14
    assert ["East", LONG_CELL] in data


def test_flag_off_keeps_the_create_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_CREATE_STYLE", raising=False)
    from dms_executor.create_files import render_artifact

    artifact = {
        "kind": "doc",
        "title": "Note",
        "parts": [{"id": "a", "title": "Body", "body": "Opened."}],
    }
    names = render_artifact(tmp_path, artifact, kind="doc", one_page=False)
    assert "doc.pdf" in names
    assert "doc.docx" not in names
    assert (tmp_path / "doc.pdf").read_bytes().startswith(b"%PDF")
    html = (tmp_path / "doc.html").read_text(encoding="utf-8")
    assert "data-name" not in html
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DMS_CREATE_STYLE", "1")
    get_settings.cache_clear()
    client = TestClient(create_app())
    assert client.get("/v1/create/layouts").status_code == 404
    assert client.post("/v1/create/render", json={"format": "html"}).status_code == 404


def test_theme_font_stacks_and_caption_italics() -> None:
    from dms_core.create_style.adopt import theme_for_brand

    slides = load_theme()
    assert slides.fonts.stack[:3] == ("Inter", "Helvetica Neue", "Arial")
    assert "Fraunces" not in slides.fonts.css_family()
    research = theme_for_brand({"theme": "research-note"})
    assert research.fonts.stack[:3] == ("Times New Roman", "Liberation Serif", "Tinos")
    assert research.fonts.generic == "serif"
    corporate = theme_for_brand({"theme": "cn-corporate"})
    assert corporate.fonts.stack[:2] == ("Noto Sans CJK SC", "Source Han Sans SC")
    assert corporate.fonts.stack[2] == "Microsoft YaHei"
    html = _render("html").decode("utf-8")
    assert "Inter" in html
    assert "font-style:italic" in html
    assert "Calibri" not in html
    pptx = _zip_text(_render("pptx"), ".xml")
    assert "Inter" in pptx
    assert 'i="1"' in pptx
    docx = _zip_text(_render("docx"), ".xml")
    assert "Times New Roman" not in docx or "Inter" in docx
    assert "<w:i/>" in docx


def test_chart_kind_comes_from_the_model_and_one_click_switches() -> None:
    from dms_core.create_style.chart_registry import known, register, unregister

    def _draw(chart: dict[str, object], width: int, height: int, theme: object) -> object:
        del chart, theme
        from PIL import Image

        return Image.new("RGBA", (width, height), (0, 0, 0, 0))

    register("custom_mark", _draw)
    try:
        assert "custom_mark" in known()
        assert "waterfall" in known()
        from dms_core.create_style.spec import catalog

        listed = catalog()
    finally:
        unregister("custom_mark")
    chart = next(item for item in listed if item["type"] == "chart_commentary")
    assert "waterfall" in chart["chart_kinds"]
    assert "custom_mark" in chart["chart_kinds"]
    html = _render("html").decode("utf-8")
    assert "data-chart-switch" in html
    assert ">waterfall<" in html
    assert ">pie<" in html
    kept = normalize(
        {
            "title": "",
            "blocks": [
                {
                    "type": "chart_commentary",
                    "chart": _chart("Weekly orders", [4, 9, 6], "waterfall"),
                    "commentary": COMMENTARY,
                }
            ],
        }
    )
    assert kept["blocks"][0]["chart"]["kind"] == "waterfall"


def test_style_fields_face_the_number_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.create_generator import judge_artifact

    monkeypatch.setenv("DMS_CREATE_STYLE", "1")
    blocked = judge_artifact(
        {
            "kind": "slides",
            "title": "Week",
            "parts": [{"id": "a", "title": "Week", "body": "Revenue grew."}],
            "blocks": [
                {
                    "type": "kpi_strip",
                    "items": [
                        {"headline": "Revenue", "value": "RM 987,654,321", "source": "ledger"}
                    ],
                }
            ],
        },
        kind="slides",
        brand={},
        allowed_numbers=set(),
    )
    assert "unsupported_claim" in blocked
    items = judge_artifact(
        {
            "kind": "slides",
            "title": "Week",
            "parts": [
                {
                    "id": "a",
                    "title": "Week",
                    "body": "Revenue grew.",
                    "items": [{"headline": "Revenue", "value": "RM 55,555", "source": "ledger"}],
                }
            ],
        },
        kind="slides",
        brand={},
        allowed_numbers=set(),
    )
    assert "unsupported_claim" in items
    control = judge_artifact(
        {
            "kind": "slides",
            "title": "Week",
            "parts": [{"id": "a", "title": "Week", "body": "Revenue is RM 987,654,321."}],
        },
        kind="slides",
        brand={},
        allowed_numbers=set(),
    )
    assert "unsupported_claim" in control


def _judge(artifact: dict[str, object], allowed: set[str] | None = None) -> list[str]:
    from dms_core.create_generator import judge_artifact

    return judge_artifact(artifact, kind="slides", brand={}, allowed_numbers=allowed or set())


def test_typed_parts_face_the_judge_and_flag_off_is_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A typed part is placed whole, so its words are judged. Off, nothing changes."""
    two_column = {
        "kind": "slides",
        "title": "Week",
        "parts": [
            {
                "id": "a",
                "title": "Week",
                "type": "two_column",
                "left": "Revenue was RM 77,777,777.",
                "right": "Costs fell.",
            }
        ],
    }
    quote = {
        "kind": "slides",
        "title": "Week",
        "parts": [{"id": "a", "title": "Week", "type": "quote", "text": "We sold 4,444,444."}],
    }
    blocks = {
        "kind": "slides",
        "title": "Week",
        "parts": [{"id": "a", "title": "Week", "body": "Revenue grew."}],
        "blocks": [{"type": "quote", "text": "Margin was 31,313."}],
    }
    monkeypatch.delenv("DMS_CREATE_STYLE", raising=False)
    # Flag off the legacy files print only title, body and chart label: main's judge.
    assert _judge(two_column) == []
    assert _judge(quote) == []
    assert _judge(blocks) == []
    monkeypatch.setenv("DMS_CREATE_STYLE", "1")
    assert "unsupported_claim" in _judge(two_column)
    assert "unsupported_claim" in _judge(quote)
    assert "unsupported_claim" in _judge(blocks)
    # Rows DMS filled from SQL are the traced result. A year as a column name
    # and the SQL text are not claims.
    traced = {
        "kind": "slides",
        "title": "Week",
        "parts": [
            {
                "id": "a",
                "title": "Week",
                "body": "North led.",
                "sql": 'SELECT region, revenue AS "2024" FROM t LIMIT 10',
                "rows": [{"region": "North", "2024": 812}],
            }
        ],
    }
    assert _judge(traced, {"812"}) == []
    # The same rows written by the model, with no SQL, are a claim.
    untraced = json.loads(json.dumps(traced))
    del untraced["parts"][0]["sql"]
    untraced["parts"][0]["rows"] = [{"region": "North", "revenue": 999_111}]
    assert "unsupported_claim" in _judge(untraced, {"812"})


def test_sql_dates_booleans_and_decimals_reach_every_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ordinary DuckDB values in traced rows render. They are not a bad document."""
    import datetime
    from decimal import Decimal

    from dms_core.create_style.adopt import styled_names

    monkeypatch.setenv("DMS_CREATE_STYLE", "1")
    artifact = {
        "kind": "doc",
        "title": "Orders",
        "parts": [
            {
                "id": "a",
                "title": "Orders",
                "body": "Orders by day.",
                "sql": "SELECT 1",
                "rows": [
                    {
                        "day": datetime.date(2026, 1, 5),
                        "active": True,
                        "amount": Decimal("12.50"),
                        "ratio": float("nan"),
                        "note": None,
                    }
                ],
            }
        ],
    }
    names = styled_names(tmp_path, artifact, kind="doc", brand={})
    assert sorted(names) == ["doc.docx", "doc.html", "doc.pptx", "doc.xlsx"]
    html = (tmp_path / "doc.html").read_text(encoding="utf-8")
    assert "2026-01-05" in html
    assert "true" in html
    assert "12.5" in html
    summary = [
        cell for row in plain_rows((tmp_path / "doc.xlsx").read_bytes(), "Summary") for cell in row
    ]
    data = []
    with zipfile.ZipFile(io.BytesIO((tmp_path / "doc.xlsx").read_bytes())) as book:
        for name in book.namelist():
            if name.startswith("xl/worksheets/") or name == "xl/sharedStrings.xml":
                data.append(book.read(name).decode("utf-8"))
    assert summary
    assert any("2026-01-05" in text for text in data)


def test_no_face_file_still_bounds_a_real_bold_face(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI and the appliance have no theme face. A line that fits must fit in a real one."""
    import importlib.util

    from dms_core.create_style import faces, paint
    from dms_core.create_style.layout import wrap_text
    from PIL import ImageFont

    monkeypatch.setattr(faces, "face_file", lambda names, *, bold, italic: "")
    monkeypatch.setattr(paint, "_MEASURED", {})
    spec = importlib.util.find_spec("matplotlib")
    assert spec is not None and spec.submodule_search_locations
    root = Path(list(spec.submodule_search_locations)[0]) / "mpl-data" / "fonts" / "ttf"
    real = ImageFont.truetype(str(root / "DejaVuSans-Bold.ttf"), size=28)
    for text in ("W" * 60, "MMMM WWWW " * 8, "Revenue grew in every region this quarter"):
        lines, size = wrap_text(text, 700, 28, bold=True)
        face = real if size == 28 else ImageFont.truetype(str(root / "DejaVuSans-Bold.ttf"), size)
        for line in lines:
            assert face.getlength(line) <= 700, (text, line)
    # Without even matplotlib, every character is 1.05em.
    monkeypatch.setattr(paint, "_bounding_face", lambda: "")
    monkeypatch.setattr(paint, "_MEASURED", {})
    assert paint.text_width("Wi", 20, bold=True) == pytest.approx(42.0)


def test_ordinary_style_inputs_stay_on_the_page() -> None:
    from dms_api.routes.studio_create import _http
    from dms_core.create_style.adopt import theme_for_brand

    table = normalize(
        {"title": "T", "blocks": [{"type": "table", "columns": ["A"], "rows": [[None]]}]}
    )
    assert table["blocks"][0]["rows"] == [[""]]
    cover = {
        "title": "Cover",
        "blocks": [{"type": "cover", "image_b64": _wide_png(), "kicker": "01"}],
    }
    rows = plain_rows(_render("xlsx", cover), "Summary")
    assert any("01" in cell for row in rows for cell in row)
    quoted = theme_for_brand({"fonts": '"Open Sans", sans-serif'})
    assert quoted.fonts.display == "Open Sans"
    fallback = theme_for_brand({"fonts": "!!!"})
    assert fallback.fonts.display == "Inter"
    http = _http(CreateError("bad_cell"))
    assert http.status_code == 400
    assert http.detail == "bad_cell"


def test_measured_wrap_keeps_cjk_bold_and_chart_titles_inside() -> None:
    from dms_core.create_style.layout import wrap_text
    from dms_core.create_style.paint import text_width

    lines, size = wrap_text("测" * 50, 600, 18)
    assert len(lines) >= 2
    for line in lines:
        assert text_width(line, size) <= 600
    # The old 0.62em guess still calls this one line. Bold is wider, so it must shrink.
    short = "M"
    while (len(short) + 1) * 28 * 0.62 <= 700:
        short += "M"
    assert len(short) * 28 * 0.62 <= 700
    assert text_width(short, 28, bold=True) > 700
    shrunk, size = wrap_text(short, 700, 28, bold=True)
    assert text_width(shrunk[0], size, bold=True) <= 700
    assert size < 28
    spaced = " ".join(["MM"] * 20)
    assert len(wrap_text(spaced, 700, 28, bold=True)[0]) >= 2
    long = "Monday orders and the second line of this chart title keeps going"
    pages = layout_pages(
        normalize(
            {
                "title": "",
                "blocks": [
                    {
                        "type": "chart_page",
                        "charts": [
                            _chart(long, [1, 2, 3]),
                            _chart("Tuesday orders", [3, 8, 2]),
                            _chart("Wednesday orders", [7, 1, 4]),
                            _chart("Thursday orders", [2, 6, 5]),
                        ],
                    }
                ],
            }
        ),
        load_theme(),
        "slide",
    )
    titles = [box for page in pages for box in page.boxes if box.name == "chart_title"]
    assert titles
    for box in titles:
        assert len(box.lines) * box.line <= box.h


def test_layout_pngs() -> None:
    import os

    theme = load_theme()
    pages = layout_pages(normalize(pitch_document()), theme, "slide")
    dest = os.environ.get("DMS_STYLE_RENDERS", "")
    out = Path(dest) if dest else None
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
    for index, page in enumerate(pages, start=1):
        raw = page_png(page, theme)
        assert png_size(raw) == (page.w, page.h)
        if out is not None:
            (out / f"pitch-page-{index}.png").write_bytes(raw)


def test_preview_pages_match_the_boxes() -> None:
    theme = load_theme()
    pages = layout_pages(normalize(pitch_document()), theme, "slide")
    for page in pages:
        raw = page_png(page, theme)
        assert png_size(raw) == (page.w, page.h)


def _zip_text(data: bytes, suffix: str) -> str:
    parts: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if name.endswith(suffix):
                parts.append(archive.read(name).decode("utf-8"))
    return "\n".join(parts)


def _export_text(data: bytes, fmt: str) -> str:
    if fmt == "html":
        return data.decode("utf-8")
    if fmt == "docx":
        return _zip_text(data, "word/document.xml")
    return _zip_text(data, ".xml")


def _local(element: ET.Element, name: str) -> str:
    for key, value in element.attrib.items():
        if key == name or key.endswith("}" + name):
            return value
    raise KeyError(name)


def _docx_shapes(data: bytes) -> list[dict[str, object]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
        pngs = {}
        for name in archive.namelist():
            if name.startswith("word/media/") and name.endswith(".png"):
                pngs[name] = png_size(archive.read(name))
        rels = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
    rel_map = {}
    rel_ns = {"p": "http://schemas.openxmlformats.org/package/2006/relationships"}
    for rel in rels.findall("p:Relationship", rel_ns):
        rel_map[rel.attrib["Id"]] = rel.attrib["Target"]
    page = root.find(f".//{{{_W}}}sectPr/{{{_W}}}pgSz")
    assert page is not None
    page_w = int(_local(page, "w")) // 15
    page_h = int(_local(page, "h")) // 15
    shapes = []
    for anchor in root.iter(f"{{{_WP}}}anchor"):
        name = anchor.find(f"{{{_WP}}}docPr").attrib["name"]  # type: ignore[union-attr]
        extent = anchor.find(f"{{{_WP}}}extent")
        assert extent is not None
        pos_h = anchor.find(f"{{{_WP}}}positionH/{{{_WP}}}posOffset")
        pos_v = anchor.find(f"{{{_WP}}}positionV/{{{_WP}}}posOffset")
        assert pos_h is not None and pos_v is not None and pos_h.text and pos_v.text
        texts = [node.text or "" for node in anchor.iter(f"{{{_W}}}t")]
        blip = anchor.find(f".//{{{_A}}}blip")
        png = (0, 0)
        if blip is not None:
            rid = blip.attrib[f"{{{_R}}}embed"]
            target = "word/" + rel_map[rid].lstrip("/")
            png = pngs[target]
        shapes.append(
            {
                "name": name,
                "x": int(pos_h.text) // EMU,
                "y": int(pos_v.text) // EMU,
                "w": int(extent.attrib["cx"]) // EMU,
                "h": int(extent.attrib["cy"]) // EMU,
                "text": "".join(texts),
                "png": png,
                "page_w": page_w,
                "page_h": page_h,
            }
        )
    return shapes


def _pptx_shapes(data: bytes) -> list[dict[str, object]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        pres = ET.fromstring(archive.read("ppt/presentation.xml"))
        size = pres.find(f"{{{_P}}}sldSz")
        assert size is not None
        page_w = int(size.attrib["cx"]) // EMU
        page_h = int(size.attrib["cy"]) // EMU
        pngs = {}
        for name in archive.namelist():
            if name.startswith("ppt/media/") and name.endswith(".png"):
                pngs[name] = png_size(archive.read(name))
        shapes: list[dict[str, object]] = []
        for name in sorted(
            item for item in archive.namelist() if item.startswith("ppt/slides/slide")
        ):
            if not name.endswith(".xml"):
                continue
            root = ET.fromstring(archive.read(name))
            rel_name = name.replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
            rel_map = {}
            rels = ET.fromstring(archive.read(rel_name))
            for rel in rels:
                rel_map[rel.attrib["Id"]] = rel.attrib["Target"]
            for el in list(root.iter(f"{{{_P}}}sp")) + list(root.iter(f"{{{_P}}}pic")):
                c_nv = el.find(f".//{{{_P}}}cNvPr")
                assert c_nv is not None
                off = el.find(f".//{{{_A}}}off")
                ext = el.find(f".//{{{_A}}}ext")
                assert off is not None and ext is not None
                texts = [node.text or "" for node in el.iter(f"{{{_A}}}t")]
                blip = el.find(f".//{{{_A}}}blip")
                png = (0, 0)
                if blip is not None:
                    rid = blip.attrib[f"{{{_R}}}embed"]
                    target = "ppt/" + rel_map[rid].replace("../", "")
                    png = pngs[target]
                shapes.append(
                    {
                        "name": c_nv.attrib["name"],
                        "x": int(off.attrib["x"]) // EMU,
                        "y": int(off.attrib["y"]) // EMU,
                        "w": int(ext.attrib["cx"]) // EMU,
                        "h": int(ext.attrib["cy"]) // EMU,
                        "text": "".join(texts),
                        "png": png,
                        "page_w": page_w,
                        "page_h": page_h,
                    }
                )
    return shapes
