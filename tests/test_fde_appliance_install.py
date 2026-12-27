"""The appliance can do what the FDE guide tells the FDE to do with it.

Docker-free, like ``test_bank04_tls_appliance``: the image and compose files are
read as text. Each test fails on the parent commit, where a client rehearsal
could not follow docs/fde/RUNBOOK.md on the shipped install: the runbook's
tenant id and connect flags never reached the api container, the provision
command was not in the image, a MariaDB or MySQL source (listed as built in)
had no driver, no source at all could be landed (pyarrow), and the landed lake
lived in the container layer, so ``up -d --build`` threw the customer's tables
away.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "apps" / "api" / "Dockerfile").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load(
    (ROOT / "deploy" / "compose" / "docker-compose.yml").read_text(encoding="utf-8")
)
RUNBOOK = (ROOT / "docs" / "fde" / "RUNBOOK.md").read_text(encoding="utf-8")
API = COMPOSE["services"]["api"]


def test_image_has_the_driver_for_the_mysql_kind() -> None:
    assert re.search(r'"PyMySQL[><=]', DOCKERFILE)


def test_image_has_the_driver_for_the_sqlserver_kind() -> None:
    """Live DMS / guest trial must reach SQL Server without an optional extra."""
    assert re.search(r'"pyodbc[><=]', DOCKERFILE)
    assert "msodbcsql18" in DOCKERFILE
    assert "ACCEPT_EULA=Y" in DOCKERFILE
    assert "unixodbc" in DOCKERFILE
    assert "libgssapi-krb5-2" in DOCKERFILE
    assert "ldd" in DOCKERFILE
    assert "not found" in DOCKERFILE
    assert DOCKERFILE.find("apt-get purge") < DOCKERFILE.find("ldd")
    # Debian 13 (python:3.11-slim) signs the Microsoft repo with the 2025
    # key; microsoft.asc is the pre-May-2025 key and apt then refuses the
    # repo. Microsoft's config .deb installs the matching key for the OS.
    assert "packages-microsoft-prod.deb" in DOCKERFILE
    assert "microsoft.asc" not in DOCKERFILE
    executor = (ROOT / "packages" / "executor" / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"pyodbc[><=]', executor)


def test_image_has_what_landing_a_source_imports() -> None:
    assert re.search(r'"pyarrow[><=]', DOCKERFILE)
    executor = (ROOT / "packages" / "executor" / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'"pyarrow[><=]', executor)


def test_image_has_the_tenant_provision_command() -> None:
    assert re.search(r"^COPY scripts/ops \./scripts/ops$", DOCKERFILE, re.M)
    assert "docker compose exec -e DMS_TENANT_PROVISION=1 api" in RUNBOOK


def test_runbook_settings_reach_the_api_container() -> None:
    env = API["environment"]
    for name in (
        "DMS_TENANT_ID",
        "DMS_CONNECT_API",
        "DMS_CONNECT_V2",
        "DMS_AO_COMPILE",
        "DMS_AO_RESPONSE_FORMAT",
        "DMS_AO_COMPILE_RESILIENT",
        "DMS_VQ_RAG",
        "DMS_SQL_SOURCE_BIND",
        "DMS_ONTO_LINK_PROPOSE",
        "DMS_ONTO_PROPOSE_AI",
        "DMS_ONTO_PROPOSE_HINTS",
        "OPENVAULT_API_KEY",
    ):
        assert env.get(name, "").startswith("${" + name + ":-"), name


def test_unset_flags_stay_off() -> None:
    for name, value in API["environment"].items():
        # DMS_ONTO_PG is where approvals are kept, not a feature: unset on a box
        # with DATABASE_URL, every approval is refused 409 (test_deploy_onto_pg_01).
        if name == "DMS_ONTO_PG":
            continue
        if name.startswith(("DMS_CONNECT_", "DMS_AO_", "DMS_VQ_", "DMS_SQL_", "DMS_ONTO_")):
            assert value.endswith(":-0}"), name


def test_runbook_names_what_the_password_fallback_needs() -> None:
    # Without a grant the AI compile refuses ao_no_granted_tables, and the
    # fallback receipt has no source_id to grant unless this flag is on.
    assert "DMS_SQL_SOURCE_BIND=1" in RUNBOOK
    assert "/v1/studio/sources/{source_id}/grants" in RUNBOOK
    assert "DMS_ONTO_PROPOSE_AI=1" in RUNBOOK
    assert "/v1/ontology/data/propose" in RUNBOOK


def test_landed_lake_survives_a_recreate() -> None:
    mounts = [str(v).split(":") for v in API.get("volumes", [])]
    lake = [m for m in mounts if m[1] == "/app/data"]
    assert lake and lake[0][0] in COMPOSE["volumes"]
