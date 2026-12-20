"""NL-113 governed write-back. Offline. Flag default off."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from dms_core.writeback.engine import WritebackEngine
from dms_core.writeback.flag import FLAG, enabled
from dms_core.writeback.models import Column, Operation, TargetSchema, WritebackError
from dms_core.writeback.planner import Hop, default_hops
from dms_core.writeback.policy import BlastPolicy
from dms_core.writeback.snapshot import hash_affected
from dms_core.writeback.targets import InMemoryTarget, SQLiteTarget
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def _writeback_routes():
    """Load the router. Prefer the package import; fall back to the file."""
    try:
        from dms_api.routes import writeback as routes
    except (ImportError, ModuleNotFoundError):
        import sys

        path = ROOT / "apps/api/dms_api/routes/writeback.py"
        spec = importlib.util.spec_from_file_location("dms_writeback_routes_nl113", path)
        assert spec is not None and spec.loader is not None
        routes = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = routes
        spec.loader.exec_module(routes)
    return routes


writeback_routes = _writeback_routes()

SCHEMA = TargetSchema(
    name="orders",
    columns=[
        Column("id", "int", primary_key=True),
        Column("status", "string"),
        Column("amount", "number"),
    ],
)
ROWS = [
    {"id": 1, "status": "open", "amount": 10.0},
    {"id": 2, "status": "open", "amount": 20.0},
    {"id": 3, "status": "held", "amount": 5.0},
]
UPDATE_OP = {
    "kind": "update",
    "selector": {"id": 1},
    "changes": {"status": "closed"},
}


class Clock:
    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


class FlipTarget(InMemoryTarget):
    """Writes, then corrupts one field so apply verification fails."""

    def apply(self, operations):  # type: ignore[no-untyped-def]
        super().apply(operations)
        for row in self._rows:
            if row.get("id") == 1:
                row["status"] = "corrupted"


def _target(rows: list[dict[str, Any]] | None = None) -> InMemoryTarget:
    return InMemoryTarget("orders", SCHEMA, rows if rows is not None else ROWS)


def _engine(tmp_path: Path, target: InMemoryTarget | None = None, **kwargs: Any) -> WritebackEngine:
    tgt = target or _target()
    kwargs.setdefault("clock", Clock())
    kwargs.setdefault("authorised_actors", frozenset({"steward"}))
    return WritebackEngine(tmp_path, targets={tgt.name: tgt}, **kwargs)


def _through_confirm(engine: WritebackEngine, op: dict[str, Any] | None = None) -> tuple[Any, str]:
    spec = engine.draft(
        target="orders",
        operations=[op or UPDATE_OP],
        reason="close order 1",
        requested_by="ada",
        actor="ada",
    )
    engine.dry_run(spec.action_id, actor="ada")
    engine.sandbox(spec.action_id, actor="ada")
    engine.blast_check(spec.action_id, actor="ada")
    token, _expires, spec = engine.confirm(spec.action_id, actor="ada")
    return spec, token


def test_flag_is_only_the_digit_1(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in ("", "0", "true", "yes", "on", "01"):
        monkeypatch.setenv(FLAG, value)
        assert enabled() is False
    monkeypatch.setenv(FLAG, "1")
    assert enabled() is True
    monkeypatch.delenv(FLAG, raising=False)
    assert enabled() is False


def test_happy_path_apply_and_rollback(tmp_path: Path) -> None:
    target = _target()
    engine = _engine(tmp_path, target)
    spec, token = _through_confirm(engine)
    before_hash = target.state_hash()
    applied = engine.apply(spec.action_id, token=token, actor="ada")
    assert applied.state == "applied"
    assert target.select({"id": 1})[0]["status"] == "closed"
    assert applied.snapshot_sha256
    rolled = engine.rollback(spec.action_id, actor="ada")
    assert rolled.state == "rolled_back"
    snap = engine._load_snapshot(applied.snapshot_id)
    assert hash_affected(target, snap) == snap.snapshot_sha256
    assert target.select({"id": 1})[0]["status"] == "open"
    assert target.state_hash() == before_hash


def test_dry_run_never_writes(tmp_path: Path) -> None:
    target = _target()
    engine = _engine(tmp_path, target)
    spec = engine.draft(target="orders", operations=[UPDATE_OP], reason="x", requested_by="ada")
    hashed = target.state_hash()
    writes = target.write_count
    engine.dry_run(spec.action_id)
    assert target.state_hash() == hashed
    assert target.write_count == writes
    assert target.select({"id": 1})[0]["status"] == "open"
    assert spec.action_id
    loaded = engine.get(spec.action_id)
    assert loaded.preview is not None
    assert loaded.preview.affected_count == 1
    assert loaded.preview.diff_sha256


def test_sandbox_never_touches_real_target(tmp_path: Path) -> None:
    target = _target()
    engine = _engine(tmp_path, target)
    spec = engine.draft(target="orders", operations=[UPDATE_OP], reason="x", requested_by="ada")
    engine.dry_run(spec.action_id)
    hashed = target.state_hash()
    writes = target.write_count
    engine.sandbox(spec.action_id)
    assert target.state_hash() == hashed
    assert target.write_count == writes
    assert target.select({"id": 1})[0]["status"] == "open"


def test_policy_breaches_block(tmp_path: Path) -> None:
    cases = [
        (BlastPolicy(max_rows=0), "policy_max_rows"),
        (BlastPolicy(max_spend=1.0, spend_field="amount"), "policy_max_spend"),
        (BlastPolicy(allowed_targets=frozenset({"other"})), "policy_target_denied"),
        (BlastPolicy(allowed_operations=frozenset({"insert"})), "policy_operation_denied"),
        (BlastPolicy(deny_delete=True), "policy_delete_denied"),
    ]
    delete_op = {"kind": "delete", "selector": {"id": 1}, "changes": {}}
    for policy, code in cases:
        target = _target()
        engine = _engine(tmp_path / code, target, policy=policy)
        op = delete_op if code == "policy_delete_denied" else UPDATE_OP
        spec = engine.draft(target="orders", operations=[op], reason="x", requested_by="ada")
        engine.dry_run(spec.action_id)
        engine.sandbox(spec.action_id)
        with pytest.raises(WritebackError) as caught:
            engine.blast_check(spec.action_id)
        assert caught.value.code == code
        with pytest.raises(WritebackError):
            engine.confirm(spec.action_id)


def test_token_wrong_diff_expired_reused(tmp_path: Path) -> None:
    clock = Clock()
    target = _target()
    engine = _engine(tmp_path, target, clock=clock, token_ttl_s=60)
    spec, token = _through_confirm(engine)
    target.apply(
        [
            Operation.from_dict(
                {"kind": "update", "selector": {"id": 1}, "changes": {"status": "other"}}
            )
        ]
    )
    with pytest.raises(WritebackError) as caught:
        engine.apply(spec.action_id, token=token, actor="ada")
    assert caught.value.code == "token_diff_mismatch"

    target2 = _target()
    engine2 = _engine(tmp_path / "exp", target2, clock=clock, token_ttl_s=60)
    spec2, token2 = _through_confirm(engine2)
    clock.advance(120)
    with pytest.raises(WritebackError) as caught:
        engine2.apply(spec2.action_id, token=token2, actor="ada")
    assert caught.value.code == "token_expired"

    clock.now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    flip = FlipTarget("orders", SCHEMA, ROWS)
    engine3 = _engine(tmp_path / "reuse", flip, clock=clock, token_ttl_s=60)
    spec3, token3 = _through_confirm(engine3)
    with pytest.raises(WritebackError) as caught:
        engine3.apply(spec3.action_id, token=token3, actor="ada")
    assert caught.value.code == "apply_mismatch"
    with pytest.raises(WritebackError) as caught:
        engine3.apply(spec3.action_id, token=token3, actor="ada")
    assert caught.value.code == "token_reused"


def test_apply_mismatch_triggers_rollback(tmp_path: Path) -> None:
    target = FlipTarget("orders", SCHEMA, ROWS)
    engine = _engine(tmp_path, target)
    spec, token = _through_confirm(engine)
    hashed = InMemoryTarget("orders", SCHEMA, ROWS).state_hash()
    with pytest.raises(WritebackError) as caught:
        engine.apply(spec.action_id, token=token, actor="ada")
    assert caught.value.code == "apply_mismatch"
    assert target.select({"id": 1})[0]["status"] == "open"
    assert target.state_hash() == hashed
    events = (tmp_path / "ledger.jsonl").read_text(encoding="utf-8")
    assert "apply_mismatch" in events


def test_rollback_conflict_detection(tmp_path: Path) -> None:
    target = _target()
    engine = _engine(tmp_path, target)
    spec, token = _through_confirm(engine)
    engine.apply(spec.action_id, token=token, actor="ada")
    target.apply(
        [
            Operation.from_dict(
                {"kind": "update", "selector": {"id": 1}, "changes": {"status": "later"}}
            )
        ]
    )
    with pytest.raises(WritebackError) as caught:
        engine.rollback(spec.action_id, actor="ada")
    assert caught.value.code == "rollback_conflict"
    with pytest.raises(WritebackError) as caught:
        engine.rollback(spec.action_id, force=True, actor="intruder")
    assert caught.value.code == "rollback_force_denied"
    rolled = engine.rollback(spec.action_id, force=True, actor="steward")
    assert rolled.state == "rolled_back"
    assert target.select({"id": 1})[0]["status"] == "open"


def test_ledger_tamper_detection(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    spec, token = _through_confirm(engine)
    engine.apply(spec.action_id, token=token, actor="ada")
    ok = engine.verify_ledger()
    assert ok.ok is True
    assert ok.broken_at is None
    path = tmp_path / "ledger.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 3
    tampered = json.loads(lines[2])
    tampered["actor"] = "forged"
    lines[2] = json.dumps(tampered, sort_keys=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    broken = engine.verify_ledger()
    assert broken.ok is False
    assert broken.broken_at == 3


def test_ai_drafter_fake_harness(tmp_path: Path) -> None:
    payload = {
        "operations": [UPDATE_OP],
        "reason": "close it",
    }

    def fail(_prompt: str) -> str:
        raise WritebackError("harness_hop_failed", 503)

    def ok(prompt: str) -> str:
        assert "<schema>" in prompt
        assert "<question>" in prompt
        return json.dumps(payload)

    hops = [
        Hop("shim", "claude-code", "sonnet", fail),
        Hop("claude_api", "anthropic", "claude-sonnet", ok),
        Hop("cursor_shim", "cursor-agent", "cursor-agent", fail),
    ]
    target = _target()
    writes = target.write_count
    engine = _engine(tmp_path, target, hops=hops)
    spec = engine.draft(
        target="orders",
        plain_text="close order 1",
        requested_by="ada",
        actor="ada",
    )
    assert spec.provenance is not None
    assert spec.provenance.hop == "claude_api"
    assert spec.provenance.fallback_used is True
    assert spec.provenance.provider == "anthropic"
    assert spec.provenance.prompt_sha256
    assert spec.provenance.response_sha256
    assert spec.operations[0].kind == "update"
    assert target.write_count == writes

    def bad(_prompt: str) -> str:
        return "not-json"

    engine_bad = _engine(
        tmp_path / "bad",
        _target(),
        hops=[Hop("shim", "claude-code", "sonnet", bad)],
    )
    hashed = engine_bad.targets["orders"].state_hash()
    with pytest.raises(WritebackError) as caught:
        engine_bad.draft(target="orders", plain_text="anything", requested_by="ada")
    assert caught.value.code == "planner_output_invalid"
    assert engine_bad.targets["orders"].state_hash() == hashed

    engine_down = _engine(
        tmp_path / "down",
        _target(),
        hops=[
            Hop("shim", "claude-code", "sonnet", fail),
            Hop("claude_api", "anthropic", "claude-sonnet", fail),
            Hop("cursor_shim", "cursor-agent", "cursor-agent", fail),
        ],
    )
    with pytest.raises(WritebackError) as caught:
        engine_down.draft(target="orders", plain_text="anything", requested_by="ada")
    assert caught.value.code == "harness_hop_failed"

    order = default_hops()
    assert [hop.hop for hop in order] == ["shim", "claude_api", "cursor_shim"]


def test_sqlite_target_round_trip(tmp_path: Path) -> None:
    path = str(tmp_path / "orders.sqlite")
    target = SQLiteTarget("orders", SCHEMA, path, ROWS)
    engine = _engine(tmp_path / "sql", target)
    spec, token = _through_confirm(engine)
    engine.apply(spec.action_id, token=token, actor="ada")
    assert target.select({"id": 1})[0]["status"] == "closed"
    engine.rollback(spec.action_id, actor="ada")
    assert target.select({"id": 1})[0]["status"] == "open"
    target.close()


def _allow(*, action: str, actor: str | None = None, **_kwargs: object) -> Any:
    del actor
    return type("Decision", (), {"allowed": True, "reason": "test_allow", "action": action})()


def _client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    target: InMemoryTarget | None = None,
) -> tuple[TestClient, WritebackEngine]:
    monkeypatch.setenv(FLAG, flag)
    monkeypatch.setenv("DMS_WRITEBACK_DIR", str(tmp_path))
    monkeypatch.setattr(writeback_routes, "compliance_gate", _allow)
    app = FastAPI()
    engine = _engine(tmp_path, target or _target())
    app.state.writeback_engine = engine
    mounted = writeback_routes.mount_if_enabled(app)
    assert mounted is (flag == "1")
    return TestClient(app), engine


def test_flag_off_routes_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for value in ("", "0", "true"):
        if value:
            monkeypatch.setenv(FLAG, value)
        else:
            monkeypatch.delenv(FLAG, raising=False)
        monkeypatch.setattr(writeback_routes, "compliance_gate", _allow)
        app = FastAPI()
        writeback_routes.mount_if_enabled(app)
        client = TestClient(app)
        assert client.post("/v1/writeback/actions", json={"target": "orders"}).status_code == 404
        assert client.get("/v1/writeback/ledger/verify").status_code == 404


def test_flag_on_routes_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _engine_obj = _client(tmp_path, monkeypatch, "1")
    created = client.post(
        "/v1/writeback/actions",
        json={
            "target": "orders",
            "operations": [UPDATE_OP],
            "reason": "close",
            "requested_by": "ada",
        },
        headers={"X-DMS-Actor": "ada"},
    )
    assert created.status_code == 200, created.text
    action_id = created.json()["action_id"]
    assert created.json()["state"] == "draft"
    assert client.post(f"/v1/writeback/actions/{action_id}/dry-run").status_code == 200
    assert client.post(f"/v1/writeback/actions/{action_id}/sandbox").status_code == 200
    assert client.post(f"/v1/writeback/actions/{action_id}/policy-check").status_code == 200
    confirmed = client.post(f"/v1/writeback/actions/{action_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    token = confirmed.json()["token"]
    assert token.startswith("wb_")
    applied = client.post(f"/v1/writeback/actions/{action_id}/apply", json={"token": token})
    assert applied.status_code == 200, applied.text
    assert applied.json()["state"] == "applied"
    got = client.get(f"/v1/writeback/actions/{action_id}")
    assert got.status_code == 200
    assert "token" not in got.json()
    rolled = client.post(f"/v1/writeback/actions/{action_id}/rollback", json={"force": False})
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["state"] == "rolled_back"
    verify = client.get("/v1/writeback/ledger/verify")
    assert verify.status_code == 200
    assert verify.json()["ok"] is True
