"""A question planned over the Space's confirmed ontology (CONNECT-ASK-02, dms#284).

``DMS_ONTO_ASK`` defaults off; only the exact digit 1 turns it on. Off, the ask path does
not import this module's work and nothing changes. On, every question in a Space that is
not a demo Space (and whose tables are in the lake) is answered here or not at all:

1. no confirmed ontology -> ``no_confirmed_ontology``, before any model call;
2. the model (OpenVault, role ``sql``, the plain path's own transport) fills a plan over
   confirmed objects, links and measures. Proposed and refused items are never sent;
3. DMS checks the plan and writes the SQL (:mod:`dms_executor.onto_plan`);
4. the SQL passes the one join gate (``space_ontology.unverified_join_reason``) on the
   confirmed links alone, then the plain path's own checks, and runs read-only;
5. the model writes the answer from the rows, and the plain path's figure check holds it.

A question that needs something unconfirmed is an abstain that names it, with
``not_confirmed`` on the envelope so the page can offer to propose it. There is no
fall-back to free SQL, to inferred keys or to the demo ontology.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from sqlglot import exp

from dms_executor import plain_path as pp
from dms_executor.onto_plan import (
    CANNOT_PLAN,
    NO_LINK,
    NO_MEASURE,
    NO_OBJECT,
    Compiled,
    Fix,
    Known,
    NotConfirmed,
    Plan,
    Unclear,
    check_and_compile,
    family,
    parse_plan,
)
from dms_executor.onto_view import ConfirmedView, confirmed_view, enabled, scoped_items

PLAN_ORIGIN = "ontology_plan"
NO_ONTOLOGY = "no_confirmed_ontology"
UNCLEAR = "link_unclear"
MEASURE_UNCLEAR = "measure_unclear"
BAD_PLAN = "plan_not_usable"
MODEL_UNAVAILABLE = "model_unavailable"
STORE_UNREADABLE = "ontology_store_unreadable"
PROMPTS = Path(__file__).resolve().parents[3] / "prompts" / "onto_ask"
#: One plan and two corrections. A correction is about form, never about meaning.
MAX_TURNS = 3
#: ``DATE_TRUNC`` reads one row and gives one value, like the ``CAST`` the gate already reads.
DATE_BUCKETS = (exp.DateTrunc, exp.TimestampTrunc)
#: Rows past the cut that are read to see whether the cut falls inside a tie.
TIE_LOOK = 50


def rest_as_before() -> bool:
    """``DMS_ONTO_ASK_REST=1``: what is confirmed answers first, the rest goes to the old lanes.

    For a DMS that already answers people. Off, a question past what is confirmed is refused.
    On, it is handed on, and the answer says that no confirmed definition stood behind it.
    """
    return os.environ.get("DMS_ONTO_ASK_REST") == "1"


#: Refusals that mean "nobody confirmed this yet". A plan that does not hold, an ontology that
#: cannot be read and a link that is unclear stay refusals: those are faults, not gaps.
_GAPS = frozenset({NO_ONTOLOGY, NO_MEASURE, NO_LINK, NO_OBJECT})
NOT_CONFIRMED_LINE = (
    "This rests on the data itself. Your company has not confirmed a definition for it yet."
)


def say_not_confirmed(env: dict[str, Any], refused: Mapping[str, Any]) -> dict[str, Any]:
    """An answer of an old lane, marked: which gap it went round. The figures are untouched."""
    env["text"] = f"{str(env.get('text') or '').rstrip()}\n\n{NOT_CONFIRMED_LINE}"
    env["assumptions"] = [
        *(env.get("assumptions") or []),
        f"not_confirmed:{refused['abstain_reason']}",
    ]
    if refused.get("not_confirmed") is not None:
        env["not_confirmed"] = refused["not_confirmed"]
    return env


def take_onto_ask(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
    session_id: str | None,
    chat: pp.Chat | None = None,
    ledger_append: Callable[[dict[str, Any]], Any] | None = None,
    handed_on: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """The envelope, or None when this lane does not own the question.

    ``handed_on`` gets the refusal that was not given, when ``rest_as_before`` passes it on.
    """
    if not enabled():
        return None
    from dms_executor.demo_grants import is_demo_space

    if is_demo_space(space_id):
        return None
    env = _answer(
        question,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
        space_id=space_id,
        session_id=session_id,
        chat=chat,
        ledger_append=ledger_append,
    )
    # Every reply of this lane says so, refusals too: nothing after it may offer another.
    env["plan_origin"] = PLAN_ORIGIN
    if handed_on is not None and rest_as_before() and env.get("abstain_reason") in _GAPS:
        handed_on.append(env)
        return None
    return env


def _answer(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
    session_id: str | None,
    chat: pp.Chat | None,
    ledger_append: Callable[[dict[str, Any]], Any] | None,
) -> dict[str, Any]:
    started = time.perf_counter()

    def refuse(reason: str, text: str, **more: Any) -> dict[str, Any]:
        return _refusal(question, reason, text, space_id=space_id, session_id=session_id, **more)

    if warehouse is None or not Path(warehouse).exists():
        return refuse("no_database", "I could not read this Space's data.")
    grants = {str(g).lower() for g in grantable}
    try:
        view = confirmed_view(Path(warehouse), space_id, grants)
    except Exception as exc:  # noqa: BLE001 - an ontology that cannot be read confirms nothing
        return refuse(
            STORE_UNREADABLE,
            "I could not read what is confirmed for this Space, so I did not answer.",
            detail=type(exc).__name__,
        )
    if not view.usable:
        text = (
            "Nothing is confirmed for this Space yet, so I did not answer. A steward can "
            "propose and confirm what the data means under Ontology, Review."
            if not view.confirmed_count
            else "What was confirmed for this Space no longer fits its data, so I did not "
            "answer. A steward can see why under Ontology, Review."
        )
        return refuse(NO_ONTOLOGY, text, set_aside=view.set_aside)
    mapped = pp.schema_map(
        Path(warehouse), grants, dialect=dialect, space_id=space_id, ontology_items=()
    )
    mapped = {
        **mapped,
        "masker": pp._clone_masker(mapped["masker"]),
        "plausible_links": _confirmed_links(view),
    }
    catalog = catalog_text(view, mapped)
    known = Known(
        (*view.relation_of, *(m.title for m in view.measures.values())),
        stored_values(question, view, mapped),
    )
    state = pp._Loop(
        question=question,
        mapped=mapped,
        grants=grants,
        messages=[
            pp._system_message(f"{_prompt()}\n\ntoday: {date.today().isoformat()}\n\n{catalog}"),
            {"role": "user", "content": f"<question>\n{pp._xml(question.strip())}\n</question>"},
        ],
        space_id=space_id,
        unmask_columns=pp._column_grant(None),
    )
    caller = pp._guarded_ov() if chat is None else chat
    cost = 0.0
    done: Compiled | None = None
    last = ""
    asked: Fix | None = None
    try:
        for _turn in range(MAX_TURNS):
            reply = caller(state.messages, tools=[_plan_tool()], timeout=pp.STATEMENT_TIMEOUT_S)
            cost += pp._cost(reply)
            pp._note_model(state, reply)
            calls = [c for c in pp._tool_calls(reply) if c["name"] == "plan_answer"]
            if not calls:
                last = "no_plan"
                break
            call = calls[0]
            state.tool_turns += 1
            state.messages.append(pp._assistant_message(reply, [call]))
            plan = parse_plan(call["args"])
            got = plan if isinstance(plan, Fix) else check_and_compile(question, plan, view, known)
            if isinstance(got, NotConfirmed):
                return pp._stamp(
                    refuse(
                        got.reason,
                        _need_text(got, view),
                        not_confirmed=_need(got, view, space_id),
                        detail=got.detail,
                    ),
                    state,
                )
            if isinstance(got, Unclear):
                return pp._stamp(_which_link(refuse, question, got), state)
            asked = got if isinstance(got, Fix) and got.said else asked
            if isinstance(got, Fix):
                last = got.message
                payload, stop = json.dumps({"error": got.message}), False
            else:
                payload, stop = _run(state, got, view)
                last = last if state.failed == "identical_sql" else state.failed
                done = got if state.rows else None
                if state.failed == "empty_result":
                    return pp._stamp(refuse("empty_result", _empty_text(got)), state)
            state.messages.append(pp._tool_result(call, payload, done is None))
            if done is not None or stop or state.failed == "identical_sql":
                break
        if done is None and asked is not None:
            return pp._stamp(_which_measure(refuse, question, asked), state)
        if done is None:
            reason = last if last.startswith(("unverified_join", "ungranted")) else BAD_PLAN
            return pp._stamp(
                refuse(
                    reason,
                    "I could not turn this question into a check over what is confirmed here, so "
                    "I did not give a figure. Ask it in other words, one thing at a time.",
                    detail=last,
                ),
                state,
            )
        cost += pp._compose(state, caller)
    except Exception as exc:  # noqa: BLE001 - no other path may answer in this Space
        return pp._stamp(
            refuse(
                MODEL_UNAVAILABLE if pp._is_model_miss(exc) else type(exc).__name__,
                "The AI service did not answer, so I did not either. Ask again in a minute."
                if pp._is_model_miss(exc)
                else "I could not finish this question, so I did not give a figure.",
            ),
            state,
        )
    env = pp._envelope(state, space_id=space_id, session_id=session_id)
    if env.get("abstained") is not True:
        env["text"] = f"{str(env.get('text') or '').rstrip()}\n\n{used_line(done.used)}"
        env["ontology_used"] = done.used
        env["assumptions"] = [*(env.get("assumptions") or []), *_trace(done.used)]
        if ledger_append is not None:
            try:
                ledger_append({"sql": state.sql, "run_id": str(env.get("answer_id") or "")})
            except Exception:  # noqa: BLE001 - the plain path's own rule: noted, not hidden
                env["assumptions"].append("ledger_append_failed")
    return dict(pp._finish(env, started=started, cost=cost, state=state)["envelope"])


# ---------------------------------------------------------------- run
def _run(state: pp._Loop, got: Compiled, view: ConfirmedView) -> tuple[str, bool]:
    """Join gate on the confirmed links only, then every check the plain path makes."""
    from dms_executor.space_ontology import unverified_join_reason

    columns = {rel.lower(): {c.lower() for c in cols} for rel, cols in view.columns.items()}
    why = unverified_join_reason(
        got.sql, view.onto, [], columns_of=columns, row_functions=DATE_BUCKETS
    )
    if why:
        state.failed = why
        return json.dumps({"error": why}), True
    # Joined through a link only, on a key the gate just read as unique. The grain is not.
    # Bare names, as the total guard counts them.
    bare = [rel.lower().rsplit(".", 1)[-1] for rel in view.title_of]
    grain = view.relation_of[got.used["objects"][0]["title"]].lower().rsplit(".", 1)[-1]
    state.mapped["once"] = frozenset(b for b in bare if b != grain and bare.count(b) == 1)
    sql = got.sql if got.limit is None else _with_ties(state, got)
    payload, _is_error, stop = pp._run_sql(state, sql)
    return payload, stop


def _with_ties(state: pp._Loop, got: Compiled) -> str:
    """Widen a cut that falls between two equal figures, so neither is left out."""
    assert got.limit is not None
    base = got.sql.rsplit("\nLIMIT ", 1)[0]
    vetted, why, _cited = pp._clear(state, f"{base}\nLIMIT {got.limit + TIE_LOOK}")
    if why:
        return got.sql  # the run meets the same refusal and reports it
    result, _err = pp._execute(state.mapped["path"], state.mapped["dialect"], vetted, store=False)
    rows = (result or {}).get("rows") or []
    keep = got.limit
    if len(rows) > keep:
        cut = [rows[keep - 1].get(c) for c in got.order_columns]
        while keep < len(rows) and [rows[keep].get(c) for c in got.order_columns] == cut:
            keep += 1
    return got.sql if keep == got.limit else f"{base}\nLIMIT {keep}"


def _confirmed_links(view: ConfirmedView) -> list[dict[str, Any]]:
    out = []
    for info in view.links.values():
        link = view.onto.links[info.name]
        for child, parent in zip(link.from_columns, link.to_columns, strict=True):
            out.append(
                {
                    "child": link.from_object,
                    "column": child,
                    "parent": link.to_object,
                    "ref_column": parent,
                    "basis": f"confirmed({info.ref})",
                }
            )
    return out


# ---------------------------------------------------------------- what the model reads
def _prompt() -> str:
    text = (PROMPTS / "system.md").read_text(encoding="utf-8").strip()
    version = (PROMPTS / "VERSION").read_text(encoding="utf-8").strip()
    return f"{text}\n\nprompt pack: prompts/onto_ask\nprompt_version: {version}"


def catalog_text(view: ConfirmedView, mapped: Mapping[str, Any]) -> str:
    """The confirmed block. A personal value goes out as its mask token."""
    from dms_executor.ai_floor_direct import Db

    masker = mapped["masker"]
    lines: list[str] = []
    db = Db(mapped["path"], mapped["dialect"])
    try:
        for title, relation in view.relation_of.items():
            about = view.descriptions.get(relation) or ""
            key = ", ".join(view.onto.objects[relation].key)
            lines.append(f"object {title} (key {key}){': ' + about if about else ''}")
            for column, sql_type in view.columns[relation].items():
                raws, label = pp._column_values(db, relation, column, sql_type)
                shown = [str(pp._mask_cell(masker, relation, column, raw)) for raw in raws]
                kind = family(sql_type)
                lines.append(f"  {column} {kind}, {label}: {', '.join(shown) or '-'}")
    finally:
        db.close()
    for ref, info in view.links.items():
        link = view.onto.links[info.name]
        says = f" ({info.title})" if info.title else ""
        lines.append(
            f"link {ref}: each {view.title_of[link.from_object]} has at most one "
            f"{view.title_of[link.to_object]}{says}"
        )
    for m in view.measures.values():
        extra = f" Unit: {m.unit}." if m.unit else ""
        if m.as_of:
            extra += f" Counted on one {m.as_of}; the latest when the question names none."
        lines.append(
            f"measure {m.name} ({m.title}), counted on {view.title_of[m.relation]}: "
            f"{m.description or m.expression}{extra}"
            + (f" Also called: {', '.join(m.synonyms)}." if m.synonyms else "")
        )
    return "<confirmed>\n" + pp._xml("\n".join(lines)) + "\n</confirmed>"


def stored_values(question: str, view: ConfirmedView, mapped: Mapping[str, Any]) -> tuple[str, ...]:
    """What the question names that the data holds: ``Rice``, ``Buyer A``, ``KL``.

    One read a table. A plan that waves such a word away answers another question. The
    values stay here: a refusal repeats only words the person wrote.
    """
    from dms_executor.ai_floor_direct import Db

    found: dict[str, None] = {}
    db = Db(mapped["path"], mapped["dialect"])
    try:
        for relation, columns in view.columns.items():
            texts = [c for c, t in columns.items() if family(t) == "text"]
            if not texts:
                continue
            reads = ", ".join(
                f'LIST(DISTINCT "{c}") FILTER (WHERE LENGTH("{c}") > 1 AND '
                f'CONTAINS(LOWER(?), LOWER("{c}")))'
                for c in texts
            )
            row = db.con.execute(f"SELECT {reads} FROM {relation}", [question] * len(texts))
            for values in row.fetchone() or ():
                found.update(dict.fromkeys(values or ()))
    finally:
        db.close()
    return tuple(found)


def _plan_tool() -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": "plan_answer",
            "description": (
                "Say how the question is answered from confirmed objects, links and measures. "
                "DMS writes and runs the SQL. Put anything that is not confirmed in needs."
            ),
            "parameters": _schema(),
        },
    }


def _schema() -> dict[str, Any]:
    """The plan's JSON schema with every ``$ref`` written out and every object closed."""
    raw = Plan.model_json_schema()
    defs = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[str(node["$ref"]).rsplit("/", 1)[-1]])
            return {k: walk(v) for k, v in node.items() if k != "title" or not isinstance(v, str)}
        return [walk(v) for v in node] if isinstance(node, list) else node

    out = walk(raw)
    assert isinstance(out, dict)
    return out


# ---------------------------------------------------------------- what the person reads
def used_line(used: Mapping[str, Any]) -> str:
    """``Used: Sales, counted on Order. Order to Customer by customer_id.``"""
    parts = []
    for m in used["measures"]:
        latest = f", on the latest {m['latest']}" if m["latest"] else ""
        parts.append(f"{m['title']}, counted on {m['counted_on']}{latest}")
    if not parts:
        parts.append(used["objects"][0]["title"])
    links = [f"{x['from']} to {x['to']} by {x['on']}" for x in used["links"]]
    return f"Used: {'; '.join(parts)}." + (f" Linked: {'; '.join(links)}." if links else "")


def _trace(used: Mapping[str, Any]) -> list[str]:
    return [
        *(f"confirmed_measure: {m['title']} = {m['formula']}" for m in used["measures"]),
        *(f"confirmed_link: {x['from']} to {x['to']} by {x['on']}" for x in used["links"]),
        *(f"confirmed_object: {o['title']}" for o in used["objects"]),
    ]


def _empty_text(got: Compiled) -> str:
    return (
        f"I looked and found nothing that matches. {used_line(got.used)} Check the names and "
        "dates, or ask with fewer conditions."
    )


def _need_text(got: NotConfirmed, view: ConfirmedView) -> str:
    said = " ".join(got.words.split())
    if got.reason == NO_MEASURE:
        have = ", ".join(sorted(m.title for m in view.measures.values()))
        end = f" Confirmed measures: {have}." if have else " No measure is confirmed yet."
        return (
            f'"{said}" is not a confirmed measure here, so I did not give a figure.{end} '
            "I can propose it for a steward to confirm."
        )
    if got.reason == NO_LINK:
        a, b = got.from_object or "that", got.to_object or said
        return (
            f"No confirmed link leads from {a} to {b}, so I did not split or filter by it. "
            "I can propose the link for a steward to confirm."
        )
    if got.reason == NO_OBJECT:
        have = ", ".join(sorted(view.relation_of))
        return (
            f'"{said}" is not a confirmed thing here, so I did not answer. Confirmed: {have}. '
            "I can propose it for a steward to confirm."
        )
    return got.detail or (
        f'I cannot work out "{said}" from the confirmed measures as they are, so I did not give '
        "a figure. A steward can confirm a measure for it."
    )


def _need(got: NotConfirmed, view: ConfirmedView, space_id: str | None) -> dict[str, Any]:
    """What to propose, and whether a proposal for it is already waiting."""
    from dms_executor.onto_plan import _squash

    out: dict[str, Any] = {
        "reason": got.reason,
        "kind": got.kind,
        "words": " ".join(got.words.split()),
        "from": got.from_object,
        "to": got.to_object,
        "can_propose": got.reason != CANNOT_PLAN,
        "waiting": False,
    }
    try:
        waiting = scoped_items(space_id, "proposed")
    except Exception:  # noqa: BLE001 - only a hint is lost
        return out
    ends = tuple(view.relation_of.get(t, "") for t in (got.from_object, got.to_object))
    for row in waiting:
        payload = row.get("payload") or {}
        if row.get("kind") != got.kind:
            continue
        if got.kind == "link":
            same = (payload.get("from_object"), payload.get("to_object")) == ends
        else:
            names = [payload.get("name"), payload.get("title"), payload.get("label")]
            names += payload.get("synonyms") or []
            same = _squash(got.words) in {_squash(str(n)) for n in names if n}
        if same:
            out["waiting"] = True
            break
    return out


def _which_link(
    refuse: Callable[..., dict[str, Any]], question: str, got: Unclear
) -> dict[str, Any]:
    names = [title or ref for ref, title in got.links]
    env = refuse(
        UNCLEAR,
        f"There is more than one {got.object} here: {', '.join(names)}. Which one do you mean?",
    )
    asks = [
        f"{question.strip()} ({got.object}: {name}, {ref})"
        for (ref, _t), name in zip(got.links, names, strict=True)
    ]
    return _card(env, question, list(zip(names, asks, strict=True)))


def _which_measure(
    refuse: Callable[..., dict[str, Any]], question: str, got: Fix
) -> dict[str, Any]:
    """His word for the figure is not the steward's, so he says whether they are the same."""
    env = refuse(
        MEASURE_UNCLEAR,
        f'"{got.said}" is not how a confirmed measure is described here. The closest I have is '
        f"{', '.join(got.measures)}. Is that what you mean?",
    )
    return _card(env, question, [(m, question.replace(got.said, m)) for m in got.measures])


def _card(env: dict[str, Any], question: str, picks: list[tuple[str, str]]) -> dict[str, Any]:
    """Buttons that ask the question again, said one way. No SQL is stored or run by a pick."""
    from dms_core.ids import mint_id

    from dms_executor.clarify import save_question_readings
    from dms_executor.envelope import attach_clarify_block

    readings = [
        {"id": f"r{i}", "text": label, "ask_question": ask, "sql_preview": ""}
        for i, (label, ask) in enumerate(picks, start=1)
    ]
    card = mint_id("clr")
    save_question_readings(
        card,
        question=question,
        readings=readings,
        space_id=env.get("space_id"),
        session_id=env.get("session_id"),
        tables=None,
    )
    return attach_clarify_block(env, question=question, readings=readings, clarify_id=card)


def _refusal(
    question: str,
    reason: str,
    text: str,
    *,
    space_id: str | None,
    session_id: str | None,
    detail: str = "",
    not_confirmed: dict[str, Any] | None = None,
    set_aside: Sequence[Mapping[str, str]] = (),
) -> dict[str, Any]:
    from dms_core.ids import mint_id

    from dms_executor.abstain import build_abstain

    env = build_abstain(
        reason=reason,
        abstain_reason=reason,
        question=question,
        stage="generative",
        answer_id=mint_id("ans"),
        text=text,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[reason, *([detail] if detail else [])],
        as_of=datetime.now(UTC).isoformat(),
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
    )
    if not_confirmed is not None:
        env["not_confirmed"] = not_confirmed
    if set_aside:
        env["set_aside"] = [dict(x) for x in set_aside]
    return env


__all__ = ["take_onto_ask", "used_line"]
