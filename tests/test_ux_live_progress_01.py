"""UX-LIVE-PROGRESS-01. Ask seed stays. Create UI polls #833 progress. No /live slot."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_ask_seed_does_not_blank_on_stream_failure() -> None:
    ask = (ROOT / "apps/ui/src/components/studio/AskStages.tsx").read_text(encoding="utf-8")
    assert "streamOff" not in ask
    assert "inFlight" in ask
    assert 'stage: "understand"' in ask
    assert "/sessions/" in ask
    assert "/progress" in ask
    assert "/live/" not in ask


def test_create_ui_uses_session_progress_not_a_live_token() -> None:
    create = (ROOT / "apps/ui/src/components/studio/CreateSurface.tsx").read_text(encoding="utf-8")
    assert "create-stages" in create
    assert "useCreateLive" in create
    app = (ROOT / "apps/ui/src/components/studio/CreateAppPanel.tsx").read_text(encoding="utf-8")
    assert "create-stages" in app
    assert "X-Dms-Create-Id" not in app
    assert "useCreateLive" not in app
    gen = (ROOT / "packages/core/dms_core/create_generator.py").read_text(encoding="utf-8")
    assert "note_poll" not in gen
    studio = (ROOT / "apps/api/dms_api/routes/studio_create.py").read_text(encoding="utf-8")
    assert "/live/{token}" not in studio
    assert "create_live" not in studio
    apps = (ROOT / "apps/api/dms_api/routes/studio_apps.py").read_text(encoding="utf-8")
    assert "x-dms-create-id" not in apps
    assert "create_progress" not in apps
    surface = (ROOT / "packages/executor/dms_executor/create_surface.py").read_text(
        encoding="utf-8"
    )
    assert "create_progress" not in surface
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert (
        "npx playwright test e2e/clarify.spec.ts e2e/space-bench.spec.ts "
        "e2e/signin.spec.ts e2e/empty-guide.spec.ts e2e/state-steady.spec.ts "
        "e2e/live-progress.spec.ts"
    ) in ci
