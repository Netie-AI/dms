"""Image and migration CI. No Docker. The smoke job runs the containers."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
API_DOCKERFILE = ROOT / "apps" / "api" / "Dockerfile"
UI_DOCKERFILE = ROOT / "apps" / "ui" / "Dockerfile"
CI = ROOT / ".github" / "workflows" / "ci.yml"
PG_IMAGE = (
    "pgvector/pgvector:0.8.7-pg18"
    "@sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782"
)


def test_api_image_runs_as_1200_and_checks_ready() -> None:
    text = API_DOCKERFILE.read_text(encoding="utf-8")
    assert "ARG APP_UID=1200" in text
    assert "ARG APP_GID=1200" in text
    assert "--chown=" not in text
    assert "chown -R ${APP_UID}:${APP_GID} /app/data /home/dms" in text
    assert text.count("FROM ") >= 2
    assert "/v1/ready" in text
    assert "USER ${APP_UID}:${APP_GID}" in text
    assert "ghcr.io/netie/cortex" not in text


def test_ui_image_runs_as_1200_and_falls_back_to_index() -> None:
    text = UI_DOCKERFILE.read_text(encoding="utf-8")
    conf = (ROOT / "apps" / "ui" / "nginx.conf").read_text(encoding="utf-8")
    assert "ARG APP_UID=1200" in text
    assert "ARG APP_GID=1200" in text
    assert "--chown=" not in text
    assert "USER ${APP_UID}:${APP_GID}" in text
    assert 'name="dms-shell"' in text
    for line in text.splitlines():
        if "chown" in line:
            assert "conf.d" not in line
            assert "/usr/share/nginx/html " not in line
            assert not line.rstrip(" \\").endswith("/usr/share/nginx/html")
    assert "try_files $uri $uri/ /index.html;" in conf


def test_ci_smokes_uid_and_migrates_postgres_18() -> None:
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    for gate in ("protected-paths", "contract-pin", "lint-type-test", "compose-tls-smoke"):
        assert gate in jobs

    upgrade = jobs["alembic-upgrade"]
    assert upgrade["services"]["postgres"]["image"] == PG_IMAGE
    step = next(s["run"] for s in upgrade["steps"] if "alembic upgrade head" in s.get("run", ""))
    assert "alembic upgrade head" in step
    assert "CREATE EXTENSION IF NOT EXISTS vector" in step

    images = jobs["images"]
    assert images["needs"] == ["lint-type-test", "compose-tls-smoke", "alembic-upgrade"]
    assert images["permissions"] == {"contents": "read"}
    joined = "\n".join(s.get("run", "") for s in images["steps"])
    assert "deploy/wheelhouse" in joined
    assert "ghcr.io/netie-ai/dms-api:" in joined
    assert "ghcr.io/netie-ai/dms-ui:" in joined
    assert 'uid" != "1200"' in joined or '!= "1200"' in joined
    assert "id -u" in joined
    assert "docker push" not in joined

    publish = jobs["publish-images"]
    assert publish["needs"] == ["images"]
    assert publish["permissions"] == {"contents": "read", "packages": "write"}
    assert publish["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    pushed = "\n".join(s.get("run", "") for s in publish["steps"])
    assert "ghcr.io/netie-ai/${name}:main" in pushed


def test_cors_never_opens_to_star() -> None:
    from dms_api.settings import Settings, cors_origin_list

    assert "*" not in cors_origin_list("*")
    assert "*" not in cors_origin_list("")
    assert "*" not in cors_origin_list(None)
    assert cors_origin_list("https://studio.example.com,*") == ["https://studio.example.com"]
    assert "http://localhost:3000" in cors_origin_list("*")
    assert Settings.model_fields["cortex_engine_image"].default == (
        "ghcr.io/netie-ai/cortex:2.5.0-core"
    )
    app = (ROOT / "apps" / "api" / "dms_api" / "app.py").read_text(encoding="utf-8")
    assert "allow_origins=origins or" not in app
    assert 'allow_origins=["*"]' not in app
    assert "cors_origin_list" in app
