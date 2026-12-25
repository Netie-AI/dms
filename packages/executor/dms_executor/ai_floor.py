"""DMS_AI_FLOOR. Default off. The digit 1 only.

On, the ask does not run the fixed lanes (follow-up, verified query, pack,
compile, ranking, second reading, qualifier or join holds, contract ask).
The model is the analyst. This module is the harness:

  a role, then <schema>, <ontology>, <tools>, then <examples>, <question>
  the model thinks and calls the run_sql tool once
  the harness executes on the lake that serves the query, then checks
  grant, one read-only SELECT, PII and injection, and a row shape
  a database miss is a tool_result in the next question, then role escalate

Abstain only when the SQL is ungranted or not a read-only SELECT, or when
the model stops with no governed result. The abstain names the first failure.

Off, callers do not enter. Unset, 0, true, yes, and on are off.
This module names no provider and no model id.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from dms_executor.demo_warehouse import SERVING_DIALECT
from dms_executor.plain_reasons import plain_refusal

AI_FLOOR_ENV = "DMS_AI_FLOOR"
# Canonical tool. ``execute_sql`` is the same call under the sell-profile name.
TOOL_NAME = "run_sql"
_TOOL_NAMES = frozenset({TOOL_NAME, "execute_sql"})
# The shared schema pack is 480 tokens. Measures take that budget first, and
# the join columns the model needs are what gets dropped, so it returns no SQL.
# 4000 fits the demo spine, joins included. A space with hundreds of columns
# still ranks inside this cap.
# ponytail: one budget for every question. Upgrade: a per-table cap when a
# space no longer fits.
_SCHEMA_TOKENS = 4000
# ponytail: one call on a hit, two more only after a miss. Upgrade: a
# longer cap when a measured pack shows the third call still helps.
_MAX_CALLS = 3
_DEADLINE_MARGIN_S = 0.25
_CHECKS = (
    "grant",
    "read_only",
    "explain",
    "total_guard",
    "join_rule",
    "currency",
    "stated_values",
    "shape",
)
_ROLE = (
    "You are the analyst for this Space. "
    "The harness executes SQL and checks the grant. "
    "You do not state a figure. "
    "Think, then call the run_sql tool with one read-only SELECT. "
    "Return exactly the columns the question asks for, in that order, "
    "with no helper id or name unless asked. An aggregate returns the aggregate only. "
    "When a tool_result arrives, call run_sql again if the SQL should change. "
    "Stop when the result answers the question."
)
_TOOL_SCHEMA = json.dumps(
    {
        "name": "run_sql",
        "description": (
            "Run one read-only SELECT on this Space lake. "
            "Return exactly the columns the question asks for, in that order. "
            "Do not add a helper column, an extra id, or a name unless asked. "
            "An aggregate question returns the aggregate only. "
            "The harness returns rows or the database error."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"sql": {"type": "string"}},
            "required": ["sql"],
        },
    }
)
_SELECT_HEAD = re.compile(r"(?is)^\s*(with|select)\b")
_TOOL_CALL = re.compile(
    r'"name"\s*:\s*"(run_sql|execute_sql)".{0,800}?"sql"\s*:\s*"((?:\\.|[^"\\])*)"',
    re.DOTALL,
)
_READ_ONLY_HEADS = frozenset(
    {
        "hostile_sql",
        "statement_not_allowed",
        "multi_statement",
        "sql_not_analyzable",
    }
)
_CURRENCY_HEAD = "currency_mismatch"
#: F-TBD-142: the writer answered ASK or CANNOT. That is its answer, not a miss.
_DECLINE_HEADS = frozenset({"model_asks", "model_cannot"})
#: A year may stand in the model's words ("2025 or 2026?"); any other digit may not.
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
_GRANT_HEADS = frozenset(
    {
        "ungranted",
        "sql_relation_not_granted",
        "path_not_allowed",
    }
)
#: N3 (F-TBD-104): reasons that name only a table outside the grant. One goes
#: back to the writer, naming the granted tables. A file path, PII or a
#: destructive statement still stops at once.
_RETRY_GRANT_HEADS = frozenset({"ungranted", "sql_relation_not_granted"})


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_AI_FLOOR`` is the digit 1."""
    source = os.environ if env is None else env
    return str(source.get(AI_FLOOR_ENV) or "").strip() == "1"


def _big_on() -> bool:
    """DMS_BIG_SCHEMA, digit 1 only. Off, this harness does not retrieve a slice."""
    from dms_executor.big_schema import enabled as big_enabled

    return big_enabled()


def _head(reason: str) -> str:
    return str(reason or "").strip().lower().split(":", 1)[0].strip()


def _direct(reason: str) -> bool:
    """Ungranted table or destructive SQL. A checker prefix still counts."""
    from dms_executor.ask_ladder import is_direct_abstain
    from dms_executor.grant_struct import structural_grant_stop

    if structural_grant_stop(reason) or is_direct_abstain(reason):
        return True
    return _head(reason) in _GRANT_HEADS | _READ_ONLY_HEADS


def _ungranted_only(reason: str) -> bool:
    """The statement read a table outside the grant, and nothing worse."""
    from dms_executor.grant_struct import structural_grant_stop

    if structural_grant_stop(reason):
        return False
    tokens = {part.strip() for part in str(reason or "").casefold().split(":") if part.strip()}
    if tokens & (_READ_ONLY_HEADS | {"path_not_allowed"}):
        return False
    return bool(tokens & _RETRY_GRANT_HEADS)


def _bare(name: str) -> str:
    return str(name or "").strip().strip('"').rsplit(".", 1)[-1].casefold()


def _ungranted_parts(sql: str, grantable: set[str], dialect: str) -> list[tuple[str, ...]]:
    """Identifier parts of each table ``sql`` reads that the grant does not name."""
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(sql, read=dialect or SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - nothing to name; the refusal stands as it is
        return []
    if tree is None:
        return []
    granted = {_bare(g) for g in grantable}
    ctes = {_bare(c.alias_or_name) for c in tree.find_all(exp.CTE)}
    out: list[tuple[str, ...]] = []
    for table in tree.find_all(exp.Table):
        name = _bare(table.name)
        if not name or name in granted or name in ctes:
            continue
        parts = tuple(str(p) for p in (table.catalog, table.db, table.name) if p)
        if parts not in out:
            out.append(parts)
    return out


def _outside_grant(sql: str, grantable: set[str], dialect: str) -> list[str]:
    """Bare names of the tables ``sql`` reads that the grant does not name."""
    out: list[str] = []
    for parts in _ungranted_parts(sql, grantable, dialect):
        name = _bare(parts[-1])
        if name not in out:
            out.append(name)
    return out


def _scrubbed(sql: str, grantable: set[str], dialect: str) -> str:
    """``sql`` with every ungranted relation name dropped (name_echo's rule).

    The caller never reads a name this Space does not grant; the ticket
    keeps it. The rest of the statement stays for the harness to read.
    """
    from dms_executor.name_echo import scrub_text

    parts = _ungranted_parts(sql, grantable, dialect)
    return scrub_text(sql, parts) if parts else sql


def _stem(name: str) -> str:
    """``suppliers`` -> ``supplier``; ``categories`` -> ``category``."""
    if name.endswith("ies") and len(name) > 4:
        return name[:-3] + "y"
    if name.endswith("s") and not name.endswith("ss") and len(name) > 3:
        return name[:-1]
    return name


def _output_names(sql: str, rows: list[dict[str, Any]], dialect: str) -> list[str]:
    """Column names the statement returns: its projection, then the rows' keys."""
    import sqlglot
    from sqlglot import exp

    names: list[str] = []
    try:
        tree = sqlglot.parse_one(sql, read=dialect or SERVING_DIALECT)
    except Exception:  # noqa: BLE001 - the rows' keys still name the columns
        tree = None
    select = tree if isinstance(tree, exp.Select) else (tree.find(exp.Select) if tree else None)
    if isinstance(select, exp.Select):
        names.extend(str(n) for n in select.named_selects if n and n != "*")
    for row in rows[:1]:
        names.extend(str(k) for k in row)
    return names


def _substitution(names: list[str], refused: list[str]) -> bool:
    """True when a retried answer is shaped like a refused table's entity.

    The asker wanted a table outside the grant. An answer from a granted table
    whose columns are named for that table's entity (``supplier`` from
    ``suppliers``) is a substitution, never a figure. Fail closed.
    """
    stems = {_stem(r) for r in refused if len(_stem(r)) >= 3}
    return any(stem in name.casefold() for name in names for stem in stems)


_RETRY_TABLES_SHOWN = 40


def _grant_retry_text(granted: list[str]) -> str:
    shown = granted[:_RETRY_TABLES_SHOWN]
    listed = ", ".join(shown) if shown else "none"
    if len(granted) > len(shown):
        listed += f" and {len(granted) - len(shown)} more in the schema above"
    return (
        "ungranted: that statement reads a table this Space does not grant. "
        f"The granted tables are: {listed}. Write one statement over these tables "
        "only. If the question needs data that is not in them, do not write SQL: "
        "say you cannot answer it from this Space."
    )


def _declined(error: str) -> tuple[str, str] | None:
    """``(code, words)`` when the writer said ASK or CANNOT (F-TBD-142).

    The words are the model's, masked. They are dropped when they carry any
    digit but a year: no query ran, so the model has no figure to state.
    """
    head = _head(error)
    if head not in _DECLINE_HEADS:
        return None
    from dms_executor.sql_loop import mask_feedback_text

    words = mask_feedback_text(str(error).split(":", 1)[1].strip())
    if re.search(r"\d", _YEAR.sub("", words)):
        words = ""
    return head, words


def _decline_sentence(code: str, words: str) -> str:
    if code == "model_asks":
        if words:
            return f"I need one more detail before I can answer: {words}"
        return "I need one more detail before I can answer. No figure was returned."
    if words:
        return (
            f"I can't answer this from the data this Space grants: {words} "
            "No figure was returned."
        )
    return "I can't answer this from the data this Space grants. No figure was returned."


@plain_refusal
def _sentence(reason: str) -> str:
    from dms_core.ov_chat import CODE_BUSY, busy_text, retry_from_reason

    from dms_executor.gen_path_refuse import UNGRANTED_TEXT, validate_sentence

    head = _head(reason)
    if head == CODE_BUSY:
        return busy_text(retry_from_reason(reason))
    # VALIDATE-SENTENCE-01: a ``validate:`` code gets the same sentence as the
    # generative lane. A grant miss names who grants the data, never the table.
    named = validate_sentence(reason)
    if named is not None:
        return named
    if head in _GRANT_HEADS:
        return UNGRANTED_TEXT
    if head in _READ_ONLY_HEADS:
        return (
            "I can't answer this: that statement is not a read-only query. No figure was returned."
        )
    if head == _CURRENCY_HEAD:
        return (
            "I can't answer this in the currency you asked for: the figures are "
            "not certified in it and no conversion is certified. No figure was returned."
        )
    return "I don't have a checked answer for that yet, so I am not stating a figure."


def _ontology(warehouse: Path | None, space_id: str | None) -> Any:
    """In-process ontology for the prompt. A store miss is None, not an abstain."""
    from dms_executor.demo_grants import is_demo_space
    from dms_executor.lake_registry import SERVING_ERRORS

    try:
        if warehouse is not None and is_demo_space(space_id):
            from dms_executor.ontology import demo_ontology

            return demo_ontology(warehouse)
        from dms_executor.space_ontology import load_space_ontology

        return load_space_ontology(space_id)
    except SERVING_ERRORS:
        raise
    except Exception:
        return None


#: F-TBD-104 check 4 (A): the visible line on a join no declared link checks.
UNLINKED_JOIN_LINE = (
    "The join in this answer is not verified for this Space: no links are declared "
    "between its tables, so a total over the joined rows may count a row more than once."
)
UNLINKED_BADGE = "L2_ANOMALOUS"


class _JoinCheck:
    """Rule 16 for one floor ask.

    ``unlinked`` maps each join served on a Space with no declared links (its
    measured keys passed JOIN-PROBE-01) to the probe's milliseconds.
    """

    def __init__(self, reason: Callable[[str], str | None], unlinked: dict[str, int]) -> None:
        self._reason = reason
        self.unlinked = unlinked

    def __call__(self, statement: str) -> str | None:
        return self._reason(statement)


def _cap_unlinked(env: dict[str, Any], sql: str | None, unlinked: dict[str, int]) -> dict[str, Any]:
    """A served join on a Space with no declared links: amber badge, receipt, one line.

    F-TBD-104 check 4, Main's option A: the floor keeps serving it (q04 and the
    wide Spaces need joins), never under a confident badge. Only a join whose
    measured keys passed JOIN-PROBE-01 gets here; the receipt says so
    (``join_probe=passed`` and its milliseconds).
    """
    if not sql or sql not in unlinked or env.get("abstained") is True:
        return env
    from dms_executor.envelope import assert_envelope_valid

    env["badge"] = UNLINKED_BADGE
    text = str(env.get("text") or "").rstrip()
    env["text"] = f"{text}\n\n{UNLINKED_JOIN_LINE}" if text else UNLINKED_JOIN_LINE
    floor = env.get("ai_floor")
    if isinstance(floor, dict):
        floor["join_rule"] = "unlinked"
        floor["join_probe"] = "passed"
        floor["join_probe_ms"] = unlinked[sql]
    assumptions = [str(item) for item in (env.get("assumptions") or [])]
    assumptions.append("ai_floor: join_rule=unlinked")
    assumptions.append("ai_floor: join_probe=passed")
    env["assumptions"] = assumptions
    assert_envelope_valid(env)
    return env


_CAP_WRAP = re.compile(r"\ASELECT \* FROM \((?P<inner>.*)\) AS _dms_bounded LIMIT \d+\Z", re.S)


def _uncapped(statement: str) -> str:
    """The model's statement inside the floor's own row cap (``big_schema.prepare_sql``).

    The cap is ``SELECT * FROM (<sql>) AS _dms_bounded LIMIT n``: it changes no join,
    so rule 16 reads the statement it wraps. Read as written, the wrapper is a
    derived table over a join and every capped join would refuse.
    """
    m = _CAP_WRAP.match(statement.strip())
    return m.group("inner") if m else statement


def _join_rule(
    *,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
) -> _JoinCheck:
    """Rule 16 for one floor ask, the generative path's join rule (F-TBD-104 check 4).

    A Space with a stored ontology is verified against the lake once per ask;
    each statement then runs ``unverified_join_reason`` with that evidence. A
    demo Space and no Space id go through ``no_ontology_join_reason`` (demo
    links, ungated). A check that cannot finish refuses
    ``unverified_join:check_unavailable``.

    A customer Space with no stored ontology has no link to check a join
    against. On the generative path that refuses (``unverified_join:no_ontology``).
    On the floor (Main, option A) the join is measured first (JOIN-PROBE-01,
    F-TBD-114): ``join_probe_reason`` builds a per-statement ontology from the
    lake's keys and runs the same rule. A refusal (fan trap, chasm trap, no
    unique side, orphan keys, an unanalysable shape) goes back to the writer
    like any other. A pass is served, recorded in ``unlinked`` and capped by
    ``_cap_unlinked``: amber badge, ``join_rule=unlinked``, one visible line.
    """
    from dms_executor.demo_grants import is_demo_space
    from dms_executor.demo_warehouse import connect_serving
    from dms_executor.generative_ask import join_check_unavailable, no_ontology_join_reason
    from dms_executor.join_probe import join_probe_reason, last_probe_ms
    from dms_executor.ontology import Ontology
    from dms_executor.space_ontology import (
        load_space_ontology,
        relation_columns,
        unverified_join_reason,
    )
    from dms_executor.verify_memo import memo_verify

    loaded: dict[str, Any] = {}
    unlinked: dict[str, int] = {}

    def _space() -> Any:
        if not space_id or is_demo_space(space_id):
            return None
        onto = load_space_ontology(space_id)
        if onto is None:
            return None
        if warehouse is None or not Path(warehouse).is_file():
            raise FileNotFoundError("warehouse")
        # ONTO-VERIFY-MEMO-01: flag off opens the lake and verifies as before.
        violations = memo_verify(onto, warehouse, lambda: connect_serving(Path(warehouse)))
        return onto, violations, relation_columns(onto, warehouse, sorted(grantable))

    def _reason(capped: str) -> str | None:
        statement = _uncapped(capped)
        if "space" not in loaded:
            try:
                loaded["space"] = _space()
            except Exception as exc:  # noqa: BLE001 - CONNECT-ASK-05: fail closed
                loaded["space"] = exc
        space = loaded["space"]
        if isinstance(space, Exception):
            return join_check_unavailable(space)
        if space is None and space_id and not is_demo_space(space_id):
            # No stored ontology: zero declared links. A join is measured
            # (JOIN-PROBE-01); one that passes is served capped.
            try:
                empty = Ontology()
                cols = relation_columns(empty, warehouse, sorted(grantable))
                if not unverified_join_reason(statement, empty, [], columns_of=cols):
                    return None  # nothing joined
                why = join_probe_reason(statement, warehouse, columns_of=cols, dialect=dialect)
            except Exception as exc:  # noqa: BLE001 - CONNECT-ASK-05
                return join_check_unavailable(exc)
            if why:
                return why
            unlinked[capped] = last_probe_ms() or 0
            return None
        if space is None:
            return no_ontology_join_reason(
                statement,
                space_id=space_id,
                warehouse=warehouse,
                grantable=grantable,
                dialect=dialect,
            )
        onto, violations, cols = space
        try:
            return unverified_join_reason(statement, onto, violations, columns_of=cols)
        except Exception as exc:  # noqa: BLE001 - CONNECT-ASK-05
            return join_check_unavailable(exc)

    return _JoinCheck(_reason, unlinked)


def _granted_tables(described: Any, grantable: set[str]) -> list[str]:
    """Bare names the catalog read that this Space grants. Cap 6."""
    datasets = described.get("datasets") if isinstance(described, dict) else None
    if not isinstance(datasets, list):
        return []
    granted = {item.lower() for item in grantable}
    names: list[str] = []
    for item in datasets:
        if not isinstance(item, dict):
            continue
        bare = str(item.get("name") or "").rsplit(".", 1)[-1]
        if not bare or bare.lower() not in granted or bare in names:
            continue
        names.append(bare)
        if len(names) >= 6:
            break
    return names


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _public_reason(reason: str) -> str:
    """Stable abstain code. The first one is what the envelope keeps."""
    text = str(reason or "").strip()
    low = text.lower()
    if "binderexception" in low:
        return "explain_binder_error"
    if low.startswith("insights_timeout") or low == "generate_timeout":
        return "generate_timeout"
    if "serving_deadline_reserve" in low:
        return "serving_deadline_reserve"
    return text or "no_sql"


def _generate_slice(index: int) -> float | None:
    """Seconds this generate may use. None when no ask deadline is bound.

    The first call starts at once. The cap is the 8s Insights default, and
    never the 60s ceiling, and never more than the time still left.
    ``index`` is the attempt, kept so a later miss sees a fresh remainder.
    """
    from cortex_client.compute import INSIGHTS_ASK_TIMEOUT_SECONDS

    from dms_executor.lake_registry import serving_time_left_s

    _ = index
    left = serving_time_left_s()
    if left is None:
        return None
    usable = left - _DEADLINE_MARGIN_S
    if usable <= 0:
        return 0.0
    return min(float(INSIGHTS_ASK_TIMEOUT_SECONDS), usable)


def _ontology_text(onto: Any) -> str:
    """Physical measures and joins. Object names that are not tables stay out."""
    from dms_executor.schema_context import ontology_payload

    payload = ontology_payload(onto)
    lines: list[str] = []
    for measure in payload.get("measures") or []:
        if not isinstance(measure, dict):
            continue
        name = str(measure.get("name") or "").strip()
        grain = str(measure.get("grain") or "").strip()
        expr = " ".join(str(measure.get("expression") or "").split())
        if name and expr:
            lines.append(f"measure {name} grain {grain} expression {expr}")
    for link in payload.get("relationships") or []:
        if not isinstance(link, dict):
            continue
        left = str(link.get("from") or "").strip()
        right = str(link.get("to") or "").strip()
        src = str(link.get("from_column") or "").strip()
        dst = str(link.get("to_column") or "").strip()
        if left and right and src and dst:
            lines.append(f"{left}.{src} = {right}.{dst}")
    return "\n".join(lines)


def _sql_in_tool_text(blob: str) -> str | None:
    match = _TOOL_CALL.search(blob)
    if not match or match.group(1) not in _TOOL_NAMES:
        return None
    try:
        sql = str(json.loads(f'"{match.group(2)}"')).strip()
    except json.JSONDecodeError:
        sql = match.group(2).strip()
    return sql or None


def _tool_sql(payload: dict[str, Any] | None) -> str | None:
    """SQL from a run_sql tool call, or a SELECT the engine already lifted."""
    if not isinstance(payload, dict):
        return None
    direct = str(payload.get("query_sql") or "").strip()
    parsed = _sql_in_tool_text(direct) if direct else None
    if parsed:
        return parsed
    # A non-SELECT in query_sql is still the tool call. The safety layer
    # refuses it. Dropping it here would hide the statement as no_sql.
    if direct:
        return direct
    blobs: list[str] = []
    for key in ("text", "answer", "completion", "output"):
        val = payload.get(key)
        if isinstance(val, str):
            blobs.append(val)
    gen = payload.get("generative")
    if isinstance(gen, dict):
        for key in ("sql", "text", "raw"):
            val = gen.get(key)
            if isinstance(val, str):
                blobs.append(val)
    for blob in blobs:
        found = _sql_in_tool_text(blob)
        if found:
            return found
        stripped = blob.strip()
        if _SELECT_HEAD.match(stripped):
            return stripped
    return None


def _fail_name(body: dict[str, Any] | None) -> str:
    if isinstance(body, dict):
        raw = str(body.get("insights_fail") or "").strip()
        if raw:
            return raw
    return "no_sql"


def _tool_error(sql: str, error: str) -> str:
    from dms_executor.sql_loop import mask_feedback_text

    detail = mask_feedback_text(error) or error
    return (
        "<tool_result>\n"
        "<tool_name>run_sql</tool_name>\n"
        f"<sql>{_xml(sql)}</sql>\n"
        f"<error>{_xml(detail)}</error>\n"
        "</tool_result>"
    )


def _context(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str,
    space_id: str | None,
    asker: str | None = None,
) -> tuple[str, str, str, list[str]]:
    """Schema, ontology, and verified examples. A lookup miss is an empty block.

    ``DMS_VALUE_LINK`` adds a ``<values>`` block to the schema and
    ``DMS_LEARNED_MEMORY`` adds the asker's confirmed SQL to the examples.
    Both off, the three blocks are main's.
    """
    from dms_core.ask_stream import note_fetch, note_stage

    schema = ""
    tables: list[str] = []
    note_stage("understand", "started")
    onto = _ontology(warehouse, space_id)
    note_stage("understand", "done")
    ontology = _ontology_text(onto)
    note_stage("find", "started")
    big = _big_on()
    if big:
        from dms_executor.big_schema import reset as big_reset

        # A pooled thread keeps its context. The last ask's repair block and
        # meta came from another catalog and must not reach this prompt.
        big_reset()
    try:
        from cortex_client.insights import schema_context_is_empty

        from dms_executor.schema_context import build_schema_context, read_catalog

        _fingerprint, described = read_catalog(warehouse, grantable, dialect)
        tables = _granted_tables(described, grantable)
        prompt = ""
        if big:
            from dms_executor.big_schema import slice_for_ask

            sliced = slice_for_ask(
                question,
                described,
                ontology=onto,
                warehouse=warehouse,
                grantable=set(grantable),
            )
            if sliced is not None and sliced.prompt.strip():
                prompt = sliced.prompt
                if sliced.picked:
                    tables = list(sliced.picked)
        if not prompt:
            built = build_schema_context(
                question,
                described,
                ontology=onto,
                grantable=grantable,
                space_id=space_id,
                max_tokens=_SCHEMA_TOKENS,
            )
            prompt = built.prompt
        if isinstance(prompt, str) and prompt.strip() and not schema_context_is_empty(prompt):
            schema = prompt.strip()
        note_stage("find", "done")
        for name in tables:
            note_fetch(name)
    except Exception as exc:
        from dms_executor.lake_registry import SERVING_ERRORS

        note_stage("find", "failed")
        if isinstance(exc, SERVING_ERRORS):
            raise
    examples = ""
    try:
        from dms_executor.verified_queries import examples_text, retrieve_verified_examples

        rows = retrieve_verified_examples(
            question,
            space_id=space_id,
            warehouse=warehouse,
            grantable=grantable,
            dialect=dialect,
            force=True,
            seed=False,
        )
        examples = examples_text(rows).strip()
    except Exception as exc:
        from dms_executor.lake_registry import SERVING_ERRORS

        if isinstance(exc, SERVING_ERRORS):
            raise
    values, learned = _levers(
        question,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
        space_id=space_id,
        asker=asker,
    )
    if values:
        schema = f"{schema}\n\n{values}" if schema else values
    if learned:
        examples = f"{examples}\n\n{learned}" if examples else learned
    return schema, ontology, examples, tables


def _levers(
    question: str,
    *,
    warehouse: Path | None,
    grantable: set[str],
    dialect: str,
    space_id: str | None,
    asker: str | None,
) -> tuple[str, str]:
    """``(values, learned)`` blocks. A flag that is off, or a lookup miss, is ""."""
    from dms_executor.lake_registry import SERVING_ERRORS

    values = ""
    learned = ""
    try:
        from dms_executor.value_link import values_context

        values = values_context(
            question,
            warehouse=warehouse,
            grantable=set(grantable),
            dialect=dialect,
        )
    except SERVING_ERRORS:
        raise
    except Exception:
        values = ""
    try:
        from dms_executor.learned_memory import examples_context

        learned = examples_context(question, space_id=space_id, asker=asker)
    except SERVING_ERRORS:
        raise
    except Exception:
        learned = ""
    return values, learned


def _vote_context(schema: str, ontology: str, examples: str) -> str:
    """The floor's own blocks, for the self-consistency prompts."""
    return "\n".join(
        [
            "<schema>",
            _xml(schema),
            "</schema>",
            "",
            "<ontology>",
            _xml(ontology),
            "</ontology>",
            "",
            "<examples>",
            _xml(examples),
            "</examples>",
        ]
    )


def _remember(
    env: dict[str, Any],
    *,
    question: str,
    sql: str,
    asker: str,
    space_id: str | None,
    dialect: str,
) -> dict[str, Any]:
    """Learned memory may bind a later Yes to this answer. Off, nothing is written."""
    from dms_executor.learned_memory import note_served

    note_served(
        env,
        question=question,
        sql=sql,
        asker=asker,
        space_id=space_id,
        dialect=dialect,
    )
    return env


def _catalog(
    question: str,
    schema: str,
    ontology: str,
    examples: str,
    *,
    tool_result: str,
    escalate: bool,
    timeout: float | None,
) -> dict[str, Any]:
    # Stable prefix, then volatile fields. OpenVault keeps caller
    # cache_control on the first content part. InsightsAskIn has no parts or
    # system field, so sql_vote_prompt stays the concatenated question Cortex
    # already accepts, and sql_vote_messages is stripped before that POST.
    static = "\n".join(
        [
            _ROLE,
            "",
            "<schema>",
            _xml(schema),
            "</schema>",
            "",
            "<ontology>",
            _xml(ontology),
            "</ontology>",
            "",
            "<tools>",
            _TOOL_SCHEMA,
            "</tools>",
        ]
    )
    asked_user = "\n".join(
        [
            "<examples>",
            _xml(examples),
            "</examples>",
            "",
            "<question>",
            _xml(question.strip()),
            "</question>",
        ]
    )
    if tool_result:
        asked_user = f"{asked_user}\n\n{tool_result}"
        if _big_on():
            from dms_executor.big_schema import repair_schema

            extra = repair_schema().strip()
            if extra:
                asked_user = f"{asked_user}\n\n<repair_schema>\n{_xml(extra)}\n</repair_schema>"
    asked = static + "\n\n" + asked_user
    catalog: dict[str, Any] = {
        "sql_vote_prompt": asked,
        "sql_vote_kind": "escalate" if escalate else "direct",
        "sql_vote_system": static,
        "sql_vote_messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": static,
                        "cache_control": {"type": "ephemeral"},
                    },
                    {"type": "text", "text": asked_user},
                ],
            }
        ],
    }
    miss = _miss_of(tool_result)
    if miss is not None:
        # FLOOR-MISS-01 (F-TBD-140): the direct writer reads this; Cortex never sees it.
        catalog["floor_miss"] = miss
    if escalate:
        catalog["route_hint"] = "escalate"
    if timeout is not None:
        catalog["floor_timeout_s"] = timeout
    return catalog


def _demotion_reason(env: dict[str, Any]) -> str:
    """``coverage_invalid: <the envelope's own sentence>``; the bare code when it has none."""
    text = " ".join(str(env.get("text") or "").split())[:400]
    return f"coverage_invalid: {text}" if text else "coverage_invalid"


def _miss_of(tool_result: str) -> dict[str, str] | None:
    """``{"sql", "error"}`` from a ``_tool_error`` block, or None.

    The floor wrote that block itself (escaped by ``_xml``), so it parses as XML.
    The error is already masked (``mask_feedback_text``).
    """
    if not tool_result:
        return None
    from xml.etree import ElementTree

    try:
        root = ElementTree.fromstring(tool_result)
    except ElementTree.ParseError:
        return None
    error = (root.findtext("error") or "").strip()
    if not error:
        return None
    return {"sql": (root.findtext("sql") or "").strip(), "error": error}


def _shape(rows: list[dict[str, Any]]) -> str | None:
    """None when the result has columns. Empty is not a figure."""
    if not rows:
        return "empty_result"
    for row in rows:
        if not isinstance(row, dict) or not row:
            return "shape"
    return None


def _stamp(
    env: dict[str, Any],
    *,
    started: float,
    calls: int,
    executes: int,
    stage: str,
    checks: tuple[str, ...],
    stages_ms: dict[str, int] | None = None,
) -> dict[str, Any]:
    ms = int((time.perf_counter() - started) * 1000)
    env["ai_floor"] = {
        "ms": ms,
        "calls": calls,
        "executes": executes,
        "stage": stage,
        "checks": list(checks),
        "stages_ms": dict(stages_ms or {}),
    }
    assumptions = [str(item) for item in (env.get("assumptions") or [])]
    assumptions.append(f"ai_floor: ms={ms} calls={calls} executes={executes} stage={stage}")
    if checks:
        assumptions.append("ai_floor: checks=" + ",".join(checks))
    env["assumptions"] = assumptions
    if _big_on():
        from dms_executor.big_schema import last_meta

        meta = last_meta()
        if meta:
            env["big_schema"] = meta
    return env


def _abstain(
    question: str,
    reason: str,
    *,
    space_id: str | None,
    session_id: str | None,
    started: float,
    calls: int,
    executes: int,
    stage: str,
    stages_ms: dict[str, int] | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    env = build_abstain(
        reason=reason,
        question=question,
        stage="generative",
        answer_id="ans_ai_floor",
        text=text or _sentence(reason),
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[f"GEN-01: {reason}"],
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="generated",
    )
    assert_envelope_valid(env)
    return _stamp(
        env,
        started=started,
        calls=calls,
        executes=executes,
        stage=stage,
        checks=(),
        stages_ms=stages_ms,
    )


def _publish(
    sql: str,
    result: Any,
    payload: dict[str, Any] | None,
    *,
    question: str,
    space_id: str | None,
    session_id: str | None,
    ledger_append: Callable[[dict[str, Any]], Any],
) -> dict[str, Any] | str:
    """Ledger, then the L2 envelope. A ledger miss is a reason, not a figure."""
    from cortex_client.compute import PLAN_ORIGIN_GENERATE_SQL

    from dms_executor.generative_ask import (
        _l2_envelope,
        with_plan_origin,
        with_plan_source,
    )
    from dms_executor.ontology import coverage_from_sql_path
    from dms_executor.route_stamp import ROUTE_MODEL, stamp_route

    run_id = str(getattr(result, "run_id", "") or "")
    try:
        led = ledger_append({"sql": sql, "run_id": run_id})
    except Exception:
        return "ledger_append_failed"
    entry_id = getattr(led, "entry_id", None) if led is not None else None
    led_hash = getattr(led, "hash", None)
    if not (isinstance(entry_id, str) and entry_id.strip()):
        return "ledger_entry_missing"
    if not (isinstance(led_hash, str) and led_hash.strip()) or led_hash == entry_id:
        return "ledger_hash_missing"
    try:
        env = _l2_envelope(
            sql=sql,
            result=result,
            question=question,
            space_id=space_id,
            session_id=session_id,
            audit_id=entry_id.strip(),
            notes=("ai_floor",),
            plan_source="other",
            coverage=coverage_from_sql_path(sql=sql),
            plan_origin=PLAN_ORIGIN_GENERATE_SQL,
            served_route=ROUTE_MODEL if _named_model(payload) else "",
        )
    except Exception:
        return "envelope_failed"
    if env.get("abstained") is True:
        # FLOOR-MISS-01 (F-TBD-140): a demotion with no named reason still says
        # why, so the retry is not blind (U014 resubmitted identical SQL 3 times).
        return str(env.get("abstain_reason") or _demotion_reason(env))
    with_plan_source(env, "other")
    with_plan_origin(env, PLAN_ORIGIN_GENERATE_SQL)
    if _named_model(payload):
        stamp_route(env, ROUTE_MODEL)
        for key in ("served_model", "served_provider", "served_local"):
            if isinstance(payload, dict) and key in payload:
                env[key] = payload[key]
    output = getattr(result, "output", None)
    if isinstance(output, dict) and output.get("result_id"):
        env["result"] = {
            "id": output.get("result_id"),
            "row_count": output.get("row_count"),
            "sha256": output.get("result_sha256"),
            "preview_rows": output.get("preview_rows"),
        }
    return env


def _named_model(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False
    raw = payload.get("served_model")
    return isinstance(raw, str) and bool(raw.strip())


def run_floor(
    question: str,
    *,
    compute: Callable[[dict[str, Any]], dict[str, Any] | None],
    submit: Callable[[str], Any],
    ledger_append: Callable[[dict[str, Any]], Any],
    warehouse: Path | None,
    grantable: set[str],
    dialect: str | None,
    space_id: str | None,
    session_id: str | None,
    asker: str | None = None,
) -> dict[str, Any]:
    """The model calls run_sql. The harness executes, caps, governs, and judges.

    Self-consistency, value link, and learned memory run only when their own
    flag is the digit 1. Off, this is main's harness.
    """
    from cortex_client.qualifiers import unhonored_qualifier_reason
    from dms_core.ask_stream import note_stage
    from dms_core.ov_chat import OvBusy, busy_reason

    from dms_executor.generative_ask import validate_compiled_sql
    from dms_executor.lake_registry import SERVING_ERRORS
    from dms_executor.manifest import OpenVaultTokenError
    from dms_executor.sql_currency import currency_mismatch_reason
    from dms_executor.stated_values import missing_filter_value_reason
    from dms_executor.total_guard import repeated_input_reason
    from dms_executor.verified_queries import rows_from_submit_result

    started = time.perf_counter()
    spoken = dialect or SERVING_DIALECT

    _join_why = _join_rule(
        space_id=space_id, warehouse=warehouse, grantable=set(grantable), dialect=spoken
    )

    def _vet_sql(statement: str) -> str | None:
        """The generative path's SQL checks, TOTAL-GUARD-01, rule 16, currency, values,
        qualifiers.

        F-TBD-104. A statement that can read one input value twice into an
        aggregate is a miss the model may repair, never a figure (dms#531). So
        is a join along no verified link, or a fan trap (rule 16). So is a
        figure in a currency the question did not ask for: no FX is certified
        (dms#261). So is a filter whose value no row holds (FLOOR-VALUE-01,
        F-TBD-141): "fedex shipments" counted ``carrier = 'FedEx'`` on a lake with
        no FedEx and served 0 under a green badge; the miss names the stored values,
        as it does on the generative path (IMPOSSIBLE-FILTER-ZERO-01). So is a
        qualifier the question states (a named filter, a rank window, a time
        grain) that the SQL leaves open.
        """
        return (
            validate_compiled_sql(
                statement,
                grantable=set(grantable),
                warehouse=warehouse,
                dialect=spoken,
            )
            or repeated_input_reason(statement, spoken)
            # Rule 16 after the grant: an ungranted read stays a grant refusal.
            or _join_why(statement)
            or currency_mismatch_reason(question, statement, warehouse=warehouse)
            or missing_filter_value_reason(
                statement, warehouse, grantable=set(grantable), dialect=spoken
            )
            # Stated values: the qualifier guard only (F-TBD-104 check 3, option A).
            # STATED-VALUE-01 (dropped_stated_value_reason) stays off the floor: it
            # refused Harborline gold q04 ("late-delivery rate" read as the stored
            # value "Late delivery") and probes every granted table per statement
            # (~160 s for three attempts on a 50-table Space). Routed to PRD intake.
            or unhonored_qualifier_reason(question, sql=statement)
        )
    calls = 0
    executes = 0
    stage = "generate"
    stages_ms: dict[str, int] = {}
    first_reason: str | None = None
    who = (asker or session_id or "").strip()
    # N3: SQL the grant refused, and whether the writer was given its one retry.
    refused_sql: list[str] = []
    refused_tables: list[str] = []
    grant_refusals = 0
    grant_retried = False
    substituted = False

    def _mark(env: dict[str, Any]) -> dict[str, Any]:
        """Every refused statement and the retry flag go on the receipt."""
        if not grant_refusals:
            return env
        floor = env.get("ai_floor")
        if isinstance(floor, dict):
            floor["refused_sql"] = [_scrubbed(q, set(grantable), spoken) for q in refused_sql]
            floor["retried"] = grant_retried
            floor["substitution"] = substituted
        env["assumptions"] = [
            *(str(a) for a in env.get("assumptions") or []),
            f"ai_floor: grant_retry={int(grant_retried)} refused={grant_refusals}"
            + (" substitution=1" if substituted else ""),
        ]
        return env

    def _grant_refused(statement: str, reason: str) -> bool:
        """Record a refusal outside the grant. True when the writer gets its retry.

        No retry when the question itself names the refused table's entity
        (``supplier`` for ``suppliers``): the asker wants data this Space does
        not grant, and any answer from the granted tables is a substitution.
        """
        nonlocal grant_refusals, grant_retried
        grant_refusals += 1
        fresh: list[str] = []
        if statement:
            refused_sql.append(statement)
            fresh = _outside_grant(statement, set(grantable), spoken)
            for name in fresh:
                if name not in refused_tables:
                    refused_tables.append(name)
        asked = question.casefold()
        if grant_retried or any(_stem(name) in asked for name in fresh):
            return False
        grant_retried = True
        return True

    def _lap(name: str, began: float) -> None:
        ms = int((time.perf_counter() - began) * 1000)
        if name not in stages_ms:
            stages_ms[name] = ms
            return
        n = 2
        while f"{name}_{n}" in stages_ms:
            n += 1
        stages_ms[f"{name}_{n}"] = ms

    def _stop(reason: str, text: str | None = None) -> dict[str, Any]:
        return _mark(_abstain(
            question,
            reason,
            space_id=space_id,
            session_id=session_id,
            started=started,
            calls=calls,
            executes=executes,
            stage=stage,
            stages_ms=stages_ms,
            text=text,
        ))

    tick = time.perf_counter()
    try:
        schema, ontology, examples, _tables = _context(
            question,
            warehouse=warehouse,
            grantable=set(grantable),
            dialect=spoken,
            space_id=space_id,
            asker=who,
        )
    except SERVING_ERRORS as exc:
        code = str(getattr(exc, "code", "") or "serving_deadline_reserve")
        _lap("context", tick)
        return _stop(_public_reason(code))
    _lap("context", tick)

    from dms_executor.learned_memory import exact_action
    from dms_executor.self_consistency import flagged_ambiguous
    from dms_executor.value_link import take_tie

    tied = take_tie()
    action, remembered = exact_action(question, space_id=space_id, asker=who)
    if action == "run" and remembered:
        # One confirmed intent for this exact question: re-run it live. The
        # stored SQL is gated again; stored rows do not exist.
        why = _vet_sql(remembered)
        rerun: Any = None
        if not why:
            note_stage("run", "started")
            try:
                rerun = submit(remembered)
            except SERVING_ERRORS as exc:
                code = str(getattr(exc, "code", "") or "serving_deadline_reserve")
                return _stop(_public_reason(code))
            except OpenVaultTokenError:
                raise
            except Exception:
                rerun = None
        if rerun is not None and getattr(rerun, "ok", None) is not False:
            executes += 1
            note_stage("run", "done")
            if _shape(rows_from_submit_result(rerun)) is None:
                kept = _publish(
                    remembered,
                    rerun,
                    None,
                    question=question,
                    space_id=space_id,
                    session_id=session_id,
                    ledger_append=ledger_append,
                )
                if isinstance(kept, dict):
                    _remember(
                        kept,
                        question=question,
                        sql=remembered,
                        asker=who,
                        space_id=space_id,
                        dialect=spoken,
                    )
                    kept["learned_memory_rerun"] = True
                    return _cap_unlinked(
                        _stamp(
                            kept,
                            started=started,
                            calls=0,
                            executes=executes,
                            stage="memory",
                            checks=_CHECKS,
                            stages_ms=stages_ms,
                        ),
                        remembered,
                        _join_why.unlinked,
                    )

    voted = False

    def _capped(body: dict[str, Any] | None) -> str | None:
        lifted = _tool_sql(body)
        if lifted and _big_on():
            from dms_executor.big_schema import prepare_sql

            bounded, _refused = prepare_sql(lifted, dialect=spoken)
            if bounded:
                lifted = bounded
        return lifted

    def _vote() -> dict[str, Any] | None:
        """Three diverse prompts, once. None keeps the floor's own next step."""
        nonlocal calls, executes, voted
        from dms_executor.self_consistency import enabled as vote_on
        from dms_executor.self_consistency import run_vote

        if voted or not vote_on():
            return None
        voted = True
        try:
            outcome = run_vote(
                question,
                _vote_context(schema, ontology, examples),
                compute=compute,
                submit=submit,
                validate=_vet_sql,
                rows_of=rows_from_submit_result,
                dialect=spoken,
                grantable=set(grantable),
                direct=_direct,
                sql_of=_capped,
                timeout_for=_generate_slice,
                fatal=(OpenVaultTokenError, *SERVING_ERRORS),
            )
        except SERVING_ERRORS as exc:
            code = str(getattr(exc, "code", "") or "serving_deadline_reserve")
            return _stop(_public_reason(code))
        calls += outcome.calls
        executes += outcome.executes
        stamp = {
            "n": outcome.calls,
            "ran": outcome.ran,
            "agreed": outcome.status == "serve",
        }
        if outcome.status == "serve":
            picked = _publish(
                outcome.sql,
                outcome.result,
                outcome.payload,
                question=question,
                space_id=space_id,
                session_id=session_id,
                ledger_append=ledger_append,
            )
            if isinstance(picked, dict):
                _remember(
                    picked,
                    question=question,
                    sql=outcome.sql,
                    asker=who,
                    space_id=space_id,
                    dialect=spoken,
                )
                picked["self_consistency"] = stamp
                return _cap_unlinked(
                    _stamp(
                        picked,
                        started=started,
                        calls=calls,
                        executes=executes,
                        stage="self_consistency",
                        checks=_CHECKS,
                        stages_ms=stages_ms,
                    ),
                    outcome.sql,
                    _join_why.unlinked,
                )
            if _direct(picked):
                return _stop(picked)
            return None
        if outcome.status == "abstain":
            env = _abstain(
                question,
                outcome.reason,
                space_id=space_id,
                session_id=session_id,
                started=started,
                calls=calls,
                executes=executes,
                stage="self_consistency",
                stages_ms=stages_ms,
            )
            env["self_consistency"] = stamp
            return env
        return None

    def _note(reason: str) -> None:
        nonlocal first_reason
        if first_reason is None:
            first_reason = _public_reason(reason)

    tool_result = ""
    misses = 0
    for index in range(_MAX_CALLS):
        if index == 1 and misses and not grant_retried:
            # The first checked answer failed. Flag off, _vote is None at once.
            # After a grant retry the writer answers alone: a vote's serve
            # would skip the substitution check below.
            sampled = _vote()
            if sampled is not None:
                return sampled
        timeout = _generate_slice(index)
        if timeout == 0.0:
            _note("serving_deadline_reserve")
            break
        if misses >= 2:
            stage = "escalate"
        elif index == 0:
            stage = "generate"
        else:
            stage = "repair"
        calls += 1
        if stage == "escalate":
            note_stage("escalate", "started")
        note_stage("write", "started")
        catalog = _catalog(
            question,
            schema,
            ontology,
            examples,
            tool_result=tool_result,
            escalate=stage == "escalate",
            timeout=timeout,
        )
        tick = time.perf_counter()
        try:
            payload = compute(catalog)
        except SERVING_ERRORS as exc:
            _lap("generate", tick)
            code = str(getattr(exc, "code", "") or "serving_deadline_reserve")
            _note(code)
            break
        except OpenVaultTokenError:
            raise
        except OvBusy as exc:
            # DMS-OV-WAIT-01: busy stops the ask with its retry time. Another
            # call now would only add load to a queue that is already full.
            _lap("generate", tick)
            note_stage("write", "failed")
            return _stop(busy_reason(exc.retry_after_s))
        except Exception:
            payload = None
        _lap("generate", tick)
        body = payload if isinstance(payload, dict) else None
        if body is not None:
            from dms_executor.schema_context import note_openvault_context

            note_openvault_context(body)
        sql = _tool_sql(body)
        refused_by_writer = str((body or {}).get("error") or "") if not sql else ""
        if refused_by_writer and _ungranted_only(refused_by_writer):
            # DMS_AI_FLOOR_DIRECT checks the grant itself. Same rule: one retry.
            note_stage("write", "failed")
            refused = str((body or {}).get("refused_sql") or "")
            if not _grant_refused(refused, refused_by_writer):
                return _stop(first_reason or refused_by_writer)
            _note(refused_by_writer)
            misses += 1
            tool_result = _tool_error(
                refused, _grant_retry_text(sorted({_bare(g) for g in grantable}))
            )
            continue
        if not sql and grant_retried:
            # Told the granted tables, the writer declined: that is the answer.
            note_stage("write", "failed")
            return _stop(first_reason or "ungranted")
        declined = _declined(refused_by_writer)
        if declined is not None:
            # F-TBD-142: ASK or CANNOT ends the ask with the model's words. A
            # retry would list them as a failure to fix and push it into SQL.
            # After a grant retry the grant reason above still names the cause.
            note_stage("write", "failed")
            code, words = declined
            return _stop(code, _decline_sentence(code, words))
        if not sql:
            _note(_fail_name(body))
            misses += 1
            tool_result = _tool_error("", _fail_name(body))
            note_stage("write", "failed")
            continue
        note_stage("write", "done")
        if _big_on():
            from dms_executor.big_schema import prepare_sql

            capped, _refused = prepare_sql(sql, dialect=spoken)
            if capped:
                sql = capped
        tick = time.perf_counter()
        why = _vet_sql(sql)
        _lap("check", tick)
        if why:
            note_stage("check", "failed")
            if _ungranted_only(why) and _grant_refused(sql, why):
                # N3: one retry, told which tables it may read and to decline
                # when the question needs another.
                _note(why)
                misses += 1
                tool_result = _tool_error(
                    sql, _grant_retry_text(sorted({_bare(g) for g in grantable}))
                )
                continue
            if _direct(why):
                return _stop(why)
            _note(why)
            misses += 1
            tool_result = _tool_error(sql, why)
            continue
        note_stage("run", "started")
        tick = time.perf_counter()
        try:
            result = submit(sql)
        except SERVING_ERRORS as exc:
            _lap("run", tick)
            code = str(getattr(exc, "code", "") or "serving_deadline_reserve")
            _note(code)
            break
        except OpenVaultTokenError:
            raise
        except Exception:
            _lap("run", tick)
            _note("submit_failed")
            misses += 1
            tool_result = _tool_error(sql, "submit_failed")
            note_stage("run", "failed")
            continue
        executes += 1
        if getattr(result, "ok", None) is False:
            _lap("run", tick)
            _note("submit_failed")
            misses += 1
            tool_result = _tool_error(sql, "submit_failed")
            note_stage("run", "failed")
            continue
        note_stage("run", "done")
        rows = rows_from_submit_result(result)
        if _big_on():
            from dms_executor.big_schema import cap_result, note_executed

            rows, result = cap_result(result, rows)
            output = getattr(result, "output", None)
            count = len(rows)
            if isinstance(output, dict) and isinstance(output.get("row_count"), int):
                count = output["row_count"]
            note_executed(sql, returned=len(rows), row_count=count)
        shape = _shape(rows)
        _lap("run", tick)
        note_stage("check", "started")
        if shape:
            _note(shape)
            misses += 1
            tool_result = _tool_error(sql, shape)
            note_stage("check", "failed")
            continue
        if grant_retried and refused_tables:
            if _substitution(_output_names(sql, rows, spoken), refused_tables):
                # A direct stop: ``ungranted`` gets no reconfirm card that could
                # offer the substituted answer back.
                note_stage("check", "failed")
                substituted = True
                return _stop("ungranted")
        note_stage("check", "done")
        if index == 0 and (tied or flagged_ambiguous(body)):
            sampled = _vote()
            if sampled is not None:
                return sampled
        published = _publish(
            sql,
            result,
            body,
            question=question,
            space_id=space_id,
            session_id=session_id,
            ledger_append=ledger_append,
        )
        if isinstance(published, dict):
            _remember(
                published,
                question=question,
                sql=sql,
                asker=who,
                space_id=space_id,
                dialect=spoken,
            )
            return _mark(
                _cap_unlinked(
                    _stamp(
                        published,
                        started=started,
                        calls=calls,
                        executes=executes,
                        stage=stage,
                        checks=_CHECKS,
                        stages_ms=stages_ms,
                    ),
                    sql,
                    _join_why.unlinked,
                )
            )
        if isinstance(published, str):
            if _direct(published):
                return _stop(published)
            _note(published)
            misses += 1
            tool_result = _tool_error(sql, published)
            continue
    return _stop(first_reason or "no_sql")


def offline_label(
    warehouse: Path,
    gold_sql: str,
    candidate_sql: str,
    grantable: set[str],
    *,
    dialect: str = SERVING_DIALECT,
) -> str:
    """correct, wrong, abstain, or unscored. No model call and no network."""
    from dms_executor.generative_ask import validate_compiled_sql
    from dms_executor.sql_loop import run_readonly

    why = validate_compiled_sql(
        candidate_sql,
        grantable=set(grantable),
        warehouse=warehouse,
        dialect=dialect,
    )
    if why and _direct(why):
        return "abstain"
    if why:
        return "unscored"
    rows, err = run_readonly(candidate_sql, Path(warehouse))
    gold, gold_err = run_readonly(gold_sql, Path(warehouse))
    if err or gold_err or rows is None or gold is None:
        return "unscored"
    if _same_rows(rows, gold):
        return "correct"
    return "wrong"


def _same_rows(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> bool:
    def _key(row: dict[str, Any]) -> tuple[tuple[str, str], ...]:
        return tuple(sorted((str(key), str(val)) for key, val in row.items()))

    return sorted(_key(row) for row in left) == sorted(_key(row) for row in right)
