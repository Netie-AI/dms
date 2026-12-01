"""Every OpenVault path DMS calls exists in OpenVault (F-TBD-73).

DMS cannot import OpenVault, so ``tests/fixtures/openvault_routes.json`` holds
the OV routes DMS calls, read from a named OV commit. Each case below takes the
path from DMS's own code (a constant, a URL builder, a real request, or the
f-string that builds it) and asserts OV serves it.

A path OV does not serve is a strict xfail. When either side changes, the
xfail passes, strict turns that into a failure, and someone must decide.
Narrow on purpose: this is not a general OpenVault contract framework.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from dms_core.harness_sec import reset_for_tests

_ROOT = Path(__file__).resolve().parents[1]
_FIXTURE = _ROOT / "tests" / "fixtures" / "openvault_routes.json"
_OV = "http://ov.test"
_RealClient = httpx.Client


def _routes() -> list[tuple[str, re.Pattern[str]]]:
    data = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    out: list[tuple[str, re.Pattern[str]]] = []
    for row in data["routes"]:
        method, template = row.split(" ", 1)
        pattern = re.sub(r"\\\{[^/]+?\\\}", "[^/]+", re.escape(template))
        out.append((method, re.compile(pattern)))
    return out


def _served(method: str | None, path: str) -> bool:
    return any(
        (method is None or method == m) and rx.fullmatch(path) for m, rx in _routes()
    )


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("OPENVAULT_URL", _OV)
    reset_for_tests()
    yield
    reset_for_tests()


def test_fixture_names_its_openvault_commit() -> None:
    data = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    assert re.fullmatch(r"[0-9a-f]{40}", data["commit"])
    assert data["source"] == "Netie-AI/OpenVault"
    assert data["routes"]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "F-TBD-73 / founder F23: OpenVault has no /v1/tenants/{t}/budget; "
        "decide OV route vs dropping the DMS pre-check"
    ),
)
def test_budget_probe_route_is_served_by_openvault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real probe's request, captured, not a string copied from it."""
    monkeypatch.setenv("DMS_OV_SERVICE_TOKEN", "contract-probe-token-0001")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"remaining": 1})

    def make(*args: object, **kwargs: object) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _RealClient(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", make)
    from cortex_client.harness_budget import ov_remaining

    ov_remaining("acme", 1)
    assert len(seen) == 1
    assert _served(seen[0].method, seen[0].url.path)


def test_chat_completions_is_served_by_openvault() -> None:
    from cortex_client.strict_pin import _CHAT_PATH
    from dms_core.ov_chat import CHAT_PATH

    assert _served("POST", _CHAT_PATH)
    assert _served("POST", CHAT_PATH)


def test_freeroute_catalog_is_served_by_openvault() -> None:
    from dms_core.freeroute import catalog_paths

    paths = catalog_paths()
    assert paths
    missing = [p for p in paths if not _served("GET", p)]
    assert missing == []


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Unrouted finding: OpenVault has no /v1/web-insight at 1139743e; "
        "the DMS web insight skill calls it"
    ),
)
def test_web_insight_fetch_is_served_by_openvault() -> None:
    from dms_core.skills.web_insight import fetch_url

    assert _served("POST", urlsplit(fetch_url()).path)


_FSTRING = re.compile(r"\{[A-Za-z_.]*openvault_url[^}]*\}(/[A-Za-z0-9_/{}.-]+)")


def _fstring_paths() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for base in ("packages", "apps"):
        for path in sorted((_ROOT / base).rglob("*.py")):
            if "generated" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for match in _FSTRING.finditer(text):
                out.append((path.relative_to(_ROOT).as_posix(), match.group(1)))
    return out


def test_fstring_scan_finds_the_known_openvault_calls() -> None:
    found = {p for _f, p in _fstring_paths()}
    assert {"/keys/intermediate", "/keys/services", "/api/keys/{key_id}/secret"} <= found


@pytest.mark.parametrize(("where", "path"), _fstring_paths())
def test_openvault_url_fstring_path_is_served(where: str, path: str) -> None:
    assert _served(None, path), f"{where} calls {path}; OpenVault does not serve it"
