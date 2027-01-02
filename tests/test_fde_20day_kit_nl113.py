"""NL-113: 20-day FDE deployment kit. Offline fixtures, no network."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from dms_core.fde_kit.cli import main
from dms_core.fde_kit.flag import FLAG, enabled
from dms_core.fde_kit.harness import (
    HOP_CLAUDE_API,
    HOP_CURSOR,
    HOP_SHIM,
    FakeHarness,
    HarnessExhausted,
    HopReply,
    prompt_for,
    set_harness_factory,
)
from dms_core.fde_kit.stages import STAGES

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "fde_kit"
SECRET = "fdekit-pw-nl113-secret"
TOKEN = "sk-test-nl113-not-for-output"

REPLIES = {
    "pii_candidates": {
        "candidates": [
            {
                "entity": "customers",
                "column": "email",
                "reason": "high-cardinality contact string in a person table",
            }
        ]
    },
    "readiness_judgement": {
        "summary": "Coverage is complete and held-out WRONG is 0.",
        "concerns": [],
    },
    "go_no_go": {
        "verdict": "go",
        "reasons": [
            "Held-out WRONG is 0",
            "Rollback restored the snapshot hash",
            "Steward approvals are recorded",
        ],
    },
}


@pytest.fixture
def kit_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLAG, "1")
    set_harness_factory(lambda: FakeHarness(REPLIES))
    yield
    set_harness_factory(None)


def _blob(folder: Path) -> str:
    parts: list[str] = []
    for path in folder.rglob("*"):
        if path.is_file():
            parts.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(parts)


def test_flag_is_digit_1_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False
    for value in ("0", "true", "yes", "on", "01", ""):
        monkeypatch.setenv(FLAG, value)
        assert enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert enabled() is True
    monkeypatch.setenv(FLAG, " 1 ")
    assert enabled() is True


def test_flag_off_cli_exits_2_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(FLAG, raising=False)
    out = tmp_path / "out"
    code = main(
        [
            "run",
            "--engagement",
            str(FIXTURES / "engagement.yaml"),
            "--out",
            str(out),
        ]
    )
    assert code == 2
    assert "fde_deploy_kit_disabled" in capsys.readouterr().err
    assert not out.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("raw", ["true", "01", "0", "yes"])
def test_flag_other_values_write_nothing(
    raw: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(FLAG, raw)
    out = tmp_path / "out"
    assert main(["run", "--engagement", str(FIXTURES / "engagement.yaml"), "--out", str(out)]) == 2
    assert "fde_deploy_kit_disabled" in capsys.readouterr().err
    assert not out.exists()


def test_full_run_writes_report_and_stable_hashes(kit_on: None, tmp_path: Path) -> None:
    first = tmp_path / "a"
    second = tmp_path / "b"
    eng = str(FIXTURES / "engagement.yaml")
    assert main(["run", "--engagement", eng, "--out", str(first)]) == 0
    assert main(["run", "--engagement", eng, "--out", str(second)]) == 0
    report = json.loads((first / "report.json").read_text(encoding="utf-8"))
    other = json.loads((second / "report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["recommendation"]["verdict"] == "go"
    assert report["recommendation"]["advisory"] is True
    assert report["recommendation"]["human_signoff"]["name"] is None
    md = (first / "report.md").read_text(encoding="utf-8")
    assert "# Go-live readiness report" in md
    assert "advisory" in md.lower() or "Advisory" in md
    for name in STAGES:
        if name == "report":
            continue
        assert (first / f"{name}.json").is_file()
        row = report["stages"][name]
        assert row["status"] == "PASS"
        assert len(row["evidence_sha256"]) == 64
        assert row["evidence_sha256"] == other["stages"][name]["evidence_sha256"]
    assert report["evidence_sha256"] == other["evidence_sha256"]
    assert (
        report["stages"]["report"]["evidence_sha256"]
        == other["stages"]["report"]["evidence_sha256"]
    )
    judgements = report["ai_judgements"]
    assert {item["task"] for item in judgements} >= {
        "pii_candidates",
        "readiness_judgement",
        "go_no_go",
    }
    for item in judgements:
        prov = item["provenance"]
        assert prov["hop"] == HOP_SHIM
        assert prov["fallback_used"] is False
        assert len(prov["prompt_sha256"]) == 64
        assert len(prov["response_sha256"]) == 64


def test_report_command_rebuilds_from_out(kit_on: None, tmp_path: Path) -> None:
    out = tmp_path / "out"
    eng = str(FIXTURES / "engagement.yaml")
    assert main(["run", "--engagement", eng, "--out", str(out)]) == 0
    before = json.loads((out / "report.json").read_text(encoding="utf-8"))["evidence_sha256"]
    assert main(["report", "--out", str(out)]) == 0
    after = json.loads((out / "report.json").read_text(encoding="utf-8"))["evidence_sha256"]
    assert after == before


def test_wrong_blocks_readiness(kit_on: None, tmp_path: Path) -> None:
    out = tmp_path / "out"
    code = main(
        [
            "run",
            "--engagement",
            str(FIXTURES / "engagement_wrong.yaml"),
            "--out",
            str(out),
        ]
    )
    assert code == 4
    readiness = json.loads((out / "readiness.json").read_text(encoding="utf-8"))
    assert readiness["status"] == "BLOCKED"
    assert "readiness:wrong" in readiness["blockers"]
    assert readiness["test_suite"]["wrong"] == 2
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["recommendation"]["verdict"] == "no-go"
    assert report["status"] == "BLOCKED"


def test_failed_rollback_blocks_drill(kit_on: None, tmp_path: Path) -> None:
    out = tmp_path / "out"
    code = main(
        [
            "run",
            "--engagement",
            str(FIXTURES / "engagement_drill_fail.yaml"),
            "--out",
            str(out),
        ]
    )
    assert code == 4
    drill = json.loads((out / "drill.json").read_text(encoding="utf-8"))
    assert drill["status"] == "BLOCKED"
    assert any(item.startswith("drill:rollback_failed") for item in drill["blockers"])
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["recommendation"]["verdict"] == "no-go"


def test_harness_records_selected_model() -> None:
    harness = FakeHarness(REPLIES)
    result = harness.complete(prompt_for("pii_candidates", {"entities": []}), task="pii_candidates")
    assert result.provenance.hop == HOP_SHIM
    assert result.provenance.model == "fake-model"
    assert result.provenance.fallback_used is False
    assert isinstance(result.data, dict)
    assert result.data["candidates"][0]["column"] == "email"


def test_harness_failed_route_typed_error() -> None:
    harness = FakeHarness(REPLIES, fail_hops=(HOP_SHIM,))
    with pytest.raises(HarnessExhausted) as caught:
        harness.complete(prompt_for("go_no_go", {}), task="go_no_go")
    assert caught.value.code == "harness_exhausted"


def test_harness_source_holds_no_provider_key() -> None:
    from dms_core.fde_kit import harness as harness_mod

    text = Path(harness_mod.__file__).read_text(encoding="utf-8")
    for needle in (
        "ANTHROPIC_API_KEY",
        "api.anthropic.com",
        "x-api-key",
        "CURSOR_API_KEY",
        "OPENAI_API_KEY",
    ):
        assert needle not in text


def test_claude_api_hop_uses_openvault(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.fde_kit.harness import live_hops

    captured: dict = {}

    def fake_post_chat(body: dict, **kwargs: object) -> dict:
        captured["body"] = body
        captured["kwargs"] = kwargs
        return {
            "served_model": "synthetic-model",
            "choices": [{"message": {"content": '{"ok":true}'}}],
        }

    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake_post_chat)
    monkeypatch.setattr("dms_core.ov_chat.direct_enabled", lambda: False)
    monkeypatch.delenv("DMS_MODEL_PIN_FILE", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "planted-must-not-be-sent")
    hops = live_hops({"ai": {"route": "openvault", "model": "synthetic-model"}})
    assert len(hops) == 1
    hop = hops[0]
    assert hop.name == HOP_CLAUDE_API
    assert hop.call("prompt") == HopReply('{"ok":true}', "synthetic-model")
    kwargs = captured["kwargs"]
    assert kwargs.get("auth", True) is True
    assert not (kwargs.get("url") or "")
    extra = kwargs.get("extra_headers") or {}
    assert extra == {} or extra is None
    body = captured["body"]
    assert body["model"] == "synthetic-model"
    assert body["role"] == "reason"
    assert kwargs["egress"].local is False
    blob = json.dumps({"body": body, "kwargs": {k: str(v) for k, v in kwargs.items()}})
    assert "planted-must-not-be-sent" not in blob


@pytest.mark.parametrize("route", [HOP_SHIM, HOP_CURSOR])
def test_shim_hops_are_loopback_and_unkeyed(monkeypatch: pytest.MonkeyPatch, route: str) -> None:
    from dms_core.fde_kit.harness import live_hops

    captured: list[dict] = []

    def fake_post_chat(body: dict, **kwargs: object) -> dict:
        captured.append({"body": body, "kwargs": kwargs})
        return {"served_model": "synthetic-model", "choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr("dms_core.ov_chat.post_chat", fake_post_chat)
    monkeypatch.setattr("dms_core.ov_chat.direct_enabled", lambda: False)
    monkeypatch.delenv("DMS_MODEL_PIN_FILE", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "planted-must-not-be-sent")
    hops = live_hops({"ai": {"route": route, "model": "synthetic-model"}})
    assert [hop.name for hop in hops] == [route]
    hops[0].call("p")
    assert len(captured) == 1
    for row in captured:
        kwargs = row["kwargs"]
        url = str(kwargs.get("url") or "")
        assert "127.0.0.1" in url
        assert "anthropic.com" not in url
        assert not (kwargs.get("extra_headers") or {})
        assert kwargs["egress"].local is True
        assert kwargs.get("auth") is False
        assert row["body"]["model"] == "synthetic-model"
        blob = json.dumps({"body": row["body"], "url": url})
        assert "planted-must-not-be-sent" not in blob


def test_cli_failed_route_exit_4(
    kit_on: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    set_harness_factory(lambda: FakeHarness(REPLIES, fail_hops=(HOP_SHIM,)))
    out = tmp_path / "out"
    code = main(["run", "--engagement", str(FIXTURES / "engagement.yaml"), "--out", str(out)])
    assert code == 4
    assert "harness_exhausted" in capsys.readouterr().err


def test_optional_imports_absent_fall_back_to_json(
    kit_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("dms_core.fde_kit.inventory._optional", lambda _name: None)
    monkeypatch.setattr("dms_core.fde_kit.drill._optional", lambda _name: None)
    out = tmp_path / "out"
    assert main(["run", "--engagement", str(FIXTURES / "engagement.yaml"), "--out", str(out)]) == 0
    inventory = json.loads((out / "inventory.json").read_text(encoding="utf-8"))
    assert inventory["universal_connectors"] is False
    assert inventory["source_count"] == 2
    drill = json.loads((out / "drill.json").read_text(encoding="utf-8"))
    assert drill["writeback_module"] is False
    assert drill["status"] == "PASS"


def test_no_secrets_in_outputs(kit_on: None, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert (
        main(
            [
                "run",
                "--engagement",
                str(FIXTURES / "engagement_secret.yaml"),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    blob = _blob(out)
    assert SECRET not in blob
    assert TOKEN not in blob
    inventory = json.loads((out / "inventory.json").read_text(encoding="utf-8"))
    cred = inventory["sources"][0]["credential"]
    assert cred["ref"] == "ov://creds/orders-ro"
    assert "password" not in json.dumps(inventory)


def test_unknown_stage_is_input_invalid(
    kit_on: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "run",
            "--engagement",
            str(FIXTURES / "engagement.yaml"),
            "--out",
            str(tmp_path / "out"),
            "--stage",
            "ontology",
        ]
    )
    assert code == 3
    assert "fde_kit_stage_unknown" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_module_entry_flag_off(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = os.environ.copy()
    env.pop(FLAG, None)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "packages" / "core"), env.get("PYTHONPATH", "")]
    )
    out = tmp_path / "out"
    got = subprocess.run(
        [
            sys.executable,
            "-m",
            "dms_core.fde_kit",
            "run",
            "--engagement",
            str(FIXTURES / "engagement.yaml"),
            "--out",
            str(out),
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert got.returncode == 2
    assert "fde_deploy_kit_disabled" in got.stderr
    assert not out.exists()
