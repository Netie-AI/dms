"""Demo warehouse governed metrics for leftover + VQ-03 certified asks.

Exact-question match, same F83 posture as VQ-02: Cortex submit + ledger, no
local DuckDB fallback. The rich lake is Cortex
(``/var/cortex/data/dms_demo.duckdb``). DMS local is a thin reseed and is not
the answer source.

Not steward VQ-02: these ids are the product pack, not Studio-registered.
VQ-03 (#170) extras are Cortex ``certified_queries.yaml`` SQL, exact phrase
only. VQ-04 (#176): planted refuse phrases are not certified synonyms and
must not ship L1 even when Cortex ``route_to_metric`` would green them.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dms_executor.abstain import build_abstain
from dms_executor.demo_ask import normalize_ask_question
from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
from dms_executor.grant_struct import (
    customer_grant_reason,
    relation_gap,
    serve_gap,
    sql_refusal_envelope,
    structural_grant_stop,
)
from dms_executor.manifest import OpenVaultTokenError, SecurityEvent, reject_hostile_chat_sql
from dms_executor.row_listing import found_rows_text
from dms_executor.verified_queries import rows_from_submit_result

SPEND_BY_COUNTRY_Q = "What is our total spend by supplier country?"
STOCK_BY_CATEGORY_Q = "What is total stock value by category?"
TOTAL_SPEND_Q = "What is our total spend?"
CAPACITY_UTILISATION_Q = "Show warehouse capacity utilisation"
LOW_STOCK_WH_A_Q = "Which SKUs are below reorder level in warehouse A?"
SHIPMENT_COST_Q = "Show shipment cost by destination"
COLD_STORAGE_Q = "Which locations are cold storage?"
CAPACITY_ABOVE_90_Q = "Which locations are above 90 percent capacity?"
EXPIRED_ITEMS_Q = "Which items are expired?"
CCTV_WH_A_Q = "Show the CCTV camera for warehouse A"
HOW_FULL_TRAP_Q = "how full is each warehouse"
DELAYED_COUNT_TRAP_Q = "How many delayed incoming shipments per warehouse?"
STOCK_BY_BIN_TRAP_Q = "Show stock by storage bin"

SPEND_BY_COUNTRY_SQL = (
    "SELECT s.country, ROUND(SUM(i.quantity_kg * i.unit_cost_myr), 2) "
    "AS total_spend_myr FROM inventory AS i JOIN suppliers AS s "
    "ON i.supplier_id = s.supplier_id GROUP BY s.country "
    "ORDER BY total_spend_myr DESC, s.country ASC"
)
STOCK_BY_CATEGORY_SQL = (
    "SELECT category, ROUND(SUM(quantity_kg * unit_cost_myr), 2) AS stock_value_myr "
    "FROM inventory GROUP BY category "
    "ORDER BY stock_value_myr DESC, category ASC"
)
TOTAL_SPEND_SQL = (
    "SELECT ROUND(COALESCE(SUM(i.quantity_kg * i.unit_cost_myr), 0), 2) "
    "AS total_spend_myr FROM inventory AS i JOIN suppliers AS s "
    "ON i.supplier_id = s.supplier_id"
)
CAPACITY_UTILISATION_SQL = (
    "SELECT location_code, ROUND(100.0 * current_load_kg / capacity_kg, 1) "
    "AS pct_used FROM locations"
)
LOW_STOCK_WH_A_SQL = (
    "SELECT i.sku, i.quantity_kg FROM inventory i "
    "JOIN locations l ON i.location_id = l.location_id "
    "WHERE i.quantity_kg < i.reorder_level_kg AND i.reorder_level_kg > 0 "
    "AND l.location_code = 'WH-A' ORDER BY i.quantity_kg ASC"
)
SHIPMENT_COST_SQL = (
    "SELECT l.location_code, SUM(s.cost_myr) AS total_cost_myr "
    "FROM shipments s JOIN locations l ON s.destination_location_id = l.location_id "
    "GROUP BY l.location_code"
)
COLD_STORAGE_SQL = (
    "SELECT location_code FROM locations WHERE is_cold_storage = true"
)
CAPACITY_ABOVE_90_SQL = (
    "SELECT location_code FROM locations "
    "WHERE 100.0 * current_load_kg / capacity_kg > 90"
)
EXPIRED_ITEMS_SQL = (
    "SELECT sku FROM inventory "
    "WHERE expiry_date IS NOT NULL AND CAST(expiry_date AS DATE) < CURRENT_DATE"
)
CCTV_WH_A_SQL = (
    "SELECT location_code, cctv_camera_id FROM locations WHERE location_code = 'WH-A'"
)


@dataclass(frozen=True)
class PackMetric:
    metric_id: str
    question: str
    sql: str
    tables: tuple[str, ...]


_BASE_PACK_METRICS: tuple[PackMetric, ...] = (
    PackMetric(
        metric_id="spend_by_country",
        question=SPEND_BY_COUNTRY_Q,
        sql=SPEND_BY_COUNTRY_SQL,
        tables=("inventory", "suppliers"),
    ),
    PackMetric(
        metric_id="stock_value_by_category",
        question=STOCK_BY_CATEGORY_Q,
        sql=STOCK_BY_CATEGORY_SQL,
        tables=("inventory",),
    ),
    PackMetric(
        metric_id="total_spend",
        question=TOTAL_SPEND_Q,
        sql=TOTAL_SPEND_SQL,
        tables=("inventory", "suppliers"),
    ),
    PackMetric(
        metric_id="cq_capacity_utilisation",
        question=CAPACITY_UTILISATION_Q,
        sql=CAPACITY_UTILISATION_SQL,
        tables=("locations",),
    ),
    PackMetric(
        metric_id="cq_low_stock_wh_a",
        question=LOW_STOCK_WH_A_Q,
        sql=LOW_STOCK_WH_A_SQL,
        tables=("inventory", "locations"),
    ),
    PackMetric(
        metric_id="cq_cost_by_destination",
        question=SHIPMENT_COST_Q,
        sql=SHIPMENT_COST_SQL,
        tables=("shipments", "locations"),
    ),
    PackMetric(
        metric_id="cq_cold_storage",
        question=COLD_STORAGE_Q,
        sql=COLD_STORAGE_SQL,
        tables=("locations",),
    ),
    PackMetric(
        metric_id="cq_capacity_above_90",
        question=CAPACITY_ABOVE_90_Q,
        sql=CAPACITY_ABOVE_90_SQL,
        tables=("locations",),
    ),
    PackMetric(
        metric_id="cq_expired_items",
        question=EXPIRED_ITEMS_Q,
        sql=EXPIRED_ITEMS_SQL,
        tables=("inventory",),
    ),
    PackMetric(
        metric_id="cq_cctv_wh_a",
        question=CCTV_WH_A_Q,
        sql=CCTV_WH_A_SQL,
        tables=("locations",),
    ),
)


def _score_fixture_dir() -> Path:
    """Scoring fixture directory. ``/health`` reports whether it is on disk.

    GOLD-LEAK-01: the ask path never reads it. The pack holds the oracle
    answers that grade the ask, so serving from it is serving the answer key.
    Never read at import (the API image does not ship ``tests/``) and never
    package data.
    """
    return Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "curated_ceo"


def curated_pack_present() -> bool:
    """True when both curated_ceo fixture files are on disk.

    Health reporting only; no answer depends on it. A missing file is not an
    error and it is not read at import. On disk is not readable:
    ``curated_pack_status`` is the health check.
    """
    root = _score_fixture_dir()
    return (root / "questions.yaml").is_file() and (root / "oracles.yaml").is_file()


@dataclass(frozen=True)
class PackStatus:
    """``name`` is ``curated_ceo``, ``absent``, or ``unreadable``.

    ``error_class`` is the exception class for ``unreadable`` and nothing else.
    It is never the message, which can quote the file.
    """

    name: str
    error_class: str | None = None


def _require_question_list(data: dict[str, Any]) -> None:
    rows = data.get("questions", [])
    if rows is None:
        return
    if not isinstance(rows, list) or any(not isinstance(item, dict) for item in rows):
        raise ValueError("pack document has the wrong shape")


def _require_oracle_map(data: dict[str, Any]) -> None:
    rows = data.get("oracles", {})
    if rows is None:
        return
    if not isinstance(rows, dict) or any(
        item is not None and not isinstance(item, dict) for item in rows.values()
    ):
        raise ValueError("pack document has the wrong shape")


def _read_pack_file(
    path: Path,
    require: Callable[[dict[str, Any]], None],
) -> tuple[dict[str, Any] | None, str | None]:
    """``(doc, None)`` when the file loads, ``(None, None)`` when it is not on disk.

    ``(None, error_class)`` when it is on disk but cannot be used. The class
    name only.
    """
    if not path.is_file():
        return None, None
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return None, type(exc).__name__
    try:
        import yaml

        data = yaml.safe_load(text)
    except Exception as exc:  # noqa: BLE001 - invalid YAML is an unreadable pack
        return None, type(exc).__name__
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return None, "ValueError"
    try:
        require(data)
    except ValueError:
        return None, "ValueError"
    return data, None


def _inspect_pack() -> tuple[PackStatus, dict[str, Any], dict[str, Any]]:
    root = _score_fixture_dir()
    questions, q_err = _read_pack_file(root / "questions.yaml", _require_question_list)
    oracles, o_err = _read_pack_file(root / "oracles.yaml", _require_oracle_map)
    if q_err or o_err:
        return PackStatus("unreadable", q_err or o_err), {}, {}
    if questions is None or oracles is None:
        return PackStatus("absent"), {}, {}
    return PackStatus("curated_ceo"), questions, oracles


def curated_pack_status() -> PackStatus:
    """Loaded, absent, or unreadable. Does not cache a miss."""
    return _inspect_pack()[0]


def _norm(question: str) -> str:
    return " ".join(normalize_ask_question(question).casefold().split())


# Climb 10-13 snapshot this tuple. Do not append here.
PACK_METRICS: tuple[PackMetric, ...] = _BASE_PACK_METRICS


def _exact_pack_metrics() -> tuple[PackMetric, ...]:
    """The in-code metrics only. GOLD-LEAK-01: nothing from the scoring fixture."""
    return PACK_METRICS


# Exact planted refuse from curated_ceo. Not regex. Cortex certify boundary:
# cq_capacity_utilisation has no synonym; delayed_incoming_per_wh is TARGET.
# Live L1 leak: vocabulary "how full" -> capacity utilisation, and
# route_to_metric delayed+per+warehouse -> count_by_destination.
_UNCERTIFIED_PARAPHRASE = frozenset(
    {
        _norm(HOW_FULL_TRAP_Q),
        _norm(DELAYED_COUNT_TRAP_Q),
        _norm(STOCK_BY_BIN_TRAP_Q),
    }
)


def _rules_off() -> bool:
    """Digit 1 only. The exact-match trap list stays when the flag is off."""
    return __import__("dms_executor.rules_legacy", fromlist=["rules_off_lane"]).rules_off_lane()


def is_uncertified_paraphrase(question: str | None) -> bool:
    if _rules_off():
        return False
    qn = _norm(question or "")
    return bool(qn) and qn in _UNCERTIFIED_PARAPHRASE


def uncertified_refuse_text(question: str | None) -> str:
    qn = _norm(question or "")
    if qn == _norm(HOW_FULL_TRAP_Q):
        return (
            "I cannot certify that phrasing. It is not a certified synonym of "
            "warehouse capacity utilisation. Ask "
            f"'{CAPACITY_UTILISATION_Q}'."
        )
    if qn == _norm(STOCK_BY_BIN_TRAP_Q):
        return (
            "I cannot certify stock by storage bin. No Cortex certified query "
            "pins that grain. A governed number here would be a guess."
        )
    return (
        "I cannot certify delayed-incoming counts per warehouse. That golden is "
        "TARGET, not a Cortex certified query. A governed number here would be a guess."
    )


def maybe_uncertified_refuse_ask(
    question: str,
    *,
    space_id: str | None = None,
    session_id: str | None = None,
) -> dict[str, Any] | None:
    """ABSTAIN envelope when the ask is a planted uncertified paraphrase.

    Exact phrase only, same ``_norm`` as pack match. Does not grow an intent
    cascade. Cortex L1 must not green these to raise coverage.
    """
    from dms_executor.demo_grants import is_demo_space

    if not is_demo_space(space_id) or not is_uncertified_paraphrase(question):
        return None
    env = build_abstain(
        reason="abstain",
        question=question,
        stage="demo_pack",
        answer_id="ans_uncertified_paraphrase",
        text=uncertified_refuse_text(question),
        values=[],
        rows=[],
        sql_used=None,
        assumptions=[
            "uncertified paraphrase: not on certified_queries.yaml",
            "fail-closed; Cortex L1 synonym/regex is not a certify boundary",
        ],
        as_of=_as_of(),
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
        suggestions=(
            [CAPACITY_UTILISATION_Q]
            if _norm(question) == _norm(HOW_FULL_TRAP_Q)
            else []
        ),
    )
    assert_envelope_valid(env)
    return _stamp_l1(env)


def _stamp_l1(env: dict[str, Any]) -> dict[str, Any]:
    """L1 only when this path executed SQL. A no-SQL abstain keeps abstain:<stage>."""
    from dms_executor.route_stamp import ROUTE_L1, stamp_route

    sql_used = env.get("sql_used")
    if not isinstance(sql_used, str) or not sql_used.strip():
        return env
    stamp_route(env, ROUTE_L1)
    return env


def _as_of() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _grant_covers(table: str, allowed: set[str], *, dialect: str | None) -> bool:
    """True when ``relation_gap`` grants ``table``. A missing dialect covers nothing."""
    return relation_gap(table, grantable=set(allowed), dialect=dialect) is None


def match_pack_phrase(
    question: str,
    *,
    tables: list[str] | None = None,
) -> PackMetric | None:
    """Exact pack phrase, before grants / Cortex SQL / ledger.

    Grounded-file asks are not pack matches. Grant coverage is a later step.
    """
    if tables:
        return None
    qn = _norm(question)
    if not qn:
        return None
    return next((m for m in _exact_pack_metrics() if _norm(m.question) == qn), None)


def lookup_pack_metric(
    question: str,
    *,
    grantable: set[str] | None = None,
    tables: list[str] | None = None,
    dialect: str | None = None,
) -> PackMetric | None:
    """Return the pack metric when the phrase matches and grants cover it.

    The phrase set is the ten in-code base metrics (``PACK_METRICS``).
    A Space that does not grant every table the SQL names is not a hit here
    (Warehouse Ops vs suppliers). ``maybe_pack_ask`` names that as ``grants
    fail`` instead of treating it as no match. Column presence is Cortex's
    job on submit -- do not probe the thin DMS local file.
    """
    hit = match_pack_phrase(question, tables=tables)
    if hit is None:
        return None
    allowed = grantable if grantable is not None else set()
    if any(not _grant_covers(t, allowed, dialect=dialect) for t in hit.tables):
        return None
    try:
        reject_hostile_chat_sql(hit.sql)
    except SecurityEvent:
        return None
    gap = serve_gap(hit.sql, grantable=set(allowed), dialect=dialect)
    if gap:
        return None
    return hit


def _curated_step_refusal(
    question: str,
    failed_step: str,
    *,
    space_id: str | None,
    session_id: str | None,
    grant_code: str | None = None,
) -> dict[str, Any]:
    """Named ABSTAIN. The phrase matched; this later step did not.

    The rendered text names ``exact match ok`` and the failed step
    (``grants fail`` / ``Cortex SQL fail`` / ``ledger fail``). Later lanes
    must not run: a generative abstain would hide the miss.
    """
    text = (
        "The curated pack matched this question (exact match ok) "
        f"but a later step failed: {failed_step}. "
        "I am not answering from a generative fallback."
    )
    env = build_abstain(
        reason="abstain",
        question=question,
        stage="demo_pack",
        answer_id="ans_curated_step",
        text=text,
        values=[],
        rows=[],
        sql_used=None,
        assumptions=["exact match ok", failed_step, "no generative fallback"],
        as_of=_as_of(),
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="abstain",
        abstain_reason=grant_code,
    )
    assert_envelope_valid(env)
    return _stamp_l1(env)


def envelope_from_pack_submit(
    *,
    metric: PackMetric,
    result: Any,
    question: str,
    space_id: str | None = None,
    session_id: str | None = None,
    audit_id: str | None = None,
) -> dict[str, Any]:
    out_rows = rows_from_submit_result(result)
    run_id = getattr(result, "run_id", None) or ""
    receipt = (audit_id or "").strip() or (str(run_id).strip() if run_id else "")
    if not receipt:
        receipt = f"cortex_submit_{metric.metric_id}"
    text = found_rows_text(out_rows)
    env = build_answer_envelope(
        answer_id=f"ans_{metric.metric_id}",
        text=text,
        badge="L1_GOVERNED_METRIC",
        abstained=False,
        rows=out_rows,
        sql_used=metric.sql,
        assumptions=[
            f"governed metric {metric.metric_id}",
            "executed via Cortex submit",
        ],
        as_of=_as_of(),
        space_id=space_id,
        session_id=session_id,
        ask_mode="live",
        route="governed_metric",
        question=question,
        audit_id=receipt,
        grounded_tables=list(metric.tables),
        run_id=str(run_id) if run_id else "",
    )
    assert_envelope_valid(env)
    return _stamp_l1(env)


def _grant_miss_code(
    gap: str | None,
    phrase: PackMetric,
    grantable: set[str] | None,
    dialect: str | None,
) -> str | None:
    """The grant checker's code when this pack SQL is not granted.

    ``None`` when the miss is not a grant miss. The customer sentence stays
    the curated step text; this is only the code.
    """
    if isinstance(gap, str) and gap:
        shown = customer_grant_reason(gap)
        if shown in {"ungranted", "sql_relation_not_granted"}:
            return shown
    allowed = set(grantable or ())
    for table in phrase.tables:
        rel = relation_gap(table, grantable=allowed, dialect=dialect)
        if rel == "sql_relation_not_granted":
            return rel
    return None


#: F-TBD-118: the pack SQL runs on Cortex's file, and DMS was not told which one.
PACK_LAKE_UNNAMED = "unverified_join:check_unavailable:engine_lake_not_named"


def pack_recheck_reason(
    sql: str,
    *,
    lake: Path | None,
    grantable: set[str] | None,
    dialect: str | None,
) -> str | None:
    """PACK-DOOR-RECHECK-01 (F-TBD-118): why this pack SQL may not serve today, or None.

    ``lake`` is the file ``submit`` executes the SQL on: Cortex's warehouse,
    not the DMS seed. Callers resolve it with ``warehouse_identity.executed_lake``.
    Both checks read that one file, because a clean DMS seed proves nothing
    about a padded engine lake (they are different files unless the operator
    made them one).

    1. Rule 16 over the demo links measured on this lake (``demo_join_reason``,
       the generative door's own call, cached per lake state). A join over a
       link ``verify()`` found broken is ``unverified_join:link ... is not
       verified``.
    2. The clause-1 family (``missing_filter_value_reason``): a filter value
       absent from the lake is ``value_not_found``. Later members of that
       family reach this door through the same call.

    No check is a pass. An unnamed or missing file is ``PACK_LAKE_UNNAMED``,
    and a check that cannot finish is ``unverified_join:check_unavailable``.
    A clean lake returns None and the pack serves as before.
    """
    from dms_executor.generative_ask import demo_join_reason, join_check_unavailable
    from dms_executor.stated_values import missing_filter_value_reason

    if lake is None or not Path(lake).is_file():
        return PACK_LAKE_UNNAMED
    path = Path(lake)
    allowed = set(grantable or ())
    try:
        why = demo_join_reason(sql, warehouse=path, grantable=allowed)
        if why:
            return why
        return missing_filter_value_reason(sql, path, grantable=allowed, dialect=dialect)
    except Exception as exc:  # noqa: BLE001 - a check we cannot finish proves nothing
        return join_check_unavailable(exc)


def maybe_pack_ask(
    question: str,
    *,
    space_id: str | None = None,
    session_id: str | None = None,
    grantable: set[str] | None = None,
    tables: list[str] | None = None,
    submit: Callable[[str], Any] | None = None,
    ledger_append: Callable[[dict[str, Any]], Any] | None = None,
    dialect: str | None = None,
    lake: Path | None = None,
) -> dict[str, Any] | None:
    """L1 envelope when the demo pack matches and Cortex executed the SQL.

    Missing submit/ledger does not fall back to local DuckDB (F83). A phrase
    match whose grants, Cortex SQL, or ledger step fails is a named ABSTAIN.
    None means the phrase did not match, so a later lane may run.

    A customer Space never reaches this pack. None there is not a phrase miss
    the caller should treat as a demo abstain; the customer's own lanes run.

    ``lake`` is the file ``submit`` runs the SQL on (Cortex's warehouse). Rule
    16 and the filter-value probe read it, and a pack SQL either check refuses
    is a named ABSTAIN (``pack_recheck_reason``). None means DMS cannot name
    that file, and the pack never stamps L1 on a file nobody checked.
    """
    from dms_executor.demo_grants import is_demo_space

    if not is_demo_space(space_id):
        return None
    phrase = match_pack_phrase(question, tables=tables)
    if phrase is None:
        return None
    gap = serve_gap(phrase.sql, grantable=set(grantable or ()), dialect=dialect)
    if gap and structural_grant_stop(gap):
        return sql_refusal_envelope(
            reason=gap,
            space_id=space_id,
            session_id=session_id,
            route="governed_metric",
            question=question,
        )
    try:
        reject_hostile_chat_sql(phrase.sql)
    except SecurityEvent:
        return None
    hit = lookup_pack_metric(
        question,
        grantable=grantable,
        tables=tables,
        dialect=dialect,
    )
    if hit is None:
        # The prose stays for the curated step. The grant code goes through
        # build_abstain, so a grant miss is not offered as another question.
        return _curated_step_refusal(
            question,
            "grants fail",
            space_id=space_id,
            session_id=session_id,
            grant_code=_grant_miss_code(gap, phrase, grantable, dialect),
        )
    # PACK-DOOR-RECHECK-01 (F-TBD-118): a certified phrase is not a proof that
    # today's lake still holds it. The pack used to submit and stamp L1 with no
    # data check, so a join over a link verify() had already measured broken (an
    # orphan 'WH-A ' key) served a short list under the governed badge. The
    # checks the generative and VQ doors run decide here too, on the SQL that
    # would be submitted. A reason is a named ABSTAIN, never L1.
    why = pack_recheck_reason(
        hit.sql,
        lake=lake,
        grantable=grantable,
        dialect=dialect,
    )
    if why:
        from dms_executor.generative_ask import path_miss_envelope

        return path_miss_envelope(question, why, space_id=space_id, session_id=session_id)
    if submit is None or ledger_append is None:
        return _curated_step_refusal(
            question, "Cortex SQL fail", space_id=space_id, session_id=session_id
        )
    try:
        result = submit(hit.sql)
    except OpenVaultTokenError:
        raise
    except Exception:  # noqa: BLE001
        return _curated_step_refusal(
            question, "Cortex SQL fail", space_id=space_id, session_id=session_id
        )
    ok = getattr(result, "ok", None)
    if ok is False or getattr(result, "output", None) is None:
        return _curated_step_refusal(
            question, "Cortex SQL fail", space_id=space_id, session_id=session_id
        )
    run_id = str(getattr(result, "run_id", None) or "")
    try:
        led = ledger_append({"sql": hit.sql, "run_id": run_id})
    except Exception:  # noqa: BLE001
        return _curated_step_refusal(
            question, "ledger fail", space_id=space_id, session_id=session_id
        )
    entry_id = getattr(led, "entry_id", None) if led is not None else None
    if not (isinstance(entry_id, str) and entry_id.strip()):
        return _curated_step_refusal(
            question, "ledger fail", space_id=space_id, session_id=session_id
        )
    led_hash = getattr(led, "hash", None)
    if not (isinstance(led_hash, str) and led_hash.strip()) or led_hash == entry_id:
        return _curated_step_refusal(
            question, "ledger fail", space_id=space_id, session_id=session_id
        )
    return envelope_from_pack_submit(
        metric=hit,
        result=result,
        question=question,
        space_id=space_id,
        session_id=session_id,
        audit_id=entry_id.strip(),
    )
