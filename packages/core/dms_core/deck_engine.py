"""Deck engine client (CREATE-DECK-ENGINE-01).

``DMS_CREATE_DECK_ENGINE`` is on only when it is exactly the digit 1 and ``DECK_ENGINE_URL`` is set.
A padded 1 stays off.
Off, Create renders with ``create_files.render_artifact`` exactly as before.

The deck engine is a separate HTTP service. DMS never imports it. It holds no keys and calls no
model. It serves four routes this client uses: ``GET /skills`` (the director skill pack the model
reads), ``POST /compose`` (governed evidence laid out with no model), ``POST /check`` (browser
measured governance), ``POST /render`` (native pptx or docx, pdf, png).

Swap scenario: any renderer that serves the same four routes replaces the engine by changing
``DECK_ENGINE_URL``. Turning the flag off swaps back to the built-in renderer.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any

import httpx

FLAG = "DMS_CREATE_DECK_ENGINE"
URL_ENV = "DECK_ENGINE_URL"
_TIMEOUT_S = 240.0
_SKILLS_TTL_S = 300.0
_KINDS = frozenset({"deck", "doc"})
_FORMATS = frozenset({"pptx", "docx", "pdf", "png", "html", "zip"})
# Tests bind an ``httpx.MockTransport`` or ``httpx.ASGITransport`` here.
# Production leaves it None. ASGI is wrapped for the sync Client below.
_TRANSPORT: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None
_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_CACHE_LOCK = threading.Lock()


class DeckEngineError(RuntimeError):
    """The engine refused or was unreachable. ``errors`` are the engine's own words."""

    def __init__(self, code: str, errors: list[str] | None = None) -> None:
        self.code = code
        self.errors = list(errors or [])
        super().__init__(code)


def deck_engine_enabled() -> bool:
    """True only when the flag is exactly the digit 1 and a URL is set. A padded 1 stays off."""
    return os.environ.get(FLAG, "") == "1" and bool(engine_url())


def engine_url() -> str:
    return os.environ.get(URL_ENV, "").strip().rstrip("/")


def fetch_skills(kind: str) -> dict[str, Any]:
    """The engine's skill pack for ``deck`` or ``doc``. Cached for five minutes per URL."""
    if kind not in _KINDS:
        raise DeckEngineError("kind_unknown")
    key = (engine_url(), kind)
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and now - hit[0] < _SKILLS_TTL_S:
            return hit[1]
    body = _json("GET", "/skills", params={"kind": kind})
    if not isinstance(body.get("prompt"), str) or not isinstance(body.get("version"), str):
        raise DeckEngineError("skills_unreadable")
    with _CACHE_LOCK:
        _CACHE[key] = (now, body)
    return body


def compose(evidence: dict[str, Any]) -> dict[str, Any]:
    """``{spec, notes}``: the engine lays the evidence out. Numbers are copied, never made."""
    body = _json("POST", "/compose", json={"evidence": evidence})
    if not isinstance(body.get("spec"), dict):
        raise DeckEngineError("compose_unreadable")
    return body


def check(spec: dict[str, Any]) -> dict[str, Any]:
    """Governance report. ``fails > 0`` means the spec must not ship."""
    body = _json("POST", "/check", json={"spec": spec})
    if not isinstance(body.get("fails"), int):
        raise DeckEngineError("check_unreadable")
    return body


def preview(spec: dict[str, Any], *, width: int = 1600) -> tuple[dict[str, Any], list[str]]:
    """``(report, slides)``: the governance report and one JPEG data URL per slide, in order."""
    body = _json("POST", "/preview", json={"spec": spec, "width": width})
    report, images = body.get("report"), body.get("images")
    if not isinstance(report, dict) or not isinstance(report.get("fails"), int):
        raise DeckEngineError("preview_unreadable")
    if not isinstance(images, dict) or not images:
        raise DeckEngineError("preview_unreadable")
    return report, [str(images[key]) for key in sorted(images, key=int)]


def render(spec: dict[str, Any], fmt: str) -> tuple[bytes, dict[str, str]]:
    """File bytes plus the engine's X-Deck-* headers. ``strict`` so a failing spec never renders."""
    if fmt not in _FORMATS:
        raise DeckEngineError("format_unknown")
    response = _send("POST", "/render", json={"spec": spec, "format": fmt, "strict": True})
    headers = {
        name: response.headers[name]
        for name in ("x-deck-score", "x-deck-fails", "x-deck-warns", "x-deck-fallbacks")
        if name in response.headers
    }
    return response.content, headers


def _json(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
    response = _send(method, path, **kwargs)
    try:
        body = response.json()
    except ValueError:
        raise DeckEngineError("engine_unreadable") from None
    if not isinstance(body, dict):
        raise DeckEngineError("engine_unreadable")
    return body


def _send(method: str, path: str, **kwargs: Any) -> httpx.Response:
    base = engine_url()
    if not base:
        raise DeckEngineError("engine_url_missing")
    try:
        with httpx.Client(base_url=base, timeout=_TIMEOUT_S, transport=_sync_transport()) as client:
            response = client.request(method, path, **kwargs)
    except httpx.HTTPError:
        raise DeckEngineError("engine_unreachable") from None
    if response.status_code == 422:
        raise DeckEngineError(_refusal_code(response), _refusal_errors(response))
    if response.status_code >= 400:
        raise DeckEngineError(f"engine_http_{response.status_code}")
    return response


def _sync_transport() -> httpx.BaseTransport | None:
    """``MockTransport`` is already sync. ``ASGITransport`` is run on this thread."""
    transport = _TRANSPORT
    if transport is None or isinstance(transport, httpx.BaseTransport):
        return transport
    return _SyncASGI(transport)


class _SyncASGI(httpx.BaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        import asyncio

        async def _call() -> httpx.Response:
            response = await self._inner.handle_async_request(request)
            body = await response.aread()
            return httpx.Response(
                status_code=response.status_code,
                headers=response.headers,
                content=body,
                request=request,
            )

        return asyncio.run(_call())


def _refusal_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "engine_refused"
    kind = body.get("error") if isinstance(body, dict) else None
    return f"engine_{kind}" if kind in {"spec", "governance", "evidence"} else "engine_refused"


def _refusal_errors(response: httpx.Response) -> list[str]:
    try:
        body = response.json()
    except ValueError:
        return []
    if not isinstance(body, dict):
        return []
    errors = body.get("errors")
    if isinstance(errors, list):
        return [str(item)[:300] for item in errors[:12]]
    report = body.get("report")
    if isinstance(report, dict) and isinstance(report.get("repair"), list):
        return [str(item)[:300] for item in report["repair"][:12]]
    return []
