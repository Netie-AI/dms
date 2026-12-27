"""DMS-ENV-LINT-01: scripts/ops/lint_dms_env.py checks dms.env against docs/DEPLOY.md step 5.

The pass case is the ``dms.env`` block DEPLOY.md itself prints, read from the
doc, so the doc and the lint cannot drift apart. Each refusal names a key or a
line number and never the value: the secret canary below must not appear in
any output.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "ops" / "lint_dms_env.py"
CANARY = "sk-canary-must-never-print-0123456789"


def _lint_module():
    spec = importlib.util.spec_from_file_location("lint_dms_env", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LINT = _lint_module()


def _deploy_block() -> str:
    """The first ```bash block after the dms.env sentence in DEPLOY.md step 5."""
    doc = (ROOT / "docs" / "DEPLOY.md").read_text(encoding="utf-8")
    at = doc.index("`/etc/netie/dms.env` (owner `netie`, mode 600) holds settings only")
    m = re.search(r"```bash\n(.*?)```", doc[at:], re.S)
    assert m, "DEPLOY.md step 5 no longer prints a dms.env block"
    return m.group(1)


def _run(tmp_path: Path, text: str) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / "dms.env"
    env_file.write_text(text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--env-file", str(env_file)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_deploy_md_block_passes(tmp_path: Path) -> None:
    got = _run(tmp_path, _deploy_block())
    assert got.returncode == 0, got.stdout + got.stderr
    assert "dms.env ok" in got.stdout
    assert "WARN" not in got.stdout


def test_the_deploy_md_block_is_what_the_launcher_needs() -> None:
    values, bad = LINT.parse(_deploy_block())
    assert bad == []
    assert values["DMS_DEMO_FALLBACK"] == "0"
    assert values["DMS_CONNECT_AUTH"] == "1"  # the inline comment is not part of it
    assert values["DMS_SSO"] == "1"
    assert values["DMS_SSO_BOOTSTRAP_FILE"]


@pytest.mark.parametrize(
    ("line", "needle"),
    [
        ("DMS_DEMO_FALLBACK=1", "DMS_DEMO_FALLBACK"),
        ("DMS_AUTH_DISABLED=1", "DMS_AUTH_DISABLED"),
        ("CORTEX_DEV_MODE=1", "CORTEX_DEV_MODE"),
        (f"DATABASE_URL=postgresql://dms:{CANARY}@127.0.0.1/dms", "DATABASE_URL"),
        (f"CURSOR_API_KEY={CANARY}", "CURSOR_API_KEY"),
        (f"ANTHROPIC_API_KEY={CANARY}", "ANTHROPIC_API_KEY"),
        ("DMS_TENANT_ID=<tenant id>", "placeholder_or_redirect"),
        (f"DMS_NOTE={CANARY} trailing", "unquoted_space"),
        (f'DMS_NOTE="{CANARY}', "unclosed_quote"),
        ("just some words", "not_an_assignment"),
    ],
)
def test_each_rule_refuses_and_never_prints_the_value(
    tmp_path: Path, line: str, needle: str
) -> None:
    got = _run(tmp_path, _deploy_block() + line + "\n")
    out = got.stdout + got.stderr
    assert got.returncode == 1, out
    assert needle in out, out
    assert CANARY not in out
    assert "tenant id" not in out


def test_no_connect_switch_is_refused(tmp_path: Path) -> None:
    text = "\n".join(
        line
        for line in _deploy_block().splitlines()
        if not line.startswith(("DMS_CONNECT_AUTH=", "DMS_HARNESS_SEC="))
    )
    got = _run(tmp_path, text + "\n")
    assert got.returncode == 1, got.stdout
    assert "REFUSE DMS_CONNECT_AUTH" in got.stdout


def test_the_harness_flag_alone_satisfies_the_connect_rule(tmp_path: Path) -> None:
    text = "\n".join(
        line for line in _deploy_block().splitlines() if not line.startswith("DMS_CONNECT_AUTH=")
    )
    got = _run(tmp_path, text + "\n")
    assert got.returncode == 0, got.stdout


@pytest.mark.parametrize("value", ["true", "yes", "on", "True", '" 1"'])
def test_a_word_or_a_padded_one_warns(tmp_path: Path, value: str) -> None:
    got = _run(tmp_path, _deploy_block() + f"DMS_PLAIN_PATH={value}\n")
    assert got.returncode == 0, got.stdout
    assert "WARN DMS_PLAIN_PATH" in got.stdout


def test_sign_in_off_or_missing_users_file_is_refused(tmp_path: Path) -> None:
    text = "\n".join(
        line
        for line in _deploy_block().splitlines()
        if not line.startswith(("DMS_SSO=", "DMS_SSO_BOOTSTRAP_FILE="))
    )
    got = _run(tmp_path, text + "\n")
    assert got.returncode == 1, got.stdout
    assert "REFUSE DMS_SSO" in got.stdout
    assert "REFUSE DMS_SSO_BOOTSTRAP_FILE" in got.stdout
    later = _run(tmp_path, _deploy_block() + "DMS_SSO=0\n")
    assert later.returncode == 1, later.stdout
    assert "REFUSE DMS_SSO" in later.stdout


def test_a_later_line_wins_as_in_bash(tmp_path: Path) -> None:
    got = _run(tmp_path, _deploy_block() + "DMS_DEMO_FALLBACK=1\nDMS_DEMO_FALLBACK=0\n")
    assert got.returncode == 0, got.stdout


def test_an_unreadable_file_exits_2(tmp_path: Path) -> None:
    got = subprocess.run(
        [sys.executable, str(SCRIPT), "--env-file", str(tmp_path / "missing.env")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert got.returncode == 2
