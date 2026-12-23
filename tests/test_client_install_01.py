"""CLIENT-INSTALL-01: defects found installing DMS on a clean client machine."""

from __future__ import annotations

import argparse
import io
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_KEY = "ov_" + "clientinstall0123456789"


def _access_line(monkeypatch, path: str) -> str:
    """One uvicorn access record through uvicorn's own formatter, harness on."""
    from dms_core.harness_sec import install_redaction
    from uvicorn.logging import AccessFormatter

    monkeypatch.setenv("DMS_HARNESS_SEC", "1")
    install_redaction()
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s"))
    errors: list[str] = []
    monkeypatch.setattr(
        handler, "handleError", lambda record: errors.append(repr(sys.exc_info()[1]))
    )
    logger = logging.getLogger("uvicorn.access")
    logger.addHandler(handler)
    monkeypatch.setattr(logger, "level", logging.INFO)
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "disabled", False)
    try:
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:1", "GET", path, "1.1", 200)
    finally:
        logger.removeHandler(handler)
    assert errors == []
    return out.getvalue()


def test_harness_flag_keeps_the_access_log(monkeypatch) -> None:
    assert "GET /health HTTP/1.1 200" in _access_line(monkeypatch, "/health")


def test_harness_flag_still_redacts_the_access_log(monkeypatch) -> None:
    line = _access_line(monkeypatch, f"/health?key={_KEY}")
    assert _KEY not in line
    assert "/health?key=[redacted] HTTP/1.1 200" in line


def test_fde_sqlite_load_creates_out_dir(tmp_path) -> None:
    sys.path[:0] = [str(ROOT / "scripts" / "verify"), str(ROOT / "tests" / "fde_scenarios")]
    import fde_scenarios
    import scenarios

    out = tmp_path / "not" / "yet"
    args = argparse.Namespace(out_dir=str(out))
    assert fde_scenarios.load_dataset("sqlite", scenarios.build("hr"), "fde_hr", args)
    assert (out / "fde_hr.sqlite").is_file()
