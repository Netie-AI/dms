"""Every install we ship saves approvals: DMS_ONTO_PG is set to 1 where it sets DATABASE_URL.

With DATABASE_URL set and DMS_ONTO_PG unset, an approval is refused 409
``approval_not_saved``. The code default is unchanged.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("service", ["api", "api_dev"])
def test_a_fresh_compose_config_carries_it(service: str) -> None:
    compose = yaml.safe_load((ROOT / "deploy/compose/docker-compose.yml").read_text("utf-8"))
    env = compose["services"][service]["environment"]
    assert env["DMS_ONTO_PG"] == "${DMS_ONTO_PG:-1}"


def test_the_systemd_start_script_sets_it_after_the_settings_file() -> None:
    script = (ROOT / "deploy/systemd/bin/start-dms.sh").read_text("utf-8")
    line = 'export DMS_ONTO_PG="${DMS_ONTO_PG:-1}"'
    assert script.index(". /etc/netie/dms.env") < script.index(line) < script.index("exec ")


def test_the_installer_environment_carries_it(tmp_path: Path, monkeypatch) -> None:
    path = ROOT / "scripts" / "install" / "netie.py"
    spec = importlib.util.spec_from_file_location("netie_install_onto", path)
    assert spec and spec.loader
    netie = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(netie)
    source = path.read_text("utf-8")
    assert 'DMS_ONTO_PG="1",' in source


def test_the_host_install_document_sets_it() -> None:
    assert "DMS_ONTO_PG=1" in (ROOT / "docs/DEPLOY.md").read_text("utf-8")
