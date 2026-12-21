"""DEPLOY-ENGINE-LAKE-DOC-01 (dms#904 part a, F-TBD-123a): the host-install docs start DMS.

``start-dms.sh`` runs ``scripts/ops/preflight_engine_lake.py`` and refuses to start
unless ``dms.env`` names ``CORTEX_WAREHOUSE_DB`` and ``DMS_ASK_ENGINE_LAKE=1`` and
``cortex.env`` names the same file as ``DMS_WAREHOUSE_DB``. These tests take the
operator's commands from ``docs/DEPLOY.md`` as written: the step 5 ``dms.env`` block
and the lines the "Serving file" section appends. They run those ``printf ... | tee``
lines in bash with ``/etc/netie`` and ``/var/lib/netie`` mapped to a temporary
directory (the only text changed), then run the real preflight as a process.

- The step 5 block alone, which is what the docs said before, is refused by name.
- The step 5 block plus the "Serving file" lines passes.
- The file the docs name is under a path both systemd units may write.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "docs" / "DEPLOY.md"
CHECKLIST = ROOT / "docs" / "fde" / "DEPLOY_DAY1_CHECKLIST.md"
SCRIPT = ROOT / "scripts" / "ops" / "preflight_engine_lake.py"
UNITS = [ROOT / "deploy" / "systemd" / f"netie-{u}.service" for u in ("dms", "cortex")]
_ENV = ("CORTEX_WAREHOUSE_DB", "DMS_ORACLE_WAREHOUSE", "DMS_WAREHOUSE_DB", "DMS_ASK_ENGINE_LAKE")

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="the docs and the preflight use bash"
)


def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    nxt = re.compile(r"^#{2,6} ", re.M).search(text, start + len(heading))
    return text[start : nxt.start() if nxt else len(text)]


def _bash_blocks(text: str) -> list[str]:
    return re.findall(r"```bash\n(.*?)```", text, flags=re.S)


def _step5_dms_env() -> str:
    step5 = _section(DEPLOY.read_text(encoding="utf-8"), "### 5. Settings")
    block = _bash_blocks(step5)[0]
    assert "DMS_ASK_MODE=live" in block, block
    return block


def _serving_lines() -> list[str]:
    serving = _section(DEPLOY.read_text(encoding="utf-8"), "## Serving file")
    [block] = _bash_blocks(serving)
    lines = [ln for ln in block.splitlines() if ln.startswith("printf ") and "tee -a" in ln]
    assert len(lines) == 2, block
    return lines


def _doc_path() -> str:
    found = set(re.findall(r"(/var/lib/netie/\S+?\.duckdb)", "\n".join(_serving_lines())))
    assert len(found) == 1, found
    return found.pop()


def _map(text: str, tmp: Path) -> str:
    return (
        text.replace("/etc/netie/", f"{tmp.as_posix()}/etc/")
        .replace("/var/lib/netie/", f"{tmp.as_posix()}/var/")
        .replace("sudo tee", "tee")
    )


def _host(tmp: Path, *, with_serving_lines: bool) -> tuple[Path, Path]:
    (tmp / "etc").mkdir()
    dms_env, cortex_env = tmp / "etc" / "dms.env", tmp / "etc" / "cortex.env"
    dms_env.write_text(_step5_dms_env(), encoding="utf-8")
    cortex_env.write_text("CORTEX_OV_VERIFY_URL=http://127.0.0.1:5001\n", encoding="utf-8")
    serving = Path(_map(_doc_path(), tmp))
    serving.parent.mkdir(parents=True)
    serving.write_bytes(b"")
    if with_serving_lines:
        script = "set -euo pipefail\n" + "\n".join(_map(ln, tmp) for ln in _serving_lines())
        subprocess.run(["bash", "-c", script], check=True, cwd=tmp)
    return dms_env, cortex_env


def _preflight(dms_env: Path, cortex_env: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _ENV}
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            "--env-file",
            str(dms_env),
            "--cortex-env",
            str(cortex_env),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_step5_block_alone_is_refused_by_name(tmp_path: Path) -> None:
    """Must-fail: the env block DEPLOY.md gave before this change does not start DMS."""
    res = _preflight(*_host(tmp_path, with_serving_lines=False))
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert "engine_lake_not_named" in res.stderr, res.stderr


def test_step5_block_plus_serving_file_lines_starts(tmp_path: Path) -> None:
    dms_env, cortex_env = _host(tmp_path, with_serving_lines=True)
    res = _preflight(dms_env, cortex_env)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert res.stdout.strip() == "preflight_engine_lake: ok", res.stdout
    # One file on both sides, the one the docs name.
    want = f"{_map(_doc_path(), tmp_path)}"
    assert f"CORTEX_WAREHOUSE_DB={want}" in dms_env.read_text(encoding="utf-8")
    assert "DMS_ASK_ENGINE_LAKE=1\n" in dms_env.read_text(encoding="utf-8")
    assert f"DMS_WAREHOUSE_DB={want}" in cortex_env.read_text(encoding="utf-8")


def test_the_docs_file_is_writable_by_both_units() -> None:
    path = _doc_path()
    for unit in UNITS:
        rw = re.search(r"^ReadWritePaths=(.+)$", unit.read_text(encoding="utf-8"), flags=re.M)
        assert rw is not None, unit
        assert any(path.startswith(p.rstrip("/") + "/") for p in rw.group(1).split()), (unit, path)


def test_step5_and_checklist_point_at_the_serving_file_section() -> None:
    assert '"Serving file" at the end of this page' in _step5_dms_env()
    assert 'section "Serving file"' in CHECKLIST.read_text(encoding="utf-8")
