"""BIRD-QUALIFIER-AI-01. Default off.

On, named_filter, time_filter, time_grain, ungrounded_qualifier, and
rank_window checks only produce notes. Every candidate is sent to OpenVault
role ``reason``, notes or not. The call judges the SQL against the
question, the steward hint, the schema, EXPLAIN, and a LIMITed probe.
Not honored repairs once. Unsure reconfirms. No key, an error, an empty
reply, or 402/429 after OpenVault's own ladder is unsure, then a typed
reconfirm, and is not served. A literal the verifier cites must be in
the granted column.

Off, ``review_candidate`` returns the SQL unchanged and sends nothing.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlglot import exp, parse_one

from dms_executor.demo_warehouse import SERVING_DIALECT

QUALIFIER_AI_ENV = "DMS_QUALIFIER_AI"
#: OV-ROLES-01: one of OpenVault's ROUTE_ROLES. ``sql_verify`` was refused with 422.
ROLE_ALIAS = "reason"
SCHEMA_NAME = "QualifierVerifyReply"
#: JUDGE-TOKENS-01 (#647). The judge's output budget, named in the body. With
#: none named, OpenVault reserves its default of 1024 output tokens. A reasoning
#: model on the ``reason`` role spends most of that before the reply, and live
#: F4/W1 came back ``finish_reason: length`` at 1,133 and 1,336 characters.
#: OpenVault still lowers this to its own ceiling. Billing is by tokens used.
JUDGE_MAX_TOKENS = 4096
NOTE_KINDS = frozenset({"named_filter", "time_filter", "time_grain", "rank_window"})
_PROBE_LIMIT = 5
_FENCE = "```"
_VERDICTS = frozenset({"honored", "not_honored", "unsure"})
_RULE_ROUTES = frozenset({"ontology_compile", "ladder_rung"})
_DIRECT_HEADS = frozenset(
    {
        "ungranted",
        "statement_not_allowed",
        "multi_statement",
        "sql_not_analyzable",
        "sql_relation_not_granted",
    }
)
_SYSTEM = (
    "Check whether this SQL answers the question. "
    "You receive the question, an optional steward hint, the SQL, "
    "the schema of the tables the SQL reads, an EXPLAIN plan, "
    "a small read-only sample, and candidate notes. "
    "The notes are not a verdict. "
    "List each requirement you find. "
    "For each one set verdict to honored, not_honored, or unsure, "
    "and sql_fragment to the SQL that honors it, or null. "
    "When a requirement is a filter value, set column to table.column "
    "and literal to the value the SQL filters on. "
    "If the SQL can be fixed without asking the user, verdict is not_honored "
    "and sql_fragment is the fix. That covers ties, sort order, NULLs, "
    "duplicates, units, and a wrong column or join. A column the question "
    "did not ask for is a wrong column, and the fix drops it. "
    "Set output_columns to the column names the question asks to see, "
    "in that order. When every one of those names is already an output "
    "of this SQL, the repair is a projection of only those columns, "
    "not a failure. Grouping by "
    "only a key while omitting another column of that same table, when the "
    "question asks for each of that entity, is a wrong column, and the fix "
    "projects that column. When rows tie, the fix "
    "returns every tied row. "
    "When any requirement is not_honored, set fixed_sql to the complete "
    "corrected SQL: one read-only SELECT that honors every requirement and "
    "reads only tables in the schema you received. Otherwise fixed_sql is null. "
    "Use unsure only when the business meaning of the question is unclear. "
    "Then suggested_question is one short question the user can confirm. "
    "Ask the user only what the question means for the business. "
    "Never ask how values are stored: the schema and the sample show that, "
    "and every cited value is checked against its column. "
    "facts, when present, hold the steward's governed definition of the "
    "measure the question names (governed_measure: its SQL expression, grain "
    "and description), the row count and grouping the question's wording asks "
    "for (question_slots), and the SQL's own shape (sql_shape). A filter, "
    "threshold or window in the SQL that contradicts governed_measure is "
    "not_honored, and the fix follows the governed expression. When "
    "question_slots has a limit and sql_shape has no ORDER BY or a different "
    "LIMIT, that is not_honored, and the fix orders and limits. These facts come "
    "from the question's wording and the ontology, not from the data: when one "
    "does not fit the question, say unsure. "
    "Reply with one JSON object and nothing else. "
    "Keys are requirements, suggested_question, fixed_sql, and output_columns. "
    "Do not name a model or a provider."
)
_MODEL_KEYS = frozenset(
    {
        "model",
        "model_id",
        "model_name",
        "served_model",
        "served_provider",
        "provider",
        "strict",
    }
)
_CONFIRM = "Confirm whether this SQL answers the question."
# JUDGE-REASON-01: a judge call that failed is named as a failure, never as
# a question about the SQL. The code reaches the envelope's abstain_reason.
JUDGE_UNAVAILABLE = "judge_unavailable"
JUDGE_UNPARSEABLE = "judge_unparseable"
_UNAVAILABLE = "I could not run the answer check, so I am not stating a figure."
#: An unworded requirement the judge did not pass. It still blocks the serve.
_UNNAMED = "a requirement the answer check did not word"
#: JUDGE-PARSE-01: verdict spellings that mean one of the three. Nothing here
#: reads as honored unless it says so; a partial pass is not honored.
_VERDICT_ALIASES = {
    "honoured": "honored",
    "not_honoured": "not_honored",
    "nothonored": "not_honored",
    "partially_honored": "not_honored",
    "partially_honoured": "not_honored",
    "partial": "not_honored",
}
#: A verdict word the failure record may name. Anything else is ``<other>``.
_VERDICT_WORD = frozenset("abcdefghijklmnopqrstuvwxyz_- ")
API_KEY_ENVS = ("OPENVAULT_API_KEY", "CORTEX_API_KEY")
API_KEY_PREFIX = "ov_"
URL_ENV = "OPENVAULT_URL"
CHAT_PATH = "/v1/chat/completions"
#: Model seconds once OpenVault has a slot. It had no timeout at all before
#: DMS-OV-WAIT-01; the queue wait is now the ask deadline.
UPSTREAM_S = 60.0

Transport = Callable[[dict[str, Any]], Any]
Repair = Callable[[str, str], str | None]
_TRANSPORT: ContextVar[Transport | None] = ContextVar("dms_qualifier_ai_transport", default=None)
_REPAIR: ContextVar[Repair | None] = ContextVar("dms_qualifier_ai_repair", default=None)
#: NON-ANSWER-JUDGE-01: the verified ontology of the ask, so the judge sees the
#: governed definition of the measure the question names.
_ONTOLOGY: ContextVar[Any] = ContextVar("dms_qualifier_ai_ontology", default=None)


class QualifierCallError(RuntimeError):
    """The verifier call could not be sent. The message is a code, never a cell."""

    def __init__(self, code: str, *, retry_after_s: float | None = None) -> None:
        self.code = code
        self.retry_after_s = retry_after_s
        super().__init__(code)


class RequirementVerdict(BaseModel):
    """One requirement. The parser does not trust a coerce."""

    model_config = ConfigDict(extra="ignore")
    requirement: str
    verdict: str
    sql_fragment: str | None = None
    column: str | None = None
    literal: str | None = None


class QualifierVerifyReply(BaseModel):
    """Schema sent as ``response_format``."""

    model_config = ConfigDict(extra="ignore")
    requirements: list[RequirementVerdict] = []
    suggested_question: str | None = None
    fixed_sql: str | None = None


def qualifier_ai_enabled() -> bool:
    """True only when ``DMS_QUALIFIER_AI`` is the digit 1. Unset is off."""
    return os.environ.get(QUALIFIER_AI_ENV, "0").strip() == "1"


def is_candidate_note(reason: str | None) -> bool:
    """True when this reason is one of the checks that no longer decide."""
    text = str(reason or "").strip()
    if text.startswith("ungrounded_qualifier:"):
        return True
    if text.startswith("rank_window_unhandled_terms:"):
        return True
    if text.startswith("rank_window_entity_mismatch:"):
        return True
    if text == "rank_window_open_ended" or text.startswith("rank_window_open_ended:"):
        return True
    prefix = "unhonored_qualifier:"
    if not text.startswith(prefix):
        return False
    kind = text[len(prefix) :].split("=", 1)[0]
    return kind in NOTE_KINDS


def bind_qualifier_transport(transport: Transport) -> Token[Transport | None]:
    return _TRANSPORT.set(transport)


def reset_qualifier_transport(token: Token[Transport | None]) -> None:
    _TRANSPORT.reset(token)


def bind_qualifier_repair(repair: Repair) -> Token[Repair | None]:
    return _REPAIR.set(repair)


def reset_qualifier_repair(token: Token[Repair | None]) -> None:
    _REPAIR.reset(token)


def bind_judge_ontology(ontology: Any) -> Token[Any]:
    """The ask's verified ontology, or None. Read by ``judge_facts``."""
    return _ONTOLOGY.set(ontology)


def reset_judge_ontology(token: Token[Any]) -> None:
    _ONTOLOGY.reset(token)


def judge_facts(asked: str, sql: str, ontology: Any = None) -> dict[str, Any]:
    """Advisory facts for the judge (NON-ANSWER-JUDGE-01). Empty when there are none.

    The governed definition of the measure the question names, and the row
    count and grouping its wording asks for, beside the SQL's own shape. The
    slots come from the question's words, so the judge weighs them; nothing
    here refuses on them. No ontology bound, or no measure and no limit named:
    empty, and the request is the one sent before.
    """
    onto = ontology if ontology is not None else _ONTOLOGY.get()
    if onto is None:
        return {}
    try:
        from dms_executor.semantic_retrieve import intent_slots
        from dms_executor.shape_check import sql_shape_facts

        slots = intent_slots(asked, onto)
    except Exception:  # noqa: BLE001 - no facts is the old request, not a refusal
        return {}
    out: dict[str, Any] = {}
    name = str(slots.get("measure") or "").strip()
    measure = getattr(onto, "measures", {}).get(name) if name else None
    if measure is not None:
        grain = str(getattr(measure, "grain", "") or "")
        obj = getattr(onto, "objects", {}).get(grain)
        out["governed_measure"] = {
            "name": name,
            "grain": grain,
            "object_table": str(getattr(obj, "relation", "") or ""),
            "expression": str(getattr(measure, "expression", "") or ""),
            "description": str(getattr(measure, "description", "") or ""),
        }
    asked_shape = {k: slots[k] for k in ("limit", "group_by") if slots.get(k)}
    if asked_shape:
        out["question_slots"] = asked_shape
    if out:
        out["sql_shape"] = sql_shape_facts(sql)
    return out


def deciding_qualifier_reason(
    asked: str,
    sql: str,
    warehouse: Path | None,
    grantable: set[str] | None,
) -> str | None:
    """Qualifier reasons that still decide. The note kinds are skipped.

    A stated-value named filter is a note, collected by ``candidate_notes``.
    """
    from cortex_client.qualifiers import unhonored_qualifier_reason

    _ = warehouse, grantable
    return unhonored_qualifier_reason(asked, sql=sql, skip_kinds=NOTE_KINDS)


def candidate_notes(
    asked: str,
    sql: str | None,
    *,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    plan: dict[str, Any] | None = None,
) -> list[str]:
    """Reasons the lexical checks would have raised. They do not decide."""
    from cortex_client.qualifiers import (
        rank_window_shape_reason,
        unhonored_qualifier_reason,
    )

    found: list[str] = []
    shape = rank_window_shape_reason(asked)
    if is_candidate_note(shape):
        found.append(str(shape))
    gap = unhonored_qualifier_reason(asked, sql=sql, plan=plan)
    if is_candidate_note(gap) and gap not in found:
        found.append(str(gap))
    if warehouse is not None and isinstance(sql, str) and sql.strip():
        from dms_executor.stated_values import dropped_stated_value_reason

        try:
            stated = dropped_stated_value_reason(asked, sql, warehouse, grantable=grantable)
        except Exception:
            stated = None
        if is_candidate_note(stated) and stated not in found:
            found.append(str(stated))
    return found


def request_body(
    *,
    asked: str,
    hint: str,
    sql: str,
    schema: Sequence[Mapping[str, Any]],
    explain: str,
    sample_rows: Sequence[Mapping[str, Any]],
    notes: Sequence[str],
    facts: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """OpenVault body. Role ``reason``. No model id and no ``strict``."""
    user: dict[str, Any] = {
        "question": asked if isinstance(asked, str) else "",
        "hint": hint if isinstance(hint, str) else "",
        "sql": sql if isinstance(sql, str) else "",
        "schema": [dict(item) for item in schema],
        "explain": explain if isinstance(explain, str) else "",
        "sample_rows": [dict(row) for row in sample_rows],
        "notes": [str(item) for item in notes if str(item).strip()],
    }
    if facts:
        user["facts"] = dict(facts)
    body: dict[str, Any] = {
        "role": ROLE_ALIAS,
        "messages": [
            {"role": "system", "content": _SYSTEM},
            {
                "role": "user",
                "content": json.dumps(user, sort_keys=True, separators=(",", ":"), default=str),
            },
        ],
        "schema": SCHEMA_NAME,
        "max_tokens": JUDGE_MAX_TOKENS,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": SCHEMA_NAME,
                "schema": QualifierVerifyReply.model_json_schema(),
            },
        },
    }
    _reject_model_keys(body)
    return body


def review_candidate(
    asked: str,
    sql: str,
    *,
    hint: str = "",
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    space_id: str | None = None,
    session_id: str | None = None,
    served_route: str = "",
    extra_notes: Sequence[str] = (),
    transport: Transport | None = None,
    repair: Repair | None = None,
    allow_repair: bool = True,
    repaired: bool = False,
) -> dict[str, Any]:
    """Serve, reconfirm, or abstain. Flag off serves the SQL and calls nothing."""
    if not qualifier_ai_enabled():
        return _result("serve", sql, notes=[], repaired=False)
    notes = list(extra_notes)
    for note in candidate_notes(asked, sql, warehouse=warehouse, grantable=grantable):
        if note not in notes:
            notes.append(note)
    fn = transport if transport is not None else _TRANSPORT.get()
    fixer = repair if repair is not None else _REPAIR.get()
    # Flag on: the verifier runs on every candidate. Missing key, transport
    # error, empty reply, and 402/429 are unsure. They do not serve.
    try:
        probed = _probe(sql, warehouse)
        schema = _schema(sql, warehouse, grantable)
        body = request_body(
            asked=asked,
            hint=hint,
            sql=sql,
            schema=schema,
            explain=str(probed.get("explain") or ""),
            sample_rows=list(probed.get("sample_rows") or []),
            notes=notes,
            facts=judge_facts(asked, sql),
        )
        payload = fn(body) if fn is not None else default_transport(body)
        parsed = parse_qualifier_reply(payload)
        if parsed.get("code") == JUDGE_UNPARSEABLE:
            _record_unparseable(payload, str(parsed.get("why") or ""))
    except QualifierCallError as exc:
        if exc.code == "ov_busy":
            return _busy(
                asked,
                sql,
                notes=notes,
                retry_after_s=exc.retry_after_s,
                space_id=space_id,
                session_id=session_id,
            )
        parsed = _unsure(f"{JUDGE_UNAVAILABLE}:{exc.code}")
    except Exception:
        parsed = _unsure(f"{JUDGE_UNAVAILABLE}:error")
    parsed["requirements"] = _probe_literals(
        list(parsed.get("requirements") or []),
        sql=sql,
        schema=_schema(sql, warehouse, grantable),
        warehouse=warehouse,
        grantable=grantable,
    )
    return _decide(
        asked,
        sql,
        parsed,
        notes=notes,
        hint=hint,
        warehouse=warehouse,
        grantable=grantable,
        space_id=space_id,
        session_id=session_id,
        served_route=served_route,
        transport=fn,
        repair=fixer,
        allow_repair=allow_repair,
        repaired=repaired,
    )


def parse_qualifier_reply(payload: Any) -> dict[str, Any]:
    """Requirements plus an optional suggested question. Else unsure.

    JUDGE-PARSE-01: a reply that carries every verdict is read even when its
    wrapping is loose: prose or a fence around the object, a list of text
    parts, a bare list of requirements, a number where text was asked for, an
    honored item with no wording. A missing or unknown verdict is never read
    as a pass: the whole reply stays ``judge_unparseable``.
    """
    try:
        data = _unwrap(payload)
    except (json.JSONDecodeError, TypeError, ValueError):
        return _unsure(JUDGE_UNPARSEABLE, why="not_json")
    if isinstance(data, list):
        data = {"requirements": data}
    if not isinstance(data, dict):
        return _unsure(JUDGE_UNPARSEABLE, why="not_an_object")
    raw = data.get("requirements")
    if not isinstance(raw, list):
        return _unsure(JUDGE_UNPARSEABLE, why="no_requirements_list")
    requirements: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            return _unsure(JUDGE_UNPARSEABLE, why="requirement_not_an_object")
        verdict = _normalize_verdict(item.get("verdict"))
        if verdict is None:
            return _unsure(JUDGE_UNPARSEABLE, why="verdict_missing_or_unknown")
        requirement = _text(item.get("requirement"))
        if not requirement:
            if verdict == "honored":
                # Nothing to tell the user and nothing that blocks a serve.
                continue
            requirement = _UNNAMED
        column = _text(item.get("column"))
        requirements.append(
            {
                "requirement": requirement,
                "verdict": verdict,
                "sql_fragment": _text(item.get("sql_fragment")) or None,
                "column": column or None,
                "literal": _literal(item.get("literal")),
            }
        )
    if not requirements:
        return _unsure(JUDGE_UNPARSEABLE, why="no_requirement_read")
    return {
        "requirements": requirements,
        "suggested_question": _text(data.get("suggested_question")),
        # JUDGE-FIXED-SQL-01: the verifier's own corrected SQL. Not trusted:
        # it passes the structural checks and a second verdict before it runs.
        "fixed_sql": _text(data.get("fixed_sql")),
        "output_columns": _output_columns(data.get("output_columns")),
    }


def repair_from_compute(compute: Callable[[dict[str, Any]], Any], asked: str) -> Repair:
    """One generator call. The feedback rides the existing repair slot."""

    def repair(previous: str, feedback: str) -> str | None:
        from dms_executor.sql_loop import feedback_prompt, mask_feedback_text

        safe = mask_feedback_text(feedback)
        prompt = feedback_prompt(asked, previous_sql=previous, reason=safe)
        payload = {
            "sql_loop_feedback": {
                "previous_sql": previous,
                "reason": safe,
                "prompt": prompt,
                "repair_hint": {"kind": "qualifier_ai", "fix_hint": safe},
            }
        }
        try:
            got = compute(payload)
        except Exception:
            return None
        return _sql_from_payload(got)

    return repair


def note_reconfirm(
    asked: str,
    *,
    space_id: str | None,
    session_id: str | None,
    notes: Sequence[str] = (),
) -> dict[str, Any]:
    """Typed reconfirm. The suggested question is never empty."""
    return _reconfirm(
        asked,
        requirement=_CONFIRM,
        suggested=asked,
        space_id=space_id,
        session_id=session_id,
        notes=notes,
        code="qualifier_ai:note",
    )


def load_api_key() -> str:
    """The ``ov_`` key OpenVault accepts for chat. Empty when none is set."""
    return _api_key()


def endpoint_url() -> str:
    base = os.environ.get(URL_ENV, "").strip().rstrip("/")
    if not base:
        raise QualifierCallError("openvault_url_missing")
    return base + CHAT_PATH


def default_transport(body: dict[str, Any]) -> Any:
    """POST the body through ``dms_core.ov_chat``. No ``ov_`` key raises first.

    402 and 429 are terminal here: OpenVault already walked its ladder, and
    the helper has already waited out any Retry-After that fit the ask.
    A busy OpenVault is ``ov_busy`` with its retry seconds.
    """
    from dms_core.ov_chat import CODE_UNREADABLE, Egress, OvCallError, Sends, post_chat

    key = _api_key()
    if not key:
        raise QualifierCallError("ov_api_key_missing")
    url = endpoint_url()
    try:
        return post_chat(
            body,
            # EGRESS-GATE-01: the question, the SQL and schema, and masked sample
            # rows; fde_advisor and loop_call send through this transport too.
            egress=Egress(
                role=str(body.get("role") or ROLE_ALIAS),
                sends=frozenset({Sends.QUESTION, Sends.SCHEMA, Sends.ROWS}),
            ),
            upstream_s=UPSTREAM_S,
            api_key=key,
            url=url,
        )
    except OvCallError as exc:
        code = "qualifier_unreadable" if exc.code == CODE_UNREADABLE else exc.code
        raise QualifierCallError(code, retry_after_s=exc.retry_after_s) from None


def _output_columns(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _project_output(sql: str, columns: Sequence[str]) -> str | None:
    """The same query with only the asked output columns, when every one is present.

    A missing asked name is not projected. The same columns in the same
    order are not a change. Python does not read the question.
    """
    wanted = [str(name).strip() for name in columns if str(name).strip()]
    if not wanted:
        return None
    try:
        tree = parse_one(sql, read=SERVING_DIALECT)
    except Exception:
        return None
    if not isinstance(tree, exp.Select):
        return None
    by_name: dict[str, exp.Expression] = {}
    order: list[str] = []
    for proj in tree.expressions:
        if isinstance(proj, exp.Star):
            return None
        name = str(proj.alias_or_name or "").strip()
        if not name:
            return None
        key = name.lower()
        if key not in by_name:
            by_name[key] = proj
            order.append(key)
    if any(name.lower() not in by_name for name in wanted):
        return None
    asked = [name.lower() for name in wanted]
    if asked == order:
        return None
    tree.set("expressions", [by_name[name].copy() for name in asked])
    return tree.sql(dialect=SERVING_DIALECT)


def _decide(
    asked: str,
    sql: str,
    parsed: dict[str, Any],
    *,
    notes: list[str],
    hint: str,
    warehouse: Path | None,
    grantable: set[str] | None,
    space_id: str | None,
    session_id: str | None,
    served_route: str,
    transport: Transport | None,
    repair: Repair | None,
    allow_repair: bool,
    repaired: bool,
) -> dict[str, Any]:
    requirements = list(parsed.get("requirements") or [])
    suggested = str(parsed.get("suggested_question") or "")
    kinds = {str(item.get("verdict") or "") for item in requirements}
    fixed = str(parsed.get("fixed_sql") or "").strip()
    if allow_repair:
        projected = _project_output(sql, parsed.get("output_columns") or [])
        if projected and projected.strip() != sql.strip():
            projected_block = _structural_reason(
                projected,
                asked=asked,
                warehouse=warehouse,
                grantable=grantable,
                space_id=space_id,
            )
            if not projected_block:
                return review_candidate(
                    asked,
                    projected,
                    hint=hint,
                    warehouse=warehouse,
                    grantable=grantable,
                    space_id=space_id,
                    session_id=session_id,
                    served_route=served_route,
                    extra_notes=notes,
                    transport=transport,
                    repair=repair,
                    allow_repair=False,
                    repaired=True,
                )
    if "not_honored" in kinds and allow_repair and (repair is not None or fixed):
        # JUDGE-FIXED-SQL-01: the verifier's corrected SQL first. It costs no
        # second generate call. The generator repair runs only when the
        # verifier gave none, or when its SQL fails the structural checks.
        rewritten = ""
        structural: str | None = None
        for source in ("verifier", "generator"):
            if source == "verifier":
                candidate: str | None = fixed
            elif repair is not None:
                try:
                    candidate = repair(sql, _feedback(requirements))
                except Exception:
                    candidate = None
            else:
                candidate = None
            if not isinstance(candidate, str) or candidate.strip() in {"", sql.strip()}:
                continue
            structural = _structural_reason(
                candidate,
                asked=asked,
                warehouse=warehouse,
                grantable=grantable,
                space_id=space_id,
            )
            if not structural:
                rewritten = candidate.strip()
                break
        if structural and not rewritten:
            if _direct(structural):
                return _result("abstain", sql, notes=notes, repaired=False, reason=structural)
            return _result(
                "reconfirm",
                sql,
                notes=notes,
                repaired=False,
                envelope=_reconfirm(
                    asked,
                    requirement=_plain(requirements, suggested),
                    suggested=suggested or asked,
                    space_id=space_id,
                    session_id=session_id,
                    notes=notes,
                    code="qualifier_ai:fix_refused",
                ),
            )
        if rewritten:
            return review_candidate(
                asked,
                rewritten,
                hint=hint,
                warehouse=warehouse,
                grantable=grantable,
                space_id=space_id,
                session_id=session_id,
                served_route=served_route,
                extra_notes=notes,
                transport=transport,
                repair=repair,
                allow_repair=False,
                repaired=True,
            )
        return _result(
            "reconfirm",
            sql,
            notes=notes,
            repaired=False,
            envelope=_reconfirm(
                asked,
                requirement=_plain(requirements, suggested),
                suggested=suggested or asked,
                space_id=space_id,
                session_id=session_id,
                notes=notes,
                code=_judge_code(parsed, kinds),
            ),
        )
    if "not_honored" in kinds or "unsure" in kinds or not requirements:
        return _result(
            "reconfirm",
            sql,
            notes=notes,
            repaired=repaired,
            envelope=_reconfirm(
                asked,
                requirement=_plain(requirements, suggested),
                suggested=suggested or asked,
                space_id=space_id,
                session_id=session_id,
                notes=notes,
                code=_judge_code(parsed, kinds),
            ),
        )
    if notes and served_route in _RULE_ROUTES and not repaired:
        return _result(
            "reconfirm",
            sql,
            notes=notes,
            repaired=False,
            envelope=_reconfirm(
                asked,
                requirement=_plain(requirements, suggested),
                suggested=suggested or asked,
                space_id=space_id,
                session_id=session_id,
                notes=notes,
                code="qualifier_ai:note",
            ),
        )
    return _result("serve", sql, notes=notes, repaired=repaired)


def _judge_code(parsed: Mapping[str, Any], kinds: set[str]) -> str:
    """The judge's named reason. A failed call keeps its own code."""
    raw = str(parsed.get("code") or "").strip()
    if raw.startswith((JUDGE_UNAVAILABLE, JUDGE_UNPARSEABLE)):
        return raw
    if "not_honored" in kinds:
        return "qualifier_ai:not_honored"
    if "unsure" in kinds:
        return "qualifier_ai:unsure"
    return JUDGE_UNPARSEABLE


def _structural_reason(
    sql: str,
    *,
    asked: str,
    warehouse: Path | None,
    grantable: set[str] | None,
    space_id: str | None = None,
) -> str | None:
    """Why a fix may not run. The generate path's own checks, joins and totals included."""
    from dms_executor.generative_ask import (
        rewritten_sql_reason,
        validate_compiled_sql,
        validated_sql_reason,
    )

    why = validate_compiled_sql(
        sql,
        grantable=set(grantable or ()),
        warehouse=warehouse,
        dialect=SERVING_DIALECT if warehouse is not None else None,
    )
    if why:
        return why
    why = validated_sql_reason(sql, question=asked, warehouse=warehouse, grantable=grantable)
    if why:
        return why
    return rewritten_sql_reason(sql, space_id=space_id, warehouse=warehouse, grantable=grantable)


def _direct(reason: str) -> bool:
    head = str(reason or "").split(":", 1)[0]
    if head in _DIRECT_HEADS or head.startswith("ungranted"):
        return True
    return reason.startswith("validate:ungranted")


def _plain(requirements: Sequence[Mapping[str, Any]], suggested: str) -> str:
    for item in requirements:
        if str(item.get("verdict") or "") in {"not_honored", "unsure"}:
            text = str(item.get("requirement") or "").strip()
            if text:
                return text
    if suggested.strip():
        return suggested.strip()
    return _CONFIRM


def _feedback(requirements: Sequence[Mapping[str, Any]]) -> str:
    lines: list[str] = []
    for item in requirements:
        if str(item.get("verdict") or "") == "honored":
            continue
        requirement = str(item.get("requirement") or "").strip()
        fragment = item.get("sql_fragment")
        piece = requirement
        if isinstance(fragment, str) and fragment.strip():
            piece = f"{requirement} sql_fragment: {fragment.strip()}"
        if piece:
            lines.append(piece)
    return "\n".join(lines) or _CONFIRM


def _reconfirm(
    asked: str,
    *,
    requirement: str,
    suggested: str,
    space_id: str | None,
    session_id: str | None,
    notes: Sequence[str],
    code: str,
) -> dict[str, Any]:
    from dms_executor.envelope import assert_envelope_valid
    from dms_executor.sql_vote import reconfirm_envelope

    why = requirement.strip() or _CONFIRM
    closest = suggested.strip() or asked.strip() or why
    env = reconfirm_envelope(
        question=asked,
        why=why,
        closest_question=closest,
        space_id=space_id,
        session_id=session_id,
        named_reason=code,
    )
    block = env.get("reconfirm")
    if isinstance(block, dict):
        block["suggested_question"] = closest
        block["reason_code"] = "qualifier_ai"
        block["requirement"] = why
    assumptions = [item for item in (env.get("assumptions") or []) if isinstance(item, str)]
    for note in notes:
        line = f"qualifier_note: {note}"
        if line not in assumptions:
            assumptions.append(line)
    env["assumptions"] = assumptions
    env["rows"] = []
    env["values"] = []
    env["sql_used"] = None
    assert_envelope_valid(env)
    return env


def _result(
    action: str,
    sql: str,
    *,
    notes: list[str],
    repaired: bool,
    envelope: dict[str, Any] | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    return {
        "action": action,
        "sql": sql,
        "notes": list(notes),
        "repaired": repaired,
        "envelope": envelope,
        "reason": reason,
    }


def _busy(
    asked: str,
    sql: str,
    *,
    notes: list[str],
    retry_after_s: float | None,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    """OpenVault is busy: reconfirm with "busy, retry in N s". Nothing is served."""
    from dms_core.ov_chat import busy_reason, busy_text

    out = _result(
        "reconfirm",
        sql,
        notes=notes,
        repaired=False,
        envelope=_reconfirm(
            asked,
            requirement=busy_text(retry_after_s),
            suggested=asked,
            space_id=space_id,
            session_id=session_id,
            notes=notes,
            code=busy_reason(retry_after_s),
        ),
        reason=busy_reason(retry_after_s),
    )
    out["retry_after_s"] = retry_after_s
    return out


def _unsure(code: str, *, why: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "requirements": [
            {
                "requirement": _UNAVAILABLE,
                "verdict": "unsure",
                "sql_fragment": None,
                "column": None,
                "literal": None,
            }
        ],
        "suggested_question": "",
        "code": code,
    }
    if why:
        out["why"] = why
    return out


def _record_unparseable(payload: Any, why: str) -> None:
    """JUDGE-PARSE-01: keep the shape of a judge reply that could not be read.

    One line in the pipeline failure JSONL: which check failed, the finish
    reason (``length`` is a reply cut off at its token cap), and the reply's
    shape with no text from it. A reply can echo sample rows or cited literals,
    so no value is written: only lengths, the first and last character, brace
    and fence counts, key names, value types and verdict words. Never raises.
    """
    from dms_executor.reconfirm import pipeline_failure_jsonl_path

    try:
        finish = ""
        content: Any = payload
        choices = payload.get("choices") if isinstance(payload, dict) else None
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            finish = str(choices[0].get("finish_reason") or "")
            content = (choices[0].get("message") or {}).get("content")
        record: dict[str, Any] = {
            "stage": "judge_unparseable",
            "why": why,
            "finish_reason": finish,
        }
        record.update(_reply_shape(content))
        path = pipeline_failure_jsonl_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
    except Exception:
        return


def _reply_shape(content: Any) -> dict[str, Any]:
    """What a reply looked like, without one value from it."""
    shape: dict[str, Any] = {"content_type": type(content).__name__}
    text = content if isinstance(content, str) else ""
    if isinstance(content, list):
        text = "".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict)
        )
    if text or isinstance(content, str):
        body = text.strip()
        shape.update(
            {
                "chars": len(text),
                "first_char": body[:1],
                "last_char": body[-1:],
                "fences": text.count(_FENCE),
                "open_braces": text.count("{"),
                "close_braces": text.count("}"),
            }
        )
    data: Any = content if isinstance(content, dict) else None
    if data is None and text:
        try:
            data = _loads_reply(text)
        except (json.JSONDecodeError, TypeError, ValueError):
            data = None
    if isinstance(data, list):
        shape["top"] = "list"
        items: list[Any] = data
    elif isinstance(data, dict):
        shape["top"] = "object"
        shape["keys"] = sorted(str(k)[:40] for k in data)[:20]
        raw = data.get("requirements")
        shape["requirements_type"] = type(raw).__name__
        items = raw if isinstance(raw, list) else []
    else:
        return shape
    types: dict[str, set[str]] = {}
    verdicts: list[str] = []
    for item in items[:20]:
        if not isinstance(item, dict):
            types.setdefault("<item>", set()).add(type(item).__name__)
            continue
        for key, value in item.items():
            types.setdefault(str(key)[:40], set()).add(type(value).__name__)
        word = item.get("verdict")
        if isinstance(word, str) and len(word) <= 24 and set(word.lower()) <= _VERDICT_WORD:
            verdicts.append(word)
        else:
            verdicts.append("<missing>" if word is None else "<other>")
    shape["items"] = len(items)
    shape["item_types"] = {k: sorted(v) for k, v in sorted(types.items())}
    shape["verdicts"] = verdicts
    return shape


def _probe_literals(
    requirements: list[dict[str, Any]],
    *,
    schema: Sequence[Mapping[str, Any]],
    warehouse: Path | None,
    grantable: set[str] | None,
    sql: str | None = None,
) -> list[dict[str, Any]]:
    """Each honored filter value the SQL tests with ``=`` or ``IN`` must be stored.

    The values come from the SQL itself, so a range, LIKE, or function filter
    (``timestamp >= '2026-06-01'``, ``EXTRACT(MONTH FROM ts) = 6``) has no
    single stored value and is not looked up. When the SQL does not parse,
    the value the verifier cited is looked up, as before.
    """
    if warehouse is None or not Path(warehouse).is_file():
        out: list[dict[str, Any]] = []
        for item in requirements:
            literal = item.get("literal")
            stored = _equality_literals(sql, str(item.get("column") or ""))
            if literal is not None and item.get("verdict") == "honored" and stored != []:
                out.append(_missing_literal(item))
            else:
                out.append(item)
        return out
    from dms_executor.demo_warehouse import connect_serving

    con = connect_serving(Path(warehouse))
    try:
        checked: list[dict[str, Any]] = []
        for item in requirements:
            literal = item.get("literal")
            if item.get("verdict") != "honored" or not isinstance(literal, str):
                checked.append(item)
                continue
            column = str(item.get("column") or "")
            stored = _equality_literals(sql, column)
            if stored == []:
                checked.append(item)
                continue
            wanted = [literal] if stored is None else stored
            if all(_literal_in_column(con, schema, column, value, grantable) for value in wanted):
                checked.append(item)
            else:
                checked.append(_missing_literal(item))
        return checked
    finally:
        con.close()


def _equality_literals(sql: str | None, column: str) -> list[str] | None:
    """Values the SQL compares ``column`` to with ``=`` or ``IN``.

    None when there is no SQL or it does not parse. An empty list means the
    SQL filters that column some other way, or not at all.
    """
    name = column.strip().rsplit(".", 1)[-1].strip('"').lower()
    if not isinstance(sql, str) or not sql.strip() or not name:
        return None
    try:
        tree = parse_one(sql, read=SERVING_DIALECT)
    except Exception:
        return None

    def _is_column(node: Any) -> bool:
        return isinstance(node, exp.Column) and node.name.lower() == name

    found: list[str] = []
    for node in tree.find_all(exp.EQ):
        left, right = node.this, node.expression
        if _is_column(left) and isinstance(right, exp.Literal):
            found.append(str(right.this))
        elif _is_column(right) and isinstance(left, exp.Literal):
            found.append(str(left.this))
    for member in tree.find_all(exp.In):
        if _is_column(member.this):
            found.extend(str(v.this) for v in member.expressions if isinstance(v, exp.Literal))
    return found


def _missing_literal(item: Mapping[str, Any]) -> dict[str, Any]:
    """A filter value that is not stored in its granted column cannot pass.

    The requirement names the column, so the repair knows where to look and
    the user reads why no figure was given. The value itself is not echoed.
    """
    column = str(item.get("column") or "").strip()
    if column:
        text = f"a filter value is not stored in {column}"
    else:
        text = "a filter value is not stored in its column"
    return {
        "requirement": text,
        "verdict": "not_honored",
        "sql_fragment": item.get("sql_fragment"),
        "column": item.get("column"),
        "literal": None,
    }


def _literal_in_column(
    con: Any,
    schema: Sequence[Mapping[str, Any]],
    column: str,
    literal: str,
    grantable: set[str] | None,
) -> bool:
    pair = _resolve_column(schema, column, grantable)
    if pair is None:
        return False
    table, name = pair
    from dms_executor.bronze import quote_ident

    statement = f"SELECT 1 FROM {_quoted_table(table)} WHERE {quote_ident(name)} = ? LIMIT 1"
    if _probe_hit(con, statement, literal):
        return True
    number = _whole_number(literal)
    if number is None:
        return False
    return _probe_hit(con, statement, number)


def _probe_hit(con: Any, statement: str, value: Any) -> bool:
    try:
        row = con.execute(statement, [value]).fetchone()
    except Exception:
        return False
    return row is not None


def _whole_number(literal: str) -> int | None:
    body = literal[1:] if literal.startswith("-") else literal
    if not body or not body.isdigit():
        return None
    try:
        return int(literal)
    except ValueError:
        return None


def _resolve_column(
    schema: Sequence[Mapping[str, Any]],
    column: str,
    grantable: set[str] | None,
) -> tuple[str, str] | None:
    text = column.strip()
    if not text:
        return None
    if "." in text:
        table, name = text.rsplit(".", 1)
        if _column_granted(schema, table, name, grantable):
            return table, name
        return None
    hits: list[tuple[str, str]] = []
    for item in schema:
        table = str(item.get("table") or "")
        if _column_on(item, text) and _granted(table, grantable):
            hits.append((table, text))
    if len(hits) == 1:
        return hits[0]
    return None


def _column_granted(
    schema: Sequence[Mapping[str, Any]],
    table: str,
    column: str,
    grantable: set[str] | None,
) -> bool:
    if not _granted(table, grantable):
        return False
    for item in schema:
        if _same_table(str(item.get("table") or ""), table) and _column_on(item, column):
            return True
    return False


def _column_on(item: Mapping[str, Any], column: str) -> bool:
    raw = item.get("columns")
    if not isinstance(raw, list):
        return False
    for col in raw:
        if isinstance(col, Mapping) and str(col.get("name") or "") == column:
            return True
    return False


def _same_table(left: str, right: str) -> bool:
    return left == right or left.split(".")[-1] == right.split(".")[-1]


def _granted(table: str, grantable: set[str] | None) -> bool:
    if grantable is None:
        return True
    bare = table.split(".")[-1]
    allowed = {str(item) for item in grantable}
    allowed |= {item.split(".")[-1] for item in list(allowed)}
    folded = {item.casefold() for item in allowed}
    names = {table, bare, table.casefold(), bare.casefold()}
    return bool(names & allowed) or bool(names & folded)


def _schema(sql: str, warehouse: Path | None, grantable: set[str] | None) -> list[dict[str, Any]]:
    tree = _one_select(sql)
    if tree is None or warehouse is None or not Path(warehouse).is_file():
        return []
    from dms_executor.demo_warehouse import connect_serving

    tables: list[str] = []
    for table in tree.find_all(exp.Table):
        name = table.name
        if not isinstance(name, str) or not name:
            continue
        full = f"{table.db}.{name}" if table.db else name
        if full not in tables and _granted(full, grantable):
            tables.append(full)
    con = connect_serving(Path(warehouse))
    try:
        out: list[dict[str, Any]] = []
        for full in tables:
            try:
                described = con.execute(f"DESCRIBE {_quoted_table(full)}").fetchall()
            except Exception:
                continue
            columns = []
            for row in described:
                if not row:
                    continue
                columns.append(
                    {
                        "name": str(row[0]),
                        "type": str(row[1]) if len(row) > 1 else "",
                    }
                )
            out.append({"table": full, "columns": columns})
        return out
    finally:
        con.close()


def _probe(sql: str, warehouse: Path | None) -> dict[str, Any]:
    empty: dict[str, Any] = {"explain": "", "explain_error": "", "sample_rows": []}
    tree = _one_select(sql)
    if tree is None or warehouse is None or not Path(warehouse).is_file():
        empty["explain_error"] = "not_a_select" if tree is None else "warehouse_missing"
        return empty
    from dms_executor.demo_warehouse import connect_serving

    limited = tree.copy()
    limited.set("limit", exp.Limit(expression=exp.Literal.number(_PROBE_LIMIT)))
    con = connect_serving(Path(warehouse))
    try:
        explain, explain_error = _explain(con, sql)
        sample = _sample(con, limited.sql(dialect=SERVING_DIALECT), _one_table(tree))
        return {"explain": explain, "explain_error": explain_error, "sample_rows": sample}
    finally:
        con.close()


def _explain(con: Any, sql: str) -> tuple[str, str]:
    try:
        cursor = con.execute("EXPLAIN " + sql)
        lines = []
        for row in cursor.fetchall():
            lines.append(" ".join("" if part is None else str(part) for part in row))
        return "\n".join(lines), ""
    except Exception as exc:
        return "", type(exc).__name__


def _sample(con: Any, sql: str, table: str | None) -> list[dict[str, Any]]:
    try:
        cursor = con.execute(sql)
        description = cursor.description or []
        names = [str(item[0]) for item in description if item]
        rows = cursor.fetchall()
    except Exception:
        return []
    from dms_executor.ask_column_mask import column_masked

    out: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for index, name in enumerate(names):
            raw = row[index] if index < len(row) else None
            hidden = column_masked(table, name, values=[raw])
            item[name] = None if hidden else _json_cell(raw)
        out.append(item)
    return out


def _one_table(tree: Any) -> str | None:
    names: list[str] = []
    for table in tree.find_all(exp.Table):
        name = table.name
        if isinstance(name, str) and name and name not in names:
            names.append(name)
    if len(names) == 1:
        return names[0]
    return None


def _one_select(sql: str) -> Any:
    if not isinstance(sql, str) or not sql.strip():
        return None
    try:
        tree = parse_one(sql, read=SERVING_DIALECT)
    except Exception:
        return None
    if not isinstance(tree, exp.Query):
        return None
    return tree


def _quoted_table(full: str) -> str:
    from dms_executor.bronze import quote_ident

    return ".".join(quote_ident(part) for part in full.split(".") if part)


def _json_cell(value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return value
    if isinstance(value, str):
        return value
    return str(value)


def _sql_from_payload(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    sql = payload.get("query_sql")
    if isinstance(sql, str) and sql.strip():
        return sql.strip()
    from cortex_client.compute import insights_query_sql

    found = insights_query_sql(payload)
    if isinstance(found, str) and found.strip():
        return found.strip()
    return None


def _api_key() -> str:
    for name in API_KEY_ENVS:
        raw = os.environ.get(name, "").strip()
        if raw.startswith(API_KEY_PREFIX):
            return raw
    return ""


def _normalize_verdict(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower().replace(" ", "_").replace("-", "_")
    text = _VERDICT_ALIASES.get(text, text)
    if text in _VERDICTS:
        return text
    return None


def _text(value: Any) -> str:
    """A field the judge was asked to give as text. A number is its digits."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return "\n".join(v.strip() for v in value if v.strip())
    return ""


def _literal(value: Any) -> str | None:
    """The cited filter value as text, so the stored-value check still runs.

    A number or a list of values is kept as its JSON text rather than dropped:
    a dropped literal would skip the check that the value is stored.
    """
    if isinstance(value, str):
        return value if value != "" else None
    if value is None:
        return None
    if isinstance(value, (bool, int, float)):
        return json.dumps(value)
    if isinstance(value, list) and value:
        return json.dumps(value, default=str)
    return None


def _unwrap(payload: Any) -> Any:
    if isinstance(payload, str):
        return _loads_reply(payload)
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            # A list of text parts is one reply.
            content = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") in (None, "text")
            )
        if isinstance(content, str):
            return _loads_reply(content)
        if isinstance(content, dict):
            return content
    return payload


def _loads_reply(content: str) -> Any:
    try:
        return json.loads(content)
    except json.JSONDecodeError as first:
        stripped = _strip_one_fence(content)
        if stripped != content:
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                pass
        found = _first_object(content)
        if found is None:
            raise first from None
        return found


def _first_object(text: str) -> dict[str, Any] | None:
    """The JSON object inside prose or a fence that is not the first line.

    The first object that names ``requirements`` wins, else the first object.
    A cut-off reply has no whole object and stays unreadable.
    """
    decoder = json.JSONDecoder()
    first: dict[str, Any] | None = None
    at = text.find("{")
    while at >= 0:
        try:
            value, _end = decoder.raw_decode(text, at)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict):
            if "requirements" in value:
                return value
            if first is None:
                first = value
        at = text.find("{", at + 1)
    return first


def _strip_one_fence(text: str) -> str:
    """Drop one opening fence line and one trailing fence. No regex."""
    body = text.strip()
    if not body.startswith(_FENCE):
        return text
    newline = body.find("\n")
    if newline < 0:
        return text
    rest = body[newline + 1 :].rstrip()
    if rest.endswith(_FENCE):
        rest = rest[: -len(_FENCE)].rstrip()
    return rest


def _reject_model_keys(value: Any) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).casefold() in _MODEL_KEYS:
                raise QualifierCallError("model_key_refused")
            _reject_model_keys(item)
    elif isinstance(value, list):
        for item in value:
            _reject_model_keys(item)


__all__ = [
    "QUALIFIER_AI_ENV",
    "NOTE_KINDS",
    "bind_qualifier_repair",
    "bind_qualifier_transport",
    "candidate_notes",
    "deciding_qualifier_reason",
    "is_candidate_note",
    "note_reconfirm",
    "parse_qualifier_reply",
    "qualifier_ai_enabled",
    "repair_from_compute",
    "request_body",
    "reset_qualifier_repair",
    "reset_qualifier_transport",
    "review_candidate",
]
