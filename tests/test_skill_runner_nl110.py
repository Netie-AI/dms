"""DMS_SKILL_RUNNER. Digit 1 only. Generic packs, live Pure-AI run, history."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

FRONTMATTER = """\
---
name: inspect-schema
description: Summarize the granted schema of the active Space.
---
Read the schema in context. Write a short summary. Cite only read-only SQL.
"""

HEADINGS = """\
# List columns

Describe each granted table's columns from the schema context.

## Inputs
- question: optional focus

## Steps
- Load the Space schema
- Answer from the schema only
"""

CONNECTOR = {"id": "sql-catalog", "name": "SQL catalog"}


def _write_pack(root: Path) -> Path:
    pack = root / "pack-alpha"
    (pack / "skills" / "inspect-schema").mkdir(parents=True)
    (pack / "skills" / "list-columns").mkdir(parents=True)
    (pack / "connectors").mkdir(parents=True)
    (pack / "README.md").write_text(
        "# Pack Alpha\n\nGeneric Space inspection skills.\n", encoding="utf-8"
    )
    (pack / "skills" / "inspect-schema" / "SKILL.md").write_text(FRONTMATTER, encoding="utf-8")
    (pack / "skills" / "list-columns" / "SKILL.md").write_text(HEADINGS, encoding="utf-8")
    (pack / "connectors" / "catalog.json").write_text(json.dumps(CONNECTOR), encoding="utf-8")
    return pack


def _app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, on: bool):
    from dms_api.app import create_app
    from dms_api.settings import get_settings

    if on:
        monkeypatch.setenv("DMS_SKILL_RUNNER", "1")
    else:
        monkeypatch.delenv("DMS_SKILL_RUNNER", raising=False)
    monkeypatch.setenv("DMS_SKILL_PACKS_DIR", str(tmp_path / "pack-alpha"))
    monkeypatch.setenv("DMS_SKILL_RUNNER_LOG_DIR", str(tmp_path / "runs"))
    get_settings.cache_clear()
    return create_app()


def _client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, on: bool):
    from fastapi.testclient import TestClient

    return TestClient(_app(monkeypatch, tmp_path, on=on))


def test_flag_is_digit_1_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from dms_core.skills.pack_loader import enabled

    monkeypatch.delenv("DMS_SKILL_RUNNER", raising=False)
    assert enabled() is False
    for value in ("0", "true", "yes", "on", "01", ""):
        monkeypatch.setenv("DMS_SKILL_RUNNER", value)
        assert enabled() is False
    monkeypatch.setenv("DMS_SKILL_RUNNER", "1")
    assert enabled() is True
    monkeypatch.setenv("DMS_SKILL_RUNNER", " 1 ")
    assert enabled() is True


def test_flag_off_returns_404(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write_pack(tmp_path)
    client = _client(monkeypatch, tmp_path, on=False)
    assert client.get("/v1/studio/skill-runner/status").status_code == 404
    assert client.get("/v1/studio/skill-runner/packs").status_code == 404
    assert client.get("/v1/studio/skill-runner/runs").status_code == 404
    denied = client.post(
        "/v1/studio/skill-runner/run",
        json={
            "pack_id": "pack-alpha",
            "skill_id": "inspect-schema",
            "space_id": "space-1",
        },
    )
    assert denied.status_code == 404
    assert not (tmp_path / "runs").exists()


def test_loads_temp_pack_with_skills_and_connectors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write_pack(tmp_path)
    monkeypatch.setenv("DMS_SKILL_PACKS_DIR", str(tmp_path / "pack-alpha"))
    from dms_core.skills.pack_loader import load_packs, packs_as_dicts

    packs = load_packs()
    assert len(packs) == 1
    assert packs[0].pack_id == "pack-alpha"
    ids = {skill.skill_id for skill in packs[0].skills}
    assert ids == {"inspect-schema", "list-columns"}
    assert "sql-catalog" in packs[0].declared_connectors
    inspect = next(skill for skill in packs[0].skills if skill.skill_id == "inspect-schema")
    assert inspect.name == "inspect-schema"
    assert "granted schema" in inspect.description
    listed = next(skill for skill in packs[0].skills if skill.skill_id == "list-columns")
    assert listed.name == "List columns"
    assert listed.inputs
    payload = packs_as_dicts(packs)
    assert payload[0]["skills"][0]["declared_connectors"]


def test_path_traversal_is_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    pack = _write_pack(tmp_path)
    outside = tmp_path / "secret.md"
    outside.write_text("# leak\n", encoding="utf-8")
    trap = pack / "skills" / "inspect-schema" / "SKILL.md"
    trap.unlink()
    trap.symlink_to(outside)
    monkeypatch.setenv("DMS_SKILL_PACKS_DIR", str(pack))
    from dms_core.skills.pack_loader import PackPathError, get_skill, load_packs

    packs = load_packs()
    skill_ids = {skill.skill_id for skill in packs[0].skills}
    assert "inspect-schema" not in skill_ids
    with pytest.raises(PackPathError) as missing:
        get_skill("pack-alpha", "inspect-schema", packs=packs)
    assert missing.value.code == "skill_not_found"
    with pytest.raises(PackPathError) as traversal:
        get_skill("../etc", "passwd")
    assert traversal.value.code == "skill_path_rejected"
    with pytest.raises(PackPathError) as nested:
        get_skill("pack-alpha", "../secret")
    assert nested.value.code == "skill_path_rejected"


def test_live_run_mocked_llm_returns_steps_and_audit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cortex_client.gate import ComplianceDecision

    _write_pack(tmp_path)

    def chat(prompt: str) -> str:
        assert "<skill_instructions>" in prompt
        assert "<schema>" in prompt
        assert "warehouse" not in prompt.lower()
        assert "malaysia" not in prompt.lower()
        return json.dumps(
            {
                "answer_markdown": "The Space lists two granted tables.",
                "verified_sql": ["SELECT COUNT(*) AS n FROM items"],
                "recommended_actions": ["Review the remaining grants"],
            }
        )

    def allow(*, action: str, actor: str | None = None, **_kwargs: object) -> ComplianceDecision:
        del actor
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    app = _app(monkeypatch, tmp_path, on=True)
    app.state.skill_runner_chat = chat
    monkeypatch.setattr("dms_api.routes.skill_runner.compliance_gate", allow)
    from fastapi.testclient import TestClient

    client = TestClient(app)
    status = client.get("/v1/studio/skill-runner/status")
    assert status.status_code == 200
    assert status.json() == {"enabled": True, "flag": "DMS_SKILL_RUNNER"}
    packs = client.get("/v1/studio/skill-runner/packs")
    assert packs.status_code == 200
    assert len(packs.json()["packs"][0]["skills"]) == 2
    ran = client.post(
        "/v1/studio/skill-runner/run",
        json={
            "pack_id": "pack-alpha",
            "skill_id": "inspect-schema",
            "space_id": "cccccccc-cccc-cccc-cccc-cccccccccccc",
            "prompt": "Summarize the granted schema.",
            "schema_context": "tables: items(id, name), events(id, item_id)",
            "verified_sql": ["SELECT id FROM items"],
        },
    )
    assert ran.status_code == 200, ran.text
    body = ran.json()
    assert body["status"] == "succeeded"
    assert body["pack_id"] == "pack-alpha"
    assert body["skill_id"] == "inspect-schema"
    assert body["answer_markdown"] == "The Space lists two granted tables."
    assert body["verified_sql"] == ["SELECT COUNT(*) AS n FROM items"]
    assert body["recommended_actions"] == ["Review the remaining grants"]
    assert body["audit_digest"]
    assert len(body["audit_digest"]) == 64
    names = [step["name"] for step in body["steps"]]
    assert names == ["Load Skill", "Inspect Space", "Pure-AI Execute", "Verify Output"]
    assert all(step["status"] == "done" for step in body["steps"])


def test_run_history_persists_and_lists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from cortex_client.gate import ComplianceDecision

    _write_pack(tmp_path)

    def chat(_prompt: str) -> str:
        return json.dumps(
            {
                "answer_markdown": "Done.",
                "verified_sql": [],
                "recommended_actions": [],
            }
        )

    def allow(*, action: str, **_kwargs: object) -> ComplianceDecision:
        return ComplianceDecision(allowed=True, reason="test_allow", action=action)

    app = _app(monkeypatch, tmp_path, on=True)
    app.state.skill_runner_chat = chat
    monkeypatch.setattr("dms_api.routes.skill_runner.compliance_gate", allow)
    from fastapi.testclient import TestClient

    client = TestClient(app)
    first = client.post(
        "/v1/studio/skill-runner/run",
        json={
            "pack_id": "pack-alpha",
            "skill_id": "list-columns",
            "space_id": "space-a",
            "prompt": "List columns.",
        },
    )
    second = client.post(
        "/v1/studio/skill-runner/run",
        json={
            "pack_id": "pack-alpha",
            "skill_id": "inspect-schema",
            "space_id": "space-b",
            "prompt": "Summarize.",
        },
    )
    assert first.status_code == 200
    assert second.status_code == 200
    listed = client.get("/v1/studio/skill-runner/runs")
    assert listed.status_code == 200
    runs = listed.json()["runs"]
    assert len(runs) == 2
    assert runs[0]["run_id"] == second.json()["run_id"]
    scoped = client.get("/v1/studio/skill-runner/runs", params={"space_id": "space-a"})
    assert [row["space_id"] for row in scoped.json()["runs"]] == ["space-a"]
    log = tmp_path / "runs" / "runs.jsonl"
    assert log.is_file()
    lines = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    assert {row["run_id"] for row in lines} == {first.json()["run_id"], second.json()["run_id"]}


def test_existing_skills_library_is_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DMS_SKILLS", raising=False)
    monkeypatch.setenv("DMS_SKILL_RUNNER", "1")
    from dms_api.app import create_app
    from dms_api.settings import get_settings
    from fastapi.testclient import TestClient

    get_settings.cache_clear()
    client = TestClient(create_app())
    assert client.get("/v1/studio/skills/catalog").status_code == 404
    assert client.get("/v1/studio/skill-runner/status").status_code == 200
