"""CLIENT-INSTALL-01: defects found installing DMS on a clean client machine."""

from __future__ import annotations

import argparse
import io
import logging
import sys
from pathlib import Path

import pytest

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
    for name in ("mint_keys", "start_cortex", "start_dms", "start_studio"):
        monkeypatch.setattr(inst, name, lambda: None)
    monkeypatch.setattr(inst, "vault_state", lambda: "open")
    assert inst.bring_up()
    assert order.index("make_admin") < order.index("prepare_database")


def test_compose_points_at_a_port_cortex_accepts() -> None:
    text = (ROOT / "deploy" / "compose" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "host.docker.internal:5000" not in text
    assert text.count("OPENVAULT_URL:-http://host.docker.internal:5080}") == 2


def _installed(tmp_path, monkeypatch, *, running: bool, taken: bool, vault: str, keys: list):
    netie = _installer()
    inst = netie.Install(tmp_path)
    inst.cfg = {
        "ports": dict(netie.DEFAULT_PORTS),
        "openvault_dir": str(tmp_path / "ov"),
        "tenant_id": "acme",
    }
    monkeypatch.setattr(inst, "alive", lambda name: 1 if running else None)
    monkeypatch.setattr(netie, "port_busy", lambda port: running or taken)
    monkeypatch.setattr(inst, "vault_state", lambda: vault)
    monkeypatch.setattr(inst, "vault", lambda *a, **k: {"keys": keys})
    netie.write_private(tmp_path / "dms_cortex_api_key", "ov_x")
    inst.secrets = tmp_path
    return netie, inst


def test_installer_starts_studio_and_mints_the_dms_bearer(tmp_path, monkeypatch) -> None:
    netie = _installer()
    inst = netie.Install(tmp_path)
    inst.secrets = tmp_path
    minted: list = []
    monkeypatch.setattr(
        inst, "vault", lambda m, p, body=None, extra=None: minted.append(body) or {"token": "t"}
    )
    inst.mint_keys()
    assert {"service_id": "dms"} in minted
    assert (tmp_path / "dms_ov_service_token").is_file()
    started: list = []
    for name in (
        "make_admin", "start_postgres", "prepare_database", "start_openvault",
        "mint_keys", "start_cortex", "start_dms", "start_studio",
    ):  # fmt: skip
        monkeypatch.setattr(inst, name, lambda n=name: started.append(n))
    monkeypatch.setattr(inst, "vault_state", lambda: "open")
    assert inst.bring_up() is True
    assert started[-2:] == ["start_dms", "start_studio"]


def test_doctor_names_a_sealed_vault(tmp_path, monkeypatch, capsys) -> None:
    _, inst = _installed(tmp_path, monkeypatch, running=True, taken=False, vault="sealed", keys=[])
    assert inst.doctor() is False
    assert "The vault is sealed (locked)" in capsys.readouterr().out


def test_doctor_names_a_missing_provider_key(tmp_path, monkeypatch, capsys) -> None:
    _, inst = _installed(tmp_path, monkeypatch, running=True, taken=False, vault="open", keys=[])
    assert inst.doctor() is False
    out = capsys.readouterr().out
    assert "No model provider key is saved" in out
    assert "add_key.py --api http://127.0.0.1:5080" in out


def test_doctor_names_a_model_that_does_not_answer(tmp_path, monkeypatch, capsys) -> None:
    netie, inst = _installed(
        tmp_path, monkeypatch, running=True, taken=False, vault="open", keys=[{"id": "k"}]
    )
    monkeypatch.setattr(netie, "call", lambda *a, **k: (502, {}))
    assert inst.doctor() is False
    assert "No AI answer" in capsys.readouterr().out


def test_doctor_names_a_taken_port(tmp_path, monkeypatch, capsys) -> None:
    _, inst = _installed(tmp_path, monkeypatch, running=False, taken=True, vault="open", keys=[])
    assert inst.doctor() is False
    assert "Port 5080 is taken by another program" in capsys.readouterr().out


def test_installer_keeps_result_files_in_its_own_folder(tmp_path) -> None:
    netie = _installer()
    inst = netie.Install(tmp_path)
    inst.cfg = {"ports": dict(netie.DEFAULT_PORTS), "tenant_id": "t", "steward_id": "s"}
    inst.secrets = tmp_path
    netie.write_private(tmp_path / "db_password", "x")
    assert inst.dms_env()["DMS_RESULT_STORE"] == str(tmp_path / "results")


def test_installer_pins_cortex_and_openvault_to_commits() -> None:
    netie = _installer()
    assert set(netie.REPO_REFS) == set(netie.REPOS)
    for ref in netie.REPO_REFS.values():
        assert len(ref) == 40 and set(ref) <= set("0123456789abcdef")


def test_studio_source_digest_moves_when_a_file_changes(tmp_path) -> None:
    netie = _installer()
    (tmp_path / "a.ts").write_text("1")
    before = netie.tree_digest(tmp_path)
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x").write_text("x")
    assert netie.tree_digest(tmp_path) == before
    (tmp_path / "a.ts").write_text("2")
    assert netie.tree_digest(tmp_path) != before


def test_backup_then_restore_brings_state_back(tmp_path, monkeypatch) -> None:
    netie = _installer()
    inst = netie.Install(tmp_path / "one")
    cortex = inst.data / "src" / "cortex"
    for path, text in (
        (inst.data / netie.MARKER, ""),
        (inst.data / "secrets" / "db_password", "x"),
        (inst.data / "pgdata" / "PG_VERSION", "16"),
        (inst.data / "warehouse" / "dms.duckdb", "w"),
        (cortex / "packs" / "data" / "dms_ops.db", "state"),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    inst.cfg = {"cortex_dir": str(cortex), "tenant_id": "t"}
    inst.save()
    monkeypatch.setattr(inst, "stop", lambda: None)
    netie.backup(inst, tmp_path / "b.tar.gz")
    assert (tmp_path / "b.tar.gz").stat().st_mode & 0o777 == 0o600
    other = netie.Install(tmp_path / "two")
    netie.restore(other, tmp_path / "b.tar.gz")
    again = netie.Install(tmp_path / "two")
    assert again.cfg == {"tenant_id": "t"}
    assert (again.data / "warehouse" / "dms.duckdb").read_text() == "w"
    assert (again.data / "cortex-state" / "packs" / "data" / "dms_ops.db").read_text() == "state"
    with pytest.raises(netie.Stop):
        netie.restore(again, tmp_path / "b.tar.gz")


def test_upgrade_moves_an_installed_checkout_to_the_new_pin(tmp_path, monkeypatch) -> None:
    netie = _installer()
    inst = netie.Install(tmp_path)
    inst.cfg = {f"{n}_dir": str(tmp_path / "src" / n) for n in netie.REPOS}
    ran: list = []
    monkeypatch.setattr(inst, "sh", lambda cmd, log, **k: ran.append(log))
    monkeypatch.setattr(inst, "save", lambda: None)
    monkeypatch.setattr(inst, "build_studio", lambda: None)
    monkeypatch.setattr(netie, "pinned_head", lambda path: "0" * 40)
    inst.fetch_and_build({"cortex": None, "openvault": None})
    assert "checkout-cortex" in ran and "checkout-openvault" in ran
    ran.clear()
    monkeypatch.setattr(netie, "pinned_head", lambda path: netie.REPO_REFS[path.name])
    inst.fetch_and_build({"cortex": None, "openvault": None})
    assert not [log for log in ran if log.startswith(("clone", "fetch", "checkout"))]
