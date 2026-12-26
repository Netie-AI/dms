"""Deck design turn (CREATE-DECK-ENGINE-01): governed evidence -> deck-engine spec.

The governed Create draft is the evidence: titles and sentences DMS already judged, and rows DMS
already ran through the grant and SQL gates. One model turn, through OpenVault with the Create
role, lays that evidence out as a deck-engine spec using the engine's skill pack (storyline,
action titles, chart choice, layouts, pack). DMS checks the spec before the engine sees it:

- every figure the spec shows is a figure the evidence shows, or a share, difference or ratio the
  Create judge already accepts from the same rows (one implementation: the judge's own helpers);
- no secret-shaped token, no PII, no model or provider keys;
- the kind is the one the user asked for.

A spec that fails is sent back once with the reasons. If it still fails, the engine's own
composition of the same evidence ships instead: it copies numbers and invents nothing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from typing import Any

from dms_core.create_generator import (
    _NUM,
    _column_diffs,
    _number_tokens,
    _reject_model_keys,
    _shares_of,
    _strip_fence,
    _unsupported,
    ov_role,
)
from dms_core.freeroute import redact_text
from dms_core.pii import mask_payload

KIND_FOR = {"slides": "deck", "doc": "doc"}
MAX_TOKENS = 8000
_ROWS_PER_TABLE = 40
_COLUMNS = 12
_CJK = re.compile(r"[㐀-鿿]")
# The Create number pattern treats CJK as word characters, so ``收入9999万元`` has no figure
# in it. The spec check splits digits from CJK first, so every figure in Chinese text traces.
_CJK_EDGE = re.compile(r"(?<=[㐀-鿿])(?=[-$£€¥\d])|(?<=[\d%])(?=[㐀-鿿])")
_WIDE = str.maketrans({"％": "%", "，": ", ", "．": "."})
# Structure, not claims: these keys hold ids, sizes, indexes and labels the engine needs.
# number/num/key are claims or secrets: a KPI figure, a step label, a column id. Scan them.
_SKIP_KEYS = frozenset(
    {
        "layout",
        "type",
        "chart",
        "diagram",
        "style",
        "pack",
        "seed",
        "density",
        "variant",
        "kicker",
        "art",
        "src",
        "licence",
        "format",
        "align",
        "tone",
        "current",
        "level",
        "decimals",
        "highlight",
        "highlight_rows",
        "totals",
        "width",
        "weight",
        "col",
        "cols",
        "image_ratio",
        "ratio",
        "y_max",
        "unit",
        "delta_unit",
        "lang",
        "date",
        "sign_date",
        "doc_no",
        "source",
        "org",
        "issuer",
        "id",
        # The engine's own link from a block to its result ("part-1"). The 1 is not a figure.
        "result_id",
        "palette",
        "hero",
        "legend",
        "labels",
        "axis",
        "cards",
        "spread",
        "grow",
        "panel",
        "good",
        "higher_is_better",
    }
)
_SOURCE = {"en": "Netie DMS, governed query results", "zh": "Netie DMS 受治理查询结果"}
_FRAME_LAYOUTS = frozenset({"cover", "closing"})
_VARIETY_SLIDE_FLOOR = 4
_OVERUSE_SLIDE_CEILING = 12
_OVERUSE_CAP = 2
_VARIETY_CONTENT_FLOOR = 5
_VARIETY_DISTINCT_FLOOR = 4
_RULES = (
    "You lay out governed evidence. Rules that override the guide above:\n"
    "1. Every figure you show (titles, KPIs, chart values, table cells, callouts) must be "
    "a figure in <evidence>, or a share, difference or ratio of two figures in the same "
    "result. Copy figures at the precision the evidence shows. Do not estimate, "
    "extrapolate or round differently.\n"
    "2. Keep the evidence's claims. You may sharpen a title into a finding, merge or reorder "
    "sections, and choose layouts, chart kinds, KPIs and the pack. Do not add facts.\n"
    "3. Write in the language of the evidence. Data slides carry the evidence source line.\n"
    "4. Open with the answer. End on the decision or next steps, using the evidence asks.\n"
    "5. No images with src. Procedural art only.\n"
    "6. Vary layouts by the message of each slide, not a fixed template. Trend -> line or "
    "bar; comparison -> ranked_bar or combo_bar_line; mix -> donut_table or stacked_100; "
    "bridge -> waterfall; matrix -> heat_table; forecast -> line_forecast; status or risk "
    "-> status_table; KPIs -> kpi_strip. Never repeat a layout on consecutive content "
    "slides (skip cover and closing). On a story with five or more content slides, use at "
    "least four distinct layout ids. No content layout more than twice on a deck of twelve "
    "slides or fewer.\n"
)


def kind_for(create_kind: str) -> str:
    return KIND_FOR.get(create_kind, "")


def evidence_from(
    artifact: Mapping[str, Any],
    *,
    kind: str,
    goal: str,
    audience: str,
    brand: Mapping[str, Any] | None = None,
    mask: bool = False,
) -> dict[str, Any]:
    """The governed draft as engine evidence, rows capped.

    ``mask=False`` is for the engine on this machine. ``mask=True`` is the copy that goes to the
    model: PII cells become mask tokens, and a spec that copies one does not ship.
    """
    sections: list[dict[str, Any]] = []
    for part in artifact.get("parts") or []:
        if not isinstance(part, dict):
            continue
        section: dict[str, Any] = {
            "id": str(part.get("id") or f"part-{len(sections) + 1}"),
            "title": str(part.get("title") or ""),
            "body": str(part.get("body") or ""),
        }
        rows = _rows(part.get("rows"), mask)
        if rows:
            section["rows"] = rows
        charts: list[dict[str, Any]] = []
        for chart in part.get("charts") or []:
            if not isinstance(chart, dict):
                continue
            chart_rows = _rows(chart.get("rows"), mask)
            if not chart_rows:
                continue
            item: dict[str, Any] = {"label": str(chart.get("label") or ""), "rows": chart_rows}
            for key in ("type", "x"):
                if isinstance(chart.get(key), str) and chart[key]:
                    item[key] = chart[key]
            series = chart.get("series")
            if isinstance(series, list):
                item["series"] = [str(name) for name in series if isinstance(name, str)]
            charts.append(item)
        if charts:
            section["charts"] = charts
        sections.append(section)
    title = str(artifact.get("title") or goal or "")
    text = " ".join([title, goal, *(s["title"] for s in sections)])
    lang = "zh" if len(_CJK.findall(text)) > len(text) * 0.15 else "en"
    evidence: dict[str, Any] = {
        "kind": kind,
        "title": title,
        "subtitle": goal if goal != title else "",
        "audience": audience,
        "lang": lang,
        "source": _SOURCE[lang],
        "sections": sections,
    }
    if brand:
        org = str(brand.get("logo") or "").strip()
        if org and not org.startswith(("http", "data:")):
            evidence["org"] = org[:80]
    return json.loads(redact_text(json.dumps(evidence, ensure_ascii=False, default=str)))


def design_body(
    skills: Mapping[str, Any],
    evidence: Mapping[str, Any],
    baseline: Mapping[str, Any],
    issues: list[str] | None = None,
) -> dict[str, Any]:
    """OpenVault chat body. DMS names a role, never a model."""
    system = str(skills.get("prompt") or "") + "\n\n" + _RULES
    kind = evidence.get("kind", "deck")
    audience = evidence.get("audience") or "leadership"
    task = (
        "The baseline is a correct but plain layout of the evidence. "
        f"Return the full spec of the best {kind} for this audience: {audience}."
    )
    parts = [_tag("evidence", evidence), _tag("baseline", baseline), _tag("task", task)]
    if issues:
        parts.append(_tag("judge", {"fix_all": issues[:16]}))
    body = {
        "role": ov_role(),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n".join(parts)},
        ],
        "max_tokens": MAX_TOKENS,
    }
    _reject_model_keys(body)
    return body


def parse_spec(raw: Any) -> dict[str, Any] | None:
    """The spec from an OpenAI-shaped reply. A wrapped ``{"spec": {...}}`` is unwrapped."""
    content: Any = raw
    if isinstance(raw, dict) and isinstance(raw.get("choices"), list) and raw["choices"]:
        first = raw["choices"][0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = "".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    if isinstance(content, str):
        text = _strip_fence(content)
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            content = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    if not isinstance(content, dict):
        return None
    inner = content.get("spec")
    if isinstance(inner, dict) and ("slides" in inner or "body" in inner):
        content = inner
    return content


def tidy(
    spec: dict[str, Any], baseline: Mapping[str, Any], skills: Mapping[str, Any]
) -> dict[str, Any]:
    """Make the model's spec renderable without changing what it says."""
    out: dict[str, Any] = json.loads(json.dumps(spec, default=str))
    out["kind"] = baseline.get("kind", "deck")
    for key in ("model", "provider"):
        out.pop(key, None)
    meta = _dict(out.get("meta"))
    base_meta = _dict(baseline.get("meta"))
    meta.setdefault("source", base_meta.get("source", ""))
    meta.setdefault("lang", base_meta.get("lang", "en"))
    out["meta"] = meta
    style = _dict(out.get("style"))
    catalog = _dict(skills.get("catalog"))
    packs = {str(p.get("name")) for p in catalog.get("packs") or [] if isinstance(p, dict)}
    if style.get("pack") not in packs:
        style["pack"] = _dict(baseline.get("style")).get("pack")
    out["style"] = style
    _drop_src(out)
    return out


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def spec_issues(spec: Mapping[str, Any], evidence: Mapping[str, Any]) -> list[str]:
    """Why this spec may not ship. Empty means the numbers trace and the text is clean."""
    issues: list[str] = []
    kind = evidence.get("kind")
    if spec.get("kind") != kind:
        issues.append("deck:kind")
    if kind == "deck" and not spec.get("slides"):
        issues.append("deck:empty")
    if kind == "doc" and not spec.get("body"):
        issues.append("deck:empty")
    allowed, ratios, diffs = _pool(evidence)
    bad: list[str] = []
    for text in map(_spaced, _texts(spec)):
        if _unsupported(text, allowed, ratios, diffs):
            bad.extend(_bad_tokens(text, allowed, ratios, diffs))
    for value, percent in _values(spec):
        shown = _plain(value) + ("%" if percent else "")
        if _unsupported(shown, allowed, ratios, diffs):
            bad.append(shown)
    if bad:
        seen = list(dict.fromkeys(bad))[:8]
        issues.append("deck:unsupported_number:" + ", ".join(seen))
    prose = "\n".join(_texts(spec))
    if redact_text(prose) != prose:
        issues.append("secret_present")
    masked = mask_payload(text=prose).get("text") or ""
    if "DMSMASK_" in str(masked):
        issues.append("pii_present")
    issues.extend(layout_variety_issues(spec))
    return issues


def layout_variety_issues(spec: Mapping[str, Any]) -> list[str]:
    """Reject a repetitive template on a long enough deck. 1-3 slide fixtures skip this."""
    slides = spec.get("slides")
    if not isinstance(slides, list) or len(slides) < _VARIETY_SLIDE_FLOOR:
        return []
    content: list[str] = []
    for slide in slides:
        if not isinstance(slide, dict):
            continue
        layout = str(slide.get("layout") or "").strip()
        if not layout or layout in _FRAME_LAYOUTS:
            continue
        content.append(layout)
    issues: list[str] = []
    if any(left == right for left, right in zip(content, content[1:], strict=False)):
        issues.append("layout_consecutive_repeat")
    if len(slides) <= _OVERUSE_SLIDE_CEILING and any(
        content.count(layout) > _OVERUSE_CAP for layout in set(content)
    ):
        issues.append("layout_overused")
    if len(content) >= _VARIETY_CONTENT_FLOOR and len(set(content)) < _VARIETY_DISTINCT_FLOOR:
        issues.append("layout_low_variety")
    return issues


def usage_of(raw: Any) -> dict[str, Any]:
    """Tokens, cost and served model from an OpenVault reply, in the Create usage shape."""
    usage = _dict(raw.get("usage")) if isinstance(raw, dict) else {}
    cost = raw.get("est_cost_usd") if isinstance(raw, dict) else None
    if not isinstance(cost, (int, float)) or isinstance(cost, bool):
        found = usage.get("cost")
        cost = found if isinstance(found, (int, float)) and not isinstance(found, bool) else None
    model = raw.get("served_model") if isinstance(raw, dict) else None
    if not isinstance(model, str) or not model.strip():
        found_model = usage.get("model")
        model = found_model if isinstance(found_model, str) else None

    def _int(key: str) -> int | None:
        value = usage.get(key)
        return (
            int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        )

    return {
        "cost": float(cost) if cost is not None else None,
        "tokens": _int("total_tokens"),
        "prompt_tokens": _int("prompt_tokens"),
        "completion_tokens": _int("completion_tokens"),
        "model": model,
    }


def _rows(raw: Any, mask: bool) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    rows: list[dict[str, Any]] = []
    for row in raw[:_ROWS_PER_TABLE]:
        if not isinstance(row, dict):
            continue
        rows.append({str(key): value for key, value in list(row.items())[:_COLUMNS]})
    if not rows or not mask:
        return rows
    masked = mask_payload(rows=rows).get("rows")
    if isinstance(masked, list) and len(masked) == len(rows):
        return [dict(row) for row in masked if isinstance(row, dict)]
    return rows


def _pool(evidence: Mapping[str, Any]) -> tuple[set[str], list[float], list[float]]:
    allowed: set[str] = set()
    ratios: list[float] = []
    diffs: list[float] = []
    for key in ("title", "subtitle"):
        allowed.update(_number_tokens(str(evidence.get(key) or "")))
    for section in evidence.get("sections") or []:
        if not isinstance(section, dict):
            continue
        allowed.update(_number_tokens(str(section.get("title") or "")))
        allowed.update(_number_tokens(str(section.get("body") or "")))
        tables = [section.get("rows")]
        tables.extend(
            chart.get("rows") for chart in section.get("charts") or [] if isinstance(chart, dict)
        )
        for rows in tables:
            if not isinstance(rows, list):
                continue
            for row in rows:
                if isinstance(row, dict):
                    for value in row.values():
                        allowed.update(_number_tokens(value))
            ratios.extend(share * 100.0 for share in _shares_of(rows))
            diffs.extend(_column_diffs(rows))
    for ask in evidence.get("asks") or []:
        allowed.update(_number_tokens(str(ask)))
    return allowed, ratios, diffs


def _texts(spec: Any, key: str = "") -> Iterator[str]:
    if key in _SKIP_KEYS:
        return
    if isinstance(spec, str):
        if spec.strip():
            yield spec
    elif isinstance(spec, dict):
        for name, value in spec.items():
            if name in ("values", "series", "rows", "total", "spark", "target"):
                if name in ("series", "rows", "total"):
                    yield from _labels(value)
                continue
            yield from _texts(value, str(name))
    elif isinstance(spec, list):
        for value in spec:
            yield from _texts(value, key)


def _labels(value: Any) -> Iterator[str]:
    """Strings inside series, rows and totals (names, row labels). Numbers go to ``_values``."""
    if isinstance(value, str) and value.strip():
        yield value
    elif isinstance(value, dict):
        for name, item in value.items():
            if name in ("values", "color", "type"):
                continue
            yield from _labels(item)
    elif isinstance(value, list):
        for item in value:
            yield from _labels(item)


def _values(spec: Any, percent: bool = False) -> Iterator[tuple[float, bool]]:
    """Numbers the spec draws: KPI values, chart values, table cells, sparks, targets."""
    if isinstance(spec, bool) or spec is None:
        return
    if isinstance(spec, (int, float)):
        yield float(spec), percent
        return
    if isinstance(spec, dict):
        here = percent or str(spec.get("unit") or "").strip() == "%"
        for name, value in spec.items():
            if name in ("values", "spark") and isinstance(value, list):
                for item in value:
                    if isinstance(item, (int, float)) and not isinstance(item, bool):
                        yield float(item), here
            elif (
                name == "target" and isinstance(value, (int, float)) and not isinstance(value, bool)
            ):
                yield float(value), here
            elif name == "points" and isinstance(value, list):
                # Scatter and bubble: where a point sits is a claim, so x, y and size trace too.
                for point in value:
                    if not isinstance(point, dict):
                        continue
                    for axis in ("x", "y", "size"):
                        item = point.get(axis)
                        if isinstance(item, (int, float)) and not isinstance(item, bool):
                            yield float(item), False
                    yield from _values(
                        {k: v for k, v in point.items() if k not in ("x", "y", "size")}
                    )
            elif name in ("rows", "total"):
                yield from _cells(value, spec.get("columns"))
            elif name not in _SKIP_KEYS:
                yield from _values(value, here)
    elif isinstance(spec, list):
        for value in spec:
            yield from _values(value, percent)


def _cells(rows: Any, columns: Any) -> Iterator[tuple[float, bool]]:
    pct = {
        str(col.get("key"))
        for col in columns or []
        if isinstance(col, dict)
        and (col.get("format") == "pct" or str(col.get("unit") or "") == "%")
    }
    for row in rows if isinstance(rows, list) else [rows]:
        if not isinstance(row, dict):
            continue
        for key, value in row.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                yield float(value), key in pct
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, (int, float)) and not isinstance(item, bool):
                        yield float(item), False


def _bad_tokens(text: str, allowed: set[str], ratios: list[float], diffs: list[float]) -> list[str]:
    found = []
    for match in _NUM.finditer(text):
        token = match.group(0)
        if _unsupported(token, allowed, ratios, diffs):
            found.append(token)
    return found


def _spaced(text: str) -> str:
    """Figures in Chinese text, made visible to the Create number pattern."""
    return _CJK_EDGE.sub(" ", text.translate(_WIDE))


def _plain(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return format(value, "f").rstrip("0").rstrip(".")


def _drop_src(value: Any) -> None:
    if isinstance(value, dict):
        image = value.get("image")
        if isinstance(image, dict) and "src" in image:
            image.pop("src", None)
            image.pop("licence", None)
            image.setdefault("art", "gradient")
        if value.get("type") == "image" and "src" in value:
            value.pop("src", None)
            value.pop("licence", None)
            value.setdefault("art", "gradient")
        for item in value.values():
            _drop_src(item)
    elif isinstance(value, list):
        for item in value:
            _drop_src(item)


def _tag(name: str, value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    escaped = text.replace("&", "&amp;").replace("<", "&lt;")
    return f"<{name}>\n{escaped}\n</{name}>"
