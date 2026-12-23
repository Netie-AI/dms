"""EXPL-01 — explain-inference recorder. Flag ``DMS_EXPLAIN``, default off.

On only when the env is the exact digit ``1``. Off, ``attach_explain`` returns
without writing, so envelope bytes match main. On, every answer and every
abstain carries an ``explain`` block from ``ExplainRecorder.snapshot``.

Per-turn, like ``note_turn_grants`` and ``ask_stream.note_stage``. Lanes call
``understood``, ``ontology``, ``attempt``, ``note_check``. ``build_abstain`` and
``build_answer_envelope`` attach the snapshot before the name scrub. ``note_check``
is not a local policy gate: it records which Cortex check ran. The method is not
named ``gate`` because ``tests/invariants/test_boundaries.py`` bans that def
outside ``packages/cortex_client``.

No question-text matching. No model call.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any

FLAG = "DMS_EXPLAIN"
_RESULTS = frozenset({"ok", "refused", "error", "skipped"})
_NEXT_KINDS = frozenset({"askback", "retry", "confirm", "done"})

_current: ContextVar[ExplainRecorder | None] = ContextVar("dms_explain", default=None)


def explain_enabled() -> bool:
    """On only for the exact digit 1. ``true`` / ``yes`` / ``on`` stay off."""
    return os.environ.get(FLAG, "").strip() == "1"


class ExplainRecorder:
    """One turn's inference record. Empty until a lane writes."""

    def __init__(self) -> None:
        self.understood_text = ""
        self.ontology_hits: list[dict[str, str]] = []
        self.tables_named: list[str] = []
        self.attempts: list[dict[str, Any]] = []
        self.missing_items: list[str] = []
        self.next_block: dict[str, Any] | None = None
        self.stages: list[dict[str, Any]] = []
        self.redacted_notes: list[str] = []
        self.row_count: int | None = None
        self.stopped: dict[str, str] | None = None
        self.ontology_version: str = ""

    def understood(self, text: str) -> None:
        raw = str(text or "").strip()
        if raw:
            self.understood_text = raw

    def ontology(self, hits: list[dict[str, str]] | tuple[dict[str, str], ...]) -> None:
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            kind = str(hit.get("kind") or "").strip()
            hid = str(hit.get("id") or "").strip()
            if not kind or not hid:
                continue
            row = {"kind": kind, "id": hid}
            label = str(hit.get("label") or "").strip()
            if label:
                row["label"] = label
            self.ontology_hits.append(row)

    def tables(self, names: list[str] | tuple[str, ...]) -> None:
        seen = {item.casefold() for item in self.tables_named}
        for name in names:
            raw = str(name or "").strip()
            if not raw or raw.casefold() in seen:
                continue
            seen.add(raw.casefold())
            self.tables_named.append(raw)

    def attempt(
        self,
        *,
        by: str = "model",
        role: str = "sql",
        served_model: str | None = None,
        sql: str | None = None,
        gate: str | None = None,
        result: str = "refused",
        reason_code: str | None = None,
        reason_text: str | None = None,
        rows: int | None = None,
        constraint_trace: list[dict[str, Any]] | None = None,
    ) -> None:
        status = result if result in _RESULTS else "refused"
        item: dict[str, Any] = {
            "n": len(self.attempts) + 1,
            "by": str(by or "model"),
            "role": str(role or "sql"),
            "result": status,
        }
        if served_model:
            item["served_model"] = served_model
        if isinstance(sql, str) and sql.strip():
            item["sql"] = sql
        if gate:
            item["gate"] = gate
        if reason_code:
            item["reason_code"] = reason_code
            item["reason_text"] = reason_text or _reason_text(reason_code)
        elif reason_text:
            item["reason_text"] = reason_text
        if rows is not None:
            item["rows"] = rows
        if isinstance(constraint_trace, list) and constraint_trace:
            item["constraint_trace"] = list(constraint_trace)
        self.attempts.append(item)

    def note_check(
        self,
        name: str,
        result: str,
        *,
        reason_code: str | None = None,
        reason_text: str | None = None,
    ) -> None:
        """Stamp the latest attempt's check name, or open a no-SQL attempt."""
        status = result if result in _RESULTS else "refused"
        if self.attempts:
            last = self.attempts[-1]
            last["gate"] = name
            last["result"] = status
            if reason_code:
                last["reason_code"] = reason_code
                last["reason_text"] = reason_text or _reason_text(reason_code)
            return
        self.attempt(
            gate=name,
            result=status,
            reason_code=reason_code,
            reason_text=reason_text,
        )

    def missing(self, items: list[str] | tuple[str, ...] | str) -> None:
        if isinstance(items, str):
            blob = items.strip()
            if blob:
                self.missing_items.append(blob)
            return
        for item in items:
            blob = str(item or "").strip()
            if blob:
                self.missing_items.append(blob)

    def next(
        self,
        kind: str,
        options: list[dict[str, str]] | None = None,
    ) -> None:
        token = str(kind or "").strip() or "retry"
        if token not in _NEXT_KINDS:
            token = "retry"
        block: dict[str, Any] = {"kind": token}
        if options:
            shown: list[dict[str, str]] = []
            for raw in options:
                if not isinstance(raw, dict):
                    continue
                oid = str(raw.get("id") or "").strip()
                label = str(raw.get("label") or "").strip()
                if oid and label:
                    shown.append({"id": oid, "label": label})
            if shown:
                block["options"] = shown
        self.next_block = block

    def stage(
        self,
        name: str,
        status: str = "done",
        *,
        detail: str | None = None,
        t_ms: int | None = None,
    ) -> None:
        row: dict[str, Any] = {"stage": str(name or "").strip(), "status": str(status or "done")}
        if not row["stage"]:
            return
        if detail:
            row["detail"] = detail
        if t_ms is not None:
            row["t_ms"] = int(t_ms)
        self.stages.append(row)

    def redacted(self, note: str) -> None:
        blob = str(note or "").strip()
        if blob:
            self.redacted_notes.append(blob)

    def stop(self, code: str, text: str | None = None) -> None:
        token = str(code or "").strip() or "unspecified"
        self.stopped = {"code": token, "text": text or _reason_text(token)}

    def snapshot(
        self,
        *,
        reason: str = "",
        question: str = "",
        sql: str | None = None,
        stage: str = "",
        abstained: bool = False,
        constraint_trace: list[dict[str, Any]] | None = None,
        row_count: int | None = None,
    ) -> dict[str, Any]:
        """Frozen explain object. Fills understood / stop / next / attempt from the call."""
        if not self.understood_text:
            self.understood(question or "The question as asked.")
        if abstained:
            if reason:
                self.stop(reason)
            elif self.stopped is None:
                self.stop("unspecified")
        if abstained and not self.attempts and (sql or reason):
            self.attempt(
                sql=sql if isinstance(sql, str) else None,
                gate=stage or None,
                result="refused",
                reason_code=reason or None,
                constraint_trace=constraint_trace,
            )
        elif constraint_trace and self.attempts:
            last = self.attempts[-1]
            if "constraint_trace" not in last:
                last["constraint_trace"] = list(constraint_trace)
        if self.next_block is None:
            self.next("retry" if abstained else "done")
        nxt = self.next_block or {"kind": "retry" if abstained else "done"}
        if row_count is not None:
            self.row_count = row_count
        out: dict[str, Any] = {
            "version": 1,
            "understood": self.understood_text,
            "ontology": list(self.ontology_hits),
            "tables": list(self.tables_named),
            "attempts": [dict(item) for item in self.attempts],
            "missing": list(self.missing_items),
            "next": dict(nxt),
            "stages": [dict(item) for item in self.stages],
            "redacted": list(self.redacted_notes),
        }
        if self.row_count is not None:
            out["row_count"] = self.row_count
        elif abstained:
            out["row_count"] = None
        if self.stopped is not None:
            out["stopped_because"] = dict(self.stopped)
        if self.ontology_version:
            out["ontology_version"] = self.ontology_version
        return out


def current() -> ExplainRecorder | None:
    return _current.get()


def recorder() -> ExplainRecorder:
    """Bound recorder, or a fresh one that is not stored."""
    rec = _current.get()
    return rec if rec is not None else ExplainRecorder()


def bind() -> Token[ExplainRecorder | None]:
    return _current.set(ExplainRecorder())


def reset(token: Token[ExplainRecorder | None]) -> None:
    _current.reset(token)


@contextmanager
def turn_recorder() -> Iterator[ExplainRecorder]:
    token = bind()
    try:
        rec = _current.get()
        assert rec is not None
        yield rec
    finally:
        reset(token)


def attach_explain(
    env: dict[str, Any],
    *,
    reason: str = "",
    question: str = "",
    sql: str | None = None,
    stage: str = "",
    constraint_trace: list[dict[str, Any]] | None = None,
) -> None:
    """Write ``env['explain']`` from the turn recorder. No-op when the flag is off."""
    if not explain_enabled() or not isinstance(env, dict):
        return
    rec = recorder()
    existing = env.get("explain")
    if isinstance(existing, dict):
        if not rec.understood_text:
            rec.understood(str(existing.get("understood") or ""))
        if not rec.attempts:
            for item in existing.get("attempts") or []:
                if isinstance(item, dict):
                    rec.attempts.append(dict(item))
        if not rec.ontology_hits:
            rec.ontology([h for h in (existing.get("ontology") or []) if isinstance(h, dict)])
        if not rec.tables_named:
            rec.tables([str(t) for t in (existing.get("tables") or [])])
        if rec.next_block is None and isinstance(existing.get("next"), dict):
            rec.next_block = dict(existing["next"])
        if rec.stopped is None and isinstance(existing.get("stopped_because"), dict):
            rec.stopped = {
                "code": str(existing["stopped_because"].get("code") or ""),
                "text": str(existing["stopped_because"].get("text") or ""),
            }
        if not rec.redacted_notes:
            rec.redacted_notes = [
                str(n) for n in (existing.get("redacted") or []) if str(n).strip()
            ]
        if not rec.stages:
            rec.stages = [
                dict(s) for s in (existing.get("stages") or []) if isinstance(s, dict)
            ]
    sql_used = sql if isinstance(sql, str) and sql.strip() else env.get("sql_used")
    rows = env.get("rows")
    count = len(rows) if isinstance(rows, list) else None
    env["explain"] = rec.snapshot(
        reason=reason,
        question=question or str(env.get("question") or ""),
        sql=sql_used if isinstance(sql_used, str) else None,
        stage=stage,
        abstained=bool(env.get("abstained")),
        constraint_trace=constraint_trace,
        row_count=None if env.get("abstained") else count,
    )


def assert_explain_valid(envelope: dict[str, Any]) -> None:
    """Fail closed on an abstain with no understood / stopped_because / next."""
    if not explain_enabled() and "explain" not in envelope:
        return
    block = envelope.get("explain")
    assert isinstance(block, dict), "explain block required when DMS_EXPLAIN=1"
    assert block.get("version") == 1, "explain.version must be 1"
    assert isinstance(block.get("understood"), str) and block["understood"].strip(), (
        "explain.understood required"
    )
    nxt = block.get("next")
    if envelope.get("abstained"):
        stopped = block.get("stopped_because")
        assert isinstance(stopped, dict), "explain.stopped_because required on abstain"
        assert str(stopped.get("code") or "").strip(), "explain.stopped_because.code required"
        assert str(stopped.get("text") or "").strip(), "explain.stopped_because.text required"
        assert isinstance(nxt, dict) and nxt, (
            "empty explain.next is a contract violation"
        )
        kind = str(nxt.get("kind") or "").strip()
        assert kind, "empty explain.next is a contract violation"
        if kind == "askback":
            options = nxt.get("options")
            assert isinstance(options, list) and options, (
                "explain.next.options required for askback"
            )


def _reason_text(code: str) -> str:
    try:
        from dms_executor.gen_path_refuse import reason_sentence
    except ImportError:
        return (
            "I cannot certify an ontology-grounded query for that question, "
            "so I am not executing one."
        )
    return reason_sentence(code)


__all__ = [
    "FLAG",
    "ExplainRecorder",
    "assert_explain_valid",
    "attach_explain",
    "bind",
    "current",
    "explain_enabled",
    "recorder",
    "reset",
    "turn_recorder",
]
