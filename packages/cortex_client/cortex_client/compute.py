"""Off-contract Cortex compute helper — Insights generate, then leftover /dms/query.

Contract 1.2.0 has ask/submit/ledger only. This module is not a planner.
``POST /dms/query`` ignores ``mode`` and ``ontology`` on Cortex origin/main
(CortexOS/api/dms_query.py; KB F-0055) and does not return a typed
``query_plan.measure``. A 200 is the engine's own /dms/query answer, not a
FreeRoute generate+validate plan built from the context DMS sent.

``POST /v1/insights`` ``generate=true`` is Cortex Insights (OpenVault keys stay
in Cortex). It may REFUSE when unarmed; it is not a Cortex-internal
generate+validate path that always emits a typed plan.

Ask lanes call ``compute_insights`` (generate + ontology ranking + one ranked
retry). They never POST ``/dms/query``. ``compute_query`` still exists for
CONTRACT-FAKE-01. DMS never invents provider keys and never puts secrets in
the body.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any

import httpx
from dms_core.pii import NAME_MASK_KEY, fail_closed_mask_payload

from cortex_client.ask_clock import (
    current_clock,
    deadline_adaptive_enabled,
    deadline_already_passed,
    give_up,
    http_timeout,
    model_leg_budget_s,
    model_slot,
    note_generate_leg,
    note_prompt_body,
    note_rate_limit_retry,
    register_inflight,
    scale_budget_left_s,
    unregister_inflight,
)
from cortex_client.insights import (
    INSIGHTS_FAIL_BEARER_INSECURE_TRANSPORT,
    INSIGHTS_FAIL_BEARER_MISSING,
    INSIGHTS_PATH,
    SCHEMA_CONTEXT_FIELD,
    apply_schema_context,
    generate_bearer_refuse,
    without_route_fields,
)

# Explicit generate-POST count for the answer in this context. Not usage
# and not a clock. ponytail: one token per context; a thread that does not
# copy_context shares it. Upgrade: stamp the int on the generate payload.
_answer_model_calls: ContextVar[int] = ContextVar("dms_answer_model_calls", default=0)


def begin_answer_model_calls() -> None:
    """Start one answer at zero."""
    _answer_model_calls.set(0)


def note_model_call() -> None:
    """One generate POST is about to leave this client."""
    _answer_model_calls.set(_answer_model_calls.get() + 1)


def recorded_model_calls() -> int:
    """The counter for the current answer. Zero until ``note_model_call``."""
    return _answer_model_calls.get()


COMPUTE_PATH = "/dms/query"
ONTOLOGY_MODE = "ontology_plan"
PLAN_SOURCES = frozenset({"ontology_plan", "bind_plan", "other"})
PLAN_ORIGIN_GENERATE_SQL = "generate_sql"
PLAN_ORIGIN_ONTOLOGY_RANKING = "ontology_ranking"
#: DMS's own multi-grain compile (where-paths + importance). Served in place of
#: any generate SQL, so it never carries the generate origin or a served model.
PLAN_ORIGIN_ONTOLOGY_COMPILE = "ontology_compile"
PLAN_ORIGINS = frozenset(
    {PLAN_ORIGIN_GENERATE_SQL, PLAN_ORIGIN_ONTOLOGY_RANKING, PLAN_ORIGIN_ONTOLOGY_COMPILE}
)
INSIGHTS_REACHED = "insights_reached"
INSIGHTS_STATUSES = frozenset({"CERTIFIED", "ABSTAIN", "REFUSE"})
#: Product-lane Insights bound. Not CortexClient's 120s contract timeout and
#: not the pre-GEN-03 45s /dms/query stall. One httpx timeout for the Client,
#: applied to each leg (generate, ontology GET, retry). Default when
#: ``INSIGHTS_TIMEOUT_ENV`` is unset.
INSIGHTS_ASK_TIMEOUT_SECONDS = 8.0
INSIGHTS_TIMEOUT_ENV = "DMS_INSIGHTS_TIMEOUT_S"
#: Config cannot raise the ask-lane bound past this.
INSIGHTS_ASK_TIMEOUT_CEILING_SECONDS = 60.0
#: DMS->Cortex generate POSTs one ask may send, retries included. Not a
#: provider/model call count: Cortex makes its own calls inside one generate.
#: Two is generate + one ranked retry, the most an ask sent before the cap.
INSIGHTS_CALL_CAP_ENV = "DMS_INSIGHTS_CALL_CAP"
INSIGHTS_CALL_CAP_DEFAULT = 2
INSIGHTS_CALL_CAP_CEILING = 4
#: STAGE-DEADLINE-01. Off unless the digit 1. On, while the ask has a live
#: deadline to stop on (``DMS_SCALE_BUDGET=1``), the deadline is the stop
#: instead of a call count: ``insights_call_cap`` is its ceiling and a model
#: leg starts only with ``STAGE_MIN_LEG_S`` left. Call budget per item, all
#: inside that ceiling and the deadline:
#:   generate              1 per reading (compute_insights)
#:   ranked retry          1 (pre-loop path, _run_insights_legs)
#:   extract-loop retries  share AskCallBudget (sql_loop.MAX_SQL_RETRIES)
#:   reconfirm suggestion  1 (reconfirm.complete_with_model)
#:   client.complete       1 (client.py), same counter
#: Off, or no deadline: the count cap above, unchanged. No cost budget yet:
#: DMS has no per-call USD until the COST-STAMP baseline lands.
STAGE_BUDGET_ENV = "DMS_STAGE_BUDGET"
STAGE_MIN_LEG_S = 1.0
#: Ontology-ranked compile as the generate-path answer. Default off.
LANE_ONTOLOGY_RANKED_ENV = "DMS_LANE_ONTOLOGY_RANKED"
#: Extract SQL loop (retry on a database error or a checker flag). Default off.
CLOOP_B_ENV = "DMS_CLOOP_B"
#: SCHEMA-RETRY-01. Off, a database error retries with the typed code only.
SCHEMA_RETRY_ENV = "DMS_SCHEMA_RETRY"
_REPAIR_LINE = "Fix only the identifier and kind named in repair_hint."
_LANE_ON = frozenset({"1", "true", "yes", "on"})
INSIGHTS_FAIL_UNARMED = "insights_unarmed"
INSIGHTS_FAIL_REFUSED = "insights_refused"
INSIGHTS_FAIL_UNAUTHORIZED = "insights_unauthorized"
INSIGHTS_FAIL_TIMEOUT = "insights_timeout"
INSIGHTS_FAIL_CALL_CAP = "insights_call_cap"
INSIGHTS_FAIL_EMPTY = "insights_no_sql_no_ranking"
#: Generate HTTP 4xx/5xx or a validation body. Not a missing model key.
#: The ontology rule builder must not compile a served answer from this.
INSIGHTS_FAIL_AI_ERROR = "insights_ai_error"
#: GEN-01 ontology rule builder after an AI-call error. Default off.
#: Slated for retirement: leave it off once the ladder covers those shapes.
GEN01_RULES_ENV = "DMS_GEN01_RULES"
#: ``insights_timeout:<leg>`` names the call that timed out.
INSIGHTS_TIMEOUT_LEGS = ("generate", "ontology", "retry")
#: Budget stops: ``insights_timeout:<leg>`` and ``insights_call_cap:<n>``.
_BUDGET_PREFIXES = (f"{INSIGHTS_FAIL_TIMEOUT}:", f"{INSIGHTS_FAIL_CALL_CAP}:")
#: DMS-OV-WAIT-01 (dms#692): the generate post was busy (429, or a parked 503
#: that names a wait). ``ov_busy:<seconds>`` when the answer named a wait.
#: Same code as ``dms_core.ov_chat.CODE_BUSY``. Not an AI error, not unreachable.
INSIGHTS_FAIL_BUSY = "ov_busy"
_BUSY_PREFIX = f"{INSIGHTS_FAIL_BUSY}:"
INSIGHTS_FAIL_REASONS = frozenset(
    {
        INSIGHTS_FAIL_UNARMED,
        INSIGHTS_FAIL_REFUSED,
        INSIGHTS_FAIL_UNAUTHORIZED,
        INSIGHTS_FAIL_TIMEOUT,
        INSIGHTS_FAIL_EMPTY,
        INSIGHTS_FAIL_AI_ERROR,
        INSIGHTS_FAIL_BUSY,
        INSIGHTS_FAIL_BEARER_MISSING,
        INSIGHTS_FAIL_BEARER_INSECURE_TRANSPORT,
    }
)
_HTTP_STATUS_KEY = "_insights_http_status"
_log = logging.getLogger(__name__)


def _env_positive(
    env: Mapping[str, str] | None, name: str, default: float, ceiling: float
) -> float:
    """Positive number from ``env[name]``, clamped to ``ceiling``. Unset -> default."""
    src = os.environ if env is None else env
    raw = str(src.get(name) or "").strip()
    if not raw:
        if name in src:
            _log.warning("%s: requested '' is empty; effective %s", name, default)
        return default
    try:
        val = float(raw)
    except ValueError:
        val = math.nan
    # float() accepts 'nan' and 'inf'; isfinite rejects them.
    if not math.isfinite(val) or val <= 0:
        _log.warning("%s: requested %r is not a positive number; effective %s",
                     name, raw, default)
        return default
    if val > ceiling:
        _log.warning("%s: requested %s is above the ceiling; effective %s",
                     name, raw, ceiling)
        return ceiling
    return val


def insights_timeout_s(env: Mapping[str, str] | None = None) -> float:
    """``DMS_INSIGHTS_TIMEOUT_S``: 8.0 when unset or invalid, at most 60."""
    return _env_positive(
        env, INSIGHTS_TIMEOUT_ENV, INSIGHTS_ASK_TIMEOUT_SECONDS,
        INSIGHTS_ASK_TIMEOUT_CEILING_SECONDS,
    )


def log_effective_insights_timeout(env: Mapping[str, str] | None = None) -> float:
    """Log the timeout the process will use. Does not change the 8s default."""
    seconds = insights_timeout_s(env)
    _log.info("%s effective %s", INSIGHTS_TIMEOUT_ENV, seconds)
    return seconds


def _flag_on(env: Mapping[str, str] | None, name: str) -> bool:
    src = os.environ if env is None else env
    raw = str(src.get(name) or "").strip().lower()
    return raw in _LANE_ON


def ontology_ranked_lane_enabled(env: Mapping[str, str] | None = None) -> bool:
    """``DMS_LANE_ONTOLOGY_RANKED``: off unless set to a true token.

    Off, a question that reached generate is not answered by the ontology
    ranked fallback. The cap ceiling is unchanged. With ``DMS_CLOOP_B`` also
    off, the pre-loop ranking path still runs.
    """
    return _flag_on(env, LANE_ONTOLOGY_RANKED_ENV)


def gen01_rules_enabled(env: Mapping[str, str] | None = None) -> bool:
    """``DMS_GEN01_RULES``: off unless set to a true token.

    Off, an AI-call error is not compiled by the GEN-01 rule builder.
    The builder is slated for retirement. Turn it on only until the
    ladder covers the shapes it used to serve.
    """
    return _flag_on(env, GEN01_RULES_ENV)


def schema_retry_enabled(env: Mapping[str, str] | None = None) -> bool:
    """``DMS_SCHEMA_RETRY``: off unless set to a true token.

    Off, explain and execution failures retry with the typed code only.
    On, those failures climb repair hint, schema slice, then the escalate role.
    """
    return _flag_on(env, SCHEMA_RETRY_ENV)


def cloop_b_enabled(env: Mapping[str, str] | None = None) -> bool:
    """``DMS_CLOOP_B``: off unless set to a true token.

    Off, the extract SQL loop does not run and the ask follows the pre-loop
    path. On, model SQL runs on the extract when the ontology lane is off.
    """
    return _flag_on(env, CLOOP_B_ENV)


def stage_budget_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True only when ``DMS_STAGE_BUDGET`` is the digit 1. Unset is off."""
    src = os.environ if env is None else env
    return str(src.get(STAGE_BUDGET_ENV) or "").strip() == "1"


def stage_budget_active() -> bool:
    """``DMS_STAGE_BUDGET`` is on and this ask has a deadline to stop on.

    The deadline comes from ``DMS_SCALE_BUDGET`` (``scale_budget_left_s``).
    Without it the flag changes nothing: a count is the only stop there is.
    """
    return stage_budget_enabled() and scale_budget_left_s() is not None


def _leg_budget_spent(left: float | None) -> bool:
    """No time for another model leg. Stage budget: less than the minimum slice."""
    if left is None:
        return False
    if left <= 0:
        return True
    return stage_budget_active() and left < STAGE_MIN_LEG_S


def insights_call_cap(env: Mapping[str, str] | None = None) -> int:
    """``DMS_INSIGHTS_CALL_CAP``: 2 when unset or not a whole number, at most 4.

    No off value. A raised timeout never lifts it. ``DMS_STAGE_BUDGET`` with a
    live ask deadline returns the ceiling: the deadline is the stop then. An
    explicit ``env`` mapping reads the count only.
    """
    if env is None and stage_budget_active():
        return INSIGHTS_CALL_CAP_CEILING
    val = _env_positive(
        env, INSIGHTS_CALL_CAP_ENV, INSIGHTS_CALL_CAP_DEFAULT, INSIGHTS_CALL_CAP_CEILING
    )
    if val != int(val) or val < 1:
        _log.warning("%s: requested %s is not a whole number >= 1; effective %s",
                     INSIGHTS_CALL_CAP_ENV, val, INSIGHTS_CALL_CAP_DEFAULT)
        return INSIGHTS_CALL_CAP_DEFAULT
    return int(val)


def insights_timeout_env_set(env: Mapping[str, str] | None = None) -> bool:
    """True when ``DMS_INSIGHTS_TIMEOUT_S`` is set. Unset keeps the bare reason."""
    src = os.environ if env is None else env
    return bool(str(src.get(INSIGHTS_TIMEOUT_ENV) or "").strip())


def insights_budget_stop(payload: dict[str, Any] | None) -> str | None:
    """``insights_timeout:<leg>`` / ``insights_call_cap:<n>`` on the payload, or None.

    The bare ``insights_timeout`` (env unset) is not one: it keeps the
    pre-budget ask path unchanged.
    """
    reason = insights_fail_reason(payload)
    return reason if reason and reason.startswith(_BUDGET_PREFIXES) else None


class _BudgetStop(Exception):
    """A leg timed out or the call cap would be passed. Carries the legs so far."""

    def __init__(self, reason: str, legs: list[dict[str, Any]]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.legs = legs


# FreeRoute pick stays in Cortex/OpenVault. Hint only; no provider ids or tokens.
FREEROUTE_PREFERENCE = "free+normal"
_SELECT_SQL = re.compile(r"(?is)^\s*(with|select)\b")
_TOP_FROM_ID = re.compile(r"(?:^|_)top(\d+)(?:_|$)", re.I)
_PACK_DIM: tuple[tuple[str, str, str], ...] = (
    ("by_category", "product", "category"),
    ("by_destination", "location", "location_code"),
    ("by_country", "supplier", "country"),
    ("by_sku", "product", "sku"),
    ("by_location", "location", "location_code"),
    ("sales_top", "product", "sku"),
    ("cold_storage", "location", "location_code"),
    ("expired", "product", "sku"),
    ("chemicals", "product", "sku"),
    ("cctv", "location", "cctv_camera_id"),
    ("supplier_rank", "supplier", "supplier_id"),
    ("low_stock", "product", "sku"),
    ("audit_overdue", "supplier", "supplier_id"),
)
_RANK_STOP = frozenset(
    {
        "the",
        "a",
        "an",
        "of",
        "by",
        "cq",
        "per",
        "and",
        "or",
        "to",
        "for",
        "in",
        "on",
        "our",
        "we",
        "is",
        "are",
        "id",
        "wh",
        "do",
        "have",
        "how",
        "many",
        "what",
        "which",
        "show",
        "list",
    }
)


def attach_compute_plan_source(payload: dict[str, Any]) -> dict[str, Any]:
    """Copy Cortex route telemetry onto ``plan_source``.

    Prefer an explicit ``plan_source`` or ``mode`` from the engine. A typed
    ``query_plan`` or Insights ``query_sql`` with neither is labeled
    ``ontology_plan`` because this client requested that mode.

    ponytail: Cortex-internal keyword bind that omits mode/plan_source still
    labels ontology_plan when a typed plan is present. Upgrade: Cortex emits
    plan_source on Insights generate and /dms/query.
    """
    out = dict(payload)
    existing = str(out.get("plan_source") or "").strip().lower()
    if existing in PLAN_SOURCES:
        out["plan_source"] = existing
        return out
    mode = str(out.get("mode") or "").strip().lower()
    if mode in PLAN_SOURCES:
        out["plan_source"] = mode
        return out
    plan = out.get("query_plan")
    if isinstance(plan, dict) and str(plan.get("measure") or "").strip():
        out["plan_source"] = ONTOLOGY_MODE
        return out
    if str(out.get("query_sql") or "").strip():
        out["plan_source"] = ONTOLOGY_MODE
    return out


def _measure_plan(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict) and str(raw.get("measure") or "").strip():
        return raw
    return None


def typed_query_plan(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Measure-bearing plan from Cortex. Nested Insights ``generative`` is ok."""
    got = _measure_plan(payload.get("query_plan"))
    if got is not None:
        return got
    gen = payload.get("generative")
    if isinstance(gen, dict):
        got = _measure_plan(gen.get("query_plan")) or _measure_plan(gen.get("plan"))
        if got is not None:
            return got
        climb = gen.get("climb")
        if isinstance(climb, dict):
            got = _measure_plan(climb.get("query_plan")) or _measure_plan(
                climb.get("plan")
            )
            if got is not None:
                return got
    climb = payload.get("climb")
    if isinstance(climb, dict):
        return _measure_plan(climb.get("query_plan")) or _measure_plan(climb.get("plan"))
    return None


def insights_query_sql(payload: dict[str, Any]) -> str | None:
    """SELECT/WITH from Insights generate. Ignore warehouse ``sql_used`` alone.

    ``POST /dms/query`` sql_used is often keyword Q&A, not ontology_plan. Only
    Insights ``generative.sql`` that Cortex marked ok/valid (or sql_used on that
    same generate envelope) counts as Cortex AI SQL. Refused generate SQL is not.
    """
    raw_gen = payload.get("generative")
    gen: dict[str, Any] = raw_gen if isinstance(raw_gen, dict) else {}
    if gen.get("ok") is False and gen.get("valid") is not True:
        return None
    candidates: tuple[Any, ...] = (gen.get("sql"),)
    if payload.get("phase") == "generate" or gen:
        candidates = (gen.get("sql"), payload.get("sql_used"), payload.get("sql"))
    for cand in candidates:
        sql = str(cand or "").strip()
        if sql and _SELECT_SQL.match(sql):
            return sql
    return None


def insights_was_reached(payload: dict[str, Any] | None) -> bool:
    """True when Cortex Insights answered (including unarmed/401 REFUSE)."""
    if not isinstance(payload, dict):
        return False
    if payload.get(INSIGHTS_REACHED) is True:
        return True
    if str(payload.get("phase") or "") in {"generate", "ontology", "ask"}:
        return True
    if isinstance(payload.get("generative"), dict):
        return True
    return str(payload.get("status") or "").upper() in INSIGHTS_STATUSES


def ranked_measure_tokens(name: str) -> set[str]:
    """Stem tokens for Cortex pack id <-> DMS measure resolve. Not embeddings."""
    out: set[str] = set()
    blob = re.sub(r"([a-z])(\d)", r"\1 \2", (name or "").lower().replace("_", " "))
    for raw in re.findall(r"[a-z0-9]+", blob):
        if raw in _RANK_STOP or len(raw) < 2:
            continue
        out.add(raw)
        if len(raw) > 3 and raw.endswith("s"):
            out.add(raw[:-1])
    # Certified VQ-01 typo synonym of category (cq_top3_category_sales).
    # Without this, overlay ties sales_top5 vs top3_category on
    # "top 3 categoty sales" (top+sales only).
    if "categoty" in out:
        out.add("category")
    # Cortex metrics.yaml parent-SQL of stock_value_by_category uses
    # "inventory worth" / "worth per category", not the literal "stock value".
    if "worth" in out:
        out.add("value")
    return out


def resolve_ranked_measure(
    metric_id: str,
    allowed_measures: set[str] | None = None,
    *,
    aliases: dict[str, str] | None = None,
    specs: dict[str, str] | None = None,
    prefer: str | None = None,
) -> str | None:
    """Map a Cortex ranked pack id onto one DMS ontology measure.

    Same-intent only: exact id, ``cq_`` strip, spine alias, or >=2 token
    overlap on name+description. Do not skip a Cortex-only top id
    (stock_value_by_category) to a weaker unrelated id (sku_count).
    ``prefer`` is the question-locked measure; a different resolve abstains.
    """
    mid = str(metric_id or "").strip()
    if not mid:
        return None
    allowed = {str(m) for m in (allowed_measures or ()) if str(m).strip()}
    keys = [mid]
    if mid.lower().startswith("cq_"):
        keys.append(mid[3:])
    alias_map = {
        str(k).strip(): str(v).strip()
        for k, v in (aliases or {}).items()
        if str(k).strip() and str(v).strip()
    }
    lock = str(prefer or "").strip()
    if lock and allowed and lock not in allowed:
        lock = ""
    if not allowed:
        return lock or mid
    resolved: str | None = None
    for key in keys:
        mapped = alias_map.get(key)
        if mapped and mapped in allowed:
            resolved = mapped
            break
        if key in allowed:
            resolved = key
            break
    if resolved is None:
        toks = ranked_measure_tokens(mid)
        scored: list[tuple[int, str]] = []
        for name in sorted(allowed):
            blob = name + " " + str((specs or {}).get(name) or "")
            sc = len(toks & ranked_measure_tokens(blob))
            if sc >= 2:
                scored.append((sc, name))
        scored.sort(key=lambda row: (-row[0], row[1]))
        if len(scored) == 1 or (
            len(scored) > 1 and scored[0][0] > scored[1][0]
        ):
            resolved = scored[0][1]
    if lock:
        if resolved == lock:
            return lock
        if len(ranked_measure_tokens(mid) & ranked_measure_tokens(lock)) >= 1:
            return lock
        return None
    return resolved


def first_ranked_metric_id(payload: dict[str, Any] | None) -> str | None:
    """First Cortex Insights ranked pack metric id, or None."""
    if not isinstance(payload, dict):
        return None
    onto = payload.get("ontology")
    if not isinstance(onto, dict):
        return None
    for row in onto.get("metrics") or []:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "").strip()
        if mid:
            return mid
    return None


def pack_id_shape(metric_id: str) -> dict[str, Any]:
    """Group/limit/keep_gt encoded in a Cortex pack metric id. No SQL."""
    mid = str(metric_id or "").strip().lower()
    if mid.startswith("cq_"):
        mid = mid[3:]
    group_by: list[list[str]] = []
    for needle, obj, col in _PACK_DIM:
        if needle in mid:
            group_by = [[obj, col]]
            break
    if not group_by:
        toks = set(re.findall(r"[a-z0-9]+", mid.replace("_", " ")))
        if "category" in toks or "categoty" in toks:
            group_by = [["product", "category"]]
        elif "destination" in toks:
            group_by = [["location", "location_code"]]
        elif "country" in toks:
            group_by = [["supplier", "country"]]
    out: dict[str, Any] = {"group_by": group_by}
    top = _TOP_FROM_ID.search(mid)
    if top:
        out["limit"] = int(top.group(1))
    if "above_90" in mid or "above90" in mid:
        out["keep_gt"] = 90.0
    if "audit_overdue" in mid:
        # COUNT FILTER is 0 for on-time audits; drop those rows.
        out["keep_gt"] = 0.0
    return out


def overlay_pack_id_from_question(
    question: str | None,
    *,
    prefer: str | None,
    aliases: dict[str, str] | None,
    allowed: set[str] | None = None,
    specs: dict[str, str] | None = None,
) -> str | None:
    """Cortex pack id when YAML ranking exhausted the prefer lock.

    Prefer lock required. Alias dest must equal that lock. Score the pack-id
    tokens, or dest name+spec when the id is opaque (``low_stock_wh_a`` vs
    "below reorder"). Pack ids are Cortex catalog names on the spine, not a
    local ``bind_plan``. Do not call this after a Cortex-only overlapping abort.
    """
    lock = str(prefer or "").strip()
    q = str(question or "").strip()
    if not lock or not q:
        return None
    allowed_m = {str(m) for m in (allowed or ()) if str(m).strip()}
    if allowed_m and lock not in allowed_m:
        return None
    qtoks = ranked_measure_tokens(q)
    if not qtoks:
        return None
    dest_blob = lock + " " + str((specs or {}).get(lock) or "")
    dest_sc = len(qtoks & ranked_measure_tokens(dest_blob))
    scored: list[tuple[int, int, str]] = []
    for key, dest in (aliases or {}).items():
        src = str(key or "").strip()
        dst = str(dest or "").strip()
        if not src or dst != lock:
            continue
        if allowed_m and dst not in allowed_m:
            continue
        key_sc = len(qtoks & ranked_measure_tokens(src))
        if key_sc < 1 and dest_sc < 2:
            continue
        scored.append((key_sc, dest_sc, src))
    if not scored:
        return None
    scored.sort(key=lambda row: (-row[0], -row[1], row[2]))
    return scored[0][2]


def ranking_is_noise(
    metric_id: str,
    *,
    question: str | None = None,
    prefer: str | None = None,
) -> bool:
    """Walk past this Cortex id. False = abort (intended metric, missing on DMS).

    No prefer: walk only when the id shares no content tokens with the ask.
    With a question-locked measure: walk ids that do not overlap that lock,
    even if they share a question token (sku_count on a revenue/SKU-list ask).
    """
    mid_toks = ranked_measure_tokens(metric_id)
    lock = str(prefer or "").strip()
    if lock:
        return not bool(mid_toks & ranked_measure_tokens(lock))
    qtoks = ranked_measure_tokens(question or "")
    if not qtoks:
        return False
    return not bool(mid_toks & qtoks)


def generate_retry_eligible(payload: dict[str, Any] | None) -> bool:
    """True when FreeRoute generate ran but emitted no SQL/plan, and ranking exists.

    UNARMED / 401 generate cannot emit SQL on a second shot — skip the retry.
    """
    if not isinstance(payload, dict):
        return False
    if insights_query_sql(payload) or typed_query_plan(payload):
        return False
    if not _has_ranked_metrics(payload):
        return False
    gen = payload.get("generative")
    gen_d = gen if isinstance(gen, dict) else {}
    climb = gen_d.get("climb") if gen_d else None
    climb_d = climb if isinstance(climb, dict) else {}
    final = str(climb_d.get("final") or "").upper()
    if final in {"UNARMED", "NO_KEY", "REFUSED_AUTH"}:
        return False
    if str(payload.get("status") or "").upper() == "REFUSE" and not gen_d:
        return False
    return bool(gen_d) or str(payload.get("phase") or "") == "generate"


def query_plan_from_insights_ranking(
    payload: dict[str, Any] | None,
    allowed_measures: set[str] | None = None,
    *,
    aliases: dict[str, str] | None = None,
    specs: dict[str, str] | None = None,
    prefer: str | None = None,
    question: str | None = None,
) -> dict[str, Any] | None:
    """Typed plan from Cortex Insights metric ranking.

    Default (no question): top id only. A Cortex-only top that does not
    resolve is not skipped to a weaker DMS id (stock_value_by_category must
    not become sku_count). Same-intent alias is climb, not a skip.

    With ``question``: walk past a top id that shares **no** content tokens
    with the ask (ranking noise). A Cortex-only id that overlaps the ask
    still aborts — that is the intended metric, missing on DMS.

    With ``prefer``: walk past a resolvable-but-wrong id that does not
    overlap the locked measure (sku_count on "Top 5 selling SKUs by
    revenue"). A Cortex-only id that overlaps the lock still aborts.

    After the walk exhausts (all noise, none resolved): overlay a
    question-matched spine pack id onto the prefer lock. Not skip-to-weaker
    on abort. Not bind_plan.
    """
    if not isinstance(payload, dict):
        return None
    onto = payload.get("ontology")
    if not isinstance(onto, dict):
        return None
    allowed = {str(m) for m in (allowed_measures or ()) if str(m).strip()}
    lock = str(prefer or "").strip() or None
    alias_map = {
        str(k).strip(): str(v).strip()
        for k, v in (aliases or {}).items()
        if str(k).strip() and str(v).strip()
    }
    for row in onto.get("metrics") or []:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "").strip()
        if not mid:
            continue
        resolved = resolve_ranked_measure(
            mid,
            allowed if allowed else None,
            aliases=alias_map,
            specs=specs,
            prefer=lock,
        )
        if allowed and resolved is None:
            if ranking_is_noise(mid, question=question, prefer=lock):
                continue
            return None
        return {
            "query_plan": {
                "measure": resolved or mid,
                "group_by": [],
                "filters": [],
                "ranked_id": mid,
            },
            "plan_source": ONTOLOGY_MODE,
        }
    pack_id = overlay_pack_id_from_question(
        question,
        prefer=lock,
        aliases=alias_map,
        allowed=allowed or None,
        specs=specs,
    )
    if not pack_id:
        return None
    dest = alias_map.get(pack_id) or lock
    if not dest or (allowed and dest not in allowed):
        return None
    return {
        "query_plan": {
            "measure": dest,
            "group_by": [],
            "filters": [],
            "ranked_id": pack_id,
        },
        "plan_source": ONTOLOGY_MODE,
    }


def _ontology_rank_ctx(
    ontology: dict[str, Any] | None,
) -> tuple[set[str], dict[str, str], dict[str, str], dict[str, Any]]:
    onto = ontology if isinstance(ontology, dict) else {}
    raw_measures = onto.get("measures")
    measures: dict[str, Any] = raw_measures if isinstance(raw_measures, dict) else {}
    allowed = {str(k) for k in measures if str(k).strip()}
    raw_alias = onto.get("measure_aliases")
    aliases = {
        str(k).strip(): str(v).strip()
        for k, v in (raw_alias.items() if isinstance(raw_alias, dict) else [])
        if str(k).strip() and str(v).strip()
    }
    specs = {
        str(k): str(v.get("description") or "") if isinstance(v, dict) else ""
        for k, v in measures.items()
    }
    raw_slots = onto.get("intent_slots")
    slots: dict[str, Any] = raw_slots if isinstance(raw_slots, dict) else {}
    return allowed, aliases, specs, slots


def typed_ranked_retry_plan(
    payload: dict[str, Any] | None,
    *,
    ontology: dict[str, Any] | None = None,
    question: str = "",
) -> dict[str, Any] | None:
    """Resolved DMS measure + retrieve/pack slots for FreeRoute generate retry.

    Walks ranking the same way as ``query_plan_from_insights_ranking`` so a
    leading sku_count does not retry as the plan for a revenue ask.
    """
    allowed, aliases, specs, slots = _ontology_rank_ctx(ontology)
    prefer = str(slots.get("measure") or "").strip() or None
    ranked = query_plan_from_insights_ranking(
        payload,
        allowed or None,
        aliases=aliases,
        specs=specs,
        prefer=prefer,
        question=question,
    )
    if ranked is None:
        return None
    raw = ranked.get("query_plan")
    if not isinstance(raw, dict):
        return None
    measure = str(raw.get("measure") or "").strip()
    if not measure:
        return None
    ranked_id = str(raw.get("ranked_id") or "").strip()
    shape = pack_id_shape(ranked_id or measure)
    group = slots.get("group_by") or raw.get("group_by") or shape.get("group_by") or []
    if not isinstance(group, list):
        group = []
    plan: dict[str, Any] = {
        "measure": measure,
        "group_by": group,
        "filters": list(slots.get("filters") or []),
        "ranked_id": ranked_id,
    }
    limit = slots.get("limit")
    if limit is None:
        limit = shape.get("limit")
    if isinstance(limit, int):
        plan["limit"] = limit
    keep = slots.get("keep_gt")
    if keep is None:
        keep = shape.get("keep_gt")
    if isinstance(keep, (int, float)):
        plan["keep_gt"] = float(keep)
    # QUAL-GUARD-01: add extracted grains/dims. Localized for dms#289 rebase.
    from cortex_client.qualifiers import apply_qualifiers_to_retry_plan

    return apply_qualifiers_to_retry_plan(plan, question)


def normalize_insights_compute(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Insights envelope → compute payload. Numbers stripped; SQL/plan only.

    generate+ask=false returns ABSTAIN values=[] with optional SQL. CERTIFIED
    values from EngineBridge /dms/query are not ontology_plan — drop them.
    """
    out = dict(payload)
    out["live_5000_ci"] = False
    out["values"] = []
    out[INSIGHTS_REACHED] = True
    if out.get("unsure") is True or out.get("abstain") is True:
        return attach_compute_plan_source(out)
    plan = typed_query_plan(out)
    sql = insights_query_sql(out)
    if plan is not None:
        out["query_plan"] = plan
        out["plan_origin"] = PLAN_ORIGIN_GENERATE_SQL
        return attach_compute_plan_source(out)
    if sql:
        out["query_sql"] = sql
        out["plan_origin"] = PLAN_ORIGIN_GENERATE_SQL
        return attach_compute_plan_source(out)
    return None


def insights_miss_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Insights answered without SQL/plan. Caller must not bind_plan over it."""
    out = dict(payload)
    out["live_5000_ci"] = False
    out["values"] = []
    out[INSIGHTS_REACHED] = True
    return attach_compute_plan_source(out)


def _auth_headers(api_key: str | None) -> dict[str, str] | None:
    if not api_key:
        return None
    key = str(api_key)
    return {"X-API-Key": key, "Authorization": f"Bearer {key}"}


def _read_dict(res: httpx.Response) -> dict[str, Any] | None:
    if res.status_code != 200:
        return None
    try:
        payload = res.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _busy_fields(body: Any) -> tuple[str, float | None]:
    """(error type, retry seconds) from a Cortex or OpenVault refusal body.

    Reads ``error`` (OpenVault), ``detail`` (a Cortex HTTPException) and the
    top level (Cortex ``ModelRouteUnavailable.body``). Never a message text.
    """
    if not isinstance(body, dict):
        return "", None
    kind = ""
    wait: float | None = None
    for block in (body.get("error"), body.get("detail"), body):
        if not isinstance(block, dict):
            continue
        if not kind:
            raw = block.get("error_type") or block.get("type") or ""
            kind = str(raw)[:64] if isinstance(raw, str) else ""
        if wait is None:
            got = block.get("retry_after_s")
            if isinstance(got, (int, float)) and not isinstance(got, bool):
                if math.isfinite(float(got)) and got >= 0:
                    wait = float(got)
    return kind, wait


def busy_wait(res: Any) -> tuple[bool, float | None]:
    """(busy, retry seconds) for one generate answer. DMS-OV-WAIT-01.

    Busy is a 429 or 503 that names a wait (``Retry-After``, or
    ``retry_after_s`` in the body) or whose error type says busy or queued.
    A bare 429 with neither is not typed here: it keeps the AI-error path.
    A 503 ``pin_unavailable`` keeps its own named abstain.
    """
    from dms_core.ov_chat import retry_after_seconds

    status = int(getattr(res, "status_code", 0) or 0)
    if status not in (429, 503):
        return False, None
    try:
        body = res.json()
    except ValueError:
        body = None
    kind, body_wait = _busy_fields(body)
    if kind == "pin_unavailable":
        return False, None
    wait = retry_after_seconds(res)
    if wait is None:
        wait = body_wait
    lowered = kind.lower()
    busy = wait is not None or "busy" in lowered or "queue" in lowered
    return busy, (wait if busy else None)


def busy_payload(retry_after_s: float | None, *, attempts: int = 1) -> dict[str, Any]:
    """Named busy ABSTAIN. No rows, no SQL, no ranking. Stops every later leg."""
    from dms_core.ov_chat import busy_reason

    reason = busy_reason(retry_after_s)
    return {
        "ok": False,
        "status": "ABSTAIN",
        "values": [],
        "insights_fail": reason,
        "busy_stop": True,
        "busy_attempts": int(attempts),
        "code": reason,
        INSIGHTS_REACHED: True,
        "live_5000_ci": False,
    }


def _busy_deadline() -> float | None:
    """The ask's monotonic deadline: the OpenVault-bound one, else the ask clock."""
    from dms_core.ov_chat import current_deadline

    end = current_deadline()
    if end is not None:
        return end
    clock = current_clock()
    got = getattr(clock, "deadline", None) if clock is not None else None
    return float(got) if got is not None else None


def generate_stopped(payload: Any) -> bool:
    """True when a generate answer must end the legs: a pin stop or busy."""
    return isinstance(payload, dict) and bool(
        payload.get("pin_stop") or payload.get("busy_stop")
    )


def ai_call_error_payload(status: int) -> dict[str, Any]:
    """Named generate failure. No ranked plan. Not ``model_key_missing``."""
    return {
        "ok": False,
        "status": "ABSTAIN",
        "values": [],
        "insights_fail": INSIGHTS_FAIL_AI_ERROR,
        "ai_call_status": int(status),
        _HTTP_STATUS_KEY: int(status),
        INSIGHTS_REACHED: True,
        "live_5000_ci": False,
    }


def _insights_envelope(res: httpx.Response | None) -> dict[str, Any] | None:
    """Insights JSON on 200, or 401/403 A-0009 REFUSE body. None if unreachable."""
    if res is None:
        return None
    try:
        payload = res.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    status = str(payload.get("status") or "").upper()
    if res.status_code == 200 or status in INSIGHTS_STATUSES:
        out = dict(payload)
        out[_HTTP_STATUS_KEY] = int(res.status_code)
        return out
    return None


def _has_ranked_metrics(payload: dict[str, Any] | None) -> bool:
    if not isinstance(payload, dict):
        return False
    onto = payload.get("ontology")
    if not isinstance(onto, dict):
        return False
    for row in onto.get("metrics") or []:
        if isinstance(row, dict) and str(row.get("id") or "").strip():
            return True
    return False


def _merge_ontology_ranking(
    base: dict[str, Any] | None, ranking: dict[str, Any]
) -> dict[str, Any]:
    """Keep POST status (401/REFUSE); attach GET /ontology ranking."""
    out = dict(base or {})
    out["ontology"] = ranking.get("ontology") or ranking
    if ranking.get("phase"):
        out.setdefault("phase", ranking.get("phase"))
    out[INSIGHTS_REACHED] = True
    return out


def _insights_ontology_get(
    http: httpx.Client,
    root: str,
    question: str,
    headers: dict[str, str] | None,
) -> dict[str, Any] | None:
    """YAML ranking. No FreeRoute. Used when generate 401 omits ontology."""
    get = getattr(http, "get", None)
    if not callable(get):
        return None
    try:
        get_kwargs: dict[str, Any] = {
            "params": {"q": question},
            "headers": headers,
        }
        left = model_leg_budget_s()
        if left is not None:
            get_kwargs["timeout"] = left
        res = get(f"{root}{INSIGHTS_PATH}/ontology", **get_kwargs)
    except httpx.HTTPError as exc:
        if isinstance(exc, httpx.TimeoutException):
            raise
        return None
    except TypeError:
        return None
    return _insights_envelope(res)


#: Extra posts after HTTP 429 when ``DMS_DEADLINE_ADAPTIVE`` is on.
#: Two failures then a success fit under this cap. Not a clock.
RATE_LIMIT_RETRIES = 4


def rate_limit_delay_s(attempt: int) -> float:
    """Seconds after a 429. ``attempt`` is 1-based.

    Doubles from 0.2s and stops at 2s, then adds jitter in ``[0, 0.05)``.
    The transport body is not an input.
    """
    import random

    base = min(2.0, 0.2 * (2 ** max(0, attempt - 1)))
    return base + random.uniform(0.0, 0.05)


def _stamp_rate_limits(
    payload: dict[str, Any] | None, retries: int
) -> dict[str, Any] | None:
    """Record how many 429s were backed off. Never copies a response body."""
    if not retries or not deadline_adaptive_enabled() or not isinstance(payload, dict):
        return payload
    payload["rate_limit_retries"] = retries
    return payload


#: DMS-OV-WAIT-01 item 7. Cortex reads the caller's remaining time from this
#: header (``CortexOS/integrations/call_deadline.py``, used when
#: ``CORTEX_CALL_DEADLINE=1``). Forwarding it to OpenVault is Cortex's job.
DEADLINE_HEADER = "X-Deadline-Ms"


def stamp_deadline_header(headers: dict[str, str] | None) -> dict[str, str] | None:
    """Add ``X-Deadline-Ms``: whole ms left on this ask. No ask deadline, no header."""
    clock = current_clock()
    deadline = getattr(clock, "deadline", None) if clock is not None else None
    if deadline is None:
        return headers
    left_ms = max(0, int((float(deadline) - time.monotonic()) * 1000))
    merged = dict(headers or {})
    merged[DEADLINE_HEADER] = str(left_ms)
    return merged


def _insights_generate_post(
    http: httpx.Client,
    root: str,
    body: dict[str, Any],
    headers: dict[str, str] | None,
) -> dict[str, Any] | None:
    """POST /v1/insights generate. None on transport miss.

    One post when ``DMS_DEADLINE_ADAPTIVE`` is off. A caller-error pin does
    not go out. A 503 ``pin_unavailable`` returns a named abstain and does
    not retry. On, HTTP 429 backs off and posts again. The response text
    is not stored.
    """
    from cortex_client.strict_pin import (
        abstain_payload,
        interpret,
        pin_config,
        refusal_payload,
        stamp_generate_headers,
    )

    body = without_route_fields(body)
    # The pin is not sent, but a caller-error pin still stops this leg.
    refusal = pin_config().refusal
    if refusal:
        return refusal_payload(refusal)
    hdr = stamp_deadline_header(stamp_generate_headers(headers))
    note_model_call()
    note_prompt_body("insights_generate", body)
    started = time.perf_counter()
    retries = 0
    busy_sends = 0
    busy_wait_s: float | None = None
    res: httpx.Response | None = None
    try:
        with model_slot(voting=cloop_b_enabled()):
            while True:
                post_kwargs: dict[str, Any] = {"json": body, "headers": hdr}
                left = model_leg_budget_s()
                if left is not None:
                    post_kwargs["timeout"] = left
                res = http.post(f"{root}{INSIGHTS_PATH}", **post_kwargs)
                status_now = int(getattr(res, "status_code", 0) or 0)
                busy, busy_wait_s = busy_wait(res)
                if busy:
                    # DMS-OV-WAIT-01: wait only when Retry-After fits the ask
                    # deadline, at most twice. No deadline, no retry.
                    from dms_core.ov_chat import retry_pause

                    busy_sends += 1
                    end = _busy_deadline()
                    pause = (
                        retry_pause(busy_wait_s, end, busy_sends)
                        if end is not None
                        else None
                    )
                    if pause is None:
                        break
                    time.sleep(pause)
                    continue
                busy_sends = 0
                if (
                    status_now == 429
                    and deadline_adaptive_enabled()
                    and retries < RATE_LIMIT_RETRIES
                ):
                    # Do not read the body. A 429 is not a deadline miss.
                    retries += 1
                    note_rate_limit_retry()
                    time.sleep(rate_limit_delay_s(retries))
                    continue
                break
    except httpx.HTTPError as exc:
        if isinstance(exc, httpx.TimeoutException):
            give_up("timeout")
            raise
        return None
    finally:
        note_generate_leg((time.perf_counter() - started) * 1000.0)
    if res is None:
        return None
    if busy_sends:
        return _stamp_rate_limits(busy_payload(busy_wait_s, attempts=busy_sends), retries)
    try:
        payload = res.json()
    except ValueError:
        payload = None
    status = int(getattr(res, "status_code", 0) or 0)
    shot = interpret(
        status,
        payload,
        getattr(res, "headers", None),
    )
    if shot.kind == "unavailable":
        return _stamp_rate_limits(abstain_payload(shot), retries)
    # 401/403 stay the named unauthorized envelope. Other 4xx/5xx, including
    # a validation 422, are an AI-call error. A quiet miss is what the
    # ontology GET used to compile.
    if status in {401, 403}:
        return _stamp_rate_limits(_insights_envelope(res), retries)
    if status >= 400:
        return _stamp_rate_limits(ai_call_error_payload(status), retries)
    return _stamp_rate_limits(_insights_envelope(res), retries)


def insights_fail_reason(payload: dict[str, Any] | None) -> str | None:
    """Named fail-closed reason stamped by ``compute_insights``, or None.

    ``pin_unavailable:`` and ``pin_caller_error:`` pass through. They are not
    folded into the older insights_fail set and they are not RATE_LIMIT.
    """
    if not isinstance(payload, dict):
        return None
    raw = str(payload.get("insights_fail") or "").strip()
    if raw in INSIGHTS_FAIL_REASONS or raw.startswith(_BUDGET_PREFIXES):
        return raw
    if raw.startswith(_BUSY_PREFIX):
        return raw
    if raw.startswith("pin_unavailable:") or raw.startswith("pin_caller_error:"):
        return raw
    return None


def insights_fail_payload(
    reason: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Insights answered without a usable plan. Never a bind_plan miss."""
    out = insights_miss_payload(payload or {})
    named = (
        reason in INSIGHTS_FAIL_REASONS
        or reason.startswith(_BUDGET_PREFIXES)
        or reason.startswith(_BUSY_PREFIX)
    )
    out["insights_fail"] = reason if named else INSIGHTS_FAIL_EMPTY
    out[INSIGHTS_REACHED] = True
    return out


def classify_insights_fail(
    payload: dict[str, Any] | None, *, timed_out: bool = False
) -> str | None:
    """Named ABSTAIN when Insights produced no SQL and no ranking.

    Timeout wins. 401/403 is unauthorized. Unarmed climb is unarmed. Other
    REFUSE is refused. Empty 200 is no_sql_no_ranking. Ranking or SQL is not
    a fail — the ask path compiles those. Transport miss (None) is not named.
    """
    if timed_out:
        return INSIGHTS_FAIL_TIMEOUT
    if not isinstance(payload, dict):
        return None
    if insights_query_sql(payload) or typed_query_plan(payload):
        return None
    if _has_ranked_metrics(payload):
        return None
    http_status = int(payload.get(_HTTP_STATUS_KEY) or 0)
    gen = payload.get("generative")
    gen_d = gen if isinstance(gen, dict) else {}
    climb = gen_d.get("climb")
    climb_d = climb if isinstance(climb, dict) else {}
    final = str(climb_d.get("final") or "").upper()
    if http_status in {401, 403} or final == "REFUSED_AUTH":
        return INSIGHTS_FAIL_UNAUTHORIZED
    if final in {"UNARMED", "NO_KEY"}:
        return INSIGHTS_FAIL_UNARMED
    status = str(payload.get("status") or "").upper()
    if status == "REFUSE" or payload.get("ok") is False:
        return INSIGHTS_FAIL_REFUSED
    return INSIGHTS_FAIL_EMPTY


def lift_verified_examples(
    ontology: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Lift example rows off the catalog. They are not an Insights body field.

    Cortex pin 279cbd85 drops unknown keys on some routes and 422s others.
    The rows ride in the question text, which that pin already accepts.
    """
    from cortex_client.insights import VERIFIED_EXAMPLES_FIELD

    if not isinstance(ontology, dict) or VERIFIED_EXAMPLES_FIELD not in ontology:
        return ontology, []
    onto = dict(ontology)
    raw = onto.pop(VERIFIED_EXAMPLES_FIELD, None)
    rows = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
    return (onto or None), rows


def question_with_examples(question: str, examples: list[dict[str, Any]]) -> str:
    """Append example SQL to the question. A revoked row is skipped.

    The text does not choose an answer. The caller still has to write SQL
    and pass the checker. Repeating the same SQL is a no-op.
    """
    blocks: list[str] = []
    for ex in examples:
        if ex.get("revoked") is True:
            continue
        sql = str(ex.get("sql") or "").strip()
        if not sql or sql in question:
            continue
        asked = str(ex.get("question") or "").strip()
        blocks.append(f"example_question: {asked}\nexample_sql:\n{sql}")
    if not blocks:
        return question
    return question + "\n\nverified_examples:\n" + "\n\n".join(blocks) + "\n"


def _split_schema_context(
    ontology: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Lift ``schema_context`` off the catalog so it is not an ontology key.

    Cortex caller-ontology rejects measure SQL and ignores unknown keys, so
    the prompt is a sibling field, not part of ``ontology``.
    """
    if not isinstance(ontology, dict) or SCHEMA_CONTEXT_FIELD not in ontology:
        return ontology, None
    onto = dict(ontology)
    raw = onto.pop(SCHEMA_CONTEXT_FIELD, None)
    text = raw if isinstance(raw, str) and raw.strip() else None
    return (onto or None), text


def _masked_model_question(question: str, evidence: Mapping[str, Any] | None) -> str:
    """Same masker the hinter reads. Failure blanks the question; the ask continues."""
    if not isinstance(evidence, Mapping):
        return question
    try:
        masked = fail_closed_mask_payload(
            text=question or "",
            name_values=list(evidence.get("name_values") or ()),
            exempt_values=list(evidence.get("exempt_values") or ()),
            schema_terms=list(evidence.get("schema_terms") or ()),
        )
    except Exception:  # noqa: BLE001 -- fail closed, the generate call still goes
        return "DMSMASK_unknown_00" if question else ""
    if not isinstance(masked, dict):
        return "DMSMASK_unknown_00" if question else ""
    text = masked.get("text")
    if not isinstance(text, str):
        return "DMSMASK_unknown_00" if question else ""
    return text


def _repair_candidates(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        typ = item.get("type")
        if isinstance(name, str) and name and isinstance(typ, str):
            out.append({"name": name, "type": typ})
    return out


def _slice_for_prompt(schema_slice: Mapping[str, Any]) -> dict[str, Any]:
    """Types and joins only. Samples and cell values are not prompt fields."""
    tables: list[dict[str, Any]] = []
    for table in schema_slice.get("tables") or []:
        if not isinstance(table, Mapping) or not isinstance(table.get("name"), str):
            continue
        columns: list[dict[str, Any]] = []
        for column in table.get("columns") or []:
            if not isinstance(column, Mapping):
                continue
            name = column.get("name")
            typ = column.get("type")
            if not isinstance(name, str) or not isinstance(typ, str):
                continue
            item: dict[str, Any] = {"name": name, "type": typ}
            if isinstance(column.get("nullable"), bool):
                item["nullable"] = column["nullable"]
            columns.append(item)
        tables.append({"name": table["name"], "columns": columns})
    joins: list[dict[str, str]] = []
    for link in schema_slice.get("joins") or []:
        if not isinstance(link, Mapping):
            continue
        kept = {key: link.get(key) for key in ("from", "from_column", "to", "to_column")}
        if all(isinstance(val, str) and val for val in kept.values()):
            joins.append({key: str(val) for key, val in kept.items()})
    return {"tables": tables, "joins": joins}


def _repair_question_suffix(sql_feedback: Mapping[str, Any]) -> str:
    """Prompt lines for a schema retry. Absent when the feedback has no hint."""
    parts: list[str] = []
    hint = sql_feedback.get("repair_hint")
    if isinstance(hint, Mapping):
        ident = hint.get("identifier")
        safe = {
            "kind": hint.get("kind"),
            "identifier": ident if isinstance(ident, str) else None,
            "candidates": _repair_candidates(hint.get("candidates")),
        }
        blob = json.dumps(safe, sort_keys=True, separators=(",", ":"))
        parts.append(f"repair_hint:\n{blob}\n{_REPAIR_LINE}")
    schema_slice = sql_feedback.get("schema_slice")
    if isinstance(schema_slice, Mapping):
        blob = json.dumps(_slice_for_prompt(schema_slice), sort_keys=True, separators=(",", ":"))
        parts.append(f"schema_slice:\n{blob}")
    if not parts:
        return ""
    return "\n" + "\n".join(parts)


def _split_knowledge(text: str) -> tuple[str, str]:
    """Question text, then the steward block including its mark.

    A prompt with no mark comes back whole. The tail is not masked and is
    not a gate input.
    """
    from cortex_client.insights import SPACE_KNOWLEDGE_MARK

    parts = text.split(SPACE_KNOWLEDGE_MARK, 1)
    if len(parts) == 1:
        return text, ""
    return parts[0], SPACE_KNOWLEDGE_MARK + parts[1]


# BIRD-TIES-PROJECTION-01. The SQL writer also names columns and readings.
# Ranking still sees the original question argument, not this suffix.
TIE_PROJECTION_ENV = "DMS_TIE_PROJECTION"
ASKBACK_CHOICES_ENV = "DMS_ASKBACK_CHOICES"
# NL61. The SELECT list is the contract. Flag off does not append this.
_COLUMN_CONTRACT = (
    "\n\nOutput contract: reply with one JSON object and nothing else. "
    "Keys are sql and output_columns. "
    "sql is one SELECT. "
    "output_columns is the list of result column names the question asks to see, in that order. "
    "The SELECT list is exactly output_columns. "
    "A column the question does not ask for is not in the list. "
    "When the question asks for a thing by name and the schema has both a name "
    "column and an id column, output_columns uses the name column."
)
_TIE_WRITER_SUFFIX = (
    "\n\nReply with one JSON object and nothing else. "
    "Keys are sql, asked_columns, and readings. "
    "sql is one SELECT. "
    "asked_columns is a list of result column names the question asks to see. "
    "readings is a list of objects with keys id, text, and sql. "
    "Include two readings only when two different answers both fit the schema. "
    "Otherwise readings is empty. "
    "Do not pick one reading when two are real."
)


def tie_projection_enabled() -> bool:
    """True only when ``DMS_TIE_PROJECTION`` is the digit 1."""
    return os.environ.get(TIE_PROJECTION_ENV, "0").strip() == "1"


def askback_choices_enabled() -> bool:
    """True only when ``DMS_ASKBACK_CHOICES`` is the digit 1."""
    return os.environ.get(ASKBACK_CHOICES_ENV) == "1"


def question_for_sql_writer(question: str) -> str:
    """The generate question. Both flags off returns the same string."""
    if not tie_projection_enabled() and not askback_choices_enabled():
        return question
    if tie_projection_enabled() and not question.endswith(_TIE_WRITER_SUFFIX):
        question = f"{question}{_TIE_WRITER_SUFFIX}"
    if askback_choices_enabled() and not question.endswith(_COLUMN_CONTRACT):
        question = f"{question}{_COLUMN_CONTRACT}"
    return question


def _insights_body(
    question: str,
    *,
    session_id: str | None,
    space_id: str | None,
    ontology: dict[str, Any] | None,
    sql_feedback: dict[str, Any] | None = None,
    route_hint: str | None = None,
) -> dict[str, Any]:
    head, tail = _split_knowledge(question)
    asked = head
    if isinstance(sql_feedback, dict):
        reason = str(sql_feedback.get("reason") or "")
        prev = str(sql_feedback.get("previous_sql") or "")
        if reason:
            asked = f"{head}\n\nprevious_sql:\n{prev}\n\nfeedback:\n{reason}"
            asked += _repair_question_suffix(sql_feedback)
    preference = (
        route_hint if route_hint in {"escalate", "reason"} else FREEROUTE_PREFERENCE
    )
    onto, schema_context = _split_schema_context(ontology)
    onto, examples = lift_verified_examples(onto)
    evidence = None
    if isinstance(onto, dict) and NAME_MASK_KEY in onto:
        onto = dict(onto)
        evidence = onto.pop(NAME_MASK_KEY, None)
    asked = _masked_model_question(asked, evidence if isinstance(evidence, Mapping) else None)
    if examples:
        asked = question_with_examples(asked, examples)
    if tail:
        asked = f"{asked.rstrip()}{tail}"
    asked = question_for_sql_writer(asked)
    body: dict[str, Any] = {
        "intent": asked,
        "question": asked,
        "ask": False,
        "generate": True,
        "session_id": session_id or "demo",
        "space_id": space_id,
        "consumer": "dms",
        "mode": ONTOLOGY_MODE,
        "model_preference": preference,
    }
    if onto is not None:
        body["ontology"] = onto
        if isinstance(onto, dict):
            slots = onto.get("intent_slots")
            if isinstance(slots, dict) and slots:
                body["intent_slots"] = slots
    # The repair feedback rides in the question text above. POST /v1/insights
    # does not model a ``sql_feedback`` field and answers 422 when it is sent,
    # which killed every repair and escalate call.
    apply_schema_context(body, schema_context)
    return without_route_fields(body)


def _leg_kind(payload: dict[str, Any] | None) -> str:
    """sql / plan / nothing for one Insights generate POST."""
    if not isinstance(payload, dict):
        return "nothing"
    if insights_query_sql(payload):
        return "sql"
    if typed_query_plan(payload):
        return "plan"
    return "nothing"


#: SERVED-ATTR-01 (dms#305). Per-call attribution Cortex stamps on each
#: generate response (its RouteStamp through ``served_*``). Copied as received.
SERVED_LEG_KEYS: tuple[str, ...] = ("served_provider", "served_model")
#: SERVED-ATTR-02 (dms#305). Why a leg has no served model. Never a model
#: name: readers that treat any non-empty ``served_model`` as a model stay
#: right. ``deadline_cut``: DMS stopped the call in flight. ``budget_spent``:
#: the ask budget was gone, so no call was sent. ``cortex_sent_none``: Cortex
#: answered without ``served_*``. ``no_reply``: no payload came back.
SERVED_REASON_KEY = "served_reason"
SERVED_REASON_DEADLINE_CUT = "deadline_cut"
SERVED_REASON_BUDGET_SPENT = "budget_spent"
SERVED_REASON_CORTEX_SENT_NONE = "cortex_sent_none"
SERVED_REASON_NO_REPLY = "no_reply"
_NO_MODEL_CLIMB = frozenset({"UNARMED", "NO_KEY", "REFUSED_AUTH"})


#: INSIGHTS-NO-SQL-01 (dms#647). Cortex's own words for why a leg that reached
#: it carried no SQL: ``generative.refuse_reason``, else its top-level
#: ``served_reason`` ("model call failed (<task> <call_id>): <why>"). Copied
#: as received, cut to ``_CORTEX_REASON_CAP``. ``cortex_climb`` is
#: ``generative.climb.final``. Before, ``served_reason`` above replaced both.
CORTEX_REASON_KEY = "cortex_reason"
CORTEX_CLIMB_KEY = "cortex_climb"
_CORTEX_REASON_CAP = 300
#: Cortex's placeholder when no call is attributed. Not a reason.
_CORTEX_PENDING_PREFIX = "served_provider/served_model/served_local wait for"


def cortex_leg_reason(payload: dict[str, Any] | None) -> str | None:
    """Why Cortex says this generate answer carried no SQL, in its words. Else None."""
    if not isinstance(payload, dict):
        return None
    gen = payload.get("generative")
    gen_d = gen if isinstance(gen, dict) else {}
    for raw in (gen_d.get("refuse_reason"), payload.get(SERVED_REASON_KEY)):
        text = " ".join(str(raw or "").split())
        if text and not text.startswith(_CORTEX_PENDING_PREFIX):
            return text[:_CORTEX_REASON_CAP]
    return None


def _leg(payload: dict[str, Any] | None, returned: str) -> dict[str, Any]:
    """One generate leg: what it returned, plus its served_* when reported."""
    leg: dict[str, Any] = {"returned": returned}
    if isinstance(payload, dict):
        for key in SERVED_LEG_KEYS:
            if key in payload:
                leg[key] = payload[key]
    if not (leg.get("served_provider") and leg.get("served_model")):
        leg[SERVED_REASON_KEY] = (
            SERVED_REASON_CORTEX_SENT_NONE if isinstance(payload, dict) else SERVED_REASON_NO_REPLY
        )
    if returned == "nothing" and isinstance(payload, dict):
        why = cortex_leg_reason(payload)
        if why:
            leg[CORTEX_REASON_KEY] = why
        gen = payload.get("generative")
        climb = gen.get("climb") if isinstance(gen, dict) else None
        final = str((climb if isinstance(climb, dict) else {}).get("final") or "").strip()
        if final:
            leg[CORTEX_CLIMB_KEY] = final[:80]
    return leg


def _timeout_leg(reason: str) -> dict[str, Any]:
    """A leg that returned nothing in time, with why no model is named."""
    return {"returned": "timeout", SERVED_REASON_KEY: reason}


def generate_model_called(payload: dict[str, Any] | None) -> bool:
    """True when an Insights generate call may have reached a model.

    False only on wire evidence that no model ran: no payload (transport miss
    or no call), a DMS-side bearer refuse (no HTTP call), a 401/403, or a
    climb Cortex reports as UNARMED / NO_KEY / REFUSED_AUTH. Anything else
    that reached generate - SQL, a plan, a timeout, an empty answer - counts
    as called, so missing attribution shows as missing, never as none.
    """
    if not isinstance(payload, dict):
        return False
    gen = payload.get("generative")
    gen_d = gen if isinstance(gen, dict) else {}
    if isinstance(gen_d.get("stamp"), dict):
        return True
    if str(payload.get("insights_fail") or "") in {
        INSIGHTS_FAIL_BEARER_MISSING,
        INSIGHTS_FAIL_BEARER_INSECURE_TRANSPORT,
    }:
        return False
    raw_legs = payload.get("generate_legs")
    if isinstance(raw_legs, dict):
        got = raw_legs.get("legs")
        legs: list[Any] = got if isinstance(got, list) else []
        if not legs and not int(raw_legs.get("count") or 0):
            return False
        if any(
            isinstance(leg, dict) and leg.get("returned") in {"sql", "plan", "timeout"}
            for leg in legs
        ):
            return True
    elif insights_query_sql(payload) or typed_query_plan(payload):
        return True
    if int(payload.get(_HTTP_STATUS_KEY) or 0) in {401, 403}:
        return False
    climb = gen_d.get("climb")
    final = str((climb if isinstance(climb, dict) else {}).get("final") or "").upper()
    return final not in _NO_MODEL_CLIMB


def _run_insights_legs(
    http: httpx.Client,
    root: str,
    question: str,
    insights_body: dict[str, Any],
    headers: dict[str, str] | None,
    ontology: dict[str, Any] | None,
    *,
    call_cap: int | None = None,
) -> dict[str, Any] | None:
    """Generate, optional ontology GET, one ranked retry. No /dms/query.

    Raises ``_BudgetStop`` naming the leg that timed out, or before a generate
    POST that would pass ``call_cap``.
    """
    from cortex_client.qualifiers import retry_plan_covers_qualifiers

    legs: list[dict[str, Any]] = []
    # ponytail: this snapshot is one compute_insights. The ask path does not
    # use it as a second cap. AskCallBudget in the extract loop is the one
    # cap for both readings and their retries, and it stops before another
    # compute is sent. Upgrade: thread the ask budget into this check when
    # a second seam can call compute_insights without that budget.
    calls_before = recorded_model_calls()
    cap = insights_call_cap() if call_cap is None else call_cap

    def _generate(body: dict[str, Any], leg: str) -> dict[str, Any] | None:
        if recorded_model_calls() - calls_before >= cap:
            raise _BudgetStop(f"{INSIGHTS_FAIL_CALL_CAP}:{cap}", legs)
        left = model_leg_budget_s()
        if _leg_budget_spent(left):
            # The ask budget is spent. Do not start another leg.
            legs.append(_timeout_leg(SERVED_REASON_BUDGET_SPENT))
            raise _BudgetStop(f"{INSIGHTS_FAIL_TIMEOUT}:{leg}", legs)
        try:
            got = _insights_generate_post(http, root, body, headers)
        except httpx.TimeoutException as exc:
            legs.append(_timeout_leg(SERVED_REASON_DEADLINE_CUT))
            raise _BudgetStop(f"{INSIGHTS_FAIL_TIMEOUT}:{leg}", legs) from exc
        legs.append(_leg(got, _leg_kind(got)))
        return got

    insights_payload = _generate(insights_body, "generate")
    if generate_stopped(insights_payload):
        assert isinstance(insights_payload, dict)
        out = dict(insights_payload)
        out["generate_legs"] = {"count": len(legs), "legs": legs}
        return out
    if not _has_ranked_metrics(insights_payload):
        onto_left = model_leg_budget_s()
        if _leg_budget_spent(onto_left):
            legs.append(_timeout_leg(SERVED_REASON_BUDGET_SPENT))
            raise _BudgetStop(f"{INSIGHTS_FAIL_TIMEOUT}:ontology", legs)
        try:
            ranking = _insights_ontology_get(http, root, question, headers)
        except httpx.TimeoutException as exc:
            give_up("timeout:ontology")
            raise _BudgetStop(f"{INSIGHTS_FAIL_TIMEOUT}:ontology", legs) from exc
        if ranking is not None:
            insights_payload = _merge_ontology_ranking(insights_payload, ranking)
    ranked_plan = typed_ranked_retry_plan(
        insights_payload, ontology=ontology, question=question
    )
    # QUAL-GUARD-01: never send a retry plan that dropped a qualifier.
    retry_ok = bool(ranked_plan) and retry_plan_covers_qualifiers(
        ranked_plan, question
    )
    # Ranked-slot retry is the pre-loop path. The extract loop (DMS_CLOOP_B)
    # keeps that call inside the cap instead, unless the ontology lane is on.
    if (
        (not cloop_b_enabled() or ontology_ranked_lane_enabled())
        and generate_retry_eligible(insights_payload)
        and retry_ok
        and ranked_plan is not None
    ):
        retry_body = dict(insights_body)
        retry_body["query_plan"] = {
            k: v for k, v in ranked_plan.items() if k != "ranked_id"
        }
        retry_body["ranked_metric"] = (
            ranked_plan.get("ranked_id") or ranked_plan["measure"]
        )
        retry_body["generate_retry"] = "ranked_slots"
        retry_payload = _generate(retry_body, "retry")
        if isinstance(retry_payload, dict):
            insights_payload = _merge_ontology_ranking(
                retry_payload, insights_payload or {}
            )
    if isinstance(insights_payload, dict):
        out = dict(insights_payload)
        out["generate_legs"] = {"count": len(legs), "legs": legs}
        return out
    return insights_payload


def compute_query(
    base_url: str,
    *,
    question: str,
    session_id: str | None = None,
    space_id: str | None = None,
    ontology: dict[str, Any] | None = None,
    api_key: str | None = None,
    timeout: float = 120.0,
    dms_query: bool = True,
    call_cap: int | None = None,
    sql_feedback: dict[str, Any] | None = None,
    route_hint: str | None = None,
) -> dict[str, Any] | None:
    """POST Cortex Insights generate, then leftover ``/dms/query``. None on miss.

    Not a generate+validate planner Cortex implements. Cortex ``/dms/query``
    ignores ``mode``/``ontology`` and does not emit ``query_plan.measure``
    (KB F-0055). Insights generate may return SELECT SQL or REFUSE; that is
    Insights, not a typed-plan guarantee.

    Ask lanes pass ``dms_query=False`` (or call ``compute_insights``) so they
    never POST ``/dms/query``. Deleting this function is CONTRACT-FAKE-01.

    Order: ``POST /v1/insights`` generate=true ask=false, ``GET
    /v1/insights/ontology`` when ranking is omitted, one ranked-slot generate
    retry when generate ran with no SQL/plan (not UNARMED), then optional
    ``POST /dms/query``. Ranking stays attached when generate SQL is present so
    a validate-fail can climb via ontology_plan slots. Insights 200 REFUSE /
    401 still count as reached so isolated gen does not bind_plan over them.
    An empty key is not replaced with a guessed secret. ``live_5000_ci`` is
    never claimed here.
    """
    # ponytail: Ask-lane only (dms_query=False / compute_insights). Leftover
    # compute_query (dms_query=True) still posts generate so frozen GEN-PATH-PROVE
    # 401 client tests stay green; it has no product caller and
    # tests/test_key_01_fail_closed.py locks that. Product live_ask uses
    # compute_insights; hosted generate uses insights_post. Missing (None),
    # empty, demo and insecure-transport all refuse on the ask lane with zero
    # outbound calls. KEY-01 (dms#273) removed the missing_none=False exception.
    refuse = generate_bearer_refuse(api_key, base_url)
    if refuse and not dms_query:
        return insights_fail_payload(refuse)
    headers = _auth_headers(api_key)
    root = base_url.rstrip("/")
    insights_body = _insights_body(
        question,
        session_id=session_id,
        space_id=space_id,
        ontology=ontology,
        sql_feedback=sql_feedback,
        route_hint=route_hint,
    )
    from cortex_client.strict_pin import pin_config, refusal_payload

    refusal = pin_config().refusal
    if refusal:
        return refusal_payload(refusal)
    dms_body: dict[str, Any] = {
        "question": question,
        "session_id": session_id or "demo",
        "space_id": space_id,
        "mode": ONTOLOGY_MODE,
    }
    if ontology is not None:
        dms_body["ontology"] = ontology
    insights_payload: dict[str, Any] | None = None
    dms_res: httpx.Response | None = None
    timed_out = False
    cap = insights_call_cap() if call_cap is None else call_cap
    if not dms_query:
        timeout = min(float(timeout), INSIGHTS_ASK_TIMEOUT_CEILING_SECONDS)
    if deadline_already_passed():
        give_up("deadline")
        return insights_fail_payload(INSIGHTS_FAIL_TIMEOUT, None)
    timeout = http_timeout(float(timeout))
    left = model_leg_budget_s()
    if left is not None:
        if _leg_budget_spent(left):
            give_up("deadline")
            return insights_fail_payload(f"{INSIGHTS_FAIL_TIMEOUT}:generate", None)
        timeout = min(timeout, left)
    try:
        with httpx.Client(timeout=timeout) as http:
            register_inflight(http, root, headers)
            try:
                try:
                    insights_payload = _run_insights_legs(
                        http, root, question, insights_body, headers, ontology,
                        call_cap=cap,
                    )
                except _BudgetStop as stop:
                    timed_out = stop.reason.startswith(INSIGHTS_FAIL_TIMEOUT)
                    if dms_query and timed_out:
                        return None
                    if timed_out and not insights_timeout_env_set():
                        # Unset env: the bare pre-budget payload, byte for byte.
                        return insights_fail_payload(INSIGHTS_FAIL_TIMEOUT, None)
                    # Legs only: a partial ranking/SQL must not reach the ask path.
                    legs = {"count": len(stop.legs), "legs": stop.legs}
                    return insights_fail_payload(stop.reason, {"generate_legs": legs})
                except httpx.TimeoutException:
                    give_up("timeout")
                    timed_out = True
                    if not dms_query:
                        return insights_fail_payload(INSIGHTS_FAIL_TIMEOUT, insights_payload)
                    return None
                if generate_stopped(insights_payload):
                    return insights_payload
                if (
                    not dms_query
                    and isinstance(insights_payload, dict)
                    and not gen01_rules_enabled()
                    and (
                        insights_fail_reason(insights_payload) == INSIGHTS_FAIL_AI_ERROR
                        or int(insights_payload.get(_HTTP_STATUS_KEY) or 0) in {401, 403}
                    )
                ):
                    # Ask lane: drop any ontology ranking merged after the error.
                    # That ranking is the GEN-01 rule builder. Legacy compute_query
                    # still posts /dms/query. 401/403 keep insights_unauthorized.
                    out = {
                        k: v for k, v in insights_payload.items() if k != "ontology"
                    }
                    if int(out.get(_HTTP_STATUS_KEY) or 0) in {401, 403}:
                        return insights_fail_payload(INSIGHTS_FAIL_UNAUTHORIZED, out)
                    out["insights_fail"] = INSIGHTS_FAIL_AI_ERROR
                    return out
                ranked_plan = typed_ranked_retry_plan(
                    insights_payload, ontology=ontology, question=question
                )
                if isinstance(insights_payload, dict):
                    if ranked_plan:
                        dms_body.setdefault(
                            "query_plan",
                            {k: v for k, v in ranked_plan.items() if k != "ranked_id"},
                        )
                        dms_body["ranked_metric"] = (
                            ranked_plan.get("ranked_id") or ranked_plan["measure"]
                        )
                    else:
                        rid = first_ranked_metric_id(insights_payload)
                        if rid:
                            dms_body.setdefault(
                                "query_plan",
                                {"measure": rid, "group_by": [], "filters": []},
                            )
                            dms_body["ranked_metric"] = rid
                    normalized = normalize_insights_compute(insights_payload)
                    if normalized is not None:
                        return normalized
                    if not dms_query:
                        fail = classify_insights_fail(
                            insights_payload, timed_out=timed_out
                        )
                        if fail:
                            return insights_fail_payload(fail, insights_payload)
                        return insights_miss_payload(insights_payload)
                elif not dms_query:
                    fail = classify_insights_fail(insights_payload, timed_out=timed_out)
                    if fail:
                        return insights_fail_payload(fail, insights_payload)
                    return None
                try:
                    dms_res = http.post(
                        f"{root}{COMPUTE_PATH}",
                        json=dms_body,
                        headers=headers,
                    )
                except httpx.TimeoutException:
                    if insights_payload is not None:
                        return insights_miss_payload(insights_payload)
                    return None
                except httpx.HTTPError:
                    if insights_payload is not None:
                        return insights_miss_payload(insights_payload)
                    return None
            finally:
                unregister_inflight(http)
    except httpx.TimeoutException:
        give_up("timeout")
        if not dms_query:
            return insights_fail_payload(INSIGHTS_FAIL_TIMEOUT, insights_payload)
        return None
    except httpx.HTTPError:
        return None
    if dms_res is None:
        if insights_payload is not None:
            return insights_miss_payload(insights_payload)
        return None
    payload = _read_dict(dms_res)
    if payload is not None:
        if typed_query_plan(payload) is not None:
            return attach_compute_plan_source(payload)
        if payload.get("unsure") is True or payload.get("abstain") is True:
            return attach_compute_plan_source(payload)
    # Insights answered (unarmed REFUSE / 401 / no SQL). Do not look like a
    # transport miss — isolated gen must not bind_plan over that.
    if insights_payload is not None:
        # A 4xx/5xx with no ranking used to look like a transport miss (None)
        # on the legacy /dms/query path. Keep that. Ranked 401 stays attached.
        if (
            insights_fail_reason(insights_payload) == INSIGHTS_FAIL_AI_ERROR
            and not _has_ranked_metrics(insights_payload)
        ):
            return None
        return insights_miss_payload(insights_payload)
    return None


def compute_insights(
    base_url: str,
    *,
    question: str,
    session_id: str | None = None,
    space_id: str | None = None,
    ontology: dict[str, Any] | None = None,
    api_key: str | None = None,
    timeout: float | None = None,
    sql_feedback: dict[str, Any] | None = None,
    route_hint: str | None = None,
) -> dict[str, Any] | None:
    """Ask-lane Insights planner: generate + ranking + one retry. No /dms/query.

    Timeout is ``insights_timeout_s()`` (8s unless ``DMS_INSIGHTS_TIMEOUT_S``,
    at most 60s) unless the caller passes a bound. The DMS->Cortex call cap
    always applies. Fail-closed payloads stamp ``insights_fail`` with a named
    reason. OpenVault keys stay in Cortex; this client forwards ``api_key``
    when already configured and never invents one.
    """
    return compute_query(
        base_url,
        question=question,
        session_id=session_id,
        space_id=space_id,
        ontology=ontology,
        api_key=api_key,
        timeout=insights_timeout_s() if timeout is None else timeout,
        dms_query=False,
        sql_feedback=sql_feedback,
        route_hint=route_hint,
    )


__all__ = [
    "COMPUTE_PATH",
    "FREEROUTE_PREFERENCE",
    "INSIGHTS_ASK_TIMEOUT_CEILING_SECONDS",
    "INSIGHTS_ASK_TIMEOUT_SECONDS",
    "INSIGHTS_CALL_CAP_CEILING",
    "INSIGHTS_CALL_CAP_DEFAULT",
    "INSIGHTS_CALL_CAP_ENV",
    "CLOOP_B_ENV",
    "LANE_ONTOLOGY_RANKED_ENV",
    "ai_call_error_payload",
    "SCHEMA_RETRY_ENV",
    "cloop_b_enabled",
    "schema_retry_enabled",
    "gen01_rules_enabled",
    "INSIGHTS_FAIL_AI_ERROR",
    "INSIGHTS_FAIL_BEARER_INSECURE_TRANSPORT",
    "INSIGHTS_FAIL_BEARER_MISSING",
    "INSIGHTS_FAIL_CALL_CAP",
    "INSIGHTS_FAIL_REASONS",
    "INSIGHTS_TIMEOUT_ENV",
    "INSIGHTS_TIMEOUT_LEGS",
    "INSIGHTS_PATH",
    "INSIGHTS_REACHED",
    "ONTOLOGY_MODE",
    "PLAN_ORIGINS",
    "PLAN_ORIGIN_GENERATE_SQL",
    "PLAN_ORIGIN_ONTOLOGY_COMPILE",
    "PLAN_ORIGIN_ONTOLOGY_RANKING",
    "PLAN_SOURCES",
    "SERVED_LEG_KEYS",
    "SERVED_REASON_BUDGET_SPENT",
    "SERVED_REASON_CORTEX_SENT_NONE",
    "SERVED_REASON_DEADLINE_CUT",
    "SERVED_REASON_KEY",
    "SERVED_REASON_NO_REPLY",
    "STAGE_BUDGET_ENV",
    "STAGE_MIN_LEG_S",
    "attach_compute_plan_source",
    "classify_insights_fail",
    "compute_insights",
    "compute_query",
    "first_ranked_metric_id",
    "generate_model_called",
    "generate_retry_eligible",
    "insights_budget_stop",
    "insights_call_cap",
    "insights_fail_payload",
    "insights_fail_reason",
    "insights_miss_payload",
    "insights_query_sql",
    "insights_timeout_env_set",
    "insights_timeout_s",
    "log_effective_insights_timeout",
    "insights_was_reached",
    "ontology_ranked_lane_enabled",
    "normalize_insights_compute",
    "overlay_pack_id_from_question",
    "pack_id_shape",
    "query_plan_from_insights_ranking",
    "ranked_measure_tokens",
    "ranking_is_noise",
    "resolve_ranked_measure",
    "stage_budget_active",
    "stage_budget_enabled",
    "typed_query_plan",
    "typed_ranked_retry_plan",
]
