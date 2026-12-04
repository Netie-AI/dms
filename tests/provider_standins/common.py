"""Shared wire helpers for the two local Anthropic stand-ins (test-only, never shipped).

PROVIDER stand-ins for the NETIE_PROVIDER seam in OpenVault's Anthropic adapter:

* ``mock_anthropic.py``      NETIE_PROVIDER=mock        replays fixtures, rung 2
* ``claude_cli_messages.py`` NETIE_PROVIDER=claude-cli  ``claude -p`` on the plan login, rung 3

Both speak the Anthropic Messages wire (``POST /v1/messages``, ``GET /v1/models``,
``anthropic-version: 2023-06-01``, SSE when ``stream`` is true) and stamp every
response with ``x-netie-provider``. Both refuse to bind anything but loopback.
This directory sits under ``tests/``: no DMS image or wheel copies it
(``tests/test_provider_standins_never_ship.py`` holds that).

Fixture layout, ``tests/fixtures/provider/<scenario>/``:

* ``scenario.json``  ``{"scenario", "label": "SIMULATED" | "VERIFIED-CLI",
  "checked_against", "description", "calls"}``
* ``NN.req.json``    ``{"method", "path", "headers", "body"}``. A key is never stored:
  ``x-api-key`` holds the placeholder ``<TEST_KEY>`` or ``<WRONG_KEY>``.
* ``NN.resp.json``   JSON reply ``{"status", "headers", "body"}`` or a stream
  ``{"status", "headers", "sse": [{"event", "data"}], "cut_after": int | null}``.
  ``cut_after: k`` closes the socket after k events (no ``message_stop``).
"""

from __future__ import annotations

import ipaddress
import json
import socket
from collections.abc import Iterable
from typing import Any

PROVIDER_HEADER = "x-netie-provider"
ANTHROPIC_VERSION = "2023-06-01"
MESSAGES_PATH = "/v1/messages"
MODELS_PATH = "/v1/models"

# The one key the mock accepts. Clearly fake, shaped like an Anthropic key so
# OpenVault's key-shape checks pass. It is not a secret and never reaches Anthropic.
MOCK_TEST_KEY = "sk-ant-api03-netie-mock-only-NOT-A-REAL-KEY-0000000000000000"
KEY_PLACEHOLDERS = {"<TEST_KEY>", "<WRONG_KEY>"}

# Anthropic error ``type`` per HTTP status, as the Messages API documents them.
ERROR_TYPES: dict[int, str] = {
    400: "invalid_request_error",
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
    500: "api_error",
    529: "overloaded_error",
}


class NonLoopbackBind(SystemExit):
    """Raised at startup when the bind host is not loopback. Exit code 2, even uncaught."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
        self.code = 2

    def __str__(self) -> str:
        return self.message


def require_loopback(host: str) -> None:
    """Refuse any bind that is not loopback.

    Resolves ``host`` and checks every address it yields, so ``localhost`` passes,
    and ``0.0.0.0``, ``::``, a LAN address or a name that resolves off-box fails.
    A deny-list of wildcard strings would miss a LAN IP; this does not.
    """
    if not host:
        raise NonLoopbackBind("refusing to start: empty bind host (would bind every interface)")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise NonLoopbackBind(
            f"refusing to start: cannot resolve bind host {host!r}: {exc}"
        ) from exc
    addrs = {info[4][0] for info in infos}
    bad = sorted(a for a in addrs if not ipaddress.ip_address(a.split("%")[0]).is_loopback)
    if not addrs or bad:
        raise NonLoopbackBind(
            f"refusing to start: bind host {host!r} resolves to non-loopback {bad or 'nothing'}; "
            "the stand-ins serve this machine only"
        )


def error_body(status: int, message: str, request_id: str) -> dict[str, Any]:
    """An Anthropic error envelope: ``{"type": "error", "error": {...}, "request_id"}``."""
    return {
        "type": "error",
        "error": {"type": ERROR_TYPES.get(status, "api_error"), "message": message},
        "request_id": request_id,
    }


def sse_events_from_message(message: dict[str, Any], *, chunk: int = 24) -> list[dict[str, Any]]:
    """The standard Messages stream for a complete ``Message``.

    message_start (empty content, output_tokens 0), then per content block a
    content_block_start / content_block_delta... / content_block_stop, then
    message_delta (stop_reason, output usage) and message_stop. Text is split
    into ``chunk``-character deltas; tool_use input is sent as one
    ``input_json_delta``.
    """
    usage = dict(message.get("usage") or {})
    start = dict(message)
    start["content"] = []
    start["stop_reason"] = None
    start["stop_sequence"] = None
    start["usage"] = {
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": 0,
    }
    events: list[dict[str, Any]] = [
        {"event": "message_start", "data": {"type": "message_start", "message": start}}
    ]
    for index, block in enumerate(message.get("content") or []):
        kind = block.get("type")
        if kind == "text":
            events.append({
                "event": "content_block_start",
                "data": {"type": "content_block_start", "index": index,
                         "content_block": {"type": "text", "text": ""}},
            })
            text = str(block.get("text") or "")
            for pos in range(0, len(text), chunk) or [0]:
                events.append({
                    "event": "content_block_delta",
                    "data": {"type": "content_block_delta", "index": index,
                             "delta": {"type": "text_delta", "text": text[pos:pos + chunk]}},
                })
        elif kind == "tool_use":
            events.append({
                "event": "content_block_start",
                "data": {"type": "content_block_start", "index": index,
                         "content_block": {"type": "tool_use", "id": block.get("id"),
                                           "name": block.get("name"), "input": {}}},
            })
            events.append({
                "event": "content_block_delta",
                "data": {"type": "content_block_delta", "index": index,
                         "delta": {"type": "input_json_delta",
                                   "partial_json": json.dumps(block.get("input") or {})}},
            })
        else:
            continue
        events.append(
            {"event": "content_block_stop", "data": {"type": "content_block_stop", "index": index}}
        )
    events.append({
        "event": "message_delta",
        "data": {"type": "message_delta",
                 "delta": {"stop_reason": message.get("stop_reason"),
                           "stop_sequence": message.get("stop_sequence")},
                 "usage": {"output_tokens": int(usage.get("output_tokens") or 0)}},
    })
    events.append({"event": "message_stop", "data": {"type": "message_stop"}})
    return events


def encode_sse(events: Iterable[dict[str, Any]]) -> Iterable[bytes]:
    """One ``event: X\\ndata: {json}\\n\\n`` frame per event."""
    for ev in events:
        data = json.dumps(ev["data"], separators=(",", ":"))
        yield f"event: {ev['event']}\ndata: {data}\n\n".encode()


def redact_headers(headers: Any) -> dict[str, str]:
    """Request headers for a log or fixture, with the key replaced by a placeholder."""
    out: dict[str, str] = {}
    for name, value in dict(headers).items():
        low = name.lower()
        if low in ("x-api-key", "authorization"):
            ok = value in (MOCK_TEST_KEY, f"Bearer {MOCK_TEST_KEY}")
            out[low] = "<TEST_KEY>" if ok else "<WRONG_KEY>"
        elif low in ("anthropic-version", "content-type", "anthropic-beta", "accept"):
            out[low] = value
    return out
