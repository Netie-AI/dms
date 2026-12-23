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


def _installer():
    import importlib.util

    path = ROOT / "scripts" / "install" / "netie.py"
    spec = importlib.util.spec_from_file_location("netie_install", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_shipped_units_run_one_openvault_cortex_can_verify_against() -> None:
    """Cortex refuses :5000 for key verify; every write needs that verify."""
    import re

    ov = (ROOT / "deploy/systemd/bin/start-openvault.sh").read_text(encoding="utf-8")
    cortex = (ROOT / "deploy/systemd/bin/start-cortex.sh").read_text(encoding="utf-8")
    port = re.search(r"openmw console --host 127\.0\.0\.1 --port (\d+)", ov).group(1)
    assert port != "5000"
    url = f"http://127.0.0.1:{port}"
    assert f"export OPENVAULT_BASE_URL={url}\n" in cortex
    assert f'export CORTEX_OV_VERIFY_URL="${{CORTEX_OV_VERIFY_URL:-{url}}}"\n' in cortex


def test_installer_never_offers_the_refused_port() -> None:
    netie = _installer()
    assert netie.DEFAULT_PORTS["openvault"] != netie.REFUSED_OV_PORT


def test_installer_secrets_are_private_and_stable(tmp_path) -> None:
    netie = _installer()
    path = tmp_path / "secret"
    first = netie.secret_file(path, lambda: "one")
    assert netie.secret_file(path, lambda: "two") == first == "one"
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o777 == 0o600


def test_uninstall_refuses_a_folder_it_did_not_make(tmp_path, capsys) -> None:
    netie = _installer()
    (tmp_path / "keep.txt").write_text("mine", encoding="utf-8")
    assert netie.main(["--data", str(tmp_path), "uninstall", "--yes"]) == 1
    assert (tmp_path / "keep.txt").is_file()


def test_openvault_hint_names_no_windows_path_off_windows(monkeypatch) -> None:
    from dms_api.routes import health

    monkeypatch.setattr(health, "_on_windows", lambda: False)
    hint = health._openvault_start_hint("http://127.0.0.1:5080", None)
    assert "D:" not in hint and ".ps1" not in hint and "\\" not in hint
    assert "http://127.0.0.1:5080" in hint and "netie.py start" in hint
    monkeypatch.setattr(health, "_on_windows", lambda: True)
    assert "Start-OpenVaultDemo.ps1" in health._openvault_start_hint("http://127.0.0.1:5000", None)


def test_installer_writes_the_users_file_before_the_api_is_imported(tmp_path, monkeypatch) -> None:
    netie = _installer()
    inst = netie.Install(tmp_path)
    order: list[str] = []
    for name in ("make_admin", "start_postgres", "prepare_database", "start_openvault"):
        monkeypatch.setattr(inst, name, lambda name=name: order.append(name))
    for name in ("mint_keys", "start_cortex", "start_dms"):
        monkeypatch.setattr(inst, name, lambda: None)
    monkeypatch.setattr(inst, "vault_state", lambda: "open")
    assert inst.bring_up()
    assert order.index("make_admin") < order.index("prepare_database")
