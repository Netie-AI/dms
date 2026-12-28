"""dms#268, dms#904: a compose setting typed in .env reaches the api, and the data file is checked.

Docker is not needed: compose is read the way it interpolates, and the check runs as
the container's entrypoint runs it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = yaml.safe_load(
    (ROOT / "deploy" / "compose" / "docker-compose.yml").read_text(encoding="utf-8")
)
API = COMPOSE["services"]["api"]
EXAMPLE = (ROOT / "deploy" / "compose" / ".env.example").read_text(encoding="utf-8")
LAKE = ROOT / "scripts" / "ops" / "preflight_engine_lake.py"


@pytest.mark.parametrize(
    "name",
    [
        "DMS_CONNECT_AUTH",
        "DMS_HARNESS_SEC",
        "DMS_SOURCES_PAGE",
        "DMS_WAREHOUSE_DB",
        "CORTEX_WAREHOUSE_DB",
        "DMS_ASK_ENGINE_LAKE",
    ],
)
def test_a_line_in_dot_env_reaches_the_api(name: str) -> None:
    default = "" if name.endswith("_DB") else "0"
    assert API["environment"][name] == f"${{{name}:-{default}}}"
    assert re.search(rf"^{name}=$", EXAMPLE, re.M), "listed in .env.example with no value"


def _as_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The api's environment with an untouched .env: every setting at compose's default."""
    for name in [n for n in os.environ if n.startswith("DMS_")]:
        monkeypatch.delenv(name)  # the suite pins some of these
    for name, raw in API["environment"].items():
        found = re.fullmatch(r"\$\{" + name + r":-(.*)\}", str(raw))
        if found:
            monkeypatch.setenv(name, found.group(1))


def test_an_untouched_install_keeps_the_checks_that_are_on_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 0 turns these off, so a compose default of 0 would drop them without a word.
    from dms_executor import parse_coverage, plain_path, plain_reasons

    _as_installed(monkeypatch)
    assert parse_coverage.enabled()
    assert plain_reasons.enabled()
    assert plain_path.enabled()
    assert os.environ.get("DMS_SUITE_FILE", "") == ""


def test_the_lake_folder_has_one_path_inside_and_out() -> None:
    assert "${DMS_LAKE_DIR:-dms_lake}:${DMS_LAKE_DIR:-/app/lake}" in API["volumes"]
    assert "dms_lake" in COMPOSE["volumes"]


def test_the_suite_file_reaches_the_api() -> None:
    """APP-SWITCHER-01: a line in .env is passed on. Unset: no list, compose still starts."""
    assert API["environment"]["DMS_SUITE_FILE"] == "${DMS_SUITE_FILE:-}"
    assert re.search(r"^DMS_SUITE_FILE=$", EXAMPLE, re.M)
    assert re.search(r"^DMS_SUITE_DIR=$", EXAMPLE, re.M)
    # Folder at the same path inside, not the file: Crew rewrites the inode.
    assert "${DMS_SUITE_DIR:-dms_suite}:${DMS_SUITE_DIR:-/run/netie/suite}:ro" in API["volumes"]
    assert "dms_suite" in COMPOSE["volumes"]
    text = (ROOT / "deploy" / "compose" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "DMS_SUITE_FILE:?" not in text
    assert "DMS_SUITE_DIR:?" not in text


def _run(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(LAKE), *args],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_container_checks_its_side_of_the_data_file(tmp_path: Path) -> None:
    lake = tmp_path / "dms.duckdb"
    unset = _run("--container")
    assert unset.returncode == 0
    assert "WARNING" in unset.stderr
    gone = _run("--container", CORTEX_WAREHOUSE_DB=str(lake), DMS_ASK_ENGINE_LAKE="1")
    assert gone.returncode == 1
    assert "engine_lake_missing" in gone.stderr
    lake.write_bytes(b"")
    off = _run("--container", CORTEX_WAREHOUSE_DB=str(lake))
    assert off.returncode == 1
    assert "engine_lake_flag_off" in off.stderr
    ok = _run("--container", CORTEX_WAREHOUSE_DB=str(lake), DMS_ASK_ENGINE_LAKE="1")
    assert (ok.returncode, ok.stderr) == (0, "")


def test_the_host_check_reads_the_compose_env_file(tmp_path: Path) -> None:
    lake, other = tmp_path / "dms.duckdb", tmp_path / "other.duckdb"
    lake.write_bytes(b"")
    other.write_bytes(b"")
    env = tmp_path / ".env"
    env.write_text(
        EXAMPLE.replace("CORTEX_WAREHOUSE_DB=\n", f"CORTEX_WAREHOUSE_DB={lake}\n").replace(
            "DMS_ASK_ENGINE_LAKE=\n", "DMS_ASK_ENGINE_LAKE=1\n"
        ),
        encoding="utf-8",
    )
    cortex = tmp_path / "cortex.env"
    for named, code in ((lake, 0), (other, 1)):
        cortex.write_text(f"DMS_WAREHOUSE_DB={named}\n", encoding="utf-8")
        got = _run("--env-file", str(env), "--cortex-env", str(cortex))
        assert got.returncode == code, got.stderr
    assert "engine_lake_mismatch" in got.stderr


def test_the_entrypoint_runs_the_check_before_the_api() -> None:
    entry = (ROOT / "apps" / "api" / "entrypoint.sh").read_text(encoding="utf-8")
    assert entry.index("preflight_engine_lake.py") < entry.index('exec "$@"')
