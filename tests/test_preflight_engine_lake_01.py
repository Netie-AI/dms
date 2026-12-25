"""ASK-LAKE-IDENTITY-01 part a (F-TBD-123), test I1: DMS does not start off one named file.

PRD Amendment 2026-12-03e, section 3. Cortex executes on the file its process reads
as ``DMS_WAREHOUSE_DB`` (``cortex.env``); DMS rechecks on ``CORTEX_WAREHOUSE_DB``
(``dms.env``). ``start-dms.sh`` runs ``preflight_engine_lake.py`` before migrations
and the server, and refuses by name unless the DMS side names an existing file by an
absolute path, ``DMS_ASK_ENGINE_LAKE=1``, and ``cortex.env``, sourced by bash as
``start-cortex.sh`` sources it, names the same file by an absolute path.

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


pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="the preflight sources env files with bash"
)


def _clean_env(extra: dict[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _ENV}
    env.update(extra)
    return env


def _posix(path: Path | str) -> str:
    """bash reads these files: forward slashes (a no-op on Linux) so a local run reads them."""
    return str(path).replace(os.sep, "/")


def _run_raw(
    tmp_path: Path, dms: dict[str, str], cortex_text: bytes | None, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    cortex_env = tmp_path / "cortex.env"
    if cortex_text is not None:
        cortex_env.write_bytes(cortex_text)
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--cortex-env", str(cortex_env)],
        env=_clean_env(dms),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=cwd,
    )


def _run(
    tmp_path: Path, dms: dict[str, str], cortex: dict[str, str] | None
) -> subprocess.CompletedProcess[str]:
    text = None
    if cortex is not None:
        text = "".join(f"{k}={_posix(v)}\n" for k, v in cortex.items()).encode("utf-8")
    return _run_raw(tmp_path, dms, text)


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
    assert "Traceback" not in got.stderr, got.stderr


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


def test_i1_the_shipped_relative_pair_refuses(tmp_path: Path) -> None:
    """``data/dms_demo.duckdb`` on both sides: Cortex opens it under its own directory,
    DMS under its own. The file exists where this run starts, so #906 printed ok."""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "dms_demo.duckdb").write_bytes(b"")
    rel = "data/dms_demo.duckdb"
    got = _run_raw(
        tmp_path,
        {"CORTEX_WAREHOUSE_DB": rel, "DMS_ASK_ENGINE_LAKE": "1"},
        f"DMS_WAREHOUSE_DB={rel}\n".encode(),
        cwd=tmp_path,
    )
    _refused(got, "engine_lake_relative")


def test_i1_a_relative_cortex_side_refuses(tmp_path: Path, lake: Path) -> None:
    got = _run_raw(tmp_path, _good(lake), b"DMS_WAREHOUSE_DB=data/dms_demo.duckdb\n")
    _refused(got, "engine_lake_relative")


def test_i1_a_path_that_is_not_a_file_refuses(tmp_path: Path, lake: Path) -> None:
    for bad in (tmp_path / "missing.duckdb", lake.parent):
        dms = {**_good(lake), "CORTEX_WAREHOUSE_DB": str(bad)}
        _refused(_run(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(bad)}), "engine_lake_missing")


@pytest.mark.parametrize("flag", [None, "0", "true", "1x", " 1"])
def test_i1_the_engine_lake_flag_must_be_exactly_1(
    tmp_path: Path, lake: Path, flag: str | None
) -> None:
    dms = {"CORTEX_WAREHOUSE_DB": str(lake)}
    if flag is not None:
        dms["DMS_ASK_ENGINE_LAKE"] = flag
    _refused(_run(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(lake)}), "engine_lake_flag_off")


def test_i1_an_unreadable_cortex_env_refuses(tmp_path: Path, lake: Path) -> None:
    _refused(_run(tmp_path, _good(lake), None), "cortex_env_unreadable")  # no cortex.env
    _refused(_run_raw(tmp_path, _good(lake), b"if then\n"), "cortex_env_unreadable")


def test_i1_cortex_env_that_names_nothing_refuses(tmp_path: Path, lake: Path) -> None:
    for text in (b"CORTEX_OV_VERIFY_URL=x\n", b"DMS_WAREHOUSE_DB=\n"):
        _refused(_run_raw(tmp_path, _good(lake), text), "cortex_lake_not_named")


@pytest.mark.skipif(sys.platform == "win32", reason="Git Bash drops the CR; Linux bash keeps it")
def test_i1_a_crlf_cortex_env_refuses(tmp_path: Path, lake: Path) -> None:
    text = b"DMS_WAREHOUSE_DB=" + _posix(lake).encode() + b"\r\n"  # bash keeps the CR
    _refused(_run_raw(tmp_path, _good(lake), text), "cortex_lake_malformed")


def test_i1_a_malformed_cortex_value_refuses(tmp_path: Path, lake: Path) -> None:
    path = _posix(lake).encode()
    for text in (
        b'DMS_WAREHOUSE_DB="' + path + b' "\n',  # a quoted trailing space
        b"DMS_WAREHOUSE_DB=" + path + b"\xff\n",  # not UTF-8: a code, not a traceback
    ):
        _refused(_run_raw(tmp_path, _good(lake), text), "cortex_lake_malformed")


@pytest.mark.parametrize("spelled", ["$PWD/{name}", "$(pwd)/{name}", "${{HOME:-{root}}}/{name}"])
def test_i1_a_cortex_value_that_depends_on_where_it_is_sourced_refuses(
    tmp_path: Path, lake: Path, spelled: str
) -> None:
    """start-cortex.sh sources cortex.env in Cortex's directory with systemd's HOME; a
    value built from either names a file this check cannot see. Literal, or refused."""
    root, name = _posix(lake.parent), lake.name
    text = "DMS_WAREHOUSE_DB=" + spelled.format(root=root, name=name) + "\n"
    got = _run_raw(tmp_path, _good(lake), text.encode(), cwd=lake.parent)
    _refused(got, "cortex_lake_not_literal")


def test_i1_an_unset_variable_in_cortex_env_refuses(tmp_path: Path, lake: Path) -> None:
    """set -u, as start-cortex.sh: an unset variable stops the source."""
    text = "DMS_WAREHOUSE_DB=$NETIE_NOT_SET" + _posix(lake) + "\n"
    _refused(_run_raw(tmp_path, _good(lake), text.encode()), "cortex_env_unreadable")


@pytest.mark.parametrize("bad", ["{lake}\r", " {lake}", "{lake} "])
def test_i1_a_malformed_dms_value_refuses(tmp_path: Path, lake: Path, bad: str) -> None:
    dms = {**_good(lake), "CORTEX_WAREHOUSE_DB": bad.format(lake=lake)}
    _refused(_run(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(lake)}), "engine_lake_malformed")


def test_i1_cortex_env_reads_as_bash_reads_it(tmp_path: Path, lake: Path) -> None:
    """export, a repeated key (the last wins) and $ expansion, as start-cortex.sh sources."""
    root, name = _posix(lake.parent), lake.name
    text = (
        f"export DMS_WAREHOUSE_DB={root}/other.duckdb\n"
        f"SERVING={root}\n"
        f"DMS_WAREHOUSE_DB=$SERVING/{name}\n"
    )
    got = _run_raw(tmp_path, _good(lake), text.encode())
    assert got.returncode == 0, got
    wrong = f"DMS_WAREHOUSE_DB={root}/{name}\nexport DMS_WAREHOUSE_DB={root}/other.duckdb\n"
    _refused(_run_raw(tmp_path, _good(lake), wrong.encode()), "engine_lake_mismatch")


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


def test_i1_env_file_mode_sources_dms_env(tmp_path: Path, lake: Path) -> None:
    env_file = tmp_path / "dms.env"
    env_file.write_text(
        f"export DMS_ASK_ENGINE_LAKE=1\nCORTEX_WAREHOUSE_DB={_posix(lake)}  # serving file\n",
        encoding="utf-8",
        newline="\n",
    )
    cortex_env = tmp_path / "cortex.env"
    cortex_env.write_text(f"DMS_WAREHOUSE_DB={_posix(lake)}\n", encoding="utf-8", newline="\n")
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


def _env_file_run(tmp_path: Path, lake: Path, dms_text: bytes) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / "dms.env"
    env_file.write_bytes(dms_text)
    cortex_env = tmp_path / "cortex.env"
    cortex_env.write_text(f"DMS_WAREHOUSE_DB={_posix(lake)}\n", encoding="utf-8", newline="\n")
    cmd = [sys.executable, "-I", str(SCRIPT), "--env-file", str(env_file)]
    return subprocess.run(
        [*cmd, "--cortex-env", str(cortex_env)],
        env=_clean_env({}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_i1_env_file_mode_refuses_a_dms_value_that_is_not_literal(
    tmp_path: Path, lake: Path
) -> None:
    text = "DMS_ASK_ENGINE_LAKE=1\nCORTEX_WAREHOUSE_DB=$PWD/" + lake.name + "\n"
    _refused(_env_file_run(tmp_path, lake, text.encode()), "engine_lake_not_literal")


@pytest.mark.skipif(sys.platform == "win32", reason="Git Bash drops the CR; Linux bash keeps it")
def test_i1_env_file_mode_refuses_a_crlf_dms_env(tmp_path: Path, lake: Path) -> None:
    text = "DMS_ASK_ENGINE_LAKE=1\r\nCORTEX_WAREHOUSE_DB=" + _posix(lake) + "\r\n"
    _refused(_env_file_run(tmp_path, lake, text.encode()), "engine_lake_malformed")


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
    (etc / "sso_users.txt").write_text("# sign-in users\n", encoding="utf-8")
    steward = {
        "DMS_ACTOR_USER_ID": str(uuid.uuid4()),
        "DMS_SSO_BOOTSTRAP_FILE": str(etc / "sso_users.txt"),
    }
    for name, values in (("dms.env", {**steward, **dms_env}), ("cortex.env", cortex_env)):
        body = "".join(f"{k}={_posix(v)}\n" for k, v in values.items())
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
def test_start_dms_refuses_to_start_with_sign_in_off(tmp_path: Path, lake: Path) -> None:
    got = _start_dms(tmp_path, {**_good(lake), "DMS_SSO": "0"}, {"DMS_WAREHOUSE_DB": str(lake)})
    assert got.returncode != 0, got
    assert "refusing to start open" in got.stderr, got.stderr
    assert "MIGRATED" not in got.stdout and "SERVED" not in got.stdout, got.stdout


@_LINUX_ONLY
def test_start_dms_has_no_proxy_switch_around_sign_in(tmp_path: Path, lake: Path) -> None:
    dms = {**_good(lake), "DMS_SSO": "0", "DMS_SIGNIN_AT_PROXY": "1"}
    got = _start_dms(tmp_path, dms, {"DMS_WAREHOUSE_DB": str(lake)})
    assert got.returncode != 0, got
    assert "refusing to start open" in got.stderr, got.stderr
    assert "SERVED" not in got.stdout, got.stdout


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


@_LINUX_ONLY
def test_i1_start_dms_stops_on_the_shipped_relative_pair(tmp_path: Path) -> None:
    """``data/dms_demo.duckdb`` on both sides, the file present where DMS starts."""
    (tmp_path / "opt" / "dms" / "data").mkdir(parents=True)
    (tmp_path / "opt" / "dms" / "data" / "dms_demo.duckdb").write_bytes(b"")
    rel = "data/dms_demo.duckdb"
    dms = {"CORTEX_WAREHOUSE_DB": rel, "DMS_ASK_ENGINE_LAKE": "1"}
    got = _start_dms(tmp_path, dms, {"DMS_WAREHOUSE_DB": rel})
    assert got.returncode != 0, got
    assert "preflight_engine_lake: engine_lake_relative:" in got.stderr, got.stderr
    assert "MIGRATED" not in got.stdout and "SERVED" not in got.stdout, got.stdout
