"""FDE kit model pin: one selected route, exact served model, no fallback."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from dms_core.fde_kit.cli import main
from dms_core.fde_kit.flag import FLAG
from dms_core.fde_kit.harness import (
    Harness,
    HarnessExhausted,
    HarnessModelError,
    Hop,
    build_harness,
)
from dms_core.fde_kit.stages import load_engagement

FIXTURE = Path(__file__).parent / "fixtures" / "fde_kit" / "engagement.yaml"


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_MODEL_PIN_FILE", raising=False)
    monkeypatch.setattr("dms_core.ov_chat.direct_enabled", lambda: False)


def reply(model: str | None, **extra: object) -> dict:
    data: dict = {"choices": [{"message": {"content": '{"ok": true}'}}], **extra}
    if model is not None:
        data["served_model"] = model
    return data


@pytest.mark.parametrize("route", ["shim", "openvault", "cursor_shim"])
def test_selected_model_is_sent_and_recorded(monkeypatch: pytest.MonkeyPatch, route: str) -> None:
    calls: list[dict] = []

    def post(body: dict, **kwargs: object) -> dict:
        calls.append(body)
        return reply("synthetic-model-a")

    monkeypatch.setattr("dms_core.ov_chat.post_chat", post)
    result = build_harness({"ai": {"route": route, "model": "synthetic-model-a"}}).complete(
        "{}", task="synthetic"
    )
    assert [c["model"] for c in calls] == ["synthetic-model-a"]
    assert result.provenance.model == "synthetic-model-a"
    assert result.provenance.fallback_used is False


@pytest.mark.parametrize("served", ["synthetic-model-b", None])
@pytest.mark.parametrize("route", ["shim", "openvault", "cursor_shim"])
def test_wrong_or_missing_served_model_stops(
    monkeypatch: pytest.MonkeyPatch, route: str, served: str | None
) -> None:
    calls: list[dict] = []

    def post(body: dict, **kwargs: object) -> dict:
        calls.append(body)
        return reply(served)

    monkeypatch.setattr("dms_core.ov_chat.post_chat", post)
    harness = build_harness({"ai": {"route": route, "model": "synthetic-model-a"}})
    with pytest.raises(HarnessModelError, match="harness_model_mismatch"):
        harness.complete("{}", task="synthetic")
    assert len(calls) == 1


@pytest.mark.parametrize(
    "failure",
    ["error", '{"unfinished":', "provider-fallback"],
)
def test_failure_never_calls_another_route(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    calls: list[dict] = []

    def post(body: dict, **kwargs: object) -> dict:
        calls.append(body)
        if failure == "error":
            raise RuntimeError("unavailable")
        if failure == "provider-fallback":
            return reply("synthetic-model-a", fallback_used=True)
        return {"served_model": "synthetic-model-a", "content": failure}

    monkeypatch.setattr("dms_core.ov_chat.post_chat", post)
    harness = build_harness({"ai": {"route": "shim", "model": "synthetic-model-a"}})
    with pytest.raises((HarnessExhausted, HarnessModelError)):
        harness.complete("{}", task="synthetic")
    assert len(calls) == 1


def test_multiple_routes_are_refused() -> None:
    hop = Hop("shim", "synthetic", "synthetic-model-a", lambda _: "{}")
    with pytest.raises(HarnessModelError, match="harness_requires_one_route"):
        Harness([hop, hop])


@pytest.mark.parametrize(
    "engagement",
    [
        {},
        {"ai": {"route": "shim"}},
        {"ai": {"model": "synthetic-model-a"}},
        {"ai": {"route": ["shim", "openvault"], "model": "synthetic-model-a"}},
    ],
)
def test_missing_selection_fails_before_calling(
    monkeypatch: pytest.MonkeyPatch, engagement: dict
) -> None:
    def post(body: dict, **kwargs: object) -> dict:
        pytest.fail("no model call is allowed without a selection")

    monkeypatch.setattr("dms_core.ov_chat.post_chat", post)
    with pytest.raises(HarnessModelError):
        build_harness(engagement).complete("{}", task="synthetic")


def test_existing_install_pin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pin = tmp_path / "pin.json"
    pin.write_text(
        json.dumps({"model": "synthetic-model-a", "last_good": "synthetic-model-b"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("DMS_MODEL_PIN_FILE", str(pin))
    monkeypatch.setattr(
        "dms_core.ov_chat.post_chat", lambda body, **kwargs: reply("synthetic-model-b")
    )
    with pytest.raises(HarnessModelError, match="harness_model_mismatch"):
        build_harness({"ai": {"route": "openvault"}}).complete("{}", task="synthetic")
    with pytest.raises(HarnessModelError, match="harness_model_pin_conflict"):
        build_harness({"ai": {"route": "openvault", "model": "synthetic-model-b"}}).complete(
            "{}", task="synthetic"
        )


def test_direct_mode_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("dms_core.ov_chat.direct_enabled", lambda: True)

    def post(body: dict, **kwargs: object) -> dict:
        pytest.fail("direct mode must not be called")

    monkeypatch.setattr("dms_core.ov_chat.post_chat", post)
    with pytest.raises(HarnessModelError, match="harness_direct_mode_refused"):
        build_harness({"ai": {"route": "openvault", "model": "synthetic-model-a"}}).complete(
            "{}", task="synthetic"
        )


def test_cli_stops_when_another_model_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(FLAG, "1")
    engagement, _, _ = load_engagement(FIXTURE)
    engagement["ai"] = {"route": "openvault", "model": "synthetic-model-a"}
    path = FIXTURE
    base = FIXTURE.parent
    monkeypatch.setattr("dms_core.fde_kit.cli.load_engagement", lambda _: (engagement, base, []))
    calls: list[dict] = []

    def post(body: dict, **kwargs: object) -> dict:
        calls.append(body)
        return reply("synthetic-model-b")

    monkeypatch.setattr("dms_core.ov_chat.post_chat", post)
    out = tmp_path / "out"
    code = main(["run", "--engagement", str(path), "--out", str(out)])
    assert code == 4
    assert "harness_model_mismatch" in capsys.readouterr().err
    assert len(calls) == 1
    assert not (out / "profile.json").exists()


@pytest.mark.parametrize(
    ("route", "provider"), [("shim", "cursor-agent"), ("cursor_shim", "claude-code")]
)
def test_reply_from_another_shim_backend_is_refused(
    monkeypatch: pytest.MonkeyPatch, route: str, provider: str
) -> None:
    calls: list[dict] = []

    def post(body: dict, **kwargs: object) -> dict:
        calls.append(body)
        return reply("synthetic-model-a", served_provider=provider)

    monkeypatch.setattr("dms_core.ov_chat.post_chat", post)
    harness = build_harness({"ai": {"route": route, "model": "synthetic-model-a"}})
    with pytest.raises(HarnessModelError, match="harness_provider_mismatch"):
        harness.complete("{}", task="synthetic")
    assert len(calls) == 1
