"""Ask back when a question has more than one reading. Default off.

``DMS_AI_CLARIFY`` off: callers do not enter this module.

On, one OpenVault call with role ``reason`` reads the question, the ontology
slice, the schema slice, and verified examples. It returns
``answerable``, ``ambiguous``, or ``unanswerable``. Ambiguous, or a missing
slot, becomes a clarify block with 2 to 4 readings. Each preview is static-
checked and not executed. A pick re-checks grants and sends the chosen
reading through the normal ask path. The preview is not the answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dms_core.ids import mint_id

_ON = frozenset({"1", "true", "yes", "on"})
CLARIFY_ENV = "DMS_AI_CLARIFY"
ROLE_REASON = "reason"
_CATEGORIES = frozenset({"answerable", "ambiguous", "unanswerable"})
_LEASE = frozenset(
    {
        "ServingLeaseCap",
        "ServingLeaseQueueFull",
        "ServingWaitCancelled",
        "ServingDeadlineExceeded",
        "ServingDeadlineReserve",
        "OpenVaultTokenError",
    }
)
_STORE_CAP = 32
_LOCK = threading.Lock()
_PENDING: dict[str, dict[str, Any]] = {}
_ORDER: list[str] = []


def ai_clarify_enabled(env: os._Environ[str] | None = None) -> bool:
    """``DMS_AI_CLARIFY``: off unless set to a true token."""
    source = os.environ if env is None else env
    return source.get(CLARIFY_ENV, "").strip().lower() in _ON


@dataclass
class Pick:
    """A refusal envelope, or a question the caller must ask on the normal path."""

    envelope: dict[str, Any] | None = None
    question: str | None = None
    space_id: str | None = None
    session_id: str | None = None
    tables: list[str] | None = None
    ran: dict[str, Any] | None = None
    #: ASKBACK-PICK-01: the picked reading's stored SQL, to run as it stands.
    reading: dict[str, Any] | None = None
    #: NL61: a connect or define pick. The plan is already stored. No re-ask.
    choice: dict[str, Any] | None = None
    #: A plain-path reading: its text and checked statement, for the re-ask, and whether
    #: the card told the person which cells the figure leaves out (dms#947).
    picked: tuple[str, str, bool] | None = None
    #: The other plain readings of the same card (text, statement, second line), shown
    #: again when the picked statement is refused (NO-DEAD-END-01 point 4).
    others: tuple[tuple[str, str, str], ...] = ()


def clarify_before_sql(
    question: str,
    *,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    warehouse: Path | None,
    grantable: set[str],
    dialect: str,
    ontology: Any,
    space_id: str | None,
    session_id: str | None,
    embedder: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any] | str | None:
    """One understand call.

    ``"answerable"`` means the caller continues and does not climb.
    ``None`` means no verdict. The caller climbs and does not read the question.
    A dict is a clarify, an unanswerable reconfirm, or an ungranted refusal.
    Ungranted is never a clarify.
    """
    payload = _call(
        compute,
        {
            "sql_vote_prompt": _understand_prompt(
                question,
                ontology=ontology,
                warehouse=warehouse,
                grantable=grantable,
                dialect=dialect,
                space_id=space_id,
                embedder=embedder,
            ),
            "sql_vote_kind": "understand",
            "route_hint": ROLE_REASON,
        },
    )
    verdict = parse_understand(payload if isinstance(payload, dict) else None)
    # No structured verdict. The caller climbs. A silent model is not a serve.
    if verdict is None:
        return None
    if verdict["category"] == "answerable" and not verdict["missing"]:
        return "answerable"
    if verdict["category"] == "unanswerable" or not verdict["readings"]:
        return _not_in_data(
            question,
            ontology=ontology,
            grantable=grantable,
            space_id=space_id,
            session_id=session_id,
        )
    checked = _previews(
        verdict["readings"],
        compute=compute,
        grantable=grantable,
        dialect=dialect,
    )
    granted = [item for item in checked if item["gap"] is None]
    refused = [item for item in checked if item["gap"] is not None]
    if not granted:
        if refused:
            return _ungranted(question, space_id=space_id, session_id=session_id)
        return _not_in_data(
            question,
            ontology=ontology,
            grantable=grantable,
            space_id=space_id,
            session_id=session_id,
        )
    return _clarify_envelope(
        question,
        granted,
        space_id=space_id,
        session_id=session_id,
        grantable=grantable,
        dialect=dialect,
    )


def parse_understand(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """Structured verdict, or None when the payload is not one.

    A JSON object in ``query_sql`` is a verdict, not SQL, and is cleared.
    """
    if not isinstance(payload, dict):
        return None
    raw = payload.get("clarify_verdict")
    if isinstance(raw, str):
        raw = _json_object(raw)
    if not isinstance(raw, dict):
        sql = str(payload.get("query_sql") or "").strip()
        parsed = _json_object(sql) if sql.startswith("{") else None
        if isinstance(parsed, dict) and parsed.get("category") is not None:
            payload["query_sql"] = ""
            raw = parsed
        else:
            return None
    category = str(raw.get("category") or "").strip().lower()
    if category not in _CATEGORIES:
        return None
    readings: list[dict[str, Any]] = []
    for item in raw.get("readings") or []:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text") or "").split())
        if not text:
            continue
        readings.append(
            {
                "id": _reading_id(item.get("id"), len(readings) + 1),
                "text": text,
                "slots": _slots(item.get("slots")),
            }
        )
        if len(readings) == 4:
            break
    missing: list[str] = []
    for item in raw.get("missing") or []:
        if isinstance(item, str) and item.strip():
            missing.append(item.strip()[:40])
        if len(missing) == 6:
            break
    return {"category": category, "readings": readings, "missing": missing}


def peek_clarify(clarify_id: str) -> dict[str, Any] | None:
    """The card, or None when it is unknown or belongs to another owner."""
    from dms_core.request_owner import owner_matches

    with _LOCK:
        found = _PENDING.get(str(clarify_id or ""))
    if not isinstance(found, dict) or not owner_matches(found.get("owner")):
        return None
    return dict(found)


def resolve_pick(
    clarify_id: str,
    *,
    reading_id: str | None,
    text: str | None,
    grantable: set[str],
    dialect: str,
) -> Pick:
    """Grant-check a stored reading, or take one free-text question.

    A refusal keeps the card so another reading can be picked. A question
    consumes the card. The preview SQL is not returned as the thing to run.
    """
    from dms_core.request_owner import owner_matches

    with _LOCK:
        pending = _PENDING.get(str(clarify_id or ""))
        # Another owner's card is unknown to this caller, and stays pickable.
        if pending is None or not owner_matches(pending.get("owner")):
            raise KeyError(clarify_id)
        snapshot = dict(pending)
        readings = list(pending.get("readings") or [])
    typed = " ".join(str(text or "").split())
    if typed:
        if snapshot.get("free_text_ok") is not True:
            raise ValueError("free text already used")
        _drop(clarify_id)
        return Pick(
            question=typed,
            space_id=_str_or_none(snapshot.get("space_id")),
            session_id=_str_or_none(snapshot.get("session_id")),
            tables=_tables(snapshot.get("tables")),
        )
    chosen = None
    for item in readings:
        if isinstance(item, dict) and str(item.get("id") or "") == str(reading_id or ""):
            chosen = item
            break
    if chosen is None:
        raise ValueError("unknown reading")
    if snapshot.get("choice_plan") is True:
        kind = str(chosen.get("kind") or "")
        plan_id = str(snapshot.get("plan_id") or "")
        if kind == "reading":
            sql = str(chosen.get("sql") or "")
            if not sql or sql_hash(sql) != str(chosen.get("sql_hash") or ""):
                raise ValueError("reading sql changed")
            _drop(clarify_id)
            return Pick(
                space_id=_str_or_none(snapshot.get("space_id")),
                session_id=_str_or_none(snapshot.get("session_id")),
                reading={
                    "sql": sql,
                    "text": str(chosen.get("text") or ""),
                    "question": str(snapshot.get("question") or ""),
                    "space_id": _str_or_none(snapshot.get("space_id")),
                    "session_id": _str_or_none(snapshot.get("session_id")),
                    "warehouse": str(snapshot.get("warehouse") or ""),
                    "grantable": sorted(str(name) for name in grantable if str(name).strip()),
                    "plan_id": plan_id,
                },
            )
        if kind in ("connect", "define"):
            _drop(clarify_id)
            return Pick(
                choice={
                    "kind": kind,
                    "text": str(chosen.get("text") or ""),
                    "plan_id": plan_id,
                    "question": str(snapshot.get("question") or ""),
                    "space_id": _str_or_none(snapshot.get("space_id")),
                    "session_id": _str_or_none(snapshot.get("session_id")),
                }
            )
        raise ValueError("unknown choice")
    if snapshot.get("sql_readings") is True:
        if chosen.get("kind") == "neither":
            # Nothing runs. The card stays, so a reading can still be picked.
            return Pick(
                envelope=_neither(
                    str(snapshot.get("question") or ""),
                    space_id=_str_or_none(snapshot.get("space_id")),
                    session_id=_str_or_none(snapshot.get("session_id")),
                )
            )
        sql = str(chosen.get("sql") or "")
        if not sql or sql_hash(sql) != str(chosen.get("sql_hash") or ""):
            raise ValueError("reading sql changed")
        _drop(clarify_id)
        return Pick(
            space_id=_str_or_none(snapshot.get("space_id")),
            session_id=_str_or_none(snapshot.get("session_id")),
            reading={
                "sql": sql,
                "text": str(chosen.get("text") or ""),
                "question": str(chosen.get("question") or snapshot.get("question") or ""),
                "space_id": _str_or_none(snapshot.get("space_id")),
                "session_id": _str_or_none(snapshot.get("session_id")),
                "warehouse": str(snapshot.get("warehouse") or ""),
                # Grants as they are now, not as they were when the card was made.
                "grantable": sorted(str(name) for name in grantable if str(name).strip()),
                # F-TBD-117: a registered pick kind runs its rewrite after the gates.
                "pick_kind": str(chosen.get("pick_kind") or ""),
                # The refusal the card showed; the pick settles that one exactly.
                "pick_reason": str(chosen.get("pick_reason") or ""),
            },
        )
    if snapshot.get("question_readings") is True:
        if chosen.get("kind") == "neither":
            return Pick(
                envelope=_neither(
                    str(snapshot.get("question") or ""),
                    space_id=_str_or_none(snapshot.get("space_id")),
                    session_id=_str_or_none(snapshot.get("session_id")),
                )
            )
        _drop(clarify_id)
        if chosen.get("plain"):
            return Pick(
                question=str(snapshot.get("question") or ""),
                space_id=_str_or_none(snapshot.get("space_id")),
                session_id=_str_or_none(snapshot.get("session_id")),
                tables=_tables(snapshot.get("tables")),
                picked=(
                    str(chosen.get("text") or ""),
                    str(chosen.get("sql") or ""),
                    chosen.get("leaves_out") is True,
                ),
                others=tuple(
                    (str(item.get("text") or ""), str(item.get("sql") or ""),
                     str(item.get("uses") or ""))
                    for item in readings
                    if isinstance(item, dict) and item is not chosen and item.get("plain")
                    and str(item.get("sql") or "")
                ),
            )
        # ASKBACK-CARDS-01: an action card names its own question and tables.
        return Pick(
            question=str(chosen.get("ask_question") or chosen.get("text") or ""),
            space_id=_str_or_none(snapshot.get("space_id")),
            session_id=_str_or_none(snapshot.get("session_id")),
            tables=_tables(chosen.get("ask_tables", snapshot.get("tables"))),
        )
    gap = _static_gap(str(chosen.get("sql_preview") or ""), grantable, dialect)
    if gap:
        return Pick(
            envelope=_ungranted(
                str(snapshot.get("question") or ""),
                space_id=_str_or_none(snapshot.get("space_id")),
                session_id=_str_or_none(snapshot.get("session_id")),
            )
        )
    _drop(clarify_id)
    return Pick(
        question=_bound_question(chosen),
        space_id=_str_or_none(snapshot.get("space_id")),
        session_id=_str_or_none(snapshot.get("session_id")),
        tables=_tables(snapshot.get("tables")),
    )


def run_pick(
    clarify_id: str,
    *,
    reading_id: str | None,
    text: str | None,
    grantable: set[str],
    dialect: str,
    ask: Callable[..., dict[str, Any]] | None = None,
) -> Pick:
    """``resolve_pick``, then ``ask`` when the pick selected a question."""
    picked = resolve_pick(
        clarify_id,
        reading_id=reading_id,
        text=text,
        grantable=grantable,
        dialect=dialect,
    )
    if picked.question and ask is not None and picked.reading is None:
        from dms_executor.plain_path import picked_reading

        chosen = picked_reading(*picked.picked, others=picked.others) if picked.picked else None
        with chosen if chosen is not None else nullcontext():
            picked.ran = ask(
                picked.question,
                space_id=picked.space_id,
                session_id=picked.session_id,
                tables=picked.tables,
            )
    return picked


def _understand_prompt(
    question: str,
    *,
    ontology: Any,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str,
    space_id: str | None,
    embedder: Callable[[list[str]], Any] | None,
) -> str:
    body = (
        "Classify this question against the schema and ontology. "
        "Return a JSON object and nothing else. "
        "category is answerable, ambiguous, or unanswerable. "
        "readings is a list of 2 to 4 objects with id, text, and slots. "
        "text is one plain line describing that reading. "
        "missing is a list of slot names the question does not fix. "
        "Do not write SQL.\n"
        f"Ontology:\n{_ontology_slice(ontology)}\n"
        f"Schema:\n{_schema_slice(warehouse, grantable, question=question)}\n"
        f"Examples:\n{_examples(question, space_id, warehouse, grantable, dialect, embedder)}"
    )
    return f"{body}\nQuestion:\n{question}"


def _preview_prompt(text: str, slots: dict[str, str]) -> str:
    slot_line = json.dumps(slots, sort_keys=True) if slots else "{}"
    return (
        "Write one SELECT for this reading. Use only granted tables and columns. "
        f"Return SQL only.\nSlots:\n{slot_line}\nQuestion:\n{text}"
    )


def _previews(
    readings: list[dict[str, Any]],
    *,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    grantable: set[str],
    dialect: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in readings[:4]:
        payload = _call(
            compute,
            {
                "sql_vote_prompt": _preview_prompt(str(item["text"]), dict(item["slots"])),
                "sql_vote_kind": "preview",
            },
        )
        sql = _sql_text(payload if isinstance(payload, dict) else None)
        gap = _static_gap(sql, grantable, dialect) if sql else "no_sql"
        out.append({**item, "sql_preview": sql, "gap": gap})
    return out


def _clarify_envelope(
    question: str,
    readings: list[dict[str, Any]],
    *,
    space_id: str | None,
    session_id: str | None,
    grantable: set[str],
    dialect: str,
) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid, attach_clarify_block

    clarify_id = mint_id("clr")
    lines = ["Which reading should I answer?"]
    lines.extend(f"{index}. {item['text']}" for index, item in enumerate(readings, 1))
    env = build_abstain(
        reason="clarify_ambiguous",
        ticket_reason="clarify_ambiguous",
        question=question,
        stage="generative",
        answer_id="ans_clarify",
        text="\n".join(lines),
        abstain_reason="clarify_ambiguous",
        rows=[],
        sql_used=None,
        assumptions=["clarify_ambiguous"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="needs_clarification",
    )
    attach_clarify_block(
        env,
        question=question,
        readings=readings,
        clarify_id=clarify_id,
    )
    assert_envelope_valid(env)
    stored = []
    for item in readings:
        stored.append(
            {
                "id": item["id"],
                "text": item["text"],
                "slots": dict(item["slots"]),
                "sql_preview": item["sql_preview"],
            }
        )
    _save(
        clarify_id,
        {
            "question": question,
            "readings": stored,
            "space_id": space_id,
            "session_id": session_id,
            "tables": sorted(grantable),
            "dialect": dialect,
            "free_text_ok": True,
        },
    )
    return env


def _not_in_data(
    question: str,
    *,
    ontology: Any,
    grantable: set[str],
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    available = _available(ontology, grantable)
    shown = ", ".join(available) if available else "nothing granted"
    env = build_abstain(
        reason="not_in_data",
        ticket_reason="not_in_data",
        question=question,
        stage="generative",
        answer_id="ans_not_in_data",
        text=f"This Space cannot answer that. Available: {shown}.",
        abstain_reason="not_in_data",
        rows=[],
        sql_used=None,
        assumptions=["not_in_data", "available:" + shown],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    env["reconfirm"] = {
        "reason_code": "not_in_data",
        "reason_text": env.get("text") or "",
        "suggested_question": "",
        "available": available,
    }
    assert_envelope_valid(env)
    return env


def _neither(
    question: str,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    """The reply to a "neither" pick. No SQL ran and no figure is stated."""
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    env = build_abstain(
        reason="clarify_neither",
        question=question,
        stage="generative",
        answer_id="ans_clarify_neither",
        text="Type the question the way you mean it, and I will ask that instead.",
        abstain_reason="clarify_neither",
        rows=[],
        sql_used=None,
        assumptions=["clarify_neither"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
        log_ticket=False,
    )
    assert_envelope_valid(env)
    return env


def _ungranted(
    question: str,
    *,
    space_id: str | None,
    session_id: str | None,
) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    env = build_abstain(
        reason="ungranted",
        ticket_reason="ungranted",
        question=question,
        stage="generative",
        answer_id="ans_clarify_ungranted",
        text="That reading uses a table this Space does not grant, so I am not running it.",
        abstain_reason="ungranted",
        rows=[],
        sql_used=None,
        assumptions=["ungranted"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    assert_envelope_valid(env)
    return env


def _static_gap(sql: str, grantable: set[str], dialect: str) -> str | None:
    from dms_executor.grant_struct import serve_gap

    if not str(sql or "").strip():
        return "no_sql"
    return serve_gap(sql, grantable=set(grantable), dialect=dialect or None)


def _sql_text(payload: dict[str, Any] | None) -> str:
    if not isinstance(payload, dict):
        return ""
    if payload.get("clarify_verdict") is not None:
        return ""
    sql = str(payload.get("query_sql") or "").strip()
    if not sql or sql.startswith("{"):
        return ""
    return sql


def _call(
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    ctx: dict[str, Any],
) -> dict[str, Any] | None:
    try:
        return compute(ctx)
    except Exception as exc:
        if type(exc).__name__ in _LEASE:
            raise
        return None


def _json_object(text: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _reading_id(raw: Any, index: int) -> str:
    text = str(raw or "").strip()
    if text and len(text) <= 16 and text.replace("_", "").isalnum():
        return text
    return f"r{index}"


def _slots(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, val in list(raw.items())[:8]:
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(val, bool) or not isinstance(val, (str, int, float)):
            continue
        out[key.strip()[:40]] = str(val)[:80]
    return out


def _ontology_slice(ontology: Any) -> str:
    if ontology is None:
        return "{}"
    measures = []
    for name, measure in list(getattr(ontology, "measures", {}).items())[:12]:
        measures.append(
            {
                "id": str(name),
                "grain": str(getattr(measure, "grain", "") or ""),
            }
        )
    objects = []
    for name, obj in list(getattr(ontology, "objects", {}).items())[:12]:
        objects.append(
            {
                "name": str(name),
                "relation": str(getattr(obj, "relation", "") or ""),
            }
        )
    return json.dumps({"measures": measures, "objects": objects}, sort_keys=True)[:2000]


def _schema_slice(
    warehouse: Path | None, grantable: set[str], *, question: str | None = None
) -> str:
    """Granted tables and columns. Flag off: 6 x 6, name order, 2000 chars.

    ``DMS_ASKBACK_DIFF=1`` widens it (askback_diff limits) and puts the tables
    the intent verdict names first, so a wide Space is not cut alphabetically.
    """
    from dms_executor import askback_diff

    if warehouse is None or not Path(warehouse).is_file():
        return "{}"
    n_tables, n_cols, n_chars = 6, 6, 2000
    verdict: dict[str, Any] | None = None
    if askback_diff.diff_enabled():
        n_tables = askback_diff.CLARIFY_TABLES
        n_cols = askback_diff.CLARIFY_COLUMNS
        n_chars = askback_diff.CLARIFY_CHARS
        from dms_executor.ask_intent import cached_verdict

        verdict = cached_verdict(question)
    granted = {name.casefold() for name in grantable}
    try:
        from dms_executor.demo_warehouse import connect_serving

        con = connect_serving(Path(warehouse))
        try:
            rows = con.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
            ).fetchall()
        finally:
            con.close()
    except Exception:
        return "{}"
    tables: dict[str, list[str]] = {}
    for table, column in rows:
        if str(table).casefold() not in granted:
            continue
        cols = tables.setdefault(str(table), [])
        if len(cols) < n_cols:
            cols.append(str(column))
        if verdict is None and len(tables) > n_tables and len(cols) >= n_cols:
            break
    order = askback_diff.clarify_table_order(tables, verdict)[:n_tables]
    kept = [{"name": name, "columns": tables[name]} for name in order]
    return json.dumps({"tables": kept}, sort_keys=True)[:n_chars]


def _examples(
    question: str,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str,
    embedder: Callable[[list[str]], Any] | None,
) -> str:
    try:
        from dms_executor.verified_queries import examples_text, retrieve_verified_examples

        rows = retrieve_verified_examples(
            question,
            space_id=space_id,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
            embedder=embedder,
        )
        return examples_text(rows[:3])[:2000]
    except Exception as exc:
        if type(exc).__name__ in _LEASE:
            raise
        return ""


def _available(ontology: Any, grantable: set[str]) -> list[str]:
    names: list[str] = []
    if ontology is not None:
        for name in list(getattr(ontology, "measures", {}))[:8]:
            names.append(str(name))
    for table in sorted(grantable):
        if table not in names:
            names.append(table)
        if len(names) >= 8:
            break
    return names[:8]


def _bound_question(reading: dict[str, Any]) -> str:
    text = str(reading.get("text") or "")
    slots = reading.get("slots") if isinstance(reading.get("slots"), dict) else {}
    if not slots:
        return text
    return "slots:\n" + json.dumps(slots, sort_keys=True) + "\nQuestion:\n" + text


def save_question_readings(
    clarify_id: str,
    *,
    question: str,
    readings: list[dict[str, Any]],
    space_id: str | None,
    session_id: str | None,
    tables: list[str] | None,
) -> None:
    """Store ask-back readings. A pick re-asks the reading. It does not run a preview.

    ``tables`` None means the pick asks with the Space's grants, not an empty list.
    """
    _save(
        clarify_id,
        {
            "question": question,
            "readings": readings,
            "space_id": space_id,
            "session_id": session_id,
            "tables": list(tables) if tables is not None else None,
            "question_readings": True,
            "free_text_ok": False,
        },
    )


def save_choice_plan(
    clarify_id: str,
    *,
    question: str,
    plan_id: str,
    readings: list[dict[str, Any]],
    space_id: str | None,
    session_id: str | None,
    warehouse: str,
) -> None:
    """NL61: one plan, one branch per choice. A pick runs the stored branch."""
    _save(
        clarify_id,
        {
            "question": question,
            "plan_id": plan_id,
            "readings": [
                {
                    "id": str(item.get("id") or ""),
                    "kind": str(item.get("kind") or ""),
                    "text": str(item.get("text") or ""),
                    "uses": str(item.get("uses") or ""),
                    "sql": str(item.get("sql") or ""),
                    "sql_hash": sql_hash(str(item.get("sql") or "")),
                }
                for item in readings
                if isinstance(item, dict)
            ],
            "space_id": space_id,
            "session_id": session_id,
            "tables": None,
            "warehouse": warehouse,
            "choice_plan": True,
            "free_text_ok": False,
        },
    )
    from dms_core.request_owner import choice_owner

    owner = choice_owner(space_id, session_id)
    if owner is None:
        return
    with _LOCK:
        pending = _PENDING.get(clarify_id)
        if isinstance(pending, dict):
            pending["owner"] = owner


def sql_hash(sql: str) -> str:
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


def save_sql_readings(
    clarify_id: str,
    *,
    question: str,
    readings: list[dict[str, Any]],
    space_id: str | None,
    session_id: str | None,
    warehouse: str,
) -> None:
    """ASKBACK-PICK-01: readings that each carry their own probed SQL.

    A pick runs only that reading's SQL, kept here server side and hashed;
    the client sends ids, never SQL. Free text is one new question.
    """
    _save(
        clarify_id,
        {
            "question": question,
            "readings": [_stored_reading(item) for item in readings if isinstance(item, dict)],
            "space_id": space_id,
            "session_id": session_id,
            "tables": None,
            "warehouse": warehouse,
            "sql_readings": True,
            "free_text_ok": True,
        },
    )


def _stored_reading(item: dict[str, Any]) -> dict[str, Any]:
    sql = str(item.get("sql") or "")
    out = {
        "id": str(item.get("id") or ""),
        "text": str(item.get("text") or ""),
        "sql": sql,
        "sql_hash": sql_hash(sql),
    }
    if item.get("kind") == "neither":
        out["kind"] = "neither"  # ASKBACK-CARDS-01: runs nothing
    if isinstance(item.get("question"), str) and item["question"]:
        # OFFTOPIC-ASKBACK-01 (dms#975): the SQL was written for this question, not the
        # asked one, so a pick runs and gates it as this question (#645).
        out["question"] = item["question"]
    if isinstance(item.get("pick_kind"), str) and item["pick_kind"]:
        out["pick_kind"] = item["pick_kind"]  # F-TBD-117: a registered pick kind
        out["pick_reason"] = str(item.get("pick_reason") or "")
    return out


def _save(clarify_id: str, pending: dict[str, Any]) -> None:
    """The one place a card is stored. It is bound to the request owner."""
    from dms_core.request_owner import current_owner

    pending["owner"] = current_owner()
    with _LOCK:
        _PENDING[clarify_id] = pending
        _ORDER.append(clarify_id)
        while len(_ORDER) > _STORE_CAP:
            old = _ORDER.pop(0)
            _PENDING.pop(old, None)


def _drop(clarify_id: str) -> None:
    with _LOCK:
        _PENDING.pop(str(clarify_id or ""), None)


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _tables(value: Any) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [item for item in value if isinstance(item, str)]
