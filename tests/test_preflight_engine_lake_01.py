"""ASK-LAKE-IDENTITY-01 part a (F-TBD-123), test I1: DMS does not start off one named file.

PRD Amendment 2026-12-03e, section 3. Cortex executes on the file its process reads
as ``DMS_WAREHOUSE_DB`` (``cortex.env``); DMS rechecks on ``CORTEX_WAREHOUSE_DB``
(``dms.env``). ``start-dms.sh`` runs ``preflight_engine_lake.py`` before migrations
and the server, and refuses by name unless the DMS side names an existing file,
``DMS_ASK_ENGINE_LAKE=1``, and ``cortex.env`` names the same file.

The script runs as the launcher runs it: a separate process, its exit code and its
stderr. The last tests run ``start-dms.sh`` itself, rendered with a temporary prefix
and ``/etc/netie`` remapped to a temporary directory (the only text changed), with
a stub ``.venv/bin/python`` that runs the real preflights and prints a marker
instead of migrating or serving.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ops" / "preflight_engine_lake.py"
START_DMS = ROOT / "deploy" / "systemd" / "bin" / "start-dms.sh"
_ENV = ("CORTEX_WAREHOUSE_DB", "DMS_ORACLE_WAREHOUSE", "DMS_WAREHOUSE_DB", "DMS_ASK_ENGINE_LAKE")


def _clean_env(extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _ENV}
    env.update(extra)
    return env


def _run(
    tmp_path: Path, dms: dict[str, str], cortex: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    cortex_env = tmp_path / "cortex.env"
    if cortex is not None:
        cortex_env.write_text("".join(f"{k}={v}\n" for k, v in cortex.items()), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--cortex-env", str(cortex_env)],
        env=_clean_env(dms),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    path = tmp_path / "serving" / "dms_demo.duckdb"
    path.parent.mkdir()
    path.write_bytes(b"")
    return path


def _good(lake: Path) -> dict[str, str]:
    return {"CORTEX_WAREHOUSE_DB": str(lake), "DMS_ASK_ENGINE_LAKE": "1"}


def _refused(got: subprocess.CompletedProcess[str], code: str) -> None:
    assert got.returncode == 1, got
    assert f"preflight_engine_lake: {code}:" in got.stderr, got.stderr
    assert "ok" not in got.stdout


def test_i1_one_named_file_on_both_sides_passes(tmp_path: Path, lake: Path) -> None:
    got = _run(tmp_path, _good(lake), {"DMS_WAREHOUSE_DB": str(lake)})
    assert got.returncode == 0, got
    assert got.stdout.strip() == "preflight_engine_lake: ok"


def test_i1_unset_engine_refuses(tmp_path: Path, lake: Path) -> None:
    dms = {"DMS_ASK_ENGINE_LAKE": "1"}
    _refused(_run(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(lake)}), "engine_lake_not_named")


def test_i1_the_scorer_alias_names_nothing(tmp_path: Path, lake: Path) -> None:
    dms = {"DMS_ORACLE_WAREHOUSE": str(lake), "DMS_ASK_ENGINE_LAKE": "1"}
    _refused(_run(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(lake)}), "engine_lake_not_named")


def test_i1_a_path_that_is_not_a_file_refuses(tmp_path: Path, lake: Path) -> None:
    for bad in (tmp_path / "missing.duckdb", lake.parent):
        dms = {**_good(lake), "CORTEX_WAREHOUSE_DB": str(bad)}
        _refused(_run(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(bad)}), "engine_lake_missing")


@pytest.mark.parametrize("flag", [None, "0", "true", "1x"])
def test_i1_the_engine_lake_flag_must_be_exactly_1(
    tmp_path: Path, lake: Path, flag: str | None
) -> None:
    dms = {"CORTEX_WAREHOUSE_DB": str(lake)}
    if flag is not None:
        dms["DMS_ASK_ENGINE_LAKE"] = flag
    _refused(_run(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(lake)}), "engine_lake_flag_off")


def test_i1_cortex_env_without_its_serving_file_refuses(tmp_path: Path, lake: Path) -> None:
    _refused(_run(tmp_path, _good(lake), {"CORTEX_OV_VERIFY_URL": "x"}), "cortex_lake_not_named")
    _refused(_run(tmp_path, _good(lake), None), "cortex_lake_not_named")  # no cortex.env


def test_i1_two_different_files_refuse(tmp_path: Path, lake: Path) -> None:
    """The case #906 printed ok on: DMS names one file, Cortex runs on another."""
    other = tmp_path / "cortex_home" / "data" / "dms_demo.duckdb"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"")
    got = _run(tmp_path, _good(lake), {"DMS_WAREHOUSE_DB": str(other)})
    _refused(got, "engine_lake_mismatch")


def test_i1_the_same_file_by_another_spelling_passes(tmp_path: Path, lake: Path) -> None:
    spelled = lake.parent / ".." / "serving" / lake.name
    got = _run(tmp_path, _good(lake), {"DMS_WAREHOUSE_DB": str(spelled)})
    assert got.returncode == 0, got


def test_i1_env_file_mode_reads_dms_env(tmp_path: Path, lake: Path) -> None:
    env_file = tmp_path / "dms.env"
    env_file.write_text(
        f"DMS_ASK_ENGINE_LAKE=1\nCORTEX_WAREHOUSE_DB={lake}  # the file cortex.env names\n",
        encoding="utf-8",
    )
    cortex_env = tmp_path / "cortex.env"
    cortex_env.write_text(f"DMS_WAREHOUSE_DB={lake}\n", encoding="utf-8")
    cmd = [sys.executable, "-I", str(SCRIPT), "--env-file", str(env_file)]
    got = subprocess.run(
        [*cmd, "--cortex-env", str(cortex_env)],
        env=_clean_env({}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert got.returncode == 0, got


# --- start-dms.sh itself ------------------------------------------------------------------

_BASH = shutil.which("bash")
_LINUX_ONLY = pytest.mark.skipif(
    _BASH is None or sys.platform == "win32",
    reason="start-dms.sh is a Linux launcher; CI runs it on Linux",
)
_STUB = """#!/bin/bash
case "$1" in
  scripts/ops/*) exec "$REAL_PY" -I "$@" ;;
  -c) echo MIGRATED; exit 0 ;;
  -m) echo SERVED; exit 0 ;;
esac
echo "stub python: unexpected $*" >&2
exit 2
"""


def _start_dms(
    tmp_path: Path, dms_env: dict[str, str], cortex_env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    prefix = tmp_path / "opt"
    etc = tmp_path / "etc"
    app = prefix / "dms"
    (app / ".venv" / "bin").mkdir(parents=True)
    (app / "scripts").mkdir(parents=True)
    shutil.copytree(ROOT / "scripts" / "ops", app / "scripts" / "ops")
    stub = app / ".venv" / "bin" / "python"
    stub.write_text(_STUB, encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    etc.mkdir()
    (etc / "db.env").write_text("DMS_DB_PASSWORD=not-a-secret\n", encoding="utf-8")
    steward = {"DMS_ACTOR_USER_ID": str(uuid.uuid4())}
    for name, values in (("dms.env", {**steward, **dms_env}), ("cortex.env", cortex_env)):
        # bash sources these: forward slashes (a no-op on Linux) so a local run reads them
        body = "".join(f"{k}={v.replace(os.sep, '/')}\n" for k, v in values.items())
        (etc / name).write_text(body, encoding="utf-8", newline="\n")
    text = START_DMS.read_text(encoding="utf-8")
    assert text.count("/etc/netie") >= 3 and "@NETIE_PREFIX@" in text
    rendered = text.replace("@NETIE_PREFIX@", prefix.as_posix()).replace(
        "/etc/netie", etc.as_posix()
    )
    script = tmp_path / "start-dms.sh"
    script.write_text(rendered, encoding="utf-8", newline="\n")
    return subprocess.run(
        [str(_BASH), str(script)],
        env=_clean_env({"REAL_PY": Path(sys.executable).as_posix()}),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@_LINUX_ONLY
def test_i1_start_dms_stops_before_migrating_or_serving_on_two_files(
    tmp_path: Path, lake: Path
) -> None:
    other = tmp_path / "cortex_home" / "dms_demo.duckdb"
    other.parent.mkdir()
    other.write_bytes(b"")
    got = _start_dms(tmp_path, _good(lake), {"DMS_WAREHOUSE_DB": str(other)})
    assert got.returncode != 0, got
    assert "preflight_engine_lake: engine_lake_mismatch:" in got.stderr, got.stderr
    assert "preflight_steward: ok" in got.stdout  # it got as far as this check
    assert "MIGRATED" not in got.stdout and "SERVED" not in got.stdout, got.stdout


@_LINUX_ONLY
def test_i1_start_dms_stops_on_the_flag_off(tmp_path: Path, lake: Path) -> None:
    dms = {"CORTEX_WAREHOUSE_DB": str(lake), "DMS_ASK_ENGINE_LAKE": "0"}
    got = _start_dms(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(lake)})
    assert got.returncode != 0, got
    assert "preflight_engine_lake: engine_lake_flag_off:" in got.stderr, got.stderr
    assert "MIGRATED" not in got.stdout and "SERVED" not in got.stdout, got.stdout


@_LINUX_ONLY
def test_i1_start_dms_serves_on_one_named_file(tmp_path: Path, lake: Path) -> None:
    got = _start_dms(tmp_path, _good(lake), {"DMS_WAREHOUSE_DB": str(lake)})
    assert got.returncode == 0, got
    assert "preflight_engine_lake: ok" in got.stdout
    assert got.stdout.rstrip().splitlines()[-2:] == ["MIGRATED", "SERVED"], got.stdout


def test_i1_start_dms_runs_the_check_before_the_server() -> None:
    lines = [ln.strip() for ln in START_DMS.read_text(encoding="utf-8").splitlines()]
    check = lines.index(
        ".venv/bin/python scripts/ops/preflight_engine_lake.py --cortex-env /etc/netie/cortex.env"
    )
    env = next(i for i, ln in enumerate(lines) if ". /etc/netie/dms.env" in ln)
    migrate = next(i for i, ln in enumerate(lines) if "run_migrations" in ln)
    serve = next(i for i, ln in enumerate(lines) if ln.startswith("exec "))
    assert env < check < migrate < serve
    assert "set -euo pipefail" in lines
