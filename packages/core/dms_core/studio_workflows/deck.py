"""One-click board deck from verified answers + action cards.

Calls the existing Create docs harness (``create_docs.harness``) with a
transport that reuses ``dms_core.ov_chat.post_chat``, so ``DMS_LLM_DIRECT=1``
works without ``OPENVAULT_URL``. Does not edit ``create_docs.py``.
"""

from __future__ import annotations

import io
import threading
import uuid
from collections.abc import Callable
from typing import Any

from dms_core import draft_files
from dms_core.create_style.render import render_document
from dms_core.create_style.theme import load_theme

Transport = Callable[[dict[str, Any], str], Any]

_LOCK = threading.Lock()
_RUNS: dict[str, dict[str, Any]] = {}
_ORDER: list[str] = []
_CAP = 32
STAGES = (
    ("outline", "Outline"),
    ("verify", "Data Verify"),
    ("render", "Slide Render"),
)


def pack_answers(
    answers: list[dict[str, Any]],
    *,
    action_cards: list[dict[str, Any]] | None = None,
    forecast_summary: Any = None,
) -> list[dict[str, Any]]:
    """Map caller seeds into the Create docs answer shape. Cap 12."""
    packed: list[dict[str, Any]] = []
    for item in answers:
        if not isinstance(item, dict):
            continue
        packed.append(_answer(item))
        if len(packed) >= 11:
            break
    extra_text = _extra_text(action_cards, forecast_summary)
    if extra_text:
        packed.append(
            {
                "question": "What should I do next?",
                "text": extra_text,
                "sql": "",
                "sources": [],
                "as_of": "",
                "space_id": None,
                "rows": [],
            }
        )
    return packed[:12]


def start_board_deck(
    answers: list[dict[str, Any]],
    *,
    style: dict[str, Any] | None = None,
    action_cards: list[dict[str, Any]] | None = None,
    forecast_summary: Any = None,  # noqa: ARG001 — client summary is not evidence
    transport: Transport | None = None,
    generate: bool = True,
    api_key: str = "",
    run_sql: Callable[..., dict[str, Any]] | None = None,
    space_id: str = "",
    maker: str = "",
) -> dict[str, Any]:
    """Plan, verify executed rows, optionally generate, then store PPTX / PDF / Web."""
    from create_docs.harness import new_run, produce, public_view

    from dms_core.ov_chat import direct_enabled
    from dms_core.studio_workflows.bind import verify_deck_payload

    del forecast_summary
    stages = [{"id": key, "label": label, "status": "pending"} for key, label in STAGES]
    stages[0]["status"] = "running"
    if not answers:
        stages[0]["status"] = "failed"
        raise ValueError("no_answers")
    stages[0]["status"] = "done"
    stages[1]["status"] = "running"
    checked = verify_deck_payload(
        answers,
        action_cards or [],
        run_sql=run_sql,
        space_id=space_id,
    )
    if not checked["ok"]:
        stages[1]["status"] = "failed"
        raise ValueError(str(checked["reason"] or "data_verify_failed"))
    stages[1]["status"] = "done"
    packed = pack_answers(
        checked["answers"],
        action_cards=checked["cards"],
        forecast_summary=None,
    )
    if not packed:
        raise ValueError("no_answers")
    sent_style = {"kind": "slides", "template": "plain", **(style or {})}
    sent_style["kind"] = "slides"
    run = new_run(packed, sent_style)
    view: dict[str, Any]
    key = (api_key or "").strip()
    if generate:
        if not key and not direct_enabled():
            raise ValueError("ov_api_key_required")
        stages[2]["status"] = "running"
        view = produce(
            run,
            api_key=key,
            transport=transport or default_transport,
        )
        stages[2]["status"] = "done" if not view.get("stopped") else "failed"
    else:
        view = public_view(run)
        stages[2]["status"] = "pending"
    files = _render_files(view, checked["cards"])
    stored = {
        "run_id": str(view.get("run_id") or run["run_id"] or uuid.uuid4().hex),
        "view": view,
        "stages": stages,
        "files": files,
        "space_id": space_id,
        "maker": maker,
    }
    _save(stored)
    return public_deck(stored)


def public_deck(stored: dict[str, Any]) -> dict[str, Any]:
    run_id = str(stored["run_id"])
    view = stored.get("view") or {}
    files = stored.get("files") or {}
    artifacts = [
        {
            "kind": kind,
            "label": label,
            "href": f"/api/v1/studio/workflows/decks/{run_id}/{kind}",
        }
        for kind, label in (("pptx", "PPTX"), ("pdf", "PDF"), ("web", "Web"))
        if kind in files
    ]
    return {
        "run_id": run_id,
        "stages": stored.get("stages") or [],
        "generated": bool(view.get("generated")),
        "stopped": view.get("stopped"),
        "sections": view.get("sections") or [],
        "spend": view.get("spend") or {},
        "artifacts": artifacts,
        "versions": view.get("versions") or [],
    }


def load_deck(run_id: str) -> dict[str, Any] | None:
    with _LOCK:
        stored = _RUNS.get(run_id)
    return stored if stored is not None else draft_files.load("decks", run_id)


def read_file(run_id: str, kind: str) -> tuple[bytes, str, str] | None:
    stored = load_deck(run_id)
    if stored is None:
        return None
    blob = (stored.get("files") or {}).get(kind)
    if not isinstance(blob, dict):
        return None
    data = blob.get("bytes")
    if not isinstance(data, (bytes, bytearray)):
        return None
    return bytes(data), str(blob.get("media") or "application/octet-stream"), str(
        blob.get("filename") or f"deck.{kind}"
    )


def default_transport(body: dict[str, Any], api_key: str) -> Any:
    """Reuse the shared chat hop. ``DMS_LLM_DIRECT=1`` skips OpenVault."""
    from dms_core.ov_chat import Egress, Sends, post_chat

    role = str(body.get("role") or "generate")
    return post_chat(
        body,
        egress=Egress(
            role=role,
            sends=frozenset({Sends.QUESTION, Sends.ROWS, Sends.DOCS}),
        ),
        api_key=api_key,
    )


def _answer(item: dict[str, Any]) -> dict[str, Any]:
    raw_rows = item.get("rows")
    rows: list[Any] = raw_rows if isinstance(raw_rows, list) else []
    raw_sources = item.get("sources")
    sources: list[Any] = raw_sources if isinstance(raw_sources, list) else []
    return {
        "question": str(item.get("question") or "")[:2000],
        "text": str(item.get("text") or "")[:8000],
        "sql": str(item.get("sql") or item.get("sql_used") or "")[:8000],
        "sources": [str(src) for src in sources[:12]],
        "as_of": str(item.get("as_of") or "")[:40],
        "space_id": item.get("space_id"),
        "rows": [row for row in rows[:40] if isinstance(row, dict)],
    }


def _extra_text(cards: list[dict[str, Any]] | None, forecast_summary: Any) -> str:
    bits: list[str] = []
    if forecast_summary:
        bits.append("Forecast summary:")
        bits.append(str(forecast_summary)[:4000])
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        title = str(card.get("title") or "").strip()
        summary = str(card.get("summary") or "").strip()
        if title or summary:
            bits.append(f"{title}: {summary}".strip())
    return "\n".join(bits)[:8000]


def _render_files(view: dict[str, Any], cards: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    document = _document(view, cards)
    theme = load_theme()
    files: dict[str, dict[str, Any]] = {}
    try:
        pptx, media, name = render_document(document, theme, "pptx")
        files["pptx"] = {"bytes": pptx, "media": media, "filename": name}
    except Exception:  # noqa: BLE001 — still return HTML/PDF
        pass
    try:
        html, media, name = render_document(document, theme, "html")
        files["web"] = {"bytes": html, "media": media, "filename": name}
    except Exception:  # noqa: BLE001
        html = _fallback_html(document)
        files["web"] = {
            "bytes": html,
            "media": "text/html; charset=utf-8",
            "filename": "board-deck.html",
        }
    try:
        files["pdf"] = {
            "bytes": _pdf_bytes(document),
            "media": "application/pdf",
            "filename": "board-deck.pdf",
        }
    except Exception:  # noqa: BLE001
        pass
    return files


def _document(view: dict[str, Any], cards: list[dict[str, Any]]) -> dict[str, Any]:
    title = "Board deck"
    versions = view.get("versions") or []
    latest = versions[-1]["artifact"] if versions else None
    if isinstance(latest, dict) and str(latest.get("title") or "").strip():
        title = str(latest["title"]).strip()[:160]
    blocks: list[dict[str, Any]] = [{"type": "section", "title": title, "kicker": "Verified"}]
    parts = latest.get("parts") if isinstance(latest, dict) else None
    if isinstance(parts, list):
        for part in parts:
            if not isinstance(part, dict):
                continue
            heading = str(part.get("title") or "").strip()
            body = str(part.get("body") or "").strip()
            if heading:
                blocks.append({"type": "section", "title": heading[:200]})
            if body:
                blocks.append({"type": "quote", "text": body[:2000]})
    for card in cards:
        heading = str(card.get("title") or "").strip()
        body = str(card.get("summary") or "").strip()
        if heading:
            blocks.append({"type": "section", "title": heading[:200]})
        if body:
            blocks.append({"type": "quote", "text": body[:2000]})
    if len(blocks) < 2:
        blocks.append({"type": "quote", "text": "Ask a verified question, then build the deck."})
    return {"title": title, "blocks": blocks[:40]}


def _fallback_html(document: dict[str, Any]) -> bytes:
    title = str(document.get("title") or "Board deck")
    parts = ["<!doctype html><html><head><meta charset='utf-8'>", f"<title>{_esc(title)}</title>"]
    parts.append("</head><body>")
    parts.append(f"<h1>{_esc(title)}</h1>")
    for block in document.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "section":
            parts.append(f"<h2>{_esc(block.get('title'))}</h2>")
        elif block.get("type") == "quote":
            parts.append(f"<p>{_esc(block.get('text'))}</p>")
    parts.append("</body></html>")
    return "".join(parts).encode("utf-8")


def _esc(value: Any) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _pdf_bytes(document: dict[str, Any]) -> bytes:
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    page = landscape(A4)
    c = canvas.Canvas(buf, pagesize=page)
    width, height = page
    y = height - 48
    c.setFont("Helvetica-Bold", 18)
    c.drawString(40, y, str(document.get("title") or "Board deck")[:90])
    y -= 28
    c.setFont("Helvetica", 11)
    for block in document.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        if y < 64:
            c.showPage()
            c.setFont("Helvetica", 11)
            y = height - 48
        if block.get("type") == "section":
            c.setFont("Helvetica-Bold", 13)
            c.drawString(40, y, str(block.get("title") or "")[:90])
            y -= 20
            c.setFont("Helvetica", 11)
        elif block.get("type") == "quote":
            for line in _wrap(str(block.get("text") or ""), 96):
                if y < 64:
                    c.showPage()
                    c.setFont("Helvetica", 11)
                    y = height - 48
                c.drawString(40, y, line)
                y -= 16
            y -= 8
    c.save()
    return buf.getvalue()


def _wrap(text: str, width: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        if len(trial) <= width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines[:80]


def _save(stored: dict[str, Any]) -> None:
    with _LOCK:
        run_id = str(stored["run_id"])
        if run_id not in _RUNS:
            _ORDER.append(run_id)
        _RUNS[run_id] = stored
        while len(_ORDER) > _CAP:
            _RUNS.pop(_ORDER.pop(0), None)
    draft_files.save("decks", run_id, stored)
