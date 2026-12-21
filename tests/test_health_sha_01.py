"""HEALTH-SHA-01: /health names the running build, resolved once, never per request."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from dms_api import build_info as bi
from dms_api.app import create_app
from fastapi.testclient import TestClient

SHA_A = "0123456789abcdef0123456789abcdef01234567"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    if shutil.which("git") is None:
        pytest.skip("git not on PATH")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    (root / "f.txt").write_text("a\n", encoding="utf-8")
    _git(root, "add", "f.txt")
    _git(root, "commit", "-q", "-m", "init")
    return root


def test_env_var_wins_over_git(git_repo: Path) -> None:
    out = bi.resolve_build(root=git_repo, env={"DMS_BUILD_SHA": SHA_A.upper()})
    assert out == {"sha": SHA_A, "source": "env", "dirty": None}
    assert out["sha"] != _git(git_repo, "rev-parse", "HEAD")


def test_git_fallback_reports_head_and_dirty(git_repo: Path) -> None:
    head = _git(git_repo, "rev-parse", "HEAD")
    clean = bi.resolve_build(root=git_repo, env={})
    assert clean == {"sha": head, "source": "git", "dirty": False}

    (git_repo / "f.txt").write_text("b\n", encoding="utf-8")
    dirty = bi.resolve_build(root=git_repo, env={})
    assert dirty == {"sha": head, "source": "git", "dirty": True}


def test_blank_env_falls_through_to_git(git_repo: Path) -> None:
    out = bi.resolve_build(root=git_repo, env={"DMS_BUILD_SHA": "   "})
    assert out["source"] == "git"


def test_unknown_when_neither_env_nor_git(tmp_path: Path) -> None:
    out = bi.resolve_build(root=tmp_path, env={})
    assert out == {"sha": "unknown", "source": "none", "dirty": None}


def test_unknown_when_git_binary_missing(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise FileNotFoundError("git")

    monkeypatch.setattr(bi.subprocess, "run", boom)
    out = bi.resolve_build(root=git_repo, env={})
    assert out == {"sha": "unknown", "source": "none", "dirty": None}


def test_unknown_when_git_times_out(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*_a: object, **_k: object) -> None:
        raise subprocess.TimeoutExpired(cmd="git", timeout=bi.GIT_TIMEOUT_S)

    monkeypatch.setattr(bi.subprocess, "run", slow)
    assert bi.resolve_build(root=git_repo, env={})["sha"] == "unknown"


@pytest.mark.parametrize(
    "junk",
    ["abc123", "main", SHA_A + "0", "g" * 40, "$(rm -rf /)", SHA_A[:39] + " "],
)
def test_junk_env_value_is_unknown_invalid(junk: str, git_repo: Path) -> None:
    out = bi.resolve_build(root=git_repo, env={"DMS_BUILD_SHA": junk})
    assert out == {"sha": "unknown:invalid", "source": "env", "dirty": None}


def test_health_json_carries_build_and_resolves_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_BUILD_SHA", SHA_A)
    bi.build_info.cache_clear()
    calls = {"n": 0}
    real = bi.resolve_build

    def counting(*a: object, **k: object) -> dict[str, object]:
        calls["n"] += 1
        return real(*a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(bi, "resolve_build", counting)
    try:
        with TestClient(create_app()) as client:
            first = client.get("/health")
            second = client.get("/health")
        assert first.status_code == 200
        assert first.json()["build"] == {"sha": SHA_A, "source": "env", "dirty": None}
        assert second.json()["build"]["sha"] == SHA_A
        # Warmed in the lifespan, then cached: no resolve (and no git) per request.
        assert calls["n"] == 1
    finally:
        bi.build_info.cache_clear()


def test_health_json_never_empty_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DMS_BUILD_SHA", "not-a-sha")
    bi.build_info.cache_clear()
    try:
        with TestClient(create_app()) as client:
            body = client.get("/health").json()
        assert body["build"]["sha"] == "unknown:invalid"
    finally:
        bi.build_info.cache_clear()
