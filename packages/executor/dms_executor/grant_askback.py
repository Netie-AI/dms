"""UX-GRANT-DATA-01. Default off. Digit 1 only.

On, an abstain that names a missing measure or an ungranted table ranks
connected-but-ungranted columns and ontology candidates with the existing
embedder, or Okapi BM25 when that embedder is absent. The ask stays an
abstain with no rows. It carries main's ``access_needed`` block (the one
AccessCard renders), extended with the ranked candidates, the proposed
formula, an unrun SQL preview, and a token for the card's actions.

Nothing is granted until a steward sends allow=true. That call writes the
existing grant book (and its audit) and re-runs the original question
through the ask path. A pick re-asks the original question narrowed to the
picked, already granted table. A user-confirmed measure is stored as a
proposed ontology metric and a verified example that lookup will not replay.

PII columns are never candidates, never in a preview, and never in a filed
formula. Off, ``consider`` returns the same envelope object and does not read
the catalog. No keyword table and no regex on the question.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

ENV = "DMS_GRANT_ASKBACK"
# ponytail: process dict, oldest dropped at 64. Upgrade: a row keyed by token.
_CAP = 64
# Winner plus two, the same 1 to 3 a clarify card offers.
_SHOWN = 3
_LOCK = Lock()
_PENDING: dict[str, dict[str, Any]] = {}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# A table is ``name`` or ``schema.name``: a landed SQL source sits in ``bronze``.
_TABLE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*$")
_MEASURE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_HEADS = frozenset(
    {
        "unknown_measure",
        "no_declared_measure",
        "ungranted",
        "ungranted_table",
        "sql_relation_not_granted",
        "unknown_column",
        "unknown_object",
        "missing_metric",
    }
)
_REASON_WORDS = frozenset({"no", "measure", "named", "a", "the", "table", "column", "gap"})
_DIGIT = re.compile(r"\d")

Propose = Callable[[Mapping[str, Any]], Mapping[str, Any]]
Rerun = Callable[..., dict[str, Any]]


def enabled() -> bool:
    """True only when ``DMS_GRANT_ASKBACK`` is the digit 1."""
    return os.environ.get(ENV, "0").strip() == "1"


def reset_pending() -> None:
    """Test isolation. Production never calls this."""
    with _LOCK:
        _PENDING.clear()


def steward_may_grant(
    *,
    role: str,
    actor: str,
    allow: bool,
    store: Any,
) -> bool:
    """True only when this steward explicitly allows the grant."""
    if allow is not True:
        return False
    holds = getattr(store, "holds_steward_grant", None)
    if not callable(holds):
        return False
    return bool(holds(role=role, actor_id=actor))


def consider(
    env: dict[str, Any],
    *,
    question: str,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grantable: set[str] | None,
    embedder: Callable[[list[str]], Any] | None = None,
    propose: Propose | None = None,
    ontology: Any = None,
    catalog: Sequence[tuple[str, str, str]] | None = None,
) -> dict[str, Any]:
    """Attach ``access_needed`` onto a scope-miss abstain. Flag off is a no-op."""
    if not enabled() or not isinstance(env, dict):
        return env
    if env.get("abstained") is not True:
        return env
    # One ask-back per turn: an access or clarify card already there wins.
    if env.get("access_needed") or env.get("clarify"):
        return env
    blob = _scope_blob(env)
    if blob is None:
        return env
    try:
        block, text = _card(
            question=question,
            space_id=space_id,
            session_id=session_id,
            warehouse=warehouse,
            grantable=set(grantable or ()),
            embedder=embedder,
            propose=propose,
            ontology=ontology if ontology is not None else _load_ontology(space_id),
            catalog=catalog,
            blob=blob,
        )
    except Exception:
        logger.warning("grant_askback_unavailable")
        return env
    if not text or _DIGIT.search(text):
        return env
    trial = dict(env)
    trial["text"] = text
    trial["rows"] = []
    trial["values"] = []
    trial["sql_used"] = None
    trial["drillthrough_token"] = None
    trial["contributing_sources"] = []
    # The input is already a build_abstain envelope (abstained is True above).
    # It is not re-stamped here: only the builder makes an abstain, and E1
    # below rejects a badge that does not match.
    kind = block.get("kind") if block is not None else "missing"
    if block is not None:
        trial["access_needed"] = block
    assumptions = list(trial.get("assumptions") or [])
    assumptions.append(f"grant_askback:{kind}")
    trial["assumptions"] = assumptions
    from dms_executor.envelope import assert_envelope_valid

    try:
        assert_envelope_valid(trial)
    except AssertionError:
        logger.warning("grant_askback_envelope_rejected")
        return env
    env.update(trial)
    return env


def apply_action(
    *,
    token: str,
    action: str,
    allow: bool,
    role: str,
    actor: str,
    token_id: str,
    store: Any,
    rerun: Rerun | None = None,
    warehouse: Path | None = None,
    dialect: str | None = None,
    formula: str | None = None,
    candidate: str | None = None,
) -> dict[str, Any]:
    """Steward grant, a filed measure, or a pick of a granted candidate.

    Grant is the only action that writes the grant book, and only when
    ``steward_may_grant`` is true. The question is then re-run. The preview
    SQL is not executed here. A refused or invalid action keeps the token.
    """
    kind = str(action or "").strip()
    if kind == "grant":
        if not steward_may_grant(role=role, actor=actor, allow=allow, store=store):
            code = "steward_allow_required" if allow is not True else "steward_grant_required"
            raise PermissionError(code)
        pending = _peek(token)
        chosen = _chosen(pending, candidate)
        source_id = str(chosen.get("source_id") or "")
        table = str(chosen.get("table") or "")
        if chosen.get("granted") or not source_id or not table:
            raise ValueError("nothing_to_grant")
        from dms_core.control_plane.connect_grants import grant_tables

        _drop(token)
        grant_tables(
            source_id=source_id,
            tables=[table],
            actor=actor,
            token_id=token_id or actor,
        )
        return _call_rerun(rerun, pending)
    if kind == "define_measure":
        pending = _peek(token)
        out = _file_measure(
            pending,
            store=store,
            actor=actor,
            warehouse=warehouse,
            dialect=dialect,
            formula=formula,
        )
        _drop(token)
        return out
    if kind == "pick_measure":
        pending = _peek(token)
        if not str(candidate or "").strip():
            raise ValueError("measure_not_offered")
        chosen = _chosen(pending, candidate)
        if chosen.get("granted") is not True:
            raise ValueError("measure_not_offered")
        if rerun is None:
            raise RuntimeError("ask_rerun_required")
        _drop(token)
        return _call_rerun(
            rerun,
            pending,
            tables=[str(chosen["table"])],
            ask_context=_pick_context(chosen),
        )
    raise ValueError("grant_askback_action")


def _card(
    *,
    question: str,
    space_id: str | None,
    session_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    embedder: Callable[[list[str]], Any] | None,
    propose: Propose | None,
    ontology: Any,
    catalog: Sequence[tuple[str, str, str]] | None,
    blob: str,
) -> tuple[dict[str, Any] | None, str]:
    """The ``access_needed`` block and the abstain sentence.

    Nothing ranked is no block: the sentence names the gap and a source to
    connect. There is no candidate to list, so there is no card.
    """
    measure = _measure_token(blob)
    candidates = _candidates(
        space_id=space_id,
        warehouse=warehouse,
        grantable=grantable,
        ontology=ontology,
        catalog=catalog,
    )
    query = question if not measure else f"{question}\n{measure}"
    ranked = _rank(query, candidates, embedder)
    if not ranked:
        return None, _missing_text(measure)
    winner = ranked[0]
    table = str(winner["table"])
    column = str(winner["column"])
    source = str(winner["source"] or "source")
    need, formula, preview = _draft(winner, propose, question, measure)
    if winner["granted"]:
        text = (
            f"{need} can use {table}.{column}, which this Space can see, "
            "but no measure is declared."
        )
        kind = "define"
    else:
        text = f"{need} needs {table}.{column} from {source}, which this Space can't see yet."
        kind = "grant"
    if _DIGIT.search(text):
        return None, ""
    token = _remember(
        {
            "question": question,
            "space_id": space_id,
            "session_id": session_id,
            "measure": measure,
            "kind": kind,
            "table": table,
            "column": column,
            "formula": formula,
            "sql_preview": preview,
            "candidates": [dict(row) for row in ranked],
        }
    )
    block = _mask_block(
        {
            "table": table,
            "granted_in_spaces": [],
            "can_request": False,
            "kind": kind,
            "column": column,
            "source": source,
            "measure": need,
            "formula": formula,
            "sql_preview": preview,
            "candidates": [_public(row) for row in ranked],
            "served": False,
        }
    )
    block["token"] = token
    return block, text


def _public(row: Mapping[str, Any]) -> dict[str, Any]:
    """One listed reading. ``can_grant`` needs a connected source to grant from."""
    table = str(row["table"])
    column = str(row["column"])
    name = str(row.get("name") or column)
    return {
        "id": f"{table}.{column}" if row["kind"] == "column" else f"{table}.{column}:{name}",
        "kind": str(row["kind"]),
        "name": name,
        "table": table,
        "column": column,
        "source": str(row.get("source") or ""),
        "granted": bool(row["granted"]),
        "can_grant": not row["granted"] and bool(row.get("source_id")),
    }


def _candidates(
    *,
    space_id: str | None,
    warehouse: Path | None,
    grantable: set[str],
    ontology: Any,
    catalog: Sequence[tuple[str, str, str]] | None,
) -> list[dict[str, Any]]:
    from dms_core.pii import column_is_pii

    connected: dict[str, dict[str, str]] = {}
    if space_id:
        from dms_core.control_plane.connect_grants import exposed_ungranted

        for row in exposed_ungranted(space_id):
            connected[row["table"].lower()] = row
    out: list[dict[str, Any]] = []
    for table, column, typ in _columns(warehouse, catalog, qualified=list(connected)):
        if not _TABLE.fullmatch(table) or not _IDENT.fullmatch(column):
            continue
        # Name-flagged PII is never ranked, so it is never shown or filed.
        if column_is_pii(column, (), table=_bare(table)):
            continue
        src = connected.get(table.lower())
        granted = _is_granted(table, grantable)
        if src is None and not granted:
            continue
        if src is not None and granted:
            src = None
        source = ""
        source_id = ""
        if src is not None:
            source_id = src["source_id"]
            source = src["connector_id"] or src["source_id"]
        elif granted:
            source = "this Space"
        if not _IDENT.fullmatch(source):
            source = "source" if src is not None else "this Space"
        out.append(
            {
                "kind": "column",
                "name": column,
                "table": table,
                "column": column,
                "type": typ,
                "source": source,
                "source_id": source_id,
                "granted": granted and src is None,
                "expression": "",
                "doc": " ".join(part for part in (source, f"{table}.{column}", typ) if part),
            }
        )
    out.extend(_ontology_candidates(ontology, grantable, connected))
    return out


def _ontology_candidates(
    ontology: Any,
    grantable: set[str],
    connected: Mapping[str, Mapping[str, str]],
) -> list[dict[str, Any]]:
    from dms_core.pii import column_is_pii

    measures = getattr(ontology, "measures", None)
    if not isinstance(measures, dict):
        return []
    out: list[dict[str, Any]] = []
    for measure in measures.values():
        name = str(getattr(measure, "name", "") or "")
        expression = str(getattr(measure, "expression", "") or "")
        description = str(getattr(measure, "description", "") or "")
        synonyms = getattr(measure, "synonyms", ()) or ()
        grain = str(getattr(measure, "grain", "") or "")
        table = grain if _TABLE.fullmatch(grain) else ""
        column = _expr_column(expression)
        if not table or not column or not _IDENT.fullmatch(name):
            continue
        if any(column_is_pii(col, (), table=_bare(table)) for col in _expr_columns(expression)):
            continue
        src = connected.get(table.lower())
        granted = _is_granted(table, grantable)
        if src is None and not granted:
            continue
        source = "ontology"
        source_id = ""
        if src is not None and not granted:
            source_id = str(src.get("source_id") or "")
            source = str(src.get("connector_id") or source_id or "source")
        phrase = " ".join(
            part
            for part in (name, description, expression, " ".join(str(s) for s in synonyms))
            if part
        )
        out.append(
            {
                "kind": "measure",
                "name": name,
                "table": table,
                "column": column,
                "type": "",
                "source": source if _IDENT.fullmatch(source) else "ontology",
                "source_id": source_id,
                "granted": granted and not source_id,
                "expression": expression,
                "doc": phrase or f"{table}.{column}",
            }
        )
    return out


def _columns(
    warehouse: Path | None,
    catalog: Sequence[tuple[str, str, str]] | None,
    *,
    qualified: Sequence[str] = (),
) -> list[tuple[str, str, str]]:
    """``main`` columns, plus the columns of each connected ``schema.table``.

    A studio SQL land registers ``bronze.<table>``; the ``main`` catalog alone
    would never list it, so its card could never appear.
    """
    if catalog is not None:
        return [(str(t), str(c), str(typ)) for t, c, typ in catalog]
    from dms_executor.schema_retry import _catalog_columns

    try:
        out = list(_catalog_columns(warehouse))
    except Exception:
        logger.warning("grant_askback_catalog_unavailable")
        return []
    wanted = [name for name in qualified if "." in name and _TABLE.fullmatch(name)]
    if not wanted or warehouse is None or not Path(warehouse).is_file():
        return out
    from dms_executor.demo_warehouse import connect_serving

    try:
        con = connect_serving(Path(warehouse))
    except Exception:
        logger.warning("grant_askback_catalog_unavailable")
        return out
    try:
        for name in wanted:
            schema, table = name.split(".", 1)
            rows = con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE lower(table_schema) = ? AND lower(table_name) = ? "
                "ORDER BY ordinal_position",
                [schema.lower(), table.lower()],
            ).fetchall()
            out.extend((name, str(row[0]), str(row[1] or "")) for row in rows)
    except Exception:
        logger.warning("grant_askback_catalog_unavailable")
    finally:
        con.close()
    return out


def _load_ontology(space_id: str | None) -> Any:
    if not space_id:
        return None
    try:
        from dms_executor.space_ontology import load_space_ontology

        return load_space_ontology(space_id)
    except Exception:
        logger.warning("grant_askback_ontology_unavailable")
        return None


def _rank(
    question: str,
    candidates: list[dict[str, Any]],
    embedder: Callable[[list[str]], Any] | None,
) -> list[dict[str, Any]]:
    """Best first, one row per table.column and measure, at most ``_SHOWN``."""
    if not question.strip() or not candidates:
        return []
    from dms_executor.verified_queries import rank_texts

    ranked = rank_texts(
        question,
        [str(row["doc"]) for row in candidates],
        embedder,
        limit=max(8, _SHOWN * 3),
        floor=0.0,
    )
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for _score, index in ranked:
        row = candidates[index]
        key = (str(row["kind"]), f"{row['table']}.{row['column']}".lower(), str(row["name"]))
        if key in seen or _DIGIT.search(f"{row['table']}{row['column']}{row['name']}"):
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= _SHOWN:
            break
    return out


def _draft(
    winner: Mapping[str, Any],
    propose: Propose | None,
    question: str,
    measure: str,
) -> tuple[str, str, str]:
    """Need label, formula, and one unread SELECT. The model may write them.

    A reply that reads another table, a PII column, or a numeric literal is
    dropped. The structural formula is the fallback. Nothing here is executed.
    """
    table = str(winner["table"])
    column = str(winner["column"])
    formula, preview = _structural(winner)
    need = measure.replace("_", " ") if measure and not _DIGIT.search(measure) else "This question"
    if propose is None:
        return need, formula, preview
    try:
        raw = propose(
            {
                "question": question,
                "measure": measure,
                "table": table,
                "column": column,
                "source": str(winner.get("source") or ""),
                "type": str(winner.get("type") or ""),
            }
        )
    except Exception:
        logger.warning("grant_askback_propose_unavailable")
        return need, formula, preview
    if not isinstance(raw, Mapping):
        return need, formula, preview
    got_need = " ".join(str(raw.get("need") or "").split())
    if got_need and len(got_need) <= 80 and not _DIGIT.search(got_need):
        need = got_need
    got_formula = str(raw.get("formula") or "").strip()
    got_sql = str(raw.get("sql_preview") or "").strip()
    checked = _one_read(got_sql, table, column) if got_sql else None
    formula_ok = bool(got_formula) and _formula_read(got_formula, table, column) is not None
    if checked and formula_ok:
        return need, got_formula, checked
    if checked:
        return need, formula, checked
    return need, formula, preview


def _structural(winner: Mapping[str, Any]) -> tuple[str, str]:
    table = str(winner["table"])
    column = str(winner["column"])
    expression = str(winner.get("expression") or "").strip()
    formula = ""
    if expression and _formula_read(expression, table, column) is not None:
        formula = expression
    if not formula:
        from dms_executor.schema_context import _type_family

        if _type_family(str(winner.get("type") or "")) == "numeric":
            formula = f"SUM({table}.{column})"
        else:
            formula = f"{table}.{column}"
    preview = _formula_read(formula, table, column) or formula
    return formula, preview


def _formula_read(formula: str, table: str, column: str) -> str | None:
    """``SELECT <formula> AS value FROM <table>`` when that is one safe read."""
    if not formula.strip():
        return None
    return _one_read(f"SELECT {formula} AS value FROM {table}", table, column)


def _one_read(sql: str, table: str, column: str) -> str | None:
    """One SELECT over ``table`` only, naming ``column``, no PII, no number."""
    from dms_core.pii import column_is_pii
    from sqlglot import exp, parse

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        trees = [tree for tree in parse(sql, read=SERVING_DIALECT) if tree is not None]
    except Exception:
        return None
    if len(trees) != 1 or not isinstance(trees[0], exp.Select):
        return None
    tree = trees[0]
    if any(isinstance(node, exp.Literal) and node.is_number for node in tree.walk()):
        return None
    names = {node.name for node in tree.find_all(exp.Column) if node.name}
    if column.lower() not in {name.lower() for name in names}:
        return None
    if any(column_is_pii(name, (), table=_bare(table)) for name in names):
        return None
    tables = {
        ".".join(part for part in (node.db, node.name) if part).lower()
        for node in tree.find_all(exp.Table)
        if node.name
    }
    if tables != {table.lower()}:
        return None
    return tree.sql(dialect=SERVING_DIALECT)


def _has_number(sql: str) -> bool:
    from sqlglot import exp, parse_one

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        tree = parse_one(sql, read=SERVING_DIALECT)
    except Exception:
        return bool(_DIGIT.search(sql))
    if tree is None:
        return True
    return any(isinstance(node, exp.Literal) and node.is_number for node in tree.walk())


def _expr_columns(expression: str) -> list[str]:
    from sqlglot import exp, parse_one

    from dms_executor.demo_warehouse import SERVING_DIALECT

    try:
        tree = parse_one(expression, read=SERVING_DIALECT)
    except Exception:
        return []
    if tree is None:
        return []
    return [
        node.name for node in tree.find_all(exp.Column) if node.name and _IDENT.fullmatch(node.name)
    ]


def _expr_column(expression: str) -> str:
    found = _expr_columns(expression)
    return found[0] if found else ""


def _file_measure(
    pending: Mapping[str, Any],
    *,
    store: Any,
    actor: str,
    warehouse: Path | None,
    dialect: str | None,
    formula: str | None,
) -> dict[str, Any]:
    """File the measure as a proposal. Every check runs before anything is stored."""
    table = str(pending.get("table") or "")
    column = str(pending.get("column") or "")
    offered = str(pending.get("formula") or "").strip()
    chosen = str(formula or offered).strip()
    if not _TABLE.fullmatch(table) or not _IDENT.fullmatch(column):
        raise ValueError("measure_formula_rejected")
    if not chosen or column not in chosen or _has_number(chosen):
        raise ValueError("measure_formula_rejected")
    # The formula itself is one expression over this table, whatever preview
    # the card showed. A typed formula is never checked against the old preview.
    built = _formula_read(chosen, table, column)
    if not built:
        raise ValueError("measure_formula_rejected")
    preview = str(pending.get("sql_preview") or "")
    checked = _one_read(preview, table, column) if preview and chosen == offered else None
    sql_text = checked or built
    name = _proposal_name(str(pending.get("measure") or ""), column)
    body = {
        "status": "proposed",
        "served": False,
        "source": "grant-askback",
        "vendor_sha": "grant-askback",
        "provenance": {"role": "ontology", "source": "grant-askback"},
        "terms": [
            {
                "name": table,
                "table": table,
                "description": table,
                "key": [column],
                "attributes": [],
            }
        ],
        "measures": [
            {
                "name": name,
                "grain": table,
                "expression": chosen,
                "description": chosen,
                "additive": True,
            }
        ],
    }
    stored = store.store_proposal(
        body,
        created_by=actor or "grant-askback",
        space_id=pending.get("space_id"),
    )
    if stored.get("served") or stored.get("status") != "proposed":
        raise RuntimeError("proposal_served")
    from dms_executor.verified_queries import save_proposed_example

    save_proposed_example(
        question=str(pending.get("question") or ""),
        sql=sql_text,
        space_id=pending.get("space_id") if isinstance(pending.get("space_id"), str) else None,
        warehouse=warehouse,
        dialect=dialect,
        actor=actor,
    )
    version = stored.get("version_id")
    return _note(
        pending,
        text="The measure was filed as a proposal. It is not an answer.",
        reason="measure_proposed",
        ids=[f"proposal_version:{UUID(str(version))}"] if version else [],
    )


def _note(
    pending: Mapping[str, Any],
    *,
    text: str,
    reason: str,
    ids: Sequence[str] = (),
) -> dict[str, Any]:
    from datetime import UTC, datetime

    from dms_executor.abstain import build_abstain
    from dms_executor.envelope import assert_envelope_valid

    env = build_abstain(
        reason=reason,
        question=str(pending.get("question") or ""),
        stage="grant_askback",
        answer_id="ans_grant_askback",
        text=text,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[f"grant_askback:{reason}", "served:false"],
        as_of=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        space_id=pending.get("space_id") if isinstance(pending.get("space_id"), str) else None,
        session_id=(
            pending.get("session_id") if isinstance(pending.get("session_id"), str) else None
        ),
        ask_mode="live",
        route="abstain",
        abstain_reason=reason,
    )
    # Store ids go on after the envelope's PII scan: it reads the digit runs in
    # a uuid as an account or phone number (about 1 uuid in 32) and rewrites them.
    env["assumptions"] = [*env.get("assumptions", []), *ids]
    assert_envelope_valid(env)
    return env


def _pick_context(chosen: Mapping[str, Any]) -> str:
    """Per-ask context for the SQL writer. The table narrowing is the binding."""
    target = f"{chosen['table']}.{chosen['column']}"
    if chosen.get("kind") == "measure":
        return f"Use the declared measure {chosen.get('name')} over {target}."
    return f"Use {target} for this question."


def _call_rerun(rerun: Rerun | None, pending: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    if rerun is None:
        raise RuntimeError("ask_rerun_required")
    env = rerun(
        str(pending.get("question") or ""),
        space_id=pending.get("space_id"),
        session_id=pending.get("session_id"),
        **extra,
    )
    if not isinstance(env, dict):
        raise RuntimeError("ask_rerun_empty")
    return env


def _chosen(pending: Mapping[str, Any], candidate: str | None) -> Mapping[str, Any]:
    """The listed candidate by public id. No id is the card's first reading."""
    rows = [row for row in pending.get("candidates") or [] if isinstance(row, Mapping)]
    if not rows:
        raise ValueError("measure_not_offered")
    wanted = str(candidate or "").strip()
    if not wanted:
        return rows[0]
    for row in rows:
        if _public(row)["id"] == wanted:
            return row
    raise ValueError("measure_not_offered")


def _remember(row: dict[str, Any]) -> str:
    # Letters only: a digit run in a hex token is what the PII scan rewrites.
    from dms_core.ids import mint_id
    from dms_core.request_owner import current_owner

    token = mint_id("gak")
    # Bound to the request owner (dms#654): with SSO on, a token answers only
    # the principal it was minted for. SSO off: owner None, a bearer token.
    row["owner"] = current_owner()
    with _LOCK:
        if len(_PENDING) >= _CAP:
            _PENDING.pop(next(iter(_PENDING)), None)
        _PENDING[token] = row
    return token


def _peek(token: str) -> dict[str, Any]:
    """The card. Another owner's card is unknown here and is not consumed."""
    from dms_core.request_owner import owner_matches

    with _LOCK:
        found = _PENDING.get(str(token or ""))
    if found is None or not owner_matches(found.get("owner")):
        raise KeyError(token)
    return found


def _drop(token: str) -> None:
    with _LOCK:
        _PENDING.pop(str(token or ""), None)


def _mask_block(block: dict[str, Any]) -> dict[str, Any]:
    from dms_core.pii import mask_unknown_keys

    scanned = mask_unknown_keys({"access_needed": block})
    got = scanned.get("access_needed")
    return got if isinstance(got, dict) else block


def _missing_text(measure: str) -> str:
    name = measure if measure and not _DIGIT.search(measure) else "the measure"
    return (
        f"{name} is not in this Space's grant, and no connected column ranks for it. "
        f"Connect a source that contains {name}."
    )


def _proposal_name(measure: str, column: str) -> str:
    raw = measure.lower()
    if _MEASURE_NAME.fullmatch(raw):
        return raw
    col = column.lower()
    if _MEASURE_NAME.fullmatch(col):
        return f"proposed_{col}"[:64]
    return "proposed_measure"


def _bare(table: str) -> str:
    return table.rsplit(".", 1)[-1]


def _is_granted(table: str, grantable: set[str]) -> bool:
    names = {name.lower() for name in grantable}
    low = table.lower()
    if low in names:
        return True
    return any(name.endswith("." + low) for name in names)


def _scope_blob(env: Mapping[str, Any]) -> str | None:
    blobs: list[str] = []
    reason = env.get("abstain_reason")
    if isinstance(reason, str):
        blobs.append(reason)
    assumptions = env.get("assumptions")
    if isinstance(assumptions, list):
        blobs.extend(item for item in assumptions if isinstance(item, str))
    block = env.get("reconfirm")
    if isinstance(block, dict):
        code = block.get("reason_code")
        if isinstance(code, str):
            blobs.append(code)
    text = env.get("text")
    if isinstance(text, str) and "gap:" in text:
        blobs.append(text)
    hit: str | None = None
    for blob in blobs:
        if not any(part in _HEADS for part in re.split(r"[^A-Za-z0-9_]+", blob)):
            continue
        if _measure_token(blob):
            return blob
        hit = hit or blob
    return hit


def _measure_token(blob: str) -> str:
    for head in _HEADS:
        marker = head + ":"
        if marker not in blob:
            continue
        tail = blob.split(marker, 1)[1]
        tail = tail.split(")", 1)[0].split(",", 1)[0]
        found = [
            item
            for item in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", tail)
            if item.lower() not in _REASON_WORDS and item not in _HEADS
        ]
        if found:
            return found[-1]
    return ""
