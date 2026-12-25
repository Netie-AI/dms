"""FDE-ONBOARD-01 (dms#541): confirmed sends, checked question proposals, value notes.

With ``DMS_FDE_ONBOARD`` on, three onboarding steps send only what a person
confirmed. :func:`manifest` runs the real call path with a client that records
and never sends. :func:`run_confirmed` rebuilds that manifest, matches its
digest, and sends through a transport that refuses any other body.

Custody, stated plainly:

- The digest is a plain sha256 of request bodies. It is not a signature
  (CLAUDE.md rule 2) and not a hash chain (rule 3).
- Headers are not covered.
- Other DMS model calls (asks, ``--advice``, review "need", estate drafts) are
  not covered.
- A table or column name could itself be a customer value. A person sees every
  name before confirming.

Questions are stored ``candidate`` and value mappings ``proposed``. Nothing is
used until a steward decides each one.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from dms_executor import onto_propose as op

PROMPTS = Path(__file__).resolve().parents[3] / "prompts" / "fde_onboard"
MAX_QUESTIONS = 20
MAX_GROUPS = 50
STEPS = ("ontology", "questions", "values")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_NOT_COVERED = (
    "--measure asks each kept question through POST /v1/chat/ask, "
    "which sends the product's own ask prompts."
)


class PackRefused(ValueError):
    """A step that was not run. ``code`` names why."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class QuestionDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    question: str
    sql: str


class QuestionsDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    questions: list[QuestionDraft] = []


class ValueDecision(BaseModel):
    model_config = ConfigDict(extra="ignore")
    group_id: str
    same: bool
    target: str = ""


class ValuesDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")
    decisions: list[ValueDecision] = []


class _Recorder:
    """Stands in for the OpenVault client: keeps each body, sends nothing.

    The ValueError reads as ``output_invalid``, so the ontology draft walks its
    whole split tree and every part body is recorded.
    """

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def complete_structured(self, messages: list[Any], schema: type[BaseModel]) -> Any:
        from ao_vendor.llm.ov_client import build_request_body

        self.bodies.append(build_request_body(messages, schema))
        raise ValueError("preview")


def enabled() -> bool:
    return op.confirm_required()


def canonical(value: Any) -> bytes:
    """The bytes httpx sends for ``value``. No key sorting."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@contextmanager
def _serving() -> Iterator[None]:
    from dms_executor.lake_registry import SERVING_ERRORS

    try:
        yield
    except SERVING_ERRORS as exc:
        raise PackRefused("serving_unavailable") from exc


def _build(
    warehouse: Path, tables: Sequence[str], space_id: str
) -> tuple[dict[str, Any], dict[str, tuple[list[Any], type[BaseModel]]], dict[str, Any]]:
    """The manifest, each step's messages and schema, and the raw value groups by id."""
    from ao_vendor.llm.messages import HumanMessage, SystemMessage
    from ao_vendor.llm.ov_client import build_request_body
    from dms_core.ov_chat import direct_enabled, output_budget

    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.space_knowledge import space_knowledge_enabled

    if op.samples_enabled():
        raise PackRefused("samples_on")
    if direct_enabled():
        raise PackRefused("llm_direct_on")
    recorder = _Recorder()
    out = op.propose_space_ontology(warehouse, tables, space_id=space_id, actor="", client=recorder)
    if not recorder.bodies:
        raise PackRefused("onto_propose_off" if out["status"] == "off" else out["reason"])
    content = recorder.bodies[0]["messages"][1]["content"]
    context = json.loads(content)
    # an ENUM type prints its labels, which are cell values
    if any("'" in c["type"] for t in context["tables"] for c in t["columns"]):
        raise PackRefused("type_holds_values")

    version = (PROMPTS / "VERSION").read_text(encoding="utf-8").strip()
    prompts = {
        name: (PROMPTS / name).read_text(encoding="utf-8").strip()
        for name in ("questions.md", "values.md")
    }
    steps: dict[str, tuple[list[Any], type[BaseModel]]] = {
        "questions": (
            [SystemMessage(prompts["questions.md"]), HumanMessage(content)],
            QuestionsDraft,
        )
    }
    skipped: dict[str, str] = {}
    groups: list[dict[str, Any]] = []
    if not space_knowledge_enabled():
        skipped["values"] = "space_knowledge_off"
    else:
        from dms_executor.fde_onboard_checks import outgoing, value_groups

        con = connect_serving(warehouse)
        try:
            groups = value_groups(con, context, space_id=space_id)[:MAX_GROUPS]
        finally:
            con.close()
        if not groups:
            skipped["values"] = "no_value_groups"
        else:
            payload = json.dumps(
                {"value_groups": [outgoing(g) for g in groups]},
                ensure_ascii=False,
                sort_keys=True,
            )
            steps["values"] = (
                [SystemMessage(prompts["values.md"]), HumanMessage(payload)],
                ValuesDraft,
            )

    bodies: dict[str, list[dict[str, Any]]] = {"ontology": recorder.bodies}
    with output_budget(op.DRAFT_MAX_TOKENS):
        for step, (messages, schema) in steps.items():
            bodies[step] = [build_request_body(messages, schema)]
    sends = [
        {"step": step, "sha256": _sha(raw), "bytes": len(raw), "body": body}
        for step in STEPS
        for body in bodies.get(step, [])
        for raw in (canonical(body),)
    ]
    doc = {
        "format": "fde_send/2",
        "space_id": space_id,
        "prompts": {
            "version": version,
            "files": {name: _sha(text.encode("utf-8")) for name, text in prompts.items()},
        },
        "sends": sends,
        "skipped": skipped,
        "not_covered": [_NOT_COVERED],
    }
    return doc, steps, {g["group_id"]: g for g in groups}


def manifest(warehouse: Path, tables: Sequence[str], space_id: str) -> dict[str, Any]:
    """Every body the steps would send, and the digest a person confirms. Sends nothing."""
    with _serving():
        doc, _steps, _groups = _build(warehouse, tables, space_id)
    return {"sha256": _sha(canonical(doc)), "manifest": doc}


def _client(allowed: set[str]) -> Any:
    """An OpenVault client that refuses any body whose sha256 is not in ``allowed``."""
    from ao_vendor.llm import ov_client

    def transport(url: str, headers: dict[str, str], body: dict[str, Any]) -> Any:
        if _sha(canonical(body)) not in allowed:
            raise ov_client.AoLlmError("send_not_confirmed")
        return ov_client.default_transport(url, headers, body)

    return ov_client.OpenVaultOntologyClient(transport)


def run_confirmed(
    step: str,
    warehouse: Path,
    tables: Sequence[str],
    space_id: str,
    *,
    confirmed_sha256: str,
    actor: str,
    tenant_id: str,
) -> dict[str, Any]:
    """Send one step, only if the manifest still hashes to what was confirmed."""
    from ao_vendor.llm.ov_client import AoLlmError
    from dms_core.ov_chat import output_budget

    if not _DIGEST.fullmatch(confirmed_sha256):
        raise PackRefused("pack_not_confirmed")
    with _serving():
        doc, steps, groups = _build(warehouse, tables, space_id)
        if _sha(canonical(doc)) != confirmed_sha256:
            raise PackRefused("pack_changed")
        if step in doc["skipped"]:
            return {
                "status": "off",
                "reason": doc["skipped"][step],
                "served": False,
                "items": [],
                "dropped": {},
            }
        client = _client({s["sha256"] for s in doc["sends"] if s["step"] == step})
        if step == "ontology":
            return op.draft_space_ontology(
                warehouse,
                tables,
                space_id=space_id,
                actor=actor,
                tenant_id=tenant_id,
                client=client,
                trigger=f"onboard:{confirmed_sha256}",
            )
        messages, schema = steps[step]
        reply: Any = None
        failed = ""
        try:
            with output_budget(op.DRAFT_MAX_TOKENS):
                reply = client.complete_structured(messages, schema)
        except AoLlmError as exc:
            failed = exc.code
        except ValueError:
            failed = "output_invalid"
        if step == "questions":
            return _questions(
                reply,
                failed,
                warehouse,
                tables,
                space_id,
                actor=actor,
                version=doc["prompts"]["version"],
            )
        return _values(reply, failed, groups, warehouse, space_id, actor=actor)


def _result(items: list[dict[str, Any]], dropped: Mapping[str, int], failed: str) -> dict[str, Any]:
    reason = failed or ("" if items else "nothing_survived_checks")
    return {
        "status": "refused" if reason else "proposed",
        "reason": reason,
        "served": False,
        "items": items,
        "dropped": dict(dropped),
    }


def _questions(
    reply: QuestionsDraft | None,
    failed: str,
    warehouse: Path,
    tables: Sequence[str],
    space_id: str,
    *,
    actor: str,
    version: str,
) -> dict[str, Any]:
    """Check each drafted statement on the lake and store the survivors ``candidate``."""
    from dms_executor.fde_onboard_checks import question_reason
    from dms_executor.semantic_import import store
    from dms_executor.verified_queries import normalize_verified_question

    drafts = reply.questions[:MAX_QUESTIONS] if reply else []
    items: list[dict[str, Any]] = []
    dropped: Counter[str] = Counter()
    for draft in drafts:
        text = draft.question.strip()
        key = normalize_verified_question(text)
        same = [
            row
            for row in store.example_rows(warehouse, space_id)
            if normalize_verified_question(row["question"]) == key
        ]
        if any(row["status"] != "candidate" for row in same):
            dropped["already_decided"] += 1
            continue
        code, statement, rows = question_reason(
            draft.sql, space_id=space_id, warehouse=warehouse, grantable=set(tables)
        )
        if code:
            dropped[code] += 1
            continue
        asset_id = next(
            (
                row["asset_id"]
                for row in same
                if row["sql"] == statement and row["provenance"].startswith(store.ONBOARD_PREFIX)
            ),
            "",
        )
        if not asset_id:
            try:
                (asset_id,) = store.write_examples(
                    [{"question": text, "sql": statement}],
                    space_id=space_id,
                    warehouse=warehouse,
                    actor=actor,
                    provenance=store.ONBOARD_PREFIX + version,
                )
            except ValueError as exc:
                dropped[str(exc)] += 1
                continue
        items.append({"id": asset_id, "question": text, "sql": statement, "rows": rows})
    return {**_result(items, dropped, failed), "drafted": len(drafts)}


def _values(
    reply: ValuesDraft | None,
    failed: str,
    groups: Mapping[str, Mapping[str, Any]],
    warehouse: Path,
    space_id: str,
    *,
    actor: str,
) -> dict[str, Any]:
    """Store each same-value decision as a ``proposed`` note. No value in the result."""
    from dms_executor.fde_onboard_checks import note_body
    from dms_executor.space_knowledge import list_notes, propose_note

    notes = {n["body"]: n for n in list_notes(space_id=space_id, path=warehouse)}
    items: list[dict[str, Any]] = []
    dropped: Counter[str] = Counter()
    for decision in reply.decisions if reply else []:
        group = groups.get(decision.group_id)
        if group is None:
            dropped["unknown_group"] += 1
            continue
        if not decision.same:
            dropped["model_says_distinct"] += 1
            continue
        code, body = note_body(group, decision.target)
        if code:
            dropped[code] += 1
            continue
        note = notes.get(body)
        if note is not None and note["status"] == "approved":
            dropped["already_decided"] += 1
            continue
        if note is None:
            try:
                note = propose_note(space_id=space_id, body=body, actor=actor, path=warehouse)
            except ValueError as exc:
                dropped[str(exc)] += 1
                continue
            notes[body] = note
        items.append(
            {
                "note_id": note["note_id"],
                "table": group["table"],
                "column": group["column"],
                "folds": group["folds"],
                "spellings": len(group["members"]),
            }
        )
    return _result(items, dropped, failed)


def decide_question(
    asset_id: str,
    warehouse: Path,
    tables: Sequence[str],
    space_id: str,
    *,
    decision: str,
    actor: str,
) -> dict[str, Any]:
    """A steward's approve or revoke of one onboarding question."""
    from dms_executor.fde_onboard_checks import question_reason
    from dms_executor.semantic_import import flags, store

    status = {"approve": "approved", "revoke": "revoked"}[decision]
    with _serving():
        rows = store.example_rows(warehouse, space_id)
        row = next((r for r in rows if r["asset_id"] == asset_id), None)
        if row is None or not row["provenance"].startswith(store.ONBOARD_PREFIX):
            raise PackRefused("question_not_found")
        if status == "approved":
            if row["status"] != "candidate":
                raise PackRefused("question_not_pending")
            # the data may have moved since the question was proposed
            code, _statement, _rows = question_reason(
                row["sql"], space_id=space_id, warehouse=warehouse, grantable=set(tables)
            )
            if code:
                raise PackRefused(code)
        if not store.set_example_status(
            asset_id, space_id=space_id, status=status, actor=actor, warehouse=warehouse
        ):
            raise PackRefused("question_not_pending")
    return {
        "asset_id": asset_id,
        "status": status,
        "used_in_answers": status == "approved" and flags.enabled(),
    }
