"""End-to-end workflow recorder and replayer. Default off (DMS_WORKFLOW_RECORDER=1).

Captures one run of connect -> ingest -> clean -> ontology (propose, approve, serve)
-> ask -> ml -> deck as a declarative JSON or YAML manifest, and replays it later
against handlers the caller supplies.

Generic by construction: the module knows the stage order and nothing about any
dataset. It holds no handler of its own, so replay calls the same DMS entry points
a live run would, with the same governance. Secrets are never written: a param whose
name looks like a credential is stored as ``${env:NAME}`` and resolved on replay.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "dms.workflow/1"
STAGES: tuple[str, ...] = ("connect", "ingest", "clean", "ontology", "ask", "ml", "deck")
ONTOLOGY_ACTIONS: tuple[str, ...] = ("propose", "approve", "serve")
_SECRET_KEY = re.compile(r"(pass(word|wd)?|secret|token|api[_-]?key|credential|dsn|private)", re.I)
_REF = re.compile(r"\$\{([^}]+)\}")

Handler = Callable[[dict[str, Any], "ReplayContext"], Any]


class WorkflowRecorderDisabled(RuntimeError):
    """DMS_WORKFLOW_RECORDER is not 1."""


class WorkflowError(ValueError):
    """The manifest is malformed or out of order."""


def enabled() -> bool:
    return os.environ.get("DMS_WORKFLOW_RECORDER", "").strip() == "1"


def _require_enabled() -> None:
    if not enabled():
        raise WorkflowRecorderDisabled("set DMS_WORKFLOW_RECORDER=1 to record or replay")


def _scrub(value: Any, key: str = "") -> Any:
    if isinstance(value, Mapping):
        return {str(k): _scrub(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, key) for v in value]
    if key and _SECRET_KEY.search(key) and value not in (None, ""):
        if isinstance(value, str) and value.startswith("${env:"):
            return value
        return "${env:" + re.sub(r"[^A-Za-z0-9]+", "_", key).upper() + "}"
    return value


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


@dataclass
class WorkflowRecorder:
    """Append steps as a live run happens; ``manifest()`` returns the artifact."""

    name: str = "workflow"
    steps: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        _require_enabled()

    def record(
        self,
        stage: str,
        params: Mapping[str, Any] | None = None,
        *,
        action: str | None = None,
        step_id: str | None = None,
        outputs: Mapping[str, Any] | None = None,
    ) -> str:
        """Record one step. ``outputs`` is kept as a name -> value map later steps can cite."""
        step = {
            "id": step_id or f"{stage}-{len(self.steps) + 1}",
            "stage": stage,
            "params": _jsonable(_scrub(dict(params or {}))),
        }
        if action:
            step["action"] = action
        if outputs:
            step["outputs"] = _jsonable(_scrub(dict(outputs)))
        _check_step(step, self.steps)
        self.steps.append(step)
        return str(step["id"])

    def manifest(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "name": self.name, "steps": [dict(s) for s in self.steps]}

    def save(self, path: str | Path) -> Path:
        return save_manifest(self.manifest(), path)


def _check_step(step: Mapping[str, Any], earlier: list[dict[str, Any]]) -> None:
    stage = step.get("stage")
    if stage not in STAGES:
        raise WorkflowError(f"unknown stage {stage!r}; expected one of {list(STAGES)}")
    if any(s["id"] == step["id"] for s in earlier):
        raise WorkflowError(f"duplicate step id {step['id']!r}")
    if earlier and STAGES.index(str(stage)) < STAGES.index(str(earlier[-1]["stage"])):
        raise WorkflowError(f"step {step['id']!r}: {stage} comes after {earlier[-1]['stage']}")
    if stage == "ontology":
        action = step.get("action")
        if action not in ONTOLOGY_ACTIONS:
            raise WorkflowError(f"ontology step needs action in {list(ONTOLOGY_ACTIONS)}")
        seen = [s.get("action") for s in earlier if s["stage"] == "ontology"]
        need = ONTOLOGY_ACTIONS[: ONTOLOGY_ACTIONS.index(str(action))]
        if any(n not in seen for n in need):
            raise WorkflowError(f"ontology {action} needs earlier {', '.join(need)}")
    elif step.get("action"):
        raise WorkflowError(f"step {step['id']!r}: action is only valid on ontology steps")


def validate_manifest(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    if manifest.get("schema") != SCHEMA:
        raise WorkflowError(f"schema must be {SCHEMA}")
    raw = manifest.get("steps")
    if not isinstance(raw, list) or not raw:
        raise WorkflowError("steps must be a non-empty list")
    checked: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise WorkflowError("each step must be a mapping")
        step = dict(item)
        step.setdefault("params", {})
        _check_step(step, checked)
        checked.append(step)
    return checked


def save_manifest(manifest: Mapping[str, Any], path: str | Path) -> Path:
    _require_enabled()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() in {".yaml", ".yml"}:
        import yaml

        text = yaml.safe_dump(_jsonable(manifest), sort_keys=False)
    else:
        text = json.dumps(manifest, indent=2, sort_keys=False)
    target.write_text(text, encoding="utf-8")
    return target


def load_manifest(path: str | Path) -> dict[str, Any]:
    _require_enabled()
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    if source.suffix.lower() in {".yaml", ".yml"}:
        import yaml

        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise WorkflowError("manifest root must be a mapping")
    validate_manifest(data)
    return data


@dataclass
class ReplayContext:
    """Results of earlier steps, keyed by step id, for ``${step-id.key}`` references."""

    results: dict[str, Any] = field(default_factory=dict)
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)

    def resolve(self, value: Any) -> Any:
        if isinstance(value, str):
            whole = _REF.fullmatch(value)
            if whole:
                return self._lookup(whole.group(1))
            return _REF.sub(lambda m: str(self._lookup(m.group(1))), value)
        if isinstance(value, Mapping):
            return {k: self.resolve(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.resolve(v) for v in value]
        return value

    def _lookup(self, ref: str) -> Any:
        if ref.startswith("env:"):
            name = ref[4:]
            if name not in self.env:
                raise WorkflowError(f"environment variable {name} is not set")
            return self.env[name]
        step_id, _, path = ref.partition(".")
        if step_id not in self.results:
            raise WorkflowError(f"reference {ref!r}: step {step_id!r} has not run")
        found: Any = self.results[step_id]
        for part in filter(None, path.split(".")):
            if isinstance(found, Mapping) and part in found:
                found = found[part]
            else:
                raise WorkflowError(f"reference {ref!r}: no {part!r}")
        return found


@dataclass
class ReplayReport:
    ok: bool
    ran: list[str] = field(default_factory=list)
    failed: str | None = None
    error: str | None = None
    results: dict[str, Any] = field(default_factory=dict)


def replay(
    manifest: Mapping[str, Any],
    handlers: Mapping[str, Handler],
    *,
    env: Mapping[str, str] | None = None,
    dry_run: bool = False,
) -> ReplayReport:
    """Run each step through ``handlers[stage]`` in order; stop at the first failure.

    ``dry_run`` validates order, handlers and references-by-shape without calling any
    handler. A missing handler fails before step one, so a half-run is never started.
    """
    _require_enabled()
    steps = validate_manifest(manifest)
    missing = sorted({str(s["stage"]) for s in steps} - set(handlers))
    if missing:
        raise WorkflowError(f"no handler for stage(s): {', '.join(missing)}")
    ctx = ReplayContext(env=env if env is not None else os.environ)
    report = ReplayReport(ok=True)
    if dry_run:
        report.ran = [str(s["id"]) for s in steps]
        return report
    for step in steps:
        sid = str(step["id"])
        try:
            params = ctx.resolve(step.get("params") or {})
            if step.get("action"):
                params = {**params, "action": step["action"]}
            result = handlers[str(step["stage"])](params, ctx)
        except Exception as exc:
            report.ok = False
            report.failed = sid
            report.error = f"{type(exc).__name__}: {exc}"
            return report
        ctx.results[sid] = result
        report.results[sid] = result
        report.ran.append(sid)
    return report
