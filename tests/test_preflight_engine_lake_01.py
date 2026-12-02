"""ASK-LAKE-IDENTITY-01 part a (F-TBD-123), test I1: DMS does not start on an unnamed engine.

PRD Amendment 2026-12-03e, section 3. The shipped deploy named no warehouse, so
on a customer install DMS checked its own file while Cortex executed on another.
``start-dms.sh`` now runs ``preflight_engine_lake.py`` before migrations and the
server, and ``start-cortex.sh`` refuses a ``cortex.env`` with no serving file.

The script runs as the launcher runs it: a separate process, its exit code and
its stderr.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ops" / "preflight_engine_lake.py"
_ENGINE_ENV = ("CORTEX_WAREHOUSE_DB", "DMS_ORACLE_WAREHOUSE", "DMS_WAREHOUSE_DB")


def _run(env_extra: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _ENGINE_ENV}
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_i1_unset_engine_refuses_the_start_by_name() -> None:
    got = _run({})
    assert got.returncode == 1, got
    assert "engine_lake_not_named" in got.stderr
    assert "CORTEX_WAREHOUSE_DB" in got.stderr
    assert "ok" not in got.stdout


def test_i1_the_scorer_alias_names_nothing() -> None:
    got = _run({"DMS_ORACLE_WAREHOUSE": str(SCRIPT)})  # an existing file, under the alias
    assert got.returncode == 1, got
    assert "engine_lake_not_named" in got.stderr


def test_i1_a_path_that_is_not_a_file_refuses(tmp_path: Path) -> None:
    got = _run({"CORTEX_WAREHOUSE_DB": str(tmp_path / "missing.duckdb")})
    assert got.returncode == 1, got
    assert "engine_lake_missing" in got.stderr
    got = _run({"CORTEX_WAREHOUSE_DB": str(tmp_path)})  # a directory is not the file
    assert got.returncode == 1, got
    assert "engine_lake_missing" in got.stderr


def test_i1_a_named_existing_file_passes(tmp_path: Path) -> None:
    lake = tmp_path / "dms_demo.duckdb"
    lake.write_bytes(b"")
    got = _run({"CORTEX_WAREHOUSE_DB": str(lake)})
    assert got.returncode == 0, got
    assert got.stdout.strip() == "preflight_engine_lake: ok"


@pytest.mark.parametrize("named", [True, False])
def test_i1_env_file_mode_reads_dms_env(tmp_path: Path, named: bool) -> None:
    lake = tmp_path / "dms_demo.duckdb"
    lake.write_bytes(b"")
    env_file = tmp_path / "dms.env"
    lines = ["DMS_ASK_ENGINE_LAKE=1"]
    if named:
        lines.append(f"CORTEX_WAREHOUSE_DB={lake}  # the file cortex.env names")
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    got = _run({}, "--env-file", str(env_file))
    assert got.returncode == (0 if named else 1), got
    if not named:
        assert "engine_lake_not_named" in got.stderr


def test_i1_start_dms_runs_the_check_before_the_server() -> None:
    text = (ROOT / "deploy" / "systemd" / "bin" / "start-dms.sh").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in text.splitlines()]
    check = lines.index(".venv/bin/python scripts/ops/preflight_engine_lake.py")
    env = next(i for i, ln in enumerate(lines) if ". /etc/netie/dms.env" in ln)
    migrate = next(i for i, ln in enumerate(lines) if "run_migrations" in ln)
    serve = next(i for i, ln in enumerate(lines) if ln.startswith("exec "))
    assert env < check < migrate < serve
    assert "set -euo pipefail" in lines  # a refusal stops the script


def test_i1_start_cortex_refuses_a_cortex_env_with_no_serving_file() -> None:
    text = (ROOT / "deploy" / "systemd" / "bin" / "start-cortex.sh").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in text.splitlines()]
    guard = next(i for i, ln in enumerate(lines) if ln.startswith(': "${DMS_WAREHOUSE_DB:?'))
    env = next(i for i, ln in enumerate(lines) if ". /etc/netie/cortex.env" in ln)
    serve = next(i for i, ln in enumerate(lines) if ln.startswith("exec "))
    assert env < guard < serve
