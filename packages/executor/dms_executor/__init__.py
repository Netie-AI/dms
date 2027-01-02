"""Query execution — the only DMS package allowed to call duckdb.execute.

Manifest minting + signing + submit() live here. Path enforcement is Cortex's job.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from cortex_client import CortexClient
from cortex_client.models import AskRequest, AskResponse, LedgerAppendRequest
from cortex_contract.execution import PoolSpec, SubmitRequest
from dms_core.ask import AskServiceError, ExecutedTrace, GroundingRefused
from dms_core.ports import ServingEnginePort

from dms_executor import action_keys as action_keys
from dms_executor import business_view as business_view  # BUSINESS-VIEW-01, for wiring
from dms_executor import context_lens as context_lens  # CONTEXT-LENS-01, for wiring
from dms_executor import estate_catalog as estate_catalog  # ESTATE-CATALOG-01, for wiring
from dms_executor import (
    executed_trace,
    personal_output,
    source_book,  # noqa: F401 - the API reaches it through wiring
)
from dms_executor import feedback_loop as feedback_loop
from dms_executor import inplace_query as inplace_query  # QUERY-IN-PLACE, for wiring
from dms_executor import onto_objects as onto_objects  # dms#280, for wiring
from dms_executor import onto_review as onto_review  # dms#283, for wiring
from dms_executor import onto_view as onto_view  # dms#284, for wiring
from dms_executor import profile_card as profile_card  # PROFILE-CARD-01, for wiring
from dms_executor.abstain import (
    backstop_missing_ticket,
    build_abstain,
    refuse_ungranted_answer,
)
from dms_executor.acl import (
    SessionContext,
    SourceGrant,
    intersect_space_grants,
    mint_manifest_for_session,
    resolve_session_acl,
)
from dms_executor.ao_compile import ao_compile_resilient, compile_source, space_compile_tables
from dms_executor.auto_onto import after_landing as auto_onto_after_landing
from dms_executor.auto_onto import job as auto_onto_job
from dms_executor.auto_onto import latest_job as auto_onto_latest_job
from dms_executor.batch_ingest import ingest_batch
from dms_executor.bronze import (
    IngestReceipt,
    bronze_source_counts_by_space,
    ingest_csv_bytes,
    ingest_csv_file,
    list_bronze_tables,
    list_source_pulls,
    write_bronze_rows,
)
from dms_executor.bronze_sheet_ask import (
    bronze_grant_abstain,
    bronze_lane_table,
    bronze_sheet_lane_enabled,
    maybe_bronze_sheet_ask,
)
from dms_executor.connectors import connector_tables
from dms_executor.contract_infer import infer_contract
from dms_executor.create_app_run import (
    app_preview as create_app_preview_html,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    chain_answer as create_app_chain_answer_run,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    chain_app as create_app_chain_run,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    confirm_app as create_app_confirm_run,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    contract_body as create_app_contract_body,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    dry_run_app as create_app_dry_run_run,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    generate_app as create_app_generate_run,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    publish_app as create_app_publish_run,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    query_app as create_app_query_run,  # noqa: F401 - re-exported
)
from dms_executor.create_app_run import (
    read_app as create_app_read_run,  # noqa: F401 - re-exported
)
from dms_executor.create_context import (
    context_enabled as create_context_enabled,
)
from dms_executor.create_context import (
    list_visible as create_context_list,
)
from dms_executor.create_context import (
    save_chat as create_context_save_chat,
)
from dms_executor.create_context import (
    save_project as create_context_save_project,
)
from dms_executor.create_context import (
    share as create_context_share,
)
from dms_executor.create_surface import (
    confirm_final as create_confirm_final,
)
from dms_executor.create_surface import (
    draft_events as create_draft_events,
)
from dms_executor.create_surface import (
    draft_owner as create_draft_owner,
)
from dms_executor.create_surface import (
    generate_artifact as create_generate_artifact,
)
from dms_executor.create_surface import (
    improve_artifact as create_improve_artifact,
)
from dms_executor.create_surface import (
    read_artifact as create_read_artifact,
)
from dms_executor.create_surface import (
    read_guide as create_read_guide,
)
from dms_executor.create_surface import (
    restore_version as create_restore_version,
)
from dms_executor.create_surface import (
    save_guide as create_save_guide,
)
from dms_executor.create_surface import (
    start_session as create_start_session,
)
from dms_executor.db_connector import (
    DEFAULT_MAX_ROWS,
    SourceConfig,
    SourceConnectionError,
    UnknownSourceTable,
    ingest_source_database,
    list_source_keys,
    tls_mode,
)
from dms_executor.demo_ask import (
    answer_demo_question,
    customer_scope_askback,
    is_rules_off_envelope,
    normalize_ask_question,
    with_grounded_scope,
)
from dms_executor.demo_grants import (
    DemoSessionStore,
    canonical_space_id,
    ingested_bronze_tables,
    is_demo_space,
)
from dms_executor.demo_pack import (
    curated_pack_present,  # noqa: F401 - re-exported; files-on-disk check
    curated_pack_status,  # noqa: F401 - re-exported; wiring health reads it
    is_uncertified_paraphrase,
    maybe_pack_ask,
    maybe_uncertified_refuse_ask,
)
from dms_executor.demo_warehouse import (
    DEMO_TABLES,
    SERVING_DIALECT,
    ReservedParamError,
    connect_serving,
    ensure_demo_warehouse,
    execute_sql,
    read_health_engine_clock,
    sql_has_reserved_as_of,
    stamp_engine_clock,
    warehouse_path,
)
from dms_executor.envelope import (
    RESERVED_PARAM_AS_OF,
    assert_envelope_valid,
    build_answer_envelope,
    chart_from_rows,
    normalize_contributing_sources,
    reserved_as_of_abstain,
)
from dms_executor.fde_advisor import advise as fde_advise
from dms_executor.fde_advisor import measure_facts as fde_measure_facts
from dms_executor.gen_path_refuse import GRANT_UNREADABLE
from dms_executor.generative_ask import (
    maybe_generative_ask,
    path_miss_envelope,
    untyped_numeric_reason,
    with_served_attribution,
)
from dms_executor.grant_struct import (
    customer_grant_reason,
    relation_gap,
    serve_gap,
    sql_refusal_envelope,
)
from dms_executor.insight_proof import demote_insight, insight_proof_enabled, prove_for_space
from dms_executor.insight_register import (
    confirm_pin,
    demote_replay,
    list_pinned,
    pin_space,
    preview_pin,
    replay_pin,
    revoke_pin,
    token_space,
)
from dms_executor.lake_registry import (
    SERVING_DEADLINE_EXCEEDED_REASON,
    SERVING_DEADLINE_RESERVE_REASON,
    SERVING_ERRORS,
    AskControl,
    IngestWaitTimeout,
    ServingDeadlineExceeded,
    ServingDeadlineReserve,
    ServingLeaseCap,
    ServingLeaseQueueFull,
    ServingWaitCancelled,
    ask_disconnected,
    ask_lake_hold,
    ask_took_serving_lease,
    bind_ask_control,
    bind_ask_deadline,
    block_serving_lease,
    current_ask_control,
    ingest_after_readers,
    raise_if_ask_stopped,
    reset_ask_control,
    reset_ask_deadline,
    reset_serving_lease_block,
    serving_deadline_missed,
    serving_deadline_s,
)
from dms_executor.learned_memory import MemoryDisabled as LearnedMemoryDisabled
from dms_executor.learned_memory import MemoryRefused as LearnedMemoryRefused
from dms_executor.learned_memory import confirm as learned_confirm
from dms_executor.library_tree import build_library_tree
from dms_executor.manifest import (
    ManifestMinter,
    OpenVaultTokenError,
    SecurityEvent,
    SessionAcl,
    SubmitError,
    classify_submit_error,
    match_service_bearer,
    should_rement,
)
from dms_executor.ml_studio import (  # noqa: F401 - re-exported
    RunBusy as MlRunBusy,
)
from dms_executor.ml_studio import (
    read_run as ml_read_run,  # noqa: F401 - re-exported
)
from dms_executor.ml_studio import (
    start_run as ml_start_run,  # noqa: F401 - re-exported
)
from dms_executor.name_echo import (
    begin_grant_turn,
    end_grant_turn,
    hide_echo,
    note_turn_grants,
    turn_grants,
)
from dms_executor.onto_propose import propose_space_ontology
from dms_executor.openvault_discovery import local_start_command, probe_openvault
from dms_executor.period_end import period_end, set_period_end  # noqa: F401 - re-exported
from dms_executor.pipeline_loader import (
    load_pipeline_by_name,
    load_pipeline_yaml,
    validate_pipeline_dict,
)
from dms_executor.plain_figures import (
    missing_prompts,  # noqa: F401 - re-exported; wiring health reads it
)
from dms_executor.promote import (
    LakeBusy,
    latest_promote_receipt,
    run_promote,
    sign_gold_metric,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported (DMS-JOBS-01)
    JobRefused as QueryJobRefusedError,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported
    JobsBusy as QueryJobsBusyError,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported
    cancel as query_job_cancel,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported
    enabled as query_jobs_enabled,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported
    read as query_job_read,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported
    rows as query_job_rows,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported
    submit as query_job_submit,
)
from dms_executor.query_jobs import (  # noqa: F401 - re-exported
    wait_events as query_job_wait_events,
)
from dms_executor.result_store import ResultNotFound
from dms_executor.result_store import download as download_stored_result
from dms_executor.result_store import page as page_stored_result
from dms_executor.reveal import (
    allowlisted_roots,
    is_filesystem_uri,
    resolve_allowlisted_file,
    reveal_path,
)
from dms_executor.session_followup import maybe_followup, snapshot_turn, turn_key
from dms_executor.source_links import verify_source_links
from dms_executor.space_bench import (
    ask_failed_envelope,
    check_gold_sql,
    execute_gold,
    guard_benchmark_write,
    run_items,
    tally,
)
from dms_executor.space_knowledge import (
    approve_note as approve_space_knowledge_note,  # noqa: F401 - re-exported
)
from dms_executor.space_knowledge import (
    list_notes as list_space_knowledge_notes,  # noqa: F401 - re-exported
)
from dms_executor.space_knowledge import (
    propose_note as propose_space_knowledge_note,  # noqa: F401 - re-exported
)
from dms_executor.space_knowledge import (
    revise_note as revise_space_knowledge_note,  # noqa: F401 - re-exported
)
from dms_executor.space_ontology import (
    REASON_STORE_UNAVAILABLE,
    bronze_catalog,
    check_sql_against_space,
    derive_and_store,
    derive_upload_catalog,
    load_space_ontology,
    ontology_store,
    set_ontology_store,
    source_identity,
    space_ontology_views,
    stored_catalogs,
    stored_catalogs_by_source,
)
from dms_executor.sql_currency import tables_read as tables_read_by_sql
from dms_executor.sql_currency import tables_read_checked as tables_read_checked_by_sql
from dms_executor.sql_loop import apply_sql_credit, extract_dialect
from dms_executor.stated_values import (
    bind_ask_values,
    bind_value_groups,
    missing_filter_value_reason,
    normalise_filter_values,
    reset_ask_values,
)
from dms_executor.stock_forecast import (
    run_forecast as forecast_run,  # noqa: F401 - re-exported
)
from dms_executor.tag_check import TagCheck
from dms_executor.tag_check import refusal_text as tag_refusal_text
from dms_executor.tag_check import sample_digest as tag_sample_digest
from dms_executor.total_guard import repeated_input_reason
from dms_executor.triage import classify_bytes, classify_grid, classify_path
from dms_executor.verified_queries import (
    list_verified_queries,
    maybe_save_checked_sql,
    maybe_verified_ask,
    openvault_embedder,
    preview_adjusted_sql,
    register_verified_query,
    run_gated_sql,
    save_steward_adjusted,
)
from dms_executor.warehouse_browse import (
    list_promote_targets,
    list_warehouse_tables,
    preview_bronze_table,
    preview_warehouse_table,
)
from dms_executor.warehouse_identity import (
    ask_lake,
    bronze_missing_from_serving,
    identity_check,
    ingest_warehouse_path,
    serving_sync_state,
    serving_warehouse_path,
    sync_bronze_to_serving,
)
from dms_executor.xlsx_orch import run_crosscheck, run_extract, run_golden

logger = logging.getLogger(__name__)


def _grant_name_ok(name: str) -> bool:
    """One or two identifier parts. A digit-first part is not granted.

    ``bronze.2024_sales`` made Cortex refuse the whole Space manifest. Unicode
    letters stay: DuckDB keeps "Ä" and "ä" as two tables, and a grant check
    that drops them cannot serve a granted Unicode table.
    """
    parts = str(name).split(".")
    if not 1 <= len(parts) <= 2:
        return False
    for part in parts:
        if not part or not (part[0].isalpha() or part[0] == "_"):
            return False
        if any(not (c.isalnum() or c == "_") for c in part):
            return False
    return True


#: The demo tenant and its single steward. Real multi-tenancy arrives with the
#: Postgres control plane (P-DMS-2); until then every session is this user.
DEMO_TENANT_ID = "tenant_demo"
DEMO_USER_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


def default_readable_tables(granted: list[str], *, space_id: str | None) -> list[str]:
    """What a turn reads when nothing was ticked.

    A seeded demo Space (and no Space) reads the demo spine only. A Space
    created for its own data reads the tables it was granted: its bronze,
    not the demo spine. Never wider than ``granted``.
    """
    if is_demo_space(space_id):
        return [t for t in granted if t in DEMO_TABLES]
    return list(granted)


# CONNECT-ASK-04: the statement a Yes confirmed, for the one ask that re-runs it.
_HELD_STATEMENT: ContextVar[str | None] = ContextVar("dms_held_statement", default=None)


def _insights_compute_seam(
    cortex: Any,
    question: str,
    *,
    session_id: str | None,
    space_id: str | None,
    ontology: dict[str, Any],
) -> dict[str, Any] | None:
    """Ask-path planner: Cortex Insights generate + ranking. Never /dms/query.

    Calls ``compute_insights`` only. Fakes without that method miss (no
    ``compute_query``, so no leftover /dms/query). Timeout is the Insights
    bound inside the client, not the 120s contract timeout. Pre-gates still
    run because this stays a callable — ``maybe_generative_ask`` returns
    early on ``compute is None`` before paraphrase and _UNSURE_ASK.
    """
    held = _HELD_STATEMENT.get()
    if held is not None:
        # CONNECT-ASK-04: a Yes on held SQL. No model writes anything; the
        # confirmed statement stands where generated SQL stands, so every
        # check after generation reads it exactly as it reads model SQL.
        return {"query_sql": held, "plan_source": "ontology_plan"}
    fn = getattr(cortex, "compute_insights", None)
    if not callable(fn):
        return None
    onto: dict[str, Any] | None = ontology
    feedback = None
    route_hint = None
    floor_timeout: float | None = None
    asked = question
    examples = ""
    defs = ""
    knowledge = ""
    skill = ""
    ai_rows: list[dict[str, Any]] = []
    # vq_examples is a writer prompt, not an Insights field. Pin 279cbd85
    # stays quiet because the key is removed before the POST.
    # verified_examples is the same kind of lift: question text, not a body field.
    from cortex_client.insights import VERIFIED_EXAMPLES_FIELD

    _hidden = {
        "sql_loop_feedback",
        "sql_vote_prompt",
        "sql_vote_kind",
        "vq_examples",
        "governed_definitions",
        "space_knowledge",
        "skill_context",
        "route_hint",
        "floor_timeout_s",
        "floor_cache",
        "sql_vote_system",
        "sql_vote_messages",
    }
    if isinstance(ontology, dict) and (
        _hidden.intersection(ontology) or VERIFIED_EXAMPLES_FIELD in ontology
    ):
        from cortex_client.compute import lift_verified_examples

        lifted, ai_rows = lift_verified_examples(ontology)
        if isinstance(lifted, dict) and _hidden.intersection(lifted):
            raw = lifted.get("sql_loop_feedback")
            feedback = raw if isinstance(raw, dict) else None
            hint = lifted.get("route_hint")
            if hint in {"escalate", "reason"}:
                route_hint = hint
            raw_timeout = lifted.get("floor_timeout_s")
            floor_timeout = (
                float(raw_timeout)
                if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool)
                else None
            )
            vote_prompt = lifted.get("sql_vote_prompt")
            if isinstance(vote_prompt, str) and vote_prompt.strip():
                asked = vote_prompt
            raw_examples = lifted.get("vq_examples")
            if isinstance(raw_examples, str) and raw_examples.strip():
                examples = raw_examples.strip()
            raw_defs = lifted.get("governed_definitions")
            if isinstance(raw_defs, str) and raw_defs.strip():
                defs = raw_defs.strip()
            raw_knowledge = lifted.get("space_knowledge")
            if isinstance(raw_knowledge, str) and raw_knowledge.strip():
                knowledge = raw_knowledge
            raw_skill = lifted.get("skill_context")
            if isinstance(raw_skill, str) and raw_skill.strip():
                skill = raw_skill
            onto = {k: v for k, v in lifted.items() if k not in _hidden}
        else:
            onto = lifted
    from cortex_client.ask_clock import ask_lean_trim

    if ask_lean_trim():
        from dms_executor.ask_lean import apply_prompt_trim

        defs, examples, onto = apply_prompt_trim(question, defs, examples, onto)
    if examples:
        asked = f"{asked.rstrip()}\nExamples:\n{examples}"
    if defs:
        asked = f"{asked.rstrip()}\n{defs}"
    if ai_rows:
        from dms_executor.ai_first import understand_question

        asked = str(understand_question(asked, examples=ai_rows)["question"])
    if knowledge:
        # After the question, the examples, and any AI-first rewrite. The
        # posted ontology does not carry this key.
        asked = f"{asked.rstrip()}{knowledge}"
    if skill:
        asked = f"{asked.rstrip()}{skill}"
    try:
        kwargs: dict[str, Any] = {
            "session_id": session_id,
            "space_id": space_id,
            "ontology": onto,
        }
        if feedback is not None:
            kwargs["sql_feedback"] = feedback
        if route_hint in {"escalate", "reason"}:
            kwargs["route_hint"] = route_hint
        if floor_timeout is not None:
            # The floor sized this call to the time still inside the ask
            # deadline. A non-positive slice does not start a 60s generate.
            if floor_timeout <= 0:
                return {"insights_fail": "serving_deadline_reserve"}
            kwargs["timeout"] = floor_timeout
        else:
            from cortex_client.ask_clock import model_leg_budget_s

            left = model_leg_budget_s()
            if left is not None and left <= 0:
                # Do not spend the ask-back reserve on another generate. The
                # existing unsure abstain is what offer_reconfirm turns into a card.
                return {"unsure": True}
            if left is not None:
                kwargs["timeout"] = left
        try:
            return fn(asked, **kwargs)
        except TypeError:
            return fn(
                asked,
                session_id=session_id,
                space_id=space_id,
                ontology=onto,
            )
    except (
        ServingLeaseCap,
        ServingLeaseQueueFull,
        ServingWaitCancelled,
        ServingDeadlineExceeded,
        ServingDeadlineReserve,
    ):
        raise
    except Exception as exc:  # noqa: BLE001 — miss into contract ask, do not 503
        if ask_disconnected():
            raise ServingWaitCancelled() from exc
        interrupted = type(exc).__name__ == "InterruptException"
        if interrupted or serving_deadline_missed():
            raise ServingDeadlineExceeded() from exc
        if ask_took_serving_lease() and _is_timeout_exc(exc):
            raise ServingDeadlineExceeded() from exc
        return None


def _is_timeout_exc(exc: BaseException) -> bool:
    name = type(exc).__name__
    return name in {
        "TimeoutError",
        "TimeoutException",
        "ReadTimeout",
        "ConnectTimeout",
        "WriteTimeout",
        "PoolTimeout",
    }


def _seen(
    seen: list[dict[str, Any] | None], payload: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Record the Insights payload for SERVED-ATTR-01, then pass it on."""
    seen.append(payload)
    return payload


def _same_file(a: Path, b: Path | None) -> bool:
    """True when ``a`` and ``b`` name one file (case and separators aside on Windows)."""
    if b is None:
        return False
    try:
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve()))
    except OSError:
        return False


@lru_cache(maxsize=4)
def _demo_ontology_at(path: str, _mtime_ns: int, _size: int) -> Any:
    """The demo ontology over one lake file state. Read only: callers never mutate it."""
    from dms_executor.ontology import demo_ontology

    return demo_ontology(Path(path))


ASK_DEADLINE_HARD_CAP_S = 600.0


def effective_serving_deadline_s() -> float:
    """Honor configured DMS_SERVING_DEADLINE_S up to ASK_DEADLINE_HARD_CAP_S.

    Falls back to serving_deadline_s() when unset or invalid, and logs a warning
    whenever the configured value is capped so limits are never silent.
    """
    import math

    raw = os.environ.get("DMS_SERVING_DEADLINE_S")
    if raw is None or not raw.strip():
        return serving_deadline_s()
    try:
        value = float(raw)
    except ValueError:
        return serving_deadline_s()
    if not math.isfinite(value) or value <= 0:
        return serving_deadline_s()
    if value > ASK_DEADLINE_HARD_CAP_S:
        logging.getLogger(__name__).warning(
            "serving_deadline_capped requested_s=%s effective_s=%s",
            value,
            ASK_DEADLINE_HARD_CAP_S,
        )
        return ASK_DEADLINE_HARD_CAP_S
    return value


class Executor:
    """Serving engine + manifest-aware submit path."""

    def __init__(
        self,
        *,
        cortex: CortexClient | None = None,
        minter: ManifestMinter | None = None,
        warehouse_path: Path | str | None = None,
        dialect: str | None = SERVING_DIALECT,
        openvault_url: str | None = None,
        fetch_key_on_start: bool = False,
        session_store: Any | None = None,
    ) -> None:
        self._cortex = cortex
        self._minter = minter or ManifestMinter(openvault_url=openvault_url)
        self._preferred_openvault_url = openvault_url
        self._warehouse = Path(warehouse_path) if warehouse_path else None
        self.dialect = dialect
        self._bound_sessions: set[str] = set()
        self._turns: dict[tuple[str, str], dict[str, Any]] = {}
        # The asker id for learned-memory confirms. Empty until wiring sets it.
        self.learned_asker = ""
        # The Space boundary reads its facts from here. Defaults to the DR-0002
        # seed so the boundary holds without Postgres; swap for a Postgres-backed
        # store when P-DMS-2 lands, without touching the serving path.
        self._session_store = session_store or DemoSessionStore(
            # Bound to this Executor's warehouse, not the process-wide default,
            # so an Executor pointed at another warehouse grants that one's
            # uploads rather than the demo warehouse's.
            uploads=lambda: ingested_bronze_tables(self._warehouse),
            warehouse=self._warehouse,
        )
        if fetch_key_on_start:
            self.startup()

    def startup(self) -> None:
        """Fetch OpenVault intermediate signing key into memory only."""
        from dms_executor.sql_parse import warm_serving_dialect

        warm_serving_dialect(SERVING_DIALECT)
        ensure_demo_warehouse(self._warehouse)
        resolved, start_cmd = probe_openvault(preferred_url=self._preferred_openvault_url)
        if resolved:
            self._minter.openvault_url = resolved
            try:
                self._minter.fetch_intermediate()
                logger.info(
                    "executor startup: OpenVault %s — intermediate signing key loaded",
                    resolved,
                )
                return
            except Exception as exc:  # noqa: BLE001 — demo can run without OV
                logger.warning(
                    "executor startup: OpenVault reachable at %s but key fetch failed: %s",
                    resolved,
                    exc,
                )
                return
        logger.warning(
            "OpenVault offline — demo continues without signed manifests; start via: %s",
            start_cmd or local_start_command(),
        )

    def close(self) -> None:
        from dms_executor.schema_context import stop_index_builds

        stop_index_builds()
        self._minter.close()
        self._bound_sessions.clear()
        self._turns.clear()
        from dms_executor.lake_registry import close_lakes

        close_lakes()

    def begin_client_watch(self) -> tuple[Any, AskControl]:
        """Bind the ask-thread cancel flag. The route sets ``disconnected``."""
        ctrl = AskControl()
        return bind_ask_control(ctrl), ctrl

    def end_client_watch(self, token: Any) -> None:
        reset_ask_control(token)

    def _store_turn(
        self, session_id: str | None, space_id: str | None, env: dict[str, Any]
    ) -> None:
        from dms_executor.confidence import finalize_confidence

        finalize_confidence(env)
        key = turn_key(session_id, space_id)
        if key is None:
            return
        snap = snapshot_turn(env)
        if snap is None:
            self._turns.pop(key, None)
            return
        self._turns[key] = snap

    def execute(
        self, sql: str, *, grantable: set[str] | None = None
    ) -> list[dict[str, Any]]:
        if sql_has_reserved_as_of(sql):
            raise ReservedParamError(RESERVED_PARAM_AS_OF)
        # HARNESS-SEC-01 does not replace this gate. serve_gap is the rule 16
        # allow-list, and it refuses table functions guard_sql cannot name.
        gap = serve_gap(
            sql,
            grantable=set(grantable or ()),
            dialect=self.dialect,
        )
        if gap:
            raise SecurityEvent(gap, gap)
        ensure_demo_warehouse(self._warehouse)
        return execute_sql(sql, path=self._warehouse, product=True)

    def answer_user_sql(
        self,
        sql: str,
        *,
        space_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """User SQL. A real $as_of placeholder is ABSTAIN and is not executed."""
        if sql_has_reserved_as_of(sql):
            return reserved_as_of_abstain(
                space_id=space_id,
                session_id=session_id,
                route="user_sql",
                question=sql,
            )
        try:
            grants = set(self.grantable_tables(space_id=space_id))
        except Exception:  # noqa: BLE001 -- refuse closed, do not run the SQL
            grants = set()
        gap = serve_gap(sql, grantable=grants, dialect=self.dialect)
        if gap:
            return sql_refusal_envelope(
                reason=gap,
                shown=customer_grant_reason(gap),
                space_id=space_id,
                session_id=session_id,
                route="user_sql",
                question=None,
            )
        rows = self.execute(sql, grantable=grants)
        env = build_answer_envelope(
            answer_id="ans_user_sql",
            text="Query result.",
            badge="L2_VALIDATED",
            rows=rows,
            sql_used=sql,
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="user_sql",
            question=sql,
        )
        stamp_engine_clock(env)
        assert_envelope_valid(env)
        return env

    def demo_ask(
        self,
        question: str,
        *,
        space_id: str | None = None,
        allow_live: bool = True,
    ) -> dict[str, Any] | None:
        """Demo router for a demo Space. A customer Space does not use it.

        ``allow_live`` is false on the demo-fallback path, so a failed live
        ask cannot be replaced by another live call or by demo rows. None
        means a customer Space whose grant can still be asked on the live
        path. ``DMS_RULES_OFF`` returns an ask-back, and a model client
        takes the AI path instead of serving that card.
        """
        from dms_core.people_map import space_map_store

        if is_demo_space(space_id) and not space_map_store().has_space_ops(space_id):
            ensure_demo_warehouse(self._warehouse)
            env = answer_demo_question(question, space_id=space_id)
            if allow_live and self._cortex is not None and is_rules_off_envelope(env):
                return self.live_ask(question, space_id=space_id)
            return env
        if not allow_live:
            return None
        try:
            granted = self.grantable_tables(space_id=space_id)
        except Exception:  # noqa: BLE001 -- no demo rows when the grant cannot be read
            return customer_scope_askback(
                question,
                space_id=space_id,
                missing="its grant could not be read",
            )
        if not granted:
            return customer_scope_askback(
                question,
                space_id=space_id,
                missing="it has no granted table",
            )
        from dms_core.people_map import space_map_store

        if self._cortex is None and not space_map_store().has_space_ops(space_id):
            return None
        return self.live_ask(question, space_id=space_id)

    def mint_manifest(self, session: SessionContext | SessionAcl) -> Any:
        if isinstance(session, SessionAcl):
            return self._minter.mint_manifest(session)
        return mint_manifest_for_session(self._minter, session)

    def grantable_tables(self, *, space_id: str | None) -> list[str]:
        """Tables this Space may read at all, before any grounding selection.

        ``None`` means no Space was chosen, which is the personal context: the
        demo set stands. A Space id that exists grants what DR-0002 gave it. A
        Space id that does not exist grants nothing - an unknown Space must not
        widen into full warehouse access, which is what made the label
        decorative.
        """
        from dms_core.request_owner import may_use_space, person_bound

        if not may_use_space(space_id):
            # SPACE-ACCESS-01: a signed-in person reads their own Spaces, and the
            # company-wide scope is every Space's tables.
            note_turn_grants(self, space_id, [])
            return []
        if space_id is None:
            # The demo set plus anything uploaded. An upload has no data_sources
            # row, so it is grantable only through the store — without this,
            # grounding on your own file outside a Space had nothing to grant.
            # A table granted to a connected Space is not part of that personal
            # context: no Space must not inherit another Space's grant.
            from dms_core.control_plane.connect_grants import connected_table_names

            connected = connected_table_names()
            uploaded = {
                g.table_name
                for g in self._session_store.list_user_source_grants(
                    DEMO_TENANT_ID, DEMO_USER_ID
                )
                if g.table_name
                and g.table_name not in DEMO_TABLES
                and g.table_name not in connected
            }
            granted = sorted({*DEMO_TABLES, *uploaded})
            # NAME-ECHO-01: the scrub reads this set; it never derives its own.
            note_turn_grants(self, space_id, granted)
            return granted
        ctx = intersect_space_grants(
            self._session_store,
            tenant_id=DEMO_TENANT_ID,
            user_id=DEMO_USER_ID,
            space_id=space_id,
            # Only the grant set is read back here; the real session id is
            # assigned by demo_acl, which knows the grounding scope too.
            session_id="_grantable_probe",
            pool_id="default",
        )
        granted = sorted(resolve_session_acl(ctx).row_predicates)
        # F-c: one granted name that breaks the SHARED NAMING RULE (a legacy
        # ``bronze.2024_sales``) made ``cortex_row_predicates`` refuse the whole
        # Space's manifest, so every ask abstained ``submit_failed``. Such a table
        # is not grantable (new ingests never create one); it is named, not hidden.
        bad = [t for t in granted if not _grant_name_ok(t)]
        if bad:
            logger.warning(
                "space %s: not granting %s (name breaks the naming rule; re-ingest to rename)",
                space_id,
                ", ".join(bad),
            )
        granted = [t for t in granted if t not in bad]
        from dms_core.people_map import VIRTUAL_MAP_TABLES, current_caller, space_map_store

        smap = space_map_store()
        caller_id = current_caller() or getattr(self, "learned_asker", None)
        allowed_map, denied_map = (
            smap.allowed_and_denied_tables(space_id, caller_id)
            if smap.has_space_ops(space_id)
            else (set(), set())
        )
        # PEOPLE-MAP-GRANT-01: who works here is not a data grant. The directory
        # tables join a grant that exists; they never make one.
        if smap.has_space_ops(space_id) and (
            granted or allowed_map or smap.list_inplace_sources(space_id)
        ):
            extra_tables: set[str] = set(VIRTUAL_MAP_TABLES) | set(allowed_map)
            for cfg in smap.list_inplace_sources(space_id):
                if cfg.mode == "daily":
                    continue  # its copy is a lake table and is granted as one
                if smap.can_person_query_source(space_id, cfg.source_id, caller_id):
                    try:
                        from dms_executor.inplace_query import introspect_inplace_source

                        info = introspect_inplace_source(cfg, secret_resolver=self.source_login)
                        extra_tables.update(t["name"] for t in info["tables"].values())
                    except Exception:
                        extra_tables.update(
                            t if "." in t else f"{cfg.alias}.{t}" for t in cfg.tables
                        )
            filtered = [
                t
                for t in granted
                if t.casefold() not in denied_map and t.casefold().split(".")[-1] not in denied_map
            ]
            if person_bound():
                extra_tables = self._not_in_other_spaces(extra_tables, granted)
            granted = sorted({*filtered, *(t for t in extra_tables if _grant_name_ok(t))})
        # NAME-ECHO-01: the scrub reads this set; it never derives its own.
        note_turn_grants(self, space_id, granted)
        return granted

    def _not_in_other_spaces(self, names: set[str], granted: list[str]) -> set[str]:
        """``names`` without the lake tables this Space was never granted.

        SPACE-ACCESS-01: a steward types table names into the people map and into a
        connected source. Those describe a table; naming one that sits in the lake
        for another Space must not grant it.
        """
        from dms_executor.ai_floor_direct import Db

        held = {t.casefold() for t in granted}
        lake: set[str] = set()
        try:
            for path in {self._ask_lake(), self._engine_lake()} - {None}:
                if path is None or not Path(path).is_file():
                    continue
                with Db(Path(path), SERVING_DIALECT) as db:
                    lake |= {t.casefold() for t in db.tables()}
        except Exception:  # noqa: BLE001 - a lake that cannot be listed adds nothing
            return set()
        others = lake - held
        # The Space catalog also matches a lake table by its bare name and by ``main.``.
        bare = {t.rsplit(".", 1)[-1] for t in others}
        closed = others | bare | {f"main.{t}" for t in bare}
        return {t for t in names if t.casefold() in held or t.casefold() not in closed}

    def lake_path(self) -> Path | None:
        """The lake file asks are answered from, which is where a copy goes."""
        return ask_lake(self._warehouse)

    def source_login(self, cred_ref: str) -> tuple[str, str]:
        """User and password of a connected source, from OpenVault, for one connection."""
        from dms_executor.connectors import secret_fields

        fields = secret_fields(self._minter.resolve_credential(cred_ref))
        return fields["user"], fields["password"]

    def demo_acl(
        self,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        tables: list[str] | None = None,
    ) -> SessionAcl:
        """Session ACL for this turn, optionally narrowed to chosen tables.

        ``row_predicates`` keys *are* the readable set — the manifest is what
        Cortex enforces — so grounding a question in specific files is not a
        hint passed alongside the question, it is a smaller manifest. A question
        grounded in ``transactions`` cannot read ``suppliers`` because the
        engine will refuse the SQL, not because the prompt asked it nicely.

        A selected table that cannot be granted is **refused, not dropped**.
        Dropping it silently emptied the selection, and an empty selection fell
        back to the full set — so ticking one uploaded file, which is never in
        the demo set, granted the entire demo warehouse while the UI read
        "Grounded in 1 file". Widening silently is the defect; refusing loudly
        is acceptable (R-0005), provided the refusal names what to do next.

        No selection at all still means no narrowing. "Ground in nothing" is not
        the same request as "ground in something I cannot have".

        With a ``space_id`` the grantable set is the Space's grants, not the
        whole warehouse (DR-0002). Without one the caller is outside any Space
        and the demo set stands - that is the personal context, not a boundary
        being skipped.
        """
        grantable = self.grantable_tables(space_id=space_id)
        selection = [t for t in (tables or []) if t]
        ungrantable = [t for t in selection if t not in grantable]
        if ungrantable:
            raise GroundingRefused(ungrantable=ungrantable, grantable=grantable)
        # An upload is grantable on request but is not part of the default
        # readable set: asking with nothing ticked must not quietly widen the
        # manifest to every file anyone has ever uploaded.
        default_readable = default_readable_tables(grantable, space_id=space_id)
        readable = selection or default_readable
        # A different manifest must be a different bound session — reusing the id
        # would serve the question under whatever manifest happened to be bound
        # first. That guard covered the grounding scope but not the Space, so
        # switching Space inside one chat was served under the Space bound
        # first: the boundary held at mint time and leaked at bind time.
        base = session_id or f"ses_{uuid4().hex[:16]}"
        parts = []
        if space_id:
            parts.append(f"space:{space_id}")
        if selection:
            parts.append(f"scope:{'+'.join(sorted(selection))}")
        sid = f"{base}::{'::'.join(parts)}" if parts else base
        return SessionAcl(
            session_id=sid,
            org_id="tenant_demo",
            space_id=space_id,
            row_predicates={t: "TRUE" for t in readable},
            allowed_paths=[],
            pool_id="default",
            ttl_seconds=900,
        )

    def _mint_for_bind(self, acl: SessionAcl) -> Any:
        """Mint the signed manifest. Flag on attaches the Space catalog off-signature.

        The demo Space and the flag-off path return the minted object unchanged.
        """
        manifest = self._minter.mint_manifest(acl)
        from dms_executor.space_catalog_manifest import (
            load_space_catalog_ontology,
            session_space_catalog,
            space_catalog_enabled,
            stamp_manifest,
        )

        if not space_catalog_enabled() or is_demo_space(acl.space_id):
            return manifest
        onto = load_space_catalog_ontology(acl.space_id)
        catalog = session_space_catalog(onto, list(acl.row_predicates))
        signature = self._minter.sign_space_catalog(
            catalog,
            space_id=acl.space_id or "",
            session_id=acl.session_id,
        )
        return stamp_manifest(manifest, catalog, signature)

    def bind_session(self, session: SessionContext | SessionAcl) -> Any:
        """Mint + submit plan.kind=session_bind (C4-min). Timed as ``session_bind``."""
        from cortex_client.ask_clock import span

        with span("session_bind"):
            return self._bind_session(session)

    def _bind_session(self, session: SessionContext | SessionAcl) -> Any:
        if self._cortex is None:
            raise RuntimeError("CortexClient required for bind_session")
        acl = session if isinstance(session, SessionAcl) else resolve_session_acl(session)
        manifest = self._mint_for_bind(acl)
        req = SubmitRequest(
            pool=PoolSpec(id=acl.pool_id),
            plan={"kind": "session_bind"},
            body={},
            manifest=manifest,
        )
        try:
            result = self._cortex.submit(req)
        except Exception as exc:  # noqa: BLE001
            err = classify_submit_error(exc)
            if should_rement(err.code):
                self._minter.invalidate(acl.session_id)
                manifest = self._mint_for_bind(acl)
                req = SubmitRequest(
                    pool=PoolSpec(id=acl.pool_id),
                    plan={"kind": "session_bind"},
                    body={},
                    manifest=manifest,
                )
                try:
                    result = self._cortex.submit(req)
                except Exception as exc2:  # noqa: BLE001
                    err2 = classify_submit_error(exc2)
                    raise AskServiceError(err2.code, err2.detail) from exc2
            else:
                raise AskServiceError(err.code, err.detail) from exc
        ok = getattr(result, "ok", None)
        status = getattr(result, "status", None)
        if ok is False or (status is not None and status not in ("bound", "ok")):
            code = status or "session_bind_failed"
            # Carry the engine's own message. This used to raise
            # f"status={status!r}" and drop ``result.error`` on the floor, so a
            # submit that failed because it *timed out* arrived indistinguishable
            # from one refused on policy - which is how #43 stayed misdiagnosed:
            # the diagnosis was in the field being discarded.
            reason = getattr(result, "error", None)
            detail = f"status={status!r}"
            if reason:
                detail = f"{detail} error={reason}"
            raise AskServiceError(str(code), detail)
        self._bound_sessions.add(acl.session_id)
        return result

    def _contract_ask(self, req: AskRequest) -> AskResponse:
        """The Cortex contract ask, timed as ``contract_ask`` (LATENCY-585)."""
        if self._cortex is None:
            raise RuntimeError("CortexClient required for the contract ask")
        from cortex_client.ask_clock import span

        with span("contract_ask"):
            return self._cortex.ask(req)

    def _submit_verified_sql(
        self,
        sql: str,
        *,
        space_id: str | None,
        session_id: str | None,
        tables: list[str] | None,
    ) -> Any:
        """Bind once, then Cortex submit of steward SQL. No local DuckDB execute."""
        acl = self.demo_acl(session_id=session_id, space_id=space_id, tables=tables)
        if acl.session_id not in self._bound_sessions:
            self.bind_session(acl)
        from cortex_client.ask_clock import span

        with span("submit_execute"):
            return self.submit_sql(sql, acl)

    def _ledger_verified_query(
        self,
        *,
        asset_sql: str,
        run_id: str,
        space_id: str | None,
        session_id: str | None,
        event_type: str = "ask.verified_query",
    ) -> Any:
        """Append a verified-ask receipt to the Cortex ledger. No local chain."""
        if self._cortex is None:
            raise RuntimeError("CortexClient required for verified ledger")
        from cortex_client.ask_clock import span

        with span("ledger_append"):
            appended = self._cortex.ledger_append(
                LedgerAppendRequest(
                    event_type=event_type,
                    payload={
                        "sql": asset_sql,
                        "run_id": run_id,
                        "space_id": space_id,
                        "session_id": session_id,
                    },
                    actor=DEMO_USER_ID,
                )
            )
        # BANK-02: where in the chain this ask's entry sits, for the audit export.
        executed_trace.record_ledger(
            getattr(appended, "entry_id", None), getattr(appended, "seq", None)
        )
        return appended

    def live_ask(
        self,
        question: str,
        *,
        space_id: str | None = None,
        session_id: str | None = None,
        tables: list[str] | None = None,
        ask_path: str | None = None,
        plan_sql_confirm: Literal["yes", "no"] | None = None,
        ask_context: str | None = None,
    ) -> dict[str, Any]:
        """``_live_ask``, then SERVED-ATTR-01 (dms#305) on whatever it returned.

        ``plan_sql_confirm`` rides on the contract ask only: it is the Yes to a
        Cortex reconfirm (``confirm_reconfirm``).

        Every ask envelope carries ``served_attribution``. When the Insights
        generate seam ran, its setup fields reach the envelope on every path,
        including the contract-ask fallback after a generative miss.
        """
        from dms_executor.confidence import note_question

        note_question(question)
        import httpx
        from cortex_client.compute import (
            begin_answer_model_calls,
            recorded_model_calls,
        )

        begin_answer_model_calls()
        from dms_executor.plain_path import begin_model_miss

        begin_model_miss()
        from cortex_client.ask_clock import (
            attach_timings,
            ensure_clock,
            note_deadline,
            release_clock,
            span,
        )

        clock_token = ensure_clock()
        # BANK-02: what actually runs for this ask is recorded as it runs, apart
        # from the envelope (see executed_trace). The caller reads it with
        # take_executed() right after this returns or raises.
        executed_trace.begin()
        from cortex_client.compute import tie_projection_enabled

        if tie_projection_enabled():
            from dms_executor.tie_projection import begin_turn

            begin_turn()
        seen: list[dict[str, Any] | None] = []
        # Whole-ask clock. Each Insights leg keeps its own 8s HTTP timeout.
        ask_budget_s = effective_serving_deadline_s()
        deadline = time.monotonic() + ask_budget_s
        note_deadline(deadline)
        deadline_tokens = bind_ask_deadline(deadline)
        # DMS-OV-WAIT-01: every OpenVault call in this ask waits inside it.
        from dms_core.ov_chat import bind_deadline as bind_ov_deadline
        from dms_core.ov_chat import reset_deadline as reset_ov_deadline

        ov_deadline_token = bind_ov_deadline(deadline)
        own_control = current_ask_control() is None
        control_token: Any = None
        ctrl = current_ask_control()
        if ctrl is None:
            ctrl = AskControl()
            control_token = bind_ask_control(ctrl)
        ctrl.deadline = deadline
        ctrl.start()
        example_token = None
        # NAME-ECHO-01: the grant set grantable_tables resolves in this turn is
        # recorded here, so the scrub and the served-SQL check read it rather
        # than opening a connection of their own.
        grant_turn = begin_grant_turn(self, space_id)
        from dms_core.control_plane.onto_data import (
            bind_ask_space,
            onto_space_scope_enabled,
            reset_ask_space,
        )

        from dms_executor.route_stamp import freeze_route

        space_token = bind_ask_space(space_id) if onto_space_scope_enabled() else None
        from dms_executor.sql_parse import bind_ask_parse, reset_ask_parse

        parse_token = bind_ask_parse()
        values_tokens = bind_ask_values()
        # LATENCY-585: the judge's provider label. Flag off records nothing.
        judge_token = None
        if os.environ.get("DMS_QUALIFIER_AI", "0").strip() == "1":
            from dms_executor.qualifier_ai import begin_judge_turn

            judge_token = begin_judge_turn()
        from dms_executor.pick_kinds import clear_offer

        clear_offer()  # F-TBD-117: no pick offer outlives the ask that made it
        try:
            from dms_executor.ai_first import ai_first_enabled, begin_example_turn
            from dms_executor.arbiter import arbiter_enabled

            if ai_first_enabled() or arbiter_enabled():
                example_token = begin_example_turn()
            try:
                try:
                    from dms_executor.ask_loop import loop_turn

                    with ask_lake_hold():
                        env = loop_turn(
                            self, question, space_id=space_id, session_id=session_id,
                            confirm=plan_sql_confirm, caller_path=ask_path,
                            live=lambda lane=None: self._live_ask(
                                question,
                                space_id=space_id,
                                session_id=session_id,
                                tables=tables,
                                ask_path=lane or ask_path,
                                seen=seen,
                                plan_sql_confirm=plan_sql_confirm,
                                ask_context=ask_context,
                            ),
                        )
                    if serving_deadline_missed():
                        raise ServingDeadlineExceeded()
                except (TimeoutError, httpx.TimeoutException) as exc:
                    if ask_disconnected():
                        raise ServingWaitCancelled() from exc
                    if ask_took_serving_lease():
                        raise ServingDeadlineExceeded() from exc
                    raise
            except OpenVaultTokenError as exc:
                # Every lane needs the signing key; no lane may relabel its absence.
                env = build_abstain(
                    reason="openvault_mint",
                    question=question,
                    stage="openvault",
                    answer_id="ans_ov_mint",
                    text=(
                        "I can't answer this: DMS could not get its OpenVault "
                        f"signing key ({exc.code}). No fallback answer was used."
                    ),
                    values=[],
                    rows=[],
                    sql_used=None,
                    assumptions=[exc.code, "no generative fallback", "no demo fallback"],
                    space_id=space_id,
                    session_id=session_id,
                    ask_mode="live",
                    route="abstain",
                )
                assert_envelope_valid(env)
            except (
                ServingLeaseCap,
                ServingLeaseQueueFull,
                ServingDeadlineExceeded,
                ServingDeadlineReserve,
            ) as exc:
                # build_abstain writes the ticket when DMS_CLOOP_B is on.
                # This exit does not log. While the envelope is built, another
                # serving open must not wait again.
                token = block_serving_lease(exc.code)
                try:
                    deadline_hit = exc.code in {
                        SERVING_DEADLINE_EXCEEDED_REASON,
                        SERVING_DEADLINE_RESERVE_REASON,
                    }
                    from dms_executor.scale_miss import enabled as scale_miss_enabled

                    if deadline_hit and scale_miss_enabled():
                        from dms_executor.scale_miss import stop_envelope

                        env = stop_envelope(
                            question,
                            space_id=space_id,
                            session_id=session_id,
                        )
                    else:
                        if exc.code == ServingLeaseQueueFull.code:
                            text = (
                                "I can't answer this right now: the serving wait "
                                f"queue is full ({exc.code}). No figure was returned."
                            )
                            answer_id = "ans_serving_lease_queue_full"
                        elif exc.code == SERVING_DEADLINE_EXCEEDED_REASON:
                            text = (
                                "I can't answer this right now: the ask ran out of "
                                "time after a serving connection was granted "
                                f"({exc.code}). No figure was returned."
                            )
                            answer_id = "ans_serving_deadline_exceeded"
                        elif exc.code == SERVING_DEADLINE_RESERVE_REASON:
                            text = (
                                "I can't answer this right now: there is not enough "
                                f"time left to start ({exc.code}). No figure was returned."
                            )
                            answer_id = "ans_serving_deadline_reserve"
                        else:
                            text = (
                                "I can't answer this right now: serving connections are "
                                f"at the cap ({exc.code}). No figure was returned."
                            )
                            answer_id = "ans_serving_lease_cap"
                        env = build_abstain(
                            reason=exc.code,
                            question=question,
                            stage="serving_lease",
                            answer_id=answer_id,
                            text=text,
                            values=[],
                            rows=[],
                            sql_used=None,
                            assumptions=[exc.code],
                            space_id=space_id,
                            session_id=session_id,
                            ask_mode="live",
                            route="abstain",
                            abstain_reason=exc.code if deadline_hit else None,
                        )
                    if deadline_hit and not scale_miss_enabled():
                        env["serving_deadline_s"] = ask_budget_s
                    assert_envelope_valid(env)
                    if not (deadline_hit and scale_miss_enabled()):
                        from dms_executor.reply_hygiene import stamp_capacity

                        def _capacity_rung(hint: str | None) -> dict[str, Any] | None:
                            fn = getattr(self._cortex, "compute_insights", None)
                            if not callable(fn):
                                return None
                            kwargs: dict[str, Any] = {}
                            if hint:
                                kwargs["route_hint"] = hint
                            got = fn(question, **kwargs)
                            return got if isinstance(got, dict) else None

                        granted = [str(name) for name in (tables or []) if str(name).strip()]
                        env = stamp_capacity(
                            env,
                            exc.code,
                            call=_capacity_rung,
                            question=question,
                            names=granted,
                            space_id=space_id,
                            session_id=session_id,
                            tables=granted,
                        )
                finally:
                    reset_serving_lease_block(token)
            # LATENCY-585: the stamps, masks and checks after the answer are a step.
            with span("answer_finalize"):
                # An answer whose served SQL reads outside the turn's grant is a
                # breach or a misread grant. It abstains; the relation is not hidden.
                refused = refuse_ungranted_answer(env, question=question, grants=turn_grants())
                if refused is not env:
                    env = refused
                    self._store_turn(session_id, space_id, env)
                stamp_engine_clock(env)
                payload = next((p for p in reversed(seen) if isinstance(p, dict)), None)
                stamped = with_served_attribution(env, payload)
                out = stamped if stamped is not None else env
                if isinstance(out, dict):
                    raw_loop = out.get("loop")
                apply_sql_credit(
                    out,
                    payload if isinstance(payload, dict) else None,
                    raw_loop if isinstance(raw_loop, list) else None,
                    dialect=extract_dialect(self.dialect),
                )
                if tie_projection_enabled():
                    from dms_executor.tie_projection import apply_on_warehouse

                    grants = turn_grants()
                    out = apply_on_warehouse(
                        out,
                        warehouse=self._warehouse,
                        dialect=extract_dialect(self.dialect) or SERVING_DIALECT,
                        question=question,
                        space_id=space_id,
                        session_id=session_id,
                        grantable=set(grants) if grants is not None else None,
                    )
                from dms_core.ask import lane_for_route
                from dms_core.pii import mask_unknown_keys

                from dms_executor.plain_path import model_silent_answer

                silent = model_silent_answer(
                    out, question=question, space_id=space_id, session_id=session_id
                )
                if silent is not out:
                    out = silent
                    self._store_turn(session_id, space_id, out)
                out["model_calls"] = recorded_model_calls()
                if judge_token is not None:
                    from dms_executor.qualifier_ai import stamp_judge_served

                    stamp_judge_served(out)
                # Lane is the route this path produced. A payload lane is not kept.
                mapped = lane_for_route(out.get("route"))
                if mapped is not None:
                    out["lane"] = mapped
                else:
                    out.pop("lane", None)
                freeze_route(out)
                masked = mask_unknown_keys(out)
                backstop_missing_ticket(masked, question=question)
                # Last step of the turn, after every loop re-attach. The grant set is
                # the one this turn resolved; none resolved grants nothing.
                if isinstance(masked, dict):
                    hide_echo(masked, "", grants=turn_grants())
                    attach_timings(masked)
                    # Flag off: this branch does not import the card module.
                    if os.environ.get("DMS_GRANT_ASKBACK", "0").strip() == "1":
                        from dms_executor.grant_askback import consider
                        from dms_executor.verified_queries import openvault_embedder

                        consider(
                            masked,
                            question=question,
                            space_id=space_id if isinstance(space_id, str) else None,
                            session_id=session_id if isinstance(session_id, str) else None,
                            warehouse=self._warehouse,
                            grantable=set(turn_grants() or ()),
                            embedder=openvault_embedder(self._cortex),
                        )
                return masked
        finally:
            if space_token is not None:
                reset_ask_space(space_token)
            if example_token is not None:
                from dms_executor.ai_first import end_example_turn

                end_example_turn(example_token)
            end_grant_turn(grant_turn)
            if own_control and control_token is not None:
                reset_ask_control(control_token)
            reset_ask_parse(parse_token)
            reset_ask_values(values_tokens)
            if judge_token is not None:
                from dms_executor.qualifier_ai import end_judge_turn

                end_judge_turn(judge_token)
            reset_ask_deadline(deadline_tokens)
            reset_ov_deadline(ov_deadline_token)
            release_clock(clock_token)

    def _live_ask(
        self,
        question: str,
        *,
        space_id: str | None = None,
        session_id: str | None = None,
        tables: list[str] | None = None,
        ask_path: str | None = None,
        seen: list[dict[str, Any] | None],
        plan_sql_confirm: Literal["yes", "no"] | None = None,
        ask_context: str | None = None,
    ) -> dict[str, Any]:
        """Mint → session_bind (once per session) → contract ask.

        ``tables`` narrows the manifest to the files the user grounded the
        question in, so the scope is enforced by the engine rather than
        suggested to the model.

        ``ask_path``: product (default) = certified-first (VQ, pack, planted
        refuse), then the generative pre-gates, then Insights generate+ranking
        (never /dms/query), then the Cortex contract ask on a miss. exact =
        VQ/pack/refuse only. generative = skip VQ/pack; past the planted refuse
        and the pre-gates it uses Insights only and fail-closes named. Isolated
        lanes miss as ABSTAIN (no Cortex mix); over HTTP they run only where the
        server sets DMS_HARNESS_ASK_PATHS.

        GEN-RESTORE-01: no lane POSTs Cortex ``/dms/query`` and no lane binds a
        keyword plan (``bind_on_miss=False`` everywhere).
        """
        from dms_core.people_map import space_map_store

        if self._cortex is None and not space_map_store().has_space_ops(space_id):
            raise RuntimeError("CortexClient required for live_ask")
        from cortex_client.ask_clock import span

        raise_if_ask_stopped()
        # F-TBD-110: no declared value group carries over from another ask or Space. The
        # turn's own ontology binds its groups once it is loaded, below.
        bind_value_groups(None)
        question = normalize_ask_question(question)
        ladder = (ask_path or "product").strip().lower()
        if ladder not in {"product", "exact", "generative"}:
            ladder = "product"
        certified_first = ladder != "generative"
        allow_gen = ladder != "exact"
        allow_cortex = ladder == "product"
        # A real Cortex client is the armed product path. Demo-pack abstains
        # must not gate it. Test fakes are not a CortexClient, so the planted
        # refuses stay in front of those asks.
        armed_product = isinstance(self._cortex, CortexClient)
        allow_follow = ladder == "product"
        allow_bronze = ladder == "product"

        # CCA-05 - settle the ambiguous filters before anything executes.
        #
        # "Rental across SEA, commercial only" against a warehouse with no
        # asset-class column runs a real query over real rows and returns a real
        # total that is not the one asked for. No check further down can tell,
        # because nothing about the number looks wrong. So the constraints are
        # bound to landed values first, and an ask whose binding cannot be
        # certified never reaches L0 at all.
        #
        # An ask that constrains none of the cascade stages does not engage it:
        # ``engaged`` is False, no trace is attached, and the question takes the
        # path it always took.
        #
        # The verified-query hook runs FIRST and is not gated. A steward
        # registered that exact question against that exact SQL, which is the
        # human certification the cascade is a substitute for on the inferred
        # path. Gating it would let a term the cascade cannot bind override a
        # person who already decided. F83: a hit still goes through Cortex
        # submit + ledger inside this method — it does not mint L0 locally.
        from dms_executor.cca.cascade import (
            CascadeOutcome,
            attach_cascade,
            cascade_abstain_envelope,
            cascade_enabled,
            run_cascade,
        )

        # One Space-grant lookup per ask. ``grantable_tables`` reads the
        # store and the lake (a serving lease), so a second lookup is a second
        # wait under lease contention. Every lane below reads this one result;
        # a failure is kept and raised again to the next caller, not retried.
        grants_once: list[list[str] | Exception] = []

        def space_grants() -> list[str]:
            if not grants_once:
                try:
                    with span("grant_read"):
                        got = self.grantable_tables(space_id=space_id)
                except Exception as exc:  # noqa: BLE001 -- kept for every caller
                    grants_once.append(exc)
                else:
                    # The list the caller received, including a name added
                    # after the method body noted its own copy.
                    note_turn_grants(self, space_id, got)
                    grants_once.append(got)
            found = grants_once[0]
            if isinstance(found, Exception):
                raise found
            return list(found)

        # GRANT-READ-02 (dms#307): read the grant once, before any Cortex or
        # model call. An unread grant is a named ABSTAIN, never an empty-schema
        # generate call. An empty grant is the same ABSTAIN on a lane with no
        # Cortex ask; on the product lane it skips Insights only, so a
        # document-only Space still reaches the manifest-bound Cortex ask. A
        # ticked table outside the grant is refused by name (R-0005), never
        # dropped while another lane answers. All of it only narrows.
        try:
            granted = space_grants()
            grant_read = True
        except (
            ServingLeaseCap,
            ServingLeaseQueueFull,
            ServingWaitCancelled,
            ServingDeadlineExceeded,
            ServingDeadlineReserve,
        ):
            raise
        except Exception:  # noqa: BLE001 -- named refusal, never the whole space
            granted, grant_read = [], False
        # FDE-SPACE-GRANT-01: a Space whose SQL source is bound has no grant
        # until a steward grants tables. Both lanes abstain. An ungranted
        # bronze name is not grounded. Flag off keeps the empty-grant fall
        # through below.
        from dms_core.control_plane.connect_grants import (
            is_connected_space,
            sql_source_bind_enabled,
        )

        if (
            grant_read
            and not granted
            and sql_source_bind_enabled()
            and space_id
            and is_connected_space(canonical_space_id(space_id))
        ):
            env = path_miss_envelope(
                question, "ungranted", space_id=space_id, session_id=session_id
            )
            self._store_turn(session_id, space_id, env)
            return env
        if not grant_read or (not granted and not allow_cortex):
            env = path_miss_envelope(
                question, GRANT_UNREADABLE, space_id=space_id, session_id=session_id
            )
            self._store_turn(session_id, space_id, env)
            return env
        if not granted:
            allow_gen = False
        selection = [t for t in (tables or []) if t]
        ungrantable = [t for t in selection if t not in set(granted)]
        if ungrantable:
            raise GroundingRefused(ungrantable=ungrantable, grantable=granted)

        from dms_executor.plain_path import picked

        if allow_gen and granted:
            from dms_core.people_map import current_caller

            from dms_executor.playbook_agent import take_playbook

            playbook_env = take_playbook(
                question,
                warehouse=ask_lake(self._warehouse),
                grantable=set(granted),
                dialect=self.dialect or SERVING_DIALECT,
                space_id=space_id,
                session_id=session_id,
                asker=current_caller() or getattr(self, "learned_asker", None) or session_id,
                secret_resolver=self.source_login,
            )
            if playbook_env is not None:
                if playbook_env.get("sql_used") and not playbook_env.get("abstained"):
                    executed_trace.record(
                        str(playbook_env["sql_used"]),
                        len(playbook_env.get("rows") or []),
                    )
                self._store_turn(session_id, space_id, playbook_env)
                return playbook_env

            from dms_executor.inplace_ask import take_inplace_ask

            # A picked plain reading goes straight back to the path that offered it.
            inplace_env = None if picked() else take_inplace_ask(
                question,
                warehouse=ask_lake(self._warehouse),
                grantable=set(granted),
                dialect=self.dialect or SERVING_DIALECT,
                space_id=space_id,
                session_id=session_id,
                asker=current_caller() or getattr(self, "learned_asker", None) or session_id,
                # Without this a source whose login is in OpenVault could be tested and
                # listed and never asked: only a password still in memory worked.
                secret_resolver=self.source_login,
                ledger_append=(
                    None
                    if self._cortex is None
                    else lambda payload: self._ledger_verified_query(
                        asset_sql=str(payload.get("sql") or ""),
                        run_id=str(payload.get("run_id") or ""),
                        space_id=space_id,
                        session_id=session_id,
                        event_type="ask.generated_ontology",
                    )
                ),
            )
            if inplace_env is not None:
                if inplace_env.get("sql_used") and not inplace_env.get("abstained"):
                    executed_trace.record(
                        str(inplace_env["sql_used"]),
                        len(inplace_env.get("rows") or []),
                    )
                self._store_turn(session_id, space_id, inplace_env)
                return inplace_env

            # CONNECT-ASK-02: with DMS_ONTO_ASK=1 a Space answers over its confirmed
            # ontology or says what is not confirmed. No later lane runs for it, unless
            # DMS_ONTO_ASK_REST=1 hands a gap on: then the answer says so.
            handed_on: list[dict[str, Any]] = []
            if os.environ.get("DMS_ONTO_ASK") == "1" and picked() is None:
                from dms_executor.onto_ask import take_onto_ask

                onto_env = take_onto_ask(
                    question,
                    warehouse=ask_lake(self._warehouse),
                    grantable=set(selection or granted),
                    dialect=self.dialect or SERVING_DIALECT,
                    space_id=space_id,
                    session_id=session_id,
                    ledger_append=lambda payload: self._ledger_verified_query(
                        asset_sql=str(payload.get("sql") or ""),
                        run_id=str(payload.get("run_id") or ""),
                        space_id=space_id,
                        session_id=session_id,
                        event_type="ask.generated_ontology",
                    ),
                    handed_on=handed_on,
                )
                if onto_env is not None:
                    if onto_env.get("sql_used") and not onto_env.get("abstained"):
                        executed_trace.record(
                            str(onto_env["sql_used"]), len(onto_env.get("rows") or [])
                        )
                    self._store_turn(session_id, space_id, onto_env)
                    return onto_env

            from dms_executor.plain_path import take_plain

            plain_env = take_plain(
                question,
                warehouse=ask_lake(self._warehouse),
                grantable=set(granted),
                dialect=self.dialect or SERVING_DIALECT,
                space_id=space_id,
                session_id=session_id,
                asker=getattr(self, "learned_asker", None) or session_id,
                ledger_append=lambda payload: self._ledger_verified_query(
                    asset_sql=str(payload.get("sql") or ""),
                    run_id=str(payload.get("run_id") or ""),
                    space_id=space_id,
                    session_id=session_id,
                    event_type="ask.generated_ontology",
                ),
            )
            if plain_env is not None:
                if handed_on:
                    from dms_executor.onto_ask import NO_ONTOLOGY, say_not_confirmed

                    # Where nothing is confirmed yet, the Space is as it always was.
                    if handed_on[0]["abstain_reason"] != NO_ONTOLOGY:
                        plain_env = (
                            handed_on[0]  # it names the gap; the old lane only says no
                            if plain_env.get("abstained")
                            else say_not_confirmed(plain_env, handed_on[0])
                        )
                self._store_turn(session_id, space_id, plain_env)
                return plain_env

            from dms_executor.ai_floor import enabled as floor_enabled
            from dms_executor.ai_floor import run_floor
            from dms_executor.sell_profile import enabled as sell_enabled
            from dms_executor.sell_profile import run_sell

            sell = sell_enabled()
            if floor_enabled() or sell:
                from dms_executor import ai_floor_direct

                floor_lake = ask_lake(self._warehouse)
                if not sell and ai_floor_direct.enabled() and floor_lake is not None:
                    # DMS_AI_FLOOR_DIRECT=1: one OV role=sql call per attempt,
                    # no Cortex think step (10-20 s of Opus per ask), and every
                    # failed attempt's SQL and exact DB error fed forward.
                    floor_compute = ai_floor_direct.floor_compute(
                        question,
                        db_path=floor_lake,
                        grantable=set(granted),
                        dialect=self.dialect or SERVING_DIALECT,
                    )
                elif sell:
                    # DMS_SELL_PROFILE=1: the SQL is the OpenVault execute_sql
                    # tool call. A stub insights query_sql is not a source.
                    from dms_executor.sell_profile import provider_turn

                    def floor_compute(catalog: Any) -> Any:
                        return _seen(seen, provider_turn(catalog))

                else:

                    def floor_compute(catalog: Any) -> Any:
                        return _seen(
                            seen,
                            _insights_compute_seam(
                                self._cortex,
                                question,
                                session_id=session_id,
                                space_id=space_id,
                                ontology=catalog,
                            ),
                        )

                # Fixed lanes stay off this path. The harness is the ask.
                runner = run_sell if sell else run_floor
                env = runner(
                    question,
                    compute=floor_compute,
                    submit=lambda sql: self._submit_verified_sql(
                        sql,
                        space_id=space_id,
                        session_id=session_id,
                        tables=tables,
                    ),
                    ledger_append=lambda payload: self._ledger_verified_query(
                        asset_sql=str(payload.get("sql") or ""),
                        run_id=str(payload.get("run_id") or ""),
                        space_id=space_id,
                        session_id=session_id,
                        event_type="ask.generated_ontology",
                    ),
                    warehouse=floor_lake,
                    grantable=set(granted),
                    dialect=self.dialect or SERVING_DIALECT,
                    space_id=space_id,
                    session_id=session_id,
                    asker=getattr(self, "learned_asker", None) or session_id,
                )
                self._store_turn(session_id, space_id, env)
                return env

            # Only after take_plain ran and missed. An empty grant skips this
            # block on purpose: the product lane still reaches the Cortex ask
            # so a document-only Space can answer (GRANT-READ-02).
            from dms_executor.cold_ai import take_cold_ai

            cold_env = take_cold_ai(
                question,
                space_id=space_id,
                session_id=session_id,
                warehouse=self._warehouse,
            )
            if cold_env is not None:
                self._store_turn(session_id, space_id, cold_env)
                return cold_env

        key = turn_key(session_id, space_id)
        if allow_follow:
            try:
                follow_grants = set(space_grants())
            except SERVING_ERRORS:
                raise
            except Exception:  # noqa: BLE001 -- refuse closed, do not run the SQL
                follow_grants = set()
            follow = maybe_followup(
                question,
                prior=self._turns.get(key) if key else None,
                space_id=space_id,
                session_id=session_id,
                warehouse=self._warehouse,
                tables=tables,
                grantable=follow_grants,
                dialect=self.dialect,
            )
            if follow is not None:
                self._store_turn(session_id, space_id, follow)
                return follow

        if certified_first:
            raise_if_ask_stopped()
            with span("certified_lookup"):
                verified_env = maybe_verified_ask(
                    question,
                    space_id=space_id,
                    session_id=session_id,
                    warehouse=self._warehouse,
                    grantable=set(space_grants()),
                    tables=tables,
                    submit=lambda sql: self._submit_verified_sql(
                        sql, space_id=space_id, session_id=session_id, tables=tables
                    ),
                    ledger_append=lambda payload: self._ledger_verified_query(
                        asset_sql=str(payload.get("sql") or ""),
                        run_id=str(payload.get("run_id") or ""),
                        space_id=space_id,
                        session_id=session_id,
                    ),
                    dialect=self.dialect,
                    # F-TBD-110: Cortex submit runs the stored SQL on its own file.
                    value_lake=self._engine_lake(),
                )
            if verified_env is not None:
                self._store_turn(session_id, space_id, verified_env)
                return verified_env

            # Phrase match + a failed later step is a named refusal (not None).
            # None means the phrase missed, so generative / contract ask may run.
            # DMS_AI_FIRST or DMS_RULES_LEGACY=0: a granted phrase is an example,
            # not a submit. A grant miss or a hostile phrase still goes through
            # maybe_pack_ask.
            raise_if_ask_stopped()
            from dms_executor.ai_first import note_example, pack_example
            from dms_executor.demo_pack import lookup_pack_metric, match_pack_phrase
            from dms_executor.manifest import SecurityEvent, reject_hostile_chat_sql
            from dms_executor.rules_legacy import hold_rule_serve

            held_pack = False
            if hold_rule_serve() and is_demo_space(space_id):
                phrase = match_pack_phrase(question, tables=tables)
                if phrase is not None:
                    hit = lookup_pack_metric(
                        question,
                        grantable=set(space_grants()),
                        tables=tables,
                        dialect=self.dialect,
                    )
                    hostile = False
                    if hit is not None:
                        try:
                            reject_hostile_chat_sql(hit.sql)
                        except SecurityEvent:
                            hostile = True
                    if hit is not None and not hostile:
                        note_example(pack_example(hit, space_id))
                        held_pack = True
            if not held_pack:
                with span("certified_lookup"):
                    pack_env = maybe_pack_ask(
                        question,
                        space_id=space_id,
                        session_id=session_id,
                        grantable=set(space_grants()),
                        tables=tables,
                        submit=lambda sql: self._submit_verified_sql(
                            sql, space_id=space_id, session_id=session_id, tables=tables
                        ),
                        ledger_append=lambda payload: self._ledger_verified_query(
                            asset_sql=str(payload.get("sql") or ""),
                            run_id=str(payload.get("run_id") or ""),
                            space_id=space_id,
                            session_id=session_id,
                            event_type="ask.governed_metric",
                        ),
                        dialect=self.dialect,
                        # F-TBD-118: rule 16 and the value probe read the file this
                        # SQL runs on. Unnamed (no warehouse, no CORTEX_WAREHOUSE_DB)
                        # is a named ABSTAIN, never a check of the DMS seed.
                        lake=self._engine_lake(),
                    )
                if pack_env is not None and not (
                    armed_product and pack_env.get("abstained") is True
                ):
                    # No model SQL has run on this return. A certified measure
                    # may still serve. Disagreement is serve() when both exist.
                    from dms_executor.arbiter import arbiter_enabled, serve_certified

                    if arbiter_enabled() and pack_env.get("abstained") is not True:
                        pack_env = serve_certified(pack_env, question=question)
                    self._store_turn(session_id, space_id, pack_env)
                    return pack_env

        if not armed_product and is_demo_space(space_id):
            refuse_env = maybe_uncertified_refuse_ask(
                question, space_id=space_id, session_id=session_id
            )
            if refuse_env is not None:
                self._store_turn(session_id, space_id, refuse_env)
                return refuse_env

        if ladder == "exact":
            # GOLD-LEAK-01: no branch keyed on the scoring fixture's questions.
            env = path_miss_envelope(
                question,
                "exact-match miss: not a certified VQ/pack hit",
                space_id=space_id,
                session_id=session_id,
            )
            self._store_turn(session_id, space_id, env)
            return env

        # Narrow-only. demo_acl's default readable set is grantable intersect
        # DEMO_TABLES; an upload is readable only when explicitly selected.
        # This path used ``requested or grantable_tables(...)``, so with
        # nothing ticked the cascade and retrieve opened every bronze upload
        # tagged to the Space and sent DISTINCT samples in the Insights body.
        # ``granted`` and ``selection`` come from the GRANT-READ-02 check above:
        # an unread grant and an ungranted tick have already been refused.
        requested = [t for t in selection if t in set(granted)]
        default_readable = default_readable_tables(granted, space_id=space_id)
        readable = requested or default_readable
        raise_if_ask_stopped()
        cascade = (
            run_cascade(
                question,
                warehouse=ensure_demo_warehouse(self._warehouse),
                tables=readable,
                space_id=space_id,
            )
            if cascade_enabled() and is_demo_space(space_id)
            else CascadeOutcome(engaged=False)
        )
        if cascade.blocked_at is not None:
            return cascade_abstain_envelope(
                cascade,
                question=question,
                space_id=space_id,
                session_id=session_id,
                # What was actually read, not what was asked for. Echoing the
                # request's own list put an ungranted table name on the envelope
                # as though the answer had been grounded on it.
                grounded_tables=requested,
            )

        question = with_grounded_scope(question, tables)
        # dms#284: an ungranted sheet refuses before any model call. The
        # phrase lane only names the sheet server's table. The grant is
        # relation_gap, the same keys as serve_gap. No probe SQL is built.
        # A later lane must not answer that question from another table.
        if allow_bronze:
            target = bronze_lane_table(question)
            if target is None:
                bronze_env = None
            elif not space_id:
                bronze_env = bronze_grant_abstain(
                    question,
                    reason="no_space",
                    space_id=space_id,
                    session_id=session_id,
                )
            else:
                active = set(
                    ingested_bronze_tables(self._warehouse, space_id=space_id)
                )
                bronze_readable = set(active).intersection(granted)
                sheet_gap = relation_gap(
                    target,
                    grantable=bronze_readable,
                    dialect=self.dialect,
                )
                if sheet_gap == "sql_dialect_unknown":
                    bronze_env = sql_refusal_envelope(
                        reason=sheet_gap,
                        space_id=space_id,
                        session_id=session_id,
                        route="abstain",
                        question=question,
                    )
                elif sheet_gap is None:
                    bronze_env = (
                        maybe_bronze_sheet_ask(
                            question,
                            space_id=space_id,
                            session_id=session_id,
                            warehouse=self._warehouse,
                        )
                        if bronze_sheet_lane_enabled() and is_demo_space(space_id)
                        else None
                    )
                else:
                    bronze_env = bronze_grant_abstain(
                        question,
                        reason=f"ungranted_table:{target}",
                        space_id=space_id,
                        session_id=session_id,
                    )
            if bronze_env is not None:
                env = attach_cascade(bronze_env, cascade)
                self._store_turn(session_id, space_id, env)
                return env
        from dms_executor.ontology import (
            Ontology,
            onto_from_data_enabled,
            onto_one_view_enabled,
        )

        # ONTO-STORE-01: with one view on, the derived source ontology loads
        # first and the approved items are laid over it below.
        one_view = onto_from_data_enabled() and onto_one_view_enabled()
        data_onto = Ontology.from_store() if onto_from_data_enabled() and not one_view else None
        space_onto = None
        if data_onto is None and allow_gen and not is_demo_space(space_id):
            # ONTO-DERIVE-01: the Space's own stored ontology, never the demo
            # one and never another Space's. A store that cannot be read is a
            # named ABSTAIN: answering without the join rules it holds would
            # be a silent downgrade.
            try:
                space_onto = load_space_ontology(space_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("ontology store unreadable for %s: %s", space_id, exc)
                env = path_miss_envelope(
                    question,
                    f"{REASON_STORE_UNAVAILABLE}: the Space ontology store could not "
                    "be read, so no join can be checked",
                    space_id=space_id,
                    session_id=session_id,
                )
                self._store_turn(session_id, space_id, env)
                return env
        if one_view:
            # Approved items for the Space bound on this ask, over the derived
            # base. A Space with no derived ontology reads as before.
            data_onto = Ontology.from_store(base=space_onto)
            if space_onto is not None:
                space_onto = data_onto
        # F-TBD-110 (amendment 2026-12-03d): clause 1 excuses only the alias groups the
        # ontology of this ask declares, read from its measures and replaced per ask.
        turn_onto = data_onto if data_onto is not None else space_onto
        if turn_onto is None and is_demo_space(space_id):
            turn_onto = self._demo_turn_ontology(space_id)
        bind_value_groups(turn_onto)
        # The chooser runs inside the generative call, which is before the
        # contract bind. Flag on binds first so that call sees this Space's
        # catalog. A mint failure does not block SQL generation; the later
        # bind still reports it. Flag off does not bind here.
        from dms_executor.space_catalog_manifest import space_catalog_enabled

        if space_catalog_enabled() and not is_demo_space(space_id):
            try:
                early = self.demo_acl(
                    session_id=session_id, space_id=space_id, tables=tables
                )
                if early.session_id not in self._bound_sessions:
                    self.bind_session(early)
            except (AskServiceError, OpenVaultTokenError):
                logger.warning("space_catalog_bind_skipped")
        if allow_gen:
            # Insights generate + ranking. Never POST /dms/query. Nothing binds
            # on a miss (bind_on_miss=False). Pre-gates stay before this call.
            raise_if_ask_stopped()
            from dms_executor.arbiter import arbitrate_generative, compile_context

            with compile_context():
                gen_env = maybe_generative_ask(
                    question,
                    space_id=space_id,
                    session_id=session_id,
                    warehouse=self._warehouse,
                    grantable=set(readable),
                    tables=tables,
                    compute=lambda catalog: _seen(
                        seen,
                        _insights_compute_seam(
                            self._cortex,
                            question,
                            session_id=session_id,
                            space_id=space_id,
                            ontology=catalog,
                        ),
                    ),
                    submit=lambda sql: self._submit_verified_sql(
                        sql, space_id=space_id, session_id=session_id, tables=tables
                    ),
                    ledger_append=lambda payload: self._ledger_verified_query(
                        asset_sql=str(payload.get("sql") or ""),
                        run_id=str(payload.get("run_id") or ""),
                        space_id=space_id,
                        session_id=session_id,
                        event_type="ask.generated_ontology",
                    ),
                    bind_on_miss=False,
                    ontology=data_onto if data_onto is not None else space_onto,
                    demo_ontology_allowed=(
                        is_demo_space(space_id)
                        and data_onto is None
                        and space_onto is None
                    ),
                    # Extract and EXPLAIN run on the DuckDB serving copy
                    # (connect_serving), not on the source connector in self.dialect.
                    dialect=SERVING_DIALECT,
                    embedder=openvault_embedder(self._cortex),
                    demo_gate=not armed_product,
                    ask_context=ask_context,
                )
            gen_env = arbitrate_generative(
                gen_env,
                question=question,
                space_id=space_id,
                session_id=session_id,
                submit=lambda sql: self._submit_verified_sql(
                    sql, space_id=space_id, session_id=session_id, tables=tables
                ),
            )
            if gen_env is not None:
                # GOLD-LEAK-01: the generative envelope stands as returned. No
                # rewrite keyed on the scoring fixture's questions.
                # ID-LABEL-01: a served answer grouped by an id whose label this
                # Space declares, and that left it out, says so. Figure untouched.
                from dms_executor.id_label import attach_label_note

                gen_env = attach_label_note(
                    gen_env,
                    question=question,
                    onto=data_onto if data_onto is not None else space_onto,
                )
                env = attach_cascade(gen_env, cascade)
                self._store_turn(session_id, space_id, env)
                return env
        if not allow_cortex:
            env = path_miss_envelope(
                question,
                # Say what happened. "did not certify" implied a plan was tried;
                # since GEN-03 this lane has no plan source to try (R-0011).
                "generative miss: no plan source on this lane (Insights "
                "returned no SQL and no ranking; keyword bind is off)",
                space_id=space_id,
                session_id=session_id,
            )
            self._store_turn(session_id, space_id, env)
            return env
        if self._cortex is None:
            raise RuntimeError("CortexClient required for live_ask")
        acl = self.demo_acl(session_id=session_id, space_id=space_id, tables=tables)
        if acl.session_id not in self._bound_sessions:
            self.bind_session(acl)
        try:
            raise_if_ask_stopped()
            resp = self._contract_ask(
                AskRequest(
                    question=question,
                    session_id=acl.session_id,
                    space_id=space_id,
                    plan_sql_confirm=plan_sql_confirm,
                )
            )
        except (
            ServingLeaseCap,
            ServingLeaseQueueFull,
            ServingWaitCancelled,
            ServingDeadlineExceeded,
            ServingDeadlineReserve,
        ):
            raise
        except Exception as exc:  # noqa: BLE001
            err = classify_submit_error(exc)
            if err.code in {"session_unbound", "session_expired"}:
                self._bound_sessions.discard(acl.session_id)
                self.bind_session(acl)
                raise_if_ask_stopped()
                resp = self._contract_ask(
                    AskRequest(
                        question=question,
                        session_id=acl.session_id,
                        space_id=space_id,
                        plan_sql_confirm=plan_sql_confirm,
                    )
                )
            else:
                raise AskServiceError(err.code, err.detail) from exc
        from dms_executor.space_catalog_manifest import space_catalog_after_ask

        handed = space_catalog_after_ask(
            resp,
            question=question,
            space_id=space_id,
            session_id=session_id,
            granted=readable,
            ontology=space_onto,
            generate_payload=next((p for p in reversed(seen) if isinstance(p, dict)), None),
        )
        if handed is not None:
            env = attach_cascade(handed, cascade)
            self._store_turn(session_id, space_id, env)
            return env
        raw_sql = getattr(resp, "sql_used", None)
        sql_used = str(raw_sql or "")
        if sql_used.strip() and not getattr(resp, "abstained", False):
            gap = serve_gap(
                sql_used,
                grantable=set(readable),
                dialect=self.dialect,
                warehouse=self._warehouse,
            )
            # A relation miss abstains here, before the envelope mapper can
            # demote it into a different sentence. The ticket keeps the name.
            # A granted lake alias or a bare grant falls through and stands.
            # A file or a script uses the structural code.
            from dms_executor.name_echo import (
                served_relation_miss,
                served_relations_covered,
            )

            if (
                gap
                and served_relation_miss(
                    gap, sql_used, set(readable), dialect=self.dialect
                )
                and served_relations_covered(sql_used, set(readable))
            ):
                pass
            elif gap and served_relation_miss(
                gap, sql_used, set(readable), dialect=self.dialect
            ):
                refused = refuse_ungranted_answer(
                    {
                        "abstained": False,
                        "sql_used": sql_used,
                        "answer_id": "ans_served_ungranted",
                        "text": "",
                        "rows": [],
                        "values": [],
                    },
                    question=question,
                    grants=set(readable),
                )
                refused["space_id"] = space_id
                refused["session_id"] = session_id
                route = getattr(resp, "route", None)
                if isinstance(route, str) and route.strip():
                    refused["route"] = route
                env = attach_cascade(refused, cascade)
                self._store_turn(session_id, space_id, env)
                return env
            elif gap:
                # One code. The relation name is not part of it.
                refused = sql_refusal_envelope(
                    reason=gap,
                    shown=customer_grant_reason(gap),
                    space_id=space_id,
                    session_id=session_id,
                    route="abstain",
                    question=question,
                )
                env = attach_cascade(refused, cascade)
                self._store_turn(session_id, space_id, env)
                return env
        # CERTIFIED-RECHECK-01 (F-TBD-121): the text-numeric rule, rule 16, the join
        # repair and clause 1 measure the file Cortex ran this SQL on, never the
        # DMS seed. A file DMS cannot name is a named abstain: no check is a pass.
        checked_lake = self._engine_lake()
        if sql_used and not getattr(resp, "abstained", False) and checked_lake is None:
            from dms_executor.warehouse_identity import ENGINE_LAKE_UNNAMED

            env = path_miss_envelope(
                question,
                ENGINE_LAKE_UNNAMED,
                space_id=space_id,
                session_id=session_id,
                sql=sql_used,
            )
            self._store_turn(session_id, space_id, env)
            return env
        if sql_used and not is_demo_space(space_id) and not getattr(resp, "abstained", False):
            # dms#277 F-e: the contract ask's SQL obeys the same text-numeric rule.
            num_why = untyped_numeric_reason(sql_used, checked_lake)
            if num_why:
                env = path_miss_envelope(
                    question, num_why, space_id=space_id, session_id=session_id
                )
                self._store_turn(session_id, space_id, env)
                return env
        if space_onto is not None and sql_used and not getattr(resp, "abstained", False):
            # ONTO-DERIVE-01: the contract ask never saw this Space's join rules.
            # Its SQL answers only if it passes the same rule generation does.
            try:
                join_why = check_sql_against_space(
                    sql_used, space_onto, checked_lake, readable
                )
            except Exception as exc:  # noqa: BLE001 - CONNECT-ASK-05
                from dms_executor.generative_ask import join_check_unavailable

                join_why = join_check_unavailable(exc)
            if join_why and os.environ.get("DMS_JOIN_DECLARED_FK", "0").strip() == "1":
                from dms_executor.generative_ask import _submit_validated
                from dms_executor.join_repair import resolve_join_repair
                from dms_executor.ontology import coverage_from_sql_path

                decided = resolve_join_repair(
                    join_why,
                    sql_used,
                    question=question,
                    space_onto=space_onto,
                    violations=[],
                    warehouse=checked_lake,
                    grantable=set(readable),
                    dialect=SERVING_DIALECT,
                    space_id=space_id,
                    session_id=session_id,
                )
                if isinstance(decided, dict):
                    env = attach_cascade(decided, cascade)
                    self._store_turn(session_id, space_id, env)
                    return env
                if isinstance(decided, str):
                    repaired = _submit_validated(
                        decided,
                        question=question,
                        space_id=space_id,
                        session_id=session_id,
                        submit=lambda sql: self._submit_verified_sql(
                            sql,
                            space_id=space_id,
                            session_id=session_id,
                            tables=tables,
                        ),
                        ledger_append=lambda payload: self._ledger_verified_query(
                            asset_sql=str(payload.get("sql") or ""),
                            run_id=str(payload.get("run_id") or ""),
                            space_id=space_id,
                            session_id=session_id,
                            event_type="ask.generated_ontology",
                        ),
                        notes=("join repair",),
                        plan_source="ontology_plan",
                        coverage=coverage_from_sql_path(sql=decided),
                        warehouse=checked_lake,
                        grantable=set(readable),
                    )
                    if os.environ.get("DMS_FK_ORPHAN_DISCLOSE", "0").strip() == "1":
                        from dms_executor.join_repair import stamp_orphan_exclusion

                        stamp_orphan_exclusion(repaired, onto=space_onto)
                    env = attach_cascade(repaired, cascade)
                    self._store_turn(session_id, space_id, env)
                    return env
            if join_why:
                env = path_miss_envelope(
                    question,
                    join_why,
                    space_id=space_id,
                    session_id=session_id,
                    sql=sql_used,
                )
                self._store_turn(session_id, space_id, env)
                return env
        elif sql_used and not getattr(resp, "abstained", False):
            # CONNECT-ASK-03: no ontology is zero verified links, not no rule.
            # With DMS_ONTO_FROM_DATA=1 this guard has no Space ontology
            # either, so a non-demo Space fails closed here.
            from dms_executor.generative_ask import no_ontology_join_reason

            join_why = no_ontology_join_reason(
                sql_used,
                space_id=space_id,
                warehouse=checked_lake,
                grantable=readable,
                dialect=SERVING_DIALECT,
            )
            if join_why:
                env = path_miss_envelope(
                    question,
                    join_why,
                    space_id=space_id,
                    session_id=session_id,
                    sql=sql_used,
                )
                self._store_turn(session_id, space_id, env)
                return env
        if sql_used and not getattr(resp, "abstained", False):
            # TOTAL-GUARD-01 (dms#531): the contract ask's SQL meets the same
            # class rule as generated SQL, last, so only a would-be serve is
            # refused.
            repeat_why = repeated_input_reason(
                sql_used, self.dialect or SERVING_DIALECT
            ) or missing_filter_value_reason(  # IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110)
                sql_used,
                checked_lake,
                grantable=readable,
                dialect=SERVING_DIALECT,
            )
            if repeat_why:
                env = path_miss_envelope(
                    question, repeat_why, space_id=space_id, session_id=session_id
                )
                self._store_turn(session_id, space_id, env)
                return env
        # DMS_AI_FIRST still ran the contract grant check above. An ungranted,
        # hostile, numeric, or unverified-join SQL stayed a direct abstain.
        # A SQL that would have been served is not the answer.
        from dms_executor.ai_first import ai_first_enabled, no_model_envelope

        if ai_first_enabled() and not getattr(resp, "abstained", False):
            env = attach_cascade(
                no_model_envelope(
                    question, space_id=space_id, session_id=session_id
                ),
                cascade,
            )
            self._store_turn(session_id, space_id, env)
            return env
        env = attach_cascade(
            map_ask_response_to_envelope(
                resp,
                space_id=space_id,
                session_id=acl.session_id,
                # The manifest that was actually minted, so the count the viewer
                # reads comes from the grant and not from the request.
                grounded_tables=sorted(acl.row_predicates),
                question=question,
            ),
            cascade,
        )
        if os.environ.get("DMS_FK_ORPHAN_DISCLOSE", "0").strip() == "1" and space_onto is not None:
            from dms_executor.join_repair import stamp_orphan_exclusion

            stamp_orphan_exclusion(env, onto=space_onto)
        self._store_turn(session_id, space_id, env)
        return env

    def _pick_card(
        self,
        env: dict[str, Any],
        *,
        question: str,
        space_id: str | None,
        session_id: str | None,
    ) -> dict[str, Any] | None:
        """F-TBD-117: an abstain a registered pick family can settle becomes its card.

        The refusing check offered the statement as written (``pick_kinds.offer``); the
        card keeps it server side, hashed, with one button per kind. A Space that
        remembers a pick of this question runs that kind again at L2. None: no card.
        """
        from dms_executor import pick_kinds

        if not isinstance(env, dict) or env.get("abstained") is not True:
            pick_kinds.clear_offer()
            return None
        if isinstance(env.get("clarify"), dict):
            pick_kinds.clear_offer()
            return None
        stamps = env.get("assumptions")
        reasons = [env.get("abstain_reason"), env.get("reason"),
                   *(stamps if isinstance(stamps, list) else [])]
        held = pick_kinds.take_offer(str(r) for r in reasons if isinstance(r, str))
        if held is None:
            return None
        lake = self._ask_lake()
        if lake is None or not _same_file(held.warehouse, lake):
            return None
        # F-TBD-123b: a pick reads and runs on the ask's file. Unless that is the file
        # the engine runs on, the card would offer a choice about other data.
        engine = self._engine_lake()
        if engine is None or not _same_file(lake, engine):
            return None
        kinds = pick_kinds.kinds_for(held.family)
        if not kinds:
            return None
        grants = sorted(str(t) for t in self.grantable_tables(space_id=space_id))

        def reading(kind: Any, text: str) -> dict[str, Any]:
            return {
                "sql": held.sql,
                "text": text,
                "question": question,
                "space_id": space_id,
                "session_id": session_id,
                "warehouse": str(lake),
                "grantable": grants,
                "pick_kind": kind.kind,
                "pick_reason": held.reason,
            }

        remembered = self._remembered_pick(kinds, held, question, space_id, reading)
        if remembered is not None:
            return remembered
        from dms_core.ids import mint_id

        from dms_executor.clarify import save_sql_readings
        from dms_executor.envelope import assert_envelope_valid, attach_clarify_block

        clarify_id = mint_id("clr")
        buttons = [
            {
                "id": f"p{i}",
                "text": kind.label,
                "sql": held.sql,
                "pick_kind": kind.kind,
                "pick_reason": held.reason,
            }
            for i, kind in enumerate(kinds, start=1)
        ]
        save_sql_readings(
            clarify_id,
            question=question,
            readings=buttons,
            space_id=space_id,
            session_id=session_id,
            warehouse=str(lake),
        )
        out = attach_clarify_block(
            dict(env),
            question=question,
            readings=[{"id": b["id"], "text": b["text"]} for b in buttons],
            clarify_id=clarify_id,
        )
        out["assumptions"] = [*(stamps if isinstance(stamps, list) else []),
                              f"pick_card:{held.family}"]
        assert_envelope_valid(out)
        return out

    def _remembered_pick(
        self,
        kinds: list[Any],
        held: Any,
        question: str,
        space_id: str | None,
        reading: Callable[[Any, str], dict[str, Any]],
    ) -> dict[str, Any] | None:
        """The kind this Space picked for this question before, run again, or None.

        LEARN-PICKS-01 keeps a pick as the SQL that ran; a kind matches when its rewrite
        of this statement is that SQL. Served at L2 like the pick, never higher. A kind
        whose rewrite leaves the statement as written ("as stored") is never replayed:
        any earlier pick of that same SQL would match it, chosen or not.
        """
        from dms_executor.pick_memory import pick_memory_enabled

        if not pick_memory_enabled() or not isinstance(space_id, str) or not space_id.strip():
            return None
        from dms_executor.skills_quarantine import item_content_hash
        from dms_executor.verified_queries import pick_rows

        try:
            picks = pick_rows(question, space_id=space_id, warehouse=held.warehouse)
        except Exception:  # noqa: BLE001 - an unreadable memory asks again
            return None
        written = item_content_hash(held.sql)
        replayable: dict[str, Any] = {}
        for kind in kinds:
            done = kind.rewrite(held.sql, held.warehouse, held.dialect)
            if done is not None and item_content_hash(done.sql) != written:
                replayable[item_content_hash(done.sql)] = kind
        # The latest kept choice wins: a later "as stored" pick (the statement as
        # written) stops an earlier merge from being replayed.
        latest = sorted(picks, key=lambda row: str(row.get("created_at") or ""), reverse=True)
        for row in latest:
            hashed = item_content_hash(str(row.get("sql") or ""))
            if hashed == written:
                return None
            if hashed not in replayable:
                continue
            kind = replayable[hashed]
            ran = self._run_specific_reading(reading(kind, question))
            if ran.get("abstained") is True:
                break  # the remembered pick no longer serves: the card asks again
            ran["assumptions"] = [*ran.get("assumptions", []), "pick_memory:remembered"]
            ran["pick_memory"] = "remembered"
            return ran
        return None

    def offer_reconfirm(
        self,
        env: dict[str, Any],
        *,
        question: str,
        space_id: str | None = None,
        session_id: str | None = None,
        tables: list[str] | None = None,
        ask_path: str | None = None,
        cortex: Any = None,
    ) -> dict[str, Any]:
        """Attach a reconfirm offer when this envelope is not a checked answer."""
        # CONNECT-ASK-02: that lane already said what is not confirmed. A question written
        # by a model on top of it would be a second, unconfirmed way in.
        if os.environ.get("DMS_ONTO_ASK") == "1" and env.get("plan_origin") == "ontology_plan":
            return env
        # F-TBD-117: a refusal the customer can settle is a pick card, not a reconfirm.
        picked = self._pick_card(env, question=question, space_id=space_id,
                                 session_id=session_id)
        if picked is not None:
            return picked
        from dms_executor.reconfirm import (
            apply_reconfirm,
            complete_with_model,
            granted_schema_names,
            ontology_text,
            schema_text,
        )
        from dms_executor.reply_hygiene import reason_completion

        if personal_output.enabled():
            env = personal_output.judge_envelope(
                env,
                warehouse=self._ask_lake,
                grantable=lambda: self.grantable_tables(space_id=space_id),
                dialect=self.dialect,
                space_id=space_id,
            )

        def _next_rung(prompt: str, hint: str | None) -> str:
            return reason_completion(cortex, prompt, route_hint=hint)

        out = apply_reconfirm(
            env,
            question=question,
            space_id=space_id,
            session_id=session_id,
            tables=tables,
            ask_path=ask_path,
            ontology=ontology_text(space_id),
            schema=schema_text(None, granted_schema_names(space_id, tables)),
            complete=lambda prompt: complete_with_model(cortex, prompt),
            reason_complete=lambda prompt: reason_completion(cortex, prompt),
            retry=_next_rung,
        )
        # F-TBD-106: cards and choices use the file this ask resolved, never
        # the DMS fixture. The prompt's schema, the probes, the stored clarify
        # entry and the pick all read this one file.
        lake = self._ask_lake()
        # Flag off does not import the card module or the choice module.
        if os.environ.get("DMS_ASKBACK_CARDS", "0").strip() == "1":
            from dms_executor.askback_cards import attach_cards, readings_reply
            from dms_executor.demo_warehouse import SERVING_DIALECT

            out = attach_cards(
                out,
                question=question,
                space_id=space_id,
                session_id=session_id,
                warehouse=lake,
                grantable=set(self.grantable_tables(space_id=space_id)),
                dialect=self.dialect or SERVING_DIALECT,
                reply=readings_reply(),
            )
        if os.environ.get("DMS_ASKBACK_CHOICES") != "1":
            return out
        from dms_executor.askback_choices import attach_choices, choices_reply
        from dms_executor.demo_warehouse import SERVING_DIALECT

        return attach_choices(
            out,
            question=question,
            space_id=space_id,
            session_id=session_id,
            warehouse=lake,
            grantable=set(self.grantable_tables(space_id=space_id)),
            dialect=self.dialect or SERVING_DIALECT,
            reply=choices_reply(),
        )

    def _turn_ontology(self, space_id: str | None) -> Any:
        """The ontology an ask of this Space binds for clause 1 (``_live_ask``), for the
        pick and held-Yes doors, which run outside an ask. Doubt: None, so no group is
        excused and no column is tagged."""
        try:
            from dms_executor.ontology import (
                Ontology,
                onto_from_data_enabled,
                onto_one_view_enabled,
            )

            one_view = onto_from_data_enabled() and onto_one_view_enabled()
            if onto_from_data_enabled() and not one_view:
                return Ontology.from_store()
            space_onto = None if is_demo_space(space_id) else load_space_ontology(space_id)
            if one_view:
                return Ontology.from_store(base=space_onto)
            if space_onto is not None:
                return space_onto
            return self._demo_turn_ontology(space_id) if is_demo_space(space_id) else None
        except Exception:  # noqa: BLE001 - doubt binds nothing
            return None

    def non_personal_tag_check(self, table: str, column: str) -> Any:
        """ONTO-CONFIRM-UX-01: may a steward tag ``table.column`` ``non_personal``?

        Samples every file a door can list this column's values from: the file the
        generative ask reads (``_ask_lake``) and the file Cortex runs certified SQL on
        (``_engine_lake``, which the contract and VQ doors read). On a two-file deploy a
        clean seed proves nothing about the engine file, so either file classed personal
        refuses. An engine file DMS cannot name is unchecked, so it refuses too.
        Returns a ``tag_check.TagCheck``; doubt refuses.
        """
        from dms_executor.tag_check import check_non_personal_tag_on

        return check_non_personal_tag_on([self._ask_lake(), self._engine_lake()], table, column)

    def _demo_turn_ontology(self, space_id: str | None) -> Any:
        """The demo ontology a demo Space's ask compiles from, over the lake it probes.

        None when DMS cannot name that lake. ``space_id`` is the seam a Space-scoped
        test uses; the demo Spaces share one ontology.
        """
        del space_id
        lake = self._engine_lake()
        if lake is None or not Path(lake).is_file():
            return None
        try:
            st = Path(lake).stat()
            return _demo_ontology_at(str(Path(lake).resolve()), st.st_mtime_ns, st.st_size)
        except Exception:  # noqa: BLE001 - no ontology declares no group
            return None

    def _engine_lake(self) -> Path | None:
        """The file Cortex ran a contract ask's SQL on, when DMS can name it.

        IMPOSSIBLE-FILTER-ZERO-01 probes filter values, and values differ
        between files (the DMS fixture stores ``txn_type='outbound'``, the
        engine warehouse ``'OUT'``). So the probe reads this Executor's own
        file, else ``CORTEX_WAREHOUSE_DB`` when it exists, else nothing: an
        unnamed file is not probed. F-TBD-118: the one resolver the certified
        doors share (``warehouse_identity.executed_lake``).
        """
        from dms_executor.warehouse_identity import executed_lake

        return executed_lake(self._warehouse)

    def _ask_lake(self) -> Path:
        """The file an ask reads: this Executor's warehouse, else ``ask_lake_default``.

        F-TBD-106: never ``warehouse_path()`` on its own. With the engine lake on,
        that is the DMS fixture while the ask ran on the serving file.
        """
        from dms_executor.generative_ask import ask_lake_default

        return self._warehouse or ask_lake_default()

    def reconfirm_ask_path(self, token: str) -> str | None:
        from dms_executor.reconfirm import peek_pending

        pending = peek_pending(token)
        if pending is None:
            return None
        raw = pending.get("ask_path")
        return str(raw) if isinstance(raw, str) else None

    def reconfirm_pending(self, token: str) -> dict[str, Any] | None:
        from dms_executor.reconfirm import peek_pending

        return peek_pending(token)

    def clarify_pending(self, clarify_id: str) -> dict[str, Any] | None:
        """A copy of the stored clarify card, for the pick route's gate. A read only."""
        from dms_executor.clarify import peek_clarify

        return peek_clarify(clarify_id)

    def clarify_pick(
        self,
        clarify_id: str,
        *,
        reading_id: str | None = None,
        text: str | None = None,
    ) -> dict[str, Any]:
        """Re-check grants, then ask the chosen reading on the normal path.

        The stored preview is not executed. Free text is one new question.
        """
        from dms_executor.clarify import peek_clarify, run_pick
        from dms_executor.demo_warehouse import SERVING_DIALECT

        pending = peek_clarify(clarify_id)
        if pending is None:
            raise KeyError(clarify_id)
        space_id = pending.get("space_id") if isinstance(pending.get("space_id"), str) else None
        grants = set(self.grantable_tables(space_id=space_id))

        def _ask(
            question: str,
            *,
            space_id: str | None,
            session_id: str | None,
            tables: list[str] | None,
        ) -> dict[str, Any]:
            env = self.live_ask(
                question,
                space_id=space_id,
                session_id=session_id,
                tables=tables,
            )
            clarify = env.get("clarify") if isinstance(env, dict) else None
            if isinstance(clarify, dict) and clarify.get("blocks") is True:
                return env
            return self.offer_reconfirm(
                env,
                question=question,
                space_id=space_id,
                session_id=session_id,
                tables=tables,
                cortex=self._cortex,
            )

        picked = run_pick(
            clarify_id,
            reading_id=reading_id,
            text=text,
            grantable=grants,
            dialect=self.dialect or SERVING_DIALECT,
            ask=_ask,
        )
        if picked.choice is not None:
            from dms_executor.askback_choices import resume_choice

            return resume_choice(picked.choice)
        if picked.reading is not None:
            from dms_executor.pick_memory import record_pick

            ran = self._run_specific_reading(picked.reading)
            plan_id = str(picked.reading.get("plan_id") or "")
            if plan_id:
                assumptions = list(ran.get("assumptions") or [])
                mark = f"askback_choices:plan:{plan_id}"
                if mark not in assumptions:
                    assumptions.append(mark)
                    ran["assumptions"] = assumptions
            # F-TBD-115: the Space keeps the SQL that ran (a literal read as its stored value).
            kept = {**picked.reading, "sql": ran.get("sql_used") or picked.reading.get("sql")}
            record_pick(kept, ran, dialect=self.dialect or SERVING_DIALECT)
            return ran
        if picked.ran is not None:
            return picked.ran
        if picked.envelope is not None:
            return picked.envelope
        raise ValueError("empty clarify pick")

    def confirm_reconfirm(self, token: str, yes: bool) -> dict[str, Any]:
        """Yes re-runs the suggested question on the normal ladder. No logs a ticket.

        With ``DMS_RECONFIRM_RUN_HELD`` on, a pending entry that holds validated
        SQL runs that SQL after a fresh grant check and read-only check.
        """
        from dms_executor.reconfirm import (
            decline_envelope,
            file_proposed_join,
            held_ready,
            reconfirm_run_held_enabled,
            take_pending,
        )

        pending = take_pending(token)
        if pending is None:
            raise KeyError(token)
        # A Cortex reconfirm is answered on the contract (plan_sql_confirm).
        cortex_origin = pending.get("cortex_confirm") is True
        if not yes:
            if cortex_origin:
                return self._cortex_confirm_no(pending)
            return decline_envelope(pending)
        if pending.get("join_confirm") is True:
            from cortex_client.insights import schema_context_enabled

            if schema_context_enabled():
                blocked = self._join_confirm_block(pending)
                if blocked is not None:
                    return blocked
                env = self._run_held_sql(pending)
                served = (
                    env.get("abstained") is not True
                    and str(env.get("badge") or "") != "ABSTAIN"
                )
                if served and not file_proposed_join(pending):
                    assumptions = env.get("assumptions")
                    if not isinstance(assumptions, list):
                        assumptions = []
                        env["assumptions"] = assumptions
                    assumptions.append("join_link:not_filed")
                return env
        if pending.get("askback_specific") is True:
            return self._run_specific_reading(pending)
        if reconfirm_run_held_enabled() and held_ready(pending):
            return self._run_held_sql(pending)
        suggested = str(pending.get("suggested_question") or "").strip()
        if not suggested:
            raise ValueError("empty suggestion")
        env = self.live_ask(
            suggested,
            space_id=pending.get("space_id"),
            session_id=pending.get("session_id"),
            tables=pending.get("tables"),
            ask_path=pending.get("ask_path"),
            plan_sql_confirm="yes" if cortex_origin else None,
        )
        offered = self.offer_reconfirm(
            env,
            question=suggested,
            space_id=pending.get("space_id"),
            session_id=pending.get("session_id"),
            tables=pending.get("tables"),
            ask_path=pending.get("ask_path"),
            cortex=self._cortex,
        )
        if not isinstance(offered.get("reconfirm"), dict):
            offered = dict(offered)
            offered["reconfirm_accepted"] = True
            raw_space = pending.get("space_id")
            route = offered.get("served_route")
            maybe_save_checked_sql(
                question=suggested,
                sql=str(offered.get("sql_used") or ""),
                space_id=raw_space if isinstance(raw_space, str) else None,
                warehouse=self._warehouse,
                grantable=None,
                dialect=self.dialect,
                provenance="yes:reconfirm",
                served_route=route.strip() if isinstance(route, str) else "",
                abstained=offered.get("abstained") is True
                or str(offered.get("badge") or "") == "ABSTAIN",
            )
        return offered

    def _run_specific_reading(self, pending: dict[str, Any]) -> dict[str, Any]:
        """Yes, or a pick, runs the reading SQL. The asked question is what gets stored."""
        from datetime import UTC, datetime

        from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
        from dms_executor.generative_ask import validate_compiled_sql, validated_sql_reason
        from dms_executor.sql_loop import run_readonly

        sql = str(pending.get("sql") or "").strip()
        question = str(pending.get("question") or "").strip()
        raw_grants = pending.get("grantable")
        grantable = (
            {str(name) for name in raw_grants if str(name).strip()}
            if isinstance(raw_grants, list)
            else set()
        )
        space_id = pending.get("space_id") if isinstance(pending.get("space_id"), str) else None
        session_id = (
            pending.get("session_id") if isinstance(pending.get("session_id"), str) else None
        )
        raw_wh = pending.get("warehouse")
        stored = Path(raw_wh) if isinstance(raw_wh, str) and raw_wh.strip() else None
        # F-TBD-106: the pick runs only on the file the ask resolves now. A card
        # stored with no file, or another file, never serves a figure.
        warehouse: Path | None = self._ask_lake()
        lake_changed = stored is None or not _same_file(stored, warehouse)

        def abstain(reason: str) -> dict[str, Any]:
            from dms_executor.gen_path_refuse import customer_abstain_text

            # F-TBD-110: a filter value that is not stored names the column and
            # lists its values. Every other refusal keeps the card's sentence.
            # PARSE-COVERAGE-01: a figure no selected row parsed names its columns.
            text = (
                customer_abstain_text(reason)
                if str(reason or "").startswith(
                    ("value_not_found:", "value_split:", "no_parseable_value:")
                )
                else "That reading did not pass the check, so I am not running it."
            )
            env = build_abstain(
                reason=reason or "reading_rejected",
                question=question,
                stage="reconfirm_yes",
                answer_id="ans_askback_specific_yes",
                text=text,
                abstain_reason=reason or "reading_rejected",
                values=[],
                rows=[],
                sql_used=None,
                assumptions=[reason or "reading_rejected"],
                space_id=space_id,
                session_id=session_id,
                ask_mode="live",
                route="abstain",
            )
            assert_envelope_valid(env)
            return env

        if not sql or not question:
            return abstain("reading_missing")
        if lake_changed:
            return abstain("reading_lake_changed")
        # F-TBD-117: a registered pick kind settles its own refusal and runs its rewrite,
        # after the statement as written has passed every gate below.
        from dms_executor import pick_kinds

        kind_name = str(pending.get("pick_kind") or "")
        kind = pick_kinds.kind_of(kind_name) if kind_name else None
        if kind_name and kind is None:
            return abstain("pick_kind_unknown")
        from dms_executor.generative_ask import stored_select_join_reason

        lake = warehouse if isinstance(warehouse, Path) else None
        # F-TBD-115: the pick reads a literal as the stored value it spells, under the
        # ontology the ask bound (its groups and non_personal tags), and says so.
        values_tokens = bind_ask_values()
        try:
            bind_value_groups(self._turn_ontology(space_id))
            norm = normalise_filter_values(sql, lake, grantable=grantable, dialect=self.dialect)
        finally:
            reset_ask_values(values_tokens)
        sql = norm.sql
        joined, onto, violations, columns = stored_select_join_reason(
            sql,
            space_id=space_id,
            warehouse=lake,
            grantable=grantable,
            dialect=self.dialect,
        )
        if joined:
            return abstain(joined)
        gate = validated_sql_reason(
            sql,
            question=question,
            warehouse=warehouse,
            grantable=grantable,
            space_onto=onto,
            declared_violations=violations,
            columns_of=columns,
            dialect=self.dialect,
        )
        compiled = validate_compiled_sql(
            sql,
            grantable=grantable,
            warehouse=warehouse,
            dialect=self.dialect,
        )
        if gate or compiled:
            return abstain(gate or compiled or "reading_rejected")
        # IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110): a picked reading whose filter
        # matches no row is not served as a 0. Probed on the file it runs on.
        missing = norm.refusal
        if (
            missing
            and kind is not None
            and warehouse is not None
            # The refusal the card showed, word for word: a spelling or a column that
            # appeared since the card was shown is a refusal the customer never saw.
            and missing == str(pending.get("pick_reason") or "")
            and kind.excuses(missing, sql, Path(warehouse), grantable, self.dialect)
        ):
            missing = None
        if missing:
            return abstain(missing)
        if warehouse is None or not Path(warehouse).is_file():
            return abstain("warehouse_missing")
        notes = [r.line() for r in norm.reads]
        stamps = ["yes:reconfirm", *(r.assumption() for r in norm.reads)]
        run_sql = sql
        if kind is not None:
            done = kind.rewrite(sql, Path(warehouse), self.dialect)
            if done is None:
                return abstain("pick_rewrite_failed")
            if done.sql != sql:
                # The rewrite is checked again as the statement that will run.
                from dms_executor.manifest import SecurityEvent, reject_hostile_chat_sql

                try:
                    reject_hostile_chat_sql(done.sql)
                except SecurityEvent:
                    return abstain("pick_rewrite_rejected")
                again = validate_compiled_sql(
                    done.sql, grantable=grantable, warehouse=warehouse, dialect=self.dialect
                )
                if again:
                    return abstain(f"pick_rewrite_rejected:{again}")
            run_sql = done.sql
            notes.append(done.line)
            stamps.append(f"pick:{kind.kind}")
        from dms_core.harness_sec import enabled as harness_enabled

        if harness_enabled():
            rows, err = run_readonly(
                run_sql, Path(warehouse), grants=grantable, prompt=question
            )
        else:
            rows, err = run_readonly(run_sql, Path(warehouse))
        if err or rows is None:
            return abstain(err or "execute_failed")
        from dms_executor.row_listing import served_reading_text

        # F-TBD-125: the reading's label and its rows, through the one listing writer.
        # A pick kind's button is not a reading: the answer is labelled by the question.
        label = str(
            (question if kind is not None else "")
            or pending.get("text") or pending.get("suggested_question") or question
        )
        env = build_answer_envelope(
            answer_id="ans_askback_specific_yes",
            text=served_reading_text(label, rows, notes),
            badge="L2_VALIDATED",
            abstained=False,
            rows=rows,
            sql_used=run_sql,
            assumptions=stamps,
            as_of=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="generated",
            question=question,
        )
        assert_envelope_valid(env)
        env["reconfirm_accepted"] = True
        env["provenance"] = "yes:reconfirm"
        if kind is not None:
            # A pick is the customer's reading, never a checked statement to replay.
            return env
        route = env.get("served_route")
        maybe_save_checked_sql(
            question=question,
            sql=sql,
            space_id=space_id,
            warehouse=warehouse,
            grantable=grantable,
            dialect=self.dialect,
            provenance="yes:reconfirm",
            served_route=route.strip() if isinstance(route, str) else "",
            abstained=False,
        )
        return env

    def _cortex_confirm_no(self, pending: dict[str, Any]) -> dict[str, Any]:
        """No on a Cortex reconfirm. Cortex logs the pipeline-failure ticket.

        The original question goes back with ``plan_sql_confirm=no``. Whatever
        Cortex returns, the customer reads "not found in the database": a No
        never serves. If Cortex cannot be reached the local decline runs, so
        the ticket is still written, and the envelope says so.
        """
        from dms_executor.envelope import assert_envelope_valid
        from dms_executor.reconfirm import NOT_FOUND, decline_envelope

        space_id = pending.get("space_id") if isinstance(pending.get("space_id"), str) else None
        session_id = (
            pending.get("session_id") if isinstance(pending.get("session_id"), str) else None
        )
        question = str(pending.get("question") or "").strip()
        raw_tables = pending.get("tables")
        tables = list(raw_tables) if isinstance(raw_tables, list) else None
        try:
            if self._cortex is None:
                raise RuntimeError("CortexClient required for a reconfirm No")
            acl = self.demo_acl(session_id=session_id, space_id=space_id, tables=tables)
            if acl.session_id not in self._bound_sessions:
                self.bind_session(acl)
            resp = self._contract_ask(
                AskRequest(
                    question=question,
                    session_id=acl.session_id,
                    space_id=space_id,
                    plan_sql_confirm="no",
                )
            )
        except Exception as exc:  # noqa: BLE001
            env = decline_envelope(pending)
            code = classify_submit_error(exc).code
            env["assumptions"] = [
                *(env.get("assumptions") or []),
                f"cortex confirm-no not delivered: {code}",
            ]
            return env
        assumptions = ["reconfirm declined", "cortex plan_sql_confirm=no"]
        if not resp.abstained and str(resp.badge or "").lower() != "abstain":
            # Cortex answered a No. That is not a No; serve nothing.
            assumptions.append(f"cortex confirm-no returned badge {resp.badge!r}; withheld")
        audit = resp.receipt_id or resp.audit_id
        env = build_abstain(
            reason="reconfirm_no",
            question=question,
            stage="reconfirm_no",
            answer_id=audit or "ans_reconfirm_no",
            audit_id=audit,
            text=NOT_FOUND,
            abstain_reason="reconfirm_no",
            values=[],
            rows=[],
            sql_used=None,
            assumptions=assumptions,
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="abstain",
        )
        assert_envelope_valid(env)
        return env

    def _join_confirm_block(self, pending: dict[str, Any]) -> dict[str, Any] | None:
        """Ask back when the confirmed join fails the shared submit gates.

        None means ``validated_sql_reason`` passed and the SQL may run.
        A miss is not a served number.
        """
        from dms_executor.abstain import build_abstain
        from dms_executor.generative_ask import validated_sql_reason

        sql = str(pending.get("sql") or "").strip()
        question = str(
            pending.get("suggested_question") or pending.get("question") or ""
        ).strip()
        raw_grants = pending.get("grantable")
        grantable = (
            {str(name) for name in raw_grants if str(name).strip()}
            if isinstance(raw_grants, list)
            else set()
        )
        space_id = pending.get("space_id") if isinstance(pending.get("space_id"), str) else None
        session_id = (
            pending.get("session_id") if isinstance(pending.get("session_id"), str) else None
        )
        blocked = validated_sql_reason(
            sql,
            question=question,
            warehouse=self._warehouse,
            grantable=grantable,
        )
        if not blocked:
            from dms_executor.qualifier_ai import qualifier_ai_enabled, review_candidate

            if qualifier_ai_enabled():
                reviewed = review_candidate(
                    question,
                    sql,
                    warehouse=self._warehouse,
                    grantable=grantable,
                    space_id=space_id,
                    session_id=session_id,
                )
                if reviewed["action"] == "reconfirm" and isinstance(
                    reviewed.get("envelope"), dict
                ):
                    return reviewed["envelope"]
                if reviewed["action"] == "abstain":
                    blocked = str(reviewed.get("reason") or "qualifier_ai")
                else:
                    return None
        if not blocked:
            return None
        held = build_abstain(
            reason=blocked,
            question=question,
            stage="join_confirm",
            answer_id="ans_join_confirm",
            text=blocked,
            rows=[],
            sql_used=None,
            values=[],
            assumptions=[f"reconfirm: {blocked}"],
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="generated",
            log_ticket=False,
        )
        held["reconfirm"] = {"definition": blocked, "why": blocked}
        raw_tables = pending.get("tables")
        raw_path = pending.get("ask_path")
        return self.offer_reconfirm(
            held,
            question=question,
            space_id=space_id,
            session_id=session_id,
            tables=list(raw_tables) if isinstance(raw_tables, list) else None,
            ask_path=raw_path if isinstance(raw_path, str) else None,
            cortex=self._cortex,
        )

    def _run_held_sql(self, pending: dict[str, Any]) -> dict[str, Any]:
        """A Yes on held SQL re-enters the ask door where generated SQL enters it.

        CONNECT-ASK-04. There is no list of checks here. In a non-demo Space the
        confirmed statement is handed to ``live_ask`` in place of the generate
        leg, so it meets every gate generated SQL meets, with the grants and the
        Space ontology read now, and is served only from a Cortex submit with a
        ledger entry. The one gate the Yes answers is the ``def_validate``
        reconfirm that parked it. The parked grant list is not read. Nothing
        runs on a local cursor. A join-confirm Yes keeps its own path below:
        the generate door would only raise the same card again.
        """
        space_id = pending.get("space_id") if isinstance(pending.get("space_id"), str) else None
        if is_demo_space(space_id) or pending.get("join_confirm") is True:
            return self._run_held_sql_local(pending)
        return self._run_held_sql_door(pending, space_id=space_id)

    def _run_held_sql_door(
        self, pending: dict[str, Any], *, space_id: str | None
    ) -> dict[str, Any]:
        from dms_executor.abstain import _envelope_reason
        from dms_executor.def_validate import answered_reconfirm
        from dms_executor.envelope import assert_envelope_valid

        sql = str(pending.get("sql") or "").strip()
        code = str(pending.get("reason_code") or "").strip()
        question = str(
            pending.get("suggested_question") or pending.get("question") or ""
        ).strip()
        session_id = (
            pending.get("session_id") if isinstance(pending.get("session_id"), str) else None
        )
        raw_tables = pending.get("tables")
        provenance = f"yes:definition:{code}"

        def abstain(reason: str) -> dict[str, Any]:
            env = build_abstain(
                reason=reason,
                question=question,
                stage="reconfirm_yes",
                answer_id="ans_reconfirm_yes",
                text=(
                    "I cannot run that query against the granted tables, "
                    "so I am not answering it."
                ),
                abstain_reason=reason,
                values=[],
                rows=[],
                sql_used=None,
                assumptions=[reason],
                space_id=space_id,
                session_id=session_id,
                ask_mode="live",
                route="abstain",
            )
            assert_envelope_valid(env)
            return env

        try:
            # A store that cannot say whether this Space has an ontology proves
            # no join. The door reads it again.
            load_space_ontology(space_id)
        except Exception:  # noqa: BLE001 - a store we cannot read proves no join
            return abstain("unverified_join:check_unavailable")
        held = _HELD_STATEMENT.set(sql)
        try:
            with answered_reconfirm(
                sql=sql, code=code, definition=str(pending.get("definition") or "")
            ):
                env = self.live_ask(
                    question,
                    space_id=space_id,
                    session_id=session_id,
                    tables=list(raw_tables) if isinstance(raw_tables, list) else None,
                    # The generate door only: no certified lane, no contract ask.
                    ask_path="generative",
                )
        finally:
            _HELD_STATEMENT.reset(held)
        if env.get("abstained") is True or str(env.get("badge") or "") == "ABSTAIN":
            # The door's own reason, under the Yes wording. Some abstains carry
            # it only as their first assumption.
            reason = _envelope_reason(env)
            if reason == "unspecified":
                noted = [str(a).strip() for a in env.get("assumptions") or [] if str(a).strip()]
                reason = noted[0] if noted else "not_answered"
            return abstain(reason)
        # The door may serve only the statement the user confirmed, and only
        # from Cortex. The trace goes back as it was for the caller's audit row.
        trace = executed_trace.take()
        executed_trace.begin()
        for statement, count in trace.statements:
            executed_trace.record(statement, count)
        for entry_id, seq in trace.ledger:
            executed_trace.record_ledger(entry_id, seq)
        ran = {statement.strip() for statement, _count in trace.statements}
        if ran != {sql} or not trace.ledger:
            return abstain("held_sql_not_served")
        env["assumptions"] = [*(env.get("assumptions") or []), provenance]
        env["reconfirm_accepted"] = True
        env["provenance"] = provenance
        route = env.get("served_route")
        try:
            grants: set[str] | None = set(self.grantable_tables(space_id=space_id))
        except Exception:  # noqa: BLE001 - the answer stands; the example is not stored
            grants = None
        if grants is not None:
            maybe_save_checked_sql(
                question=question,
                sql=sql,
                space_id=space_id,
                warehouse=self._warehouse,
                grantable=grants,
                dialect=self.dialect,
                provenance=provenance,
                served_route=route.strip() if isinstance(route, str) else "",
                abstained=False,
            )
        return env

    def _run_held_sql_local(self, pending: dict[str, Any]) -> dict[str, Any]:
        """Demo Space Yes, and a join-confirm Yes. Unchanged by CONNECT-ASK-04.

        Grant and read-only checks run again, then the statement runs on the
        local warehouse. A def_validate hold in a non-demo Space never reaches
        this.
        """
        from datetime import UTC, datetime

        from dms_executor.envelope import assert_envelope_valid, build_answer_envelope
        from dms_executor.generative_ask import validate_compiled_sql
        from dms_executor.grant_struct import serve_gap
        from dms_executor.row_listing import served_reading_text
        from dms_executor.sql_loop import run_readonly

        sql = str(pending.get("sql") or "").strip()
        raw_grants = pending.get("grantable")
        grantable = (
            {str(name) for name in raw_grants if str(name).strip()}
            if isinstance(raw_grants, list)
            else set()
        )
        code = str(pending.get("reason_code") or "").strip()
        question = str(
            pending.get("suggested_question") or pending.get("question") or ""
        ).strip()
        space_id = pending.get("space_id") if isinstance(pending.get("space_id"), str) else None
        session_id = (
            pending.get("session_id") if isinstance(pending.get("session_id"), str) else None
        )
        provenance = f"yes:definition:{code}"
        # F-TBD-115: as the pick door, a literal is read as the stored value it spells.
        values_tokens = bind_ask_values()
        try:
            bind_value_groups(self._turn_ontology(space_id))
            norm = normalise_filter_values(
                sql, self._warehouse, grantable=grantable, dialect=self.dialect
            )
        finally:
            reset_ask_values(values_tokens)
        sql = norm.sql

        def abstain(reason: str) -> dict[str, Any]:
            env = build_abstain(
                reason=reason,
                question=question,
                stage="reconfirm_yes",
                answer_id="ans_reconfirm_yes",
                text=(
                    "I cannot run that query against the granted tables, "
                    "so I am not answering it."
                ),
                abstain_reason=reason,
                values=[],
                rows=[],
                sql_used=None,
                assumptions=[reason],
                space_id=space_id,
                session_id=session_id,
                ask_mode="live",
                route="abstain",
            )
            assert_envelope_valid(env)
            return env

        gap = serve_gap(sql, grantable=grantable, dialect=self.dialect)
        why = validate_compiled_sql(
            sql,
            grantable=grantable,
            warehouse=self._warehouse,
            dialect=self.dialect,
        )
        if gap or why:
            return abstain(gap or why or "ungranted")
        # TOTAL-GUARD-01 (dms#531): a Yes is not a proof either. Held SQL meets
        # the same class rule as generated SQL before it runs.
        repeat_why = repeated_input_reason(
            sql, self.dialect or SERVING_DIALECT
        ) or norm.refusal  # IMPOSSIBLE-FILTER-ZERO-01 (F-TBD-110)
        if repeat_why:
            return abstain(repeat_why)
        warehouse = self._warehouse
        if warehouse is None or not Path(warehouse).is_file():
            return abstain("warehouse_missing")
        from dms_core.harness_sec import enabled as harness_enabled

        if harness_enabled():
            rows, err = run_readonly(
                sql, Path(warehouse), grants=grantable, prompt=question
            )
        else:
            rows, err = run_readonly(sql, Path(warehouse))
        if err or rows is None:
            return abstain(err or "execute_failed")
        env = build_answer_envelope(
            answer_id="ans_reconfirm_yes",
            text=served_reading_text(question, rows, [r.line() for r in norm.reads]),
            badge="L2_VALIDATED",
            abstained=False,
            rows=rows,
            sql_used=sql,
            assumptions=[provenance, *(r.assumption() for r in norm.reads)],
            as_of=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            space_id=space_id,
            session_id=session_id,
            ask_mode="live",
            route="generated",
            question=question,
        )
        assert_envelope_valid(env)
        abstained = env.get("abstained") is True or str(env.get("badge") or "") == "ABSTAIN"
        if not abstained:
            env["reconfirm_accepted"] = True
            env["provenance"] = provenance
        route = env.get("served_route")
        maybe_save_checked_sql(
            question=question,
            sql=sql,
            space_id=space_id,
            warehouse=warehouse,
            grantable=grantable,
            dialect=self.dialect,
            provenance=provenance,
            served_route=route.strip() if isinstance(route, str) else "",
            abstained=abstained,
        )
        return env

    def take_executed(self) -> ExecutedTrace:
        """What the last ``live_ask`` on this thread ran: statements with row counts,
        and the ledger entries DMS appended with their seq.

        Read once, immediately after ``live_ask``; it clears. Empty when the ask
        ran no statement through Cortex (a local bronze or demo path).
        """
        return executed_trace.take()

    def submit_sql(
        self,
        sql: str,
        session: SessionContext | SessionAcl,
        *,
        reminted: bool = False,
    ) -> Any:
        if sql_has_reserved_as_of(sql):
            raise ReservedParamError(RESERVED_PARAM_AS_OF)
        if self._cortex is None:
            raise RuntimeError("CortexClient required for submit")
        acl = session if isinstance(session, SessionAcl) else resolve_session_acl(session)
        gap = serve_gap(
            sql,
            grantable=set(acl.row_predicates),
            dialect=self.dialect,
        )
        if gap:
            raise SecurityEvent(gap, gap)
        manifest = self._minter.mint_manifest(acl)
        req = SubmitRequest(
            pool=PoolSpec(id=acl.pool_id),
            plan={"kind": "sql"},
            body={"sql": sql},
            manifest=manifest,
        )
        try:
            result = self._cortex.submit(req)
        except Exception as exc:  # noqa: BLE001 — classify then re-raise
            err = classify_submit_error(exc)
            if should_rement(err.code) and not reminted:
                self._minter.invalidate(acl.session_id)
                return self.submit_sql(sql, acl, reminted=True)
            if err.code in {
                "manifest_signature_invalid",
                "path_not_allowed",
                "statement_not_allowed",
                "manifest_rejected",
            }:
                logger.error("security_event submit code=%s", err.code)
            raise SubmitError(err.code, err.detail, err.status) from exc
        else:
            from dms_executor.verified_queries import rows_from_submit_result

            executed_trace.record(sql, len(rows_from_submit_result(result)))
            return result


#: Engine routes that mean "no answer was produced". Authoritative over any
#: badge the engine sends alongside them - see map_ask_response_to_envelope.
_REFUSAL_ROUTES = frozenset({"abstain", "blocked", "needs_clarification", "refused"})

_BADGE_MAP = {
    "certified": "L0_CERTIFIED",
    "certified_metric": "L0_CERTIFIED",
    "governed_metric": "L1_GOVERNED_METRIC",
    "catalog": "L1_GOVERNED_METRIC",  # META-01 semantic browse — not FreeRoute SQL
    "query_skill": "L2_VALIDATED",
    "session": "L2_VALIDATED",
    "generated": "L2_VALIDATED",
    "abstain": "ABSTAIN",
    "blocked": "ABSTAIN",
}


def _chart_from_cortex_spec(spec: dict[str, Any] | None) -> dict[str, Any] | None:
    """Map Cortex chart_spec (type/x_label/y_label) to DMS SimpleChart shape."""
    if not isinstance(spec, dict):
        return None
    ctype = str(spec.get("type") or "").lower()
    title = str(spec.get("title") or "Result")
    if ctype == "bignum":
        return {
            "kind": "bignum",
            "value": spec.get("value"),
            "label": str(spec.get("label") or ""),
            "title": title,
        }
    x = spec.get("x_label")
    y = spec.get("y_label")
    if ctype in ("bar", "line", "hbar") and x and y:
        kind = "line" if ctype == "line" else ("hbar" if ctype == "hbar" else "bar")
        return {"kind": kind, "x": str(x), "y": str(y), "title": title}
    return None


_chart_from_rows = chart_from_rows


def map_ask_response_to_envelope(
    resp: AskResponse,
    *,
    space_id: str | None = None,
    session_id: str | None = None,
    grounded_tables: list[str] | None = None,
    question: str | None = None,
    competing_scopes: list[str] | None = None,
) -> dict[str, Any]:
    """Map contract Answer-shaped AskResponse into UI envelope."""
    # BANK-02: the engine's own SQL and rows, taken before anything below drops
    # them for an abstain or swaps in a placeholder. This is what ran.
    executed_trace.record(resp.sql_used, len(resp.rows or []))
    from dms_executor.envelope import (
        _DOC_ROUTE_KINDS,
        DOCUMENT_ROUTE,
        assert_envelope_valid,
        build_answer_envelope,
        normalize_badge,
        normalize_contributing_sources,
        unmapped_badge,
    )

    badge_raw = resp.badge
    route_l = (resp.route or "").lower()

    # A refusal is a refusal whatever badge rides along with it.
    #
    # This check used to sit inside `if not badge_raw`, so it was reachable only
    # when the engine sent no badge at all. An engine that refused AND sent a
    # confident badge went straight through: a manifest refusal arrives as
    # route/layer "refused" carrying badge "session", "session" maps to
    # L2_VALIDATED, and the customer read "generated - check sources" over a
    # question the engine had declined to answer, with abstained=False.
    #
    # Every E1-E9 invariant passed while that happened, and that is the point:
    # a refusal dressed as an answer is internally consistent, so no amount of
    # checking the envelope against itself can catch it. The signal lives in the
    # route, and the route has to outrank the badge.
    #
    # Reproduced end to end by attic/scripts/repro_refused_badge.py (F40 / Cortex#11).
    # The engine-side fix - teaching _is_abstain_signal about "refused" - is
    # still needed and is not what this is. This is the half DMS owns: whatever
    # the engine sends, DMS does not put a confident badge on a refusal.
    refused = route_l in _REFUSAL_ROUTES
    engine_unsure = resp.unsure is True
    if refused or engine_unsure:
        badge_raw = "abstain"
    elif not badge_raw:
        badge_raw = "abstain" if resp.abstained else "l2_validated"
    # Unknown engine badge => ABSTAIN, not L2_VALIDATED. See normalize_badge():
    # defaulting an unrecognised badge to a *confident* one means the failure
    # mode of DMS lagging Cortex is a green badge over an unvalidated answer.
    # Go through envelope.py rather than this module's own _BADGE_MAP copy.
    # Two maps for one vocabulary is a drift waiting to happen, and the drift
    # would be invisible: both sides would still produce a legal badge.
    unknown_badge = unmapped_badge(badge_raw, abstained=bool(resp.abstained))
    badge = normalize_badge(badge_raw, abstained=bool(resp.abstained))
    abstained = bool(resp.abstained) or badge == "ABSTAIN"
    if abstained:
        badge = "ABSTAIN"
    text = resp.answer or ("Abstained." if abstained else "")
    if unknown_badge:
        # Name it. An abstention whose reason is "the engine said something this
        # build does not understand" is actionable; a bare "Abstained." is not,
        # and would read on stage as the product simply failing.
        text = (
            f"I can't vouch for this answer: the engine returned a confidence "
            f"level this build does not recognise ({unknown_badge!r}). "
            f"Rather than show you a number under a badge I cannot stand behind, "
            f"I'm abstaining. This usually means DMS is older than the engine."
        )
    values = list(resp.values or [])
    # Promote ALL numeric cells from rows (E4 — every decimal in prose must be
    # present in values[]; a single first-cell v0 is not enough for listings).
    if resp.rows:
        seen = {
            float(v["value"])
            for v in values
            if isinstance(v, dict) and isinstance(v.get("value"), (int, float))
        }
        idx = len(values)
        for row in list(resp.rows)[:50]:
            for key, val in row.items():
                if not isinstance(val, (int, float)) or isinstance(val, bool):
                    continue
                fv = float(val)
                if any(abs(fv - s) < 1e-9 for s in seen):
                    continue
                values.append({"id": f"v{idx}", "value": fv, "label": key})
                seen.add(fv)
                idx += 1
                if idx >= 80:
                    break
            if idx >= 80:
                break
    if not values and resp.rows:
        values = [{"id": "v_count", "value": float(len(resp.rows)), "label": "row_count"}]
    rows = list(resp.rows or [])
    chart = None
    if rows and not abstained:
        chart = _chart_from_cortex_spec(resp.chart_spec) or _chart_from_rows(rows)
    assumptions: list[str] = []
    if resp.assumptions:
        if isinstance(resp.assumptions, str):
            assumptions = [resp.assumptions]
        else:
            assumptions = list(resp.assumptions)
    assumptions.append("live Cortex ask")
    sources = normalize_contributing_sources(
        resp.contributing_sources, space_id=space_id
    )
    token = resp.drillthrough_token
    # Contract 1.7.0 document answer: its cards are the documents it cites
    # (container "documents", member the file). No SQL ran, so Cortex mints
    # no drillthrough token and DMS does not invent one.
    document = str(badge_raw or "").lower() == "document" and not abstained
    if document and not token:
        sources = [
            {**s, "container": s.get("member") or s["container"]}
            for s in sources
            if s.get("kind") == "pdf"
        ]
    elif sources and not token:
        # E7: never claim sources without a drillthrough token.
        sources = []
    route = (resp.route or "").lower()
    sql_out = resp.sql_used
    if not abstained and not (sql_out and str(sql_out).strip()):
        if route in _DOC_ROUTE_KINDS or any(s.get("kind") != "sql" for s in sources):
            sql_out = "-- document retrieval (no SQL)"
        else:
            sql_out = "-- live ask (SQL not returned)"
    # Absent, not null, when Cortex sends no provenance.
    served_prov = {
        key: val
        for key, val in (
            ("served_provenance_layer", resp.provenance_layer),
            ("served_metric_id", resp.metric_id),
        )
        if val
    }
    # VQ-04: Cortex L1 on an uncertified planted paraphrase (vocabulary
    # "how full" / delayed+per-warehouse regex) must not keep a green badge.
    # E9: do not render the engine figures under ABSTAIN.
    if is_uncertified_paraphrase(question) and not abstained:
        refused_env = maybe_uncertified_refuse_ask(
            question or "", space_id=space_id, session_id=session_id
        )
        if refused_env is not None:
            return {**refused_env, **served_prov}
    fields: dict[str, Any] = {
        "answer_id": resp.receipt_id or f"ans_live_{session_id or 'x'}",
        "text": text,
        "values": values,
        "sql_used": None if abstained else sql_out,
        "assumptions": assumptions,
        "as_of": datetime_now(),
        "space_id": space_id,
        "ask_mode": "live",
        "session_id": session_id,
        "contributing_sources": sources,
        "rows": [] if abstained else rows,
        "chart": None if abstained else chart,
        "suggestions": list(resp.suggestions or []),
        "audit_id": resp.receipt_id or resp.audit_id,
        "route": DOCUMENT_ROUTE if document else resp.route,
        "drillthrough_token": None if abstained else token,
        "grounded_tables": grounded_tables,
        "competing_scopes": competing_scopes,
        "exclude_reasons": list(resp.exclude_reasons) if resp.exclude_reasons else None,
    }
    offer = resp.reconfirm if str(badge_raw or "").lower() == "reconfirm" else None
    if abstained:
        env = build_abstain(
            reason="reconfirm" if offer else "abstain",
            question=question or "",
            stage="cortex_ask",
            **fields,
        )
        why = offer.get("why") if isinstance(offer, dict) else None
        closest = offer.get("closest_question") if isinstance(offer, dict) else None
        if isinstance(why, str) and why.strip() and isinstance(closest, str) and closest.strip():
            # Cortex is asking. The chat route turns this into the Yes/No card
            # (reconfirm.apply_reconfirm); the answer goes back as plan_sql_confirm.
            env["reconfirm"] = {
                "why": why.strip(),
                "closest_question": closest.strip(),
                "origin": "cortex",
            }
    else:
        env = build_answer_envelope(badge=badge, abstained=False, question=question, **fields)
    env.update(served_prov)
    assert_envelope_valid(env)
    from dms_executor.route_stamp import ROUTE_L1, ROUTE_VERIFIED, stamp_route

    # Cortex built this answer. Its own L0/L1 badge names the rung (grade52
    # reads the same badge). Any other badge, L2 included, does not say which
    # route served it, so nothing is stamped and it stays unattributed. An
    # abstain keeps the abstain:<stage> that build_abstain wrote.
    served = {"L0_CERTIFIED": ROUTE_VERIFIED, "L1_GOVERNED_METRIC": ROUTE_L1}.get(
        str(env.get("badge") or "")
    )
    if served and env.get("abstained") is not True:
        stamp_route(env, served)
    # DMS_FIGURE_DRILL digit 1: pass Cortex figure_drill / refusal_evidence
    # through untouched. Flag off leaves the envelope byte-identical.
    if os.environ.get("DMS_FIGURE_DRILL", "0") == "1":
        for key in ("figure_drill", "refusal_evidence"):
            val = getattr(resp, key, None)
            if isinstance(val, list) and val:
                env[key] = val
    return env


def datetime_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_serving_engine() -> ServingEnginePort:
    return Executor()


def learned_fix(
    *,
    answer_id: str,
    question: str,
    intent: str,
    confirmer: str,
    sql: str,
    space_id: str | None,
    interpretation: str = "",
) -> dict[str, Any]:
    """Learned-memory Fix on the serving warehouse, gated by that Space's grants."""
    from dms_executor.demo_warehouse import SERVING_DIALECT, warehouse_path
    from dms_executor.learned_memory import apply_fix

    path = warehouse_path()
    exe = Executor(cortex=None, warehouse_path=path)
    try:
        allowed = set(exe.grantable_tables(space_id=space_id))
    finally:
        exe.close()
    return apply_fix(
        answer_id=answer_id,
        question=question,
        intent=intent,
        confirmer=confirmer,
        sql=sql,
        warehouse=path,
        grantable=allowed,
        dialect=SERVING_DIALECT,
        interpretation=interpretation,
        space_id=space_id,
    )


def grant_askback_action(**kwargs: Any) -> dict[str, Any]:
    """UX-GRANT-DATA-01 card action. The api reaches it here, not by module.

    Imported on call, so a flag-off process never loads the card module.
    """
    from dms_executor.grant_askback import apply_action

    return apply_action(**kwargs)


__all__ = [
    "grant_askback_action",
    "run_crosscheck",
    "run_extract",
    "run_golden",
    "Executor",
    "IngestReceipt",
    "IngestWaitTimeout",
    "ManifestMinter",
    "SessionAcl",
    "SessionContext",
    "SourceGrant",
    "answer_demo_question",
    "assert_envelope_valid",
    "build_answer_envelope",
    "normalize_contributing_sources",
    "build_library_tree",
    "classify_bytes",
    "classify_grid",
    "classify_path",
    "connector_tables",
    "ingest_after_readers",
    "ingest_batch",
    "DEFAULT_MAX_ROWS",
    "SourceConfig",
    "SourceConnectionError",
    "UnknownSourceTable",
    "tls_mode",
    "ingest_csv_bytes",
    "ingest_csv_file",
    "ingest_source_database",
    "verify_source_links",
    "bronze_catalog",
    "bronze_source_counts_by_space",
    "derive_and_store",
    "derive_upload_catalog",
    "load_space_ontology",
    "ontology_store",
    "set_ontology_store",
    "source_identity",
    "space_ontology_views",
    "stored_catalogs",
    "stored_catalogs_by_source",
    "list_source_keys",
    "list_source_pulls",
    "canonical_space_id",
    "is_demo_space",
    "default_readable_tables",
    "ao_compile_resilient",
    "compile_source",
    "fde_advise",
    "fde_measure_facts",
    "propose_space_ontology",
    "auto_onto_after_landing",
    "auto_onto_job",
    "auto_onto_latest_job",
    "space_compile_tables",
    "connect_serving",
    "warehouse_path",
    "serving_sync_state",
    "infer_contract",
    "intersect_space_grants",
    "get_serving_engine",
    "hide_echo",
    "read_health_engine_clock",
    "list_bronze_tables",
    "list_promote_targets",
    "list_warehouse_tables",
    "list_verified_queries",
    "ask_failed_envelope",
    "create_confirm_final",
    "create_draft_events",
    "create_generate_artifact",
    "create_improve_artifact",
    "create_draft_owner",
    "create_read_artifact",
    "create_read_guide",
    "create_restore_version",
    "create_save_guide",
    "create_start_session",
    "LearnedMemoryDisabled",
    "LearnedMemoryRefused",
    "learned_confirm",
    "learned_fix",
    "create_app_preview_html",
    "create_app_chain_answer_run",
    "create_app_chain_run",
    "create_app_confirm_run",
    "create_app_contract_body",
    "create_app_dry_run_run",
    "create_app_generate_run",
    "create_app_publish_run",
    "create_app_query_run",
    "create_app_read_run",
    "MlRunBusy",
    "ml_read_run",
    "ml_start_run",
    "forecast_run",
    "QueryJobRefusedError",
    "QueryJobsBusyError",
    "query_job_cancel",
    "query_job_read",
    "query_job_rows",
    "query_job_submit",
    "query_job_wait_events",
    "query_jobs_enabled",
    "create_context_enabled",
    "create_context_list",
    "create_context_save_chat",
    "create_context_save_project",
    "create_context_share",
    "check_gold_sql",
    "execute_gold",
    "guard_benchmark_write",
    "run_items",
    "tally",
    "load_pipeline_by_name",
    "load_pipeline_yaml",
    "map_ask_response_to_envelope",
    "match_service_bearer",
    "preview_bronze_table",
    "preview_warehouse_table",
    "page_stored_result",
    "download_stored_result",
    "ResultNotFound",
    "preview_adjusted_sql",
    "run_gated_sql",
    "register_verified_query",
    "save_steward_adjusted",
    "allowlisted_roots",
    "is_filesystem_uri",
    "resolve_allowlisted_file",
    "reveal_path",
    "resolve_session_acl",
    "LakeBusy",
    "latest_promote_receipt",
    "run_promote",
    "sign_gold_metric",
    "validate_pipeline_dict",
    "write_bronze_rows",
    "bronze_missing_from_serving",
    "identity_check",
    "ingest_warehouse_path",
    "serving_warehouse_path",
    "sync_bronze_to_serving",
    "tables_read_by_sql",
    "tables_read_checked_by_sql",
    "TagCheck",
    "tag_refusal_text",
    "tag_sample_digest",
    "demote_insight",
    "insight_proof_enabled",
    "prove_for_space",
    "confirm_pin",
    "demote_replay",
    "list_pinned",
    "pin_space",
    "preview_pin",
    "replay_pin",
    "revoke_pin",
    "token_space",
    "import_semantic_file",
    "export_semantic_space",
    "approve_semantic_examples",
]


def import_semantic_file(
    raw: bytes,
    *,
    space_id: str,
    dry_run: bool = True,
    actor: str,
    warehouse: Path | None = None,
    grantable: set[str] | None = None,
    dialect: str | None = None,
) -> dict[str, Any]:
    from dms_executor.semantic_import.service import import_file

    return import_file(
        raw,
        space_id=space_id,
        dry_run=dry_run,
        actor=actor,
        warehouse=warehouse,
        grantable=grantable,
        dialect=dialect,
    )


def export_semantic_space(
    *,
    space_id: str,
    export_format: str = "osi",
    warehouse: Path | None = None,
) -> dict[str, Any]:
    from dms_executor.semantic_import.service import export_space

    return export_space(
        space_id=space_id, export_format=export_format, warehouse=warehouse
    )


def approve_semantic_examples(
    *, space_id: str, actor: str, warehouse: Path | None = None
) -> int:
    from dms_executor.semantic_import.service import approve_import_examples

    return approve_import_examples(space_id=space_id, actor=actor, warehouse=warehouse)
