"""Live Pure-AI skill runner. Dataset-agnostic. Default off.

Builds a prompt from a loaded ``SKILL.md``, the caller's question, and the
active Space schema/verified-SQL context, then calls the existing
``dms_core.ov_chat.post_chat`` harness (``DMS_LLM_DIRECT=1`` CLI shim first,
Claude API hop fallback — no new key, no ``OPENVAULT_URL`` required in
direct mode). The model writes the answer. This module only supplies
context, a structured output shape, a read-only SQL check, and an
append-only run log.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_core.skills.pack_loader import (
    FLAG,
    PackPathError,
    SkillRecord,
    enabled,
    get_skill,
)

LOG_DIR_ENV = "DMS_SKILL_RUNNER_LOG_DIR"
EGRESS_ROLE = "reason"

STEP_LOAD = "Load Skill"
STEP_INSPECT = "Inspect Space"
STEP_EXECUTE = "Pure-AI Execute"
STEP_VERIFY = "Verify Output"

ChatFn = Callable[[str], str]
ExecuteFn = Callable[[str, str], Mapping[str, Any]]

_WRITE = re.compile(
    r"\b(?:insert|update|delete|drop|alter|truncate|copy|grant|attach|create|merge|replace)\b",
    re.I,
)
_NUM = re.compile(r"(?<![A-Za-z_])\d+(?:[.,]\d+)?")
#: One whole figure: thousands groups or a plain digit run, with its decimals.
_FIGURE = re.compile(r"(?<![A-Za-z_\d])(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?")

_FENCE = re.compile(r"```(?:sql|json|markdown)?\s*([\s\S]*?)```", re.IGNORECASE)
_LOCK = threading.Lock()
_MEMORY_CAP = 100
_SQL_CAP = 12
_ACTION_CAP = 8
_ANSWER_CAP = 16_000
_CONTEXT_CAP = 8_000
_PROMPT_CAP = 24_000

_SYSTEM = (
    "You run one skill from a generic skill pack against the active Space. "
    "Use only the schema, verified SQL, and skill instructions in the context. "
    "Write the answer from that context. Do not invent a figure. "
    "If the schema is missing, say what is missing and ask what to connect. "
    "Return a JSON object with keys answer_markdown (markdown the user can read), "
    "verified_sql (an array of single read-only SELECT statements you used or "
    "propose), and recommended_actions (short next steps). "
    "Each SQL statement must be one SELECT or WITH query. Do not write INSERT, "
    "UPDATE, DELETE, or DDL."
)


@dataclass
class SkillStep:
    name: str
    status: str
    detail: str = ""


@dataclass
class SkillRunResult:
    run_id: str
    pack_id: str
    skill_id: str
    space_id: str
    status: str
    steps: list[SkillStep] = field(default_factory=list)
    answer_markdown: str = ""
    verified_sql: list[str] = field(default_factory=list)
    recommended_actions: list[str] = field(default_factory=list)
    audit_digest: str = ""
    created_at: str = ""
    proof: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_MEMORY: list[SkillRunResult] = []


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def log_dir() -> Path:
    env = os.environ.get(LOG_DIR_ENV, "").strip()
    if env:
        return Path(env)
    return Path(tempfile.gettempdir()) / "dms-skill-runner"


def _log_path() -> Path:
    return log_dir() / "runs.jsonl"


def _step(name: str, status: str, detail: str = "") -> SkillStep:
    return SkillStep(name=name, status=status, detail=detail[:400])


def default_chat(prompt: str) -> str:
    """One completion through the shared ``post_chat`` harness."""
    from dms_core.ov_chat import Egress, Sends, post_chat, reply_content

    body: dict[str, Any] = {
        "role": EGRESS_ROLE,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 4096,
    }
    reply = post_chat(
        body,
        egress=Egress(
            role=EGRESS_ROLE,
            sends=frozenset({Sends.QUESTION, Sends.SCHEMA, Sends.DOCS}),
        ),
        upstream_s=60.0,
    )
    content = reply_content(reply)
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return json.dumps(content)
    if isinstance(reply, str):
        return reply
    return json.dumps(reply) if reply is not None else ""


def _single_statement(sql: str) -> str:
    text = (sql or "").strip().rstrip(";").strip()
    if not text or ";" in text or len(text) > 4000:
        return ""
    return text


def _candidate_sql(sql: str) -> bool:
    """One SELECT/WITH statement. Write verbs are rejected later at verify."""
    text = _single_statement(sql)
    if not text:
        return False
    return text.split(None, 1)[0].lower() in {"select", "with"}


def _readonly_sql(sql: str) -> bool:
    """Limit: one SELECT/WITH statement with no write verbs. Not a domain rule."""
    if not _candidate_sql(sql):
        return False
    return _WRITE.search(_single_statement(sql)) is None


def figures_backed(text: str, rows: Sequence[Mapping[str, Any]]) -> bool:
    """E9: every figure in the answer is a row value, never a piece of one.

    A number matches a numeric cell rounded to the decimals the answer shows
    (the same rule as the answer envelope), or a number written in a text cell
    exactly.
    """
    from dms_core.pii import renders_figure, visible_figures

    figures = visible_figures(list(rows))
    written = {
        match.group(0).replace(",", "")
        for row in rows
        for cell in row.values()
        if isinstance(cell, str)
        for match in _FIGURE.finditer(cell)
    }
    body = text or ""
    for match in _FIGURE.finditer(body):
        token = match.group(0).replace(",", "")
        start = match.start()
        if token in written:
            continue
        if start and body[start - 1] == "-" and (start == 1 or not body[start - 2].isalnum()):
            token = "-" + token
        if not renders_figure(token, figures):
            return False
    return True


def _str_list(value: Any, *, cap: int) -> list[str]:
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if not isinstance(value, Sequence) or isinstance(value, (bytes, bytearray)):
        return []
    out: list[str] = []
    for item in value:
        text = str(item).strip() if item is not None else ""
        if text:
            out.append(text[:2000])
        if len(out) >= cap:
            break
    return out


def _unfence(text: str) -> str:
    match = _FENCE.search(text or "")
    if not match:
        return (text or "").strip()
    return match.group(1).strip()


def _extract_sql_fences(text: str) -> list[str]:
    found: list[str] = []
    for match in _FENCE.finditer(text or ""):
        block = match.group(1).strip()
        if _candidate_sql(block):
            found.append(block.rstrip(";").strip())
        if len(found) >= _SQL_CAP:
            break
    return found


def parse_model_output(text: str) -> tuple[str, list[str], list[str]]:
    """Structured JSON when the model sent it, else markdown plus SQL fences."""
    raw = (text or "").strip()
    candidate = _unfence(raw) if raw.startswith("```") else raw
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        answer = str(data.get("answer_markdown") or data.get("answer") or "").strip()
        sql = [
            item
            for item in _str_list(data.get("verified_sql"), cap=_SQL_CAP)
            if _candidate_sql(item)
        ]
        actions = _str_list(data.get("recommended_actions"), cap=_ACTION_CAP)
        if not answer:
            answer = raw
        if not sql:
            sql = _extract_sql_fences(answer)
        return answer[:_ANSWER_CAP], sql, actions
    return raw[:_ANSWER_CAP], _extract_sql_fences(raw), []


def build_prompt(
    skill: SkillRecord,
    *,
    question: str,
    inputs: Mapping[str, Any] | None = None,
    space_id: str,
    space_name: str = "",
    schema_context: str = "",
    verified_sql: Sequence[str] | None = None,
) -> str:
    """Stable skill + schema first; the user question last (PROMPT_GUIDE)."""
    input_lines: list[str] = []
    if inputs:
        for key in sorted(inputs):
            value = inputs[key]
            if value is None:
                continue
            text = str(value).strip()
            if text:
                input_lines.append(f"{key}: {text[:500]}")
    sql_blocks = [item.strip() for item in (verified_sql or []) if str(item).strip()]
    parts = [
        "<skill_instructions>",
        skill.instructions_markdown[:_CONTEXT_CAP],
        "</skill_instructions>",
        "<space>",
        f"space_id: {space_id}",
    ]
    if space_name:
        parts.append(f"space_name: {space_name}")
    parts.extend(
        [
            "<schema>",
            (schema_context or "(no schema context supplied)").strip()[:_CONTEXT_CAP],
            "</schema>",
            "<verified_sql>",
            "\n\n".join(sql_blocks)[:_CONTEXT_CAP] if sql_blocks else "(none)",
            "</verified_sql>",
            "</space>",
        ]
    )
    if input_lines:
        parts.extend(["<inputs>", "\n".join(input_lines)[:2000], "</inputs>"])
    parts.extend(
        [
            "<question>",
            (question or "").strip() or f"Run the skill {skill.name}.",
            "</question>",
            "Return JSON with keys answer_markdown, verified_sql, recommended_actions.",
        ]
    )
    prompt = "\n".join(parts)
    return prompt[:_PROMPT_CAP]


def _audit_digest(result: SkillRunResult) -> str:
    blob = "|".join(
        [
            result.run_id,
            result.pack_id,
            result.skill_id,
            result.space_id,
            result.status,
            result.answer_markdown,
            "\n".join(result.verified_sql),
        ]
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def persist_run(result: SkillRunResult) -> None:
    """Append one run. ponytail: process lock + JSONL. Upgrade: file lock."""
    with _LOCK:
        _MEMORY.append(result)
        del _MEMORY[:-_MEMORY_CAP]
        path = _log_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(result.as_dict(), ensure_ascii=False) + "\n")
        except OSError:
            return


def _from_dict(row: Mapping[str, Any]) -> SkillRunResult | None:
    run_id = str(row.get("run_id") or "").strip()
    if not run_id:
        return None
    steps: list[SkillStep] = []
    raw_steps = row.get("steps")
    if isinstance(raw_steps, list):
        for item in raw_steps:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            steps.append(
                SkillStep(
                    name=name[:80],
                    status=str(item.get("status") or "")[:32],
                    detail=str(item.get("detail") or "")[:400],
                )
            )
    return SkillRunResult(
        run_id=run_id[:80],
        pack_id=str(row.get("pack_id") or "")[:80],
        skill_id=str(row.get("skill_id") or "")[:80],
        space_id=str(row.get("space_id") or "")[:200],
        status=str(row.get("status") or "")[:32],
        steps=steps,
        answer_markdown=str(row.get("answer_markdown") or "")[:_ANSWER_CAP],
        verified_sql=_str_list(row.get("verified_sql"), cap=_SQL_CAP),
        recommended_actions=_str_list(row.get("recommended_actions"), cap=_ACTION_CAP),
        audit_digest=str(row.get("audit_digest") or "")[:64],
        created_at=str(row.get("created_at") or "")[:40],
        proof=row.get("proof") is True,
    )


def list_runs(*, space_id: str | None = None, limit: int = 20) -> list[SkillRunResult]:
    """Newest first. File is the source; memory covers a failed disk write."""
    cap = max(1, min(int(limit), 50))
    rows: list[SkillRunResult] = []
    path = _log_path()
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines[-_MEMORY_CAP:]:
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, Mapping):
                continue
            parsed = _from_dict(payload)
            if parsed is not None:
                rows.append(parsed)
    if not rows:
        with _LOCK:
            rows = list(_MEMORY)
    if space_id:
        want = space_id.strip()
        rows = [row for row in rows if row.space_id == want]
    rows.reverse()
    return rows[:cap]


def _verify_sql(
    statements: Sequence[str],
    *,
    space_id: str,
    answer: str,
    execute: ExecuteFn | None,
) -> tuple[list[str], list[Mapping[str, Any]], bool, str]:
    """Execute read-only SQL. Proof is true only when rows back every figure."""
    if not statements:
        return [], [], False, "no sql to execute"
    if execute is None:
        return [], [], False, "execute_unavailable"
    ran: list[str] = []
    rows_all: list[Mapping[str, Any]] = []
    errors: list[str] = []
    for sql in statements:
        if not _readonly_sql(sql):
            errors.append("not_readonly")
            continue
        try:
            out = execute(sql, space_id)
        except Exception as exc:
            errors.append((str(exc) or type(exc).__name__)[:200])
            continue
        if not isinstance(out, Mapping) or not out.get("ok"):
            err = "execute_failed"
            if isinstance(out, Mapping):
                err = str(out.get("error") or err)
            errors.append(err[:200])
            continue
        raw_rows = out.get("rows")
        if isinstance(raw_rows, list):
            rows_all.extend(item for item in raw_rows if isinstance(item, Mapping))
        ran.append(sql)
    if not ran:
        detail = "no statement executed"
        if errors:
            detail = f"{detail}; {errors[0]}"
        return [], [], False, detail
    proof = figures_backed(answer, rows_all)
    detail = f"{len(ran)} statement(s) executed"
    if not proof:
        detail = f"{detail}; figures unbacked"
    return ran, rows_all, proof, detail


def run_skill(
    *,
    pack_id: str,
    skill_id: str,
    space_id: str,
    question: str = "",
    inputs: Mapping[str, Any] | None = None,
    schema_context: str = "",
    verified_sql: Sequence[str] | None = None,
    space_name: str = "",
    chat: ChatFn | None = None,
    execute: ExecuteFn | None = None,
) -> SkillRunResult:
    """Load, inspect, complete, verify. Always returns a structured result."""
    created = _now()
    run_id = str(uuid.uuid4())
    steps = [
        _step(STEP_LOAD, "pending"),
        _step(STEP_INSPECT, "pending"),
        _step(STEP_EXECUTE, "pending"),
        _step(STEP_VERIFY, "pending"),
    ]
    result = SkillRunResult(
        run_id=run_id,
        pack_id=pack_id,
        skill_id=skill_id,
        space_id=space_id,
        status="running",
        steps=steps,
        created_at=created,
    )
    try:
        skill = get_skill(pack_id, skill_id)
    except PackPathError as exc:
        steps[0] = _step(STEP_LOAD, "failed", exc.code)
        result.status = "failed"
        result.answer_markdown = f"The skill could not be loaded ({exc.code})."
        result.audit_digest = _audit_digest(result)
        persist_run(result)
        return result
    steps[0] = _step(STEP_LOAD, "done", skill.name)
    space_detail = space_name or space_id
    if schema_context.strip():
        space_detail = f"{space_detail}: granted schema loaded"
    elif verified_sql:
        space_detail = f"{space_detail}: verified SQL loaded"
    else:
        space_detail = f"{space_detail}: no granted tables"
    steps[1] = _step(STEP_INSPECT, "done", space_detail)
    prompt = build_prompt(
        skill,
        question=question,
        inputs=inputs,
        space_id=space_id,
        space_name=space_name,
        schema_context=schema_context,
        verified_sql=verified_sql,
    )
    adapter = chat or default_chat
    try:
        raw = adapter(prompt)
    except Exception as exc:
        code = getattr(exc, "code", None)
        detail = str(code or type(exc).__name__)
        steps[2] = _step(STEP_EXECUTE, "failed", detail)
        steps[3] = _step(STEP_VERIFY, "failed", "execute_failed")
        result.status = "failed"
        result.answer_markdown = "The model call failed. Nothing was invented."
        result.audit_digest = _audit_digest(result)
        persist_run(result)
        return result
    steps[2] = _step(STEP_EXECUTE, "done", "completion received")
    answer, sql, actions = parse_model_output(raw if isinstance(raw, str) else str(raw))
    ran, rows, proof, verify_detail = _verify_sql(
        sql,
        space_id=space_id,
        answer=answer,
        execute=execute,
    )
    if ran and not proof:
        answer = "I cannot state a figure that is not in the query result."
    elif not ran and _NUM.search(answer or ""):
        answer = "No query ran, so this run cannot state a figure."
        proof = False
    if sql and not ran:
        steps[3] = _step(STEP_VERIFY, "failed", verify_detail)
        result.status = "failed"
    else:
        steps[3] = _step(STEP_VERIFY, "done", verify_detail)
        result.status = "succeeded"
    result.answer_markdown = answer
    result.verified_sql = ran
    result.recommended_actions = actions
    result.proof = proof
    result.audit_digest = _audit_digest(result)
    persist_run(result)
    return result


__all__ = [
    "EGRESS_ROLE",
    "FLAG",
    "LOG_DIR_ENV",
    "STEP_EXECUTE",
    "STEP_INSPECT",
    "STEP_LOAD",
    "STEP_VERIFY",
    "ChatFn",
    "ExecuteFn",
    "SkillRunResult",
    "SkillStep",
    "build_prompt",
    "default_chat",
    "enabled",
    "figures_backed",
    "get_skill",
    "list_runs",
    "parse_model_output",
    "persist_run",
    "run_skill",
]
