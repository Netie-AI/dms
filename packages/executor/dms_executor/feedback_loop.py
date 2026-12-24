"""UX-FEEDBACK-01. Answer feedback, behind ``DMS_FEEDBACK_LOOP``.

The flag defaults to off. Off, nothing is stored and nothing is retrieved.
On, Yes on a served governed answer, or steward approval of a fix, stores the
question and the SQL as a writer example. Lookup never replays that row, and the
Space bench never takes it as gold. Thumbs-down, a failed ask, and Report a
problem file a pipeline-failure record the runs page can show.

CONFIRM-YES-01 (#645). A Yes names an answer (audit id + sha of the SQL it
showed). The question and SQL filed are the ones recorded here at serve time;
the client never supplies SQL for a Yes. A statement that answered two different
questions is not filed. Abstains, reconfirm offers, clarify cards, and
reconfirm-run answers are never recorded, so they never get a Yes. Fix it and
steward approval run the held-SQL door's gates (``validated_sql_reason``,
``serve_gap``, ``validate_compiled_sql``, then ``run_readonly``). Question text
is not scanned for phrases; the only question check is the existing sqlglot
``question_is_destructive``.

# ponytail: in-process cap 256, dropped on restart. After a restart a Yes on an
# earlier answer is refused (safe side). Upgrade path is a dms.feedback_event
# table beside ask_audit holding the serve binding. That table is still not a ledger.
"""

from __future__ import annotations

import hashlib
import os
import threading
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_core.request_owner import may_use_space

FLAG = "DMS_FEEDBACK_LOOP"
PROVENANCE_YES = "feedback_yes"
PROVENANCE_APPROVED = "feedback_approved"
_FEEDBACK_PROVENANCE = frozenset({PROVENANCE_YES, PROVENANCE_APPROVED})
DOWN_REASONS = frozenset(
    {"wrong_number", "wrong_grain", "missing_data", "too_slow", "other"}
)
GOVERNED_BADGES = frozenset(
    {"L0_CERTIFIED", "L1_GOVERNED_METRIC", "L2_VALIDATED"}
)
# An envelope carrying any of these is an offer or a reconfirm run, not an answer.
_NOT_AN_ANSWER = (
    "reconfirm",
    "clarify",
    "askback_specific",
    "reconfirm_accepted",
    "reconfirm_yes",
)
_CAP = 256
_LOCK = threading.Lock()
_FAILURES: list[dict[str, Any]] = []
_AUDITS: list[dict[str, Any]] = []
_REVIEWS: dict[str, dict[str, Any]] = {}
# One row per answer this process served that a Yes may confirm.
_SERVED: list[dict[str, Any]] = []


class FeedbackDisabled(RuntimeError):
    """The feedback flag is off. Nothing ran and nothing was stored."""


def enabled() -> bool:
    """``DMS_FEEDBACK_LOOP=1`` exactly. Unset is off."""
    return os.environ.get(FLAG, "0").strip() == "1"


def _reset() -> None:
    with _LOCK:
        _FAILURES.clear()
        _AUDITS.clear()
        _REVIEWS.clear()
        _SERVED.clear()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def _clip(text: str, cap: int = 500) -> str:
    return " ".join((text or "").split())[:cap]


def _masked(text: str, cap: int = 500) -> str:
    raw = _clip(text, cap)
    if not raw:
        return ""
    try:
        from dms_core.pii import fail_closed_mask_payload

        got = fail_closed_mask_payload(text=raw)
    except Exception:
        return ""
    if not isinstance(got, dict):
        return ""
    masked = got.get("text")
    if not isinstance(masked, str):
        return ""
    return _clip(masked, cap)


def _push(bucket: list[dict[str, Any]], row: dict[str, Any]) -> None:
    bucket.append(row)
    extra = len(bucket) - _CAP
    if extra > 0:
        del bucket[:extra]


def _audit(
    *,
    action: str,
    space_id: str,
    question: str,
    sql: str,
    reason: str,
    asset_id: str | None,
    actor: str = "",
) -> dict[str, Any]:
    row = {
        "id": _new_id("fba"),
        "action": action,
        "space_id": space_id,
        "question": _masked(question, 2000),
        "sql": _clip(sql, 2000),
        "reason": _clip(reason, 120),
        "asset_id": asset_id,
        "actor": _clip(actor, 128),
        "created_at": _now(),
        "ledger_entry_id": None,
    }
    with _LOCK:
        _push(_AUDITS, row)
    return row


def _require() -> None:
    if not enabled():
        raise FeedbackDisabled()


def sql_sha256(sql: str) -> str:
    """sha256 of the SQL text as the envelope showed it, outer whitespace stripped.

    The browser hashes ``sql_used`` the same way. The hash names a served answer;
    it never carries SQL into a Yes.
    """
    return hashlib.sha256((sql or "").strip().encode("utf-8")).hexdigest()


def _statement_key(sql: str) -> str:
    """One statement for comparison: whitespace collapsed, trailing ``;`` dropped."""
    return " ".join((sql or "").split()).rstrip(";").rstrip()


def _space_key(space_id: str | None) -> str:
    from dms_executor.verified_queries import scope_key

    return scope_key(space_id)


def _question_key(question: str) -> str:
    from dms_executor.verified_queries import normalize_verified_question

    return normalize_verified_question(question)


def _executed_sql(
    shown: str, executed: Sequence[tuple[str, int]] | None
) -> str | None:
    """The statement that ran for this answer, or None when that is not provable.

    Engine statements win, as in the ask audit. The shown SQL counts only when the
    engine ran exactly it. One statement that differs from the shown text (a masked
    literal, say) is the one filed. Several statements and no match is None. No
    trace at all is a local path; the envelope SQL is what that path ran.
    """
    from dms_core.control_plane.ask_audit import has_sql_statement

    ran = [str(sql) for sql, _n in (executed or ()) if has_sql_statement(str(sql))]
    if not ran:
        return shown
    key = _statement_key(shown)
    for sql in ran:
        if _statement_key(sql) == key:
            return sql.strip()
    if len(ran) == 1:
        return ran[0].strip()
    return None


def _yes_eligible(envelope: dict[str, Any]) -> bool:
    """A governed answer the user can confirm. Never an abstain, offer, or ask-back.

    Structural only. The question text is not read here.
    """
    badge = str(envelope.get("badge") or "")
    if badge not in GOVERNED_BADGES:
        return False
    if envelope.get("abstained") is True or badge.upper() == "ABSTAIN":
        return False
    for key in _NOT_AN_ANSWER:
        if envelope.get(key):
            return False
    provenance = envelope.get("provenance")
    if isinstance(provenance, str) and provenance.startswith("yes:"):
        return False
    return True


def record_served(
    *,
    audit_id: str,
    space_id: str | None,
    question: str,
    shown_sql: str,
    sql: str,
) -> None:
    """Remember one served answer for a later Yes. Flag off remembers nothing."""
    if not enabled():
        return
    aid = (audit_id or "").strip()
    q = _clip(question, 2000)
    s = (sql or "").strip()
    if not aid or not q or not s:
        return
    row = {
        "audit_id": aid,
        "space": _space_key(space_id),
        "question": q,
        "question_key": _question_key(q),
        "shown_sha": sql_sha256(shown_sql),
        "sql": s,
        "sql_key": _statement_key(s),
        "at": _now(),
    }
    with _LOCK:
        _push(_SERVED, row)


def find_served(*, space_id: str | None, audit_id: str, sql_sha: str) -> dict[str, Any] | None:
    """The newest serve record for this answer and SQL hash, or None."""
    aid = (audit_id or "").strip()
    sha = (sql_sha or "").strip().lower()
    sid = _space_key(space_id)
    with _LOCK:
        seen = list(_SERVED)
    for row in reversed(seen):
        if row["audit_id"] == aid and row["shown_sha"] == sha and row["space"] == sid:
            return dict(row)
    return None


def served_questions(*, space_id: str | None, sql: str) -> set[str]:
    """Distinct questions this process answered with this statement in this Space."""
    sid = _space_key(space_id)
    key = _statement_key(sql)
    with _LOCK:
        seen = list(_SERVED)
    return {row["question_key"] for row in seen if row["space"] == sid and row["sql_key"] == key}


def _error_reason(exc: BaseException) -> str:
    detail = getattr(exc, "detail", None)
    token = ""
    if isinstance(detail, str):
        token = detail.strip()
    elif isinstance(detail, dict):
        code = detail.get("code")
        token = code.strip() if isinstance(code, str) else ""
    if token and all(ch.isalnum() or ch == "_" for ch in token):
        return token[:80]
    return "ask_failed"


def _abstain_reason(env: dict[str, Any]) -> str:
    for key in ("abstain_code", "reason_code"):
        raw = env.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()[:80]
    block = env.get("reconfirm")
    if isinstance(block, dict):
        code = block.get("reason_code")
        if isinstance(code, str) and code.strip():
            return code.strip()[:80]
    return "abstain"


def record_failure(
    *,
    question: str,
    space_id: str,
    stage: str,
    reason: str,
    action: str,
    note: str = "",
    actor: str = "",
) -> dict[str, Any]:
    """One pipeline-failure row plus an audit row. Flag off stores nothing."""
    _require()
    shown_q = _masked(question, 2000)
    stage_s = _clip(stage, 80) or "unspecified"
    reason_s = _clip(reason, 80) or "unspecified"
    note_s = _masked(note, 500)
    shown_reason = f"{reason_s}: {note_s}" if note_s else reason_s
    row = {
        "id": _new_id("pfl"),
        "kind": "pipeline_failure",
        "status": "failed",
        "created_at": _now(),
        "space_name": space_id or None,
        "detail": shown_q,
        "question": shown_q,
        "stage": stage_s,
        "reason": reason_s,
        "note": note_s,
        "reasons": [{"file": stage_s, "reason": shown_reason, "fix": ""}],
        "ledger_seq": None,
    }
    with _LOCK:
        _push(_FAILURES, row)
    audit = _audit(
        action=action,
        space_id=space_id,
        question=question,
        sql="",
        reason=reason_s,
        asset_id=None,
        actor=actor,
    )
    try:
        from dms_executor.pipeline_failure import log_pipeline_failure_ticket

        log_pipeline_failure_ticket(
            reason=reason_s,
            question=question or "",
            sql=None,
            retries=0,
            stage=stage_s,
            ask_id=str(row["id"]),
        )
    except Exception:
        pass
    return {"failure": row, "audit": audit}


def failure_runs() -> list[dict[str, Any]]:
    """Newest first. Empty when the flag is off, even if a prior on-state wrote."""
    if not enabled():
        return []
    with _LOCK:
        return [r for r in reversed(_FAILURES) if may_use_space(r.get("space_name"))]


def audit_rows() -> list[dict[str, Any]]:
    if not enabled():
        return []
    with _LOCK:
        return [r for r in reversed(_AUDITS) if may_use_space(r.get("space_id"))]


def review_rows() -> list[dict[str, Any]]:
    if not enabled():
        return []
    with _LOCK:
        rows = [dict(r) for r in _REVIEWS.values() if may_use_space(r.get("space_id"))]
    rows.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
    return rows


def review_space(review_id: str) -> str | None:
    """The Space a queued review belongs to. None when there is no such review."""
    with _LOCK:
        row = _REVIEWS.get(review_id.strip())
    return None if row is None else str(row.get("space_id") or "") or None


def attach_runs(body: dict[str, Any]) -> dict[str, Any]:
    """Same object when the flag is off or there is nothing to add."""
    extra = failure_runs()
    if not extra:
        return body
    merged = dict(body)
    runs = list(extra)
    runs.extend(body.get("runs") or [])
    merged["runs"] = runs
    counts = dict(body.get("counts") or {})
    for row in extra:
        status = str(row.get("status") or "")
        counts[status] = counts.get(status, 0) + 1
    if counts:
        merged["counts"] = counts
    return merged


def note_ask_outcome(
    *,
    question: str,
    space_id: str | None,
    envelope: dict[str, Any] | None,
    error: BaseException | None,
    executed: Sequence[tuple[str, int]] | None = None,
) -> None:
    """Side record only. Does not write the envelope.

    Flag off returns before any store. A failed or abstained ask files a
    pipeline-failure row. A served governed answer is recorded with its audit id,
    the question asked, and the statement that ran, so a later Yes can name it.
    The envelope object is not modified.
    """
    if not enabled():
        return
    sid = space_id or ""
    if error is not None:
        record_failure(
            question=question,
            space_id=sid,
            stage="ask",
            reason=_error_reason(error),
            action="ask_failed",
        )
        return
    if not isinstance(envelope, dict):
        return
    badge = str(envelope.get("badge") or "").upper()
    abstained = bool(envelope.get("abstained")) or badge == "ABSTAIN"
    if abstained:
        record_failure(
            question=question,
            space_id=sid,
            stage="ask",
            reason=_abstain_reason(envelope),
            action="ask_failed",
        )
        return
    if not _yes_eligible(envelope):
        return
    shown = envelope.get("sql_used")
    audit_id = envelope.get("audit_id")
    if not isinstance(shown, str) or not isinstance(audit_id, str):
        return
    from dms_core.control_plane.ask_audit import has_sql_statement

    from dms_executor.reconfirm import question_is_destructive

    if not has_sql_statement(shown) or question_is_destructive(question):
        return
    ran = _executed_sql(shown, executed)
    if ran is None:
        return
    record_served(
        audit_id=audit_id,
        space_id=space_id,
        question=question,
        shown_sql=shown,
        sql=ran,
    )


def _stored_conflict(
    *,
    question: str,
    sql: str,
    space_id: str,
    db: Path,
    provenance: str,
) -> str | None:
    """A reason the store already refuses this row, or None.

    A feedback row never replaces a curated row for the same question (the save
    deletes by question). A Yes never binds a statement already filed for a
    different question.
    """
    from dms_executor.verified_queries import _rows_for_space, scope_key

    qn = _question_key(question)
    key = _statement_key(sql)
    for row in _rows_for_space(db, scope_key(space_id)):
        if row.get("revoked_at"):
            continue
        same_question = str(row.get("question_norm") or "") == qn
        if same_question and row.get("provenance") not in _FEEDBACK_PROVENANCE:
            return "question_has_verified_row"
        if (
            provenance == PROVENANCE_YES
            and not same_question
            and _statement_key(str(row.get("sql") or "")) == key
        ):
            return "sql_filed_for_other_question"
    return None


def _file_example(
    *,
    question: str,
    sql: str,
    space_id: str,
    actor: str,
    provenance: str,
    path: Path | None,
    dialect: str | None,
) -> dict[str, Any]:
    """Validate, then store. Never a replayable row."""
    _require()
    if provenance not in _FEEDBACK_PROVENANCE:
        raise ValueError("provenance_not_allowed")
    from dms_executor.generative_ask import validate_compiled_sql
    from dms_executor.reconfirm import question_is_destructive
    from dms_executor.verified_queries import (
        _adjust_dialect,
        _grantable,
        _save_example,
        warehouse_path,
    )

    q = (question or "").strip()
    s = (sql or "").strip()
    if question_is_destructive(q):
        raise ValueError("question_not_a_read")
    db = path or warehouse_path()
    allowed = _grantable(space_id, db)
    read = _adjust_dialect(dialect)
    # Statement count, hostile scanner, grants, then EXPLAIN on a read-only cursor.
    why = validate_compiled_sql(s, grantable=allowed, warehouse=db, dialect=read)
    if why:
        raise ValueError(why)
    conflict = _stored_conflict(
        question=q, sql=s, space_id=space_id, db=db, provenance=provenance
    )
    if conflict:
        raise ValueError(conflict)
    saved = _save_example(
        question=q,
        sql=s,
        space_id=space_id,
        warehouse=db,
        grantable=allowed,
        dialect=read,
        provenance=provenance,
        actor=(actor or "").strip() or None,
    )
    if not saved or saved.get("provenance") != provenance:
        raise ValueError("not_stored")
    return saved


def _gated_read(
    *,
    sql: str,
    questions: Sequence[str],
    space_id: str,
    path: Path | None,
    dialect: str | None,
) -> dict[str, Any]:
    """The held-SQL door's gates, then one read-only run. Rows are masked.

    The same calls a Yes on held SQL makes (``_run_specific_reading``,
    ``_run_held_sql``): ``serve_gap`` and ``validate_compiled_sql`` (statement
    count, hostile scanner, grants, EXPLAIN), ``validated_sql_reason`` for each
    question (qualifier, stated value, currency, ``$as_of``, untyped numeric),
    then ``run_readonly``, with the grant set and prompt when ``DMS_HARNESS_SEC``
    is on. A refusal is ``ValueError`` whose text is that checker code.
    """
    sql_text = (sql or "").strip()
    if not sql_text:
        raise ValueError("sql_required")
    from dms_core.harness_sec import enabled as harness_enabled

    from dms_executor import generative_ask, sql_loop
    from dms_executor.grant_struct import serve_gap
    from dms_executor.lake_registry import SERVING_ERRORS
    from dms_executor.verified_queries import (
        _ADJUST_PREVIEW_CAP,
        _adjust_dialect,
        _grantable,
        _mask_adjust_rows,
        warehouse_path,
    )

    db = path or warehouse_path()
    allowed = _grantable(space_id, db)
    read = _adjust_dialect(dialect)
    why = serve_gap(sql_text, grantable=allowed, dialect=read) or (
        generative_ask.validate_compiled_sql(
            sql_text, grantable=allowed, warehouse=db, dialect=read
        )
    )
    if why:
        raise ValueError(why)
    asked = [q for q in dict.fromkeys((q or "").strip() for q in questions) if q]
    for text in asked:
        why = generative_ask.validated_sql_reason(
            sql_text, question=text, warehouse=db, grantable=allowed
        )
        if why:
            raise ValueError(why)
    if not Path(db).is_file():
        raise ValueError("warehouse_missing")
    try:
        if harness_enabled():
            rows, err = sql_loop.run_readonly(
                sql_text, Path(db), grants=allowed, prompt=asked[0] if asked else ""
            )
        else:
            rows, err = sql_loop.run_readonly(sql_text, Path(db))
    except SERVING_ERRORS:
        raise ValueError("serving_unavailable") from None
    if err or rows is None:
        raise ValueError(err or "execute_failed")
    masked = _mask_adjust_rows(sql_text, rows, db=Path(db), allowed=allowed, dialect=read)
    return {
        "ok": True,
        "rows": masked[:_ADJUST_PREVIEW_CAP],
        "row_count": len(masked),
        "truncated": len(masked) > _ADJUST_PREVIEW_CAP,
    }


def _yes(
    *,
    space_id: str,
    question: str,
    audit_id: str,
    sql_sha: str,
    client_sql: str,
    actor: str,
    path: Path | None,
    dialect: str | None,
) -> dict[str, Any]:
    """File the served answer this Yes names. A ValueError is the refusal code."""
    if (client_sql or "").strip():
        raise ValueError("sql_not_accepted_on_yes")
    if not (audit_id or "").strip() or not (sql_sha or "").strip():
        raise ValueError("answer_reference_required")
    served = find_served(space_id=space_id, audit_id=audit_id, sql_sha=sql_sha)
    if served is None:
        raise ValueError("not_a_served_answer")
    if _question_key(question) != served["question_key"]:
        raise ValueError("question_mismatch")
    if len(served_questions(space_id=space_id, sql=served["sql"])) > 1:
        raise ValueError("sql_served_for_other_question")
    return _file_example(
        question=served["question"],
        sql=served["sql"],
        space_id=space_id,
        actor=actor,
        provenance=PROVENANCE_YES,
        path=path,
        dialect=dialect,
    )


def record_thumb(
    *,
    space_id: str,
    question: str,
    vote: str,
    reason: str,
    note: str,
    actor: str,
    audit_id: str = "",
    sql_sha256: str = "",
    client_sql: str = "",
    path: Path | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Yes files the served answer it names, or refuses. No never files."""
    _require()
    if vote not in {"up", "down"}:
        raise ValueError("vote_required")
    if vote == "down":
        if reason not in DOWN_REASONS:
            raise ValueError("reason_required")
        if reason == "other" and not (note or "").strip():
            raise ValueError("note_required")
        filed = record_failure(
            question=question,
            space_id=space_id,
            stage="feedback",
            reason=reason,
            action="thumb_down",
            note=note if reason == "other" else "",
            actor=actor,
        )
        return {
            "vote": "down",
            "filed": False,
            "asset_id": None,
            "audit": filed["audit"],
        }
    try:
        saved = _yes(
            space_id=space_id,
            question=question,
            audit_id=audit_id,
            sql_sha=sql_sha256,
            client_sql=client_sql,
            actor=actor,
            path=path,
            dialect=dialect,
        )
    except ValueError as exc:
        code = exc.args[0] if exc.args and isinstance(exc.args[0], str) else "refused"
        _audit(
            action="thumb_up_refused",
            space_id=space_id,
            question=question,
            sql="",
            reason=str(code)[:120],
            asset_id=None,
            actor=actor,
        )
        raise
    asset_id = str(saved.get("asset_id") or "") or None
    audit = _audit(
        action="thumb_up",
        space_id=space_id,
        question=str(saved.get("question") or question),
        sql=str(saved.get("sql") or ""),
        reason="",
        asset_id=asset_id,
        actor=actor,
    )
    return {
        "vote": "up",
        "filed": asset_id is not None,
        "asset_id": asset_id,
        "audit": audit,
        "example": saved,
    }


def run_fix(
    *,
    space_id: str,
    question: str,
    sql: str,
    interpretation: str = "",
    actor: str = "",
    path: Path | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Re-gate the edited SQL as a Yes on held SQL would, then read. Files nothing.

    ``interpretation`` is stored on the audit row. It is not parsed and it
    is not turned into SQL.
    """
    _require()
    try:
        preview = _gated_read(
            sql=sql, questions=[question], space_id=space_id, path=path, dialect=dialect
        )
    except ValueError as exc:
        code = exc.args[0] if exc.args and isinstance(exc.args[0], str) else "refused"
        _audit(
            action="fix_refused",
            space_id=space_id,
            question=question,
            sql=sql,
            reason=str(code)[:120],
            asset_id=None,
            actor=actor,
        )
        raise
    audit = _audit(
        action="fix_run",
        space_id=space_id,
        question=interpretation or question,
        sql=sql,
        reason="",
        asset_id=None,
        actor=actor,
    )
    out = dict(preview)
    out["filed"] = False
    out["asset_id"] = None
    out["interpretation"] = _masked(interpretation, 2000)
    out["audit"] = audit
    return out


def queue_review(
    *,
    space_id: str,
    question: str,
    sql: str,
    interpretation: str = "",
    note: str = "",
    actor: str = "",
    path: Path | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Queue one fix for a steward. Does not file an example or run the SQL.

    The statement must already pass the read-only and grant check, so a steward
    is never asked to approve a write.
    """
    _require()
    q = (question or "").strip()
    s = (sql or "").strip()
    if not q:
        raise ValueError("question_required")
    if not s:
        raise ValueError("sql_required")
    from dms_executor.generative_ask import validate_compiled_sql
    from dms_executor.verified_queries import _adjust_dialect, _grantable, warehouse_path

    db = path or warehouse_path()
    why = validate_compiled_sql(
        s, grantable=_grantable(space_id, db), warehouse=db, dialect=_adjust_dialect(dialect)
    )
    if why:
        raise ValueError(why)
    review_id = _new_id("rev")
    row: dict[str, Any] = {
        "id": review_id,
        "space_id": space_id,
        "question": q,
        "sql": s,
        "interpretation": (interpretation or "").strip(),
        "note": _masked(note, 500),
        "status": "queued",
        "asset_id": None,
        "actor": "",
        "created_at": _now(),
    }
    with _LOCK:
        _REVIEWS[review_id] = row
        extra = len(_REVIEWS) - _CAP
        if extra > 0:
            for key in list(_REVIEWS)[:extra]:
                _REVIEWS.pop(key, None)
    audit = _audit(
        action="review_queued",
        space_id=space_id,
        question=q,
        sql=s,
        reason="",
        asset_id=None,
        actor=actor,
    )
    shown = dict(row)
    shown["audit"] = audit
    return shown


def approve_review(
    *,
    review_id: str,
    actor: str,
    path: Path | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    """Re-gate the queued SQL as a Yes on held SQL would, then file it.

    A second approve does not file again. The route has already checked the
    steward grant; this module does not read roles.
    """
    _require()
    actor_id = (actor or "").strip()
    if not actor_id:
        raise ValueError("actor_required")
    token = (review_id or "").strip()
    with _LOCK:
        row = _REVIEWS.get(token)
        if row is None:
            raise KeyError(token)
        if row.get("status") == "approved":
            return {
                "review": dict(row),
                "filed": False,
                "asset_id": row.get("asset_id"),
                "audit": None,
            }
        question = str(row.get("question") or "")
        interpretation = str(row.get("interpretation") or "")
        sql = str(row.get("sql") or "")
        space_id = str(row.get("space_id") or "")
    filed_question = interpretation.strip() or question
    _gated_read(
        sql=sql,
        questions=[question, filed_question],
        space_id=space_id,
        path=path,
        dialect=dialect,
    )
    saved = _file_example(
        question=filed_question,
        sql=sql,
        space_id=space_id,
        actor=actor_id,
        provenance=PROVENANCE_APPROVED,
        path=path,
        dialect=dialect,
    )
    asset_id = str(saved.get("asset_id") or "")
    with _LOCK:
        current = _REVIEWS.get(token)
        if current is None:
            raise KeyError(token)
        if current.get("status") == "approved":
            return {
                "review": dict(current),
                "filed": False,
                "asset_id": current.get("asset_id"),
                "audit": None,
            }
        current["status"] = "approved"
        current["asset_id"] = asset_id
        current["actor"] = actor_id
        shown = dict(current)
    audit = _audit(
        action="review_approved",
        space_id=space_id,
        question=filed_question,
        sql=sql,
        reason="",
        asset_id=asset_id,
        actor=actor_id,
    )
    return {"review": shown, "filed": True, "asset_id": asset_id, "audit": audit, "example": saved}


def report_problem(
    *,
    note: str,
    space_id: str = "",
    question: str = "",
    actor: str = "",
) -> dict[str, Any]:
    """Floating Report a problem. A failure row, not an example."""
    text = (note or "").strip()
    if not text:
        raise ValueError("note_required")
    shown = (question or "").strip() or text
    return record_failure(
        question=shown,
        space_id=space_id,
        stage="report",
        reason="report_problem",
        action="report_problem",
        note=text,
        actor=actor,
    )
